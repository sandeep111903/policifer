"""Mandatory single-command local compilation & pre-push verification gate (INC-23).

Runs every check that GitHub Actions runs before any commit or push:
  1. Ruff lint across src/fdi_core, tests/fdi_core, scripts/fdi_core, and db/alembic/versions
  2. Mypy static type check across src/fdi_core AND all *_live_integration.py test modules
  3. Full pytest across tests/fdi_core/ WITHOUT `--ignore` (live tests import & collect cleanly,
     skipping only when live DB/Keycloak env vars are unset) + coverage >= 85%
  4. Static incident guards (INC-20 Alembic <= 32 chars, INC-21 OPERATOR(extensions.<=>),
     INC-23 full test importability, OPA Rego ↔ Python RBAC parity)
  5. OpenAPI 3.1 contract export & zero-drift verification
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run(label: str, cmd: list[str]) -> None:
    print(f"\n=== [PRE-PUSH] {label} ===", flush=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, check=False)
    if proc.returncode != 0:
        print(f"FAILED: {label} (exit={proc.returncode})", file=sys.stderr)
        sys.exit(proc.returncode)


def main() -> None:
    py = sys.executable
    _run(
        "1/4 Ruff Lint (src, tests, scripts, alembic)",
        [
            py, "-m", "ruff", "check",
            "src/fdi_core", "tests/fdi_core", "scripts/fdi_core", "db/alembic/versions",
        ],
    )
    _run(
        "2/4 Mypy Type Check (src/fdi_core + live integration tests)",
        [
            py, "-m", "mypy", "--explicit-package-bases",
            "src/fdi_core",
            "tests/fdi_core/test_sprint45_live_integration.py",
            "tests/fdi_core/test_sprint5_live_integration.py",
            "tests/fdi_core/test_kie_dmn_live_parity.py",
            "--ignore-missing-imports",
        ],
    )
    _run(
        "3/4 Full Pytest + Static Guards + Coverage (>=85% floor, ZERO --ignore)",
        [
            py, "-m", "pytest",
            "tests/fdi_core/",
            "--cov=src/fdi_core",
            "--cov-report=term",
            "--cov-fail-under=85",
            "-q",
        ],
    )
    _run(
        "4/4 OpenAPI 3.1 Contract Export",
        [py, "scripts/fdi_core/export_openapi.py"],
    )
    print("\nALL LOCAL PRE-PUSH COMPILATION GATES PASSED.", flush=True)


if __name__ == "__main__":
    main()
