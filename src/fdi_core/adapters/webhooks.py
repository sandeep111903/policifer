"""SSRF-Safe IP-Pinned Standard Webhooks / CloudEvents v1.0 Delivery & Pure-Python Snapshot XLSX Exporter.

Security guarantees (Sprint 4.5 H5 hardened):
  - HTTPS-only target URLs; explicit rejection of userinfo, localhost, private RFC 1918, loopback,
    link-local / AWS IMDS (169.254.169.254), CGNAT (100.64/10), NAT64 (64:ff9b::/96, 64:ff9b:1::/48),
    IPv4-mapped IPv6 (::ffff:0:0/96 unwrapped & re-checked), multicast, and reserved IP ranges.
  - Real IP pinning: DNS is resolved once, EVERY returned IP is validated, and the outbound TLS socket
    connects directly to the validated literal IP address while preserving `Host` header and TLS SNI
    (`extensions={"sni_hostname": host.encode("ascii")}`), with `follow_redirects=False`. Eliminates
    the DNS-rebinding TOCTOU window completely.
  - Standard Webhooks signing (`webhook-id`, `webhook-timestamp`, `webhook-signature: v1,<b64> ...`)
    supporting dual-secret rotation (signs with both active and previous secret during 24h grace window).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import ipaddress
import json
import socket
import time
import uuid
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from xml.sax.saxutils import escape

import httpx

from src.fdi_core.errors import FdiProblemError

BLOCKED_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("64:ff9b::/96"),       # NAT64 well-known prefix (RFC 6052)
    ipaddress.ip_network("64:ff9b:1::/48"),     # NAT64 local-use prefix (RFC 8215)
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)

DnsResolver = Callable[[str, int], list[str]]


def _default_dns_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos if info[4]})


def _assert_public_ip(ip_str: str) -> None:
    ip_obj = ipaddress.ip_address(ip_str)
    # Unwrap IPv4-mapped IPv6 addresses (e.g. ::ffff:169.254.169.254) and check the inner IPv4 too
    candidates = [ip_obj]
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        candidates.append(ip_obj.ipv4_mapped)
    for cand in candidates:
        if (
            cand.is_private
            or cand.is_loopback
            or cand.is_link_local
            or cand.is_multicast
            or cand.is_reserved
            or cand.is_unspecified
        ):
            raise FdiProblemError(
                status=422,
                error_code="WEBHOOK_SSRF_BLOCKED",
                title="Blocked Webhook Destination",
                detail=f"Webhook destination resolves to prohibited non-public IP address ({ip_str}).",
            )
        for net in BLOCKED_NETWORKS:
            if cand.version == net.version and cand in net:
                raise FdiProblemError(
                    status=422,
                    error_code="WEBHOOK_SSRF_BLOCKED",
                    title="Blocked Webhook Destination",
                    detail=f"Webhook destination resolves to prohibited network ({net}).",
                )


def _format_pinned_url(target_url: str, pinned_ip: str) -> tuple[str, str, str]:
    """Return `(pinned_url, host_header, original_hostname)` connecting directly to `pinned_ip`."""
    parsed = urlparse(target_url.strip())
    orig_host = str(parsed.hostname or "").strip().lower()
    port = parsed.port or 443
    ip_obj = ipaddress.ip_address(pinned_ip)
    ip_host = f"[{pinned_ip}]" if ip_obj.version == 6 else pinned_ip
    netloc = f"{ip_host}:{port}"
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    pinned_url = f"https://{netloc}{path}"
    host_header = orig_host if port == 443 else f"{orig_host}:{port}"
    return pinned_url, host_header, orig_host


class StandardWebhookEventDeliveryAdapter:
    """IP-pinned, SSRF-hardened Standard Webhooks + CloudEvents v1.0 delivery adapter (H5)."""

    def __init__(
        self,
        *,
        dns_resolver: DnsResolver | None = None,
        http_transport: httpx.BaseTransport | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self._resolve = dns_resolver or _default_dns_resolver
        self._transport = http_transport
        self._timeout_s = timeout_s

    def validate_target_url(self, target_url: str) -> list[str]:
        parsed = urlparse(target_url.strip())
        if parsed.scheme.lower() != "https":
            raise FdiProblemError(
                status=422,
                error_code="WEBHOOK_HTTPS_REQUIRED",
                title="HTTPS Required",
                detail="Webhook target URL must use the https:// scheme.",
            )
        if not parsed.hostname or parsed.username or parsed.password:
            raise FdiProblemError(
                status=422,
                error_code="WEBHOOK_INVALID_URL",
                title="Invalid Webhook URL",
                detail="Webhook URL must include a valid hostname without embedded credentials.",
            )
        host = parsed.hostname.strip().lower()
        if host in {"localhost", "localhost.localdomain"} or host.endswith((".internal", ".local")):
            raise FdiProblemError(
                status=422,
                error_code="WEBHOOK_SSRF_BLOCKED",
                title="Blocked Webhook Destination",
                detail=f"Internal hostname '{host}' is prohibited for outbound webhooks.",
            )
        port = parsed.port or 443
        try:
            ipaddress.ip_address(host)
            ips = [host]
        except ValueError:
            try:
                ips = self._resolve(host, port)
            except OSError as exc:
                raise FdiProblemError(
                    status=422,
                    error_code="WEBHOOK_DNS_RESOLUTION_FAILED",
                    title="DNS Resolution Failed",
                    detail=f"Could not resolve webhook host '{host}'.",
                ) from exc
        if not ips:
            raise FdiProblemError(
                status=422,
                error_code="WEBHOOK_DNS_RESOLUTION_FAILED",
                title="DNS Resolution Failed",
                detail=f"No IP addresses resolved for webhook host '{host}'.",
            )
        for ip_str in ips:
            _assert_public_ip(ip_str)
        return ips

    def build_cloudevent(
        self,
        *,
        tenant_slug: str,
        event_type: str,
        subject: str,
        correlation_id: str,
        data: dict[str, Any],
        sequence: int | None = None,
    ) -> dict[str, Any]:
        ce: dict[str, Any] = {
            "specversion": "1.0",
            "id": str(uuid.uuid4()),
            "source": f"urn:fdi-core:tenant:{tenant_slug}",
            "type": event_type,
            "subject": subject,
            "time": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "datacontenttype": "application/json",
            "correlationid": correlation_id,
            "data": data,
        }
        if sequence is not None:
            ce["sequence"] = sequence
        return ce

    def sign_payload(
        self,
        *,
        webhook_id: str,
        timestamp: int,
        body_bytes: bytes,
        secrets: list[str],
    ) -> str:
        """Compute Standard Webhooks HMAC-SHA256 signature header across active (+ rotated previous) secrets."""
        signed_content = f"{webhook_id}.{timestamp}.".encode() + body_bytes
        sigs: list[str] = []
        for secret in secrets:
            if not secret:
                continue
            digest = hmac.new(secret.encode("utf-8"), signed_content, hashlib.sha256).digest()
            sigs.append(f"v1,{base64.b64encode(digest).decode('ascii')}")
        return " ".join(sigs)

    def deliver(
        self,
        *,
        target_url: str,
        webhook_id: str,
        cloudevent: dict[str, Any],
        secrets: list[str],
    ) -> tuple[bool, int | None, str | None]:
        """Resolve & validate DNS once, then connect directly to the pinned IP with Host + TLS SNI (H5)."""
        try:
            validated_ips = self.validate_target_url(target_url)
        except FdiProblemError as exc:
            return False, None, f"{exc.error_code}: {exc.detail}"

        pinned_ip = validated_ips[0]
        pinned_url, host_header, orig_host = _format_pinned_url(target_url, pinned_ip)
        body_bytes = json.dumps(cloudevent, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ts = int(time.time())
        sig = self.sign_payload(webhook_id=webhook_id, timestamp=ts, body_bytes=body_bytes, secrets=secrets)
        headers = {
            "Host": host_header,
            "Content-Type": "application/cloudevents+json",
            "webhook-id": webhook_id,
            "webhook-timestamp": str(ts),
            "webhook-signature": sig,
        }
        extensions = {
            "sni_hostname": orig_host.encode("ascii"),
            "pinned_ip": pinned_ip,
        }
        try:
            with httpx.Client(timeout=self._timeout_s, follow_redirects=False, transport=self._transport) as client:
                req = client.build_request("POST", pinned_url, content=body_bytes, headers=headers, extensions=extensions)
                resp = client.send(req)
            if 200 <= resp.status_code < 300:
                return True, resp.status_code, None
            if 300 <= resp.status_code < 400:
                return False, resp.status_code, "WEBHOOK_REDIRECT_BLOCKED: HTTP redirects are prohibited for SSRF safety."
            return False, resp.status_code, f"HTTP {resp.status_code}"
        except httpx.HTTPError as exc:
            return False, None, str(exc)


def render_snapshot_xlsx(snapshot_payload: dict[str, Any]) -> bytes:
    """Build a valid minimal OOXML `.xlsx` workbook for Verified Snapshot export (zero extra dependencies)."""
    rows: list[list[str]] = [
        ["Period", "Field / Ratio", "Category", "Value", "Unit / Status", "Provenance"],
    ]
    for period in snapshot_payload.get("periods", []):
        plabel = str(period.get("period_label", ""))
        curr = str(period.get("currency", "EUR"))
        prov_map = period.get("field_provenance") or {}
        for fid, val in sorted((period.get("extracted_fields") or {}).items()):
            p_info = prov_map.get(fid) if isinstance(prov_map, dict) else None
            p_label = str(p_info.get("provenance_type", "DOCUMENT")) if isinstance(p_info, dict) else "DOCUMENT"
            rows.append([plabel, str(fid), "EXTRACTED", str(val), curr, p_label])
        for fid, val in sorted((period.get("derived_fields") or {}).items()):
            rows.append([plabel, str(fid), "DERIVED", str(val), curr, "DMN_DERIVED"])
        for rid, rmeta in sorted((period.get("ratios") or {}).items()):
            rval = rmeta.get("value") if isinstance(rmeta, dict) else rmeta
            rst = rmeta.get("status", "OK") if isinstance(rmeta, dict) else "OK"
            rows.append([plabel, str(rid), "RATIO", "" if rval is None else str(rval), str(rst), "NEUTRAL_HEALTH"])

    sheet_rows_xml: list[str] = []
    for r_idx, cols in enumerate(rows, start=1):
        cells: list[str] = []
        for c_idx, cell_val in enumerate(cols):
            col_letter = chr(ord("A") + c_idx)
            cells.append(f'<c r="{col_letter}{r_idx}" t="inlineStr"><is><t>{escape(cell_val)}</t></is></c>')
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData></worksheet>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="VerifiedSnapshot" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()
