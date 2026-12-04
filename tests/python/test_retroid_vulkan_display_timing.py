import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_vulkan_display_timing import analyze


def frame(present, ready):
    return {
        "actual_present_ns": str(present),
        "desired_present_ns": str(present - 1),
        "frame_ready_ns": str(ready),
    }


class VulkanDisplayTimingTest(unittest.TestCase):
    def setUp(self):
        self.frames = [frame(100, 90), frame(135, 125)]
        self.lines = [
            "display_present generation=1 present_id=7 frame=8 submit=9 begin_ns=109 end_ns=110 result=0 frame_valid=1",
            "display_actual generation=1 present_id=7 actual_ns=135 earliest_ns=134 margin_ns=5",
            "gpu_submit frame=8 submit=9 gpu_ns=2000000 ends_frame=1",
        ]

    def inspect(self):
        return analyze(self.lines, self.frames, 20)

    def test_exact_link_to_final_submit_and_display_gap(self):
        summary, [gap] = self.inspect()
        self.assertEqual(summary["coverage"]["surface_present_with_gpu_final_submit"], 1)
        self.assertEqual(summary["cohorts"]["long"]["median_gpu_final_submit_ms"], 2)
        self.assertEqual(gap["gpu_final_submit_ms"], 2)
        self.assertEqual(gap["surface_ready_ns"], 125)

    def test_interval_export_retains_renderer_tid_from_logcat(self):
        self.lines[0] = "11-29 12:34:56.789  3991  3992 I GT4VulkanGPUFrame: " + self.lines[0]
        intervals = []
        analyze(self.lines, self.frames, 20, intervals=intervals)
        self.assertEqual(len(intervals), 1)
        self.assertEqual((intervals[0]["renderer_tid"], intervals[0]["cohort"]), (3992, "long"))

    def test_time_near_present_is_not_an_identity(self):
        self.lines[1] = self.lines[1].replace("actual_ns=135", "actual_ns=134")
        summary, [gap] = self.inspect()
        self.assertEqual(summary["coverage"]["no_exact_surface_timestamp"], 1)
        self.assertIsNone(gap["gpu_final_submit_ms"])

    def test_swapchain_generation_disambiguates_reused_ids(self):
        self.lines[1] = self.lines[1].replace("generation=1", "generation=2")
        summary, [gap] = self.inspect()
        self.assertEqual(summary["coverage"]["missing_or_ambiguous_present_tag"], 1)
        self.assertIsNone(gap["present_id"])

    def test_duplicate_gpu_sample_does_not_count_as_complete(self):
        self.lines.append(self.lines[-1])
        summary, [gap] = self.inspect()
        self.assertEqual(summary["coverage"]["surface_present_with_vulkan_tag"], 1)
        self.assertIsNone(gap["gpu_final_submit_ms"])

    def test_acquire_and_calibrated_gpu_end_stay_on_exact_frame(self):
        self.lines[0] += " acquire_begin_ns=101 acquire_end_ns=103"
        self.lines[2] += " cpu_submit_ns=105 gpu_end_monotonic_ns=120 gpu_end_deviation_ns=1"
        summary, [gap] = self.inspect()
        self.assertEqual(summary["coverage"]["long_gaps_with_acquire"], 1)
        self.assertEqual(summary["coverage"]["long_gaps_with_gpu_end"], 1)
        self.assertEqual(summary["cohorts"]["long"]["median_gpu_end_to_ready_ms"], 0.000005)
        self.assertEqual((gap["acquire_begin_ns"], gap["cpu_submit_ns"], gap["gpu_end_monotonic_ns"]), (101, 105, 120))

    def test_invalid_calibration_and_acquire_stay_unknown(self):
        self.lines[0] += " acquire_begin_ns=101 acquire_end_ns=115"
        self.lines[2] += " cpu_submit_ns=105 gpu_end_monotonic_ns=136 gpu_end_deviation_ns=0"
        summary, [gap] = self.inspect()
        self.assertEqual(summary["coverage"]["long_gaps_with_acquire"], 0)
        self.assertEqual(summary["coverage"]["long_gaps_with_gpu_end"], 0)
        self.assertIsNone(gap["acquire_end_ns"])
        self.assertIsNone(gap["gpu_end_monotonic_ns"])

    def test_cadence_uses_consecutive_present_ids(self):
        self.lines[2] += " cpu_submit_ns=105 gpu_end_monotonic_ns=120 gpu_end_deviation_ns=1"
        self.lines.extend([
            "display_present generation=1 present_id=6 frame=7 submit=8 begin_ns=83 end_ns=90 result=0 frame_valid=1",
            "display_actual generation=1 present_id=6 actual_ns=100",
            "gpu_submit frame=7 submit=8 gpu_ns=10 ends_frame=1 cpu_submit_ns=80 "
            "gpu_end_monotonic_ns=90 gpu_end_deviation_ns=1",
        ])
        summary, _ = analyze(self.lines, self.frames, 20, 16)
        cadence = summary["cohorts"]["long"]["paired_cadence"]
        self.assertEqual(cadence["intervals"], 1)
        self.assertEqual(cadence["median_submit_interval_excess_ms"], 0.000009)
        self.assertEqual(cadence["median_submit_to_gpu_end_change_ms"], 0.000005)
        self.assertEqual(cadence["median_gpu_end_to_display_change_ms"], 0.000005)


if __name__ == "__main__":
    unittest.main()
