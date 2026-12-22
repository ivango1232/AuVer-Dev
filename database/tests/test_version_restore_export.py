from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime
from decimal import Decimal
from io import StringIO
import json
from urllib.parse import unquote
from urllib.request import urlopen
from uuid import uuid4

from test_editing import write
from test_import import BASE, call, initial_version, run, upload
from test_snapshot import create, wait_for_lock
from test_version_history import state


def endpoint(version):
    return "/datasets/" + version["dataset_id"] + "/versions/" + version["id"]


def restore(version, code=200, revision=None):
    headers = {"X-Dataset-Revision": revision} if revision else {}
    return call(endpoint(version) + "/restore", code, method="POST", headers=headers)


def download(version, fmt, filename):
    with urlopen(BASE + endpoint(version) + "/export?format=" + fmt, timeout=10) as response:
        assert response.status == 200
        assert response.headers.get_content_type() == ("text/csv" if fmt == "csv" else "application/json")
        disposition = response.headers["Content-Disposition"]
        assert disposition.startswith("attachment; filename=")
        assert unquote(disposition.split("filename*=UTF-8''")[1]) == filename + "." + fmt
        return response.read().decode("utf-8")


def matches(db, version):
    key = version["dataset_id"]
    actual = db.execute("""
        SELECT row_id, row_position, data::text FROM dataset_rows WHERE dataset_id=%s ORDER BY row_position
    """, (key,)).fetchall()
    expected = db.execute("""
        SELECT row_id, row_position, data::text FROM auver_version_rows(%s,%s) ORDER BY row_position
    """, (key, version["id"])).fetchall()
    assert actual == expected
    assert db.execute("SELECT columns FROM datasets WHERE id=%s", (key,)).fetchone()[0] == version["columns"]
    assert db.execute("SELECT * FROM auver_snapshot_digest(%s)", (key,)).fetchone() == (
        version["row_count"], version["checksum_sha256"])


def verify_import_recovery(db):
    for method in ("snapshot", "delta", "hybrid"):
        dataset = upload("Город\nТула".encode())
        url = "/datasets/" + dataset["id"]
        row = call(url + "/rows")["items"][0]
        write(url + "/rows/" + row["row_id"], "PATCH", {"data": {"Город": "Омск"}}, row["revision"])
        second = write(url + "/versions", "POST",
                       {"message": "Смена города", "versioning_method": method}, status=201)
        first, latest = reversed(call(url + "/versions"))
        assert latest == second and second["version_number"] == 2 and second["versioning_method"] == method
        assert first["version_number"] == 1 and first["message"] == "Исходный импорт"
        assert first["storage_method"] == first["versioning_method"] == "snapshot"
        assert second["parent_version_id"] == first["id"]
        assert call(endpoint(first) + "/rows")["items"][0]["data"] == {"Город": "Тула"}
        assert call(endpoint(second) + "/rows")["items"][0]["data"] == {"Город": "Омск"}
        assert restore(first, revision=call(url)["revision"]) == {"changed": True}
        assert call(url + "/rows")["items"][0]["data"] == row["data"]
        assert call(url)["version_count"] == 2 and call(url + "/versions") == [second, first]
        matches(db, first)
        print(f"PASS import -> immediate edit -> {method} v2 -> restore original cell from v1")


def verify(db, admin):
    verify_import_recovery(db)
    d = upload('Код,Имя,Заметка\r\n0001,Анна,"Офис ""Юг"", этаж 2"\r\n0002,Илья,"а;\nб"\r\n0003,Ольга,'.encode(),
               "employees.csv")
    key = d["id"]
    url = "/datasets/" + key
    rows = call(url + "/rows")["items"]
    first = initial_version(url)
    item = url + "/rows/" + rows[0]["row_id"]
    write(item, "PATCH", {"data": {"Имя": "Елена"}}, rows[0]["revision"])
    write(url + "/rows/" + rows[1]["row_id"], "DELETE", None, rows[1]["revision"])
    mid = create(url, "Удаление")
    write(url + "/rows", "POST", {"data": {"Код": "0004", "Имя": "Мира", "Заметка": ""}}, status=201)
    with db.transaction():
        db.execute("SET CONSTRAINTS dataset_rows_position_unique DEFERRED")
        db.execute("UPDATE dataset_rows SET row_position=2-row_position WHERE dataset_id=%s AND row_position IN (0,2)",
                   (key,))
    last = create(url, "Перестановка")
    for row in call(url + "/rows")["items"]:
        write(url + "/rows/" + row["row_id"], "DELETE", None, row["revision"])
    empty = create(url, "Пустая таблица")
    write(url + "/rows", "POST", {"data": rows[0]["data"]}, status=201)

    assert db.execute("""
        SELECT has_function_privilege('auver_app', 'public.auver_restore_snapshot(uuid,uuid,text)', 'EXECUTE'),
               has_function_privilege('public', 'public.auver_restore_snapshot(uuid,uuid,text)', 'EXECUTE'),
               has_column_privilege('auver_app','dataset_rows','row_id','INSERT'),
               has_column_privilege('auver_app','dataset_rows','row_position','UPDATE'),
               has_table_privilege('auver_app','audit_log','INSERT')
    """).fetchone() == (True, False, False, False, False)
    print("PASS restore EXECUTE scoped, no direct UUID, position or audit writes")
    history = state(db)[2:4]
    for version in (first, last, mid, empty, first):
        previous = call(url)
        assert restore(version, revision=previous["revision"]) == {"changed": True}
        current = call(url)
        assert datetime.fromisoformat(current["updated_at"]) > datetime.fromisoformat(previous["updated_at"])
        assert current["created_at"] == previous["created_at"]
        matches(db, version)
        event = db.execute("""
            SELECT action, version_id::text, details FROM audit_log WHERE dataset_id=%s ORDER BY id DESC LIMIT 1
        """, (key,)).fetchone()
        assert event[:2] == ("version_restored", version["id"])
        assert event[2]["checksum_sha256"] == version["checksum_sha256"]
        before = state(db)
        assert restore(version) == {"changed": False}
        assert state(db) == before and before[2:4] == history
    print("PASS first, intermediate, reordered, empty and latest snapshots; UUID, positions with gaps, columns, data and SHA-256")
    print("PASS PostgreSQL updated_at and version_restored audit; no-op preserves all five tables; no new version")

    before = state(db)
    db.execute("ALTER TABLE audit_log ADD CONSTRAINT fail_restore CHECK (action <> 'version_restored') NOT VALID")
    try:
        restore(last, 500)
    finally:
        db.execute("ALTER TABLE audit_log DROP CONSTRAINT fail_restore")
    assert state(db) == before
    print("PASS forced final audit failure rolls back deletes, updates, inserts, timestamps and audit")

    with ThreadPoolExecutor(max_workers=2) as pool:
        old = call(url + "/rows")["items"][0]
        with db.transaction():
            assert db.execute("SELECT auver_restore_snapshot(%s,%s)", (key, mid["id"])).fetchone()[0]
            job = pool.submit(write, item, "PATCH", {"data": {"Имя": "Конфликт"}}, old["revision"], 409)
            wait_for_lock(db)
            assert not job.done()
        assert job.result()["detail"]
        matches(db, mid)
        stale = call(url)["revision"]
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
            db.execute("UPDATE dataset_rows SET data=jsonb_set(data,'{Имя}','\"Правка\"') WHERE dataset_id=%s", (key,))
            job = pool.submit(restore, first, 409, stale)
            wait_for_lock(db)
            assert not job.done()
        assert job.result()["detail"]
        assert call(url + "/rows")["items"][0]["data"]["Имя"] == "Правка"
        jobs = [pool.submit(restore, last) for _ in range(2)]
        assert sorted(j.result()["changed"] for j in jobs) == [False, True]
        matches(db, last)
    assert state(db)[2:4] == history
    print("PASS stale edit waits then 409; stale restore waits then 409; simultaneous restores serialized")

    data = '[{"Код":"0001","q\\"x":null,"a":true,"x":[1,{"n":false}],"s":"","val":123456789012345678.123456789}]'
    typed_url = "/datasets/" + upload(data.encode(), "typed.json", name="Отчёт / Север")["id"]
    typed = initial_version(typed_url)
    r = call(typed_url + "/rows")["items"][0]
    write(typed_url + "/rows/" + r["row_id"], "PATCH", {"data": {"Код": "0009"}}, r["revision"])
    before = state(db)
    exported = download(first, "csv", "employees_v1")
    assert list(csv.reader(StringIO(exported, newline=""))) == [first["columns"]] + [
        [row["data"][k] for k in first["columns"]] for row in rows]
    assert '"Офис ""Юг"", этаж 2"' in exported and "0001" in exported and '"а;\nб"' in exported
    original = json.loads(download(first, "json", "employees_v1"))
    assert original == [row["data"] for row in rows]
    assert all(list(obj) == first["columns"] for obj in original)
    assert download(empty, "csv", "employees_v4") == "Код,Имя,Заметка\r\n"
    assert download(empty, "json", "employees_v4") == "[]"
    precise = json.loads(download(typed, "json", "Отчёт_Север_v1"), parse_float=Decimal)
    assert precise == json.loads(data, parse_float=Decimal) and list(precise[0]) == typed["columns"]
    line = list(csv.reader(StringIO(download(typed, "csv", "Отчёт_Север_v1"))))[1]
    assert line[:3] == ["0001", "", "true"] and line[4] == "" and json.loads(line[3]) == [1, {"n": False}]
    assert state(db) == before
    print("PASS historical CSV/JSON, Unicode filename and content, headers, quotes, delimiters, newlines and leading zeros")
    print("PASS empty exports, numeric precision, nested JSON, bool, null, empty string, column order, no internal fields, read-only")

    for path in (url + "/versions/" + typed["id"], url + "/versions/" + str(uuid4()),
                 "/datasets/" + str(uuid4()) + "/versions/" + first["id"]):
        call(path + "/restore", 404, method="POST")
        call(path + "/export?format=json", 404)
    for path in (url + "/versions/bad", "/datasets/bad/versions/" + first["id"]):
        call(path + "/restore", 422, method="POST")
        call(path + "/export?format=csv", 422)
    base = endpoint(first)
    for suffix in ("", "?format=xlsx", "?format=csv&created_at=1"):
        call(base + "/export" + suffix, 422)
    call(base + "/restore?updated_at=1", 422, method="POST")
    call(base + "/restore", 422, body=b'{"created_at":"2000-01-01"}', method="POST")
    call(base + "/restore", 403, method="POST", headers={"Sec-Fetch-Site": "cross-site"})
    restore(first, 422, "bad")
    assert state(db) == before
    print("PASS foreign, absent and invalid IDs, unsupported format, service dates and invalid revision rejected")

    assert restore(typed)["changed"]
    matches(db, typed)
    assert restore(first)["changed"]
    saved = create(url, "Сохранено вручную после восстановления")
    assert saved["version_number"] == 5 and saved["parent_version_id"] == empty["id"]
    assert saved["checksum_sha256"] == first["checksum_sha256"]
    print("PASS restored exact JSON and explicit subsequent Snapshot v5 with original v4 parent")

    equal_url = "/datasets/" + upload(b"code\n0001")["id"]
    same = initial_version(equal_url)
    original = call(equal_url + "/rows")["items"][0]
    write(equal_url + "/rows/" + original["row_id"], "DELETE", None, original["revision"])
    write(equal_url + "/rows", "POST", {"data": original["data"]}, status=201)
    assert call(equal_url + "/rows")["items"][0]["row_id"] != original["row_id"]
    assert restore(same)["changed"]
    matches(db, same)
    print("PASS same values with a different UUID still restore the historical identity")


if __name__ == "__main__":
    run(verify)
