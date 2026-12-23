"""Security validators: SSRF egress guard, data-residency guard, and OSI model license guard."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

from src.fdi_core.config import settings
from src.fdi_core.errors import FdiProblemError

_TENANT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,31}$")
_PROHIBITED_MODEL_PATTERNS = (
    re.compile(r"jina-embeddings-v3", re.IGNORECASE),
    re.compile(r"qwen2\.5-vl-(3b|72b)", re.IGNORECASE),
)
_PUBLIC_MODAL_HOST_RE = re.compile(r"(^|\.)modal\.run$", re.IGNORECASE)


def validate_tenant_slug(slug: str) -> str:
    if not _TENANT_SLUG_RE.match(slug):
        raise FdiProblemError(
            status=422,
            error_code="INVALID_TENANT_SLUG",
            title="Invalid Tenant Slug",
            detail="tenant_slug must be 3-32 lowercase alphanumeric characters or hyphens.",
        )
    return slug


def validate_egress_url(url: str, *, allow_private_vpc: bool = False) -> str:
    """Block SSRF targets: non-HTTPS, non-443, loopback, RFC1918, metadata 169.254/16, IPv6 ULA/link-local."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise FdiProblemError(
            status=422,
            error_code="EGRESS_POLICY_VIOLATION",
            title="Egress Policy Violation",
            detail="External endpoints must use HTTPS on port 443.",
        )
    if parsed.port not in (None, 443):
        raise FdiProblemError(
            status=422,
            error_code="EGRESS_POLICY_VIOLATION",
            title="Egress Policy Violation",
            detail="External endpoints are restricted strictly to port 443.",
        )
    host = (parsed.hostname or "").strip().lower()
    if not host or host in {"localhost", "metadata.google.internal", "169.254.169.254"}:
        raise FdiProblemError(
            status=422,
            error_code="EGRESS_POLICY_VIOLATION",
            title="Egress Policy Violation",
            detail="Target host is blocked by SSRF egress policy.",
        )
    try:
        ip = ipaddress.ip_address(host)
        blocked = ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
        if not allow_private_vpc:
            blocked = blocked or ip.is_private
        if blocked:
            raise FdiProblemError(
                status=422,
                error_code="EGRESS_POLICY_VIOLATION",
                title="Egress Policy Violation",
                detail="Target IP range is blocked by SSRF egress policy.",
            )
    except ValueError:
        # Hostname (not literal IP) — DNS pinning also enforced at send time by egress proxy
        if host.endswith((".local", ".internal")) and not allow_private_vpc:
            raise FdiProblemError(
                status=422,
                error_code="EGRESS_POLICY_VIOLATION",
                title="Egress Policy Violation",
                detail="Internal hostnames are blocked for public egress.",
            ) from None
    return url


def validate_ai_endpoint_policy(
    *,
    role: str,
    model_id: str,
    endpoint_url: str,
    provider_type: str,
    data_residency_mode: str,
) -> None:
    """Enforce OSI-permissive license allow-list + data residency egress policy."""
    allow_vpc = provider_type in {"AWS_VPC_VLLM", "BYOC_HTTPS"}
    validate_egress_url(endpoint_url, allow_private_vpc=allow_vpc)

    for pat in _PROHIBITED_MODEL_PATTERNS:
        if pat.search(model_id):
            raise FdiProblemError(
                status=422,
                error_code="MODEL_LICENSE_PROHIBITED",
                title="Model License Not Permitted",
                detail="Selected model is prohibited by commercial Apache-2.0/MIT license policy.",
            )

    allowed = settings.allowed_models_by_role.get(role, ())
    if model_id not in allowed:
        raise FdiProblemError(
            status=422,
            error_code="MODEL_NOT_ALLOWLISTED",
            title="Model Not Allow-Listed",
            detail=f"Model is not in the approved commercial allow-list for role {role}.",
        )

    host = (urlparse(endpoint_url).hostname or "").lower()
    if data_residency_mode in {"EU_VPC_ONLY", "BYOC"} and (
        provider_type == "MODAL_HTTPS" or _PUBLIC_MODAL_HOST_RE.search(host)
    ):
        raise FdiProblemError(
            status=422,
            error_code="EGRESS_POLICY_VIOLATION",
            title="Data Residency Egress Violation",
            detail="Public AI endpoints are prohibited for EU_VPC_ONLY and BYOC tenants.",
        )


def derive_secret_path(tenant_id: str, category: str, name: str) -> str:
    """Server-derived secret path preventing caller-controlled confused-deputy vault reads."""
    safe_cat = re.sub(r"[^a-z0-9_-]", "", category.lower())
    safe_name = re.sub(r"[^a-z0-9_-]", "", name.lower())
    return f"/fdi/{settings.env_name}/tenants/{tenant_id}/{safe_cat}/{safe_name}"
