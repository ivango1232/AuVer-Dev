import argparse
from datetime import datetime
import json
from uuid import UUID, uuid4

from psycopg import sql

from test_editing import write
from test_import import call, db_name, initial_version, run, upload
from test_snapshot import create
from test_version_history import state
from test_version_restore_export import endpoint, matches, restore


def verify(db, version):
    before = state(db)
    path = endpoint(version) + "/verify"
    first = call(path)
    second = call(path)
    start = datetime.fromisoformat(first.pop("checked_at"))
    end = datetime.fromisoformat(second.pop("checked_at"))
    assert start.tzinfo and start <= end <= db.execute("SELECT clock_timestamp()").fetchone()[0]
    assert first == second and state(db) == before
    assert first["version_id"] == version["id"] and first["version_number"] == version["version_number"]
    assert first["storage_method"] == version["storage_method"]
    assert first["versioning_method"] == version["versioning_method"]
    return first


def valid(db, version):
    result = verify(db, version)
    assert result["status"] == "verified" and result["row_count_matches"] and result["checksum_matches"]
    assert result["expected_row_count"] == result["actual_row_count"] == version["row_count"]
    assert result["stored_checksum_sha256"] == result["computed_checksum_sha256"] == version["checksum_sha256"]


def reproduce(db, version, original):
    valid(db, version)
    before = state(db)
    restored = restore(version)
    matches(db, version)
    rows = db.execute("""
        SELECT row_id, row_position, data::text FROM dataset_rows WHERE dataset_id=%s ORDER BY row_position
    """, (version["dataset_id"],)).fetchall()
    assert rows == original and len(rows) == version["row_count"]
    after = state(db)
    assert before[2:4] == after[2:4] and before[5] == after[5]
    digest = db.execute("SELECT checksum_sha256 FROM auver_snapshot_digest(%s)", (version["dataset_id"],)).fetchone()[0]
    assert digest == version["checksum_sha256"]
    return version["version_number"], len(rows), version["checksum_sha256"], digest, restored["changed"]


def copy_history(db, source, key):
    with source.transaction():
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        dataset = source.execute("SELECT name, columns::text FROM datasets WHERE id=%s", (key,)).fetchone()
        if not dataset:
            raise ValueError("Dataset not found")
        versions = source.execute("""
            SELECT id, version_number, parent_version_id, row_count, checksum_sha256, is_hybrid, storage_method
            FROM versions WHERE dataset_id=%s AND sealed_at IS NOT NULL ORDER BY version_number
        """, (key,)).fetchall()
        if not versions or any(v[-1] not in ("snapshot", "delta") for v in versions):
            raise ValueError("A nonempty Snapshot/Delta history is required")
        db.execute("INSERT INTO datasets(id,name,columns) VALUES (%s,%s,%s::jsonb)", (key, *dataset))
        copies = []
        for vid, number, parent, count, checksum, hybrid, method in versions:
            rows = source.execute("""
                SELECT row_id,row_position,data::text FROM auver_version_rows(%s,%s) ORDER BY row_position
            """, (key, vid)).fetchall()
            with db.transaction():
                db.execute("""
                    INSERT INTO versions(id,dataset_id,version_number,parent_version_id,row_count,
                                         checksum_sha256,is_hybrid,storage_method)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                """, (vid, key, number, parent, count, checksum, hybrid, method))
                with db.cursor() as cur:
                    if method == "snapshot":
                        cur.executemany("""
                            INSERT INTO version_rows(dataset_id,version_id,row_id,row_position,data)
                            VALUES (%s,%s,%s,%s,%s::jsonb)
                        """, [(key, vid, *r) for r in rows])
                    else:
                        changes = source.execute("""
                            SELECT dataset_id,version_id,row_id,operation,row_position,data::text
                            FROM version_deltas WHERE dataset_id=%s AND version_id=%s
                        """, (key, vid)).fetchall()
                        cur.executemany("""
                            INSERT INTO version_deltas(dataset_id,version_id,row_id,operation,row_position,data)
                            VALUES (%s,%s,%s,%s,%s,%s::jsonb)
                        """, changes)
                db.execute("UPDATE versions SET sealed_at=clock_timestamp() WHERE id=%s", (vid,))
            copies.append((dict(id=str(vid), dataset_id=str(key), version_number=number, row_count=count,
                                versioning_method="hybrid" if hybrid else method, storage_method=method,
                                checksum_sha256=checksum, columns=json.loads(dataset[1])), rows))
    return copies


def damage(db, table, trigger, statement, params):
    if db.info.dbname != db_name or not db_name.startswith("auver_import_test_"):
        raise RuntimeError("Only the suite's temporary database is allowed")
    def alter(mode):
        return sql.SQL("ALTER TABLE public.{} {} TRIGGER {}").format(
            sql.Identifier(table), sql.SQL(mode), sql.Identifier(trigger)
        )

    with db.transaction():
        db.execute(alter("DISABLE"))
        assert db.execute(statement, params).rowcount == 1
        db.execute(alter("ENABLE"))


def mismatches(db):
    for case, statement, count in [
        ("cell", "UPDATE version_rows SET data='{\"x\":\"new\"}' WHERE version_id=%s AND row_position=0", 2),
        ("insert", """INSERT INTO version_rows(dataset_id,version_id,row_id,row_position,data)
                       SELECT dataset_id,id,gen_random_uuid(),2,'{"x":"extra"}' FROM versions WHERE id=%s""", 3),
        ("delete", "DELETE FROM version_rows WHERE version_id=%s AND row_position=1", 1),
        ("order", "UPDATE version_rows SET row_position=3 WHERE version_id=%s AND row_position=0", 2),
        ("stored SHA-256", "UPDATE versions SET checksum_sha256=repeat('0',64) WHERE id=%s", 2),
        ("count only", "UPDATE versions SET row_count=3 WHERE id=%s", 2),
    ]:
        key = upload(b"x\nfirst\nsecond")["id"]
        version = initial_version("/datasets/" + key)
        valid(db, version)
        if statement.startswith("UPDATE versions "):
            table, trigger = "versions", "versions_guard_write"
        else:
            table = "version_rows"
            trigger = "version_rows_guard_insert" if case == "insert" else "version_rows_no_mutation"
        damage(db, table, trigger, statement, (version["id"],))
        result = verify(db, version)
        assert result["status"] == "mismatch"
        assert result["actual_row_count"] == count
        assert result["expected_row_count"] == (3 if case == "count only" else 2)
        assert result["row_count_matches"] == (case not in ("insert", "delete", "count only"))
        assert result["checksum_matches"] == (case == "count only")
        print(f"PASS isolated mismatch: {case}, SHA-256 match={result['checksum_matches']}, "
              f"rows={result['actual_row_count']}/{result['expected_row_count']}")


def suite(db, admin, key):
    if db.info.dbname != db_name or db.info.dbname == admin.info.dbname:
        raise RuntimeError("Expected separate test database")
    assert db.execute("""
        SELECT has_function_privilege('auver_app','auver_verify_snapshot(uuid,uuid)','EXECUTE'),
               has_function_privilege('public','auver_verify_snapshot(uuid,uuid)','EXECUTE'),
               has_function_privilege('auver_app','auver_snapshot_digest(uuid,uuid)','EXECUTE')
    """).fetchone() == (True, False, False)
    print("PASS restricted verifier, raw digest remains private")
    d = upload(b'[{"z":"0001","a":[null,true]},{"z":"0002","a":[2]},{"z":"0003","a":[]}]', "test.json")
    root = "/datasets/" + d["id"]
    row = call(root + "/rows")["items"][1]
    write(root + "/rows/" + row["row_id"], "DELETE", None, row["revision"])
    saved = create(root)
    original = db.execute("SELECT row_id,row_position,data::text FROM dataset_rows WHERE dataset_id=%s ORDER BY row_position",
                          (d["id"],)).fetchall()
    for r in call(root + "/rows")["items"]:
        write(root + "/rows/" + r["row_id"], "DELETE", None, r["revision"])
    empty = create(root)
    assert reproduce(db, saved, original)[-1]
    assert reproduce(db, empty, [])[-1]
    print("PASS repeated verification without writes, real restore with position gaps, nested values and empty snapshot")

    wrong = "/datasets/" + upload(b"x\n1")["id"]
    for path in [wrong + "/versions/" + saved["id"], root + "/versions/" + str(uuid4()),
                 "/datasets/" + str(uuid4()) + "/versions/" + saved["id"]]:
        call(path + "/verify", 404)
    path = endpoint(saved) + "/verify"
    call(root + "/versions/bad/verify", 422)
    call(path + "?checked_at=1", 422)
    call(path, 422, body=b'{"checksum_sha256":"bad"}', method="GET")
    call(path, 405, method="POST")
    initial_version(wrong)
    write(wrong + "/rows", "POST", {"data": {"x": "2"}}, status=201)
    alternative = write(wrong + "/versions", "POST", {"message": "test", "storage_method": "delta"}, status=201)
    damage(db, "versions", "versions_guard_write",
           "UPDATE versions SET version_number=3 WHERE id=%s", (alternative["id"],))
    result = call(endpoint(alternative) + "/verify")
    assert result["status"] == "unavailable" and result["storage_method"] == "delta"
    assert all(result[field] is None for field in ("computed_checksum_sha256", "actual_row_count",
                                                  "checksum_matches", "row_count_matches"))
    print("PASS missing/foreign IDs, invalid parameters and body, forbidden POST, broken chain unavailable")
    mismatches(db)
    if key:
        copies = copy_history(db, admin, key)
        results = [reproduce(db, version, rows) for version, rows in copies]
        print("REPRO  Isolated restore | UUIDs, positions, column order, cell values and counts")
        for number, size, stored, actual, changed in results:
            print(f"REPRO  v{number} | {size} rows | {'restored' if changed else 'already identical'} | PASS")
            print("REPRO  Stored   SHA-256 " + stored)
            print("REPRO  Restored SHA-256 " + actual)
        print(f"REPRO  PASS: {len(results)} versions reproduced. Source database read-only.")
    admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(db_name)))
    call(path, 503)
    print("PASS isolated PostgreSQL outage returns 503")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset-id", type=UUID, help="Copy Snapshot/Delta history for an isolated restore test")
    args = parser.parse_args()
    run(lambda db, admin: suite(db, admin, args.dataset_id))
