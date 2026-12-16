"""Tests for scripts/e3-load.py with a Python stand-in server and client, so no
compiler or private material is needed.
Run: python3 -m unittest discover -s scripts -p "test_e3*.py" -v"""
import asyncio
import contextlib
import csv
import errno
import importlib.util
import io
import json
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("e3_load", ROOT / "scripts" / "e3-load.py")
e3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e3)

# Reads the whole request, then replies. Mode "echo" is deterministic;
# mode "counter" makes every reply different, so outputs stop matching;
# mode "mixed" echoes, except a request containing "bad" waits 0.3 s and gets a counter reply.
FAKE_SERVER = r'''
import socket, sys, threading, time
port, mode = int(sys.argv[1]), sys.argv[2]
count = 0
lock = threading.Lock()
def serve(conn):
    global count
    data = b""
    while chunk := conn.recv(4096):
        data += chunk
    with lock:
        count += 1
        n = count
    bad = mode == "counter" or (mode == "mixed" and b"bad" in data)
    if mode == "mixed" and bad:
        time.sleep(0.3)
    conn.sendall(b"N:%d" % n if bad else b"R:" + data)
    conn.close()
listener = socket.socket()
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", port))
listener.listen(512)
print("ready", flush=True)
while True:
    conn, _ = listener.accept()
    threading.Thread(target=serve, args=(conn,), daemon=True).start()
'''

# Usage: fake_client.py PORT [--sleep=S] [--reconnect=S] WORD...
# --reconnect=S opens and drops one connection, waits S seconds, then makes the real request.
FAKE_CLIENT = r'''
import socket, sys, time
port, args = int(sys.argv[1]), sys.argv[2:]
for a in [a for a in args if a.startswith("--sleep=")]:
    time.sleep(float(a.split("=", 1)[1]))
    args.remove(a)
for a in [a for a in args if a.startswith("--reconnect=")]:
    socket.create_connection(("127.0.0.1", port), timeout=5).close()
    time.sleep(float(a.split("=", 1)[1]))
    args.remove(a)
s = socket.create_connection(("127.0.0.1", port), timeout=5)
s.sendall(" ".join(args).encode())
s.shutdown(socket.SHUT_WR)
data = b""
while chunk := s.recv(4096):
    data += chunk
sys.stdout.write(data.decode())
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PureFunctionTests(unittest.TestCase):
    def test_csv_columns_match_n03_template(self):
        header = (ROOT / "docs" / "templates" / "load-summary.csv").read_text(encoding="utf-8-sig").splitlines()[0]
        self.assertEqual(e3.FIELDS, header.split(","))

    def test_percentile_is_nearest_rank(self):
        values = list(range(1, 11))
        self.assertEqual(e3.percentile(values, 50), 5)
        self.assertEqual(e3.percentile(values, 95), 10)
        self.assertEqual(e3.percentile([7.5], 95), 7.5)
        self.assertIsNone(e3.percentile([], 50))

    def test_stability_rule(self):
        self.assertTrue(e3.is_stable(1000, 1000, 50, 20))      # 0% error, 100% throughput
        self.assertFalse(e3.is_stable(1000, 989, 50, 20))      # 1.1% error
        self.assertFalse(e3.is_stable(900, 900, 50, 20))       # 45/s < 95% of 50/s
        self.assertFalse(e3.is_stable(0, 0, 50, 20))

    def test_bad_arguments_rejected(self):
        base = ["--client", "x", "--sessions", "s.json", "--target", "127.0.0.1:1", "--run-id", "r", "--out", "o"]
        for extra in (["--rates", "10,50", "--levels", "low"], ["--rates", "10", "--levels", "top"],
                      ["--rates", "0"], ["--rates", "10", "--duration", "0"]):
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                e3.parse_args(base + extra)
        with self.assertRaises(SystemExit):
            e3.parse_args(base[:4] + ["--target", "nohostport"] + base[6:] + ["--rates", "10"])


class LoadRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "server.py").write_text(FAKE_SERVER, encoding="utf-8")
        (self.dir / "client.py").write_text(FAKE_CLIENT, encoding="utf-8")
        self.client = f"{shlex.quote(sys.executable)} {shlex.quote(str(self.dir / 'client.py'))}"
        self.servers = []

    def tearDown(self):
        for proc in self.servers:
            proc.kill()
            proc.wait()
        self.tmp.cleanup()

    def start_server(self, mode="echo"):
        port = free_port()
        proc = subprocess.Popen([sys.executable, str(self.dir / "server.py"), str(port), mode],
                                stdout=subprocess.PIPE, text=True)
        self.servers.append(proc)
        self.assertEqual(proc.stdout.readline().strip(), "ready")
        return port

    def run_load(self, target_port, sessions, *extra, out=None):
        (self.dir / "sessions.json").write_text(json.dumps(sessions), encoding="utf-8")
        out = out or self.dir / f"out-{time.monotonic_ns()}"
        code = e3.main(["--client", self.client, "--sessions", str(self.dir / "sessions.json"),
                        "--target", f"127.0.0.1:{target_port}",
                        "--run-id", "test-run", "--out", str(out), "--rest", "0.1", *extra])
        return code, out

    def rows(self, out):
        with open(f"{out}.csv", newline="", encoding="utf-8") as stream:
            return list(csv.DictReader(stream))

    def test_open_loop_steps_write_one_row_each(self):
        port = self.start_server()
        code, out = self.run_load(port, [{"id": "a", "args": ["one"]}, {"id": "b", "args": ["two", "three"]}],
                                  "--rates", "20,40", "--levels", "low,medium", "--warmup", "0.2",
                                  "--duration", "1", "--repeats", "2")
        self.assertEqual(code, 0)
        rows = self.rows(out)
        self.assertEqual([(r["repeat"], r["load_level"], r["offered_rps"]) for r in rows],
                         [("1", "low", "20"), ("1", "medium", "40"), ("2", "low", "20"), ("2", "medium", "40")])
        for row in rows:
            sent = int(row["requests_sent"])
            self.assertGreaterEqual(sent, float(row["offered_rps"]) * 0.8)
            self.assertEqual((row["requests_ok"], row["requests_error"], row["error_rate"]), (str(sent), "0", "0.0"))
            self.assertNotEqual(row["p50_ms"], "")
            self.assertNotIn("GENERATOR_LIMITED", row["notes"])
            self.assertEqual((row["condition"], row["client_origin"], row["duration_s"]), ("original", "original", "1"))
        details = [json.loads(line) for line in Path(f"{out}.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(details), 4)
        self.assertTrue(all(d["generator_limited"] is None and d["relay_sessions"] > 0 for d in details))

    def test_upstream_failures_record_error_code_and_time(self):
        closed = free_port()  # nothing listens here, so every upstream connect is refused

        async def scenario():
            relay = e3.Relay("127.0.0.1", closed)
            try:
                return await e3.run_step(shlex.split(self.client), [{"id": "a", "args": ["x"]}],
                                         {"a": "R:x"}, relay, 10, 0, 0.5, client_timeout=5,
                                         max_lag_ms=500, max_inflight=100)
            finally:
                await relay.close()

        res = asyncio.run(scenario())
        failed = res["relay_upstream_failed"]
        self.assertGreater(failed, 0)
        self.assertEqual(res["upstream_errors"], {"ECONNREFUSED": failed})
        self.assertEqual(sum(sum(c.values()) for c in res["upstream_failures_per_second"].values()), failed)
        self.assertLessEqual(res["step_started_at"], res["upstream_failure_first"])
        self.assertLessEqual(res["upstream_failure_first"], res["upstream_failure_last"])
        self.assertLessEqual(res["upstream_failure_last"], res["step_ended_at"])
        args = e3.parse_args(["--client", "c", "--sessions", "s", "--target", "h:1", "--rates", "10",
                              "--run-id", "r", "--out", "o"])
        self.assertIn(f"upstream_errors=ECONNREFUSED:{failed}", e3.csv_row(args, 1, "pilot", res, "t", "c")["notes"])

    def test_raw_request_and_relay_logs_allow_recomputing_the_percentiles(self):
        port = self.start_server()
        code, out = self.run_load(port, [{"id": "a", "args": ["one"]}, {"id": "b", "args": ["two"]}],
                                  "--rates", "20", "--warmup", "0.3", "--duration", "1")
        self.assertEqual(code, 0)
        detail = json.loads(Path(f"{out}.jsonl").read_text(encoding="utf-8").splitlines()[0])
        with open(f"{out}.requests.csv", newline="", encoding="utf-8") as stream:
            requests = list(csv.DictReader(stream))
        with open(f"{out}.relay.csv", newline="", encoding="utf-8") as stream:
            relay = list(csv.DictReader(stream))
        measured = [r for r in requests if r["in_window"] == "1"]
        self.assertGreater(len(requests), len(measured))  # warmup requests are kept, flagged 0
        self.assertEqual(len(measured), detail["requests_sent"])
        success = [float(r["total_ms"]) for r in measured if r["success"] == "1"]
        self.assertEqual(len(success), detail["requests_ok"])
        self.assertAlmostEqual(e3.percentile(success, 95), detail["process_p95_ms"], places=3)
        relayed = [float(r["duration_ms"]) for r in relay if r["in_window"] == "1" and r["upstream_ok"] == "1"]
        self.assertEqual(len(relayed), detail["relay_sessions"])
        self.assertAlmostEqual(e3.percentile(relayed, 50), detail["relay_all_p50_ms"], places=3)
        self.assertTrue(all(r["repeat"] == "1" and r["load_level"] == "pilot" for r in requests + relay))
        self.assertRegex(requests[0]["started_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00$")

    def request_log(self, out):
        with open(f"{out}.requests.csv", newline="", encoding="utf-8") as stream:
            return list(csv.DictReader(stream))

    def test_each_request_links_its_success_and_relay_latency_by_id(self):
        port = self.start_server()
        code, out = self.run_load(port, [{"id": "a", "args": ["one"]}, {"id": "b", "args": ["two"]}],
                                  "--rates", "30", "--warmup", "0.3", "--duration", "1")
        self.assertEqual(code, 0)
        detail = json.loads(Path(f"{out}.jsonl").read_text(encoding="utf-8").splitlines()[0])
        requests = self.request_log(out)
        self.assertEqual(len({r["request_id"] for r in requests}), len(requests))
        with open(f"{out}.relay.csv", newline="", encoding="utf-8") as stream:
            relay = list(csv.DictReader(stream))
        self.assertTrue({r["request_id"] for r in relay} <= {r["request_id"] for r in requests})
        success = [r for r in requests if r["in_window"] == "1" and r["success"] == "1"]
        self.assertTrue(success and all(r["relay_ms"] and r["upstream_ok"] == "1" for r in success))
        relay_by_id = {r["request_id"]: float(r["duration_ms"]) for r in relay}
        self.assertTrue(all(float(r["relay_ms"]) == relay_by_id[r["request_id"]] for r in success))
        values = [float(r["relay_ms"]) for r in success]
        self.assertAlmostEqual(detail["success_relay_p50_ms"], e3.percentile(values, 50), places=6)
        self.assertAlmostEqual(detail["success_relay_p95_ms"], e3.percentile(values, 95), places=6)
        # load-summary.csv p50_ms/p95_ms are the same success-only relay latency
        row = self.rows(out)[0]
        self.assertEqual(row["p50_ms"], str(round(e3.percentile(values, 50), 2)))
        self.assertEqual(row["p95_ms"], str(round(e3.percentile(values, 95), 2)))
        self.assertEqual((detail["p50_ms"], detail["p95_ms"]),
                         (detail["success_relay_p50_ms"], detail["success_relay_p95_ms"]))

    def test_failed_requests_keep_their_relay_latency_but_leave_the_success_percentiles(self):
        port = self.start_server(mode="counter")
        code, out = self.run_load(port, [{"id": "a", "args": ["x"]}], "--rates", "10", "--warmup", "0",
                                  "--duration", "0.5")
        self.assertEqual(code, 0)
        detail = json.loads(Path(f"{out}.jsonl").read_text(encoding="utf-8").splitlines()[0])
        measured = [r for r in self.request_log(out) if r["in_window"] == "1"]
        self.assertTrue(measured and all(r["success"] == "0" and r["relay_ms"] for r in measured))
        self.assertIsNone(detail["success_relay_p50_ms"])
        # no successful request: both CSV latency cells are empty, though relay sessions existed
        row = self.rows(out)[0]
        self.assertEqual((row["requests_ok"], row["p50_ms"], row["p95_ms"]), ("0", "", ""))
        self.assertGreater(detail["relay_sessions"], 0)
        self.assertIsNotNone(detail["relay_all_p95_ms"])

    def test_mixed_success_and_failure_keeps_failed_latency_out_of_csv(self):
        port = self.start_server(mode="mixed")
        code, out = self.run_load(port, [{"id": "a", "args": ["one"]}, {"id": "b", "args": ["bad"]}],
                                  "--rates", "10", "--warmup", "0.2", "--duration", "1.5")
        self.assertEqual(code, 0)
        row = self.rows(out)[0]
        detail = json.loads(Path(f"{out}.jsonl").read_text(encoding="utf-8").splitlines()[0])
        measured = [r for r in self.request_log(out) if r["in_window"] == "1"]
        success = [float(r["relay_ms"]) for r in measured if r["success"] == "1"]
        failed = [float(r["relay_ms"]) for r in measured if r["success"] == "0"]
        self.assertTrue(success and failed)
        # Compare samples, not clock thresholds (timer resolution differs by OS):
        # the CSV holds the success-only percentiles, the all-session ones include the slower failures.
        self.assertGreater(min(failed), max(success))
        self.assertEqual(row["p50_ms"], str(round(e3.percentile(success, 50), 2)))
        self.assertEqual(row["p95_ms"], str(round(e3.percentile(success, 95), 2)))
        relayed = success + failed
        self.assertAlmostEqual(detail["relay_all_p95_ms"], e3.percentile(relayed, 95), places=6)
        self.assertGreater(detail["relay_all_p95_ms"], detail["p95_ms"])
        self.assertEqual(detail["success_relay_missing"], 0)

    def test_a_reconnecting_client_is_timed_from_first_connect_to_last_close(self):
        port = self.start_server()
        code, out = self.run_load(port, [{"id": "a", "args": ["--reconnect=0.2", "x"]}],
                                  "--rates", "5", "--warmup", "0", "--duration", "1")
        self.assertEqual(code, 0)
        measured = [r for r in self.request_log(out) if r["in_window"] == "1"]
        self.assertTrue(measured and all(r["success"] == "1" and r["relay_count"] == "2" for r in measured))
        # each request spans both connections, so it lasts longer than its own process start-up gap;
        # 150 ms leaves room for coarse OS timers under the 0.2 s pause
        self.assertTrue(all(float(r["relay_ms"]) >= 150 for r in measured))
        self.assertGreaterEqual(float(self.rows(out)[0]["p50_ms"]), 150)

    def test_released_relay_port_rests_before_reuse(self):
        async def scenario():
            relay = e3.Relay("127.0.0.1", 1)
            try:
                first, _ = await relay.acquire()
                relay.release(first)
                second, _ = await relay.acquire()  # first is still resting
                relay.reuse_delay = 0
                relay.release(second)
                third, _ = await relay.acquire()  # oldest rested port comes back first
                return first, second, third
            finally:
                await relay.close()

        first, second, third = asyncio.run(scenario())
        self.assertNotEqual(first, second)
        self.assertEqual(third, first)

    def test_relay_port_failure_ends_the_step_as_generator_limited(self):
        port = self.start_server()

        async def scenario():
            relay = e3.Relay("127.0.0.1", port)
            opened = 0
            real_acquire = relay.acquire

            async def acquire():
                nonlocal opened
                opened += 1
                if opened > 2:  # like a host with no sockets left while released ports rest
                    raise OSError(errno.EMFILE, "Too many open files")
                return await real_acquire()

            relay.acquire = acquire
            try:
                return await e3.run_step(shlex.split(self.client), [{"id": "a", "args": ["x"]}],
                                         {"a": "R:x"}, relay, 20, 0, 1, client_timeout=5,
                                         max_lag_ms=500, max_inflight=100)
            finally:
                await relay.close()

        res = asyncio.run(scenario())
        self.assertIn("could not open a relay port (EMFILE)", res["generator_limited"])
        self.assertEqual(res["requests_sent"], 2)
        args = e3.parse_args(["--client", "c", "--sessions", "s", "--target", "h:1", "--rates", "20",
                              "--run-id", "r", "--out", "o"])
        self.assertIn("GENERATOR_LIMITED", e3.csv_row(args, 1, "pilot", res, "t", "c")["notes"])

    def test_successful_requests_without_relay_session_are_noted(self):
        args = e3.parse_args(["--client", "c", "--sessions", "s", "--target", "h:1", "--rates", "10",
                              "--run-id", "r", "--out", "o"])
        res = {"requests_sent": 10, "requests_ok": 10, "requests_error": 0, "measured_s": 1, "offered_rps": 10,
               "generator_limited": None, "upstream_errors": {}, "success_relay_missing": 2,
               "p50_ms": 5.0, "p95_ms": 9.0, "generator_cpu_pct": None, "peak_connections": 1,
               "spawn_p95_ms": 1.0, "max_tick_late_ms": 0.0}
        self.assertIn("success_relay_missing=2", e3.csv_row(args, 1, "pilot", res, "t", "c")["notes"])

    def test_port_budget_stops_the_step_as_generator_limited(self):
        port = self.start_server()
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code, out = self.run_load(port, [{"id": "a", "args": ["x"]}],
                                      "--rates", "20", "--warmup", "0", "--duration", "3",
                                      "--port-budget", "20", "--port-hold", "60")
        self.assertEqual(code, 3)
        self.assertIn("port budget", printed.getvalue())  # warned before measuring
        row = self.rows(out)[0]
        self.assertIn("GENERATOR_LIMITED: port budget", row["notes"])
        # 60 planned; stops near 18 (90% of 20), plus a few clients still connecting on a slow host
        self.assertLess(int(row["requests_sent"]), 40)

    def test_local_port_errors_mean_the_generator_ran_out(self):
        self.assertIn("EADDRNOTAVAIL", e3.local_port_limit({"EADDRNOTAVAIL": 3, "ECONNREFUSED": 1}))
        self.assertIsNone(e3.local_port_limit({"ECONNREFUSED": 5}))
        self.assertIsNone(e3.local_port_limit({}))

    def test_connect_error_codes(self):
        self.assertEqual(e3.connect_error_code(ConnectionRefusedError()), "ECONNREFUSED")
        self.assertEqual(e3.connect_error_code(ConnectionResetError()), "ECONNRESET")
        self.assertEqual(e3.connect_error_code(asyncio.TimeoutError()), "TIMEOUT")
        self.assertEqual(e3.connect_error_code(OSError(errno.EHOSTUNREACH, "no route")), "EHOSTUNREACH")

    def test_missing_output_directory_is_created(self):
        port = self.start_server()
        out = self.dir / "runs" / "e3" / "fresh-checkout"
        code, out = self.run_load(port, [{"id": "a", "args": ["x"]}],
                                  "--rates", "10", "--warmup", "0", "--duration", "0.5", out=out)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.rows(out)), 1)
        self.assertTrue(Path(f"{out}.jsonl").is_file())

    def test_changed_output_counts_as_error(self):
        port = self.start_server(mode="counter")
        code, out = self.run_load(port, [{"id": "a", "args": ["x"]}],
                                  "--rates", "10", "--warmup", "0", "--duration", "0.5")
        self.assertEqual(code, 0)
        row = self.rows(out)[0]
        self.assertEqual(row["requests_ok"], "0")
        self.assertEqual(row["error_rate"], "1.0")

    def test_slow_generator_marks_step_limited_instead_of_bursting(self):
        port = self.start_server()
        code, out = self.run_load(port, [{"id": "slow", "args": ["--sleep=1", "z"]}],
                                  "--rates", "20", "--warmup", "0", "--duration", "2", "--max-inflight", "3")
        self.assertEqual(code, 3)
        row = self.rows(out)[0]
        self.assertIn("GENERATOR_LIMITED", row["notes"])
        self.assertLessEqual(int(row["requests_sent"]), 3)
        self.assertLess(float(row["duration_s"]), 2)

    def test_reference_failure_stops_before_measuring(self):
        code, out = self.run_load(free_port(), [{"id": "a", "args": ["x"]}],
                                  "--rates", "10", "--warmup", "0", "--duration", "0.5", "--client-timeout", "3")
        self.assertEqual(code, 2)
        self.assertFalse(Path(f"{out}.csv").exists())

    def test_sessions_file_is_validated(self):
        port = self.start_server()
        for bad in ([], [{"id": "a"}], [{"id": "a", "args": [1]}], [{"id": "a", "args": []}, {"id": "a", "args": []}]):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self.run_load(port, bad, "--rates", "10", "--duration", "0.5")


if __name__ == "__main__":
    unittest.main()
