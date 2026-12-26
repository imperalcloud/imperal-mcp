from __future__ import annotations

import os
import re
import time
from typing import Any

import httpx

from .config import Config

_SYNC_AUTH_BACKOFF_BASE_S = 60.0
_SYNC_AUTH_BACKOFF_MAX_S = 3600.0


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
        self._sync_auth_creds_sig: tuple[int, int] | None = None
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

    async def _request(self, method: str, path: str, *, json: Any = None, params: dict | None = None,
                       timeout: float = 60) -> Any:
        from .pop import async_pop_request_hook, client_meta_headers

        is_code_sync = path.startswith("/v1/memory/code/sync")
        if is_code_sync and self._sync_auth_backoff_until > 0.0:
            now_mono = time.monotonic()
            if now_mono < self._sync_auth_backoff_until:
                cur_sig = _creds_file_sig()
                if cur_sig == self._sync_auth_creds_sig:
                    raise ImperalError(
                        f"{method} {path} -> 401: code sync paused after auth failure (re-login to resume)",
                        status_code=401,
                    )
                # Credentials file changed on disk (re-login) -> reset backoff immediately
                self._sync_auth_backoff_until = 0.0
                self._sync_auth_fail_count = 0
                self._sync_auth_creds_sig = None

        url = f"{self._cfg.api_url}{path}"
        ua = self._user_agent()
        base_headers = {"User-Agent": ua, **client_meta_headers(client_name=ua)}
        try:
            auth_hdrs = await self._headers()
        except ImperalAuthError:
            if is_code_sync:
                self._sync_auth_fail_count += 1
                delay = min(_SYNC_AUTH_BACKOFF_MAX_S, _SYNC_AUTH_BACKOFF_BASE_S * (2 ** min(self._sync_auth_fail_count - 1, 6)))
                self._sync_auth_backoff_until = time.monotonic() + delay
                self._sync_auth_creds_sig = _creds_file_sig()
            raise
        headers = {**base_headers, **auth_hdrs}
        async with httpx.AsyncClient(
            timeout=timeout,
            headers={"User-Agent": ua},
            event_hooks={"request": [async_pop_request_hook]},
        ) as cli:
            resp = await cli.request(method, url, json=json, params=params, headers=headers)
            if resp.status_code == 401 and self._force_refresh is not None:
                stale_tok = self._extract_bearer(auth_hdrs)
                try:
                    fresh_auth = await self._force_refresh_headers(stale_tok)
                except ImperalAuthError:
                    if is_code_sync:
                        self._sync_auth_fail_count += 1
                        delay = min(_SYNC_AUTH_BACKOFF_MAX_S, _SYNC_AUTH_BACKOFF_BASE_S * (2 ** min(self._sync_auth_fail_count - 1, 6)))
                        self._sync_auth_backoff_until = time.monotonic() + delay
                        self._sync_auth_creds_sig = _creds_file_sig()
                    raise
                if fresh_auth:
                    retry_headers = {**base_headers, **fresh_auth}
                    resp = await cli.request(method, url, json=json, params=params, headers=retry_headers)
        if resp.status_code == 401 and is_code_sync:
            self._sync_auth_fail_count += 1
            delay = min(_SYNC_AUTH_BACKOFF_MAX_S, _SYNC_AUTH_BACKOFF_BASE_S * (2 ** min(self._sync_auth_fail_count - 1, 6)))
            self._sync_auth_backoff_until = time.monotonic() + delay
            self._sync_auth_creds_sig = _creds_file_sig()
        elif resp.status_code < 400 and self._sync_auth_fail_count:
            self._sync_auth_fail_count = 0
            self._sync_auth_backoff_until = 0.0
            self._sync_auth_creds_sig = None
        if resp.status_code >= 400:
            raise ImperalError(f"{method} {path} -> {resp.status_code}: {resp.text[:300]}", status_code=resp.status_code)
        return resp.json()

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
