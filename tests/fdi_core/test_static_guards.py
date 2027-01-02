"""Executable static compilation & incident-prevention guards (INC-20, INC-21, INC-23).

Runs unconditionally in every local and CI pytest invocation so defects that
previously surfaced only on real Postgres 16 or GitHub Actions are caught at
local compilation time:
  1. INC-20: Every Alembic revision identifier is <= 32 characters (`VARCHAR(32)`).
  2. INC-21: Zero bare `pgvector` distance operators (`<=>`, `<->`, `<#>`) in
     `src/fdi_core/adapters/postgres*.py` — must use `OPERATOR(extensions.<op>)`.
  3. INC-23: Every `tests/fdi_core/test_*.py` module (including `*_live_integration.py`)
     imports cleanly without `ImportError` / `SyntaxError` (never hidden by `--ignore`).
  4. OPA Rego ↔ Python RBAC parity: every tenant-plane `action="..."` used in
     `src/fdi_core/` exists in both `infra/local/opa/policy.rego` and `security/auth.py`.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_alembic_revision_ids_fit_varchar32() -> None:
    """INC-20 guard: alembic_version.version_num is VARCHAR(32)."""
    versions_dir = REPO_ROOT / "db" / "alembic" / "versions"
    rev_re = re.compile(r'^revision(?:\s*:\s*str)?\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)
    checked = 0
    for mig in sorted(versions_dir.glob("*.py")):
        if mig.name == "__init__.py":
            continue
        m = rev_re.search(mig.read_text(encoding="utf-8"))
        assert m is not None, f"Missing revision declaration in {mig.name}"
        rev_id = m.group(1)
        assert len(rev_id) <= 32, f"Alembic revision '{rev_id}' in {mig.name} exceeds VARCHAR(32) ({len(rev_id)} chars)"
        checked += 1
    assert checked >= 4


def test_no_unqualified_pgvector_operators_in_postgres_adapters() -> None:
    """INC-21 guard: pgvector lives in `extensions`, not `public`; require OPERATOR(extensions.<op>)."""
    adapters_dir = REPO_ROOT / "src" / "fdi_core" / "adapters"
    bare_op_re = re.compile(r"(?<!extensions\.)(<=>|<->|<#>)")
    violations: list[str] = []
    for path in sorted(adapters_dir.glob("postgres*.py")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if bare_op_re.search(line):
                violations.append(f"{path.name}:{lineno}: {stripped}")
    assert not violations, (
        "Unqualified pgvector operator found (must use OPERATOR(extensions.<=>) per INC-21):\n"
        + "\n".join(violations)
    )


def test_all_fdi_core_test_modules_import_cleanly() -> None:
    """INC-23 guard: every test module (including *_live_integration.py) must import cleanly locally."""
    tests_dir = REPO_ROOT / "tests" / "fdi_core"
    imported = 0
    for path in sorted(tests_dir.glob("test_*.py")):
        mod_name = f"tests.fdi_core.{path.stem}"
        importlib.import_module(mod_name)
        imported += 1
    assert imported >= 14


def test_opa_rego_and_python_rbac_tenant_action_parity() -> None:
    """Ensure every tenant-plane action string in src/fdi_core is declared in both OPA Rego and Python RBAC."""
    src_dir = REPO_ROOT / "src" / "fdi_core"
    rego_text = (REPO_ROOT / "infra" / "local" / "opa" / "policy.rego").read_text(encoding="utf-8")
    auth_text = (src_dir / "security" / "auth.py").read_text(encoding="utf-8")

    platform_actions = {"tenant:create", "tenant:suspend", "tenant:offboard", "break_glass:start"}
    actions: set[str] = set()
    for py_file in src_dir.rglob("*.py"):
        for m in re.finditer(r'action\s*=\s*"([a-z0-9_:]+)"', py_file.read_text(encoding="utf-8")):
            act = m.group(1)
            if not act.startswith("platform:") and act not in platform_actions:
                actions.add(act)

    missing_rego = sorted(a for a in actions if f'"{a}"' not in rego_text)
    missing_auth = sorted(a for a in actions if f'"{a}"' not in auth_text)
    assert not missing_rego, f"Tenant actions missing in infra/local/opa/policy.rego: {missing_rego}"
    assert not missing_auth, f"Tenant actions missing in src/fdi_core/security/auth.py: {missing_auth}"


def test_principle_linter_no_pass_breach_verdicts_in_policy_overlay() -> None:
    """G-06 / EU AI Act principle linter: zero PASS/BREACH verdict literals in overlay DMN or reference math."""
    dmn_text = (
        REPO_ROOT / "infra" / "dmn-service" / "src" / "main" / "resources" / "policy-overlay-template.dmn"
    ).read_text(encoding="utf-8")
    assert '"PASS"' not in dmn_text, "Prohibited PASS verdict literal found in policy-overlay-template.dmn"
    assert '"BREACH"' not in dmn_text, "Prohibited BREACH verdict literal found in policy-overlay-template.dmn"
    assert '"WITHIN_REFERENCE"' in dmn_text
    assert '"OUTSIDE_REFERENCE"' in dmn_text

    bp_text = (REPO_ROOT / "src" / "fdi_core" / "validation" / "baseline_packs.py").read_text(encoding="utf-8")
    assert '"PASS"' not in bp_text and '"BREACH"' not in bp_text


def test_principle_linter_no_hardcoded_dek_crypto_shredded_true() -> None:
    """G-21 honesty linter: never claim dek_crypto_shredded=True before Sprint 7 per-tenant DEK envelope encryption."""
    src_dir = REPO_ROOT / "src" / "fdi_core"
    for py_file in src_dir.rglob("*.py"):
        txt = py_file.read_text(encoding="utf-8")
        assert "dek_crypto_shredded=True" not in txt, f"Honesty violation in {py_file.name}: dek_crypto_shredded=True"


def test_principle_linter_no_silent_overwrite_of_platform_seeds_in_migrations() -> None:
    """G-19 migration immutability guard: platform template migrations must use ON CONFLICT DO NOTHING."""
    mig_0003 = (REPO_ROOT / "db" / "alembic" / "versions" / "0003_baseline_pack_cols.py").read_text(encoding="utf-8")
    assert "ON CONFLICT" in mig_0003
    assert "DO UPDATE" not in mig_0003, "0003_baseline_pack_cols.py must use ON CONFLICT DO NOTHING (G-19)"
