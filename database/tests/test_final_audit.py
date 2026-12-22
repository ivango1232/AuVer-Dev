from http.client import HTTPConnection
import json
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from test_import import BASE, call, counts, run, upload


def verify(db, admin):
    with urlopen(Request(BASE + "/health", headers={"Origin": "https://example.invalid"})) as response:
        assert "Access-Control-Allow-Origin" not in response.headers
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
    try:
        urlopen(Request(BASE + "/health", headers={"Host": "example.invalid"}))
    except HTTPError as error:
        assert error.code == 400
    else:
        raise AssertionError("Unexpected host accepted")
    print("PASS local host allowlist, response headers, no permissive CORS")

    for headers in [{"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"},
                    {"Origin": "http://127.0.0.1:8898"}]:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            call("/datasets/import", 403, headers=headers, method=method)
    assert counts(db) == (0, 0, 0, 0)
    print("PASS foreign browser writes rejected for all modifying methods")

    upload(b"Col\n1", status=422, extra_field="name")
    upload(b"Col\n1", status=422, extra_field="created_at")
    target = urlsplit(BASE)
    connection = HTTPConnection(target.netloc, timeout=5)
    try:
        connection.request("POST", target.path + "/datasets/import", headers={
            "Content-Length": str(2 * 1024**2 + 1), "Expect": "100-continue",
        })
        assert connection.getresponse().status == 413
    finally:
        connection.close()
    assert counts(db) == (0, 0, 0, 0)
    print("PASS duplicate form fields, protected metadata and excessive request size")

    literal = "O'Neil & <b>текст</b>"
    dataset = upload(json.dumps([{"text": literal}]).encode(), "test.json", name=literal)
    path = "/datasets/" + dataset["id"]
    assert call(path)["name"] == literal
    assert call(path + "/rows")["items"][0]["data"]["text"] == literal
    headers = {"Content-Type": "application/json", "Origin": BASE.removesuffix("/api")}
    invalid = call(path + "/versions", 422, b'{"created_at":"2000-01-01","message":"note"}', headers)
    assert set(invalid) == {"detail"} and "2000" not in invalid["detail"]
    assert counts(db) == (1, 1, 2, 1)
    call(path + "/rows", 201, json.dumps({"data": {"text": "Новая строка"}}).encode(), headers)
    version = call(path + "/versions", 201, json.dumps({"message": literal}).encode(), headers)
    assert version["message"] == literal and version["version_number"] == 2
    print("PASS same-origin creation, quoted and marked-up text roundtrip, metadata rejection")

    for table in ("versions", "version_rows", "version_deltas", "audit_log"):
        assert not db.execute("""
            SELECT has_table_privilege('auver_app', %s, 'UPDATE,DELETE,TRUNCATE')
                OR has_any_column_privilege('auver_app', %s, 'UPDATE')
        """, (table, table)).fetchone()[0], table
    assert not db.execute("SELECT rolsuper OR rolcreaterole OR rolcreatedb FROM pg_roles WHERE rolname='auver_app'").fetchone()[0]
    print("PASS application role cannot rewrite or remove history or audit records")


if __name__ == "__main__":
    run(verify)
