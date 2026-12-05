"""Checks that live composed-frame comparisons require complete evidence."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))
from compare_bspec_simulation import read_gs_frames


class CompareBSpecSimulationTests(unittest.TestCase):
    def test_frame_hash_requires_every_requested_ordinal_once(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "game.log"
            one = f"gs_live_frame frame=40 size=640x448 sha256={'a' * 64}\n"
            two = f"gs_live_frame frame=41 size=640x448 sha256={'b' * 64}\n"
            path.write_text(one + two)
            self.assertEqual(read_gs_frames(path, 40, 41), {
                40: ("640x448", "a" * 64),
                41: ("640x448", "b" * 64),
            })
            path.write_text(one + "gs_live_frame frame=41 snapshot_failed\n")
            with self.assertRaisesRegex(ValueError, "missing GS frame 41"):
                read_gs_frames(path, 40, 41)
            path.write_text(one + two + two)
            with self.assertRaisesRegex(ValueError, "duplicate GS frame 41"):
                read_gs_frames(path, 40, 41)
