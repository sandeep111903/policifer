"""Security validators: SSRF egress guard, data-residency guard, and OSI model license guard."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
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


def validate_egress_url(
    url: str,
    *,
    allow_private_vpc: bool = False,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
) -> str:
    """Block SSRF targets: non-HTTPS, non-443, loopback, RFC1918, metadata 169.254/16, IPv6 ULA/link-local, and DNS-resolved private IPs (G-18)."""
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

    def _assert_ip_allowed(raw_ip: str) -> None:
        ip = ipaddress.ip_address(raw_ip)
        check_ip = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
        blocked = check_ip.is_loopback or check_ip.is_link_local or check_ip.is_multicast or check_ip.is_reserved
        if not allow_private_vpc:
            blocked = blocked or check_ip.is_private
        if blocked:
            raise FdiProblemError(
                status=422,
                error_code="EGRESS_POLICY_VIOLATION",
                title="Egress Policy Violation",
                detail="Target IP range is blocked by SSRF egress policy.",
            )

    try:
        _assert_ip_allowed(host)
    except ValueError:
        if host.endswith((".local", ".internal")) and not allow_private_vpc:
            raise FdiProblemError(
                status=422,
                error_code="EGRESS_POLICY_VIOLATION",
                title="Egress Policy Violation",
                detail="Internal hostnames are blocked for public egress.",
            ) from None
        if dns_resolver is not None:
            resolved = dns_resolver(host, 443)
            if not resolved:
                raise FdiProblemError(
                    status=422,
                    error_code="EGRESS_POLICY_VIOLATION",
                    title="Egress Policy Violation",
                    detail="Target hostname did not resolve to any valid IP address.",
                ) from None
            for ip_str in resolved:
                _assert_ip_allowed(ip_str)
    return url


def validate_ai_endpoint_policy(
    *,
    role: str,
    model_id: str,
    endpoint_url: str,
    provider_type: str,
    data_residency_mode: str,
    zero_retention_attested: bool = True,
    eu_region_verified: bool = True,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
) -> None:
    """Enforce OSI-permissive license allow-list, DNS SSRF guard, zero-retention attestation & EU residency (G-18)."""
    if not zero_retention_attested:
        raise FdiProblemError(
            status=422,
            error_code="ZERO_RETENTION_REQUIRED",
            title="Zero-Retention Attestation Required",
            detail="AI endpoints must attest zero data retention and zero third-party model training (Product Plan §2.2).",
        )
    if data_residency_mode in {"EU_VPC_ONLY", "BYOC"} and not eu_region_verified:
        raise FdiProblemError(
            status=422,
            error_code="EU_RESIDENCY_REQUIRED",
            title="EU Residency Verification Required",
            detail="EU_VPC_ONLY and BYOC tenants require verified EU/UK region attestation for AI endpoints.",
        )
    allow_vpc = provider_type in {"AWS_VPC_VLLM", "BYOC_HTTPS"}
    validate_egress_url(endpoint_url, allow_private_vpc=allow_vpc, dns_resolver=dns_resolver)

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
