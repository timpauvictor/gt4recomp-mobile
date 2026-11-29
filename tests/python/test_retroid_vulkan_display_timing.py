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


if __name__ == "__main__":
    unittest.main()
