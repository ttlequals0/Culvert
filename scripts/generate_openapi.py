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


NO_STORE = {"description": "`no-store`.", "schema": {"type": "string", "enum": ["no-store"]}}
PROBLEM = {"application/json": {"schema": {"$ref": "#/components/schemas/Problem"}}}
# Answers the Worker or the FastAPI handlers give on every route, which no route declares.
EVERY_ROUTE: dict[str, dict[str, Any]] = {
    "308": {
        "description": "A plain `http` request in production, answered before the token check with no body.",
        "headers": {
            "Location": {"description": "The same URL over https.", "schema": {"type": "string"}}
        },
    },
    "404": {
        "description": (
            "No admin route answers: `ADMIN_TOKEN` is unset or under 32 characters (empty body), "
            "or the path or the record does not exist (`not_found`)."
        ),
        "headers": {"Cache-Control": NO_STORE},
        "content": PROBLEM,
    },
    "405": {
        "description": "The path does not serve this method (`method_not_allowed`).",
        "headers": {"Cache-Control": NO_STORE},
        "content": PROBLEM,
    },
    "500": {
        "description": "An unexpected failure, including a database failure (`internal_error`).",
        "headers": {"Cache-Control": NO_STORE},
        "content": PROBLEM,
    },
}


def document() -> str:
    spec: dict[str, Any] = get_openapi(
        title=app.title, version=app.version, description=app.description, routes=app.routes
    )
    for methods in spec["paths"].values():
        for operation in methods.values():
            responses = operation["responses"]
            for status, response in EVERY_ROUTE.items():
                responses[status] = response
            responses["200"]["headers"] = {"Cache-Control": NO_STORE}
            responses["401"]["description"] = "A missing or wrong bearer token (`unauthorized`)."
            responses["401"]["headers"] = {
                "WWW-Authenticate": {"description": "`Bearer`.", "schema": {"type": "string"}},
                "Cache-Control": NO_STORE,
            }
            if "422" in responses:
                responses["422"]["description"] = (
                    "An invalid body or path (`invalid_request`, `invalid_reason` or "
                    "`no_token_in_url`). The input is never echoed."
                )
                responses["422"]["headers"] = {"Cache-Control": NO_STORE}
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
