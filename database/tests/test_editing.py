import json
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg

from test_import import application_env, call, counts, env, run, upload


def write(url, method, data=None, token=None, status=200):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Row-Revision"] = token
    body = None if data is None else (data if isinstance(data, str) else json.dumps(data)).encode()
    return call(url, status, body, headers, method)


def verify(db, admin):
    d = upload('Код,Имя\n0001,Анна\n0002,Иван'.encode())
    other = upload(b'[{"n":900719925474099312345,"b":true,"x":null,"arr":[1],"obj":{"v":2}}]', "o.json")
    assert counts(db) == (2, 3, 4, 2)
    url = "/datasets/" + d["id"]
    rows = url + "/rows"
    alt = "/datasets/" + other["id"] + "/rows"
    first, second = call(rows)["items"]
    item = rows + "/" + first["row_id"]
    token = first["revision"]

    def snapshot():
        return db.execute("""
            SELECT d.created_at,d.updated_at,r.created_at,r.updated_at,r.data,
                (SELECT count(*) FROM audit_log)
            FROM datasets d JOIN dataset_rows r ON d.id=r.dataset_id WHERE r.row_id=%s
        """, (first["row_id"],)).fetchone()

    def audit(action):
        return db.execute("SELECT details,occurred_at FROM audit_log WHERE action=%s ORDER BY id DESC LIMIT 1",
                          (action,)).fetchone()

    initial = snapshot()
    change = {'data': {'Имя': 'Ёж "Юг";\nМосква', 'Код': '00007'}}
    result = write(item, "PATCH", change, token)
    after = snapshot()
    assert result["changed"] and result["row_id"] == first["row_id"]
    assert after[0] == initial[0] and after[2] == initial[2]
    assert after[1] > initial[1] and after[3] > initial[3] and after[4] == change["data"]
    assert after[5] == initial[5] + 2
    for col, value in change["data"].items():
        details, stamp = db.execute("""
            SELECT details,occurred_at FROM audit_log WHERE dataset_id=%s
            AND action='row_updated' AND details->>'column'=%s
        """, (d["id"], col)).fetchone()
        assert details == dict(row_id=first["row_id"], column=col,
                               old_value=first["data"][col], new_value=value)
        assert stamp >= after[3]
    assert call(url)["columns"] == ["Код", "Имя"]
    print("PASS PATCH stable UUID, ordered columns, Unicode, zeros, special characters, server dates and cell audit")
    current = call(rows)["items"][0]
    assert current["revision"] != token
    write(item, "PATCH", change, token, 409)
    write(item, "DELETE", None, token, 409)
    token = current["revision"]
    assert not write(item, "PATCH", change, token)["changed"]
    assert snapshot() == after and call(rows)["items"][0] == current
    print("PASS stale PATCH and DELETE rejected, unchanged PATCH preserves timestamps, revision and audit")

    for name in ("created_at", "updated_at", "occurred_at", "sealed_at", "versions.created_at",
                 "row_id", "row_position", "dataset_id", "columns"):
        forged = {**change, name: "2000-01-01"}
        write(item, "PATCH", forged, token, 422)
        write(rows, "POST", forged, status=422)
        write(item, "DELETE", forged, token, 422)
    for name in ("created_at", "updated_at", "occurred_at", "sealed_at"):
        upload(b"a\n1", status=422, extra_field=name)
    assert counts(db) == (2, 3, 6, 2)
    for bad in [{"data": {}}, {"data": {"unknown": 1}}, {"data": {"Имя": 1}},
                {"data": {"Имя": "\x00"}}, '{"data":{"Код":"a","Код":"b"}}',
                '{"data":{"Имя":NaN}}', '[]', '{}']:
        write(item, "PATCH", bad, token, 422)
    write(rows, "POST", {"data": {"Код": ""}}, status=422)
    write(item, "PATCH", change, status=422)
    write(item + "?updated_at=now", "DELETE", None, token, 422)
    write(alt + "/" + first["row_id"], "PATCH", {"data": {"b": False}}, token, 404)
    write(alt + "/" + first["row_id"], "DELETE", None, token, 404)
    write(f"/datasets/{uuid.uuid4()}/rows", "POST", change, status=404)
    assert snapshot() == after
    print("PASS forbidden metadata on all three endpoints, malformed input, missing token, wrong dataset, unknown columns")

    new = {"data": {"Код": "0003", "Имя": ""}}
    added = write(rows, "POST", new, status=201)
    last = call(rows + "?page=3&page_size=1")["items"][0]
    assert last["row_id"] == added["row_id"] and uuid.UUID(last["row_id"])
    assert last["row_id"] not in (first["row_id"], second["row_id"])
    assert last["row_position"] == 2 and added["row_count"] == 3 and last["data"] == new["data"]
    assert db.execute("SELECT created_at=updated_at FROM dataset_rows WHERE row_id=%s",
                      (last["row_id"],)).fetchone()[0]
    assert snapshot()[1] > after[1]
    inserted_at = snapshot()[1]
    assert audit("row_inserted")[0] == dict(row_id=last["row_id"], row_position=2, data=new["data"])
    deleted = write(rows + "/" + second["row_id"], "DELETE", None, second["revision"])
    assert deleted["row_count"] == 2 and snapshot()[1] > inserted_at
    assert audit("row_deleted")[0] == dict(row_id=second["row_id"], row_position=1, data=second["data"])
    assert [r["row_id"] for r in call(rows)["items"]] == [first["row_id"], last["row_id"]]
    assert not call(rows + "?page=3&page_size=1")["items"]
    print("PASS append, generated UUID, row timestamps, delete, order, counts, pagination and full audit contents")

    j = call(alt)["items"][0]
    assert j["json_values"]["n"] == "900719925474099312345"
    jurl = alt + "/" + j["row_id"]
    number = "123456789012345678901234.567890123456789"
    write(jurl, "PATCH", '{"data":{"n":' + number + ',"b":false,"arr":[null],"obj":{"a":1}}}', j["revision"])
    updated = call(alt)["items"][0]
    assert updated["json_values"]["n"] == number and updated["data"]["x"] is None
    assert updated["data"]["b"] is False and updated["data"]["arr"] == [None] and updated["data"]["obj"] == {"a": 1}
    assert db.execute("SELECT data->>'n' FROM dataset_rows WHERE row_id=%s", (j["row_id"],)).fetchone()[0] == number
    assert not write(jurl, "PATCH", '{"data":{"n":' + number + '0}}', updated["revision"])["changed"]
    print("PASS exact large integer and decimal, JSON boolean, array, object, null and numeric equality")

    def concurrent(value):
        try:
            return write(item, "PATCH", {"data": {"Имя": value}}, token)["changed"]
        except AssertionError as error:
            assert error.args[0][1] == 409, error
            return False

    before = snapshot()
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(concurrent, ["Вкладка 1", "Вкладка 2"])) == [False, True]
        additions = list(pool.map(lambda _: write(rows, "POST", new, status=201), range(2)))
    assert sorted(x["row_count"] for x in additions) == [3, 4]
    assert [x["row_position"] for x in call(rows)["items"]] == [0, 2, 3, 4]
    assert snapshot()[5] == before[5] + 3
    print("PASS two simultaneous saves: one success and one HTTP 409, concurrent appends use distinct positions")

    app = application_env(env)
    with psycopg.connect(dbname=app["PGDATABASE"], user=app["PGUSER"],
                         password=app["PGPASSWORD"], autocommit=True) as restricted:
        assert restricted.execute("SELECT current_user").fetchone()[0] == "auver_app"
        denied = [
            "UPDATE datasets SET created_at=now()", "UPDATE datasets SET updated_at=now()",
            "UPDATE dataset_rows SET created_at=now()", "UPDATE dataset_rows SET updated_at=now()",
            "INSERT INTO dataset_rows(created_at) VALUES(now())", "INSERT INTO datasets(updated_at) VALUES(now())",
            "UPDATE versions SET sealed_at=now()", "INSERT INTO versions(created_at) VALUES(now())",
            "INSERT INTO audit_log(occurred_at) VALUES(now())", "INSERT INTO audit_log(action) VALUES('row_updated')",
            "UPDATE audit_log SET details='{}'", "DELETE FROM audit_log", "TRUNCATE audit_log",
            "ALTER TABLE dataset_rows DISABLE TRIGGER ALL", "ALTER TABLE datasets ADD COLUMN bad int",
            "SET session_replication_role=replica", "SET ROLE " + psycopg.sql.Identifier(admin.info.user).as_string(admin),
        ]
        for query in denied:
            try:
                restricted.execute(query)
            except psycopg.errors.InsufficientPrivilege:
                continue
            raise AssertionError(query)
        before = snapshot()
        restricted.execute("UPDATE dataset_rows SET data=data")
        assert snapshot() == before
        with restricted.transaction():
            restricted.execute("SET LOCAL auver.importing='on'")
            restricted.execute("INSERT INTO dataset_rows(dataset_id,row_position,data) SELECT dataset_id,5,data FROM dataset_rows WHERE row_id=%s", (first["row_id"],))
        assert snapshot()[5] == before[5] + 1
    print("PASS real auver_app login: 17 permission denials, direct SQL no-op and audit bypass prevention")

    with db.transaction(force_rollback=True):
        key, created, modified = db.execute("""
            INSERT INTO datasets(name,columns,created_at,updated_at)
            VALUES('probe','["a"]','2000-01-01','2000-01-01') RETURNING id,created_at,updated_at
        """).fetchone()
        assert created.year > 2000 and created == modified
        created, modified = db.execute("""
            INSERT INTO dataset_rows(dataset_id,row_position,data,created_at,updated_at)
            VALUES(%s,0,'{"a":1}','2000-01-01','2000-01-01') RETURNING created_at,updated_at
        """, (key,)).fetchone()
        assert created.year > 2000 and created == modified
        assert db.execute("""
            INSERT INTO audit_log(dataset_id,action,occurred_at) VALUES(%s,'dataset_created','2000-01-01')
            RETURNING occurred_at
        """, (key,)).fetchone()[0].year > 2000
        version, stamp = db.execute("""
            INSERT INTO versions(dataset_id,version_number,created_at,storage_method,row_count,checksum_sha256)
            VALUES(%s,1,'2000-01-01','snapshot',0,repeat('a',64)) RETURNING id,created_at
        """, (key,)).fetchone()
        assert stamp.year > 2000
        assert db.execute("UPDATE versions SET sealed_at='2100-01-01' WHERE id=%s RETURNING sealed_at",
                          (version,)).fetchone()[0].year == stamp.year
    print("PASS PostgreSQL overrides forged creation, modification, occurrence and sealing times")

    db.execute("ALTER TABLE audit_log ADD CONSTRAINT force_failure CHECK(false) NOT VALID")
    before = snapshot()
    rows_before = call(rows)
    token = rows_before["items"][0]["revision"]
    write(item, "PATCH", change, token, 422)
    write(rows, "POST", new, status=422)
    write(item, "DELETE", None, token, 422)
    assert snapshot() == before and call(rows) == rows_before
    assert counts(db)[3] == 2
    print("PASS forced audit errors roll back PATCH, POST, DELETE, timestamps and audit; only import snapshots remain")


if __name__ == "__main__":
    run(verify)
