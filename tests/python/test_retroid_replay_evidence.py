import io
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_replay_runs import summarize
from query_replay_run import evidence, print_lines
from replay_run_archive import rotate_runs

from contextlib import redirect_stdout
import os
import re


class ReplayEvidenceTest(unittest.TestCase):
    def test_rotation_and_archive_analysis(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "runs"
            root.mkdir()
            for index in range(12):
                run = root / f"run-{index:02}"
                run.mkdir()
                (run / "run-metadata.json").write_text("{}")
                (run / "present-times-ns.txt").write_text("1000000\n17000000\n49000000\n")
                os.utime(run, (1000 + index, 1000 + index))
            active = root / "run-active"
            active.mkdir()
            (active / ".in-progress").touch()
            (active / "run.log").write_text("Evidence: incomplete\n")

            with self.assertRaises(OSError):
                rotate_runs(root, base / "offline" / "archives")
            self.assertEqual(len(list(root.glob("run-*"))), 13)

            destination = base / "archives"
            destination.mkdir()
            conflict = destination / "run-01.tar.gz"
            conflict.write_text("existing archive")
            with self.assertRaises(OSError):
                rotate_runs(root, destination)
            self.assertTrue((root / "run-01").exists())
            conflict.unlink()

            expected = summarize(root / "run-01")
            archives = rotate_runs(root, destination, include_legacy=True)
            self.assertEqual([path.name for path in archives], ["run-01.tar.gz", "run-00.tar.gz"])
            self.assertEqual(len(list(root.glob("run-*"))), 11)
            self.assertTrue(active.exists())
            self.assertEqual(summarize(archives[0]), expected)
            self.assertEqual(expected["display"]["over_20_ms"], 1)
            with evidence(archives[0], "present-times-ns.txt") as source:
                output = io.StringIO()
                with redirect_stdout(output):
                    print_lines(source, re.compile("000000$"), 1)
            self.assertEqual(output.getvalue(), "1000000\n")


if __name__ == "__main__":
    unittest.main()
