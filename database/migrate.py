import argparse
import hashlib
from pathlib import Path
import re
import sys

import psycopg

LOCK_ID = 0x41555645524D4947
PATTERN = re.compile(r"^(\d{4})_[a-z][a-z0-9_]*\.sql$")


class MigrationError(Exception):
    pass


def load_migrations(directory: Path) -> list[tuple[int, str, str, str]]:
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        match = PATTERN.fullmatch(path.name)
        if match is None:
            raise MigrationError(f"Invalid migration filename: {path.name}")
        content = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(content.encode("utf-8")).hexdigest()
        migrations.append((int(match[1]), path.name, checksum, content))
    if not migrations:
        raise MigrationError("No SQL migrations found")
    if [item[0] for item in migrations] != list(range(1, len(migrations) + 1)):
        raise MigrationError("Migration numbers must be unique and consecutive from 0001")
    return migrations


def migrate(directory: Path, check_only: bool = False) -> int:
    migrations = load_migrations(directory)
    with psycopg.connect(autocommit=True, connect_timeout=5) as connection:
        connection.execute("SET lock_timeout = '10s'")
        connection.execute("SET statement_timeout = '60s'")
        connection.execute("SET search_path = public, pg_catalog")
        connection.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            exists = connection.execute(
                "SELECT to_regclass('public.schema_migrations') IS NOT NULL"
            ).fetchone()[0]
            if not exists and check_only:
                print("PENDING: migration registry does not exist")
                return 1
            if not exists:
                with connection.transaction():
                    connection.execute(
                        """
                        CREATE TABLE public.schema_migrations (
                            version integer PRIMARY KEY CHECK (version > 0),
                            name text NOT NULL UNIQUE,
                            checksum_sha256 text NOT NULL
                                CHECK (checksum_sha256 ~ '^[0-9a-f]{64}$'),
                            applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
                        )
                        """
                    )
            applied = connection.execute(
                "SELECT version, name, checksum_sha256 "
                "FROM public.schema_migrations ORDER BY version"
            ).fetchall()
            if len(applied) > len(migrations):
                raise MigrationError("Database contains migrations missing from disk")
            for record, migration in zip(applied, migrations):
                if record != migration[:3]:
                    raise MigrationError(
                        f"Migration history/checksum mismatch: {migration[1]}"
                    )
            for _, name, _, _ in migrations[: len(applied)]:
                print(f"SKIP {name}")
            pending = migrations[len(applied) :]
            if check_only:
                for _, name, _, _ in pending:
                    print(f"PENDING {name}")
                if not pending:
                    print("Schema is up to date")
                return int(bool(pending))
            for version, name, checksum, content in pending:
                with connection.transaction():
                    connection.execute(content, prepare=False)
                    connection.execute(
                        "INSERT INTO public.schema_migrations "
                        "(version, name, checksum_sha256) VALUES (%s, %s, %s)",
                        (version, name, checksum),
                    )
                print(f"APPLY {name}")
            print(f"Migrations complete: {len(pending)} applied, {len(applied)} skipped")
            return 0
        finally:
            connection.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply ordered AuVer SQL migrations")
    parser.add_argument(
        "--directory", type=Path, default=Path(__file__).parent / "migrations"
    )
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        return migrate(args.directory, args.check)
    except (MigrationError, OSError, UnicodeError) as error:
        print(f"Migration error: {error}", file=sys.stderr)
        return 1
    except psycopg.Error as error:
        print(f"Migration database error: {type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
