"""RFC 7523 `private_key_jwt` Machine-to-Machine Authentication (`INTEGRATION_CLIENT`).

Enforces locked Sprint 4 decision (P1-3):
  - Bank LOS / Pega integration clients authenticate using asymmetric RS256/ES256 signed JWT assertions
    (`client_assertion_type = urn:ietf:params:oauth:client-assertion-type:jwt-bearer`).
  - Validates `iss == sub == client_id`, pinned `aud`, `exp <= now + 300s`, unique `jti` anti-replay cache,
    and cryptographic signature against the tenant-registered public key PEM.
  - Issues short-lived (<= 300s) bearer access tokens strictly scoped to `INTEGRATION_CLIENT` and allowed portfolios
    (OPA enforces that `INTEGRATION_CLIENT` can NEVER approve overrides, waive Tier-1 checks, or freeze snapshots).
"""

from __future__ import annotations

import threading
import time
from typing import Any

import jwt

from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.analyst_ports import MachineClientRecord
from src.fdi_core.ports.interfaces import ActorPrincipal

ALLOWED_MACHINE_ALGS: tuple[str, ...] = ("RS256", "ES256")
MAX_ASSERTION_LIFETIME_S = 300


class PrivateKeyJwtAuthenticator:
    """Stateless-key + bounded-JTI anti-replay verifier for RFC 7523 `private_key_jwt`."""

    def __init__(self, *, token_ttl_s: int = 300) -> None:
        self.token_ttl_s = min(max(60, token_ttl_s), 300)
        self._lock = threading.Lock()
        self._seen_jtis: dict[str, float] = {}
        self._issued_tokens: dict[str, tuple[ActorPrincipal, float]] = {}

    def verify_client_assertion(
        self,
        *,
        assertion_jwt: str,
        client_record: MachineClientRecord,
        expected_audience: str,
    ) -> dict[str, Any]:
        """Verify asymmetric signature, claims, expiry window, and single-use `jti`."""
        try:
            header = jwt.get_unverified_header(assertion_jwt)
        except jwt.InvalidTokenError as exc:
            raise FdiProblemError(
                status=401,
                error_code="INVALID_CLIENT_ASSERTION",
                title="Unauthorized",
                detail="Malformed client assertion JWT header.",
            ) from exc

        alg = str(header.get("alg", ""))
        if alg not in ALLOWED_MACHINE_ALGS:
            raise FdiProblemError(
                status=401,
                error_code="INVALID_TOKEN_ALGORITHM",
                title="Unauthorized",
                detail="Only RS256 and ES256 asymmetric algorithms are permitted for private_key_jwt.",
            )

        try:
            claims: dict[str, Any] = jwt.decode(
                assertion_jwt,
                key=client_record.public_key_pem,
                algorithms=[alg],
                audience=expected_audience,
                issuer=client_record.client_id,
                leeway=30,
                options={"require": ["iss", "sub", "aud", "exp", "jti"]},
            )
        except jwt.InvalidTokenError as exc:
            raise FdiProblemError(
                status=401,
                error_code="INVALID_CLIENT_ASSERTION",
                title="Unauthorized",
                detail=f"Client assertion verification failed: {exc}",
            ) from exc

        if str(claims.get("sub")) != client_record.client_id:
            raise FdiProblemError(
                status=401,
                error_code="INVALID_CLIENT_ASSERTION",
                title="Unauthorized",
                detail="Assertion sub must match registered client_id.",
            )

        now = time.time()
        exp = float(claims["exp"])
        if exp - now > MAX_ASSERTION_LIFETIME_S + 30:
            raise FdiProblemError(
                status=401,
                error_code="ASSERTION_LIFETIME_TOO_LONG",
                title="Unauthorized",
                detail="Client assertion lifetime exceeds 300 seconds.",
            )

        jti_key = f"{client_record.tenant_id}:{client_record.client_id}:{claims['jti']}"
        with self._lock:
            self._purge_expired(now)
            if jti_key in self._seen_jtis:
                raise FdiProblemError(
                    status=401,
                    error_code="ASSERTION_REPLAY_DETECTED",
                    title="Unauthorized",
                    detail="Client assertion jti has already been used.",
                )
            self._seen_jtis[jti_key] = exp + 60.0
        return claims

    def issue_machine_token(self, client_record: MachineClientRecord) -> tuple[str, int]:
        """Mint a short-lived opaque/signed machine access token bound to `INTEGRATION_CLIENT`."""
        import secrets

        token = f"fdi_m2m_{secrets.token_urlsafe(32)}"
        principal = ActorPrincipal(
            sub=f"client:{client_record.client_id}",
            tenant_slug=client_record.tenant_slug,
            roles=frozenset({"INTEGRATION_CLIENT"}),
            acr="private_key_jwt",
            auth_age_seconds=0,
            allowed_portfolios=client_record.allowed_portfolios,
        )
        with self._lock:
            self._issued_tokens[token] = (principal, time.time() + self.token_ttl_s)
        return token, self.token_ttl_s

    def resolve_machine_token(self, bearer_token: str) -> ActorPrincipal | None:
        now = time.time()
        with self._lock:
            self._purge_expired(now)
            entry = self._issued_tokens.get(bearer_token)
            if entry is None:
                return None
            principal, exp = entry
            if now >= exp:
                self._issued_tokens.pop(bearer_token, None)
                return None
            return principal

    def _purge_expired(self, now: float) -> None:
        for k in [k for k, v in self._seen_jtis.items() if v < now]:
            self._seen_jtis.pop(k, None)
        for k in [k for k, (_, exp) in self._issued_tokens.items() if exp < now]:
            self._issued_tokens.pop(k, None)
