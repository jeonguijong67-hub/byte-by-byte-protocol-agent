#!/usr/bin/env python3
"""Measure original-client sessions against a private capture record on loopback."""

import argparse
import hashlib
import json
import math
import platform
import socket
import statistics
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path


PORT = 19010
TIMEOUT = 5
WORKERS = 16
SECONDS = 5
RATES = (10, 50, 100)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listening():
    with socket.socket() as probe:
        probe.settimeout(0.2)
        return probe.connect_ex(("127.0.0.1", PORT)) == 0


def run_session(client, case):
    args, expected = case
    started = time.perf_counter()
    try:
        result = subprocess.run(
            [client, str(PORT), *args], capture_output=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired:
        return "timeout", None
    if result.returncode != 0:
        return "client_error", None
    if result.stdout.splitlines() != expected:
        return "output_mismatch", None
    return "pass", (time.perf_counter() - started) * 1000


def measure(client, cases, rate, repeat):
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.perf_counter()
    attempts = rate * SECONDS
    results = Counter()
    futures = []
    pending = set()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for index in range(attempts):
            time.sleep(max(0, started + index / rate - time.perf_counter()))
            pending = {future for future in pending if not future.done()}
            if len(pending) == WORKERS:
                results["capacity_drop"] += 1
                continue
            future = pool.submit(run_session, client, cases[index % len(cases)])
            pending.add(future)
            futures.append(future)
        time.sleep(max(0, started + SECONDS - time.perf_counter()))

    elapsed = time.perf_counter() - started
    latencies = []
    for future in futures:
        status, latency = future.result()
        results[status] += 1
        if status == "pass":
            latencies.append(latency)
    assert sum(results.values()) == attempts
    assert results["pass"] == len(latencies)
    latencies.sort()
    return {
        "repeat": repeat,
        "started_at": started_at,
        "target_sessions_per_s": rate,
        "elapsed_s": round(elapsed, 6),
        "scheduled": attempts,
        "started": len(futures),
        "status_counts": dict(results),
        "completed_sessions_per_s": round(results["pass"] / elapsed, 4),
        "error_rate": (attempts - results["pass"]) / attempts,
        "p50_ms": round(statistics.median(latencies), 4) if latencies else None,
        "p95_ms": round(latencies[math.ceil(0.95 * len(latencies)) - 1], 4) if latencies else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("client", type=Path)
    parser.add_argument("capture_record", type=Path)
    args = parser.parse_args()

    record = json.loads(args.capture_record.read_text(encoding="utf-8"))
    inputs = {"server": sha256(args.server), "client": sha256(args.client)}
    if any(digest != record["inputs"][name]["sha256"] for name, digest in inputs.items()):
        parser.error("The server or client hash differs from the capture record")
    reference = record["sessions"]
    if not reference or any(case["args"][:1] != [str(record["port"])] for case in reference):
        parser.error("The capture record must place its original port first in each session")
    cases = [(case["args"][1:], case["expected"]) for case in reference]
    client = args.client.resolve()

    if listening():
        parser.error("The loopback port is already in use")
    server = subprocess.Popen(
        [args.server.resolve(), str(PORT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + TIMEOUT
        while not listening():
            if server.poll() is not None or time.monotonic() >= deadline:
                parser.exit(1, "The server did not become ready\n")
            time.sleep(0.02)
        normal = Counter(run_session(client, case)[0] for case in cases)
        load = []
        if normal["pass"] == len(cases):
            for repeat in range(1, 4):
                for rate in RATES:
                    load.append(measure(client, cases, rate, repeat))
        server_alive = server.poll() is None
    finally:
        server.terminate()
        try:
            server.wait(timeout=2)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()

    port_closed = not listening()
    print(json.dumps({
        "environment": {"architecture": platform.machine(), "python": platform.python_version()},
        "inputs_sha256": inputs,
        "port": PORT,
        "session_timeout_s": TIMEOUT,
        "load_duration_s": SECONDS,
        "max_concurrent_clients": WORKERS,
        "normal": dict(normal),
        "load": load,
        "server_alive_after_measurements": server_alive,
        "port_closed_after_shutdown": port_closed,
    }, indent=2))
    return 0 if len(load) == 9 and server_alive and port_closed else 1


if __name__ == "__main__":
    raise SystemExit(main())
