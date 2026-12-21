from pathlib import Path
import sys

import psycopg
from psycopg import sql

TABLES = ("datasets", "dataset_rows", "versions", "version_rows", "audit_log", "version_deltas")


def counts(connection: psycopg.Connection) -> dict[str, int]:
    return {
        table: connection.execute(
            sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(table))
        ).fetchone()[0]
        for table in TABLES
    }


def main() -> int:
    passed = []
    with psycopg.connect(autocommit=True, connect_timeout=5) as connection:
        def notice(diagnostic):
            message = diagnostic.message_primary
            if message.startswith("PASS:"):
                passed.append(message)
                print(message)

        connection.add_notice_handler(notice)
        before = counts(connection)
        connection.execute(
            (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8"),
            prepare=False,
        )
        after = counts(connection)
        if before != after:
            raise RuntimeError("SQL test rollback did not preserve business table counts")
        print(f"PASS: outer ROLLBACK preserved row counts: {after}")
        print(f"SQL checks passed: {len(passed) + 1}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
