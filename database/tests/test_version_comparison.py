import json
from datetime import datetime
from uuid import uuid4

from test_editing import write
from test_import import call, initial_version, run, upload
from test_snapshot import create
from test_version_history import state


def query(source, target):
    return f"/compare?from_version_id={source['id']}&to_version_id={target['id']}"


def compare(url, source, target, suffix=""):
    page = call(url + query(source, target) + suffix)
    assert page["dataset"]["id"] == source["dataset_id"]
    assert page["columns"] == source["columns"]
    for field, version in (("from_version", source), ("to_version", target)):
        for key, value in version.items():
            if key in ("created_at", "sealed_at"):
                assert datetime.fromisoformat(page[field][key]) == datetime.fromisoformat(value)
            elif key != "columns":
                assert page[field][key] == value
    s = page["stats"]
    common = s["unchanged"] + s["modified"]
    assert s["source_rows"] == source["row_count"] == s["deleted"] + common
    assert s["target_rows"] == target["row_count"] == s["added"] + common
    return page


def expect(page, added, deleted, modified, unchanged, cells):
    assert page["stats"] == dict(added=added, deleted=deleted, modified=modified, unchanged=unchanged,
                                 source_rows=deleted + modified + unchanged, target_rows=added + modified + unchanged,
                                 changed_cells=cells)


def remove(url, row):
    write(url + "/rows/" + row["row_id"], "DELETE", None, row["revision"])


def verify(db, admin):
    d = upload("Код,Город\n0001,Тула\n0002,Омск\n0002,Омск\n0003,Казань".encode())
    url = "/datasets/" + d["id"]
    rows = call(url + "/rows")["items"]
    first = initial_version(url)
    item = url + "/rows/" + rows[0]["row_id"]
    write(item, "PATCH", {"data": {"Город": "Тверь"}}, rows[0]["revision"])
    mid = create(url)
    remove(url, rows[1])
    write(url + "/rows", "POST", {"data": rows[1]["data"]}, status=201)
    last = create(url)
    write(item, "PATCH", {"data": {"Город": "Другое"}}, call(url + "/rows")["items"][0]["revision"])

    empty_url = "/datasets/" + upload(b"x\n1")["id"]
    remove(empty_url, call(empty_url + "/rows")["items"][0])
    empty = create(empty_url)
    write(empty_url + "/rows", "POST", {"data": {"x": "1"}}, status=201)
    full = create(empty_url)
    remove(empty_url, call(empty_url + "/rows")["items"][0])
    again = create(empty_url)

    typed = upload(b'[{"z":null,"a":1,"b":true,"nested":[{"a":1,"b":2}],"same":{"k":2,"q":1},"s":""}]', "types.json")
    typed_url = "/datasets/" + typed["id"]
    t1 = initial_version(typed_url)
    initial = call(typed_url + "/rows")["items"][0]
    precise = "123456789012345678901234.567890123456789"
    body = '{"data":{"s":null,"same":{"q":1.00,"k":2},"nested":[{"b":2,"a":' + precise + '}],"b":false,"a":"1","z":""}}'
    def change_types(values):
        path = typed_url + "/rows/" + initial["row_id"]
        write(path, "PATCH", {"data": {"a": None}}, call(typed_url + "/rows")["items"][0]["revision"])
        write(path, "PATCH", values, call(typed_url + "/rows")["items"][0]["revision"])

    change_types(body)
    t2 = create(typed_url)
    change_types({"data": initial["data"]})
    t3 = create(typed_url)

    moved = upload(b"x\nA\nB")
    moved_url = "/datasets/" + moved["id"]
    m1 = initial_version(moved_url)
    with db.transaction():
        db.execute("SET CONSTRAINTS dataset_rows_position_unique DEFERRED")
        db.execute("UPDATE dataset_rows SET row_position=1-row_position WHERE dataset_id=%s", (moved["id"],))
    m2 = create(moved_url)
    r = call(moved_url + "/rows")["items"][0]
    write(moved_url + "/rows/" + r["row_id"], "PATCH", {"data": {"x": "C"}}, r["revision"])
    m3 = create(moved_url)

    before = state(db)
    identical = compare(typed_url, t1, t3)
    assert t1["id"] != t3["id"] and not identical["items"]
    expect(identical, 0, 0, 0, 1, 0)
    expect(compare(url, first, first, "&status=all"), 0, 0, 0, 4, 0)
    expect(compare(empty_url, empty, again), 0, 0, 0, 0, 0)
    expect(compare(empty_url, empty, full), 1, 0, 0, 0, 0)
    expect(compare(empty_url, full, again), 0, 1, 0, 0, 0)
    print("PASS identical snapshots A/B/A, self, empty/empty, empty/full and full/empty")

    expect(compare(url, first, mid), 0, 0, 1, 3, 1)
    result = compare(url, first, last)
    expect(result, 1, 1, 1, 2, 1)
    assert result["total"] == 3 and result["status"] == "changes"
    changed, deleted, added = result["items"]
    assert changed["changes"] == [dict(column="Город", old_value="Тула", new_value="Тверь",
                                       old_json='"Тула"', new_json='"Тверь"')]
    assert changed["data"]["Код"] == "0001"
    assert deleted["data"] == added["data"] == rows[1]["data"]
    assert deleted["row_id"] == rows[1]["row_id"] != added["row_id"]
    assert deleted["new_position"] is None and added["old_position"] is None
    reverse = compare(url, last, first)
    expect(reverse, 1, 1, 1, 2, 1)
    by_id = {i["row_id"]: i for i in reverse["items"]}
    assert by_id[deleted["row_id"]]["status"] == "added" and by_id[added["row_id"]]["status"] == "deleted"
    cell = by_id[changed["row_id"]]["changes"][0]
    assert (cell["old_value"], cell["new_value"]) == ("Тверь", "Тула")
    print("PASS nonadjacent mixed diff, stable UUIDs despite duplicate content, single cell and reverse")

    typed_page = compare(typed_url, t1, t2)
    expect(typed_page, 0, 0, 1, 0, 5)
    cells = typed_page["items"][0]["changes"]
    assert [c["column"] for c in cells] == ["z", "a", "b", "nested", "s"]
    assert [(c["old_value"], c["new_value"]) for c in cells if c["column"] != "nested"] == [
        (None, ""), (1, "1"), (True, False), ("", None)]
    assert cells[3]["old_value"] == [{"a": 1, "b": 2}] and precise in cells[3]["new_json"]
    assert all(json.loads(c["new_json"]) == c["new_value"] for c in cells)
    print("PASS column order, null/empty, number/string, boolean, nested array/object, JSONB key order and precision")

    swap = compare(moved_url, m1, m2)
    expect(swap, 0, 0, 2, 0, 0)
    assert [(i["old_position"], i["new_position"]) for i in swap["items"]] == [(1, 0), (0, 1)]
    assert all(i["moved"] and not i["changes"] for i in swap["items"])
    both = compare(moved_url, m1, m3)
    expect(both, 0, 0, 2, 0, 1)
    assert both["items"][0]["moved"] and len(both["items"][0]["changes"]) == 1
    print("PASS position-only and combined moves counted once per UUID")

    all_rows = compare(url, first, last, "&status=all")["items"]
    for status, total in dict(changes=3, added=1, deleted=1, modified=1, unchanged=2, all=5).items():
        expected = [i for i in all_rows if status == "all" or i["status"] == status or
                    (status == "changes" and i["status"] != "unchanged")]
        for n in range(1, 5):
            p = compare(url, first, last, f"&status={status}&page_size=2&page={n}")
            assert p["total"] == total and p["page"] == n and p["page_size"] == 2
            assert p["items"] == expected[2*n-2:2*n] and p["stats"] == result["stats"]
    print("PASS six filters x four pages, stable order, complete statistics, both row-count identities")

    for path in ["/datasets/" + str(uuid4()) + query(first, last), url + query(first, full),
                 url + query(full, first), url + query(first, {"id": str(uuid4())}),
                 url + query({"id": str(uuid4())}, last)]:
        assert call(path, 404)["detail"]
    valid = url + query(first, last)
    for path in [url + "/compare", url + query(first, {"id": "bad"}), url + query({"id": "bad"}, last),
                 "/datasets/bad" + query(first, last)]:
        assert call(path, 422)["detail"]
    for suffix in ("page=0", "page=1.5", "page=2147483648", "page_size=-1", "page_size=101", "status=x", "x=1"):
        assert call(valid + "&" + suffix, 422)["detail"]
    call(valid, 422, body=b"{}", method="GET")
    for verb in ("POST", "PATCH", "DELETE"):
        call(valid, 405, method=verb)
    assert state(db) == before
    print("PASS missing/foreign versions and dataset, invalid requests, 405 writes, six tables identical including audit")


if __name__ == "__main__":
    run(verify)
