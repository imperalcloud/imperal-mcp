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

import os
import socket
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
    reset_caches_for_tests,
)

__all__ = [
    "ALG_ES256",
    "ALG_HYBRID",
    "KEM_ALG_HYBRID",
    "KEM_ALG_X25519",
    "POP_HEADER",
    "POP_PROTOCOL",
    "PQ_HKDF_SALT",
    "async_pop_request_hook",
    "auth_headers",
    "bearer_headers",
    "build_pop_header_value",
    "canonical_pop_message",
    "client_meta_headers",
    "encapsulate_kem_key",
    "fetch_kem_binding",
    "get_device_id",
    "load_or_create_identity",
    "pop_headers",
    "pop_state_path",
    "pq_kem_available",
    "pq_sig_available",
    "reset_caches_for_tests",
    "sign_httpx_request",
]


def pop_state_path() -> Path:
    """Path to the persistent per-device PoP seed & device_id (sibling of credentials.json)."""
    from .auth import creds_path

    return creds_path().with_name("pop.json")


def load_or_create_identity() -> dict[str, Any]:
    """Load or atomically create the persistent PoP identity using the SDK + machine lock."""
    from .auth import _machine_lock, _machine_unlock

    return _sdk_pop.load_or_create_identity(
        state_path=pop_state_path(),
        device_prefix="cli",
        lock_acquire=lambda: _machine_lock(wait=10.0),
        lock_release=_machine_unlock,
    )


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
    """Canonical live-agents inventory headers read by gateway ``live_agents.extract_client_meta``."""
    hdrs: dict[str, str] = {}
    eff_surface = (os.getenv("IMPERAL_SURFACE") or surface or "").strip()[:40]
    eff_client = (os.getenv("IMPERAL_CLIENT_NAME") or client_name or "").strip()[:80]
    if eff_surface:
        hdrs["X-Surface"] = eff_surface
    if eff_client:
        hdrs["X-Client-Name"] = eff_client
    try:
        did = get_device_id()
        if did:
            hdrs["X-Device-Id"] = did[:128]
    except Exception:  # noqa: BLE001 -- never break requests if PoP path is unreadable
        pass
    try:
        host = (socket.gethostname() or "").strip()[:120]
        if host:
            hdrs["X-Device-Name"] = host
    except Exception:  # noqa: BLE001
        pass
    return hdrs
