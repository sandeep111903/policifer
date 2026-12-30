package fdi.authz

# Standalone FDI (fdi_core) — Starter OPA Authorization & SoD Policy (Sprint 0)
# Enforces 4-role RBAC, mutually exclusive ADMIN/CREDIT_RISK_OFFICER,
# mandatory 4-eyes SoD (maker != checker), peer Financial Specialist approval
# for case overrides/Tier-1 waivers, and DB-loaded portfolio walls.

default allow := false

# Hard invariant: no actor may hold both ADMIN and CREDIT_RISK_OFFICER
role_conflict if {
    "ADMIN" in input.actor.roles
    "CREDIT_RISK_OFFICER" in input.actor.roles
}

# Hard invariant: tenant_slug in verified JWT must match host-resolved tenant
tenant_matches if {
    input.actor.tenant_slug == input.resource.tenant_slug
}

# Portfolio access check (AUDITOR is exempt across the tenant; others need DB-loaded portfolio match)
portfolio_allowed if {
    "AUDITOR" in input.actor.roles
}

portfolio_allowed if {
    not input.resource.portfolio_id
}

portfolio_allowed if {
    input.resource.portfolio_id == null
}

portfolio_allowed if {
    input.resource.portfolio_id == ""
}

portfolio_allowed if {
    input.resource.portfolio_id in input.actor.allowed_portfolios
}

# Step-up MFA freshness check (acr == "mfa" and auth_age_seconds <= 300)
step_up_mfa_ok if {
    input.actor.acr == "mfa"
    input.actor.auth_age_seconds <= 300
}

# 1. Platform Control Plane (/fdi-platform/v1)
allow if {
    input.plane == "platform"
    "PLATFORM_OPERATOR" in input.actor.roles
    step_up_mfa_ok
}

# 2. Financial Specialist case actions (non-approval)
allow if {
    not role_conflict
    tenant_matches
    portfolio_allowed
    "FINANCIAL_SPECIALIST" in input.actor.roles
    input.action in {
        "case:read", "case:create", "document:upload", "document:read",
        "spread:read", "job:read", "job:manage", "row:remap",
        "conflict:resolve", "override:submit", "overlay:toggle", "carry_over:apply",
        "missing_doc:manage", "snapshot:read", "approval:read", "audit:read"
    }
}

# 3. Verified Snapshot freeze requires step-up MFA + Financial Specialist
allow if {
    not role_conflict
    tenant_matches
    portfolio_allowed
    "FINANCIAL_SPECIALIST" in input.actor.roles
    input.action == "snapshot:freeze"
    step_up_mfa_ok
}

# 4. Peer Financial Specialist approval for Case Material Overrides & Tier-1 Waivers
allow if {
    not role_conflict
    tenant_matches
    portfolio_allowed
    "FINANCIAL_SPECIALIST" in input.actor.roles
    input.action == "approval:decide"
    input.resource.request_type in {"MATERIAL_OVERRIDE", "TIER1_WAIVER"}
    input.actor.sub != input.resource.maker_actor_id
    not (input.actor.sub in input.resource.bundle_override_actors)
    step_up_mfa_ok
}

# 5. Credit Risk Officer 4-Eyes approval for Governance & Config changes
allow if {
    not role_conflict
    tenant_matches
    "CREDIT_RISK_OFFICER" in input.actor.roles
    input.action == "approval:decide"
    input.resource.request_type in {
        "DMN_NEUTRAL_EDIT", "POLICY_PACK_PROMOTE", "PROMPT_PROMOTE",
        "SYNONYM_PROMOTE", "CONFIG_CHANGE", "EXIT_EXPORT", "DESTRUCTIVE_ADMIN"
    }
    input.actor.sub != input.resource.maker_actor_id
    step_up_mfa_ok
}

# 6. Admin actions in FDI Control Center (drafting/warmup/monitoring only — never self-approval)
allow if {
    not role_conflict
    tenant_matches
    "ADMIN" in input.actor.roles
    input.action in {
        "onboarding:configure", "dmn:draft", "dmn:dry_run", "dmn:submit",
        "policy_pack:upload", "prompt:draft", "prompt:eval", "prompt:submit",
        "ai_endpoint:warmup", "security:read", "kpi:read",
        "webhook:manage", "machine_client:manage", "materiality:configure"
    }
}

# 7. Auditor strict read-only across tenant
allow if {
    not role_conflict
    tenant_matches
    "AUDITOR" in input.actor.roles
    input.action in {
        "case:read", "spread:read", "document:read", "job:read",
        "approval:read", "audit:read", "audit:export", "security:read", "config:read_redacted"
    }
}

# 8. Machine-to-machine LOS integration client (never approves, freezes, or waives)
allow if {
    tenant_matches
    "INTEGRATION_CLIENT" in input.actor.roles
    input.action in {"case:create", "case:read", "document:upload", "snapshot:read", "job:read"}
}
