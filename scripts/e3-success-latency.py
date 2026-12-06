#!/usr/bin/env python3
"""Success-only latency per E3 step, next to the relay latency in load-summary.csv.

Before success-only CSV latency, load-summary.csv p50_ms/p95_ms were relay
sessions (accept to close) whose upstream connect succeeded, which can include
sessions whose request then failed; newer runs keep that figure as
relay_all_p50/p95_ms in OUT.jsonl, shown here as relay_p50/p95_ms. This table adds the latency of successful requests only, measured at
the client process (start to exit, includes process start-up; see spawn_p50_ms).

Runs made after per-request relay ports were added also link each request's
success and relay time by request_id, giving success_relay_p50/p95_ms: the
relay latency of successful requests only. Older runs leave those empty and
show relay_non_success_max instead, an upper bound on failed sessions inside
the relay figures.

For each OUT prefix it reads OUT.csv and OUT.jsonl. When OUT.requests.csv exists
the success-only percentiles are recomputed from it and must match the jsonl.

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
          "success_p50_ms", "success_p95_ms", "success_relay_p50_ms", "success_relay_p95_ms",
          "spawn_p50_ms", "source", "code_commit"]


def _raw_success(path):
    """{(repeat, load_level, offered_rps): ([total_ms], [relay_ms] or None)} of successful in-window requests"""
    steps = {}
    with open(path, newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            key = (row["repeat"], row["load_level"], row["offered_rps"])
            totals, relays = steps.setdefault(key, ([], [] if "relay_ms" in row else None))
            if row["in_window"] == "1" and row["success"] == "1":
                totals.append(float(row["total_ms"]))
                if relays is not None and row["relay_ms"]:
                    relays.append(float(row["relay_ms"]))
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
        relay50, relay95 = detail.get("success_relay_p50_ms"), detail.get("success_relay_p95_ms")
        linked = False
        if raw is not None:
            totals, relays = raw.get((row["repeat"], row["load_level"], row["offered_rps"]), ([], None))
            p50, p95, source = percentile(totals, 50), percentile(totals, 95), "raw"
            if (p50, p95) != (detail.get("process_p50_ms"), detail.get("process_p95_ms")):
                raise SystemExit(f"{prefix} repeat {row['repeat']} {row['load_level']}: raw log disagrees with jsonl")
            if relays is not None:
                linked = True
                relay50, relay95 = percentile(relays, 50), percentile(relays, 95)
                if (relay50, relay95) != (detail.get("success_relay_p50_ms"), detail.get("success_relay_p95_ms")):
                    raise SystemExit(f"{prefix} repeat {row['repeat']} {row['load_level']}: "
                                     "raw relay latency disagrees with jsonl")
        rows.append({"run_id": row["run_id"], "repeat": row["repeat"], "load_level": row["load_level"],
                     "offered_rps": row["offered_rps"], "requests_sent": detail["requests_sent"],
                     "requests_ok": detail["requests_ok"], "relay_p50_ms": detail.get("relay_all_p50_ms", detail.get("p50_ms")),
                     "relay_p95_ms": detail.get("relay_all_p95_ms", detail.get("p95_ms")),
                     "relay_non_success_max": 0 if linked else max(0, detail["relay_sessions"] - detail["requests_ok"]),
                     "success_p50_ms": p50, "success_p95_ms": p95,
                     "success_relay_p50_ms": relay50, "success_relay_p95_ms": relay95,
                     "spawn_p50_ms": detail.get("spawn_p50_ms"),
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
