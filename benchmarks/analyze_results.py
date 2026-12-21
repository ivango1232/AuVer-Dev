import argparse
import csv
import json
import os
from collections import defaultdict
from pathlib import Path
from statistics import mean, median, stdev

from generate_data import METHODS, RATES, SIZES

OUT = Path(os.getenv("AUVER_RESULTS", Path(__file__).parent / "results"))
NAMES = dict(snapshot="Snapshot", delta="Delta", hybrid="Hybrid")
TIMES = ("initial", "create", "replay", "restore")
TABLES = ("versions", "version_rows", "version_deltas")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def statistics(values):
    return dict(n=len(values), mean=mean(values), median=median(values), min=min(values),
                max=max(values), sd=stdev(values))


def durations(series):
    return {
        "initial_ms": [series[0]["create_ns"] / 1e6],
        "create_ms": [r["create_ns"] / 1e6 for r in series[1:]],
        "replay_ms": [r["replay_ns"] / 1e6 for r in series],
        "restore_ms": [r["restore_ns"] / 1e6 for r in series],
    }


def aggregate(key, runs):
    n, p, method = key
    result = dict(size=n, percent=p, method=method, repeats=len(runs))
    samples = defaultdict(list)
    for series in runs:
        for name, values in durations(series).items():
            samples[name].extend(values)
            if len(values) > 1:
                samples[name + "_run_avg"].append(mean(values))
        for name in ("stored_records", "logical_bytes", "version_rows_count", "version_deltas_count"):
            samples[name].append(sum(r[name] for r in series))
        for name in ("physical_bytes", *(t + "_bytes" for t in TABLES)):
            samples[name].append(series[-1][name])
        samples["max_depth"].append(max(r["depth"] for r in series))
    for name, values in samples.items():
        for stat, value in statistics(values).items():
            result[name + "_" + stat] = value
    return result


def compare(summary):
    for (n, p, method), row in summary.items():
        base = summary[n, p, "snapshot"]
        for key in ("physical_bytes", "logical_bytes", "stored_records"):
            row[key + "_saving_pct"] = 100 * (1 - row[key + "_mean"] / base[key + "_mean"])
        for name in TIMES:
            key = name + "_ms_mean"
            row[name + "_diff_ms"] = row[key] - base[key]
            row[name + "_diff_pct"] = 100 * (row[key] / base[key] - 1)


def load(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return [{k: int(v) if v.isdigit() and not k.endswith("sha256") else v
                 for k, v in row.items()} for row in csv.DictReader(stream)]


def validate(rows, env):
    histories = defaultdict(list)
    unique_ids = set()
    hashes = {}
    identities = {}
    for r in rows:
        n, p, v = r["size"], r["percent"], r["version"]
        key = (n, p, r["method"], r["repeat"])
        histories[key].append(r)
        require(r["checked"] == "PASS" and r["row_count"] == n, f"Bad row count or status {key} v{v}")
        require(r["changed_rows"] == (0 if v == 1 else n * p // 100) and
                r["probe_rows"] == n // 100, f"Unexpected edits {key} v{v}")
        require(r["version_id"] not in unique_ids, "Repeated version UUID")
        unique_ids.add(r["version_id"])
        original = hashes.setdefault((n, p if v > 1 else 0, v), r["saved_sha256"])
        require(len(original) == 64 and original == r["saved_sha256"] == r["replay_sha256"] ==
                r["restored_sha256"], f"Different logical states {key} v{v}")
        require(identities.setdefault(n, r["ids_sha256"]) == r["ids_sha256"], "Row UUIDs changed")
        for field in ("create_ns", "replay_ns", "restore_ns", "logical_bytes", "physical_bytes"):
            require(r[field] > 0, f"Invalid {field} {key}")
        for suffix, total in (("_bytes", "physical_bytes"), ("_logical", "logical_bytes")):
            require(sum(r[t + suffix] for t in TABLES) == r[total], f"Storage mismatch {key}")
    wanted = {(n, p, m, i) for n in SIZES for p in RATES for m in METHODS
              for i in range(1, env["repeats"] + 1)}
    require(env["repeats"] >= 3 and set(histories) == wanted, "Incomplete experiment matrix")
    for key, series in histories.items():
        n, p, method, repeat = key
        series.sort(key=lambda r: r["version"])
        require([r["version"] for r in series] == list(range(1, 11)), f"Incomplete {key}")
        depth = 0
        for r in series:
            v = r["version"]
            full = v == 1 or method == "snapshot" or (method == "hybrid" and depth >= env["hybrid_max_deltas"])
            depth = 0 if full else depth + 1
            require(r["requested"] == ("snapshot" if method == "delta" and v == 1 else method) and
                    r["storage"] == ("snapshot" if full else "delta") and depth == r["depth"], f"Chain {key}")
            require(r["version_rows_count"] == (n if full else 0) and
                    r["version_deltas_count"] == (0 if full else n*p//100) and
                    r["stored_records"] == r["version_rows_count"] + r["version_deltas_count"],
                    f"Storage counts {key} v{v}")
    return histories


def display(results):
    print("AuVer   |   Сравнение методов версионирования   |   10 версий, 3 повтора")
    print("Время в мс, средние значения. Создание — v2–v10. Размер включает индексы и TOAST.\n")
    print("   Строк  Правки  Метод      Записей    МиБ    Экономия    Создание    Воспр.    Восстан.")
    for row in results:
        fmt = ("{size:8,d}  {percent:5d}%  {label:8s} {stored_records_mean:9,.0f} {mib:7.2f}"
               " {saving:9.1f}% {create_ms_mean:11.2f} {replay_ms_mean:9.2f} {restore_ms_mean:10.2f}")
        print(fmt.format(**row, label=NAMES[row["method"]], mib=row["physical_bytes_mean"] / 2**20,
                         saving=row["physical_bytes_saving_pct"]).replace(",", " "))
        if row["method"] == "hybrid":
            print()
    print("Экономия — по физическому размеру относительно Snapshot.")


def report():
    env = json.loads((OUT / "environment.json").read_text(encoding="utf-8"))
    require("finished_utc" in env, "The benchmark has not completed")
    rows = load(OUT / "raw_results.csv")
    histories = validate(rows, env)
    summary = {}
    for n in SIZES:
        for p in RATES:
            for m in METHODS:
                runs = [histories[n, p, m, i] for i in range(1, env["repeats"] + 1)]
                summary[n, p, m] = aggregate((n, p, m), runs)
    compare(summary)
    with (OUT / "summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=next(iter(summary.values())).keys())
        writer.writeheader()
        for row in summary.values():
            writer.writerow({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()})
    lines = [
        f"PASS {env['started_utc']} to {env['finished_utc']}",
        f"PASS {len(summary)} cases, {len(histories)} independent histories, {len(rows)} versions",
        f"PASS {sum(r['row_count'] for r in rows)} rows checked on both replay and restore",
        "PASS counts, order, column order, UUIDs, positions, values, SHA-256 and physical records",
        "PASS identical row IDs and expected states across methods and repeats",
        "PASS warm-up excluded, insert + delete + update and both restores for each method",
        "PASS all measured histories used their own empty migrated database",
    ]
    for key, series in sorted(histories.items()):
        n, p, m, i = key
        lines.append(f"PASS n={n:6} changes={p:2}% {NAMES[m]:8} trial={i} "
                     f"v1-v10 records={sum(r['stored_records'] for r in series)} "
                     f"bytes={series[-1]['physical_bytes']} depth={max(r['depth'] for r in series)}")
    (OUT / "verification.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return list(summary.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--show", action="store_true", help="Print all results without modifying files")
    parser.add_argument("--size", type=int, choices=SIZES, help="Limit the printed table with --show")
    args = parser.parse_args()
    if args.size and not args.show:
        parser.error("--size requires --show")
    if args.show:
        with (OUT / "summary.csv").open(encoding="utf-8", newline="") as stream:
            records = [{k: (v if k == "method" else float(v) if "." in v or "e" in v else int(v))
                        for k, v in r.items()} for r in csv.DictReader(stream)]
        display([r for r in records if args.size is None or r["size"] == args.size])
    else:
        display(report())
