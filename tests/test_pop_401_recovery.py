"""Tests for unified PoP identity stat-validation and automatic 401 / pop_device_mismatch recovery."""
from __future__ import annotations

import base64
import json
import os
import shutil
import tempfile
from pathlib import Path

import httpx
import pytest
import respx

from imperal_mcp import auth, localproxy as L, pop
from imperal_mcp.auth import NotLoggedInError
from imperal_mcp.client import ImperalClient, ImperalError
from imperal_mcp.config import Config


def _decode_proof(header_val: str) -> dict:
    pad = "=" * (-len(header_val) % 4)
    return json.loads(base64.urlsafe_b64decode(header_val + pad))


def _write_pop_state_atomic(path: Path, *, device_id: str, seed_byte: int) -> None:
    """Atomically replace pop.json with a new seed & device_id (simulating a sibling process)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    seed_b64 = base64.b64encode(bytes([seed_byte]) * 32).decode("ascii")
    payload = {
        "v": 1,
        "device_id": device_id,
        "seed_b64": seed_b64,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)
    # Bump mtime explicitly so even coarse filesystems observe a stat change.
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("IMPERAL_CREDENTIALS_PATH", str(tmp_path / ".imperal" / "credentials.json"))
    pop.reset_caches_for_tests()
    yield
    pop.reset_caches_for_tests()


def test_extract_pop_error_code_handles_nested_and_top_level():
    assert pop.extract_pop_error_code(401, {"detail": {"code": "pop_device_mismatch"}}) == "pop_device_mismatch"
    assert pop.extract_pop_error_code(401, json.dumps({"code": "POP_KEY_MISMATCH"})) == "pop_key_mismatch"
    assert pop.extract_pop_error_code(401, b'{"detail":{"error_code":"pop_expired"}}') == "pop_expired"
    assert pop.extract_pop_error_code(401, {"error": "pop_nonce_reused"}) == "pop_nonce_reused"
    assert pop.extract_pop_error_code(401, {"detail": {"code": "pop_required"}}) == "pop_required"
    assert pop.extract_pop_error_code(401, {"detail": "token_expired"}) == ""
    assert pop.extract_pop_error_code(500, {"detail": {"code": "pop_device_mismatch"}}) == ""


def test_pop_stat_validation_auto_reloads_rotated_identity():
    ident1 = pop.load_or_create_identity()
    did1 = ident1["device_id"]
    p = pop.pop_state_path()
    assert p.exists()

    # Sibling process replaces pop.json on disk without clearing our in-memory cache.
    _write_pop_state_atomic(p, device_id="cli-sibling-rotated-01", seed_byte=0x42)

    ident2 = pop.load_or_create_identity()
    assert ident2["device_id"] == "cli-sibling-rotated-01"
    assert ident2["device_id"] != did1
    assert ident2["p256_pk_b64"] != ident1["p256_pk_b64"]

    # reload_identity reports changed=False when file has not changed since last load.
    ident3, changed = pop.reload_identity()
    assert changed is False
    assert ident3["device_id"] == "cli-sibling-rotated-01"


@pytest.mark.asyncio
@respx.mock
async def test_refresh_reloads_pop_on_device_mismatch_and_recovers():
    pop.load_or_create_identity()
    p = pop.pop_state_path()
    seen_devices: list[str] = []

    respx.get("https://gw.test/v1/auth/.well-known/auth-config").mock(
        return_value=httpx.Response(200, json={"kem_keys": []})
    )

    def _on_refresh(req: httpx.Request) -> httpx.Response:
        proof = _decode_proof(req.headers[pop.POP_HEADER])
        seen_devices.append(proof["device_id"])
        if len(seen_devices) == 1:
            # Simulate sibling writing the matching pop.json right before our reload.
            _write_pop_state_atomic(p, device_id="cli-recovered-refresh", seed_byte=0x77)
            return httpx.Response(
                401,
                json={"detail": {"code": "pop_device_mismatch", "message": "Session is bound to a different device"}},
            )
        return httpx.Response(
            200,
            json={"access_token": "jwt.recovered", "refresh_token": "rt.recovered", "expires_in": 900},
        )

    respx.post("https://gw.test/v1/auth/refresh").mock(side_effect=_on_refresh)

    out = await auth._refresh("https://gw.test", "rt.old")
    assert out["access_token"] == "jwt.recovered"
    assert len(seen_devices) == 2
    assert seen_devices[1] == "cli-recovered-refresh"


@pytest.mark.asyncio
@respx.mock
async def test_refresh_pop_device_mismatch_without_disk_change_is_terminal_not_loop():
    pop.load_or_create_identity()
    respx.get("https://gw.test/v1/auth/.well-known/auth-config").mock(
        return_value=httpx.Response(200, json={"kem_keys": []})
    )
    route = respx.post("https://gw.test/v1/auth/refresh").mock(
        return_value=httpx.Response(
            401,
            json={"detail": {"code": "pop_device_mismatch", "message": "Session is bound to a different device"}},
        )
    )

    with pytest.raises(NotLoggedInError) as exc:
        await auth._refresh("https://gw.test", "rt.bound.other")
    assert exc.value.code == "pop_device_mismatch"
    assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_refresh_retries_once_on_pop_expired():
    pop.load_or_create_identity()
    respx.get("https://gw.test/v1/auth/.well-known/auth-config").mock(
        return_value=httpx.Response(200, json={"kem_keys": []})
    )
    seen_nonces: list[str] = []

    def _on_refresh(req: httpx.Request) -> httpx.Response:
        seen_nonces.append(_decode_proof(req.headers[pop.POP_HEADER])["nonce"])
        if len(seen_nonces) == 1:
            return httpx.Response(401, json={"detail": {"code": "pop_expired"}})
        return httpx.Response(
            200,
            json={"access_token": "jwt.fresh", "refresh_token": "rt.fresh", "expires_in": 900},
        )

    respx.post("https://gw.test/v1/auth/refresh").mock(side_effect=_on_refresh)

    out = await auth._refresh("https://gw.test", "rt.old")
    assert out["access_token"] == "jwt.fresh"
    assert len(seen_nonces) == 2
    assert seen_nonces[0] != seen_nonces[1]


@pytest.mark.asyncio
@respx.mock
async def test_client_recovers_on_pop_expired_and_pop_device_mismatch():
    pop.load_or_create_identity()
    p = pop.pop_state_path()

    # 1) pop_expired -> single re-sign retry with a fresh nonce
    nonces: list[str] = []

    def _me_expired(req: httpx.Request) -> httpx.Response:
        nonces.append(_decode_proof(req.headers[pop.POP_HEADER])["nonce"])
        if len(nonces) == 1:
            return httpx.Response(401, json={"detail": {"code": "pop_expired"}})
        return httpx.Response(200, json={"imperal_id": "imp_u_exp"})

    respx.get("https://gw.test/v1/auth/me").mock(side_effect=_me_expired)
    c1 = ImperalClient(Config(api_url="https://gw.test", token="jwt.ok"))
    assert await c1.whoami() == "imp_u_exp"
    assert len(nonces) == 2 and nonces[0] != nonces[1]

    # 2) pop_device_mismatch when sibling updated pop.json -> reload_identity + updated X-Device-Id
    seen_devs: list[tuple[str, str]] = []

    def _me_mismatch(req: httpx.Request) -> httpx.Response:
        proof_dev = _decode_proof(req.headers[pop.POP_HEADER])["device_id"]
        hdr_dev = req.headers.get("X-Device-Id", "")
        seen_devs.append((proof_dev, hdr_dev))
        if len(seen_devs) == 1:
            _write_pop_state_atomic(p, device_id="cli-client-recovered", seed_byte=0x99)
            return httpx.Response(401, json={"detail": {"code": "pop_device_mismatch"}})
        return httpx.Response(200, json={"imperal_id": "imp_u_mm"})

    respx.get("https://gw.test/v1/auth/me").mock(side_effect=_me_mismatch)
    c2 = ImperalClient(Config(api_url="https://gw.test", token="jwt.ok"))
    assert await c2.whoami() == "imp_u_mm"
    assert seen_devs[-1] == ("cli-client-recovered", "cli-client-recovered")


@pytest.mark.asyncio
@respx.mock
async def test_code_sync_circuit_breaker_catches_not_logged_in_and_resets_on_pop_change(tmp_path):
    creds = tmp_path / ".imperal" / "credentials.json"
    creds.parent.mkdir(parents=True, exist_ok=True)
    creds.write_text(json.dumps({"access_token": "jwt.old"}), encoding="utf-8")
    pop.load_or_create_identity()
    p = pop.pop_state_path()

    async def provider():
        return "jwt.old"

    async def force_refresh(stale=None):
        raise NotLoggedInError("session expired (pop_device_mismatch)", status_code=401, code="pop_device_mismatch")

    provider.force_refresh = force_refresh

    route = respx.post("https://gw.test/v1/memory/code/sync/plan").mock(
        return_value=httpx.Response(401, json={"detail": {"code": "pop_device_mismatch"}})
    )
    c = ImperalClient(Config(api_url="https://gw.test", token=""), token_provider=provider)

    # First call hits gateway, refresh raises NotLoggedInError -> trips circuit breaker
    with pytest.raises(NotLoggedInError):
        await c._request("POST", "/v1/memory/code/sync/plan", json={"listing": [], "meta": {}})
    assert route.call_count == 1
    assert c._sync_auth_fail_count == 1

    # Second call during backoff MUST NOT hit network
    with pytest.raises(ImperalError) as exc2:
        await c._request("POST", "/v1/memory/code/sync/plan", json={"listing": [], "meta": {}})
    assert exc2.value.status_code == 401
    assert "paused" in str(exc2.value)
    assert route.call_count == 1

    # Rotating pop.json on disk resets circuit breaker immediately
    _write_pop_state_atomic(p, device_id="cli-reset-breaker", seed_byte=0x55)
    route.mock(return_value=httpx.Response(200, json={"repo_key": "rk1", "current": True, "need": []}))

    res = await c._request("POST", "/v1/memory/code/sync/plan", json={"listing": [], "meta": {}})
    assert res["repo_key"] == "rk1"
    assert route.call_count == 2
    assert c._sync_auth_fail_count == 0


@pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX"), reason="unix sockets only")
def test_localproxy_recovers_on_pop_device_mismatch(monkeypatch):
    spool_dir = tempfile.mkdtemp(prefix="imp", dir="/tmp")
    monkeypatch.setenv("IMPERAL_MCP_SPOOL", spool_dir)
    try:
        pop.load_or_create_identity()
        p = pop.pop_state_path()
        seen: list[tuple[str, str]] = []

        class _Cfg:
            api_url = "https://gw.example"

        class _Client:
            _cfg = _Cfg()

            async def _headers(self):
                return {"Authorization": "Bearer jwt.tok"}

        def handler(req: httpx.Request) -> httpx.Response:
            proof_dev = _decode_proof(req.headers[pop.POP_HEADER])["device_id"]
            hdr_dev = req.headers.get("X-Device-Id", "")
            seen.append((proof_dev, hdr_dev))
            if len(seen) == 1:
                _write_pop_state_atomic(p, device_id="cli-proxy-recovered", seed_byte=0x33)
                return httpx.Response(401, json={"detail": {"code": "pop_device_mismatch"}})
            return httpx.Response(200, json={"ok": True})

        async def _get_http(self):
            if self._http is None:
                self._http = httpx.AsyncClient(
                    transport=httpx.MockTransport(handler),
                    event_hooks={"request": [pop.async_pop_request_hook]},
                )
            return self._http

        monkeypatch.setattr(L._Door, "_get_http", _get_http)
        L.start(_Client(), pid=4545)
        assert L.request("GET", "/v1/auth/me", pids=[4545]) == {"ok": True}
        assert len(seen) == 2
        assert seen[-1] == ("cli-proxy-recovered", "cli-proxy-recovered")
    finally:
        shutil.rmtree(spool_dir, ignore_errors=True)
