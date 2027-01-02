package fdi.authz

# Unit tests for OPA RBAC, SoD, Peer-FS Approval, Balanced Step-Up MFA (H7),
# fdi_scopes enforcement (M3), bundle_override_actors, and Mutual Exclusivity.

test_admin_cannot_approve_own_dmn if {
    not allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-1", "tenant_slug": "acme-nl", "roles": ["ADMIN"], "acr": "mfa", "auth_age_seconds": 60},
        "resource": {"tenant_slug": "acme-nl", "request_type": "DMN_NEUTRAL_EDIT", "maker_actor_id": "u-1"}
    }
}

test_mutually_exclusive_admin_and_cro_blocked if {
    not allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-2", "tenant_slug": "acme-nl", "roles": ["ADMIN", "CREDIT_RISK_OFFICER"], "acr": "mfa", "auth_age_seconds": 60},
        "resource": {"tenant_slug": "acme-nl", "request_type": "DMN_NEUTRAL_EDIT", "maker_actor_id": "u-1"}
    }
}

test_cro_approves_dmn_with_mfa if {
    allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-cro", "tenant_slug": "acme-nl", "roles": ["CREDIT_RISK_OFFICER"], "acr": "mfa", "auth_age_seconds": 120},
        "resource": {"tenant_slug": "acme-nl", "request_type": "DMN_NEUTRAL_EDIT", "maker_actor_id": "u-admin"}
    }
}

test_peer_specialist_approves_material_override_same_portfolio if {
    allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-fs2", "tenant_slug": "acme-nl", "roles": ["FINANCIAL_SPECIALIST"], "allowed_portfolios": ["sme-nl"], "acr": "mfa", "auth_age_seconds": 90},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "sme-nl", "request_type": "MATERIAL_OVERRIDE", "maker_actor_id": "u-fs1", "bundle_override_actors": ["u-fs1"]}
    }
}

test_specialist_cannot_self_approve_override if {
    not allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-fs1", "tenant_slug": "acme-nl", "roles": ["FINANCIAL_SPECIALIST"], "allowed_portfolios": ["sme-nl"], "acr": "mfa", "auth_age_seconds": 90},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "sme-nl", "request_type": "MATERIAL_OVERRIDE", "maker_actor_id": "u-fs1", "bundle_override_actors": ["u-fs1"]}
    }
}

test_bundle_override_actor_cannot_approve_bundle if {
    not allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-fs2", "tenant_slug": "acme-nl", "roles": ["FINANCIAL_SPECIALIST"], "allowed_portfolios": ["sme-nl"], "acr": "mfa", "auth_age_seconds": 60},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "sme-nl", "request_type": "MATERIAL_OVERRIDE", "maker_actor_id": "u-fs1", "bundle_override_actors": ["u-fs1", "u-fs2"]}
    }
}

test_cross_tenant_denied if {
    not allow with input as {
        "plane": "tenant",
        "action": "case:read",
        "actor": {"sub": "u-fs1", "tenant_slug": "bank-a", "roles": ["FINANCIAL_SPECIALIST"], "allowed_portfolios": ["p1"]},
        "resource": {"tenant_slug": "bank-b", "portfolio_id": "p1"}
    }
}

test_integration_client_cannot_freeze if {
    not allow with input as {
        "plane": "tenant",
        "action": "snapshot:freeze",
        "actor": {"sub": "svc-los", "tenant_slug": "acme-nl", "roles": ["INTEGRATION_CLIENT"], "allowed_portfolios": ["p1"], "fdi_scopes": ["cases:write", "snapshots:read"], "acr": "mfa", "auth_age_seconds": 10},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "p1"}
    }
}

test_specialist_allowed_when_portfolio_id_is_json_null if {
    allow with input as {
        "plane": "tenant",
        "action": "case:create",
        "actor": {"sub": "u-fs1", "tenant_slug": "acme-nl", "roles": ["FINANCIAL_SPECIALIST"], "allowed_portfolios": ["sme-nl"]},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": null}
    }
}

test_peer_specialist_approves_tier1_waiver_same_portfolio if {
    allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-fs2", "tenant_slug": "acme-nl", "roles": ["FINANCIAL_SPECIALIST"], "allowed_portfolios": ["sme-nl"], "acr": "mfa", "auth_age_seconds": 60},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "sme-nl", "request_type": "TIER1_WAIVER", "maker_actor_id": "u-fs1", "bundle_override_actors": ["u-fs1"]}
    }
}

test_peer_specialist_blocked_cross_portfolio_override if {
    not allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-fs2", "tenant_slug": "acme-nl", "roles": ["FINANCIAL_SPECIALIST"], "allowed_portfolios": ["cre-nl"], "acr": "mfa", "auth_age_seconds": 60},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "sme-nl", "request_type": "MATERIAL_OVERRIDE", "maker_actor_id": "u-fs1", "bundle_override_actors": ["u-fs1"]}
    }
}

test_integration_client_cannot_approve_override if {
    not allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "svc-pega", "tenant_slug": "acme-nl", "roles": ["INTEGRATION_CLIENT"], "allowed_portfolios": ["sme-nl"], "fdi_scopes": ["cases:read"], "acr": "mfa", "auth_age_seconds": 10},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "sme-nl", "request_type": "MATERIAL_OVERRIDE", "maker_actor_id": "u-fs1", "bundle_override_actors": ["u-fs1"]}
    }
}

test_admin_webhook_manage_requires_step_up_mfa if {
    not allow with input as {
        "plane": "tenant",
        "action": "webhook:manage",
        "actor": {"sub": "u-admin", "tenant_slug": "acme-nl", "roles": ["ADMIN"], "acr": "pwd", "auth_age_seconds": 30},
        "resource": {"tenant_slug": "acme-nl"}
    }
    allow with input as {
        "plane": "tenant",
        "action": "webhook:manage",
        "actor": {"sub": "u-admin", "tenant_slug": "acme-nl", "roles": ["ADMIN"], "acr": "mfa", "auth_age_seconds": 30},
        "resource": {"tenant_slug": "acme-nl"}
    }
}

test_admin_materiality_configure_removed if {
    not allow with input as {
        "plane": "tenant",
        "action": "materiality:configure",
        "actor": {"sub": "u-admin", "tenant_slug": "acme-nl", "roles": ["ADMIN"], "acr": "mfa", "auth_age_seconds": 10},
        "resource": {"tenant_slug": "acme-nl"}
    }
}

test_integration_client_fdi_scopes_enforced if {
    allow with input as {
        "plane": "tenant",
        "action": "case:read",
        "actor": {"sub": "client:pega-los", "tenant_slug": "acme-nl", "roles": ["INTEGRATION_CLIENT"], "allowed_portfolios": ["sme-nl"], "fdi_scopes": ["cases:read"]},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "sme-nl"}
    }
    not allow with input as {
        "plane": "tenant",
        "action": "case:create",
        "actor": {"sub": "client:pega-los", "tenant_slug": "acme-nl", "roles": ["INTEGRATION_CLIENT"], "allowed_portfolios": ["sme-nl"], "fdi_scopes": ["cases:read"]},
        "resource": {"tenant_slug": "acme-nl", "portfolio_id": "sme-nl"}
    }
}

test_sprint5_policy_rag_and_exit_export_mfa if {
    allow with input as {
        "plane": "tenant",
        "action": "policy_rag:search",
        "actor": {"sub": "u-fs1", "tenant_slug": "acme-nl", "roles": ["FINANCIAL_SPECIALIST"], "allowed_portfolios": ["sme-nl"]},
        "resource": {"tenant_slug": "acme-nl"}
    }
    not allow with input as {
        "plane": "tenant",
        "action": "exit_export:request",
        "actor": {"sub": "u-admin", "tenant_slug": "acme-nl", "roles": ["ADMIN"], "acr": "pwd", "auth_age_seconds": 10},
        "resource": {"tenant_slug": "acme-nl"}
    }
    allow with input as {
        "plane": "tenant",
        "action": "exit_export:request",
        "actor": {"sub": "u-admin", "tenant_slug": "acme-nl", "roles": ["ADMIN"], "acr": "mfa", "auth_age_seconds": 10},
        "resource": {"tenant_slug": "acme-nl"}
    }
    allow with input as {
        "plane": "tenant",
        "action": "approval:decide",
        "actor": {"sub": "u-cro", "tenant_slug": "acme-nl", "roles": ["CREDIT_RISK_OFFICER"], "acr": "mfa", "auth_age_seconds": 10},
        "resource": {"tenant_slug": "acme-nl", "request_type": "EXIT_EXPORT", "maker_actor_id": "u-admin"}
    }
}

test_auditor_snapshot_and_policy_pack_read_only if {
    allow with input as {
        "plane": "tenant",
        "action": "snapshot:read",
        "actor": {"sub": "u-aud", "tenant_slug": "acme-nl", "roles": ["AUDITOR"]},
        "resource": {"tenant_slug": "acme-nl"}
    }
    allow with input as {
        "plane": "tenant",
        "action": "policy_pack:read",
        "actor": {"sub": "u-aud", "tenant_slug": "acme-nl", "roles": ["AUDITOR"]},
        "resource": {"tenant_slug": "acme-nl"}
    }
    not allow with input as {
        "plane": "tenant",
        "action": "policy_pack:upload",
        "actor": {"sub": "u-aud", "tenant_slug": "acme-nl", "roles": ["AUDITOR"]},
        "resource": {"tenant_slug": "acme-nl"}
    }
}
