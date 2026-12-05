"""Tests for scripts/e3-success-latency.py."""

import csv
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("e3_success_latency", ROOT / "scripts" / "e3-success-latency.py")
latency = importlib.util.module_from_spec(spec)
spec.loader.exec_module(latency)

SUMMARY = {"run_id": "E3-test", "repeat": "1", "load_level": "medium", "offered_rps": "150",
           "requests_sent": "4", "requests_ok": "3", "code_commit": "abc"}
DETAIL = {"repeat": 1, "load_level": "medium", "offered_rps": 150.0, "requests_sent": 4, "requests_ok": 3,
          "relay_sessions": 4, "p50_ms": 12.0, "p95_ms": 30.0, "process_p50_ms": 10.0, "process_p95_ms": 20.0,
          "spawn_p50_ms": 1.0}


class SuccessLatencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.prefix = Path(self.tmp.name) / "E3-test"
        with open(f"{self.prefix}.csv", "w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(SUMMARY))
            writer.writeheader()
            writer.writerow(SUMMARY)
        Path(f"{self.prefix}.jsonl").write_text(json.dumps(DETAIL) + "\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_summary_only_run_uses_the_recorded_success_percentiles(self):
        row = latency.rows_for(str(self.prefix))[0]
        self.assertEqual((row["success_p50_ms"], row["success_p95_ms"], row["source"]), (10.0, 20.0, "jsonl"))
        self.assertEqual(row["relay_non_success_max"], 1)  # 4 relayed sessions, 3 successes
        self.assertEqual((row["run_id"], row["code_commit"]), ("E3-test", "abc"))

    def test_linked_relay_latency_of_successful_requests_is_reported(self):
        fields = ["repeat", "load_level", "offered_rps", "request_id", "in_window", "total_ms", "success", "relay_ms"]
        raw = [("1", "medium", "150", "1", "1", 10.0, "1", 15.0), ("1", "medium", "150", "2", "1", 20.0, "1", 30.0),
               ("1", "medium", "150", "3", "1", 9.0, "1", 12.0), ("1", "medium", "150", "4", "1", 99.0, "0", 500.0)]
        with open(f"{self.prefix}.requests.csv", "w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(fields)
            writer.writerows(raw)
        Path(f"{self.prefix}.jsonl").write_text(json.dumps({**DETAIL, "success_relay_p50_ms": 15.0,
                                                            "success_relay_p95_ms": 30.0}) + "\n",
                                                encoding="utf-8")
        row = latency.rows_for(str(self.prefix))[0]
        self.assertEqual((row["success_relay_p50_ms"], row["success_relay_p95_ms"]), (15.0, 30.0))
        self.assertEqual(row["relay_non_success_max"], 0)  # linked by request id, nothing to bound

    def test_old_runs_leave_the_linked_relay_columns_empty(self):
        row = latency.rows_for(str(self.prefix))[0]
        self.assertEqual((row["success_relay_p50_ms"], row["success_relay_p95_ms"]), (None, None))

    def test_raw_request_log_is_recomputed_and_must_agree(self):
        fields = ["repeat", "load_level", "offered_rps", "in_window", "total_ms", "success"]
        raw = [("1", "medium", "150", "1", 10.0, "1"), ("1", "medium", "150", "1", 20.0, "1"),
               ("1", "medium", "150", "1", 9.0, "1"), ("1", "medium", "150", "1", 99.0, "0"),
               ("1", "medium", "150", "0", 1.0, "1")]  # warmup row is ignored
        with open(f"{self.prefix}.requests.csv", "w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(fields)
            writer.writerows(raw)
        row = latency.rows_for(str(self.prefix))[0]
        self.assertEqual((row["success_p50_ms"], row["success_p95_ms"], row["source"]), (10.0, 20.0, "raw"))
        Path(f"{self.prefix}.jsonl").write_text(json.dumps({**DETAIL, "process_p95_ms": 21.0}) + "\n",
                                                encoding="utf-8")
        with self.assertRaises(SystemExit):
            latency.rows_for(str(self.prefix))


if __name__ == "__main__":
    unittest.main()
