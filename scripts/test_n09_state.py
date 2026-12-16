"""N09/N12: does an earlier change affect the reply to an identical final request?

Use only the six pinned public conversations. Run this file with Python 3.10+
to check the plan locally. On Linux x86-64 the test also runs the N10 server.
"""
import hashlib
import importlib.util
import operator
import platform
import socket
import unittest
from functools import reduce
from pathlib import Path

spec = importlib.util.spec_from_file_location("n09_framing", Path(__file__).with_name("n09_framing.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)
PLAN = "2a5d312dfc64b1d3d1ab8759c6d4fb4e9c640f2be6efc050f8164434a55795ef"


def replace_tail(frame, replacement):
    body = frame[:-1 - len(replacement)] + replacement
    return body + bytes([reduce(operator.xor, body)])


def state_plan():
    """Find a unique earlier request ending in the nonempty final reply payload."""
    originals = study.prepare()[2][::9]
    trials = []
    lengths = []
    used = set()
    for i, (_, req, rep, original, rule) in enumerate(originals):
        off, width, _, extra = rule
        study.require(extra == 1, "check-byte assumption does not apply")
        start = off + width
        old = rep[-1][start:-1]
        sources = [j for j, q in enumerate(req[:-1]) if old and q[start:-1].endswith(old)]
        if len(sources) != 1:
            continue
        source = sources[0]
        lengths.append(len(old))
        trials.append((0, req, rep, original, rule))
        attempt = count = 0
        while count < 8:
            attempt += 1
            study.require(attempt <= 512, "too few distinct substitutions")
            seed = f"Byte by Byte N09 state v1/{i}/{attempt}".encode()
            value = hashlib.shake_256(seed).digest(len(old))
            if value in used or any(f[start:-1].endswith(value) for f in req + rep):
                continue
            used.add(value)
            q, r = list(req), list(rep)
            q[source] = replace_tail(q[source], value)
            r[-1] = replace_tail(r[-1], value)
            count += 1
            trials.append((count, q, r, original, rule))
    return trials, lengths


def check_plan():
    trials, lengths = state_plan()
    digest = study.fingerprint(trials)
    print("State plan before TCP:", digest, flush=True)
    study.require(digest == PLAN, "state plan changed")
    study.require(len(trials) == 45 and len(set(b"".join(t[1]) for t in trials)) == 45,
                  "unexpected cohort or duplicate streams")
    for k, req, rep, original, rule in trials:
        if k == 0:
            control_q, control_r = req, rep
            study.require(b"".join(rep) == original, "control differs from capture")
        else:
            changed = [i for i, (a, b) in enumerate(zip(req, control_q, strict=True)) if a != b]
            study.require(len(changed) == 1 and req[-1] == control_q[-1], "last request changed")
            study.require(rep[:-1] == control_r[:-1] and rep[-1] != control_r[-1],
                          "expected change must be in final reply only")
            for frames, base in ((req, control_q), (rep, control_r)):
                study.require(list(map(len, frames)) == list(map(len, base)), "length change")
                study.require(study.parse([b"".join(frames)], rule, True) == frames, "bad frame")
    print("State eligible:", len(lengths), "of 6 public sessions. Variants:", len(trials) - len(lengths))
    return trials, lengths


def native_state():
    trials, lengths = check_plan()
    totals = []
    with study.server() as address:
        for i in range(len(lengths)):
            controls = predicted = unchanged = errors = 0
            distinct = set()
            for k, req, rep, original, rule in trials[9*i:9*i+9]:
                try:
                    with socket.create_connection(address, 3) as conn:
                        conn.sendall(b"".join(req))
                        conn.shutdown(socket.SHUT_WR)
                        chunks = study.read_all(conn, 7)
                    data = b"".join(chunks)
                    frames = study.parse(chunks, rule, True)
                    exact = data == b"".join(rep) and frames == rep
                    if k:
                        predicted += int(exact)
                        unchanged += int(data == original)
                    else:
                        controls += int(exact)
                    if frames and len(frames) == len(rep):
                        distinct.add(frames[-1])
                except OSError:
                    errors += 1
            totals.append((controls, predicted, unchanged, errors, len(distinct)))
    print("State controls, predicted, unchanged, socket errors, distinct final replies per group:", totals)
    print("State totals (controls, predicted, unchanged, socket errors):",
          tuple(map(sum, list(zip(*totals))[:4])))
    return totals


class StateStudy(unittest.TestCase):
    def test_identical_final_request_and_frozen_predictions(self):
        trials, lengths = check_plan()
        self.assertEqual((len(lengths), len(trials)), (5, 45))

    @unittest.skipUnless(platform.system() == "Linux" and platform.machine() == "x86_64",
                         "requires the pinned public Linux x86-64 server")
    def test_state_against_server(self):
        self.assertEqual(native_state(), [(1, 8, 0, 0, 9)] * 5)


if __name__ == "__main__":
    unittest.main()
