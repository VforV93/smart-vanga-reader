"""Dump the OpenAPI schema to ``apps/api/openapi.json``.

Used by the frontend codegen (``apps/web``): no need for the server to
be running to regenerate types. Skips the ~1 GB model warm-up by
forcing ``SVR_WARM_MODEL=false`` before the app is imported.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> int:
    os.environ["SVR_WARM_MODEL"] = "false"
    from svr_api.main import create_app

    app = create_app()
    schema = app.openapi()

    out = Path(__file__).resolve().parent.parent / "openapi.json"
    out.write_text(json.dumps(schema, indent=2))
    print(f"wrote {out} ({len(json.dumps(schema))} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
