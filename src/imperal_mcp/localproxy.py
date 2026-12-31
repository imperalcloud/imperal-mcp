"""The running MCP server as the hooks' door to the gateway (frame pipeline, 2026-12-05).

A hook is a new process per event: every gateway call paid a new TLS handshake -- about 1 s from a laptop, while the
kernel's own work behind a P0 frame or a pre-call check is 0.04-0.35 s (measured live). The MCP server lives for the
whole shell session, so it keeps ONE keep-alive connection to the gateway and lends it to the hooks over a unix socket
only this user can open (``<spool>/gw-<shell pid>.sock``, mode 0600, in the 0700 spool folder). One request is one JSON
line each way. The server signs the requests with the user's own stored sign-in, exactly as the hook would; only the
user's gateway is reached and only its ``/v1/`` paths. No socket (an older server, Windows, a server not started yet):
the hook calls the gateway itself, as before.
"""
from __future__ import annotations

import asyncio
import atexit
import contextlib
import json
import os
import socket
import threading
from typing import Any

MAX_LINE = 16 * 1024 * 1024          # a frame request carries up to 300 KB of exchange; answers up to a few hundred KB
SOCKET_PATH_MAX = 100                # AF_UNIX path limit (macOS: 104 bytes)
_METHODS = {"GET", "POST", "DELETE", "PUT", "PATCH"}


class ProxyUnavailable(Exception):
    """No server lends its connection here: call the gateway directly."""


def socket_path(pid: int) -> str:
    from .hooks import spool_dir
    return os.path.join(spool_dir(), f"gw-{int(pid)}.sock")


# ── the server side ──────────────────────────────────────────────────────────────────────────────────────────────────

class _Door:
    def __init__(self, client):
        self._client = client               # ImperalClient: its token provider signs, its config names the gateway
        self._http = None

    async def _get_http(self):
        if self._http is None:
            import httpx
            from . import auth
            from .pop import async_pop_request_hook
            self._http = httpx.AsyncClient(
                timeout=None,
                headers={"User-Agent": auth._effective_client_name()},
                limits=httpx.Limits(max_keepalive_connections=8),
                event_hooks={"request": [async_pop_request_hook]},
            )
        return self._http

    async def handle(self, req: dict) -> dict:
        method = str(req.get("method") or "").upper()
        path = str(req.get("path") or "")
        if method not in _METHODS or not path.startswith("/v1/") or "://" in path or "\n" in path:
            return {"ok": False, "status": 400, "error": "the local door serves the user's gateway /v1/ paths only"}
        timeout = float(req.get("timeout") or 60)
        from . import auth
        from .client import LANE_HEADER, resolve_transport_lane
        from .pop import (
            POP_MISMATCH_CODES,
            POP_RETRYABLE_CODES,
            client_meta_headers,
            extract_pop_error_code,
            reload_identity,
        )
        ua = auth._effective_client_name()
        try:
            lane_val = resolve_transport_lane(method, path, req.get("lane"))
        except ValueError as exc:
            return {"ok": False, "status": 400, "error": str(exc)}

        def _build_base_headers() -> dict[str, str]:
            return {
                "User-Agent": ua,
                LANE_HEADER: lane_val,
                **client_meta_headers(client_name=ua),
            }

        try:
            auth_headers = await self._client._headers()
        except Exception as exc:
            return {"ok": False, "status": 401, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        headers = {**_build_base_headers(), **(auth_headers or {})}
        http = await self._get_http()
        url = f"{self._client._cfg.api_url}{path}"
        try:
            resp = await http.request(method, url, json=req.get("json"),
                                      params=req.get("params"), headers=headers, timeout=timeout)
        except Exception as exc:
            return {"ok": False, "status": None, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        if resp.status_code == 401:
            pop_code = extract_pop_error_code(resp.status_code, resp.content)
            if pop_code in POP_RETRYABLE_CODES:
                retry_headers = {**_build_base_headers(), **(auth_headers or {})}
                try:
                    resp = await http.request(method, url, json=req.get("json"),
                                              params=req.get("params"), headers=retry_headers, timeout=timeout)
                except Exception as exc:
                    return {"ok": False, "status": None, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            elif pop_code in POP_MISMATCH_CODES:
                _, pop_changed = reload_identity()
                if pop_changed:
                    retry_headers = {**_build_base_headers(), **(auth_headers or {})}
                    try:
                        resp = await http.request(method, url, json=req.get("json"),
                                                  params=req.get("params"), headers=retry_headers, timeout=timeout)
                    except Exception as exc:
                        return {"ok": False, "status": None, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        if resp.status_code == 401:
            force_fn = getattr(self._client, "_force_refresh_headers", None)
            if callable(force_fn):
                stale_tok = None
                for k, v in (headers or {}).items():
                    if k.lower() == "authorization" and isinstance(v, str) and v.lower().startswith("bearer "):
                        stale_tok = v[7:].strip() or None
                        break
                try:
                    fresh_headers = await force_fn(stale_tok)
                except Exception as exc:
                    return {"ok": False, "status": 401, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
                if fresh_headers:
                    retry_headers = {**_build_base_headers(), **fresh_headers}
                    try:
                        resp = await http.request(method, url, json=req.get("json"),
                                                  params=req.get("params"), headers=retry_headers, timeout=timeout)
                    except Exception as exc:
                        return {"ok": False, "status": None, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        if resp.status_code >= 400:
            return {"ok": False, "status": resp.status_code,
                    "error": f"{method} {path} -> {resp.status_code}: {resp.text[:300]}"}
        try:
            return {"ok": True, "data": resp.json()}
        except ValueError:
            return {"ok": True, "data": None}

    async def serve_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await reader.readline()
            try:
                req = json.loads(line or b"{}")
                out = await self.handle(req if isinstance(req, dict) else {})
            except ValueError:
                out = {"ok": False, "status": 400, "error": "not a JSON line"}
            writer.write(json.dumps(out, ensure_ascii=False, default=str).encode("utf-8") + b"\n")
            await writer.drain()
        except Exception:
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()


def start(client, pid: int | None = None) -> str:
    """Lend this server's gateway connection to the hooks of the shell that started it; the socket path, or "" when
    it cannot be opened here (the hooks then call the gateway themselves). Never raises."""
    try:
        if not hasattr(socket, "AF_UNIX"):
            return ""
        path = socket_path(pid or os.getppid())
        if len(path.encode("utf-8")) > SOCKET_PATH_MAX:
            return ""
        folder = os.path.dirname(path)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)                   # a stale socket of an earlier server of this shell
        door = _Door(client)
        ready = threading.Event()

        def run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def main() -> None:
                old = os.umask(0o177)
                try:
                    server = await asyncio.start_unix_server(door.serve_conn, path=path, limit=MAX_LINE)
                finally:
                    os.umask(old)
                with contextlib.suppress(OSError):
                    os.chmod(path, 0o600)
                ready.set()
                async with server:
                    await server.serve_forever()
            try:
                loop.run_until_complete(main())
            except Exception:
                ready.set()

        threading.Thread(target=run, name="imperal-local-door", daemon=True).start()
        ready.wait(5.0)
        if not os.path.exists(path):
            return ""
        atexit.register(lambda: os.path.exists(path) and os.remove(path))
        return path
    except Exception:
        return ""


# ── the hook side ────────────────────────────────────────────────────────────────────────────────────────────────────

def request(method: str, path: str, body: Any = None, timeout: float = 60.0, pids: list | None = None,
            lane: Any = None) -> Any:
    """The gateway's answer through the shell's running MCP server; ProxyUnavailable when none lends its connection
    (the caller then calls the gateway itself). A gateway error comes back as ImperalError with its status code."""
    from .client import ImperalError
    if not hasattr(socket, "AF_UNIX"):
        raise ProxyUnavailable("no unix sockets here")
    if pids is None:
        from .hooks import _shell_pids
        pids = _shell_pids()
    req_obj: dict[str, Any] = {"method": method, "path": path, "json": body, "timeout": timeout}
    if lane is not None:
        req_obj["lane"] = lane
    line = json.dumps(req_obj, ensure_ascii=False, default=str).encode("utf-8") + b"\n"
    for pid in pids:
        sock_path = socket_path(pid)
        if not os.path.exists(sock_path):
            continue
        try:
            st = os.stat(sock_path)
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                continue                      # only this user's own server
        except OSError:
            continue
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(min(2.0, timeout))
            s.connect(sock_path)
        except OSError:
            s.close()
            continue                          # a stale socket: the next pid, or the direct call
        try:
            s.settimeout(timeout + 5.0)
            s.sendall(line)
            chunks = []
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if chunk.endswith(b"\n"):
                    break
        except OSError as exc:
            # the request is out: never sent again directly (it may have run -- a record, an ack); the caller's own
            # failure path applies, as for a gateway that did not answer
            raise ImperalError(f"the local door broke mid-request: {exc}", status_code=None) from exc
        finally:
            s.close()
        try:
            out = json.loads(b"".join(chunks) or b"{}")
        except ValueError as exc:
            raise ImperalError("the local door answered no JSON", status_code=None) from exc
        if out.get("ok"):
            return out.get("data")
        raise ImperalError(str(out.get("error") or "the gateway refused"), status_code=out.get("status"))
    raise ProxyUnavailable("no running server of this shell lends its connection")
