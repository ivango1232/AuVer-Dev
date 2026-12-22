from datetime import datetime
import uuid

from test_editing import write
from test_import import call, initial_version, legacy_dataset, run, upload
from test_snapshot import create


def state(db):
    return [db.execute(f"SELECT t::text FROM public.{table} t ORDER BY t::text").fetchall()
            for table in ("datasets", "dataset_rows", "versions", "version_rows", "audit_log", "version_deltas")]


def verify(db, admin):
    d = legacy_dataset(db, [{"Код": "0001", "Город": "Тула"}, {"Код": "0002", "Город": "Омск"}], "employees")
    other = upload(b'[{"x":true}]', "sales.json")
    root = "/datasets/" + d["id"]
    path = root + "/versions"
    alt = "/datasets/" + other["id"] + "/versions"
    url = path + "?view=history"

    assert call(url) == dict(dataset_name="employees", items=[], page=1, page_size=25, total=0)
    assert call(path) == []
    print("PASS empty history, real dataset name, zero total and legacy empty list")

    versions = []
    for n in range(1, 13):
        if n > 1:
            row = call(root + "/rows")["items"][0]
            write(root + "/rows/" + row["row_id"], "PATCH",
                  {"data": {"Город": f"Город {n}"}}, row["revision"])
        version = create(root, f"Сведения о сотрудниках / {n}")
        versions.append(version)
        result = call(url + "&page_size=1")
        assert result["total"] == n and len(result["items"]) == 1
        newest = result["items"][0]
        assert newest["is_latest"] and newest["version_number"] == n
        assert newest["id"] == version["id"]
        assert newest["parent_version_number"] == (n - 1 or None)
        assert call(path + "?page_size=1") == [version]
    print("PASS v1 through v12, count and latest refreshed after each commit; legacy array compatible")

    separate = initial_version("/datasets/" + other["id"])
    working = call(root + "/rows")["items"][0]
    write(root + "/rows/" + working["row_id"], "PATCH",
          {"data": {"Город": "Не сохранено в версии"}}, working["revision"])
    before = state(db)
    pages = [call(url + f"&page={i}&page_size=5") for i in range(1, 5)]
    assert [len(p["items"]) for p in pages] == [5, 5, 2, 0]
    assert all(p["total"] == 12 and p["page_size"] == 5 and p["page"] == i for i,p in enumerate(pages, 1))
    entries = [v for p in pages for v in p["items"]]
    assert [v["version_number"] for v in entries] == list(range(12, 0, -1))
    assert [v["is_latest"] for v in entries] == [True] + [False] * 11
    assert len(call(url + "&page_size=100")["items"]) == 12
    print("PASS ordering v12..v1, pages 5/5/2/0, total 12 on all pages, latest only on page one")

    for entry, version in zip(entries, reversed(versions), strict=True):
        n = entry["version_number"]
        assert entry["parent_version_id"] == (versions[n-2]["id"] if n > 1 else None)
        assert entry["parent_version_number"] == (n-1 or None)
        assert entry["dataset_id"] == d["id"]
        assert "columns" not in entry and "data" not in entry and "rows" not in entry
        assert all(entry[k] == v for k,v in version.items() if k != "columns")
        record = db.execute("""
            SELECT created_at, sealed_at, message, storage_method, row_count, checksum_sha256
            FROM versions WHERE id=%s AND dataset_id=%s
        """, (entry["id"], d["id"])).fetchone()
        assert record == (datetime.fromisoformat(entry["created_at"]), datetime.fromisoformat(entry["sealed_at"]),
                          entry["message"], entry["storage_method"], entry["row_count"], entry["checksum_sha256"])
    print("PASS UUIDs, actual parent links, PostgreSQL timestamps, messages, method, counts and SHA-256")

    db.execute("REVOKE SELECT ON version_rows, dataset_rows FROM auver_app")
    try:
        assert call(url)["items"] == entries
    finally:
        db.execute("GRANT SELECT ON version_rows, dataset_rows TO auver_app")
    print("PASS history available without SELECT on working and snapshot rows in isolated database")

    for version, value in [(versions[0], "Тула"), (versions[-1], "Город 12")]:
        selected = path + "/" + version["id"]
        assert call(selected) == version
        assert call(selected + "/rows")["items"][0]["data"]["Город"] == value
        for method in ("PATCH", "DELETE"):
            call(selected, 405, method=method)
            call(selected + "/rows", 405, method=method)
    assert call(root + "/rows")["items"][0]["data"]["Город"] == "Не сохранено в версии"
    print("PASS first and latest snapshots differ from working state, no mutation endpoints")

    other_history = call(alt + "?view=history")
    assert other_history["total"] == 1 and other_history["items"][0]["id"] == separate["id"]
    assert other_history["items"][0]["is_latest"]
    for key in (separate["id"], str(uuid.uuid4())):
        for suffix in ("", "/rows"):
            call(path + "/" + key + suffix, 404)
    call("/datasets/" + str(uuid.uuid4()) + "/versions?view=history", 404)
    call("/datasets/bad/versions?view=history", 422)
    for query in ("page=-1", "page=0", "page=1.5", "page=2147483648", "page_size=0",
                  "page_size=101", "page_size=x", "unknown=1"):
        assert call(url + "&" + query, 422)["detail"]
    assert call(path + "?view=bad", 422)["detail"]
    assert state(db) == before
    print("PASS dataset isolation, 404 missing or foreign resources, 422 invalid paging and view")
    print("PASS all six tables identical after browsing including audit, timestamps, links, SHA-256 and data")


if __name__ == "__main__":
    run(verify)
