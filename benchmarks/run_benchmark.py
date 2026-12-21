import csv
import hashlib
import json
import os
import platform
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter_ns
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.versions import HYBRID_MAX_DELTAS, hybrid_storage
from generate_data import COLUMNS, METHODS, RATES, SEED, SIZES, changes, checksum, encode, initial

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "results"
REPEATS = 3
BATCH = 200
TABLES = ("versions", "version_rows", "version_deltas")


def check(ok, label):
    if not ok:
        raise RuntimeError(label)


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def temporary_database(template="template0"):
    name = "auver_bench_" + uuid4().hex
    with psycopg.connect(dbname="postgres", autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
            sql.Identifier(name), sql.Identifier(template)))
        try:
            yield name
        finally:
            check(name.startswith("auver_bench_") and name != os.environ["PGDATABASE"], "Unsafe database")
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def connect(name):
    check(name.startswith("auver_bench_") and name != os.environ["PGDATABASE"], "Not an isolated database")
    db = psycopg.connect(dbname=name, autocommit=True, row_factory=dict_row)
    db.execute("SET ROLE auver_app")
    return db


def seed(template, size):
    subprocess.run([sys.executable, "/database/migrate.py"], check=True, stdout=subprocess.DEVNULL,
                   env=dict(os.environ, PGDATABASE=template))
    rows = initial(size)
    with connect(template) as db:
        key = db.execute("SELECT auver_import('products','',%s,%s,'products.json','json') AS id",
                         (Jsonb(COLUMNS), Jsonb(rows[:BATCH], dumps=encode))).fetchone()["id"]
        for start in range(BATCH, size, BATCH):
            db.execute("""
                INSERT INTO dataset_rows(dataset_id,row_position,data)
                SELECT %s, %s + ord - 1, data FROM jsonb_array_elements(%s) WITH ORDINALITY t(data,ord)
            """, (key, start, Jsonb(rows[start:start+BATCH], dumps=encode)))
        check(db.execute("SELECT count(*) n FROM dataset_rows").fetchone()["n"] == size, "Seed row count")
    with psycopg.connect(dbname=template, autocommit=True) as db:
        db.execute("VACUUM (ANALYZE) datasets, dataset_rows")
    return key


def increment(db, key, positions):
    for start in range(0, len(positions), BATCH):
        batch = positions[start:start+BATCH]
        result = db.execute("""
            UPDATE dataset_rows
            SET data=jsonb_set(data,ARRAY[%s],to_jsonb((data->>%s)::int+1))
            WHERE dataset_id=%s AND row_position=ANY(%s::bigint[])
        """, (COLUMNS[-1], COLUMNS[-1], key, batch))
        check(result.rowcount == len(batch), "Unexpected number of edits")


def create(db, key, method, version):
    automatic = method == "hybrid"
    t = perf_counter_ns()
    with db.transaction():
        physical = hybrid_storage(db, key) if automatic else method
        vid = db.execute("SELECT auver_create_version(%s,%s,%s,%s) AS id",
                         (key, f"v{version}", physical, automatic)).fetchone()["id"]
    elapsed = perf_counter_ns() - t
    check(vid is not None, "Version was not created")
    return vid, elapsed


def compare(rows, expected, ids, positions):
    check(len(rows) == len(expected), "Wrong row count")
    for item, pos, uid, data in zip(rows, positions, ids, expected, strict=True):
        check((item["row_position"], item["row_id"], item["data"]) == (pos, uid, data),
              f"Mismatch at position {pos}")


def verify(db, key, vid, expected, ids, positions):
    t = perf_counter_ns()
    result = db.execute("""
        SELECT row_id, row_position, data FROM auver_version_rows(%s,%s) ORDER BY row_position
    """, (key, vid), binary=True)
    replay = perf_counter_ns() - t
    rows = result.fetchall()
    compare(rows, expected, ids, positions)
    digest = checksum(expected)
    actual = checksum([r["data"] for r in rows])
    del rows, result
    meta = db.execute("""
        SELECT m.*, d.columns FROM auver_version_metadata m JOIN datasets d ON d.id=m.dataset_id
        WHERE m.id=%s AND m.dataset_id=%s
    """, (vid, key)).fetchone()
    check(meta["columns"] == COLUMNS and meta["row_count"] == len(expected), "Wrong schema or count")
    check(digest == actual == meta["checksum_sha256"], "SHA-256 mismatch")
    return meta, replay, actual


def restore(db, key, vid, expected, ids, positions):
    t = perf_counter_ns()
    changed = db.execute("SELECT auver_restore_snapshot(%s,%s,NULL) AS changed", (key, vid)).fetchone()
    elapsed = perf_counter_ns() - t
    check(changed["changed"], "Restore was a no-op")
    rows = db.execute("""
        SELECT row_id, row_position, data FROM dataset_rows WHERE dataset_id=%s ORDER BY row_position
    """, (key,), binary=True).fetchall()
    compare(rows, expected, ids, positions)
    check(db.execute("SELECT columns FROM datasets WHERE id=%s", (key,)).fetchone()["columns"] == COLUMNS,
          "Restored columns changed")
    return elapsed, checksum([r["data"] for r in rows])


def footprint(db, vid):
    totals = {}
    for table in TABLES:
        totals[table + "_bytes"] = db.execute(
            "SELECT pg_total_relation_size(%s::regclass) n", (table,)).fetchone()["n"]
    totals["physical_bytes"] = sum(totals.values())
    for table in TABLES:
        field = "id" if table == "versions" else "version_id"
        data = db.execute(sql.SQL("""
            SELECT count(*) n, coalesce(sum(octet_length(row_to_json(t)::text)),0) logical
            FROM {} t WHERE {}=%s
        """).format(sql.Identifier(table), sql.Identifier(field)), (vid,)).fetchone()
        totals[table + "_logical"] = data["logical"]
        if table != "versions":
            totals[table + "_count"] = data["n"]
    return totals


def identity(db, key):
    ids = [row["row_id"] for row in db.execute(
        "SELECT row_id FROM dataset_rows WHERE dataset_id=%s ORDER BY row_position", (key,))]
    check(len(ids) == len(set(ids)), "Duplicate identifiers")
    return ids


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def history(template, key, size, rate, repeat, method):
    tag = f"n={size}, p={rate}, r={repeat}, {method}"
    expected = initial(size)
    records = []
    with temporary_database(template) as name, connect(name) as db:
        check(db.execute("SELECT count(*) n FROM versions").fetchone()["n"] == 0, "Nonempty history")
        ids = identity(db, key)
        ids_hash = hashlib.sha256(b"".join(u.bytes for u in ids)).hexdigest()
        parent = None
        depth = 0
        for v in range(1, 11):
            if v > 1:
                positions = changes(size, rate, v)
                increment(db, key, positions)
                for pos in positions:
                    expected[pos][COLUMNS[-1]] += 1
            requested = "snapshot" if method == "delta" and v == 1 else method
            vid, create_ns = create(db, key, requested, v)
            meta, replay_ns, actual = verify(db, key, vid, expected, ids, range(size))
            probe = list(range(size // 100))
            increment(db, key, probe)
            restore_ns, restored = restore(db, key, vid, expected, ids, range(size))
            check(restored == actual, "Restoration SHA-256 mismatch")
            snapshot = meta["storage_method"] == "snapshot"
            check(meta["version_number"] == v and meta["parent_version_id"] == parent and
                  meta["versioning_method"] == requested, "Unexpected metadata")
            if method == "hybrid":
                check(snapshot == (v == 1 or depth >= HYBRID_MAX_DELTAS), "Wrong automatic storage")
            else:
                check(meta["storage_method"] == requested, "Wrong manual storage")
            depth = 0 if snapshot else depth + 1
            parent = vid
            space = footprint(db, vid)
            check(space["version_rows_count"] == (size if snapshot else 0) and
                  space["version_deltas_count"] == (0 if snapshot else len(positions)), "Physical counts")
            count = space["version_rows_count"] + space["version_deltas_count"]
            check(count == meta["stored_records"] and depth == meta["chain_length"], "Depth/count")
            records.append(dict(size=size, percent=rate, repeat=repeat, method=method, version=v,
                                requested=requested, storage=meta["storage_method"], depth=depth,
                                changed_rows=0 if v == 1 else len(positions), stored_records=count,
                                logical_bytes=sum(space[t + "_logical"] for t in TABLES), **space,
                                create_ns=create_ns, replay_ns=replay_ns, restore_ns=restore_ns,
                                probe_rows=len(probe), row_count=meta["row_count"], ids_sha256=ids_hash,
                                saved_sha256=meta["checksum_sha256"], replay_sha256=actual,
                                restored_sha256=restored, version_id=vid, checked="PASS"))
            if size == 100000:
                print(now(), tag, v, round(create_ns/1e9, 3), flush=True)
        if repeat:
            write_csv(OUT / "parts" / f"{size}_{rate}_{repeat}_{method}.csv", records)
        print(now(), "PASS", tag, flush=True)
    return records


def mixed(template, key):
    for method in METHODS:
        with temporary_database(template) as name, connect(name) as db:
            base = initial(1000)
            ids = identity(db, key)
            first, _ = create(db, key, "snapshot" if method == "delta" else method, 1)
            verify(db, key, first, base, ids, range(1000))
            increment(db, key, [0])
            db.execute("DELETE FROM dataset_rows WHERE dataset_id=%s AND row_position=1", (key,))
            added = initial(1001)[-1]
            extra = db.execute("""
                INSERT INTO dataset_rows(dataset_id,row_position,data)
                VALUES (%s,1000,%s) RETURNING row_id
            """, (key, Jsonb(added))).fetchone()["row_id"]
            after = [dict(base[0]), *base[2:], added]
            after[0][COLUMNS[-1]] += 1
            new_ids = [ids[0], *ids[2:], extra]
            positions = [0, *range(2, 1001)]
            second, _ = create(db, key, method, 2)
            meta, _, _ = verify(db, key, second, after, new_ids, positions)
            if meta["storage_method"] == "delta":
                check(all(meta["delta_stats"][k] == 1 for k in ("added", "deleted", "updated")), "Mixed Delta")
            for vid, rows, keys, order in [(first, base, ids, range(1000)), (second, after, new_ids, positions)]:
                _, restored = restore(db, key, vid, rows, keys, order)
                check(restored == checksum(rows), "Mixed restore")
            print("PASS insert/delete/update and restore", method, flush=True)


def environment():
    with psycopg.connect(dbname="postgres") as db:
        cfg = {k: db.execute("SHOW " + k).fetchone()[0] for k in (
            "server_version", "shared_buffers", "work_mem", "synchronous_commit", "fsync",
            "jit", "max_parallel_workers_per_gather", "block_size", "server_encoding")}
    return dict(started_utc=now(), seed=SEED, sizes=SIZES, percentages=RATES, methods=METHODS,
                versions=10, repeats=REPEATS, hybrid_max_deltas=HYBRID_MAX_DELTAS,
                warmup="one full triplet at 1000 rows and 10%, excluded",
                workers=3, batch_size=BATCH, restore_probe_percent=1, python=platform.python_version(),
                psycopg=psycopg.__version__, platform=platform.platform(), postgresql=cfg,
                cpu=next(s.split(":", 1)[1].strip() for s in Path("/proc/cpuinfo").read_text().splitlines()
                         if s.startswith("model name")), cpus=os.cpu_count(),
                memory_kib=int(Path("/proc/meminfo").read_text().splitlines()[0].split()[1]),
                migration_hashes={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in sorted(Path("/database/migrations").glob("*.sql"))})


def save_env(data):
    (OUT / "environment.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")


def group(pool, template, key, n, p, repeat):
    order = METHODS[repeat % 3:] + METHODS[:repeat % 3]
    tasks = [pool.submit(history, template, key, n, p, repeat, method) for method in order]
    rows = [task.result() for task in tasks]
    for version in zip(*rows, strict=True):
        check(len({(v["ids_sha256"], v["saved_sha256"]) for v in version}) == 1, "Different input")
    return [v for series in rows for v in series]


def main():
    (OUT / "parts").mkdir(exist_ok=True, parents=True)
    env = environment()
    save_env(env)
    records = []
    with ProcessPoolExecutor(max_workers=3) as pool:
        for n in SIZES:
            with temporary_database() as template:
                print(now(), "Preparing", n, flush=True)
                key = seed(template, n)
                print(now(), "Seed ready", n, flush=True)
                if n == SIZES[0]:
                    group(pool, template, key, n, 10, 0)
                    mixed(template, key)
                for repeat in range(1, REPEATS + 1):
                    for p in RATES[repeat-1:] + RATES[:repeat-1]:
                        records.extend(group(pool, template, key, n, p, repeat))
                        write_csv(OUT / "raw_results.csv", records)
                        print(now(), len(records), "verified measured versions", flush=True)
    env["finished_utc"] = now()
    save_env(env)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        (OUT / "verification.txt").write_text(f"FAILED {now()} {type(exc).__name__}: {exc}\n", encoding="utf-8")
        raise
