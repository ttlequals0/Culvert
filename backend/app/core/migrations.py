"""Apply the SQL files in migrations/ in name order, for tests and local tools.

D1 uses `pywrangler d1 migrations apply`. One statement per `;` at a line end, none inside a string.
"""

from pathlib import Path

from app.core.database import Database

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


def split_statements(sql: str) -> list[str]:
    statements: list[str] = []
    current: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        current.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(current))
            current = []
    if current:
        raise ValueError("migration ends inside a statement")
    return statements


async def apply_migrations(db: Database, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply every file in name order and return the names."""
    applied: list[str] = []
    for path in sorted(directory.glob("*.sql")):
        for statement in split_statements(path.read_text(encoding="utf-8")):
            await db.execute(statement)
        applied.append(path.name)
    return applied
