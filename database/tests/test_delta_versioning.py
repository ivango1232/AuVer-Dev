from concurrent.futures import ThreadPoolExecutor
import csv
from io import StringIO
import json
from threading import Barrier

import psycopg

from test_editing import write
from test_import import call, db_name, initial_version, legacy_dataset, run, upload
from test_snapshot import create, digest
from test_version_comparison import compare, expect, remove
from test_version_history import state
from test_version_integrity import damage, reproduce, valid, verify
from test_version_restore_export import download, endpoint, restore


def delta(url, status=201):
    return write(url + "/versions", "POST", {"message": "Changes", "storage_method": "delta"}, status=status)


def working(db, key):
    return db.execute("""
        SELECT row_id, row_position, data::text FROM dataset_rows WHERE dataset_id=%s ORDER BY row_position
    """, (key,)).fetchall()


def stats(db, version, records, added=0, deleted=0, updated=0, moved=0):
    assert version["storage_method"] == "delta"
    assert version["delta_stats"] == dict(records=records, added=added, deleted=deleted,
                                          updated=updated, moved=moved)
    assert db.execute("""
        SELECT (SELECT count(*) FROM version_rows WHERE version_id=v.id),
               (SELECT count(*) FROM version_deltas WHERE version_id=v.id),
               (SELECT count(*) FROM audit_log WHERE version_id=v.id AND action='version_created'
                AND details->>'storage_method'='delta' AND details->>'checksum_sha256'=v.checksum_sha256)
        FROM versions v WHERE v.id=%s
    """, (version["id"],)).fetchone() == (0, records, 1)


def denied(db, query, code, params=()):
    try:
        with db.transaction(force_rollback=True):
            db.execute(query, params)
    except psycopg.Error as error:
        assert error.sqlstate == code, (error, code)
    else:
        raise AssertionError(query)


def history(db):
    key = legacy_dataset(db, [{"a": str(i), "b": value} for i, value in enumerate("ABCD", 1)], "changes")["id"]
    url = "/datasets/" + key
    before = state(db)
    delta(url, 409)
    write(url + "/versions", "POST", {"storage_method": "unknown", "message": "invalid"}, status=422)
    denied(db, """INSERT INTO versions(dataset_id, version_number, storage_method, row_count, checksum_sha256)
                  VALUES (%s,1,'delta',0,repeat('0',64))""", "23514", (key,))
    assert before == state(db)
    versions = []
    originals = []

    def save(method=delta):
        originals.append(working(db, key))
        version = method(url)
        assert version["parent_version_id"] == (versions[-1]["id"] if versions else None)
        assert version["version_number"] == len(versions) + 1
        assert version["row_count"] == len(originals[-1])
        versions.append(version)
        return version

    first = save(create)
    a, b, c, d = call(url + "/rows")["items"]
    write(url + "/rows/" + a["row_id"], "PATCH", {"data": {"b": "Edited"}}, a["revision"])
    second = save()
    stats(db, second, 1, updated=1)
    before = state(db)
    delta(url, 409)
    create(url, status=409)
    assert before == state(db)
    print("PASS first Delta blocked by SQL and API, default Snapshot, one-cell change, no-op 409")

    write(url + "/rows/" + b["row_id"], "PATCH", {"data": {"a": "22", "b": "New"}}, b["revision"])
    remove(url, c)
    write(url + "/rows", "POST", {"data": {"a": "5", "b": "E"}}, status=201)
    db.execute("UPDATE dataset_rows SET row_position=1-row_position WHERE dataset_id=%s AND row_position<2", (key,))
    third = save()
    stats(db, third, 4, added=1, deleted=1, updated=1, moved=2)
    ops = db.execute("""
        SELECT row_id::text,operation,row_position,data FROM version_deltas WHERE version_id=%s
    """, (third["id"],)).fetchall()
    assert (a["row_id"], "move", 1, None) in ops
    assert (b["row_id"], "update", 0, {"a": "22", "b": "New"}) in ops
    assert (c["row_id"], "delete", None, None) in ops
    assert d["row_id"] not in [r[0] for r in ops]
    db.execute("DELETE FROM dataset_rows WHERE dataset_id=%s", (key,))
    empty = save()
    stats(db, empty, 4, deleted=4)
    assert download(empty, "json", "changes_v4") == "[]"
    assert restore(first)["changed"]
    fifth = save()
    stats(db, fifth, 4, added=4)
    assert first["checksum_sha256"] == fifth["checksum_sha256"]
    assert restore(second)["changed"]
    sixth = save(create)
    assert sixth["checksum_sha256"] == second["checksum_sha256"]
    assert restore(third)["changed"]
    seventh = save()
    stats(db, seventh, 4, added=1, deleted=1, updated=1, moved=2)
    assert seventh["checksum_sha256"] == third["checksum_sha256"]
    print("PASS mixed chain S-D-D-D-D-S-D, insert/delete, multi-cell edit + move, move only, empty, equal SHA-256")

    before = state(db)
    entries = call(url + "/versions?view=history")["items"]
    assert len(entries) == len(versions)
    for version, original, entry in zip(versions, originals, reversed(entries), strict=True):
        assert entry["delta_stats"] == version["delta_stats"] and entry["id"] == version["id"]
        assert call(endpoint(version)) == version
        items = call(endpoint(version) + "/rows")["items"]
        assert [(r["row_id"], r["row_position"], r["data"]) for r in items] == [
            (str(uid), pos, json.loads(data)) for uid, pos, data in original]
    assert call(endpoint(third) + "/rows?page_size=1&page=2")["items"][0]["row_id"] == a["row_id"]
    expect(compare(url, first, second), 0, 0, 1, 3, 1)
    expect(compare(url, second, first), 0, 0, 1, 3, 1)
    expect(compare(url, second, third), 1, 1, 2, 1, 2)
    expect(compare(url, first, sixth), 0, 0, 1, 3, 1)
    expect(compare(url, fifth, first), 0, 0, 0, 4, 0)
    expected = [json.loads(row[2]) for row in originals[2]]
    assert json.loads(download(third, "json", "changes_v3")) == expected
    assert list(csv.reader(StringIO(download(third, "csv", "changes_v3")))) == [
        ["a", "b"], *[[r["a"], r["b"]] for r in expected]]
    assert state(db) == before
    for version, original in zip(versions, originals, strict=True):
        assert reproduce(db, version, original)[-1]
        assert restore(version) == {"changed": False}
    print("PASS all 7 historical states: metadata, paging, four Diff combinations, CSV/JSON, UUIDs, positions, data, restore, verification")
    return url, third


def protections(db, url, version):
    key = version["dataset_id"]
    before = state(db)
    for query in ("UPDATE version_deltas SET data=NULL", "DELETE FROM version_deltas", "TRUNCATE version_deltas",
                  "INSERT INTO version_deltas SELECT * FROM version_deltas LIMIT 1",
                  "UPDATE versions SET message='bad' WHERE storage_method='delta'"):
        denied(db, query, "55000")
    denied(db, """INSERT INTO version_deltas(dataset_id,version_id,row_id,operation)
                  VALUES(gen_random_uuid(),%s,gen_random_uuid(),'delete')""", "23503", (version["id"],))
    for mode in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
        assert not db.execute("SELECT has_table_privilege('auver_app','version_deltas',%s)", (mode,)).fetchone()[0]
    assert state(db) == before
    db.execute("""UPDATE dataset_rows SET data=jsonb_set(data,'{a}','"changed"')
                  WHERE dataset_id=%s AND row_position=0""", (key,))
    before = state(db)
    db.execute("""CREATE FUNCTION fail_audit() RETURNS trigger LANGUAGE plpgsql AS $$
                  BEGIN RAISE EXCEPTION 'intentional failure' USING ERRCODE='23514'; END $$""")
    db.execute("CREATE TRIGGER fail_delta BEFORE INSERT ON audit_log FOR EACH ROW EXECUTE FUNCTION fail_audit()")
    try:
        delta(url, 500)
        assert state(db) == before
    finally:
        db.execute("DROP TRIGGER fail_delta ON audit_log")
    print("PASS Delta immutability, cross-dataset FK, role restrictions, final audit failure rolls back all six tables")

    gate = Barrier(2)

    def concurrent(_):
        gate.wait(timeout=10)
        try:
            return delta(url)["version_number"]
        except AssertionError as error:
            assert error.args[0][1] == 409, error
            return 0

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(concurrent, range(2))) == [0, 8]
    latest = call(url + "/versions")[0]
    stats(db, latest, 1, updated=1)
    valid(db, latest)
    print("PASS concurrent Delta requests: 201 + 409, one v8, one change, one audit event")

    damage(db, "version_deltas", "version_deltas_no_mutation",
           """UPDATE version_deltas SET data=jsonb_set(data,'{a}','"damaged"')
              WHERE version_id=%s AND operation='update'""", (version["id"],))
    result = verify(db, version)
    assert result["status"] == "mismatch" and not result["checksum_matches"] and result["row_count_matches"]
    before = state(db)
    restore(version, 500)
    assert state(db) == before
    valid(db, latest)
    print("PASS isolated corruption detected, unsafe restore rolled back, newer Snapshot boundary unaffected")


def identities(db):
    key = upload(b'[{"z":9007199254740993,"a":[1,null,true]}]', "identity.json")["id"]
    url = "/datasets/" + key
    first = initial_version(url)
    original = working(db, key)
    db.execute("UPDATE dataset_rows SET row_position=9 WHERE dataset_id=%s", (key,))
    moved = delta(url)
    stats(db, moved, 1, moved=1)
    assert first["checksum_sha256"] == moved["checksum_sha256"]
    moved_rows = working(db, key)
    db.execute("DELETE FROM dataset_rows WHERE dataset_id=%s", (key,))
    db.execute("INSERT INTO dataset_rows(dataset_id,row_position,data) VALUES (%s,9,%s::jsonb)",
               (key, original[0][2]))
    replaced = delta(url)
    stats(db, replaced, 2, added=1, deleted=1)
    assert first["checksum_sha256"] == replaced["checksum_sha256"]
    assert reproduce(db, moved, moved_rows)[-1]
    assert reproduce(db, first, original)[-1]
    print("PASS position gaps, UUID replacement with identical values, exact large number and nested JSONB")


def chain(db):
    key = upload(b"x\nstart")["id"]
    url = "/datasets/" + key
    initial_version(url)
    with db.transaction():
        for i in range(1, 121):
            db.execute("UPDATE dataset_rows SET data=jsonb_build_object('x',%s::int) WHERE dataset_id=%s", (i, key))
            db.execute("SELECT auver_create_version(%s,'step','delta')", (key,))
    last = call(url + "/versions")[0]
    assert last["version_number"] == 121
    valid(db, last)
    assert call(endpoint(last) + "/rows")["items"][0]["data"] == {"x": 120}
    damage(db, "versions", "versions_guard_write",
           "UPDATE versions SET version_number=500 WHERE dataset_id=%s AND version_number=60", (key,))
    assert verify(db, last)["status"] == "unavailable"
    delta(url, 500)
    print("PASS 120 consecutive deltas, broken parent numbering rejected, cannot extend invalid chain")


def demonstration(db):
    records = [{"code": str(n), "city": "A"} for n in range(1000)]
    key = upload(json.dumps(records).encode(), "demo.json")["id"]
    url = "/datasets/" + key
    first = initial_version(url)
    r = call(url + "/rows")["items"][0]
    write(url + "/rows/" + r["row_id"], "PATCH", {"data": {"city": "B"}}, r["revision"])
    records[0]["city"] = "B"
    original = working(db, key)
    second = delta(url)
    stats(db, second, 1, updated=1)
    assert db.execute("SELECT count(*) FROM version_rows WHERE version_id=%s", (first["id"],)).fetchone()[0] == 1000
    assert db.execute("SELECT count(*) FROM auver_version_rows(%s,%s)", (key, second["id"])).fetchone()[0] == 1000
    assert restore(first)["changed"]
    number, size, stored, actual, changed = reproduce(db, second, original)
    reference = digest('[["code","city"],' + json.dumps(records, sort_keys=True, separators=(",", ":")) + ']')
    assert number == 2 and size == 1000 and changed and stored == actual == reference
    print("DEMO Snapshot v1: 1000 stored rows")
    print("DEMO Delta v2: 1 edited cell, 1 stored update, 0 snapshot rows, 1000 replayed and restored rows")
    print("DEMO Reference SHA-256:", reference)
    print("DEMO Restored  SHA-256:", actual)


def suite(db, admin):
    if not __debug__ or db.info.dbname != db_name or db.info.dbname == admin.info.dbname:
        raise RuntimeError("Run with assertions in a separate test database")
    url, version = history(db)
    protections(db, url, version)
    identities(db)
    chain(db)
    demonstration(db)


if __name__ == "__main__":
    run(suite)
