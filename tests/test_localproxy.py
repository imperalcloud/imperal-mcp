"""The running MCP server lends its keep-alive gateway connection to the hooks over a unix socket (2026-12-05)."""
import os
import shutil
import stat
import tempfile

import httpx
import pytest

from imperal_mcp import localproxy as L
from imperal_mcp.client import ImperalError

pytestmark = pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX"), reason="unix sockets only")


class _Cfg:
    api_url = "https://gw.example"


class _Client:
    _cfg = _Cfg()

    async def _headers(self):
        return {"Authorization": "Bearer t"}


@pytest.fixture
def short_spool(monkeypatch):
    d = tempfile.mkdtemp(prefix="imp", dir="/tmp")      # AF_UNIX paths are short; pytest's tmp_path is not
    monkeypatch.setenv("IMPERAL_MCP_SPOOL", d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _mock(monkeypatch, handler):
    async def _get_http(self):
        if self._http is None:
            self._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return self._http
    monkeypatch.setattr(L._Door, "_get_http", _get_http)


def test_a_hook_reaches_the_gateway_through_the_server_s_socket(short_spool, monkeypatch):
    seen = []

    def handler(req):
        seen.append((req.method, str(req.url), req.headers.get("authorization")))
        if req.url.path == "/v1/memory/frame":
            return httpx.Response(200, json={"frame": "P0", "tier": "p0"})
        return httpx.Response(404, text="no route")
    _mock(monkeypatch, handler)
    path = L.start(_Client(), pid=4242)
    assert path and os.path.exists(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600                    # only this user opens it
    assert L.request("POST", "/v1/memory/frame", {"tier": "p0"}, pids=[4242]) == {"frame": "P0", "tier": "p0"}
    assert seen[-1] == ("POST", "https://gw.example/v1/memory/frame", "Bearer t")
    with pytest.raises(ImperalError) as e:
        L.request("POST", "/v1/memory/frame/gate", {}, pids=[4242])
    assert e.value.status_code == 404                                       # the gateway's status reaches the hook


def test_the_door_serves_only_the_gateway_s_v1_paths(short_spool, monkeypatch):
    _mock(monkeypatch, lambda req: httpx.Response(200, json={}))
    L.start(_Client(), pid=4343)
    for bad in ("/admin", "https://evil.example/v1/x", "/v1/x\nHost: evil"):
        with pytest.raises(ImperalError) as e:
            L.request("GET", bad, pids=[4343])
        assert e.value.status_code == 400


def test_no_server_means_the_hook_calls_the_gateway_itself(short_spool):
    with pytest.raises(L.ProxyUnavailable):
        L.request("GET", "/v1/auth/me", pids=[999999])
    open(L.socket_path(888888), "w").close()                                # a stale file, nothing listening
    with pytest.raises(L.ProxyUnavailable):
        L.request("GET", "/v1/auth/me", pids=[888888])


def test_the_door_retries_once_on_401_with_stale_token(short_spool, monkeypatch):
    seen_auth: list[str] = []
    refreshed_stale: list[str | None] = []

    class _RefreshingClient:
        _cfg = _Cfg()

        async def _headers(self):
            return {"Authorization": "Bearer tok-old"}

        async def _force_refresh_headers(self, stale=None):
            refreshed_stale.append(stale)
            return {"Authorization": "Bearer tok-fresh"}

    def handler(req):
        auth_h = req.headers.get("authorization", "")
        seen_auth.append(auth_h)
        if auth_h == "Bearer tok-old":
            return httpx.Response(401, json={"detail": "expired"})
        return httpx.Response(200, json={"ok": True})

    _mock(monkeypatch, handler)
    L.start(_RefreshingClient(), pid=4444)
    assert L.request("GET", "/v1/auth/me", pids=[4444]) == {"ok": True}
    assert seen_auth == ["Bearer tok-old", "Bearer tok-fresh"]
    assert refreshed_stale == ["tok-old"]

