"""Write contract/admin-openapi.json from the admin FastAPI app. The file is never edited by hand.

uv run python scripts/generate_openapi.py [--check]
"""

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.openapi.utils import get_openapi  # noqa: E402

from app.api.admin.app import app  # noqa: E402

TARGET = ROOT / "contract" / "admin-openapi.json"


def document() -> str:
    spec: dict[str, Any] = get_openapi(
        title=app.title, version=app.version, description=app.description, routes=app.routes
    )
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def main(argv: list[str]) -> int:
    text = document()
    if "--check" in argv:
        if TARGET.exists() and TARGET.read_text(encoding="ascii") == text:
            return 0
        print("contract/admin-openapi.json is out of date; run scripts/generate_openapi.py")
        return 1
    TARGET.write_text(text, encoding="ascii")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
