#!/usr/bin/env python3
"""Success-only latency per E3 step, next to the relay latency in load-summary.csv.

load-summary.csv p50_ms/p95_ms are relay sessions (accept to close) whose
upstream connect succeeded, which can include sessions whose request then
failed. This table adds the latency of successful requests only, measured at
the client process (start to exit, includes process start-up; see spawn_p50_ms).

For each OUT prefix it reads OUT.csv and OUT.jsonl. When OUT.requests.csv exists
(e3-load.py since the raw logs were added) the success-only percentiles are
recomputed from it and must match the jsonl. Older runs have only the jsonl
values, which e3-load.py computed from the same successful requests.

Usage: e3-success-latency.py OUT [OUT ...] --out success-latency.csv
"""

import argparse
import csv
import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location("e3_load", Path(__file__).with_name("e3-load.py"))
_e3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_e3)
percentile = _e3.percentile

FIELDS = ["run_id", "repeat", "load_level", "offered_rps", "requests_sent", "requests_ok",
          "relay_p50_ms", "relay_p95_ms", "relay_non_success_max",
          "success_p50_ms", "success_p95_ms", "spawn_p50_ms", "source", "code_commit"]


def _raw_success(path):
    """{(repeat, load_level, offered_rps): [total_ms of successful in-window requests]}"""
    steps = {}
    with open(path, newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            key = (row["repeat"], row["load_level"], row["offered_rps"])
            values = steps.setdefault(key, [])
            if row["in_window"] == "1" and row["success"] == "1":
                values.append(float(row["total_ms"]))
    return steps


def rows_for(prefix):
    with open(f"{prefix}.csv", newline="", encoding="utf-8") as stream:
        summary = list(csv.DictReader(stream))
    details = [json.loads(line) for line in Path(f"{prefix}.jsonl").read_text(encoding="utf-8").splitlines() if line]
    if len(summary) != len(details):
        raise SystemExit(f"{prefix}: {len(summary)} summary rows but {len(details)} detail lines")
    raw_path = Path(f"{prefix}.requests.csv")
    raw = _raw_success(raw_path) if raw_path.exists() else None
    rows = []
    for row, detail in zip(summary, details):
        p50, p95, source = detail.get("process_p50_ms"), detail.get("process_p95_ms"), "jsonl"
        if raw is not None:
            values = raw.get((row["repeat"], row["load_level"], row["offered_rps"]), [])
            p50, p95, source = percentile(values, 50), percentile(values, 95), "raw"
            if (p50, p95) != (detail.get("process_p50_ms"), detail.get("process_p95_ms")):
                raise SystemExit(f"{prefix} repeat {row['repeat']} {row['load_level']}: raw log disagrees with jsonl")
        rows.append({"run_id": row["run_id"], "repeat": row["repeat"], "load_level": row["load_level"],
                     "offered_rps": row["offered_rps"], "requests_sent": detail["requests_sent"],
                     "requests_ok": detail["requests_ok"], "relay_p50_ms": detail.get("p50_ms"),
                     "relay_p95_ms": detail.get("p95_ms"),
                     "relay_non_success_max": max(0, detail["relay_sessions"] - detail["requests_ok"]),
                     "success_p50_ms": p50, "success_p95_ms": p95, "spawn_p50_ms": detail.get("spawn_p50_ms"),
                     "source": source, "code_commit": row["code_commit"]})
    return rows


def _fmt(value):
    return "" if value is None else round(value, 2) if isinstance(value, float) else value


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("prefixes", nargs="+", help="e3-load.py --out prefixes")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    rows = [row for prefix in args.prefixes for row in rows_for(prefix)]
    with open(args.out, "x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows({key: _fmt(value) for key, value in row.items()} for row in rows)
    print(f"{len(rows)} rows -> {args.out}")


if __name__ == "__main__":
    main()
