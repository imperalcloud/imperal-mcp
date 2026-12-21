from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
import webbrowser
from pathlib import Path

import httpx

# refresh this many seconds before the access token's stated expiry
_REFRESH_SKEW = 60
# poll interval (s) used if the gateway doesn't specify one
_DEFAULT_POLL_INTERVAL = 5
# extra seconds added to the poll interval on a slow_down signal
_SLOW_DOWN_BUMP = 5
# short pause before re-reading creds after a failed refresh, giving a sibling
# process time to finish writing the pair it already won the rotation race for
_SIBLING_RETRY_DELAY_S = 0.3


# an agent signs in through the `login` tool (it shows the user a link and a code); a person in a terminal runs the CLI
SIGN_IN_HINT = "call the `login` tool (it gives a link and a code for the user), or run `imperal-mcp login`"


class NotLoggedInError(RuntimeError):
    """No usable credentials — the user must run `imperal-mcp login`."""


class TransientAuthError(RuntimeError):
    """A refresh attempt failed for a NON-verdict reason — gateway 5xx during
    a deploy, a network timeout. The session may be perfectly valid: callers
    retry; they must NEVER treat this as logged-out. Only an HTTP 401 from
    /v1/auth/refresh is the gateway's actual logout verdict."""


def gen_pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    return verifier, challenge


def creds_path() -> Path:
    return Path(os.path.expanduser("~")) / ".imperal" / "credentials.json"


REPLACE_TRIES = 6       # Windows: ~1.5 s in all for another process to let go of the file
_IS_WINDOWS = os.name == "nt"


def _replace(src: str, dst: Path) -> None:
    """``os.replace``, retried on Windows while another process holds ``dst`` open (live 2026-11-14: on Windows the
    rename fails with PermissionError -- WinError 5/32 -- while the MCP server, a hook, a second webbee or an antivirus
    scan has the credentials open, and a sign-in or a token refresh failed for good: the gateway had already rotated the
    refresh token, the disk kept the revoked one)."""
    for i in range(REPLACE_TRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not _IS_WINDOWS or i == REPLACE_TRIES - 1:
                raise
            time.sleep(0.1 * (i + 1))


def save_creds(d: dict) -> None:
    """Write credentials atomically: temp file in the same directory, then
    ``os.replace`` onto the real path.

    ``os.replace`` is an atomic rename on POSIX (single ``rename(2)`` syscall,
    same filesystem since the temp file lives in the same directory), so a
    concurrent reader (another process, or this one) always sees either the
    old file or the fully-written new one — never a truncated/partial one.
    The previous implementation opened the destination with ``O_TRUNC`` and
    wrote in place, which briefly left the file empty if the process died
    mid-write.
    """
    p = creds_path()
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=".credentials.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.chmod(tmp_name, 0o600)
        _replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_creds() -> dict | None:
    p = creds_path()
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except (ValueError, OSError):
        return None


# ── one refresh at a time on this MACHINE, and a refusal that is heard once ──
# Live 2026-11-26 (the gateway's access log, one day): /v1/auth/refresh answered 401 1381 times and 200 703 times;
# every refusal came from four addresses, all of them these clients. One machine holds ONE credentials file and
# several processes read it -- the terminal, the MCP server, `imperal-mcp watch`, a hook on every turn. The lock
# below this block serialises one process only; two processes that refresh the same token more than the gateway's
# 30 s apart look like a stolen token to it, and it revokes the whole session (RFC 9700 reuse detection). And a
# process holding a refused token asked again on every call, without end.
LOCK_WAIT_S = 45.0          # longer than one refresh call (30 s): a holder that hangs is not waited for longer


def _lock_path() -> Path:
    return creds_path().with_name("credentials.lock")


def _refused_path() -> Path:
    return creds_path().with_name("refresh-refused")


def _try_lock(fd: int) -> bool:
    try:
        if _IS_WINDOWS:
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _machine_lock(wait: float = None):
    """The lock file's descriptor once this process holds the machine's refresh lock; None when it could not be
    taken in ``wait`` seconds or the platform gives none -- the refresh then goes on as it did before the lock (a
    lock must never be the reason nobody can sign in). The OS lets go of it when the process dies."""
    deadline = time.time() + (LOCK_WAIT_S if wait is None else wait)
    try:
        p = _lock_path()
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    while True:
        if _try_lock(fd):
            return fd
        if time.time() >= deadline:
            os.close(fd)
            return None
        time.sleep(0.1)


def _machine_unlock(fd) -> None:
    if fd is None:
        return
    try:
        if _IS_WINDOWS:
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _mark(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def _refused(token: str) -> bool:
    """The gateway already refused THIS refresh token: it will never be good again, so it is not asked again."""
    try:
        return bool(token) and _refused_path().read_text().strip() == _mark(token)
    except OSError:
        return False


def _remember_refused(token: str) -> None:
    try:
        p = _refused_path()
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        p.write_text(_mark(token))
        os.chmod(str(p), 0o600)
    except OSError:
        pass


async def _refresh(api_url: str, refresh_token: str) -> dict:
    from . import pop

    try:
        async with httpx.AsyncClient(timeout=30) as cli:
            payload: dict = {
                "refresh_token": refresh_token,
                "device_id": pop.get_device_id(),
            }
            pq_kem = await pop.fetch_kem_binding(api_url, client=cli)
            if pq_kem:
                payload["pq_kem"] = pq_kem
            raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                **pop.pop_headers("POST", "/v1/auth/refresh", raw_body),
            }
            resp = await cli.post(
                f"{api_url}/v1/auth/refresh",
                content=raw_body,
                headers=headers,
            )
    except httpx.HTTPError as e:
        raise TransientAuthError(f"refresh transport error: {type(e).__name__}") from e
    if resp.status_code == 200:
        return resp.json()

    from imperal_sdk.auth.refresh import (
        is_retryable_refresh_response,
        is_terminal_refresh_response,
    )

    body = _json_or_none(resp)
    if is_retryable_refresh_response(resp.status_code, body):
        raise TransientAuthError(f"refresh retryable: HTTP {resp.status_code}")
    if is_terminal_refresh_response(resp.status_code, body):
        raise NotLoggedInError("session expired - " + SIGN_IN_HINT)
    if resp.status_code == 401:
        # Non-terminal structured 401 (e.g. proxy {"error": "upstream_timeout"} or explicit
        # terminal=false) is transient; empty or legacy detail-only 401 stays a logout verdict.
        if isinstance(body, dict) and (
            body.get("terminal") is False
            or body.get("retryable") is True
            or bool(str(body.get("code") or body.get("error") or "").strip())
        ):
            raise TransientAuthError(f"refresh non-terminal 401: {body.get('code') or body.get('error')}")
        raise NotLoggedInError("session expired - " + SIGN_IN_HINT)
    raise TransientAuthError(f"refresh failed: HTTP {resp.status_code}")


# Serializes every in-process refresh attempt. The gateway rotates refresh
# tokens SINGLE-USE (an atomic claim revokes the presented token and mints a
# new pair), so two concurrent callers in the SAME process racing the same
# on-disk refresh_token would have one winner and one loser 401ing as
# "session expired" (proven live 2026-07-15).
#
# A plain module-level ``asyncio.Lock()`` is safe to construct here at import
# time: since Python 3.10, asyncio's synchronization primitives no longer
# bind to a running loop in ``__init__`` — they bind lazily on first
# ``await`` — and this process only ever drives ONE event loop across the
# lock's whole lifetime (the MCP server owns a single long-lived loop for
# its process; the CLI's ``login``/``logout`` each call ``asyncio.run()``
# exactly once and never touch this lock). If that invariant ever changes
# (multiple concurrently-alive loops sharing this module in one process),
# switch to a per-loop lock (``{id(loop): asyncio.Lock()}``) instead of a
# single module-level instance.
_refresh_lock = asyncio.Lock()


async def ensure_access_token(cfg, force: bool = False) -> str:
    creds = load_creds()
    if not creds or not creds.get("refresh_token"):
        raise NotLoggedInError("not logged in - " + SIGN_IN_HINT)
    now = time.time()
    if not force and creds.get("access_token") and creds.get("access_expires_at", 0) - _REFRESH_SKEW > now:
        return creds["access_token"]

    async with _refresh_lock:
        # one refresh at a time on this machine: the wait runs in a thread, the loop stays free
        lock = await asyncio.get_running_loop().run_in_executor(None, _machine_lock)
        try:
            return await _refresh_and_save(cfg, creds, force)
        finally:
            _machine_unlock(lock)


async def _refresh_and_save(cfg, creds: dict, force: bool) -> str:
    """Under both locks: what the disk holds NOW decides -- a sibling process may have refreshed while this one
    waited for the lock, and then there is nothing to ask the gateway for."""
    fresh = load_creds() or creds
    now = time.time()
    if not force and fresh.get("access_token") and fresh.get("access_expires_at", 0) - _REFRESH_SKEW > now:
        return fresh["access_token"]
    if not fresh.get("refresh_token"):
        raise NotLoggedInError("not logged in - " + SIGN_IN_HINT)

    attempted = fresh["refresh_token"]
    if _refused(attempted):
        # heard once: the gateway is not asked again for a token it refused (until a sign-in writes a new one)
        raise NotLoggedInError("session expired - " + SIGN_IN_HINT)
    presented = attempted
    try:
        tok = await _refresh(cfg.api_url, presented)
    except TransientAuthError as exc:
        # 409 refresh_in_progress (claim_race_lost): a sibling process or concurrent device
        # call is rotating right now. Give it a short pause, re-read disk creds, and retry once.
        if "HTTP 409" not in str(exc):
            raise
        await asyncio.sleep(_SIBLING_RETRY_DELAY_S)
        sibling = load_creds()
        now2 = time.time()
        if (
            not force
            and sibling
            and sibling.get("access_token")
            and sibling.get("access_expires_at", 0) - _REFRESH_SKEW > now2
        ):
            return sibling["access_token"]
        sibling_token = sibling.get("refresh_token") if sibling else None
        presented = sibling_token or presented
        tok = await _refresh(cfg.api_url, presented)
    except NotLoggedInError:
        # A sibling of an OLDER version (it takes no machine lock) may have won the single-use rotation: give its
        # save a moment to land and look at the disk again. A token that moved: not a logout, ask once with it.
        # The same token: the gateway's verdict -- remembered, so no process of this machine asks again.
        await asyncio.sleep(_SIBLING_RETRY_DELAY_S)
        sibling = load_creds()
        sibling_token = sibling.get("refresh_token") if sibling else None
        if not sibling_token or sibling_token == attempted:
            _remember_refused(attempted)
            raise
        presented = sibling_token
        try:
            tok = await _refresh(cfg.api_url, presented)
        except NotLoggedInError:
            _remember_refused(presented)
            raise

    # Save FIRST, then return: between the gateway's rotation (already done server-side, inside _refresh's call)
    # and this save a hard-killed process can still leave a revoked refresh_token on disk -- the next caller then
    # hears the refusal once and is told to sign in.
    now = time.time()
    new_creds = {
        "access_token": tok["access_token"],
        "refresh_token": tok.get("refresh_token", presented),
        "access_expires_at": now + int(tok.get("expires_in", 900)),
    }
    save_creds(new_creds)
    return new_creds["access_token"]


# ── Device-authorization-grant login (RFC 8628) ───────────────────────────────
# ONE mechanism for every surface — local, SSH, WSL, container, headless. The
# terminal shows a short user_code + a URL; the user opens the URL in ANY
# browser (even on a phone), enters the code, and the terminal polls until it
# receives tokens. No loopback callback, so it works identically remote & local.

def qr_text(url: str) -> str:
    """The link as a QR code in the terminal (two rows per character), or "" when it cannot be drawn."""
    try:
        import io

        import segno
        buf = io.StringIO()
        segno.make(url, error="m").terminal(out=buf, compact=True, border=2)
        return buf.getvalue()
    except Exception:  # noqa: BLE001 -- the link and the code still sign in
        return ""


def _default_prompt(user_code: str, verification_uri: str, verification_uri_complete: str) -> None:
    print()
    qr = qr_text(verification_uri_complete)
    if qr:
        print("  Scan with your phone to sign in (the code is already in the link):")
        print(qr)
    print("  Or open this link in any browser:")
    print(f"    {verification_uri_complete}")
    print(f"  or open {verification_uri} and enter the code:  {user_code}")
    print()


def client_info() -> dict:
    """Who asks to sign in, as the approving page shows it: this app, its version, this computer and its system."""
    import platform
    import socket
    try:
        from importlib.metadata import version
        app_version = version("imperal-mcp")
    except Exception:  # noqa: BLE001
        app_version = None
    system = platform.system()
    os_name = {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}.get(system, system or None)
    os_version = platform.mac_ver()[0] if system == "Darwin" else platform.release()
    try:
        device = socket.gethostname()
    except Exception:  # noqa: BLE001
        device = None
    clip = lambda v, n: (str(v)[:n] or None) if v else None  # noqa: E731
    return {"client_kind": "cli", "device_name": clip(device, 80), "os_name": clip(os_name, 40),
            "os_version": clip(os_version, 40), "app_version": clip(app_version, 40)}


def _json_or_none(resp) -> dict | None:
    """The answer's JSON object, or None when the body is empty, not JSON or not an object."""
    try:
        data = resp.json() if resp.content else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


async def login_device(cfg, *, on_prompt=None, open_browser: bool = True) -> str:
    """Log in via the device-authorization grant; returns the logged-in email.

    ``on_prompt(user_code, verification_uri, verification_uri_complete)`` shows
    the code + URL to the user. It defaults to printing to stdout; the webbee
    dock passes its own renderer so the prompt lands in the action feed (in a
    full-screen UI a bare ``print`` would be invisible).
    """
    show = on_prompt or _default_prompt
    verifier, challenge = gen_pkce()
    from . import pop

    async with httpx.AsyncClient(timeout=30) as cli:
        try:
            resp = await cli.post(
                f"{cfg.api_url}/v1/auth/cli/device/authorize",
                # who asks, so the approving page names this terminal, its version and this computer (2026-12-13)
                json={
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "device_id": pop.get_device_id(),
                    **client_info(),
                },
            )
        except (httpx.HTTPError, OSError) as exc:      # the network, said as a sign-in failure, never a raw traceback
            raise RuntimeError(f"could not reach {cfg.api_url} to start the sign-in ({type(exc).__name__}) "
                               "-- check the connection and try again") from exc
        start = _json_or_none(resp) if resp.status_code == 200 else None
        if not start or "device_code" not in start:
            raise RuntimeError(f"could not start login: {resp.status_code} {resp.text[:200]} -- try again in a minute")

        device_code = start["device_code"]
        verification_uri = start["verification_uri"]
        verification_uri_complete = start.get("verification_uri_complete", verification_uri)
        interval = int(start.get("interval", _DEFAULT_POLL_INTERVAL))
        deadline = time.monotonic() + int(start.get("expires_in", 600))

        show(start["user_code"], verification_uri, verification_uri_complete)
        if open_browser:
            try:
                webbrowser.open(verification_uri_complete)
            except Exception:
                pass  # headless / no browser — the user opens the URL themselves

        while True:
            if time.monotonic() >= deadline:
                raise RuntimeError("login timed out — re-run the command to try again.")
            try:
                token_body = json.dumps(
                    {"device_code": device_code, "code_verifier": verifier},
                    separators=(",", ":"),
                ).encode("utf-8")
                poll = await cli.post(
                    f"{cfg.api_url}/v1/auth/cli/device/token",
                    content=token_body,
                    headers={
                        "Content-Type": "application/json",
                        **pop.pop_headers("POST", "/v1/auth/cli/device/token", token_body),
                    },
                )
            except httpx.HTTPError:
                await asyncio.sleep(interval)       # the network blinked: the code is still valid, ask again
                continue
            data = _json_or_none(poll)
            if data is None or poll.status_code == 429 or poll.status_code >= 500:
                # a balancer's HTML page, an empty body, a restart (live 2026-11-04: an HTML answer crashed the
                # login with JSONDecodeError): not the server's verdict -- keep polling until the deadline
                await asyncio.sleep(interval)
                continue
            if poll.status_code == 200 and data.get("access_token"):
                tok = data
                break
            if poll.status_code == 200:
                # Not ready yet: keep polling; back off further on slow_down.
                if data.get("error") == "slow_down":
                    interval += _SLOW_DOWN_BUMP
                await asyncio.sleep(interval)
                continue
            # Terminal error (4xx): stop polling.
            err = data.get("error") or data.get("detail") or f"http {poll.status_code}"     # the gateway says "detail"
            if err == "access_denied":
                raise RuntimeError("login was declined in the browser.")
            if err == "expired_token":
                raise RuntimeError("login expired — re-run the command to try again.")
            raise RuntimeError(f"login failed: {err}")

    save_creds({
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
        "access_expires_at": time.time() + int(tok.get("expires_in", 900)),
    })
    try:
        return await _whoami_email(cfg.api_url, tok["access_token"])
    except (httpx.HTTPError, OSError):
        # signed in: the tokens are saved; only the e-mail lookup failed (live 2026-11-14, Windows: a reset connection
        # here made a working sign-in look failed until the program was restarted)
        return "(unknown)"


async def _whoami_email(api_url: str, access_token: str) -> str:
    from . import pop

    async with httpx.AsyncClient(timeout=20) as cli:
        resp = await cli.get(
            f"{api_url}/v1/auth/me",
            headers=pop.auth_headers(access_token, "GET", "/v1/auth/me"),
        )
    if resp.status_code == 200:
        return resp.json().get("email", "(unknown)")
    return "(unknown)"


async def logout(cfg) -> None:
    """Revoke the stored refresh token (best-effort), then delete the creds file."""
    from . import pop

    creds = load_creds()
    if creds and creds.get("refresh_token"):
        try:
            logout_body = json.dumps(
                {"refresh_token": creds["refresh_token"]},
                separators=(",", ":"),
            ).encode("utf-8")
            async with httpx.AsyncClient(timeout=20) as cli:
                await cli.post(
                    f"{cfg.api_url}/v1/auth/logout",
                    content=logout_body,
                    headers={
                        "Content-Type": "application/json",
                        **pop.pop_headers("POST", "/v1/auth/logout", logout_body),
                    },
                )
        except httpx.HTTPError:
            pass  # best-effort server revoke; always wipe local creds
    p = creds_path()
    if p.exists():
        p.unlink()


# ── Sign-in an agent runs (the MCP `login` tool) ──────────────────────────────
# The same device grant as `imperal-mcp login`, started from inside the server: the first call answers with the link
# and the code for the agent to show its user, the grant keeps polling in the background, and the next call says
# whether it is done. The client reads the saved credentials on every request, so no restart follows.

class AgentLogin:
    """One device-grant sign-in at a time for a running server."""

    PROMPT_WAIT_S = 20.0    # the gateway answers /device/authorize within this in normal operation

    def __init__(self, cfg_factory=None, login=None):
        from .config import Config
        self._cfg_factory = cfg_factory or Config.from_env
        self._login = login or login_device
        self._task: asyncio.Task | None = None
        self._prompt: dict | None = None

    @staticmethod
    def signed_in() -> bool:
        creds = load_creds()
        return bool(creds and creds.get("refresh_token"))

    def _waiting(self) -> dict:
        p = self._prompt or {}
        return {
            "ok": True, "status": "waiting_for_user",
            "user_code": p.get("user_code"), "verification_uri": p.get("verification_uri"),
            "verification_uri_complete": p.get("verification_uri_complete"),
            "next": "Show the user the link and the code; they approve in any browser (a phone works). "
                    "Call `login` again to see whether the sign-in is done.",
        }

    async def __call__(self, again: bool = False) -> dict:
        task = self._task
        if task is not None and task.done():
            self._task = None
            exc = task.exception()
            if exc is not None:
                return {"ok": False, "status": "failed", "error": str(exc)[:300],
                        "next": "Call `login` again to start a new sign-in."}
            return {"ok": True, "status": "signed_in", "email": task.result()}
        if task is not None:
            return self._waiting()
        if self.signed_in() and not again:
            return {"ok": True, "status": "signed_in",
                    "next": "Already signed in. If a tool says the session expired, call `login` with again=true."}
        return await self._start()

    async def _start(self) -> dict:
        loop = asyncio.get_running_loop()
        shown: asyncio.Future = loop.create_future()

        def on_prompt(user_code: str, verification_uri: str, verification_uri_complete: str) -> None:
            self._prompt = {"user_code": user_code, "verification_uri": verification_uri,
                            "verification_uri_complete": verification_uri_complete}
            if not shown.done():
                shown.set_result(True)

        self._prompt = None
        # no browser from here: stdout is the MCP stream, and a browser launcher's child inherits it
        self._task = loop.create_task(self._login(self._cfg_factory(), on_prompt=on_prompt, open_browser=False))
        done, _ = await asyncio.wait({shown, self._task}, timeout=self.PROMPT_WAIT_S,
                                     return_when=asyncio.FIRST_COMPLETED)
        if shown in done:
            return self._waiting()
        if self._task in done:              # the grant ended before it showed a code: report its error
            return await self()
        self._task.cancel()
        self._task = None
        return {"ok": False, "status": "failed", "error": "the sign-in service did not answer in time",
                "next": "Call `login` again in a minute."}
