"""Tests for 401 circuit-breaker on background /v1/memory/code/sync/* requests."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from imperal_mcp.client import ImperalClient, ImperalError
from imperal_mcp.config import Config


@pytest.mark.asyncio
async def test_code_sync_401_trips_circuit_breaker_and_resets_on_relogin(tmp_path, monkeypatch):
    creds = tmp_path / "credentials.json"
    creds.write_text(json.dumps({"access_token": "stale"}), encoding="utf-8")
    monkeypatch.setenv("IMPERAL_CREDENTIALS_PATH", str(creds))

    cfg = Config(api_url="https://auth.imperal.io", token="stale-tok")
    client = ImperalClient(cfg)

    with respx.mock(assert_all_called=False) as router:
        route = router.post("https://auth.imperal.io/v1/memory/code/sync/plan").mock(
            return_value=httpx.Response(401, json={"detail": "token_expired"})
        )

        # First call hits network and trips backoff on 401
        with pytest.raises(ImperalError) as exc1:
            await client._request("POST", "/v1/memory/code/sync/plan", json={"files": []})
        assert exc1.value.status_code == 401
        assert route.call_count == 1

        # Second call during backoff MUST NOT hit network
        with pytest.raises(ImperalError) as exc2:
            await client._request("POST", "/v1/memory/code/sync/plan", json={"files": []})
        assert exc2.value.status_code == 401
        assert "paused" in str(exc2.value)
        assert route.call_count == 1

        # Re-login writes updated credentials file (different size/mtime) -> circuit breaker resets immediately
        creds.write_text(json.dumps({"access_token": "fresh-token-after-relogin"}), encoding="utf-8")
        route.mock(return_value=httpx.Response(200, json={"repo_key": "r1", "need": []}))

        res = await client._request("POST", "/v1/memory/code/sync/plan", json={"files": []})
        assert res["repo_key"] == "r1"
        assert route.call_count == 2
        assert client._sync_auth_fail_count == 0
        assert client._sync_auth_backoff_until == 0.0
