#!/usr/bin/env python3
"""E3 load generator: open-loop TCP session load through a timing relay.

One request = one TCP session made by one client process. At each tick of the
target rate the generator starts `CLIENT PORT ARGS...` (ARGS taken in turn
from the sessions file). PORT is a local relay port reserved for that one
request; the relay forwards to --target and times the TCP session from accept
to close, so each request's relay time and success are recorded under one
request_id. Process start time is recorded separately.

A step is marked GENERATOR_LIMITED and stopped early when the generator, not
the server, falls behind (tick lateness over --max-lag-ms, more than
--max-inflight live clients, or --port-budget nearly used up). Upstream
EADDRNOTAVAIL/EADDRINUSE also mark the step. Such rows are not a server
measurement.

--port-budget/--port-hold cover generators whose outbound connections use a
host port that stays in TIME_WAIT after close, e.g. Docker Desktop on Windows:
16384 dynamic ports held 120 s, so about 136 sessions/s at most. The tool
counts the connections it opened in the last --port-hold seconds.

Outputs: OUT.csv (docs/templates/load-summary.csv columns, one row per step and
repeat) and OUT.jsonl (one detail object per step, written as each step ends).
The sessions file is a JSON list of {"id": str, "args": [str, ...]}. Keep it
outside the repository when its arguments are private.
"""
import argparse
import asyncio
import csv
from collections import deque
import errno
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone

FIELDS = ["run_id", "condition", "repeat", "client_version", "client_origin", "load_level",
          "offered_rps", "completed_rps", "duration_s", "requests_sent", "requests_ok",
          "requests_error", "error_rate", "p50_ms", "p95_ms", "server_spec", "link",
          "started_at", "code_commit", "notes"]
LEVELS = ("low", "medium", "high", "pilot")


def percentile(values, q):
    """Nearest-rank percentile; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * q // 100))  # ceil(n*q/100), at least 1
    return ordered[int(rank) - 1]


def is_stable(sent, ok, rate, duration):
    """Team rule (2026-12-02): error rate under 1% and success throughput >= 95% of target."""
    return bool(sent) and (sent - ok) / sent < 0.01 and ok / duration >= 0.95 * rate


def cpu_sample():
    """(total, idle) jiffies of the machine the generator runs on, or None off Linux."""
    try:
        with open("/proc/stat", encoding="ascii") as stream:
            parts = [int(x) for x in stream.readline().split()[1:]]
        return sum(parts), parts[3] + parts[4]
    except OSError:
        return None


def cpu_busy(a, b):
    if not a or not b or b[0] == a[0]:
        return None
    return round(100 * (1 - (b[1] - a[1]) / (b[0] - a[0])), 1)


def git_commit():
    root = Path(__file__).resolve().parent.parent
    try:
        commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True,
                                         stderr=subprocess.DEVNULL).strip()
        dirty = subprocess.check_output(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                                        text=True, stderr=subprocess.DEVNULL).strip()
        return commit + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return ""


_CONNECT_ERRORS = {ConnectionRefusedError: "ECONNREFUSED", ConnectionResetError: "ECONNRESET",
                   ConnectionAbortedError: "ECONNABORTED"}


def connect_error_code(exc):
    """Portable name for an upstream connect failure (Windows and Linux errno values differ)."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "TIMEOUT"
    for kind, code in _CONNECT_ERRORS.items():
        if isinstance(exc, kind):
            return code
    code = errno.errorcode.get(getattr(exc, "errno", None), type(exc).__name__)
    return code.removeprefix("WSA")


def wall_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


_WALL_MINUS_MONOTONIC = time.time() - time.monotonic()


def wall_at(monotonic_t):
    """Wall-clock UTC time of a time.monotonic() reading, for the raw per-request logs."""
    return datetime.fromtimestamp(monotonic_t + _WALL_MINUS_MONOTONIC, timezone.utc).isoformat(timespec="milliseconds")


REQUEST_FIELDS = ["repeat", "load_level", "offered_rps", "request_id", "session_id", "in_window", "started_at",
                  "spawn_ms", "total_ms", "exit_code", "timeout", "success", "relay_ms", "upstream_ok",
                  "connect_error", "relay_count"]
RELAY_FIELDS = ["repeat", "load_level", "offered_rps", "request_id", "accepted_at", "in_window", "duration_ms",
                "upstream_ok", "connect_error"]


PORT_BUDGET_SHARE = 0.9  # leave room for the host's other connections
LOCAL_PORT_ERRORS = ("EADDRNOTAVAIL", "EADDRINUSE")


def local_port_limit(errors):
    """Upstream errors that mean the generator host ran out of local ports, as a GENERATOR_LIMITED reason."""
    found = {code: errors[code] for code in LOCAL_PORT_ERRORS if errors.get(code)}
    if not found:
        return None
    return "generator ran out of local ports (" + ",".join(f"{c}:{n}" for c, n in found.items()) + ")"


class Relay:
    """Forwards each accepted connection to the target and times it.

    Each client gets its own local listening port while it runs (acquire/release),
    so every relayed session carries the request_id of the client that opened it.
    A released port rests for reuse_delay seconds before another client gets it, so
    a session whose handler starts late is still tagged with the client that opened it.
    """
    reuse_delay = 1.0

    def __init__(self, host, port):
        self.target = (host, port)
        self.active = 0
        self.peak = 0
        self.sessions = []  # (accept_t, close_t, upstream_ok, request_id, connect_error)
        self.failures = []  # (accept_t, wall-clock time, error code) for upstream connect failures
        self.opened = deque()  # accept_t of every upstream attempt, for the port budget
        self.tasks = set()
        self.servers = []
        self.free_ports = deque()  # (release_t, port), oldest first
        self.owner = {}  # local port -> request_id of the client currently using it
        self.last_request_id = 0

    async def acquire(self):
        """A local relay port reserved for one client, and that client's new request_id."""
        if self.free_ports and self.free_ports[0][0] <= time.monotonic() - self.reuse_delay:
            port = self.free_ports.popleft()[1]
        else:
            server = await asyncio.start_server(self.handle, "127.0.0.1", 0, backlog=64)
            self.servers.append(server)
            port = server.sockets[0].getsockname()[1]
        self.last_request_id += 1
        self.owner[port] = self.last_request_id
        return port, self.last_request_id

    def release(self, port):
        self.free_ports.append((time.monotonic(), port))

    async def close(self, timeout=10.0):
        for server in self.servers:
            server.close()
        for server in self.servers:
            await server.wait_closed()
        await self.drain(timeout)

    def opened_within(self, seconds):
        cutoff = time.monotonic() - seconds
        while self.opened and self.opened[0] < cutoff:
            self.opened.popleft()
        return len(self.opened)

    async def handle(self, reader, writer):
        self.tasks.add(asyncio.current_task())
        accepted = time.monotonic()
        request_id = self.owner.get(writer.get_extra_info("sockname")[1])
        self.opened.append(accepted)
        self.active += 1
        self.peak = max(self.peak, self.active)
        upstream_ok, error = False, ""
        try:
            up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(*self.target), 5)
            upstream_ok = True
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
            up_writer.close()
        except (OSError, asyncio.TimeoutError) as exc:
            if not upstream_ok:
                error = connect_error_code(exc)
                self.failures.append((accepted, wall_now(), error))
        finally:
            writer.close()
            self.active -= 1
            self.sessions.append((accepted, time.monotonic(), upstream_ok, request_id, error))
            self.tasks.discard(asyncio.current_task())

    async def drain(self, timeout):
        pending = [t for t in self.tasks if not t.done()]
        if pending:
            _, still = await asyncio.wait(pending, timeout=timeout)
            for task in still:
                task.cancel()
            if still:
                await asyncio.gather(*still, return_exceptions=True)


async def _pipe(src, dst):
    try:
        while data := await src.read(65536):
            dst.write(data)
            await dst.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            if dst.can_write_eof():
                dst.write_eof()
        except OSError:
            pass


async def run_client(command, port, session, timeout):
    begin = time.monotonic()
    result = {"id": session["id"], "begin": begin, "spawn_ms": None, "total_ms": None,
              "code": None, "out": None, "timeout": False, "exc": None}
    try:
        proc = await asyncio.create_subprocess_exec(*command, str(port), *session["args"],
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
    except OSError as error:
        result["exc"] = type(error).__name__
        return result
    result["spawn_ms"] = (time.monotonic() - begin) * 1000
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        result["code"] = proc.returncode
        result["out"] = hashlib.sha256(out).hexdigest()
    except asyncio.TimeoutError:
        result["timeout"] = True
        proc.kill()
        await proc.wait()
    result["total_ms"] = (time.monotonic() - begin) * 1000
    return result


async def run_step(command, sessions, refs, relay, rate, warmup, duration, *,
                   client_timeout, max_lag_ms, max_inflight, port_budget=0, port_hold=120.0):
    interval = 1.0 / rate
    step_started_at = wall_now()
    start = time.monotonic()
    measure_from = start + warmup
    end = measure_from + duration
    tasks = []
    inflight = 0
    limited = None
    max_late = 0.0
    cpu = {}

    async def sample_cpu():
        await asyncio.sleep(max(0.0, measure_from - time.monotonic()))
        cpu["a"] = cpu_sample()

    def done(_task):
        nonlocal inflight
        inflight -= 1

    sampler = asyncio.create_task(sample_cpu())
    relay.peak = relay.active
    tick = 0
    while True:
        due = start + tick * interval
        if due >= end:
            break
        now = time.monotonic()
        await asyncio.sleep(max(0.0, due - now))  # always yields, so clients and relay keep running
        late = time.monotonic() - due
        max_late = max(max_late, late)
        if late * 1000 > max_lag_ms:
            limited = f"tick {late * 1000:.0f} ms late (limit {max_lag_ms:g} ms)"
            break
        if inflight >= max_inflight:
            limited = f"{inflight} clients still running (limit {max_inflight})"
            break
        if port_budget and (opened := relay.opened_within(port_hold)) >= port_budget * PORT_BUDGET_SHARE:
            limited = (f"port budget: {opened} connections in the last {port_hold:g} s "
                       f"(budget {port_budget}, stop at {PORT_BUDGET_SHARE:.0%})")
            break
        session = sessions[tick % len(sessions)]
        try:
            port, request_id = await relay.acquire()
        except OSError as exc:  # no new relay port while released ones rest: the generator host is out of sockets
            limited = f"could not open a relay port ({connect_error_code(exc)})"
            break
        task = asyncio.create_task(run_client(command, port, session, client_timeout))
        inflight += 1
        task.add_done_callback(done)
        task.add_done_callback(lambda _task, port=port: relay.release(port))
        tasks.append((due >= measure_from, request_id, task))
        tick += 1
    stopped = time.monotonic()
    if not sampler.done():
        sampler.cancel()
    cpu["b"] = cpu_sample()
    results = []
    for in_window, request_id, task in tasks:
        item = await task
        item["in_window"] = in_window
        item["request_id"] = request_id
        results.append(item)
    await relay.drain(client_timeout)  # relay sessions close just after their client exits

    window = [r for r in results if r["in_window"]]
    ok = [r for r in window if r["code"] == 0 and r["out"] == refs[r["id"]]]
    measured_s = max(0.0, min(stopped, end) - measure_from) if limited else duration
    in_window = [(a, b, up) for a, b, up, *_ in relay.sessions if measure_from <= a < end]
    relay_ms = [(b - a) * 1000 for a, b, up in in_window if up]
    step_ids = {r["request_id"] for r in results}
    # A request's relay latency runs from its first accepted session to its last closed one,
    # so a client that reconnects (for example after a failed attempt) is timed end to end.
    relayed = {}
    for a, b, up, request_id, error in relay.sessions:
        if request_id not in step_ids:
            continue
        first, last, any_up, first_error, count = relayed.get(request_id, (a, b, False, "", 0))
        relayed[request_id] = (min(first, a), max(last, b), any_up or up, first_error or error, count + 1)
    for r in results:
        a, b, up, error, count = relayed.get(r["request_id"], (None, None, None, "", 0))
        r["success"] = r["code"] == 0 and r["out"] == refs[r["id"]]
        r["relay_ms"] = None if a is None else (b - a) * 1000
        r["upstream_ok"], r["connect_error"], r["relay_count"] = up, error, count
    success_relay = [r["relay_ms"] for r in window if r["success"] and r["relay_ms"] is not None]
    success_relay_missing = sum(1 for r in window if r["success"] and r["relay_ms"] is None)
    spawn = [r["spawn_ms"] for r in window if r["spawn_ms"] is not None]
    failures = sorted((when, code) for a, when, code in relay.failures if measure_from <= a < end)
    per_second = {}
    for when, code in failures:
        counts = per_second.setdefault(when[:19] + "Z", {})
        counts[code] = counts.get(code, 0) + 1
    errors = {}
    for _, code in failures:
        errors[code] = errors.get(code, 0) + 1
    limited = limited or local_port_limit(errors)
    raw_requests = [{"request_id": r["request_id"], "session_id": r["id"], "in_window": int(r["in_window"]),
                     "started_at": wall_at(r["begin"]), "spawn_ms": r["spawn_ms"], "total_ms": r["total_ms"],
                     "exit_code": r["code"], "timeout": int(r["timeout"]), "success": int(r["success"]),
                     "relay_ms": r["relay_ms"], "upstream_ok": "" if r["upstream_ok"] is None else int(r["upstream_ok"]),
                     "connect_error": r["connect_error"], "relay_count": r["relay_count"]}
                    for r in results]
    raw_relay = [{"request_id": request_id, "accepted_at": wall_at(a), "in_window": int(measure_from <= a < end),
                  "duration_ms": (b - a) * 1000, "upstream_ok": int(up), "connect_error": error}
                 for a, b, up, request_id, error in relay.sessions if request_id in step_ids]
    return {
        "_raw_requests": raw_requests, "_raw_relay": raw_relay,
        "step_started_at": step_started_at, "step_ended_at": wall_now(),
        "upstream_errors": errors, "upstream_failures_per_second": per_second,
        "upstream_failure_first": failures[0][0] if failures else None,
        "upstream_failure_last": failures[-1][0] if failures else None,
        "offered_rps": rate, "duration_s": duration, "measured_s": round(measured_s, 3),
        "generator_limited": limited,
        "requests_sent": len(window), "requests_ok": len(ok), "requests_error": len(window) - len(ok),
        "timeouts": sum(r["timeout"] for r in window),
        "exit_nonzero": sum(1 for r in window if r["code"] not in (0, None)),
        "output_mismatch": sum(1 for r in window if r["code"] == 0 and r["out"] != refs[r["id"]]),
        "spawn_failed": sum(1 for r in window if r["exc"]),
        "relay_sessions": len(relay_ms), "relay_upstream_failed": len(in_window) - len(relay_ms),
        # load-summary.csv p50_ms/p95_ms: relay latency of successful requests only (empty when none succeed).
        # relay_all_*: every relay session whose upstream connect succeeded, kept for comparison.
        "p50_ms": percentile(success_relay, 50), "p95_ms": percentile(success_relay, 95),
        "relay_all_p50_ms": percentile(relay_ms, 50), "relay_all_p95_ms": percentile(relay_ms, 95),
        "process_p50_ms": percentile([r["total_ms"] for r in ok], 50),
        "process_p95_ms": percentile([r["total_ms"] for r in ok], 95),
        "success_relay_missing": success_relay_missing,
        "success_relay_p50_ms": percentile(success_relay, 50), "success_relay_p95_ms": percentile(success_relay, 95),
        "spawn_p50_ms": percentile(spawn, 50), "spawn_p95_ms": percentile(spawn, 95),
        "peak_connections": relay.peak, "generator_cpu_pct": cpu_busy(cpu.get("a"), cpu.get("b")),
        "max_tick_late_ms": round(max_late * 1000, 1),
    }


def fmt(value, digits=2):
    return "" if value is None else round(value, digits)


def csv_row(args, repeat, level, res, started_at, commit):
    sent, ok = res["requests_sent"], res["requests_ok"]
    seconds = res["measured_s"] or args.duration
    notes = [args.notes] if args.notes else []
    if res["generator_limited"]:
        notes.append(f"GENERATOR_LIMITED: {res['generator_limited']} (not a server measurement)")
    if res.get("upstream_errors"):
        codes = ",".join(f"{code}:{n}" for code, n in sorted(res["upstream_errors"].items()))
        notes.append(f"upstream_errors={codes} first={res['upstream_failure_first']} "
                     f"last={res['upstream_failure_last']}")
    if res.get("success_relay_missing"):
        notes.append(f"success_relay_missing={res['success_relay_missing']} (successful requests with no relay "
                     "session, left out of p50/p95)")
    notes.append(f"generator_cpu={res['generator_cpu_pct']}% peak_conn={res['peak_connections']} "
                 f"spawn_p95={fmt(res['spawn_p95_ms'], 1)}ms max_tick_late={res['max_tick_late_ms']}ms")
    return {"run_id": args.run_id, "condition": args.condition, "repeat": repeat,
            "client_version": args.client_version, "client_origin": args.client_origin, "load_level": level,
            "offered_rps": f"{res['offered_rps']:g}", "completed_rps": round(ok / seconds, 2) if seconds else "",
            "duration_s": f"{res['measured_s']:g}", "requests_sent": sent, "requests_ok": ok,
            "requests_error": res["requests_error"], "error_rate": round((sent - ok) / sent, 4) if sent else "",
            "p50_ms": fmt(res["p50_ms"]), "p95_ms": fmt(res["p95_ms"]), "server_spec": args.server_spec,
            "link": args.link, "started_at": started_at, "code_commit": commit, "notes": "; ".join(notes)}


def load_sessions(path):
    sessions = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(sessions, list) or not sessions:
        raise SystemExit("sessions file must be a non-empty JSON list")
    seen = set()
    for item in sessions:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or item["id"] in seen
                or not isinstance(item.get("args"), list) or not all(isinstance(a, str) for a in item["args"])):
            raise SystemExit('each session needs a unique "id" and "args" (list of strings)')
        seen.add(item["id"])
    return sessions


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--client", required=True, help='client command, e.g. "/path/n10-client"; run as CLIENT PORT ARGS...')
    ap.add_argument("--sessions", required=True, help='JSON list of {"id", "args"}')
    ap.add_argument("--target", required=True, help="server HOST:PORT the relay forwards to")
    ap.add_argument("--rates", required=True, help="comma-separated sessions/s, e.g. 10,50,100")
    ap.add_argument("--levels", default="", help="comma-separated low/medium/high per rate; omit for pilot")
    ap.add_argument("--warmup", type=float, default=10.0)
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--rest", type=float, default=20.0, help="seconds between steps")
    ap.add_argument("--client-timeout", type=float, default=10.0)
    ap.add_argument("--max-lag-ms", type=float, default=500.0)
    ap.add_argument("--max-inflight", type=int, default=1000)
    ap.add_argument("--port-budget", type=int, default=0,
                    help="host ports for outbound connections; 0 = off. Docker Desktop on Windows: 16384 "
                         "(netsh int ipv4 show dynamicport tcp)")
    ap.add_argument("--port-hold", type=float, default=120.0,
                    help="seconds a closed connection keeps its port (Windows TIME_WAIT: 120)")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--condition", default="original")
    ap.add_argument("--client-version", default="original")
    ap.add_argument("--client-origin", default="original")
    ap.add_argument("--server-spec", default="")
    ap.add_argument("--link", default="")
    ap.add_argument("--code-commit", default=None, help="override; default is this checkout's git HEAD")
    ap.add_argument("--notes", default="")
    ap.add_argument("--out", required=True, help="output prefix; OUT.csv and OUT.jsonl must not exist")
    args = ap.parse_args(argv)
    args.rate_list = [float(x) for x in args.rates.split(",")]
    if any(r <= 0 for r in args.rate_list):
        ap.error("rates must be positive")
    args.level_list = args.levels.split(",") if args.levels else ["pilot"] * len(args.rate_list)
    if len(args.level_list) != len(args.rate_list) or any(lv not in LEVELS for lv in args.level_list):
        ap.error("--levels needs one of low/medium/high per rate")
    if args.duration <= 0 or args.warmup < 0 or args.repeats < 1 or args.max_inflight < 1:
        ap.error("duration > 0, warmup >= 0, repeats >= 1, max-inflight >= 1")
    if args.port_budget < 0 or args.port_hold <= 0:
        ap.error("port-budget >= 0, port-hold > 0")
    host, _, port = args.target.rpartition(":")
    if not host or not port.isdigit():
        ap.error("--target must be HOST:PORT")
    args.target_host, args.target_port = host, int(port)
    return args


async def run(args):
    command = shlex.split(args.client)
    sessions = load_sessions(args.sessions)
    commit = git_commit() if args.code_commit is None else args.code_commit
    relay = Relay(args.target_host, args.target_port)
    status = 0
    try:
        refs = {}
        for session in sessions:  # reference output: one sequential run per session
            before = len(relay.sessions)
            port, _ = await relay.acquire()
            result = await run_client(command, port, session, args.client_timeout)
            relay.release(port)
            await relay.drain(args.client_timeout)
            relayed = relay.sessions[before:]
            if result["code"] != 0 or not relayed or not all(up for _, _, up, *_ in relayed):
                print(f"reference run failed for {session['id']}: code={result['code']} "
                      f"timeout={result['timeout']} error={result['exc']} "
                      f"relay_sessions={len(relayed)} upstream_ok={all(up for _, _, up, *_ in relayed)}",
                      file=sys.stderr)
                return 2
            refs[session["id"]] = result["out"]
        print(f"reference ok: {len(refs)} sessions", flush=True)
        if args.port_budget:
            usable = args.port_budget * PORT_BUDGET_SHARE
            for rate in sorted(set(args.rate_list)):
                if rate * min(args.port_hold, args.warmup + args.duration) >= usable:
                    print(f"warning: {rate:g}/s uses about {usable / rate:.0f} s of the port budget "
                          f"({args.port_budget} ports held {args.port_hold:g} s); that step will stop as "
                          f"GENERATOR_LIMITED. Sustainable: about {usable / args.port_hold:.0f}/s", flush=True)
        started_at = datetime.now(timezone.utc).isoformat()
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)  # runs/ is git-ignored, so a fresh clone lacks it
        with open(f"{args.out}.csv", "x", newline="", encoding="utf-8") as table, \
                open(f"{args.out}.jsonl", "x", encoding="utf-8") as detail, \
                open(f"{args.out}.requests.csv", "x", newline="", encoding="utf-8") as request_log, \
                open(f"{args.out}.relay.csv", "x", newline="", encoding="utf-8") as relay_log:
            writer = csv.DictWriter(table, fieldnames=FIELDS)
            writer.writeheader()
            request_writer = csv.DictWriter(request_log, fieldnames=REQUEST_FIELDS)
            request_writer.writeheader()
            relay_writer = csv.DictWriter(relay_log, fieldnames=RELAY_FIELDS)
            relay_writer.writeheader()
            for repeat in range(1, args.repeats + 1):
                for index, (rate, level) in enumerate(zip(args.rate_list, args.level_list)):
                    res = await run_step(command, sessions, refs, relay, rate,
                                         args.warmup, args.duration, client_timeout=args.client_timeout,
                                         max_lag_ms=args.max_lag_ms, max_inflight=args.max_inflight,
                                         port_budget=args.port_budget, port_hold=args.port_hold)
                    step = {"repeat": repeat, "load_level": level, "offered_rps": f"{rate:g}"}
                    request_writer.writerows({**step, **row} for row in res.pop("_raw_requests"))
                    relay_writer.writerows({**step, **row} for row in res.pop("_raw_relay"))
                    request_log.flush()
                    relay_log.flush()
                    writer.writerow(csv_row(args, repeat, level, res, started_at, commit))
                    table.flush()
                    detail.write(json.dumps({"repeat": repeat, "load_level": level, **res}) + "\n")
                    detail.flush()
                    verdict = ("INVALID (generator limited)" if res["generator_limited"] else
                               "STABLE" if is_stable(res["requests_sent"], res["requests_ok"], rate, args.duration)
                               else "UNSTABLE")
                    print(f"repeat {repeat} {level} {rate:g}/s sent={res['requests_sent']} ok={res['requests_ok']} "
                          f"error={res['requests_error']} p50={fmt(res['p50_ms'])} p95={fmt(res['p95_ms'])} "
                          f"cpu={res['generator_cpu_pct']}% peak_conn={res['peak_connections']} "
                          f"spawn_p95={fmt(res['spawn_p95_ms'], 1)} late_max={res['max_tick_late_ms']}ms {verdict}",
                          flush=True)
                    if res["generator_limited"]:
                        status = 3
                    last = repeat == args.repeats and index == len(args.rate_list) - 1
                    await relay.drain(args.client_timeout)
                    if not last:
                        await asyncio.sleep(args.rest)
    finally:
        await relay.close(args.client_timeout)
    return status


def main(argv=None):
    return asyncio.run(run(parse_args(sys.argv[1:] if argv is None else argv)))


if __name__ == "__main__":
    sys.exit(main())
