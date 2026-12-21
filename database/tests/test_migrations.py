import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]


def run_migration(environment, directory, expected=0, *extra):
    result = subprocess.run(
        [sys.executable, str(ROOT / "migrate.py"), "--directory", str(directory), *extra],
        env=environment,
        text=True,
        capture_output=True,
        timeout=30,
    )
    if result.returncode != expected:
        raise RuntimeError(f"Unexpected migration result: {result.stdout} {result.stderr}")
    return result


def history(connection):
    return connection.execute(
        "SELECT version, name, checksum_sha256, applied_at "
        "FROM public.schema_migrations ORDER BY version"
    ).fetchall()


def main() -> int:
    database_name = f"auver_migration_test_{uuid.uuid4().hex}"
    environment = dict(os.environ, PGDATABASE=database_name)
    with psycopg.connect(autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(
            sql.Identifier(database_name)
        ))
        try:
            with tempfile.TemporaryDirectory(prefix="auver-migrations-") as temporary:
                directory = Path(temporary)
                for source in (ROOT / "migrations").glob("*.sql"):
                    shutil.copyfile(source, directory / source.name)
                first = run_migration(environment, directory)
                if "APPLY 0001_initial_schema.sql" not in first.stdout:
                    raise RuntimeError("Initial migration was not applied")
                print("PASS: migration applied in a separate PostgreSQL test database")
                with psycopg.connect(dbname=database_name, autocommit=True) as connection:
                    initial_history = history(connection)
                    repeated = run_migration(environment, directory)
                    count = len(initial_history)
                    if history(connection) != initial_history or f"0 applied, {count} skipped" not in repeated.stdout:
                        raise RuntimeError("Applied migration was changed or repeated")
                    run_migration(environment, directory, 0, "--check")
                    print("PASS: repeated apply and --check preserve migration checksum and applied_at")

                    initial_file = directory / "0001_initial_schema.sql"
                    initial_text = initial_file.read_text()
                    initial_file.write_text(initial_text + "\n-- checksum tamper test\n")
                    result = run_migration(environment, directory, 1)
                    if "checksum mismatch" not in result.stderr:
                        raise RuntimeError("Migration drift was not detected")
                    initial_file.write_text(initial_text)
                    if history(connection) != initial_history:
                        raise RuntimeError("Checksum mismatch changed the migration history")
                    print("PASS: editing an applied migration is rejected without changing history")

                    failure = directory / f"{count+1:04}_failure_probe.sql"
                    failure.write_text("CREATE TABLE public.auver_failure_probe(id integer); SELECT 1/0;\n")
                    run_migration(environment, directory, 1, "--check")
                    run_migration(environment, directory, 1)
                    if connection.execute("SELECT to_regclass('public.auver_failure_probe')").fetchone()[0] is not None:
                        raise RuntimeError("Failed migration left partial DDL")
                    if history(connection) != initial_history:
                        raise RuntimeError("Failed migration was recorded as applied")
                    print("PASS: failing migration rolls back its DDL and registry entry")
                    failure.unlink()

                    gap = directory / f"{count+2:04}_gap_probe.sql"
                    gap.write_text("SELECT 1;\n")
                    result = run_migration(environment, directory, 1)
                    if "consecutive" not in result.stderr:
                        raise RuntimeError("Migration numbering gap was accepted")
                    gap.unlink()
                    print("PASS: migration number gaps are rejected")

                    duplicate = directory / "0001_duplicate.sql"
                    duplicate.write_text("SELECT 1;\n")
                    run_migration(environment, directory, 1)
                    duplicate.unlink()
                    print("PASS: duplicate migration numbers are rejected")

                    concurrent = directory / f"{count+1:04}_concurrent_probe.sql"
                    concurrent.write_text(
                        "SELECT pg_sleep(1); CREATE TABLE public.auver_concurrent_probe(id integer);\n"
                    )
                    command = [sys.executable, str(ROOT / "migrate.py"), "--directory", str(directory)]
                    processes = [subprocess.Popen(command, env=environment, text=True,
                                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                                 for _ in range(2)]
                    outputs = []
                    for process in processes:
                        output, error = process.communicate(timeout=30)
                        if process.returncode != 0:
                            raise RuntimeError(f"Concurrent migration failed: {output} {error}")
                        outputs.append(output)
                    if sum(output.count(f"APPLY {concurrent.name}") for output in outputs) != 1:
                        raise RuntimeError("Concurrent migration ran more than once")
                    if len(history(connection)) != count + 1:
                        raise RuntimeError("Concurrent migration history is inconsistent")
                    print("PASS: two concurrent runners apply a migration exactly once")

                    concurrent.unlink()
                    run_migration(environment, directory, 1)
                    print("PASS: an applied migration missing from disk is rejected")

                    try:
                        with connection.transaction():
                            connection.execute(
                                "INSERT INTO public.datasets (name, columns) VALUES ('rollback', '[\"x\"]')"
                            )
                            connection.execute("SELECT 1/0")
                    except psycopg.errors.DivisionByZero:
                        pass
                    if connection.execute("SELECT count(*) FROM public.datasets").fetchone()[0] != 0:
                        raise RuntimeError("Failed transaction left a dataset")
                    print("PASS: a real SQL error rolls back all preceding writes in its transaction")

                    try:
                        with connection.transaction():
                            connection.execute(
                                "INSERT INTO public.datasets (id,name,columns) "
                                "VALUES ('10000000-0000-0000-0000-000000000099','draft','[\"x\"]')"
                            )
                            connection.execute(
                                "INSERT INTO public.versions "
                                "(dataset_id,version_number,storage_method,row_count,checksum_sha256) "
                                "VALUES ('10000000-0000-0000-0000-000000000099',1,'snapshot',0,repeat('a',64))"
                            )
                    except psycopg.errors.CheckViolation:
                        pass
                    else:
                        raise RuntimeError("An unsealed version was committed")
                    if connection.execute("SELECT count(*) FROM public.datasets").fetchone()[0] != 0:
                        raise RuntimeError("Deferred constraint failure did not roll back its dataset")
                    print("PASS: COMMIT rejects an unsealed version and rolls back its whole transaction")
            print("Migration/transaction checks passed: 10")
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                sql.Identifier(database_name)
            ))
            print("Temporary test database removed; application data was not used")
    return 0


if __name__ == "__main__":
    sys.exit(main())
