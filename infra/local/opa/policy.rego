package fdi.authz

# Standalone FDI (fdi_core) — Hardened OPA Authorization & SoD Policy (Sprint 4.5)
# Enforces 4-role RBAC, mutually exclusive ADMIN/CREDIT_RISK_OFFICER,
# mandatory 4-eyes SoD (maker != checker, bundle_override_actors), peer Financial Specialist
# approval for case overrides/Tier-1 waivers, balanced step-up MFA (H7 Option B),
# fdi_scopes on INTEGRATION_CLIENT (M3), and DB-loaded portfolio walls.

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

# Step-up MFA freshness check (RFC 9470: acr == "mfa" and auth_age_seconds <= 300)
step_up_mfa_ok if {
    input.actor.acr == "mfa"
    input.actor.auth_age_seconds <= 300
}

# Action -> required scope mapping for INTEGRATION_CLIENT (M3)
integration_action_scope := {
    "case:create": "cases:write",
    "case:read": "cases:read",
    "document:upload": "documents:upload",
    "snapshot:read": "snapshots:read",
    "job:read": "cases:read",
}

integration_scope_ok if {
    req := integration_action_scope[input.action]
    req in input.actor.fdi_scopes
}

integration_scope_ok if {
    input.action == "job:read"
    "jobs:read" in input.actor.fdi_scopes
}

integration_role_exclusive if {
    "INTEGRATION_CLIENT" in input.actor.roles
    not ("ADMIN" in input.actor.roles)
    not ("CREDIT_RISK_OFFICER" in input.actor.roles)
    not ("FINANCIAL_SPECIALIST" in input.actor.roles)
    not ("AUDITOR" in input.actor.roles)
}

# 1. Platform Control Plane (/fdi-platform/v1)
allow if {
    input.plane == "platform"
    "PLATFORM_OPERATOR" in input.actor.roles
    step_up_mfa_ok
}

# 2. Financial Specialist case actions (Maker actions run on normal session — H7 Option B)
allow if {
    not role_conflict
    tenant_matches
    portfolio_allowed
    "FINANCIAL_SPECIALIST" in input.actor.roles
    input.action in {
        "case:read", "case:create", "document:upload", "document:read",
        "spread:read", "job:read", "job:manage", "row:remap",
        "conflict:resolve", "override:submit", "overlay:toggle", "carry_over:apply",
        "missing_doc:manage", "snapshot:read", "approval:read", "audit:read",
        "materiality:read", "policy_rag:search"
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

# 5b. Credit Risk Officer read-only inbox, governance review & policy RAG search
allow if {
    not role_conflict
    tenant_matches
    "CREDIT_RISK_OFFICER" in input.actor.roles
    input.action in {
        "approval:read", "materiality:read", "dmn:read", "policy_pack:read",
        "prompt:read", "policy_rag:search", "security:read", "kpi:read"
    }
}

# 6a. Routine Admin actions in FDI Control Center (drafting/warmup/reads — no self-approval)
allow if {
    not role_conflict
    tenant_matches
    "ADMIN" in input.actor.roles
    input.action in {
        "onboarding:configure", "dmn:read", "dmn:draft", "dmn:dry_run", "dmn:submit",
        "policy_pack:read", "policy_pack:upload", "policy_rag:search",
        "prompt:read", "prompt:draft", "prompt:eval", "prompt:submit",
        "ai_endpoint:warmup", "security:read", "kpi:read",
        "webhook:read", "machine_client:read", "materiality:read"
    }
}

# 6b. High-impact Admin credential, egress & exit-export mutations require fresh step-up MFA (H7 Option B)
allow if {
    not role_conflict
    tenant_matches
    "ADMIN" in input.actor.roles
    input.action in {"webhook:manage", "machine_client:manage", "exit_export:request", "config_change:submit"}
    step_up_mfa_ok
}

# 7. Auditor strict read-only across tenant (incl. snapshot:read & policy_pack:read per G-16)
allow if {
    not role_conflict
    tenant_matches
    "AUDITOR" in input.actor.roles
    input.action in {
        "case:read", "spread:read", "document:read", "job:read",
        "snapshot:read", "policy_pack:read",
        "approval:read", "audit:read", "audit:export", "security:read",
        "config:read_redacted", "materiality:read", "policy_rag:search", "kpi:read"
    }
}

# 8. Machine-to-machine LOS integration client (exclusive role, portfolio-walled, scope-enforced)
allow if {
    tenant_matches
    portfolio_allowed
    integration_role_exclusive
    integration_scope_ok
}
