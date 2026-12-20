"""Write the API's OpenAPI schema to a file (input of the frontend's generated types)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import SecretStr

from netsight_backend.api.app import create_app
from netsight_backend.settings import ApiSettings


def main() -> None:
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "frontend/openapi.json")
    schema = create_app(ApiSettings(jwt_secret=SecretStr("x" * 32))).openapi()
    target.write_text(
        json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {target}")


if __name__ == "__main__":
    main()
