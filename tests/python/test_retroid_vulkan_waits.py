from io import StringIO
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_vulkan_waits import open_run, summarize


class VulkanWaitAnalysisTest(unittest.TestCase):
    def test_only_spans_on_display_timeline_are_counted(self):
        trace = StringIO(
            "vk_wait op=acquire begin_ns=1000000 end_ns=50000000 result=0\n"
            "vk_wait op=acquire begin_ns=115000000 end_ns=125000000 result=0\n"
            "vk_wait op=submit_graphics begin_ns=145000000 end_ns=150000000 result=-4\n"
        )
        stamps = StringIO("100000000\n116000000\n149000000\n165000000\n")
        report = summarize(trace, stamps, 20.0)
        self.assertEqual(report["trace_rows_parsed"], 3)
        self.assertEqual(report["long_display_gaps"], 1)
        self.assertEqual(report["operations"]["acquire"]["spans"], 1)
        self.assertEqual(report["operations"]["acquire"]["overlapping_long_gaps"], 1)
        self.assertEqual(report["operations"]["acquire"]["overlapping_regular_gaps"], 1)
        self.assertEqual(report["operations"]["submit_graphics"]["max_ms"], 5.0)
        self.assertEqual(report["operations"]["submit_graphics"]["nonzero_results"], 1)


    def test_archived_run_matches_local_run(self):
        with TemporaryDirectory() as directory:
            run = Path(directory) / "run-fixture"
            run.mkdir()
            (run / "present-times-ns.txt").write_text("# surface\n10000000\n26000000\n")
            (run / "vulkan-waits.log").write_text(
                "vk_wait op=present begin_ns=12000000 end_ns=14000000 result=0\n"
            )
            archive = run.with_suffix(".tar.gz")
            with tarfile.open(archive, "w:gz") as bundle:
                bundle.add(run, arcname=run.name)
            with open_run(run) as (trace, timestamps):
                local = summarize(trace, timestamps, 20.0)
            with open_run(archive) as (trace, timestamps):
                self.assertEqual(summarize(trace, timestamps, 20.0), local)


if __name__ == "__main__":
    unittest.main()
