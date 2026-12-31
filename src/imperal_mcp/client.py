from __future__ import annotations

import os
import re
import time
from typing import Any

import httpx

from .config import Config

_SYNC_AUTH_BACKOFF_BASE_S = 60.0
_SYNC_AUTH_BACKOFF_MAX_S = 3600.0
_SYNC_PLAN_CURRENT_TTL_S = 60.0

LANE_HEADER = "X-Imperal-Lane"
_VALID_LANES = ("control", "interactive", "data", "background")
_LANE_INT_MAP = {0: "control", 1: "interactive", 2: "data", 3: "background"}


def resolve_transport_lane(method: str, path: str, lane: Any = None) -> str:
    """Resolve canonical lowercase ``X-Imperal-Lane`` header value (Master Spec v1.1 §3.2).

    Uses ``imperal_sdk.TransportLane`` / ``normalize_transport_lane`` when available
    (``imperal-sdk>=6.23.0``), falling back to the exact same canonical wire values
    ``control | interactive | data | background``.
    """
    if lane is not None:
        try:
            from imperal_sdk._gateway import normalize_transport_lane
            resolved = normalize_transport_lane(lane)
            if resolved is not None:
                return resolved.wire_name
        except ImportError:
            if isinstance(lane, bool):
                raise ValueError(f"Invalid transport lane: {lane!r}")
            if isinstance(lane, int) and lane in _LANE_INT_MAP:
                return _LANE_INT_MAP[lane]
            if isinstance(lane, str):
                low = lane.strip().lower()
                if low in _VALID_LANES:
                    return low
                if low.isdigit() and int(low) in _LANE_INT_MAP:
                    return _LANE_INT_MAP[int(low)]
            raise ValueError(f"Invalid transport lane: {lane!r}")

    clean_path = (path or "").split("?", 1)[0]
    if (
        clean_path.startswith("/v1/auth/")
        or clean_path == "/v1/client/config"
        or clean_path.startswith("/v1/agent/sessions/")
        or clean_path == "/v1/memory/frame/gate"
    ):
        return "control"
    if clean_path.startswith("/v1/memory/code/sync"):
        return "background"
    if (
        clean_path.startswith("/v1/memory/code/")
        or clean_path.startswith("/v1/files/")
        or clean_path == "/v1/extensions/file-reader/call"
    ):
        return "data"
    if (
        clean_path.startswith("/v1/memory/frame")
        or clean_path.startswith("/v1/extensions/")
        or clean_path.startswith("/v1/developer/")
        or clean_path.startswith("/v1/marketplace/")
    ):
        return "interactive"
    if clean_path.startswith("/v1/memory/"):
        return "data"
    return "interactive"


def _sync_meta_key(meta: Any) -> tuple[str, str, str, str, str, str] | None:
    """Stable repo/state fingerprint matching a code/sync/plan to its immediate code/sync/apply."""
    if not isinstance(meta, dict):
        return None
    return (
        str(meta.get("root") or ""),
        str(meta.get("machine_label") or ""),
        str(meta.get("git_remote") or ""),
        str(meta.get("git_commit") or ""),
        str(meta.get("git_branch") or ""),
        str(meta.get("partial_reason") or ""),
    )


def _is_empty_sync_apply(payload: Any) -> bool:
    """True when a /v1/memory/code/sync/apply body carries no file/blob/link mutations."""
    if not isinstance(payload, dict):
        return False
    for key in ("files", "blobs", "removed", "configs", "chunks", "measured"):
        if payload.get(key):
            return False
    meta = payload.get("meta")
    if isinstance(meta, dict):
        if meta.get("defer_links") or meta.get("relink") == "all":
            return False
    return True


def _creds_file_sig() -> tuple[int, int] | None:
    """Return (mtime_ns, size) of Imperal credentials file to detect re-login."""
    candidates = [
        os.environ.get("IMPERAL_CREDENTIALS_PATH", ""),
        os.path.expanduser("~/.config/imperal/credentials.json"),
        os.path.expanduser("~/.imperal/credentials.json"),
    ]
    for p in candidates:
        if not p:
            continue
        try:
            st = os.stat(p)
            return (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            continue
    return None


# Upload ceilings. The gateway's /v1/extensions/ location accepts a 40MB body
# and base64 inflates bytes by 4/3, so ~28MB of real file is the honest limit.
# Checked client-side so the user gets a number instead of an opaque 413 after
# waiting for the entire body to upload.
_UPLOAD_MAX_BYTES = 28 * 1024 * 1024
# Tens of megabytes, plus the engine ingest behind the call, do not fit in the
# 60s that is generous for a JSON request.
_UPLOAD_TIMEOUT_S = 300.0


class ImperalAuthError(RuntimeError):
    pass


class ImperalError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class ImperalClient:
    def __init__(self, cfg: Config, token_provider=None):
        self._cfg = cfg
        self._imperal_id: str | None = None
        self._force_refresh = None
        self._sync_auth_backoff_until: float = 0.0
        self._sync_auth_fail_count: int = 0
        self._sync_auth_creds_sig: Any = None
        self._sync_plan_current: dict[tuple[str, ...], tuple[float, str]] = {}
        if token_provider is not None:
            self._token_provider = token_provider
            self._force_refresh = getattr(token_provider, "force_refresh", None)
        elif cfg.token:
            async def _static() -> str:
                return cfg.token
            self._token_provider = _static
        else:
            from . import auth

            async def _stored():
                return await auth.ensure_access_token(cfg)

            async def _stored_force_refresh(stale_access_token: str | None = None) -> str:
                return await auth.ensure_access_token(
                    cfg, force=True, stale_access_token=stale_access_token
                )

            self._token_provider = _stored
            self._force_refresh = _stored_force_refresh

    async def _headers(self) -> dict[str, str]:
        from .pop import bearer_headers

        token = await self._token_provider()
        if not token:
            raise ImperalAuthError("no Imperal token — run `imperal-mcp login` or set IMPERAL_TOKEN")
        return bearer_headers(token)

    async def _force_refresh_headers(self, stale_access_token: str | None = None) -> dict[str, str] | None:
        """Single-flight forced token refresh for 401 retry; returns fresh Bearer headers or None."""
        if self._force_refresh is None:
            return None
        from .pop import bearer_headers

        try:
            token = await self._force_refresh(stale_access_token)
        except TypeError:
            token = await self._force_refresh()
        if not token:
            raise ImperalAuthError("no Imperal token — run `imperal-mcp login` or set IMPERAL_TOKEN")
        return bearer_headers(token)

    @staticmethod
    def _extract_bearer(headers: dict[str, str]) -> str | None:
        for k, v in (headers or {}).items():
            if k.lower() == "authorization" and isinstance(v, str) and v.lower().startswith("bearer "):
                tok = v[7:].strip()
                return tok or None
        return None

    @staticmethod
    def _user_agent() -> str:
        from . import auth

        return auth._effective_client_name()

    def _auth_state_sig(self) -> tuple[tuple[int, int] | None, tuple[str, int, int, int] | None]:
        from .pop import pop_state_sig

        return (_creds_file_sig(), pop_state_sig())

    def _record_sync_auth_failure(self) -> None:
        self._sync_auth_fail_count += 1
        delay = min(_SYNC_AUTH_BACKOFF_MAX_S, _SYNC_AUTH_BACKOFF_BASE_S * (2 ** min(self._sync_auth_fail_count - 1, 6)))
        self._sync_auth_backoff_until = time.monotonic() + delay
        self._sync_auth_creds_sig = self._auth_state_sig()

    def _reset_sync_auth_backoff(self) -> None:
        self._sync_auth_fail_count = 0
        self._sync_auth_backoff_until = 0.0
        self._sync_auth_creds_sig = None

    async def _request(self, method: str, path: str, *, json: Any = None, params: dict | None = None,
                       timeout: float = 60, lane: Any = None) -> Any:
        from .auth import NotLoggedInError
        from .pop import (
            POP_MISMATCH_CODES,
            POP_RETRYABLE_CODES,
            async_pop_request_hook,
            client_meta_headers,
            extract_pop_error_code,
            reload_identity,
        )

        clean_path = (path or "").split("?", 1)[0]
        is_code_sync = clean_path.startswith("/v1/memory/code/sync")
        is_sync_plan = method.upper() == "POST" and clean_path == "/v1/memory/code/sync/plan"
        is_sync_apply = method.upper() == "POST" and clean_path == "/v1/memory/code/sync/apply"

        # Step D (diff-sync-spec-v1): when sync/plan already confirmed the repo is current
        # (current: true with nothing to upload/remove), skip the redundant empty sync/apply POST.
        if is_sync_apply and _is_empty_sync_apply(json):
            mkey = _sync_meta_key(json.get("meta") if isinstance(json, dict) else None)
            if mkey is not None:
                entry = self._sync_plan_current.pop(mkey, None)
                if entry is not None and time.monotonic() < entry[0]:
                    return {
                        "repo_key": entry[1],
                        "current": True,
                        "skipped": True,
                        "files": 0,
                        "removed": 0,
                    }

        if is_code_sync and self._sync_auth_backoff_until > 0.0:
            now_mono = time.monotonic()
            if now_mono < self._sync_auth_backoff_until:
                cur_sig = self._auth_state_sig()
                if cur_sig == self._sync_auth_creds_sig:
                    raise ImperalError(
                        f"{method} {path} -> 401: code sync paused after auth failure (re-login to resume)",
                        status_code=401,
                    )
                # Credentials or PoP identity changed on disk -> reset backoff immediately
                self._reset_sync_auth_backoff()

        url = f"{self._cfg.api_url}{path}"
        ua = self._user_agent()
        resolved_lane = resolve_transport_lane(method, path, lane)

        def _build_base_headers() -> dict[str, str]:
            return {
                "User-Agent": ua,
                LANE_HEADER: resolved_lane,
                **client_meta_headers(client_name=ua),
            }

        try:
            auth_hdrs = await self._headers()
        except (ImperalAuthError, NotLoggedInError):
            if is_code_sync:
                self._record_sync_auth_failure()
            raise
        headers = {**_build_base_headers(), **auth_hdrs}
        async with httpx.AsyncClient(
            timeout=timeout,
            headers={"User-Agent": ua},
            event_hooks={"request": [async_pop_request_hook]},
        ) as cli:
            resp = await cli.request(method, url, json=json, params=params, headers=headers)
            if resp.status_code == 401:
                pop_code = extract_pop_error_code(resp.status_code, resp.content)
                if pop_code in POP_RETRYABLE_CODES:
                    # Clock skew / nonce collision: re-sign once with fresh ts & nonce
                    retry_headers = {**_build_base_headers(), **auth_hdrs}
                    resp = await cli.request(method, url, json=json, params=params, headers=retry_headers)
                elif pop_code in POP_MISMATCH_CODES:
                    # Reload pop.json from disk in case a sibling process rotated/restored it
                    _, pop_changed = reload_identity()
                    if pop_changed:
                        retry_headers = {**_build_base_headers(), **auth_hdrs}
                        resp = await cli.request(method, url, json=json, params=params, headers=retry_headers)
            if resp.status_code == 401 and self._force_refresh is not None:
                stale_tok = self._extract_bearer(auth_hdrs)
                try:
                    fresh_auth = await self._force_refresh_headers(stale_tok)
                except (ImperalAuthError, NotLoggedInError):
                    if is_code_sync:
                        self._record_sync_auth_failure()
                    raise
                if fresh_auth:
                    # Rebuild base headers so X-Device-Id reflects any reloaded PoP identity
                    retry_headers = {**_build_base_headers(), **fresh_auth}
                    resp = await cli.request(method, url, json=json, params=params, headers=retry_headers)
        if resp.status_code == 401 and is_code_sync:
            self._record_sync_auth_failure()
        elif resp.status_code < 400 and self._sync_auth_fail_count:
            self._reset_sync_auth_backoff()
        if resp.status_code >= 400:
            raise ImperalError(f"{method} {path} -> {resp.status_code}: {resp.text[:300]}", status_code=resp.status_code)
        data = resp.json()
        if is_sync_plan and isinstance(data, dict):
            mkey = _sync_meta_key(json.get("meta") if isinstance(json, dict) else None)
            if mkey is not None:
                is_current = (
                    data.get("current") is True
                    and not data.get("need")
                    and not data.get("changed")
                    and not data.get("missing")
                    and not data.get("removed")
                )
                if is_current:
                    self._sync_plan_current[mkey] = (
                        time.monotonic() + _SYNC_PLAN_CURRENT_TTL_S,
                        str(data.get("repo_key") or ""),
                    )
                else:
                    self._sync_plan_current.pop(mkey, None)
        return data

    async def whoami(self) -> str:
        if self._imperal_id is None:
            data = await self._request("GET", "/v1/auth/me")
            self._imperal_id = data.get("imperal_id") or data.get("id")
            if not self._imperal_id:
                raise ImperalError("GET /v1/auth/me did not return imperal_id")
        return self._imperal_id

    def _derive_handle(self, imperal_id: str) -> str:
        """Derive a valid, unique developer handle from the (unique) imperal_id.
        Guaranteed to satisfy the gateway handle pattern
        ^[a-z0-9][a-z0-9_-]{1,28}[a-z0-9]$ (3-30 chars)."""
        h = re.sub(r"[^a-z0-9_-]", "", imperal_id.lower())
        h = re.sub(r"^[^a-z0-9]+", "", h)
        h = re.sub(r"[^a-z0-9]+$", "", h)
        if len(h) < 3:
            h = f"dev-{h}" if h else "dev-user"
        h = h[:30]
        h = re.sub(r"[^a-z0-9]+$", "", h)  # [:30] must still end alphanumeric
        return h or "dev-user"

    async def _try_register(self, nickname: str) -> bool:
        """POST /v1/developer/register at the free explorer tier. Returns True if
        registered OR already-registered; False on a handle collision/reservation
        (caller may retry with another handle)."""
        try:
            await self._request("POST", "/v1/developer/register",
                                json={"tier": "explorer", "nickname": nickname})
            return True
        except ImperalError as e:
            msg = str(e).lower()
            if e.status_code == 400 and "already registered" in msg:
                return True
            if e.status_code == 400 and ("taken" in msg or "reserved" in msg or "invalid nickname" in msg):
                return False
            raise

    async def ensure_registered(self) -> None:
        """Idempotently ensure the caller is a registered developer (free
        `explorer` tier). No-op if already registered. Auto-derives a valid
        unique handle from imperal_id (the user can rename it later in the panel)."""
        uid = await self.whoami()
        handle = self._derive_handle(uid)
        if await self._try_register(handle):
            return
        alt = (handle[:24] + "-" + re.sub(r"[^a-z0-9]", "", uid.lower())[-4:])[:30]
        if await self._try_register(alt):
            return
        raise ImperalError(
            "could not auto-register you as a developer (free explorer tier); "
            "register manually in the Imperal panel, then retry")

    async def ensure_app(self, app_id: str, display_name: str) -> None:
        """Ensure the caller's developer app row exists. Idempotent:
        (1) auto-register the caller as a developer (free explorer),
        (2) get-or-create the app (GET first; create only if 404)."""
        await self.ensure_registered()
        try:
            await self.get_app(app_id)
            return  # already exists
        except ImperalError as e:
            if e.status_code != 404:
                raise  # a real error — surface it
        # 404 → create
        try:
            await self._request("POST", "/v1/developer/apps", json={
                "app_id": app_id,
                "display_name": display_name or app_id,
                "git_url": f"https://imperal.io/ir-apps/{app_id}",
            })
        except ImperalError as e:
            msg = str(e).lower()
            if e.status_code == 409 or "already in use" in msg or "exists" in msg:
                return  # create-race: app appeared between GET and POST — fine
            raise

    async def _dev_call(self, function: str, params: dict) -> dict:
        uid = await self.whoami()
        return await self._request("POST", "/v1/extensions/developer/call", json={
            "user_id": uid, "tenant_id": "default", "function": function, "params": params,
        })

    async def deploy_ir(self, app_id: str, ir_dict: dict) -> dict:
        return await self._dev_call("deploy_ir", {"app_id": app_id, "ir_dict": ir_dict})

    async def smoke_ir(self, ir_dict: dict, function: str, args: dict) -> dict:
        return await self._dev_call("smoke_ir", {"ir_dict": ir_dict, "function": function, "args": args})

    async def list_apps(self) -> list[dict]:
        return await self._request("GET", "/v1/developer/apps")

    async def get_app(self, app_id: str) -> dict:
        return await self._request("GET", f"/v1/developer/apps/{app_id}")

    async def get_marketplace_app(self, app_id: str) -> dict:
        """Fetch app manifest from the marketplace catalog. Returns {} on 404/error."""
        try:
            return await self._request("GET", f"/v1/marketplace/apps/{app_id}")
        except ImperalError:
            return {}

    async def run_tool(self, app_id: str, function: str, params: dict) -> dict:
        uid = await self.whoami()
        return await self._request("POST", f"/v1/extensions/{app_id}/call", json={
            "user_id": uid, "tenant_id": "default", "function": function, "params": params,
        })

    async def upload_file(self, path: str, *, name: str | None = None) -> dict:
        """Send a LOCAL file into File Reader and return its ids.

        Why this lives in the client and not in the agent: the bytes must never
        travel through the model. A step that inlines a megabyte of base64 is
        truncated by the provider before it is ever sent, so the upload fails in
        a way that looks like the file simply vanished. Here the bytes go
        disk -> gateway directly, and only ids come back.

        The gateway takes it from there (app/files/offload.py): anything at or
        above ~1MB is shipped into the document engine and replaced by a tiny
        {document_id, content_hash} reference, so the file does not ride inside
        extension call payloads either.

        Returns {file_id, document_id, filename, size_bytes, status}. The
        document_id is the one that matters for PLACING the file: pass it as
        {"document_id": N} in any extension's params and the gateway inflates
        it back into real bytes on the way in (app/files/inflate.py).
        """
        import base64 as _b64
        import mimetypes as _mt
        import os as _os

        p = _os.path.expanduser(path)
        if not _os.path.isfile(p):
            raise ImperalError(f"no such file: {path}")
        size = _os.path.getsize(p)
        if size > _UPLOAD_MAX_BYTES:
            raise ImperalError(
                f"{_os.path.basename(p)} is {size / 1_048_576:.1f}MB; the per-file "
                f"upload ceiling is {_UPLOAD_MAX_BYTES / 1_048_576:.0f}MB"
            )
        with open(p, "rb") as fh:
            raw = fh.read()
        filename = name or _os.path.basename(p)
        mime = _mt.guess_type(filename)[0] or "application/octet-stream"

        uid = await self.whoami()
        body = {
            "user_id": uid, "tenant_id": "default", "function": "receive_files",
            "params": {"files": [{
                "data_base64": _b64.b64encode(raw).decode(),
                "name": filename, "mime_type": mime, "size": size,
            }]},
        }
        out = await self._request("POST", "/v1/extensions/file-reader/call",
                                  json=body, timeout=_UPLOAD_TIMEOUT_S)
        data = (out or {}).get("data") or {}
        items = data.get("items") or []
        rejected = data.get("rejected") or []
        if not items:
            # Fail loud: a silent empty result here becomes an empty attachment
            # three steps later, with nothing pointing back at the upload.
            why = ""
            if rejected:
                first = rejected[0]
                why = (f": {first.get('reason') or first}" if isinstance(first, dict)
                       else f": {first}")
            raise ImperalError(f"upload of {filename} was not accepted{why}")
        it = dict(items[0])
        it.setdefault("filename", filename)
        it.setdefault("size_bytes", size)
        if it.get("document_id") in (None, ""):
            # live 2026-11-13: document_id came back null, and the tool tells the agent to place the file by it -- an
            # attachment would silently go nowhere. Say so now, with what File Reader did report.
            if str(it.get("status") or "").lower() == "failed":
                raise ImperalError(f"upload of {filename} failed in File Reader: {it.get('error') or it}")
            it["document_id_missing"] = ("File Reader stored the file (file_id above) but returned no document_id; "
                                         "it cannot be placed into another app by reference yet")
        return it

    async def operate(self, app_id: str, function: str, params: dict,
                      confirmation_bypassed: bool = False) -> dict:
        """Run a write/destructive tool via the guarded /operate endpoint.
        Returns the kernel {kind: "tool_result"|"confirmation", ...} dict verbatim."""
        uid = await self.whoami()
        return await self._request("POST", f"/v1/extensions/{app_id}/operate", json={
            "user_id": uid, "tenant_id": "default", "function": function,
            "params": params or {}, "confirmation_bypassed": confirmation_bypassed,
        })
