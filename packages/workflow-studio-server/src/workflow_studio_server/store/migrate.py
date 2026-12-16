"""Apply the numbered migrations to a PostgreSQL store (06-SPECS section 2.2 item 7).

    python -m workflow_studio_server.store.migrate --database-url postgresql://<user>@<host>/<db> \\
        [--grant-to <application role>]

Runs as its own job with its own identity. Two migration jobs cannot run at once. Each
migration changes tables and indexes only; it never changes a document's body or check.
The database records its schema number and the oldest build schema its migrations still
support. ``--grant-to`` gives the application's role reads and writes on rows, and nothing
that changes a table.
"""

import argparse
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .postgres import MIGRATION_KEY, StoreUnavailable, connect, parse_url

MIGRATIONS = Path(__file__).with_name("migrations")
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
_OLDEST = re.compile(r"^-- oldest_supported: (\d+)$", re.MULTILINE)
_ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    oldest_supported: int
    sql: str


def load(directory: Path = MIGRATIONS) -> list[Migration]:
    found = []
    for path in sorted(directory.iterdir()):
        match = _NAME.match(path.name)
        if not match:
            continue
        sql = path.read_text()
        oldest = _OLDEST.search(sql)
        if oldest is None:
            raise ValueError(f"{path.name} does not name the oldest build it supports.")
        found.append(Migration(int(match[1]), path.stem, int(oldest[1]), sql))
    numbers = [m.number for m in found]
    if numbers != list(range(1, len(found) + 1)):
        raise ValueError("Migrations must be numbered 1, 2, 3 ... without gaps.")
    return found


def _statements(sql: str) -> list[str]:
    body = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    # Trigger functions use PostgreSQL dollar-quoted bodies containing semicolons.
    # Leave the quoted body intact for the driver, which executes one statement at a time.
    statements = []
    start = 0
    quote = None
    for token in re.finditer(r"\$(?:[A-Za-z_]\w*)?\$|;", body):
        word = token.group()
        if quote is not None:
            if word == quote:
                quote = None
        elif word == ";":
            if statement := body[start : token.start()].strip():
                statements.append(statement)
            start = token.end()
        else:
            quote = word
    if quote is not None:
        raise ValueError("Unterminated dollar-quoted migration body.")
    if statement := body[start:].strip():
        statements.append(statement)
    return statements


def migrate(
    url: str,
    *,
    directory: Path = MIGRATIONS,
    grant_to: str | None = None,
    password: Callable[[], str] | None = None,
) -> int:
    """Apply what is missing; return the schema number. Refuses if another job is running."""
    if grant_to is not None and not _ROLE.match(grant_to):
        raise ValueError("The application role must be a plain lower-case name.")
    migrations = load(directory)
    db: Any = connect(parse_url(url), password, application="studio-migrate")
    try:
        [[locked]] = db.run("SELECT pg_try_advisory_lock(:key)", key=MIGRATION_KEY)
        if not locked:
            raise StoreUnavailable("Another migration job is running.")
        db.run("BEGIN")
        try:
            db.run(
                "CREATE TABLE IF NOT EXISTS studio_migrations (number INTEGER PRIMARY KEY, "
                "name TEXT NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            db.run(
                "CREATE TABLE IF NOT EXISTS studio_schema (id INTEGER PRIMARY KEY CHECK (id = 1), "
                "number INTEGER NOT NULL, oldest_supported INTEGER NOT NULL)"
            )
            applied = {row[0] for row in db.run("SELECT number FROM studio_migrations")}
            number = max(applied, default=0)
            for migration in migrations:
                if migration.number in applied:
                    continue
                for statement in _statements(migration.sql):
                    db.run(statement)
                db.run(
                    "INSERT INTO studio_migrations (number, name) VALUES (:n, :name)",
                    n=migration.number,
                    name=migration.name,
                )
                number = migration.number
            oldest = max((m.oldest_supported for m in migrations if m.number <= number), default=0)
            db.run(
                "INSERT INTO studio_schema (id, number, oldest_supported) VALUES (1, :n, :o) "
                "ON CONFLICT (id) DO UPDATE SET number = excluded.number, "
                "oldest_supported = excluded.oldest_supported",
                n=number,
                o=oldest,
            )
            if grant_to is not None:
                db.run(f"GRANT SELECT, INSERT, UPDATE, DELETE ON documents TO {grant_to}")
                db.run(f"GRANT SELECT ON studio_schema, studio_migrations TO {grant_to}")
                if number >= 6:
                    db.run(f"GRANT SELECT, INSERT, UPDATE ON studio_audit_revisions TO {grant_to}")
            db.run("COMMIT")
        except BaseException:
            db.run("ROLLBACK")
            raise
        return number
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m workflow_studio_server.store.migrate")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--grant-to")
    args = parser.parse_args(argv)
    try:
        number = migrate(args.database_url, grant_to=args.grant_to)
    except (StoreUnavailable, ValueError) as error:
        print(f"migration_refused: {error}", file=sys.stderr)
        return 2
    print(f"schema {number}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
