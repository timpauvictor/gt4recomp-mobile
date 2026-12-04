from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_gpu_scene import analyze


class GPUSceneTimingTest(unittest.TestCase):
    def test_uses_operation_counts_and_excludes_budget_drops_from_estimates(self):
        log = [
            "gpu_scene frame=1 submit=10 ordinary_ns=40000 feedback_ns=85000 target_ns=0 "
            "ordinary_seen=128 ordinary_sampled=1 feedback_seen=64 feedback_sampled=1 "
            "target_seen=5 target_sampled=0 marker_missed=0",
            "gpu_scene frame=2 submit=11 ordinary_ns=20000 feedback_ns=0 target_ns=0 "
            "ordinary_seen=128 ordinary_sampled=1 feedback_seen=0 feedback_sampled=0 "
            "target_seen=0 target_sampled=0 marker_missed=1",
        ]
        frames = [
            {"frame": "1", "first_submit": "10", "last_submit": "10",
             "scene_ms": "16", "gpu_cohort": "over_60_hz_gpu_budget"},
            {"frame": "2", "first_submit": "11", "last_submit": "11",
             "scene_ms": "19", "gpu_cohort": "over_60_hz_gpu_budget"},
        ]
        report, rows = analyze(log, frames)
        self.assertEqual(report["frames_with_marker_misses"], 1)
        self.assertEqual(len(rows), 2)
        cohort = report["cohorts"]["over_60_hz_gpu_budget"]
        self.assertEqual(cohort["frames_without_marker_misses"], 1)
        self.assertEqual(cohort["operations"]["ordinary"]["estimated_ms_per_frame"], 5.12)
        self.assertEqual(cohort["operations"]["feedback"]["estimated_ms_per_frame"], 5.44)
        self.assertIsNone(cohort["operations"]["target"]["estimated_ms_per_frame"])


    def test_whole_pass_mode_keeps_mixed_and_feedback_only_separate(self):
        log = [
            "gpu_renderpass frame=1 submit=10 ordinary_ns=2000000 feedback_ns=3000000 mixed_ns=8000000 "
            "utility_ns=500000 ordinary_seen=2 ordinary_sampled=1 feedback_seen=1 feedback_sampled=1 "
            "mixed_seen=1 mixed_sampled=1 utility_seen=2 utility_sampled=1 feedback_declared_seen=2 marker_missed=0",
        ]
        frames = [{"frame": "1", "first_submit": "10", "last_submit": "10",
                   "scene_ms": "17", "gpu_cohort": "over_60_hz_gpu_budget"}]
        report, rows = analyze(log, frames, whole_render_passes=True)
        self.assertEqual(report["feedback_declared_passes_seen"], 2)
        self.assertEqual(rows[0]["mixed_seen"], 1)
        operations = report["cohorts"]["over_60_hz_gpu_budget"]["operations"]
        self.assertEqual(operations["mixed"]["estimated_ms_per_frame"], 8)
        self.assertEqual(operations["feedback"]["estimated_ms_per_frame"], 3)


if __name__ == "__main__":
    unittest.main()
