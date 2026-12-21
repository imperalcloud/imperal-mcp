"""Zero-trust PoP (X-Imperal-Proof) and Hybrid Post-Quantum KEM tests for imperal-mcp.

Verifies 1:1 wire compatibility with imperal-auth-gateway `app/auth/pop.py`:
- Canonical message: `imperal-pop-v1\\nMETHOD\\nPATH\\nSHA256_HEX\\nTS\\nNONCE\\nDEVICE_ID`
- Hybrid ES256 + ML-DSA-65 signatures (real cryptographic verification)
- Persistent `~/.imperal/pop.json` across cold restarts (Mode A anti-strip)
- Hybrid `X25519-MLKEM768` and `X25519` KEM HKDF (`salt=b"imperal-pq-v1"`)
- Automatic attachment of `X-Imperal-Proof` and `pq_kem` on `/v1/auth/refresh`,
  `ImperalClient._request`, and `localproxy._Door`.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, x25519
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from imperal_mcp import auth, pop
from imperal_mcp.client import ImperalClient
from imperal_mcp.config import Config
from imperal_mcp.localproxy import _Door


def _decode_b64url_json(val: str) -> dict:
    pad = "=" * (-len(val) % 4)
    return json.loads(base64.urlsafe_b64decode(val + pad))


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    pop.reset_caches_for_tests()
    yield
    pop.reset_caches_for_tests()


def test_pop_header_hybrid_signature_and_cold_restart_persistence(tmp_path):
    body = b'{"hello":"world"}'
    hdr1 = pop.build_pop_header_value("POST", "/v1/auth/refresh", body)
    p1 = _decode_b64url_json(hdr1)

    assert p1["v"] == 1
    assert p1["alg"] == pop.ALG_HYBRID
    assert p1["device_id"].startswith("cli-")
    assert isinstance(p1["ts"], int)
    assert len(p1["nonce"]) >= 16

    # Verify canonical message & ES256 signature independently
    body_hash = hashlib.sha256(body).hexdigest()
    msg = f"imperal-pop-v1\nPOST\n/v1/auth/refresh\n{body_hash}\n{p1['ts']}\n{p1['nonce']}\n{p1['device_id']}".encode("utf-8")
    p256_pub = serialization.load_der_public_key(base64.b64decode(p1["p256_pk_b64"]))
    assert isinstance(p256_pub, ec.EllipticCurvePublicKey)
    p256_pub.verify(base64.b64decode(p1["sig_p256_b64"]), msg, ec.ECDSA(hashes.SHA256()))

    # Verify ML-DSA-65 signature independently
    from dilithium_py.ml_dsa import ML_DSA_65

    assert ML_DSA_65.verify(
        base64.b64decode(p1["mldsa65_pk_b64"]),
        msg,
        base64.b64decode(p1["sig_mldsa65_b64"]),
    )

    # Simulate cold restart: clear in-memory cache and re-sign
    pop.reset_caches_for_tests()
    pop_file = Path(tmp_path) / ".imperal" / "pop.json"
    assert pop_file.exists()
    assert (os.stat(pop_file).st_mode & 0o777) == 0o600

    hdr2 = pop.build_pop_header_value("GET", "/v1/auth/me", b"")
    p2 = _decode_b64url_json(hdr2)
    assert p2["device_id"] == p1["device_id"]
    assert p2["p256_pk_b64"] == p1["p256_pk_b64"]
    assert p2["mldsa65_pk_b64"] == p1["mldsa65_pk_b64"]
    assert p2["nonce"] != p1["nonce"]


def test_pq_kem_hybrid_roundtrip_matches_gateway_hkdf():
    from kyber_py.ml_kem import ML_KEM_768

    server_x_sk = x25519.X25519PrivateKey.generate()
    server_x_pk = server_x_sk.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    server_ml_ek, server_ml_dk = ML_KEM_768.keygen()

    server_key = {
        "kid": "kem-test-1",
        "alg": pop.KEM_ALG_HYBRID,
        "x25519_pk_b64": base64.b64encode(server_x_pk).decode("ascii"),
        "mlkem768_pk_b64": base64.b64encode(server_ml_ek).decode("ascii"),
    }

    binding, client_shared = pop.encapsulate_kem_key(server_key)
    assert binding["alg"] == pop.KEM_ALG_HYBRID
    assert binding["kid"] == "kem-test-1"
    assert "ct_x25519_b64" in binding
    assert "ct_mlkem768_b64" in binding

    # Gateway-side decapsulation (1:1 with app/auth/pop.py::decapsulate_hybrid)
    peer_x = x25519.X25519PublicKey.from_public_bytes(base64.b64decode(binding["ct_x25519_b64"]))
    ss_x = server_x_sk.exchange(peer_x)
    ss_ml = ML_KEM_768.decaps(server_ml_dk, base64.b64decode(binding["ct_mlkem768_b64"]))
    server_shared = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"imperal-pq-v1",
        info=b"X25519-MLKEM768",
    ).derive(ss_x + ss_ml)
    assert client_shared == server_shared


@pytest.mark.asyncio
@respx.mock
async def test_refresh_sends_pop_device_id_and_pq_kem():
    from kyber_py.ml_kem import ML_KEM_768

    server_x_pk = x25519.X25519PrivateKey.generate().public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    server_ml_ek, _ = ML_KEM_768.keygen()

    respx.get("https://gw.test/v1/auth/.well-known/auth-config").mock(
        return_value=httpx.Response(
            200,
            json={
                "kem_keys": [
                    {
                        "kid": "kem-live-1",
                        "alg": "X25519-MLKEM768",
                        "x25519_pk_b64": base64.b64encode(server_x_pk).decode("ascii"),
                        "mlkem768_pk_b64": base64.b64encode(server_ml_ek).decode("ascii"),
                    }
                ]
            },
        )
    )
    refresh_route = respx.post("https://gw.test/v1/auth/refresh").mock(
        return_value=httpx.Response(
            200,
            json={"access_token": "jwt.new", "refresh_token": "cli_new_rt", "expires_in": 900},
        )
    )

    out = await auth._refresh("https://gw.test", "cli_old_rt")
    assert out["access_token"] == "jwt.new"
    assert refresh_route.called
    req = refresh_route.calls.last.request
    assert pop.POP_HEADER in req.headers
    proof = _decode_b64url_json(req.headers[pop.POP_HEADER])
    body = json.loads(req.content)
    assert body["refresh_token"] == "cli_old_rt"
    assert body["device_id"] == proof["device_id"]
    assert body["pq_kem"]["alg"] == "X25519-MLKEM768"
    assert body["pq_kem"]["kid"] == "kem-live-1"


@pytest.mark.asyncio
@respx.mock
async def test_client_and_localproxy_attach_pop_header():
    me_route = respx.get("https://gw.test/v1/auth/me").mock(
        return_value=httpx.Response(200, json={"imperal_id": "imp_u_1234567890"})
    )
    cfg = Config(api_url="https://gw.test", token="jwt.tok")
    client = ImperalClient(cfg)
    uid = await client.whoami()
    assert uid == "imp_u_1234567890"
    req1 = me_route.calls.last.request
    assert req1.headers["Authorization"] == "Bearer jwt.tok"
    assert pop.POP_HEADER in req1.headers

    # LocalProxy also attaches X-Imperal-Proof via the same canonical hook
    door = _Door(client)
    ans = await door.handle({"method": "GET", "path": "/v1/auth/me"})
    assert ans["ok"] is True
    req2 = me_route.calls.last.request
    assert req2.headers["Authorization"] == "Bearer jwt.tok"
    assert pop.POP_HEADER in req2.headers
    assert _decode_b64url_json(req2.headers[pop.POP_HEADER])["device_id"] == _decode_b64url_json(
        req1.headers[pop.POP_HEADER]
    )["device_id"]


@pytest.mark.asyncio
@respx.mock
async def test_client_sends_canonical_live_agents_metadata_headers(monkeypatch):
    monkeypatch.setenv("IMPERAL_SURFACE", "mcp")
    monkeypatch.setenv("IMPERAL_CLIENT_NAME", "claude-code")
    me_route = respx.get("https://gw.test/v1/auth/me").mock(
        return_value=httpx.Response(200, json={"imperal_id": "imp_u_meta"})
    )
    cfg = Config(api_url="https://gw.test", token="jwt.tok")
    client = ImperalClient(cfg)
    assert await client.whoami() == "imp_u_meta"
    req = me_route.calls.last.request
    assert req.headers["X-Surface"] == "mcp"
    assert req.headers["X-Client-Name"] == "claude-code"
    assert req.headers["X-Device-Id"] == pop.get_device_id()
    assert req.headers.get("X-Device-Name")

