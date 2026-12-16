"""N09/N12 follow-up on the pinned public N10 capture. Python 3.10+, stdlib.

Fit frame lengths on five conversations and score the sixth. Never use a
reference specification, hidden inputs or an LLM. This is a retrospective
diagnostic, not another E1/E2 run. Only aggregate counts are printed.
"""
import argparse
import hashlib
import itertools
import operator
import platform
import runpy
import socket
import struct
import subprocess
import tempfile
import time
from contextlib import contextmanager
from functools import reduce
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
N10 = ROOT / "experiment" / "n10"
CAPTURE = "c4e826ac40d7ca8f320000104de288710b77ca84eeca0824e7b8b434637b41b1"
IMAGE = "3bb7aaeefdc786b543c3a13d8af14096a1cde128debbe3372ec4b7e00a1859a6"
LOOPBACK = "127.0.0.1"


def require(ok, what):
    if not ok:
        raise ValueError(what)


def public_data():
    raw = (N10 / "sessions.pcap").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == CAPTURE, "unexpected capture")
    extract = runpy.run_path(str(ROOT / "scripts/pcap-tcp-streams.py"))["extract"]
    sessions = extract(raw)["sessions"]
    streams = []
    ports = {}
    for i, session in enumerate(sessions):
        pair = []
        for d, key in enumerate(("client_to_server", "server_to_client")):
            rec = session[key]
            require(not (rec["has_gaps"] or rec["retransmitted_bytes"] or
                         rec["conflicting_overlap_bytes"]), "ambiguous capture")
            pair.append(bytes.fromhex(rec["payload_hex"]))
            ports[session[("client", "server")[d]][1], session[("server", "client")[d]][1]] = i, d
        streams.append(tuple(pair))

    # Scoring reference only. The alternating capture has one turn per message.
    # Cross-check time-ordered turns against sequence-number reassembly.
    order = "<" if raw[0] in (0xd4, 0x4d) else ">"
    skip = {1: 14, 101: 0, 113: 16, 0: 4}[struct.unpack_from(order + "I", raw, 20)[0]]
    turns = [[] for _ in sessions]
    pos = 24
    while pos < len(raw):
        size = struct.unpack_from(order + "I", raw, pos + 8)[0]
        ip = raw[pos + 16 + skip:pos + 16 + size]
        pos += 16 + size
        if len(ip) < 20 or ip[9] != 6:
            continue
        tcp = ip[(ip[0] & 15) * 4:int.from_bytes(ip[2:4], "big")]
        data = tcp[(tcp[12] >> 4) * 4:]
        if not data:
            continue
        i, d = ports[struct.unpack_from("!HH", tcp)]
        t = turns[i]
        if t and t[-1][0] == d:
            t[-1][1] += data
        else:
            t.append([d, data])
    refs = []
    for pair, t in zip(streams, turns):
        require([d for d, _ in t] == [0, 1] * (len(t) // 2), "not alternating")
        ref = tuple([b for j, b in t if j == d] for d in (0, 1))
        require(tuple(map(b"".join, ref)) == pair, "turns disagree with reassembly")
        refs.append(ref)
    return streams, refs


def hypotheses():
    for off, width, order, extra in itertools.product(
            range(13), (1, 2, 4), ("little", "big"), range(4)):
        if width != 1 or order == "little":
            yield off, width, order, extra


def parse(chunks, rule, check=False):
    """Return None on truncated input or failed parity. Do not use read boundaries."""
    off, width, order, extra = rule
    buf = bytearray()
    frames = []
    for chunk in chunks:
        buf.extend(chunk)
        while len(buf) >= off + width:
            size = off + width + int.from_bytes(buf[off:off + width], order) + extra
            if len(buf) < size:
                break
            frame = bytes(buf[:size])
            if check and reduce(operator.xor, frame):
                return None
            frames.append(frame)
            del buf[:size]
    return None if buf or not frames else frames


def fit(training):
    # Multiple ways to consume every byte may exist. The extra assumption
    # (one check byte with zero whole-frame XOR) was chosen after seeing N10.
    clean = [h for h in hypotheses() if all(parse([s], h) for s in training)]
    selected = [h for h in clean if h[3] == 1 and
                all(parse([s], h, True) for s in training)]
    require(len(selected) == 1, "no unique fit under explicit check-byte assumption")
    rule = selected[0]
    alternating = [list(zip(*(parse([s], rule, True) for s in training[i:i + 2]), strict=True))
                   for i in range(0, len(training), 2)]
    pairs = list(itertools.chain.from_iterable(alternating))
    # Identify a varying byte copied from request to reply using training data only.
    common = min(min(len(a), len(b)) for a, b in pairs) - 1
    echo = [k for k in range(common) if all(a[k] == b[k] for a, b in pairs)
            and len({a[k] for a, b in pairs}) > 1]
    require(len(echo) == 1, "no unique varying echo position")
    return clean, rule, echo[0]


def change(frame, index, delta):
    out = bytearray(frame)
    out[index] ^= delta
    out[-1] = reduce(operator.xor, out[:-1])
    return bytes(out)


def prepare():
    streams, refs = public_data()
    trials = []
    folds = []
    for i, (held, ref) in enumerate(zip(streams, refs)):
        train = [s for j, pair in enumerate(streams) if j != i for s in pair]
        clean, rule, echo = fit(train)
        exact = sum(all(parse([s], h) == gold for s, gold in zip(held, ref)) for h in clean)
        folds.append((len(clean), exact))
        got = [parse([s], rule, True) for s in held]
        require(tuple(got) == ref, "held session boundaries disagree")
        queries, replies = got
        # The held response provides the baseline for an explicit metamorphic
        # prediction. No new response is observed before the whole plan is fixed.
        for mask in (0, 1, 2, 4, 8, 16, 32, 64, 128):
            q = [change(b, echo, mask) for b in queries]
            r = [change(b, echo, mask) for b in replies]
            trials.append((mask, q, r, held[1], rule))
    require(len({b"".join(t[1]) for t in trials}) == len(trials), "duplicate request plan")
    return streams, refs, trials, folds


def fingerprint(trials):
    h = hashlib.sha256()
    for _, q, r, _, _ in trials:
        for group in (q, r):
            h.update(len(group).to_bytes(4, "big"))
            for part in group:
                h.update(len(part).to_bytes(4, "big"))
                h.update(part)
    return h.hexdigest()


def offline():
    streams, refs, trials, folds = prepare()
    print("Training candidates / also exact on omitted session:", folds)
    print("Hypotheses per fold:", len(list(hypotheses())), "plan SHA-256:", fingerprint(trials))
    counts = [0, 0, 0, 0]
    for (mask, q, r, original, rule), pair, ref in zip(trials[::9], streams, refs, strict=True):
        for raw, gold in zip(pair, ref):
            counts[0] += len(gold)
            for i in range(1, len(raw)):
                require(parse((raw[:i], raw[i:]), rule, True) == gold, "one cut")
                counts[1] += 1
                for j in range(i + 1, len(raw)):
                    require(parse((raw[:i], raw[i:j], raw[j:]), rule, True) == gold, "two cuts")
                    counts[2] += 1
            for frame in gold:
                for i in range(1, len(frame)):
                    require(parse([frame[:i]], rule, True) is None, "accepted incomplete frame")
                    counts[3] += 1
    print("Frames / single cuts / double cuts / rejected partial frames:", counts)
    return counts


def read_all(conn, cap):
    data = []
    total = 0
    while True:
        block = conn.recv(cap)
        if not block:
            return data
        total += len(block)
        require(total <= 65536, "unexpected stream size")
        data.append(block)


def loopback():
    streams, refs, trials, _ = prepare()
    results = []
    for cap in (1, 7, 4096):
        naive = exact = n = 0
        with socket.socket() as listener:
            listener.bind((LOOPBACK, 0))
            listener.listen(1)
            listener.settimeout(3)
            for trial, pair, ref in zip(trials[::9], streams, refs, strict=True):
                for raw, gold in zip(pair, ref):
                    with socket.create_connection(listener.getsockname(), 3) as client:
                        peer, _ = listener.accept()
                        with peer:
                            peer.settimeout(3)
                            client.sendall(raw)
                            client.shutdown(socket.SHUT_WR)
                            chunks = read_all(peer, cap)
                    require(b"".join(chunks) == raw, "TCP byte mismatch")
                    naive += int(chunks == gold)
                    exact += int(parse(chunks, trial[-1], True) == gold)
                    n += 1
        print(f"Loopback recv({cap}): one read per frame {naive}/{n}, inferred {exact}/{n}")
        results.append((naive, exact, n))
    return results


@contextmanager
def server():
    require(platform.system() == "Linux" and platform.machine() == "x86_64", "Linux x86-64 only")
    image = (N10 / "n10-server").read_bytes()
    require(hashlib.sha256(image).hexdigest() == IMAGE, "unexpected public server")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder).resolve() / "n10-server"
        path.write_bytes(image)
        path.chmod(0o700)
        with socket.socket() as s:
            s.bind((LOOPBACK, 0))
            addr = s.getsockname()
        with subprocess.Popen([str(path), str(addr[1])], cwd=folder, env={"LANG": "C"},
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                for _ in range(100):
                    require(proc.poll() is None, "server stopped")
                    try:
                        with socket.create_connection(addr, 0.2):
                            break
                    except OSError:
                        time.sleep(0.02)
                else:
                    raise RuntimeError("server did not start")
                yield addr
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()


def native():
    trials = prepare()[2]
    print("Plan before TCP:", fingerprint(trials), flush=True)
    totals = []
    with server() as address:
        for mode in ("joined", "per-frame", "one-byte"):
            replay = changed = unchanged = errors = 0
            for mask, req, expected, original, rule in trials:
                stream = b"".join(req)
                writes = ([stream] if mode == "joined" else req if mode == "per-frame"
                          else [bytes([b]) for b in stream])
                try:
                    with socket.create_connection(address, 3) as conn:
                        for data in writes:
                            conn.sendall(data)
                        conn.shutdown(socket.SHUT_WR)
                        chunks = read_all(conn, 7)
                    actual = b"".join(chunks)
                    ok = actual == b"".join(expected) and parse(chunks, rule, True) == expected
                    if mask:
                        changed += int(ok)
                        unchanged += int(actual == original)
                    else:
                        replay += int(ok)
                except OSError:
                    errors += 1
            print(f"Native {mode}: replay {replay}/6, predicted {changed}/48, "
                  f"unchanged baseline {unchanged}/48, socket errors {errors}", flush=True)
            totals.append((replay, changed, unchanged, errors))
    return totals


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--loopback", action="store_true", help="replay to a local stream reader")
    ap.add_argument("--native", action="store_true", help="run the pinned N10 server on Linux x86-64")
    args = ap.parse_args()
    print("Python", platform.python_version(), platform.system(), platform.machine())
    offline()
    if args.loopback:
        require(all(a == n for _, a, n in loopback()), "stream reader mismatch")
    if args.native:
        require(native() == [(6, 48, 0, 0)] * 3, "native results differ from expectations")
