import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen, Request

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from start import application_env

BASE = "http://127.0.0.1:8899/api"
db_name = "auver_import_test_" + uuid.uuid4().hex
env = dict(os.environ, PGDATABASE=db_name, MAX_IMPORT_MB="1")


def call(path, status=200, body=None, headers=None, method=None):
    try:
        response = urlopen(Request(BASE + path, body, headers or {}, method=method), timeout=12)
    except HTTPError as error:
        response = error
    with response:
        payload = response.read()
        assert response.code == status, (path, response.code, payload[:200])
        return json.loads(payload)


def upload(content, filename="test.csv", status=201, name="", extra_field=None):
    boundary = uuid.uuid4().hex
    extra = (f'--{boundary}\r\nContent-Disposition: form-data; name="{extra_field}"\r\n\r\n2000-01-01\r\n'
             if extra_field else "")
    data = (
        f'{extra}'
        f'--{boundary}\r\nContent-Disposition: form-data; name="name"\r\n\r\n{name}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="description"\r\n\r\nОписание\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        'Content-Type: application/octet-stream\r\n\r\n'
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
    return call("/datasets/import", status, data,
                {"Content-Type": "multipart/form-data; boundary=" + boundary})


def legacy_dataset(db, rows, name="legacy"):
    """Seed a pre-snapshot dataset in the isolated test database, outside HTTP import."""
    key = db.execute(
        "SELECT public.auver_import(%s, '', %s, %s, 'legacy.json', 'json')",
        (name, Jsonb(list(rows[0])), Jsonb(rows)),
    ).fetchone()[0]
    dataset = call(f"/datasets/{key}")
    assert dataset["version_count"] == 0
    return dataset


def initial_version(url):
    version, = call(url + "/versions")
    assert version["version_number"] == 1 and version["parent_version_id"] is None
    assert version["versioning_method"] == version["storage_method"] == "snapshot"
    assert version["message"] == "Исходный импорт" and version["sealed_at"]
    return version


def counts(db):
    return db.execute("""
        SELECT (SELECT count(*) FROM datasets), (SELECT count(*) FROM dataset_rows),
               (SELECT count(*) FROM audit_log), (SELECT count(*) FROM versions)
    """).fetchone()


def verify(db, admin):
    assert call("/datasets") == []
    print("PASS empty list")
    csv = '\ufeffКод;Имя;Текст\r\n0001;Анна;"А;Б ""В""\nГ"\r\n'
    csv += "".join(f"{i:04};Иван;\r\n" for i in range(2, 107))
    d = upload(csv.encode(), "данные.csv")
    path = "/datasets/" + d["id"]
    assert d == call(path) == call("/datasets")[0]
    assert d["name"] == "данные" and d["description"] == "Описание"
    assert d["columns"] == ["Код", "Имя", "Текст"] and d["row_count"] == 106
    print("PASS CSV BOM, semicolon, Cyrillic, metadata, fallback name, order")
    first = call(path + "/rows")["items"]
    assert len(first) == 25 and first[0]["data"]["Текст"] == 'А;Б "В"\nГ'
    assert first[1]["data"]["Текст"] == ""
    for size in (25, 50, 100):
        rows = []
        for n in range(1, 106 // size + 2):
            page = call(f"{path}/rows?page={n}&page_size={size}")
            assert page["total"] == 106 and len(page["items"]) <= size
            rows.extend(page["items"])
        assert rows[:25] == first
        assert [r["row_position"] for r in rows] == list(range(106))
        assert [r["data"]["Код"] for r in rows] == [f"{i:04}" for i in range(1, 107)]
        assert len({uuid.UUID(r["row_id"]) for r in rows}) == 106
        print("PASS pagination, stable UUIDs and leading zeros", size)
    other = upload(b'a,b\n"1,2",3', name="Пример")
    assert other["name"] == "Пример" and other["column_count"] == 2
    source = '[{"z":null,"a":false},{"a":[1,2],"z":"текст"}]'
    j = upload(source.encode(), "sales.json")
    assert j["columns"] == ["z", "a"]
    assert [r["data"] for r in call("/datasets/" + j["id"] + "/rows")["items"]] == json.loads(source)
    for dataset in (d, other, j):
        assert dataset["version_count"] == 1
        url = "/datasets/" + dataset["id"]
        first_version = initial_version(url)
        history = call(url + "/versions?view=history")
        assert history["total"] == 1 and history["items"][0]["is_latest"]
        assert history["items"][0]["id"] == first_version["id"]
        assert first_version["stored_records"] == first_version["row_count"] == dataset["row_count"]
    assert counts(db) == (3, 109, 6, 3)
    assert db.execute("SELECT count(*) FROM audit_log WHERE action='dataset_created' AND details->>'operation'='import'").fetchone() == (3,)
    assert db.execute("SELECT count(*) FROM audit_log WHERE action='version_created'").fetchone() == (3,)
    print("PASS comma, custom name, JSON types/null, one sealed import Snapshot and both audit events per dataset")
    for args in [
        (b"x", "x.txt", 415), (b"",), (b"\xff",), (b"a,b",), (b"a,a\n1,2",),
        (b"a,\n1,2",), (b"a,b\n1",), (b'a\n"broken',), (b'a\nb"c',),
        (b"{}", "x.json"), (b"[{}]", "x.json"), (b"[]", "x.json"),
        (b'[{"a":1,"a":2}]', "x.json"), (b'[{"a":1},{"b":1}]', "x.json"),
        (b"[", "x.json"), (b"x" * 1048577, "x.csv", 413)
    ]:
        detail = upload(args[0], args[1] if len(args)>1 else "x.csv",
                        args[2] if len(args)>2 else 422)["detail"]
        assert any("А" <= c <= "я" for c in detail)
    for url, code in [(path+"/rows?page=0",422),(path+"/rows?page_size=101",422),
                      ("/datasets/bad",422),("/datasets/"+str(uuid.uuid4()),404)]:
        call(url, code)
    assert counts(db) == (3, 109, 6, 3)
    print("PASS 16 invalid uploads, invalid pagination, UUID and missing dataset")
    db.execute("ALTER TABLE audit_log ADD CONSTRAINT fail_snapshot CHECK (action <> 'version_created') NOT VALID")
    upload(b"x\n1\n2", status=500)
    assert counts(db) == (3, 109, 6, 3)
    assert db.execute("SELECT count(*) FROM version_rows").fetchone() == (109,)
    db.execute("ALTER TABLE audit_log DROP CONSTRAINT fail_snapshot")
    print("PASS failed v1 audit rolls back the dataset, working rows, snapshot and import audit")
    db.execute("ALTER TABLE audit_log ADD CONSTRAINT test_failure CHECK (false) NOT VALID")
    upload(b"x\n1\n2", status=422)
    assert counts(db) == (3, 109, 6, 3)
    print("PASS forced audit failure rolls back dataset and rows")
    admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(db_name)))
    call("/datasets", 503)
    call("/health", 503)
    upload(b"x\n1", status=503)
    print("PASS PostgreSQL outage returns 503 for list, health and import")


def run(suite):
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(db_name)))
        try:
            subprocess.run([sys.executable, "/database/migrate.py"], env=env, check=True)
            subprocess.run([sys.executable, "/database/tests/check_schema.py"], env=env, check=True)
            server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                                       "--port", "8899", "--log-level", "critical"], env=application_env(env))
            try:
                for _ in range(60):
                    try:
                        call("/health")
                        break
                    except OSError:
                        time.sleep(.1)
                with psycopg.connect(dbname=db_name, autocommit=True) as db:
                    suite(db, admin)
            finally:
                server.terminate()
                server.wait(timeout=10)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(db_name)))
    print("PASS isolated suite, test database removed")


if __name__ == "__main__":
    run(verify)
