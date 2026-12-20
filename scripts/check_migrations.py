#!/usr/bin/env python3
"""Rejects migrations that destroy data or that run_migrations would skip.

Migrations are the MIGRATIONS list in src/cast2md/db/migrations.py. Compared
with the merge base of HEAD and the base ref:

- an existing migration is neither changed nor removed: it has run in
  production and never runs again;
- a new version is above every version on the base, because run_migrations
  applies only versions above the database's current one;
- a new migration contains no DROP, TRUNCATE, DELETE, RENAME, SET NOT NULL or
  column type change, and no ADD COLUMN ... NOT NULL without a DEFAULT: after a
  rollback the previous image runs on the migrated schema.

Statements in src/cast2md/db/schema.py run on every start, so each one is a
CREATE ... IF NOT EXISTS.

    scripts/check_migrations.py [base-ref]     (default: origin/main)
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = "src/cast2md/db/migrations.py"
SCHEMA = "src/cast2md/db/schema.py"

FORBIDDEN = [
    (r"\b(DROP|TRUNCATE|DELETE|RENAME)\b", "a destructive statement"),
    (r"\bSET\s+NOT\s+NULL\b", "SET NOT NULL"),
    (r"\bALTER\s+(COLUMN\s+)?\w+\s+(SET\s+DATA\s+)?TYPE\b", "a column type change"),
    (
        r"\bADD\s+(COLUMN\s+)?(?!.*\bDEFAULT\b)[^,]*\bNOT\s+NULL\b",
        "ADD COLUMN ... NOT NULL without DEFAULT",
    ),
]


def literal(source: str, name: str) -> list:
    """The value of the module-level list `name`, read without importing."""
    for node in ast.parse(source).body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            return ast.literal_eval(node.value)
    raise SystemExit(f"migrations: no literal list {name} found")


def strip_comments(sql: str) -> str:
    return re.sub(r"--.*", "", sql)


def check(base: list[dict], head: list[dict], schema: list[str]) -> list[str]:
    """The violations between the base's and the head's migrations."""
    errors = []
    head_versions = [m["version"] for m in head]
    if head_versions != sorted(set(head_versions)):
        errors.append("versions are not unique and ascending")

    by_version = {m["version"]: m for m in head}
    for old in base:
        if by_version.get(old["version"], {}).get("sql") != old["sql"]:
            errors.append(f"migration {old['version']} exists on the base and was changed")

    known = {m["version"] for m in base}
    highest = max(known, default=0)
    for new in head:
        if new["version"] in known:
            continue
        if new["version"] <= highest:
            errors.append(f"migration {new['version']} is not above {highest}; renumber it")
        for statement in new["sql"]:
            flat = " ".join(strip_comments(statement).split())
            for pattern, what in FORBIDDEN:
                if re.search(pattern, flat, re.IGNORECASE):
                    errors.append(f"migration {new['version']} contains {what}: {flat[:120]}")

    for statement in schema:
        flat = " ".join(strip_comments(statement).split())
        if not re.match(r"CREATE (TABLE|(UNIQUE )?INDEX) IF NOT EXISTS ", flat, re.IGNORECASE):
            errors.append(f"schema.py statement is not CREATE ... IF NOT EXISTS: {flat[:120]}")
    return errors


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


def main() -> int:
    base_ref = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    merge_base = git("merge-base", base_ref, "HEAD").strip()
    errors = check(
        literal(git("show", f"{merge_base}:{MIGRATIONS}"), "MIGRATIONS"),
        literal((ROOT / MIGRATIONS).read_text(), "MIGRATIONS"),
        literal((ROOT / SCHEMA).read_text(), "SCHEMA_STATEMENTS"),
    )
    for error in errors:
        print(f"migrations: {error}", file=sys.stderr)
    if not errors:
        print("migrations ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
