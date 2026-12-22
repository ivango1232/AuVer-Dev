from concurrent.futures import ThreadPoolExecutor
import csv
from io import StringIO
import json
import os
import subprocess
import sys
from threading import Barrier

from test_delta_versioning import denied, working
from test_editing import write
from test_import import call, db_name, env, initial_version, legacy_dataset, run, upload
from test_snapshot import wait_for_lock
from test_version_comparison import compare, expect, remove
from test_version_history import state
from test_version_integrity import reproduce, valid
from test_version_restore_export import download, endpoint, restore


def save(url, method="hybrid", status=201):
    return write(url + "/versions", "POST", {"message": "Test", "versioning_method": method}, status=status)


def edit(url, value):
    row = call(url + "/rows")["items"][0]
    write(url + "/rows/" + row["row_id"], "PATCH", {"data": {"x": value}}, row["revision"])


def check(db, v, method, physical, depth, records):
    assert (v["versioning_method"], v["storage_method"], v["chain_length"], v["stored_records"]) == (
        method, physical, depth, records)
    actual = db.execute("""
        SELECT is_hybrid, storage_method,
               (SELECT count(*) FROM version_rows WHERE version_id=v.id),
               (SELECT count(*) FROM version_deltas WHERE version_id=v.id),
               (SELECT details FROM audit_log WHERE version_id=v.id AND action='version_created')
        FROM versions v WHERE v.id=%s AND sealed_at IS NOT NULL
    """, (v["id"],)).fetchone()
    assert actual[:4] == (method == "hybrid", physical, records if physical == "snapshot" else 0,
                          records if physical == "delta" else 0)
    assert actual[4]["storage_method"] == physical
    if method == "hybrid":
        assert actual[4]["versioning_method"] == "hybrid"
    assert call(endpoint(v)) == v
    valid(db, v)


def sequence(db):
    key = legacy_dataset(db, [{"x": str(i), "y": value} for i, value in enumerate("ABC", 1)], "policy")["id"]
    url = "/datasets/" + key
    versions = []
    originals = []
    for n, depth in enumerate([0, 1, 2, 3, 4, 0, 1], 1):
        if n == 3:
            write(url + "/rows", "POST", {"data": {"x": "4", "y": "D"}}, status=201)
        elif n == 4:
            remove(url, call(url + "/rows")["items"][1])
        elif n > 1:
            edit(url, str(n * 10))
        original = working(db, key)
        v = save(url)
        assert v["version_number"] == n and v["row_count"] == len(original)
        assert v["parent_version_id"] == (versions[-1]["id"] if versions else None)
        check(db, v, "hybrid", "delta" if depth else "snapshot", depth, 1 if depth else len(original))
        versions.append(v)
        originals.append(original)
        before = state(db)
        save(url, status=409)
        assert state(db) == before
    assert versions[2]["delta_stats"]["added"] == versions[3]["delta_stats"]["deleted"] == 1
    print("PASS default policy S-D-D-D-D-S-D, inserts, deletes, edits, exact physical counts, audit and 409 at every depth")
    before = state(db)
    history = call(url + "/versions?view=history")["items"]
    assert len(history) == 7
    for v, rows, entry in zip(versions, originals, reversed(history), strict=True):
        assert all(entry[k] == value for k, value in v.items() if k != "columns")
        page = call(endpoint(v) + "/rows")
        assert page["total"] == len(rows)
        assert [(r["row_id"], r["row_position"], r["data"]) for r in page["items"]] == [
            (str(uid), pos, json.loads(data)) for uid, pos, data in rows]
        expected = [json.loads(data) for _, _, data in rows]
        filename = "policy_v" + str(v["version_number"])
        assert json.loads(download(v, "json", filename)) == expected
        assert list(csv.reader(StringIO(download(v, "csv", filename)))) == [
            ["x", "y"], *[[r["x"], r["y"]] for r in expected]]
    expect(compare(url, versions[0], versions[1]), 0, 0, 1, 2, 1)
    assert state(db) == before
    for v, rows in zip(versions, originals, strict=True):
        assert reproduce(db, v, rows)[-1]
    print("PASS all 7 Hybrid states, history, CSV/JSON, UUIDs, positions, data, read-only verification and actual restore")

    for field in ("version_number", "created_at", "sealed_at", "chain_length", "stored_records",
                  "is_hybrid", "checksum_sha256", "storage_method"):
        write(url + "/versions", "POST", {"versioning_method": "hybrid", "message": "x", field: "delta"}, status=422)
    denied(db, "UPDATE versions SET is_hybrid=false WHERE dataset_id=%s", "55000", (key,))
    denied(db, "UPDATE version_rows SET data='{}' WHERE dataset_id=%s", "55000", (key,))
    denied(db, "DELETE FROM version_deltas WHERE dataset_id=%s", "55000", (key,))
    edit(url, "rollback")
    before = state(db)
    db.execute("""CREATE FUNCTION reject_event() RETURNS trigger LANGUAGE plpgsql AS $$
                  BEGIN RAISE EXCEPTION 'intentional failure' USING ERRCODE='23514'; END $$""")
    db.execute("CREATE TRIGGER reject_event BEFORE INSERT ON audit_log FOR EACH ROW EXECUTE FUNCTION reject_event()")
    try:
        save(url, status=500)
        assert state(db) == before
    finally:
        db.execute("DROP TRIGGER reject_event ON audit_log")
    print("PASS immutable metadata and content, API inputs, transaction rollback at final audit write")


def mixed(db):
    key = upload(b"x\nstart\nunchanged")["id"]
    url = "/datasets/" + key
    versions = []
    for i, (method, depth) in enumerate([
        ("snapshot", 0), ("delta", 1), ("hybrid", 2), ("delta", 3), ("delta", 4),
        ("hybrid", 0), ("hybrid", 1), ("snapshot", 0), ("hybrid", 1),
        ("delta", 2), ("delta", 3), ("delta", 4), ("delta", 5), ("hybrid", 0),
    ]):
        if i:
            edit(url, str(i))
        v = save(url, method) if i else initial_version(url)
        check(db, v, method, "delta" if depth else "snapshot", depth, 1 if depth else 2)
        versions.append(v)
    for a in versions[:3]:
        for b in versions[:3]:
            page = compare(url, a, b)
            assert page["stats"]["modified"] == int(a != b)
    assert restore(versions[0])["changed"]
    same = save(url)
    assert same["storage_method"] == "delta" and same["checksum_sha256"] == versions[0]["checksum_sha256"]
    assert restore(versions[1])["changed"]
    same = save(url, "snapshot")
    assert same["checksum_sha256"] == versions[1]["checksum_sha256"]
    print("PASS manual Delta counts toward limit and may exceed it, manual Snapshot resets, nine method pairs, equal SHA-256")


def concurrency(db):
    key = upload(b"x\nstart\nother")["id"]
    url = "/datasets/" + key
    initial_version(url)
    for i in range(3):
        edit(url, str(i))
        save(url)
    with ThreadPoolExecutor(2) as pool:
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
            pending = pool.submit(save, url)
            wait_for_lock(db)
            db.execute("""UPDATE dataset_rows SET data='{"x":"manual"}' WHERE dataset_id=%s AND row_position=0""", (key,))
            db.execute("SELECT auver_create_version(%s,'manual','delta')", (key,))
            db.execute("""UPDATE dataset_rows SET data='{"x":"hybrid"}' WHERE dataset_id=%s AND row_position=0""", (key,))
        v = pending.result()
        assert v["version_number"] == 6
        check(db, v, "hybrid", "snapshot", 0, 2)
        edit(url, "one more")
        gate = Barrier(2)

        def request(_):
            gate.wait(timeout=10)
            try:
                return save(url)["version_number"]
            except AssertionError as error:
                assert error.args[0][1] == 409, error
                return 0

        assert sorted(pool.map(request, range(2))) == [0, 7]
    check(db, call(url + "/versions")[0], "hybrid", "delta", 1, 1)
    print("PASS policy selected after waiting for manual Delta, concurrent Hybrid requests 201/409, one version")


def custom(db, admin):
    key = legacy_dataset(db, [{"x": "a"}, {"x": "b"}])["id"]
    url = "/datasets/" + key
    for i, depth in enumerate([0, 1, 2, 0, 1]):
        edit(url, str(i))
        check(db, save(url), "hybrid", "delta" if depth else "snapshot", depth, 1 if depth else 2)
    print("PASS HYBRID_MAX_DELTAS=2 produces S-D-D-S-D")


def suite(db, admin):
    if not __debug__ or db.info.dbname != db_name or db.info.dbname == admin.info.dbname:
        raise RuntimeError("Run with assertions in a separate test database")
    sequence(db)
    mixed(db)
    concurrency(db)


def configuration():
    for value in ["", "0", "-1", "1.5", "four", "1001", "1", "1000"]:
        result = subprocess.run([sys.executable, "-c", "from app.main import app"],
                                env=dict(os.environ, HYBRID_MAX_DELTAS=value), capture_output=True)
        if value in ("1", "1000"):
            assert result.returncode == 0
        else:
            assert result.returncode != 0 and b"HYBRID_MAX_DELTAS must be" in result.stderr
    print("PASS six invalid configurations rejected at backend startup, limits 1 and 1000 accepted")


if __name__ == "__main__":
    configuration()
    env.pop("HYBRID_MAX_DELTAS", None)
    run(suite)
    env["HYBRID_MAX_DELTAS"] = "2"
    run(custom)
