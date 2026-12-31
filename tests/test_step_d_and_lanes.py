"""Tests for canonical 4-lane X-Imperal-Lane headers and diff-sync Step D (skip empty apply when plan is current)."""
from __future__ import annotations

import os
import shutil
import tempfile

import httpx
import pytest
import respx

from imperal_mcp import localproxy as L
from imperal_mcp.client import (
    LANE_HEADER,
    ImperalClient,
    ImperalError,
    resolve_transport_lane,
)
from imperal_mcp.config import Config


# ── Canonical 4-lane resolution (Master Spec v1.1 §3.2) ──────────────────────


@pytest.mark.parametrize(
    "method,path,expected",
    [
        ("GET", "/v1/auth/me", "control"),
        ("POST", "/v1/auth/refresh", "control"),
        ("GET", "/v1/client/config", "control"),
        ("GET", "/v1/agent/sessions/mcp-u-1/pending-steer?reader=r1", "control"),
        ("POST", "/v1/memory/frame/gate", "control"),
        ("POST", "/v1/memory/frame", "interactive"),
        ("POST", "/v1/memory/frame/record", "interactive"),
        ("POST", "/v1/memory/frame/final", "interactive"),
        ("POST", "/v1/extensions/notes/call", "interactive"),
        ("POST", "/v1/extensions/notes/operate", "interactive"),
        ("GET", "/v1/developer/apps", "interactive"),
        ("GET", "/v1/marketplace/apps/notes", "interactive"),
        ("GET", "/v1/memory/code/repos", "data"),
        ("POST", "/v1/memory/code/search", "data"),
        ("GET", "/v1/files/f1/content", "data"),
        ("POST", "/v1/extensions/file-reader/call", "data"),
        ("POST", "/v1/memory/code/sync/plan", "background"),
        ("POST", "/v1/memory/code/sync/apply", "background"),
    ],
)
def test_resolve_transport_lane_by_path(method, path, expected):
    assert resolve_transport_lane(method, path) == expected


def test_resolve_transport_lane_explicit_overrides_and_validation():
    assert resolve_transport_lane("GET", "/v1/memory/code/repos", lane="CONTROL") == "control"
    assert resolve_transport_lane("GET", "/v1/auth/me", lane="background") == "background"
    assert resolve_transport_lane("GET", "/v1/auth/me", lane=2) == "data"
    assert resolve_transport_lane("GET", "/v1/auth/me", lane="1") == "interactive"
    with pytest.raises(ValueError):
        resolve_transport_lane("GET", "/v1/auth/me", lane="invalid-lane")
    with pytest.raises(ValueError):
        resolve_transport_lane("GET", "/v1/auth/me", lane=True)


@respx.mock
@pytest.mark.asyncio
async def test_client_sends_canonical_lane_header_and_preserves_on_401_retry():
    seen_lanes: list[str] = []
    state = {"tok": "tok-old"}

    async def provider():
        return state["tok"]

    async def force_refresh(stale_access_token=None):
        state["tok"] = "tok-fresh"
        return state["tok"]

    provider.force_refresh = force_refresh

    def _me(req: httpx.Request) -> httpx.Response:
        seen_lanes.append(req.headers.get(LANE_HEADER, ""))
        if req.headers.get("authorization") == "Bearer tok-old":
            return httpx.Response(401, json={"detail": "expired"})
        return httpx.Response(200, json={"imperal_id": "imp_u_lane"})

    respx.get("https://gw.test/v1/auth/me").mock(side_effect=_me)
    plan_route = respx.post("https://gw.test/v1/memory/code/sync/plan").mock(
        return_value=httpx.Response(200, json={"repo_key": "r1", "need": []})
    )
    search_route = respx.post("https://gw.test/v1/memory/code/search").mock(
        return_value=httpx.Response(200, json={"hits": []})
    )
    ext_route = respx.post("https://gw.test/v1/extensions/notes/call").mock(
        return_value=httpx.Response(200, json={"status": "success"})
    )

    c = ImperalClient(Config(api_url="https://gw.test", token=None), token_provider=provider)
    assert await c.whoami() == "imp_u_lane"
    assert seen_lanes == ["control", "control"]

    await c._request("POST", "/v1/memory/code/sync/plan", json={"listing": [], "meta": {}})
    assert plan_route.calls.last.request.headers[LANE_HEADER] == "background"

    await c._request("POST", "/v1/memory/code/search", json={"q": "foo"})
    assert search_route.calls.last.request.headers[LANE_HEADER] == "data"

    await c.run_tool("notes", "list_notes", {})
    assert ext_route.calls.last.request.headers[LANE_HEADER] == "interactive"

    # Explicit lane override
    await c._request("POST", "/v1/memory/code/search", json={"q": "bar"}, lane="interactive")
    assert search_route.calls.last.request.headers[LANE_HEADER] == "interactive"


@pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX"), reason="unix sockets only")
def test_localproxy_sends_canonical_lane_and_meta_headers(monkeypatch):
    d = tempfile.mkdtemp(prefix="imp", dir="/tmp")
    monkeypatch.setenv("IMPERAL_MCP_SPOOL", d)
    monkeypatch.setenv("IMPERAL_SURFACE", "mcp")
    monkeypatch.setenv("IMPERAL_CLIENT_NAME", "claude-code")
    try:
        seen: list[dict[str, str]] = []

        class _Cfg:
            api_url = "https://gw.example"

        class _RefreshingClient:
            _cfg = _Cfg()

            async def _headers(self):
                return {"Authorization": "Bearer tok-old"}

            async def _force_refresh_headers(self, stale=None):
                return {"Authorization": "Bearer tok-fresh"}

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(dict(req.headers))
            if req.headers.get("authorization") == "Bearer tok-old":
                return httpx.Response(401, json={"detail": "expired"})
            return httpx.Response(200, json={"ok": True})

        async def _get_http(self):
            if self._http is None:
                self._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            return self._http

        monkeypatch.setattr(L._Door, "_get_http", _get_http)
        L.start(_RefreshingClient(), pid=4545)

        assert L.request("POST", "/v1/memory/frame/gate", {"tool": "bash"}, pids=[4545]) == {"ok": True}
        assert len(seen) == 2
        for hdrs in seen:
            assert hdrs.get("x-imperal-lane") == "control"
            assert hdrs.get("x-surface") == "mcp"
            assert hdrs.get("x-client-name") == "claude-code"
            assert hdrs.get("x-device-id")

        # Explicit lane override through localproxy
        seen.clear()
        assert L.request("POST", "/v1/memory/frame", {"tier": "p0"}, pids=[4545], lane="data") == {"ok": True}
        assert seen[-1].get("x-imperal-lane") == "data"

        # Invalid lane rejected cleanly with 400
        with pytest.raises(ImperalError) as exc:
            L.request("POST", "/v1/memory/frame", {}, pids=[4545], lane="bogus")
        assert exc.value.status_code == 400
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ── Step D (diff-sync-spec-v1): skip empty apply when plan confirms current ──


@respx.mock
@pytest.mark.asyncio
async def test_step_d_skips_empty_apply_when_plan_returns_current_true():
    meta = {
        "machine_id": "m1",
        "root_path": "/repo/imperal-mcp",
        "git_remote": "git@github.com:imperalcloud/imperal-mcp.git",
        "git_branch": "main",
        "git_commit": "abc123",
    }
    plan_route = respx.post("https://gw.test/v1/memory/code/sync/plan").mock(
        return_value=httpx.Response(
            200,
            json={"repo_key": "rk-123", "current": True, "need": [], "removed": []},
        )
    )
    apply_route = respx.post("https://gw.test/v1/memory/code/sync/apply").mock(
        return_value=httpx.Response(200, json={"repo_key": "rk-123", "files": 0})
    )

    c = ImperalClient(Config(api_url="https://gw.test", token="tok"))
    planned = await c._request(
        "POST",
        "/v1/memory/code/sync/plan",
        json={"listing": [{"path": "a.py", "size": 10, "mtime": 1}], "meta": meta},
    )
    assert planned["current"] is True
    assert plan_route.call_count == 1

    # Immediate empty apply for the same repo meta MUST be skipped (no network POST)
    applied = await c._request(
        "POST",
        "/v1/memory/code/sync/apply",
        json={"files": [], "blobs": [], "removed": [], "configs": [], "chunks": [], "meta": meta},
    )
    assert apply_route.call_count == 0
    assert applied["repo_key"] == "rk-123"
    assert applied["current"] is True
    assert applied["skipped"] is True

    # A second empty apply without a fresh current=True plan hits the network
    await c._request(
        "POST",
        "/v1/memory/code/sync/apply",
        json={"files": [], "blobs": [], "removed": [], "configs": [], "chunks": [], "meta": meta},
    )
    assert apply_route.call_count == 1


@respx.mock
@pytest.mark.asyncio
async def test_step_d_does_not_skip_when_plan_not_current_or_apply_non_empty_or_different_repo():
    meta_a = {"machine_id": "m1", "root_path": "/repo/a", "git_commit": "111"}
    meta_b = {"machine_id": "m1", "root_path": "/repo/b", "git_commit": "222"}

    plan_route = respx.post("https://gw.test/v1/memory/code/sync/plan").mock(
        side_effect=[
            # 1) legacy vault without current: true
            httpx.Response(200, json={"repo_key": "rk-a", "need": []}),
            # 2) current: true for repo A, but apply is for repo B
            httpx.Response(200, json={"repo_key": "rk-a", "current": True, "need": []}),
            # 3) current: true for repo A, but apply carries measured/relink/files
            httpx.Response(200, json={"repo_key": "rk-a", "current": True, "need": []}),
        ]
    )
    apply_route = respx.post("https://gw.test/v1/memory/code/sync/apply").mock(
        return_value=httpx.Response(200, json={"repo_key": "rk-a", "files": 1})
    )

    c = ImperalClient(Config(api_url="https://gw.test", token="tok"))

    # Case 1: legacy plan without current: true -> empty apply still sent
    await c._request("POST", "/v1/memory/code/sync/plan", json={"listing": [], "meta": meta_a})
    await c._request(
        "POST",
        "/v1/memory/code/sync/apply",
        json={"files": [], "blobs": [], "removed": [], "configs": [], "chunks": [], "meta": meta_a},
    )
    assert apply_route.call_count == 1

    # Case 2: current: true for repo A does NOT skip apply for repo B
    await c._request("POST", "/v1/memory/code/sync/plan", json={"listing": [], "meta": meta_a})
    await c._request(
        "POST",
        "/v1/memory/code/sync/apply",
        json={"files": [], "blobs": [], "removed": [], "configs": [], "chunks": [], "meta": meta_b},
    )
    assert apply_route.call_count == 2

    # Case 3: non-empty apply (has measured or relink or files) is never skipped
    await c._request("POST", "/v1/memory/code/sync/plan", json={"listing": [], "meta": meta_a})
    await c._request(
        "POST",
        "/v1/memory/code/sync/apply",
        json={
            "files": [],
            "blobs": [],
            "removed": [],
            "configs": [],
            "chunks": [],
            "measured": [{"src_path": "a.py", "dst_path": "b.py"}],
            "meta": meta_a,
        },
    )
    assert apply_route.call_count == 3
    assert plan_route.call_count == 3
