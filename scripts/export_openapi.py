"""Write the API's OpenAPI schema to web/openapi.json (input for the web app's typed client).

make web-types     (exports the schema, then generates web/src/api/schema.d.ts)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from app.core.config import PROJECT_ROOT, Settings
from app.main import create_app


def main() -> int:
    app = create_app(Settings(app_env="local"))
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT_ROOT / "web" / "openapi.json"
    target.write_text(json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
