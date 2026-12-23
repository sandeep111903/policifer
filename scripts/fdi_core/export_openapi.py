"""Export FastAPI OpenAPI 3.1 contract to contracts/openapi-fdi-core.yaml."""

from __future__ import annotations

from pathlib import Path

import yaml

from src.fdi_core.main import create_app


def main() -> None:
    app = create_app()
    schema = app.openapi()
    out_path = Path("contracts/openapi-fdi-core.yaml")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(yaml.safe_dump(schema, sort_keys=False), encoding="utf-8")
    print(f"EXPORTED_OPENAPI={out_path} paths={len(schema.get('paths', {}))}")


if __name__ == "__main__":
    main()
