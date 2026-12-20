"""Canonical Zero-Trust Proof-of-Possession (X-Imperal-Proof) and Hybrid PQ KEM client.

Single owner for every Python Imperal client (imperal-mcp, webbee CLI, hooks, voice STT):
- Persistent per-device 32-byte master seed + stable device_id stored in ``~/.imperal/pop.json``
  (mode 0600, atomic rename, machine lock) so cold restarts preserve the exact session-bound key
  (Gateway Mode A anti-strip).
- Hybrid Proof-of-Possession header ``X-Imperal-Proof`` (``imperal-pop-v1``, ``ES256+ML-DSA-65``
  when ``dilithium-py`` is installed, else ``ES256``), 1:1 with gateway ``app/auth/pop.py``.
- Hybrid Post-Quantum KEM binding (``X25519-MLKEM768`` / ``X25519``) fetched dynamically from
  ``GET {api_url}/v1/auth/.well-known/auth-config`` (cached 300s / 60s miss, zero hardcoded keys).
- Single header-assembly door ``auth_headers(...)`` + httpx request hook ``pop_request_hook(...)``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, x25519
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

POP_HEADER = "X-Imperal-Proof"
POP_PROTOCOL = "imperal-pop-v1"
ALG_ES256 = "ES256"
ALG_HYBRID = "ES256+ML-DSA-65"
KEM_ALG_HYBRID = "X25519-MLKEM768"
KEM_ALG_X25519 = "X25519"
PQ_HKDF_SALT = b"imperal-pq-v1"
_P256_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551

_KEM_CACHE_TTL_S = 300.0
_KEM_MISS_TTL_S = 60.0

try:
    from dilithium_py.ml_dsa import ML_DSA_65 as _ML_DSA_65
except Exception:  # noqa: BLE001
    _ML_DSA_65 = None

try:
    from kyber_py.ml_kem import ML_KEM_768 as _ML_KEM_768
except Exception:  # noqa: BLE001
    _ML_KEM_768 = None

_mem_lock = threading.Lock()
_cached_identity: dict[str, Any] | None = None
_cached_identity_path: str | None = None
_kem_cache: dict[str, tuple[float, list[dict[str, Any]] | None]] = {}


def pq_sig_available() -> bool:
    return _ML_DSA_65 is not None


def pq_kem_available() -> bool:
    return _ML_KEM_768 is not None


def pop_state_path() -> Path:
    """Path to the persistent per-device PoP seed & device_id (sibling of credentials.json)."""
    from .auth import creds_path

    return creds_path().with_name("pop.json")


def _hkdf32(ikm: bytes, *, salt: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(ikm)


def _derive_keypair(seed: bytes, device_id: str) -> dict[str, Any]:
    p256_seed = _hkdf32(seed, salt=PQ_HKDF_SALT, info=b"imperal-pop-p256-v1")
    scalar = (int.from_bytes(p256_seed, "big") % (_P256_ORDER - 1)) + 1
    p256_priv = ec.derive_private_key(scalar, ec.SECP256R1())
    p256_pub_der = p256_priv.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    p256_pk_b64 = base64.b64encode(p256_pub_der).decode("ascii")

    ml_pk_b64: str | None = None
    ml_sk: bytes | None = None
    alg = ALG_ES256
    if _ML_DSA_65 is not None:
        ml_seed = _hkdf32(seed, salt=PQ_HKDF_SALT, info=b"imperal-pop-mldsa65-v1")
        ml_pk, ml_sk = _ML_DSA_65.key_derive(ml_seed)
        ml_pk_b64 = base64.b64encode(ml_pk).decode("ascii")
        alg = ALG_HYBRID

    return {
        "device_id": device_id,
        "alg": alg,
        "p256_priv": p256_priv,
        "p256_pk_b64": p256_pk_b64,
        "mldsa65_sk": ml_sk,
        "mldsa65_pk_b64": ml_pk_b64,
    }


def _save_pop_state(path: Path, data: dict[str, Any]) -> None:
    from .auth import _replace

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".pop.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.chmod(tmp_name, 0o600)
        _replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_or_create_identity() -> dict[str, Any]:
    """Load or atomically create the persistent PoP identity for this machine/profile."""
    global _cached_identity, _cached_identity_path
    path = pop_state_path()
    path_s = str(path)
    with _mem_lock:
        if _cached_identity is not None and _cached_identity_path == path_s and path.exists():
            return _cached_identity

        raw: dict[str, Any] | None = None
        if path.exists():
            try:
                raw = json.loads(path.read_text())
            except (ValueError, OSError):
                raw = None

        seed: bytes | None = None
        device_id: str | None = None
        if isinstance(raw, dict):
            did = str(raw.get("device_id") or "").strip()
            sb64 = str(raw.get("seed_b64") or "").strip()
            if did and sb64:
                try:
                    decoded = base64.b64decode(sb64)
                    if len(decoded) == 32:
                        seed = decoded
                        device_id = did
                except Exception:  # noqa: BLE001
                    seed = None

        if seed is None or not device_id:
            from .auth import _machine_lock, _machine_unlock

            lock = _machine_lock(wait=10.0)
            try:
                if path.exists():
                    try:
                        raw2 = json.loads(path.read_text())
                        did2 = str(raw2.get("device_id") or "").strip()
                        sb64_2 = str(raw2.get("seed_b64") or "").strip()
                        if did2 and sb64_2:
                            dec2 = base64.b64decode(sb64_2)
                            if len(dec2) == 32:
                                seed, device_id = dec2, did2
                    except Exception:  # noqa: BLE001
                        pass
                if seed is None or not device_id:
                    seed = secrets.token_bytes(32)
                    device_id = f"cli-{secrets.token_hex(16)}"
                    _save_pop_state(
                        path,
                        {
                            "v": 1,
                            "device_id": device_id,
                            "seed_b64": base64.b64encode(seed).decode("ascii"),
                        },
                    )
            finally:
                _machine_unlock(lock)

        ident = _derive_keypair(seed, device_id)
        _cached_identity = ident
        _cached_identity_path = path_s
        return ident


def get_device_id() -> str:
    return str(load_or_create_identity()["device_id"])


def canonical_pop_message(
    method: str,
    path: str,
    body_sha256_hex: str,
    ts: int,
    nonce: str,
    device_id: str,
) -> str:
    return f"{POP_PROTOCOL}\n{method.upper()}\n{path}\n{body_sha256_hex}\n{ts}\n{nonce}\n{device_id}"


def _path_only(url_or_path: str) -> str:
    if not url_or_path:
        return "/"
    if "://" in url_or_path or "?" in url_or_path:
        parsed = urlsplit(url_or_path)
        return parsed.path or "/"
    return url_or_path if url_or_path.startswith("/") else f"/{url_or_path}"


def build_pop_header_value(
    method: str,
    path: str,
    body: bytes | None = None,
    *,
    ts: int | None = None,
    nonce: str | None = None,
) -> str:
    """Sign (method, path, sha256(body), ts, nonce, device_id) and return unpadded base64url JSON."""
    ident = load_or_create_identity()
    clean_path = _path_only(path)
    body_hash = hashlib.sha256(body or b"").hexdigest()
    now_ts = int(time.time()) if ts is None else int(ts)
    req_nonce = nonce or secrets.token_urlsafe(18)
    device_id = ident["device_id"]

    msg = canonical_pop_message(method, clean_path, body_hash, now_ts, req_nonce, device_id).encode("utf-8")
    sig_p256 = ident["p256_priv"].sign(msg, ec.ECDSA(hashes.SHA256()))

    payload: dict[str, Any] = {
        "v": 1,
        "alg": ident["alg"],
        "device_id": device_id,
        "ts": now_ts,
        "nonce": req_nonce,
        "p256_pk_b64": ident["p256_pk_b64"],
        "sig_p256_b64": base64.b64encode(sig_p256).decode("ascii"),
    }
    if ident["alg"] == ALG_HYBRID and _ML_DSA_65 is not None and ident["mldsa65_sk"] is not None:
        sig_ml = _ML_DSA_65.sign(ident["mldsa65_sk"], msg)
        payload["mldsa65_pk_b64"] = ident["mldsa65_pk_b64"]
        payload["sig_mldsa65_b64"] = base64.b64encode(sig_ml).decode("ascii")

    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw_json).rstrip(b"=").decode("ascii")


def pop_headers(method: str, path: str, body: bytes | None = None) -> dict[str, str]:
    return {POP_HEADER: build_pop_header_value(method, path, body)}


def bearer_headers(token: str) -> dict[str, str]:
    """Single canonical builder for Bearer Authorization header in imperal-mcp."""
    return {"Authorization": f"Bearer {token}"} if token else {}


def auth_headers(
    token: str,
    method: str,
    path: str,
    body: bytes | None = None,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Single canonical builder for Authorization + X-Imperal-Proof headers."""
    hdrs: dict[str, str] = dict(extra or {})
    hdrs.update(bearer_headers(token))
    hdrs[POP_HEADER] = build_pop_header_value(method, path, body)
    return hdrs


def sign_httpx_request(request: httpx.Request) -> None:
    """Attach X-Imperal-Proof to any outgoing httpx.Request (sync/async safe)."""
    if POP_HEADER in request.headers or POP_HEADER.lower() in request.headers:
        return
    try:
        body = request.content
    except Exception:  # noqa: BLE001 -- streaming request body
        body = b""
    request.headers[POP_HEADER] = build_pop_header_value(
        request.method,
        request.url.path or "/",
        body,
    )


async def async_pop_request_hook(request: httpx.Request) -> None:
    sign_httpx_request(request)


def _select_kem_key(kem_keys: list[dict[str, Any]]) -> dict[str, Any] | None:
    for item in kem_keys:
        if isinstance(item, dict) and item.get("x25519_pk_b64"):
            if _ML_KEM_768 is not None and item.get("mlkem768_pk_b64"):
                return item
    for item in kem_keys:
        if isinstance(item, dict) and item.get("x25519_pk_b64"):
            return item
    return None


def encapsulate_kem_key(server_key: dict[str, Any]) -> tuple[dict[str, str], bytes]:
    """Encapsulate a hybrid X25519-MLKEM768 (or X25519) binding for ``/v1/auth/refresh``.

    Returns ``(pq_kem_payload, shared_secret_32b)``.
    """
    kid = str(server_key.get("kid") or "").strip()
    server_x_bytes = base64.b64decode(str(server_key["x25519_pk_b64"]))
    server_x_pub = x25519.X25519PublicKey.from_public_bytes(server_x_bytes)

    eph_priv = x25519.X25519PrivateKey.generate()
    eph_pub_raw = eph_priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    ss_x = eph_priv.exchange(server_x_pub)

    ml_pk_b64 = server_key.get("mlkem768_pk_b64")
    if _ML_KEM_768 is not None and ml_pk_b64:
        ek_bytes = base64.b64decode(str(ml_pk_b64))
        ss_ml, ct_ml = _ML_KEM_768.encaps(ek_bytes)
        if len(ss_ml) != 32 and len(ct_ml) == 32:
            ss_ml, ct_ml = ct_ml, ss_ml
        shared = _hkdf32(ss_x + ss_ml, salt=PQ_HKDF_SALT, info=KEM_ALG_HYBRID.encode("ascii"))
        return (
            {
                "alg": KEM_ALG_HYBRID,
                "kid": kid,
                "ct_x25519_b64": base64.b64encode(eph_pub_raw).decode("ascii"),
                "ct_mlkem768_b64": base64.b64encode(ct_ml).decode("ascii"),
            },
            shared,
        )

    shared = _hkdf32(ss_x, salt=PQ_HKDF_SALT, info=KEM_ALG_X25519.encode("ascii"))
    return (
        {
            "alg": KEM_ALG_X25519,
            "kid": kid,
            "ct_x25519_b64": base64.b64encode(eph_pub_raw).decode("ascii"),
        },
        shared,
    )


async def fetch_kem_binding(api_url: str, *, client: httpx.AsyncClient | None = None) -> dict[str, str] | None:
    """Fetch ``/.well-known/auth-config`` (cached) and return a fresh ``pq_kem`` binding dict, or None."""
    base = (api_url or "").rstrip("/")
    if not base:
        return None
    now = time.monotonic()
    cached = _kem_cache.get(base)
    kem_keys: list[dict[str, Any]] | None = None
    if cached is not None and now < cached[0]:
        kem_keys = cached[1]
    else:
        url = f"{base}/v1/auth/.well-known/auth-config"
        try:
            if client is not None:
                resp = await client.get(url, timeout=5.0)
            else:
                async with httpx.AsyncClient(timeout=5.0) as cli:
                    resp = await cli.get(url)
            if resp.status_code == 200:
                data = resp.json()
                keys = data.get("kem_keys") if isinstance(data, dict) else None
                if isinstance(keys, list) and keys:
                    kem_keys = keys
                    _kem_cache[base] = (now + _KEM_CACHE_TTL_S, kem_keys)
                else:
                    _kem_cache[base] = (now + _KEM_MISS_TTL_S, None)
            else:
                _kem_cache[base] = (now + _KEM_MISS_TTL_S, None)
        except Exception:  # noqa: BLE001 -- fail-soft on older gateway without auth-config
            _kem_cache[base] = (now + _KEM_MISS_TTL_S, None)
            return None

    if not kem_keys:
        return None
    key = _select_kem_key(kem_keys)
    if not key:
        return None
    try:
        binding, _shared = encapsulate_kem_key(key)
        return binding
    except Exception:  # noqa: BLE001
        return None


def reset_caches_for_tests() -> None:
    global _cached_identity, _cached_identity_path
    with _mem_lock:
        _cached_identity = None
        _cached_identity_path = None
        _kem_cache.clear()
