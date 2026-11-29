from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_gpu_passes import summarize


class GPUPassTimingTest(unittest.TestCase):
    def test_joins_passes_by_frame_and_submission(self):
        log = [
            "gpu_pass frame=4 submit=10 scene_ns=10000000 copy_ns=1000000 merge_ns=0 "
            "deinterlace_ns=0 present_ns=0 unclassified_ns=1000000 markers=4 copy_skipped=1 capped=1",
            "gpu_pass frame=4 submit=11 scene_ns=2000000 copy_ns=1000000 merge_ns=500000 "
            "deinterlace_ns=500000 present_ns=2000000 unclassified_ns=0 markers=6 copy_skipped=0 capped=0",
        ]
        frames = [
            {"frame": "4", "first_submit": "10", "last_submit": "11", "gpu_submission_sum_ms": "18.000"},
            {"frame": "5", "first_submit": "12", "last_submit": "12", "gpu_submission_sum_ms": "2.000"},
        ]
        summary, rows = summarize(log, frames)
        self.assertEqual(summary["complete_pass_frames"], 1)
        self.assertEqual(summary["missing_pass_frames"], 1)
        self.assertEqual(summary["capped_frames"], 1)
        self.assertEqual(summary["frames_with_untimed_copies"], 1)
        self.assertEqual(rows[0]["scene_ms"], 12)
        self.assertEqual(rows[0]["copy_ms"], 2)
        self.assertEqual(summary["cohorts"]["over_60_hz_gpu_budget"]["stages"]["present"]["mean_ms"], 2)

    def test_rejects_wrong_total_instead_of_ranking_it(self):
        log = [
            "gpu_pass frame=8 submit=20 scene_ns=1000000 copy_ns=0 merge_ns=0 "
            "deinterlace_ns=0 present_ns=0 unclassified_ns=0 markers=0 copy_skipped=0 capped=0",
        ]
        rows = [{"frame": "8", "first_submit": "20", "last_submit": "20", "gpu_submission_sum_ms": "2.000"}]
        summary, measured = summarize(log, rows)
        self.assertFalse(measured)
        self.assertEqual(summary["timestamp_total_mismatch_frames"], 1)


if __name__ == "__main__":
    unittest.main()
