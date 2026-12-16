"""Public E2 controls. Run with Python 3.10+ and Node 22+ on PATH."""
import csv
import importlib.util
import io
import os
import platform
import socket
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("n09_framing", HERE / "n09_framing.py")
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def controls():
    run = subprocess.run(["node", str(HERE / "n09_e2_controls.mjs")],
                         env=dict(os.environ, PYTHON=sys.executable),
                         capture_output=True, text=True, check=True, timeout=30)
    print(run.stdout, end="")
    rows = list(csv.DictReader(io.StringIO(run.stdout)))
    assert len(rows) == 5
    return {row["variant"]: row for row in rows}


class ReconstructionStudy(unittest.TestCase):
    def test_stream_identity_is_not_framing(self):
        rows = controls()
        self.assertEqual(rows["byte_copy"]["stream_exact"], "6")
        self.assertEqual(rows["byte_copy"]["frames_exact"], "0")
        self.assertEqual(rows["xor"]["first_exact"], "6")
        self.assertEqual(rows["xor"]["session_exact"], "0")
        self.assertEqual(rows["vary_xor"]["frames_exact"], "22")

    @unittest.skipUnless(platform.system() == "Linux" and platform.machine() == "x86_64",
                         "requires the pinned public Linux x86-64 server")
    def test_equivalent_streams(self):
        # Node verified that these two outputs equal the full input byte for
        # byte. Send the same bytes grouped either as single bytes or as frames.
        rows = controls()
        streams, refs = study.public_data()
        with study.server() as address:
            for variant in ("byte_copy", "vary_xor"):
                self.assertEqual(rows[variant]["stream_exact"], "6")
                correct = 0
                for (request, reply), (frames, _) in zip(streams, refs, strict=True):
                    parts = [bytes([v]) for v in request] if variant == "byte_copy" else frames
                    self.assertEqual(b"".join(parts), request)
                    with socket.create_connection(address, 3) as client:
                        for part in parts:
                            client.sendall(part)
                        client.shutdown(socket.SHUT_WR)
                        output = b"".join(study.read_all(client, 7))
                    correct += int(output == reply)
                print("Equivalent stream replay", variant, correct, "of", len(streams))
                self.assertEqual(correct, 6)


if __name__ == "__main__":
    unittest.main()
