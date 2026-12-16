"""Public N09 regression tests. No API keys, model calls or hidden data."""
import importlib.util
import platform
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("n09_framing", Path(__file__).with_name("n09_framing.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)
PLAN = "c2624c7cd3ea204d79bb3d845fd0035f6009c547f2c866ac074fc459b6b0a2ed"


class FramingStudy(unittest.TestCase):
    def test_ambiguous_fit_and_frozen_plan(self):
        streams, refs, trials, folds = study.prepare()
        self.assertEqual(folds, [(3, 3)] * 6)
        self.assertEqual(study.fingerprint(trials), PLAN)
        self.assertEqual(len(trials), 54)
        for mask, q, r, original, rule in trials:
            self.assertEqual(study.parse([b"".join(q)], rule, True), q)
            self.assertEqual(study.parse([b"".join(r)], rule, True), r)
            self.assertEqual(bool(mask), original != b"".join(r))

    def test_no_match_or_ambiguity_is_not_a_guess(self):
        with self.assertRaises(ValueError):
            study.fit([b"\xff", b"\xff"])
        with self.assertRaises(ValueError):
            study.fit([b"\0" * 12, b"\0" * 12])

    def test_chunk_boundaries_and_partial_frames(self):
        self.assertEqual(study.offline(), [44, 614, 16888, 582])

    def test_loopback_reader(self):
        # recv() may split writes differently between hosts.
        for _, exact, total in study.loopback():
            self.assertEqual((exact, total), (12, 12))

    @unittest.skipUnless(platform.system() == "Linux" and platform.machine() == "x86_64",
                         "requires the pinned public Linux x86-64 server")
    def test_native_echo_prediction(self):
        self.assertEqual(study.fingerprint(study.prepare()[2]), PLAN)
        self.assertEqual(study.native(), [(6, 48, 0, 0)] * 3)


if __name__ == "__main__":
    unittest.main()
