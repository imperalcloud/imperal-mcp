"""Thin adapter over ``imperal_sdk.auth.pop`` for ``imperal-mcp`` and CLI clients.

All cryptographic primitives (persistent per-device seed, ES256+ML-DSA-65 hybrid
``X-Imperal-Proof``, X25519-MLKEM768 hybrid PQ KEM, header assembly, and httpx hooks)
live in one canonical place: ``imperal_sdk.auth.pop`` (``imperal-sdk>=6.19.0``).

This module binds that canonical implementation to ``imperal_mcp.auth``'s credential
directory (``creds_path()``) and cross-process machine lock (``_machine_lock``), plus
provides canonical client-metadata headers (``X-Surface``, ``X-Client-Name``,
``X-Device-Id``, ``X-Device-Name``) for gateway ``GET /v1/agents/live-sessions``.
"""
from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path
from typing import Any

import httpx
from imperal_sdk.auth import pop as _sdk_pop
from imperal_sdk.auth.pop import (
    ALG_ES256,
    ALG_HYBRID,
    KEM_ALG_HYBRID,
    KEM_ALG_X25519,
    POP_HEADER,
    POP_PROTOCOL,
    PQ_HKDF_SALT,
    bearer_headers,
    canonical_pop_message,
    encapsulate_kem_key,
    fetch_kem_binding,
    pq_kem_available,
    pq_sig_available,
)

POP_MISMATCH_CODES: frozenset[str] = frozenset({
    "pop_device_mismatch",
    "pop_key_mismatch",
    "pop_required",
})
POP_RETRYABLE_CODES: frozenset[str] = frozenset({
    "pop_expired",
    "pop_nonce_reused",
})

_stat_lock = threading.Lock()
_last_pop_stat: tuple[str, int, int, int] | None = None
_last_pop_fingerprint: tuple[str, str, str] | None = None

__all__ = [
    "ALG_ES256",
    "ALG_HYBRID",
    "KEM_ALG_HYBRID",
    "KEM_ALG_X25519",
    "POP_HEADER",
    "POP_MISMATCH_CODES",
    "POP_PROTOCOL",
    "POP_RETRYABLE_CODES",
    "PQ_HKDF_SALT",
    "async_pop_request_hook",
    "auth_headers",
    "bearer_headers",
    "build_pop_header_value",
    "canonical_pop_message",
    "client_meta_headers",
    "encapsulate_kem_key",
    "extract_pop_error_code",
    "fetch_kem_binding",
    "get_device_id",
    "load_or_create_identity",
    "pop_headers",
    "pop_state_path",
    "pop_state_sig",
    "pq_kem_available",
    "pq_sig_available",
    "reload_identity",
    "reset_caches_for_tests",
    "sign_httpx_request",
]


def pop_state_path() -> Path:
    """Path to the persistent per-device PoP seed & device_id (sibling of credentials.json)."""
    from .auth import creds_path

    return creds_path().with_name("pop.json")


def _file_stat_sig(path: Path) -> tuple[str, int, int, int] | None:
    try:
        st = os.stat(path)
        return (str(path), int(st.st_mtime_ns), int(st.st_size), int(getattr(st, "st_ino", 0)))
    except OSError:
        return None


def pop_state_sig() -> tuple[str, int, int, int] | None:
    """Current ``(path, mtime_ns, size, ino)`` stat signature of ``pop.json`` (or ``None``)."""
    return _file_stat_sig(pop_state_path())


def _identity_fingerprint(ident: dict[str, Any] | None) -> tuple[str, str, str] | None:
    if not isinstance(ident, dict):
        return None
    return (
        str(ident.get("device_id") or ""),
        str(ident.get("p256_pk_b64") or ""),
        str(ident.get("mldsa65_pk_b64") or ""),
    )


def _clear_sdk_identity_cache() -> None:
    """Invalidate only the in-memory PoP identity cache in ``imperal_sdk.auth.pop``."""
    sdk_lock = getattr(_sdk_pop, "_mem_lock", None)
    if sdk_lock is not None and hasattr(_sdk_pop, "_cached_identity"):
        with sdk_lock:
            _sdk_pop._cached_identity = None
            if hasattr(_sdk_pop, "_cached_identity_path"):
                _sdk_pop._cached_identity_path = None
        return
    _sdk_pop.reset_caches_for_tests()


def reset_caches_for_tests() -> None:
    """Clear both local stat-tracking caches and canonical SDK PoP/KEM caches."""
    global _last_pop_stat, _last_pop_fingerprint
    with _stat_lock:
        _last_pop_stat = None
        _last_pop_fingerprint = None
    _sdk_pop.reset_caches_for_tests()


def load_or_create_identity(*, force_reload: bool = False) -> dict[str, Any]:
    """Load or atomically create the persistent PoP identity with ``pop.json`` stat-validation.

    Re-reads ``pop.json`` automatically whenever its ``(path, mtime_ns, size, ino)`` changes on
    disk (e.g. rotated by a sibling process or re-login), preventing stale-key ``pop_device_mismatch``
    / ``pop_key_mismatch`` loops without incurring crypto derivation on unchanged reads.
    """
    global _last_pop_stat, _last_pop_fingerprint
    from .auth import _machine_lock, _machine_unlock

    path = pop_state_path()
    with _stat_lock:
        cur_stat = _file_stat_sig(path)
        if force_reload or cur_stat != _last_pop_stat:
            _clear_sdk_identity_cache()
        ident = _sdk_pop.load_or_create_identity(
            state_path=path,
            device_prefix="cli",
            lock_acquire=lambda: _machine_lock(wait=10.0),
            lock_release=_machine_unlock,
        )
        _last_pop_stat = _file_stat_sig(path)
        _last_pop_fingerprint = _identity_fingerprint(ident)
        return ident


def reload_identity() -> tuple[dict[str, Any], bool]:
    """Force re-read of ``pop.json`` from disk and report whether the identity changed."""
    global _last_pop_stat, _last_pop_fingerprint
    from .auth import _machine_lock, _machine_unlock

    path = pop_state_path()
    with _stat_lock:
        prev_fp = _last_pop_fingerprint
        if prev_fp is None:
            cached = getattr(_sdk_pop, "_cached_identity", None)
            prev_fp = _identity_fingerprint(cached)
        _clear_sdk_identity_cache()
        ident = _sdk_pop.load_or_create_identity(
            state_path=path,
            device_prefix="cli",
            lock_acquire=lambda: _machine_lock(wait=10.0),
            lock_release=_machine_unlock,
        )
        new_fp = _identity_fingerprint(ident)
        _last_pop_stat = _file_stat_sig(path)
        _last_pop_fingerprint = new_fp
        changed = prev_fp is not None and new_fp != prev_fp
        return ident, changed


def extract_pop_error_code(status_code: int | None, body: Any) -> str:
    """Extract canonical Gateway PoP error code (e.g. ``pop_device_mismatch``) from a 401 body."""
    if status_code != 401:
        return ""
    payload: Any = body
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8", "replace")
        except Exception:
            return ""
    if isinstance(payload, str):
        raw = payload.strip()
        if not raw or not raw.startswith("{"):
            return ""
        try:
            payload = json.loads(raw)
        except ValueError:
            return ""
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail")
    candidates = [
        payload.get("code"),
        payload.get("error_code"),
        payload.get("error"),
    ]
    if isinstance(detail, dict):
        candidates.extend([
            detail.get("code"),
            detail.get("error_code"),
            detail.get("error"),
        ])
    for val in candidates:
        if isinstance(val, str):
            norm = val.strip().lower()
            if norm in POP_MISMATCH_CODES or norm in POP_RETRYABLE_CODES or norm.startswith("pop_"):
                return norm
    return ""


def get_device_id() -> str:
    return str(load_or_create_identity()["device_id"])


def build_pop_header_value(
    method: str,
    path: str,
    body: bytes | None = None,
    *,
    ts: int | None = None,
    nonce: str | None = None,
) -> str:
    """Sign (method, path, sha256(body), ts, nonce, device_id) via canonical SDK PoP."""
    return _sdk_pop.build_pop_header_value(
        method,
        path,
        body,
        ts=ts,
        nonce=nonce,
        identity=load_or_create_identity(),
    )


def pop_headers(method: str, path: str, body: bytes | None = None) -> dict[str, str]:
    return _sdk_pop.pop_headers(
        method,
        path,
        body,
        identity=load_or_create_identity(),
    )


def auth_headers(
    token: str,
    method: str,
    path: str,
    body: bytes | None = None,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Single canonical builder for Authorization + X-Imperal-Proof headers."""
    return _sdk_pop.auth_headers(
        token,
        method,
        path,
        body,
        extra=extra,
        identity=load_or_create_identity(),
    )


def sign_httpx_request(request: httpx.Request) -> None:
    """Attach X-Imperal-Proof to any outgoing httpx.Request (sync/async safe)."""
    _sdk_pop.sign_httpx_request(request, identity=load_or_create_identity())


async def async_pop_request_hook(request: httpx.Request) -> None:
    sign_httpx_request(request)


def client_meta_headers(
    *,
    surface: str = "",
    client_name: str = "",
) -> dict[str, str]:
    """Thin adapter over canonical ``imperal_sdk.auth.client_meta_headers``."""
    from imperal_sdk.auth.session import client_meta_headers as _sdk_client_meta_headers

    did = ""
    try:
        did = get_device_id()
    except Exception:  # noqa: BLE001 -- never break requests if PoP path is unreadable
        did = ""
    return _sdk_client_meta_headers(
        surface=surface,
        client_name=client_name,
        device_id=did or None,
        pop_state_path=pop_state_path(),
    )
