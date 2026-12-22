import hashlib
import json
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier

import psycopg

from test_editing import write
from test_import import application_env, call, env, initial_version, legacy_dataset, run, upload


def create(url, note="Описание", status=201):
    return write(url + "/versions", "POST", {"message": note}, status=status)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def counts(db):
    return db.execute("""
        SELECT (SELECT count(*) FROM versions), (SELECT count(*) FROM version_rows),
               (SELECT count(*) FROM audit_log WHERE action='version_created')
    """).fetchone()


def unchanged(db, url):
    before = counts(db)
    error = create(url, "Другое описание", 409)
    assert error["detail"] == "С момента создания последней версии данные не изменились"
    assert counts(db) == before


def protection(db, v):
    app = application_env(env)
    queries = [
        "UPDATE versions SET message='bad'", "UPDATE versions SET version_number=55",
        "UPDATE versions SET parent_version_id=gen_random_uuid()", "UPDATE versions SET created_at=now()",
        "UPDATE versions SET sealed_at=now()", "UPDATE versions SET checksum_sha256=repeat('a',64)",
        "UPDATE versions SET row_count=0", "UPDATE versions SET storage_method='delta'",
        "UPDATE version_rows SET data='{}'", "DELETE FROM versions", "DELETE FROM version_rows",
        "TRUNCATE versions CASCADE", "TRUNCATE version_rows",
        "INSERT INTO version_rows SELECT dataset_id,version_id,gen_random_uuid(),9999,data FROM version_rows LIMIT 1",
    ]
    with psycopg.connect(dbname=app["PGDATABASE"], user=app["PGUSER"],
                         password=app["PGPASSWORD"], autocommit=True) as restricted:
        assert restricted.execute("SELECT current_user").fetchone()[0] == "auver_app"
        denied = queries + ["INSERT INTO versions DEFAULT VALUES", "ALTER TABLE versions DISABLE TRIGGER ALL",
                            "SELECT public.auver_snapshot_digest(NULL,NULL)", "DELETE FROM audit_log"]
        for conn, statements, code in [(restricted, denied, "42501"), (db, queries, "55000")]:
            for query in statements:
                try:
                    with conn.transaction(force_rollback=True):
                        conn.execute(query)
                except psycopg.Error as error:
                    assert error.sqlstate == code, (query, error.sqlstate)
                else:
                    raise AssertionError(query)
        assert not restricted.execute("SELECT has_schema_privilege('public','CREATE')").fetchone()[0]
        owner, secure, config, public_exec = db.execute("""
            SELECT pg_get_userbyid(proowner),prosecdef,proconfig,
                   has_function_privilege('public',oid,'EXECUTE')
            FROM pg_proc WHERE oid='public.auver_create_snapshot(uuid,text)'::regprocedure
        """).fetchone()
        assert owner == db.info.user and secure and "search_path=pg_catalog, pg_temp" in config and not public_exec
        assert restricted.execute("SELECT message FROM versions WHERE id=%s", (v["id"],)).fetchone()[0] == v["message"]
    print("PASS immutable versions and rows: 14 trigger rejections, 18 role denials, scoped EXECUTE and safe owner/path")


def hash_cases(db):
    big = '123456789012345678901234.567890123456789'
    raw = '[{"z":' + big + ',"a":[true,null,{"я":0.1000,"a":-0.00}]}]'
    canonical = '[["z","a"],[{"a":[true,null,{"a":0,"я":0.1}],"z":' + big + '}]]'
    url = "/datasets/" + upload(raw.encode(), "precise.json")["id"]
    v = initial_version(url)
    assert v["checksum_sha256"] == digest(canonical)
    row = call(url + "/versions/" + v["id"] + "/rows")["items"][0]
    assert row["json_values"]["z"] == big and row["data"]["a"][:2] == [True, None]

    def hashed(source):
        key = upload(source.encode(), "values.json")["id"]
        return initial_version("/datasets/" + key)["checksum_sha256"]

    assert hashed(raw.replace("0.1000", "0.1").replace("-0.00", "0")) == digest(canonical)
    values = ['"123"', '123', '""', 'null', '"0001"', '1', 'true', '"true"', 'false', '0', '[]', '{}']
    hashes = [hashed('[{"x":' + value + '}]') for value in values]
    assert len(set(hashes)) == len(values)
    assert hashed('[{"x":1.00}]') == hashed('[{"x":1e0}]') == hashes[5]
    assert hashed('[{"x":1},{"x":2}]') != hashed('[{"x":2},{"x":1}]')
    assert hashed('[{"x":1,"y":2}]') != hashed('[{"y":2,"x":1}]')
    assert hashed('[{"y":1}]') != hashes[5]
    assert db.execute("""
        SELECT bool_and((v.row_count,v.checksum_sha256)=(h.row_count,h.checksum_sha256))
        FROM versions v CROSS JOIN LATERAL public.auver_snapshot_digest(v.dataset_id,v.id) h
    """).fetchone()[0]
    print("PASS independent SHA-256 reference, exact large decimal, nested JSON, 12 distinct values, scale normalization, row and column order")


def concurrency(db):
    url = "/datasets/" + legacy_dataset(db, [{"x": "start"}])["id"]
    key = url.split("/")[-1]
    row = call(url + "/rows")["items"][0]
    gate = Barrier(2)

    def simultaneous(i):
        gate.wait(timeout=5)
        try:
            return create(url, str(i))["version_number"]
        except AssertionError as error:
            assert error.args[0][1] == 409, error
            return 0

    before = counts(db)
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(simultaneous, [1, 2])) == [0, 1]
        assert counts(db) == tuple(n + 1 for n in before)
        v1 = call(url + "/versions")[0]
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
            db.execute("UPDATE dataset_rows SET data=%s::jsonb WHERE dataset_id=%s", ('{"x":"edited"}', key))
            pending = pool.submit(create, url, "После правки")
            wait_for_lock(db)
            assert not pending.done()
        v2 = pending.result()
        assert v2["parent_version_id"] == v1["id"] and v2["version_number"] == 2
        old = call(url + "/versions/" + v2["id"] + "/rows")
        assert old["items"][0]["data"]["x"] == "edited"
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
            db.execute("UPDATE dataset_rows SET data=%s::jsonb WHERE dataset_id=%s", ('{"x":"snapshot"}', key))
            v3 = db.execute("SELECT auver_create_snapshot(%s,'v3')", (key,)).fetchone()[0]
            current = db.execute("""
                SELECT encode(sha256(uuid_send(row_id)||timestamptz_send(updated_at)), 'hex')
                FROM dataset_rows WHERE dataset_id=%s
            """, (key,)).fetchone()[0]
            pending = pool.submit(write, url + "/rows/" + row["row_id"], "PATCH",
                                  {"data": {"x": "after"}}, current)
            wait_for_lock(db)
            assert not pending.done()
        assert pending.result()["changed"]
        assert call(url + "/versions/" + str(v3) + "/rows")["items"][0]["data"]["x"] == "snapshot"
        assert call(url + "/rows")["items"][0]["data"]["x"] == "after"
    print("PASS concurrent creation 201/409, snapshot waits for edit, HTTP edit waits for snapshot; consistent states both ways")


def wait_for_lock(db):
    for _ in range(100):
        if db.execute("""
            SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory'
                AND NOT granted AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))
        """).fetchone()[0]:
            return
        time.sleep(0.03)
    raise AssertionError("Expected waiting transaction")


def verify(db, admin):
    csv = 'Код,Имя\n0001,"Анна, ""Юг"""\n' + ''.join(f"{i:04},Иван\n" for i in range(2, 54))
    d = upload(csv.encode())
    url = "/datasets/" + d["id"]
    path = url + "/versions"
    other = "/datasets/" + upload(csv.encode())["id"]
    original = call(url + "/rows?page_size=100")["items"]
    v1 = initial_version(url)
    for field in ("version_number", "parent_version_id", "id", "dataset_id", "created_at", "sealed_at",
                  "updated_at", "occurred_at", "row_count", "checksum_sha256", "storage_method", "unknown"):
        write(path, "POST", {"message": "v", field: "bad"}, status=422)
    for note in ("", " \t\n", None, 123, "x" * 501, "a\x00b"):
        create(url, note, 422)
    write(path, "POST", {}, status=422)
    create("/datasets/" + str(uuid.uuid4()), status=404)
    write(path + "?created_at=1", "POST", {"message": "x"}, status=422)
    call(path + "?unknown=1", 422)
    assert counts(db) == (2, 106, 2)
    print("PASS message and forbidden inputs, unknown dataset, no partial records")

    assert uuid.UUID(v1["id"])
    assert datetime.fromisoformat(v1["sealed_at"]) >= datetime.fromisoformat(v1["created_at"])
    assert v1["columns"] == d["columns"] and v1["row_count"] == 53 and call(url) == d
    assert re.fullmatch("[a-f0-9]{64}", v1["checksum_sha256"])
    saved = path + "/" + v1["id"]
    assert call(saved) == v1
    assert counts(db) == (2, 106, 2)
    event = db.execute("""
        SELECT details, occurred_at >= sealed_at FROM audit_log a JOIN versions v ON v.id=a.version_id
        WHERE a.dataset_id=%s AND a.version_id=%s AND action='version_created'
    """, (d["id"], v1["id"])).fetchone()
    assert event == ({k: v1[k] for k in ("version_number","storage_method","row_count","checksum_sha256","message")}, True)
    unchanged(db, url)
    print("PASS v1, UUID, description, server dates, unchanged working metadata, one complete audit event; duplicate rejected")
    protection(db, v1)
    for suffix in ("", "/rows"):
        call(other + "/versions/" + v1["id"] + suffix, 404)
        call(path + "/" + str(uuid.uuid4()) + suffix, 404)
    for query in ("page=0", "page_size=101", "extra=1"):
        call(saved + "/rows?" + query, 422)
    rows = []
    for page in [1, 2, 3, 4]:
        result = call(saved + f"/rows?page={page}&page_size=25")
        assert result["total"] == 53 and result["page"] == page and result["page_size"] == 25
        assert len(result["items"]) == [25, 25, 3, 0][page-1]
        rows.extend(result["items"])
    assert rows == [{k:v for k,v in r.items() if k != "revision"} for r in original]
    assert rows[0]["data"] == {"Код": "0001", "Имя": 'Анна, "Юг"'}
    canonical = json.dumps([d["columns"], [r["data"] for r in rows]], ensure_ascii=False,
                           sort_keys=True, separators=(",", ":"))
    assert v1["checksum_sha256"] == digest(canonical)
    same = initial_version(other)
    assert same["version_number"] == 1 and same["checksum_sha256"] == v1["checksum_sha256"]
    assert same["id"] != v1["id"]
    print("PASS independent numbering, full 53-row copy, UUIDs, positions, UTF-8, quotes, leading zeros, paging and dataset ownership")

    item = url + "/rows/" + original[0]["row_id"]
    write(item, "PATCH", {"data": {"Код": "0999"}}, original[0]["revision"])
    edited = call(url)
    v2 = create(url, "  " + "x" * 500 + "  ")
    assert v2["message"] == "x" * 500
    assert call(url) == {**edited, "version_count": 2}
    assert v2["version_number"] == 2 and v2["parent_version_id"] == v1["id"]
    assert v2["checksum_sha256"] != v1["checksum_sha256"]
    write(item, "PATCH", {"data": {"Код": "0001"}}, call(url+"/rows")["items"][0]["revision"])
    v3 = create(url, "Снова исходные значения")
    assert v3["version_number"] == 3 and v3["parent_version_id"] == v2["id"]
    assert v3["checksum_sha256"] == v1["checksum_sha256"]
    assert call(path) == [v3,v2,v1] and call(path+"?page_size=1&page=2") == [v2]
    write(item,"DELETE",None,call(url+"/rows")["items"][0]["revision"])
    write(url+"/rows","POST",{"data":{"Код":"0054","Имя":"Новая"}},status=201)
    assert call(saved+"/rows?page_size=100")["items"] == rows
    print("PASS v1 -> v2 -> v3 parents, content A/B/A, list order and unchanged old snapshot after edit/delete/append")

    for failure in ("audit", "copy"):
        before = counts(db)
        with db.transaction():
            if failure == "audit":
                db.execute("ALTER TABLE audit_log ADD CONSTRAINT fail_audit CHECK(action <> 'version_created') NOT VALID")
            else:
                db.execute("""CREATE FUNCTION public.damage_copy() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN NEW.data := jsonb_set(NEW.data,'{Код}','"damaged"'); RETURN NEW; END $$""")
                db.execute("CREATE TRIGGER damage BEFORE INSERT ON version_rows FOR EACH ROW EXECUTE FUNCTION damage_copy()")
        create(url, "Сбой", 500)
        assert counts(db) == before
        if failure == "audit":
            db.execute("ALTER TABLE audit_log DROP CONSTRAINT fail_audit")
        else:
            db.execute("DROP TRIGGER damage ON version_rows")
    v4 = create(url, "Без пропуска номера")
    assert v4["version_number"] == 4 and v4["parent_version_id"] == v3["id"]
    assert call(path+"/"+v4["id"]+"/rows")["items"][0]["row_position"] == 1
    print("PASS forced audit failure and corrupted copy roll back all writes; next v4 preserves gaps in positions")

    empty = "/datasets/" + legacy_dataset(db, [{"x": "1"}])["id"]
    one = call(empty + "/rows")["items"][0]
    write(empty + "/rows/" + one["row_id"], "DELETE", None, one["revision"])
    v = create(empty)
    assert v["row_count"] == 0 and v["checksum_sha256"] == digest('[["x"],[]]')
    assert call(empty + "/versions/" + v["id"] + "/rows")["items"] == []
    unchanged(db, empty)
    print("PASS empty v1 and duplicate rejection")
    hash_cases(db)
    concurrency(db)
    assert not db.execute("SELECT FROM versions WHERE sealed_at IS NULL").fetchone()
    print("PASS all snapshots sealed")


if __name__ == "__main__":
    run(verify)
