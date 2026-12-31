"""Thin zero-trust auth adapter for ``imperal-mcp`` over ``imperal_sdk.auth``.

All token lifecycle, cross-process locking, 409 conflict retry with jitter,
sibling-rotation adoption, refusal classification, PoP signing, and Hybrid PQ KEM
live in ONE canonical owner: ``imperal_sdk.auth.session`` + ``imperal_sdk.auth.pop``.
This module binds that canonical engine to ``~/.imperal/credentials.json`` and
implements the RFC 8628 device-authorization login flow for CLI & MCP agents.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import time
import webbrowser
from pathlib import Path

import httpx
from imperal_sdk.auth import (
    AUTH_PROTOCOL_VERSION,
    DEFAULT_REFRESH_SKEW_S,
    LOCK_WAIT_S,
    SIBLING_RETRY_DELAY_S,
    CredentialStore,
    TerminalAuthError,
    TokenManager,
    TransientAuthError,
    acquire_machine_lock,
    default_creds_path,
    refresh_token_pair,
    release_machine_lock,
)
from imperal_sdk.auth import session as _sdk_session

# Refresh this many seconds before the access token's stated expiry.
_REFRESH_SKEW = int(DEFAULT_REFRESH_SKEW_S)
# Poll interval (s) used if the gateway doesn't specify one.
_DEFAULT_POLL_INTERVAL = 5
# Extra seconds added to the poll interval on a slow_down signal.
_SLOW_DOWN_BUMP = 5
# Pause before re-reading creds after a terminal 401 (older sibling without lock).
_SIBLING_RETRY_DELAY_S = SIBLING_RETRY_DELAY_S

REPLACE_TRIES = 6
_IS_WINDOWS = os.name == "nt"

# An agent signs in through the `login` tool; a person in a terminal runs the CLI.
SIGN_IN_HINT = "call the `login` tool (it gives a link and a code for the user), or run `imperal-mcp login`"


class NotLoggedInError(TerminalAuthError):
    """No usable credentials — the user must run `imperal-mcp login`."""


def gen_pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    return verifier, challenge


def creds_path() -> Path:
    return default_creds_path()


_store = CredentialStore(path=lambda: creds_path())


def save_creds(d: dict) -> None:
    """Atomically write credentials (mode 0600) via canonical SDK CredentialStore."""
    prev_win = _sdk_session._IS_WINDOWS
    if prev_win != _IS_WINDOWS:
        _sdk_session._IS_WINDOWS = _IS_WINDOWS
    try:
        _store.save(d)
    finally:
        if prev_win != _IS_WINDOWS:
            _sdk_session._IS_WINDOWS = prev_win


def load_creds() -> dict | None:
    return _store.load()


def _lock_path() -> Path:
    return _store.lock_path


def _refused_path() -> Path:
    return _store.refused_path


def _machine_lock(wait: float | None = None):
    return acquire_machine_lock(
        _lock_path(),
        wait=LOCK_WAIT_S if wait is None else float(wait),
    )


def _machine_unlock(fd) -> None:
    release_machine_lock(fd)


def _mark(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def _refused(token: str) -> bool:
    return _store.is_refused(token)


def _remember_refused(token: str) -> None:
    _store.mark_refused(token)


def _effective_surface() -> str:
    return (os.getenv("IMPERAL_SURFACE") or "cli").strip() or "cli"


def _effective_client_name() -> str:
    explicit = (os.getenv("IMPERAL_CLIENT_NAME") or "").strip()
    if explicit:
        return explicit
    try:
        from importlib.metadata import version

        return f"imperal-mcp/{version('imperal-mcp')}"
    except Exception:  # noqa: BLE001
        return "imperal-mcp"


async def _refresh(api_url: str, refresh_token: str) -> dict:
    from . import pop

    # Ensure SDK PoP cache matches current pop.json on disk before refresh
    pop.load_or_create_identity()
    kwargs = dict(
        surface=_effective_surface(),
        client_name=_effective_client_name(),
        pop_state_path=pop.pop_state_path(),
    )

    for attempt in range(2):
        try:
            return await refresh_token_pair(api_url, refresh_token, **kwargs)
        except TerminalAuthError as exc:
            raise NotLoggedInError(
                "session expired - " + SIGN_IN_HINT,
                status_code=exc.status_code,
                code=exc.code,
            ) from exc
        except TransientAuthError as exc:
            code = (getattr(exc, "code", None) or "").strip().lower()
            if exc.status_code == 401 and code in pop.POP_MISMATCH_CODES:
                if attempt == 0:
                    _, changed = pop.reload_identity()
                    if changed:
                        continue
                # Refresh token is bound to a different device/key than our on-disk pop.json:
                # raise NotLoggedInError (a TerminalAuthError) so TokenManager checks sibling
                # credentials and marks this token refused instead of hanging in a 401 loop.
                raise NotLoggedInError(
                    f"session device mismatch ({code}) - " + SIGN_IN_HINT,
                    status_code=401,
                    code=code,
                ) from exc
            if exc.status_code == 401 and code in pop.POP_RETRYABLE_CODES and attempt == 0:
                pop.load_or_create_identity()
                continue
            raise


async def _dispatch_refresh(api_url: str, refresh_token: str) -> dict:
    return await _refresh(api_url, refresh_token)


def _dispatch_lock_acquire(_lock_file: Path, wait: float):
    return _machine_lock(wait)


def _dispatch_lock_release(fd) -> None:
    _machine_unlock(fd)


_token_manager = TokenManager(
    store=_store,
    refresh_fn=_dispatch_refresh,
    lock_acquire=_dispatch_lock_acquire,
    lock_release=_dispatch_lock_release,
)


async def ensure_access_token(
    cfg,
    force: bool = False,
    *,
    stale_access_token: str | None = None,
) -> str:
    """Return a valid access token via the canonical single-flight SDK TokenManager."""
    _token_manager.skew_s = float(_REFRESH_SKEW)
    _token_manager.sibling_retry_delay_s = float(_SIBLING_RETRY_DELAY_S)
    _token_manager.surface = _effective_surface()
    _token_manager.client_name = _effective_client_name()
    try:
        return await _token_manager.ensure_access_token(
            cfg.api_url,
            force=force,
            stale_access_token=stale_access_token,
        )
    except NotLoggedInError:
        raise
    except TerminalAuthError as exc:
        prefix = "not logged in" if exc.code == "not_logged_in" else "session expired"
        raise NotLoggedInError(
            f"{prefix} - {SIGN_IN_HINT}",
            status_code=exc.status_code,
            code=exc.code,
        ) from exc


# ── Device-authorization-grant login (RFC 8628) ───────────────────────────────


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
    return {
        "client_kind": "cli",
        "device_name": clip(device, 80),
        "os_name": clip(os_name, 40),
        "os_version": clip(os_version, 40),
        "app_version": clip(app_version, 40),
    }


def _json_or_none(resp) -> dict | None:
    """The answer's JSON object, or None when the body is empty, not JSON or not an object."""
    try:
        data = resp.json() if resp.content else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


async def login_device(cfg, *, on_prompt=None, open_browser: bool = True) -> str:
    """Log in via the device-authorization grant; returns the logged-in email."""
    show = on_prompt or _default_prompt
    verifier, challenge = gen_pkce()
    from . import pop

    device_id = pop.get_device_id()
    proto_headers = {
        "X-Imperal-Device-Id": device_id,
        "X-Imperal-Surface": _effective_surface(),
        "X-Imperal-Auth-Protocol": AUTH_PROTOCOL_VERSION,
    }

    user_agent = _effective_client_name()
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": user_agent}) as cli:
        try:
            resp = await cli.post(
                f"{cfg.api_url}/v1/auth/cli/device/authorize",
                headers=proto_headers,
                json={
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "device_id": device_id,
                    **client_info(),
                },
            )
        except (httpx.HTTPError, OSError) as exc:
            raise RuntimeError(
                f"could not reach {cfg.api_url} to start the sign-in ({type(exc).__name__}) "
                "-- check the connection and try again"
            ) from exc
        start = _json_or_none(resp) if resp.status_code == 200 else None
        if not start or "device_code" not in start:
            raise RuntimeError(
                f"could not start login: {resp.status_code} {resp.text[:200]} -- try again in a minute"
            )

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
                        **proto_headers,
                        **pop.pop_headers("POST", "/v1/auth/cli/device/token", token_body),
                    },
                )
            except httpx.HTTPError:
                await asyncio.sleep(interval)
                continue
            data = _json_or_none(poll)
            if data is None or poll.status_code == 429 or poll.status_code >= 500:
                await asyncio.sleep(interval)
                continue
            if poll.status_code == 200 and data.get("access_token"):
                tok = data
                break
            if poll.status_code == 200:
                if data.get("error") == "slow_down":
                    interval += _SLOW_DOWN_BUMP
                await asyncio.sleep(interval)
                continue
            err = data.get("error") or data.get("detail") or f"http {poll.status_code}"
            if err == "access_denied":
                raise RuntimeError("login was declined in the browser.")
            if err == "expired_token":
                raise RuntimeError("login expired — re-run the command to try again.")
            raise RuntimeError(f"login failed: {err}")

    save_creds(
        {
            "access_token": tok["access_token"],
            "refresh_token": tok["refresh_token"],
            "access_expires_at": time.time() + int(tok.get("expires_in", 900)),
        }
    )
    try:
        return await _whoami_email(cfg.api_url, tok["access_token"])
    except (httpx.HTTPError, OSError):
        return "(unknown)"


async def _whoami_email(api_url: str, access_token: str) -> str:
    from . import pop

    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": _effective_client_name()}) as cli:
        resp = await cli.get(
            f"{api_url}/v1/auth/me",
            headers=pop.auth_headers(access_token, "GET", "/v1/auth/me"),
        )
    if resp.status_code == 200:
        return resp.json().get("email", "(unknown)")
    return "(unknown)"


async def logout(cfg) -> None:
    """Revoke the stored refresh token (best-effort), then delete local creds & refusal marker."""
    from . import pop

    creds = load_creds()
    if creds and creds.get("refresh_token"):
        try:
            logout_body = json.dumps(
                {"refresh_token": creds["refresh_token"]},
                separators=(",", ":"),
            ).encode("utf-8")
            async with httpx.AsyncClient(timeout=20, headers={"User-Agent": _effective_client_name()}) as cli:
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
    _store.clear()


# ── Sign-in an agent runs (the MCP `login` tool) ──────────────────────────────


class AgentLogin:
    """One device-grant sign-in at a time for a running server."""

    PROMPT_WAIT_S = 20.0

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
            "ok": True,
            "status": "waiting_for_user",
            "user_code": p.get("user_code"),
            "verification_uri": p.get("verification_uri"),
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
                return {
                    "ok": False,
                    "status": "failed",
                    "error": str(exc)[:300],
                    "next": "Call `login` again to start a new sign-in.",
                }
            return {"ok": True, "status": "signed_in", "email": task.result()}
        if task is not None:
            return self._waiting()
        if self.signed_in() and not again:
            return {
                "ok": True,
                "status": "signed_in",
                "next": "Already signed in. If a tool says the session expired, call `login` with again=true.",
            }
        return await self._start()

    async def _start(self) -> dict:
        loop = asyncio.get_running_loop()
        shown: asyncio.Future = loop.create_future()

        def on_prompt(user_code: str, verification_uri: str, verification_uri_complete: str) -> None:
            self._prompt = {
                "user_code": user_code,
                "verification_uri": verification_uri,
                "verification_uri_complete": verification_uri_complete,
            }
            if not shown.done():
                shown.set_result(True)

        self._prompt = None
        self._task = loop.create_task(self._login(self._cfg_factory(), on_prompt=on_prompt, open_browser=False))
        done, _ = await asyncio.wait(
            {shown, self._task},
            timeout=self.PROMPT_WAIT_S,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if shown in done:
            return self._waiting()
        if self._task in done:
            return await self()
        self._task.cancel()
        self._task = None
        return {
            "ok": False,
            "status": "failed",
            "error": "the sign-in service did not answer in time",
            "next": "Call `login` again in a minute.",
        }
