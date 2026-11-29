from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_gpu_frames import analyze


class GPUFrameTimingTest(unittest.TestCase):
    def test_groups_complete_submissions_with_monotonic_handoffs(self):
        lines = [
            "gpu_present frame=1 submit=10 begin_ns=1000000 end_ns=15000000 result=0",
            "gpu_present frame=2 submit=12 begin_ns=30000000 end_ns=44000000 result=0",
            "gpu_present frame=3 submit=14 begin_ns=50000000 end_ns=59000000 result=0",
            "gpu_submit frame=2 submit=12 gpu_ns=4000000.0 ends_frame=1 init=0",
            "gpu_submit frame=2 submit=11 gpu_ns=2000000.0 ends_frame=0 init=1",
            "gpu_submit frame=3 submit=14 gpu_ns=2000000.0 ends_frame=1 init=0",
        ]
        handoffs = [
            {"present_start_ns": 1001000, "enqueue_ns": 12000000, "handoff_ns": 13000000},
            {"present_start_ns": 30001000, "enqueue_ns": 40000000, "handoff_ns": 42000000},
            {"present_start_ns": 50001000, "enqueue_ns": 56000000, "handoff_ns": 57000000},
        ]
        summary, rows = analyze(lines, handoffs)
        self.assertEqual(summary["coverage"]["matched_handoffs"], 2)
        self.assertEqual(summary["coverage"]["complete_gpu_frames"], 1)
        self.assertEqual(summary["coverage"]["multiple_submits"], 1)
        self.assertEqual(summary["coverage"]["dedicated_upload_excluded"], 1)
        self.assertEqual(summary["cohorts"]["long_handoff"]["gpu_under_8_ms_in_those_stalls"], 1)
        self.assertEqual(rows[0]["gpu_submission_sum_ms"], 6.0)
        self.assertEqual(rows[0]["previous_handoff_gap_ms"], 29.0)


if __name__ == "__main__":
    unittest.main()
