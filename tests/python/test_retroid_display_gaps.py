import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_display_gaps import inspect_gaps


def frame(present, ready):
    return {
        "actual_present_ns": str(present),
        "desired_present_ns": str(present - 1),
        "frame_ready_ns": str(ready),
    }


def stage(present, ready, latch, number):
    return {
        "layer_name": "game",
        "buffer_track": "Buffer",
        "frame_number": str(number),
        "present_ns": str(present),
        "ready_ns": str(ready),
        "latch_ns": str(latch),
        "queue_ns": str(ready - 1),
        "present_events": "1",
        "ready_events": "1",
        "latch_events": "1",
    }


class DisplayGapTest(unittest.TestCase):
    def setUp(self):
        self.frames = [frame(100, 90), frame(134, 110)]
        self.stages = [stage(100, 90, 95, 1), stage(134, 110, 130, 2)]

    def inspect(self, handoffs=()):
        return inspect_gaps(self.frames, self.stages, handoffs, 16, 20, 1)

    def test_exact_buffer_evidence_and_handoff_context(self):
        summary, [row] = self.inspect([{"handoff_ns": str(ts)} for ts in (100, 103, 110, 135)])
        self.assertEqual(summary["long_gaps_with_both_buffer_keys"], 1)
        self.assertEqual(row["first_refresh_status"], "ready_before_expected_refresh_latched_after")
        self.assertEqual((row["previous_buffer_frame"], row["buffer_frame"]), (1, 2))
        self.assertEqual(row["handoffs_in_gap"], 2)
        self.assertEqual(row["last_handoff_in_gap_ns"], 110)
        self.assertTrue(summary["handoff_columns_are_window_context_only"])

    def test_requires_exact_present_fence_and_disambiguates_shared_fence(self):
        self.stages[1]["present_ns"] = "133"
        _, [row] = self.inspect()
        self.assertIsNone(row["buffer_frame"])
        self.assertEqual(row["first_refresh_status"], "readiness_unknown")
        self.stages[1]["present_ns"] = "134"
        self.stages.append(stage(134, 111, 130, 3))
        _, [row] = self.inspect()
        self.assertEqual(row["buffer_frame"], 2)
        self.stages[2]["ready_ns"] = "110"
        _, [row] = self.inspect()
        self.assertIsNone(row["buffer_frame"])

    def test_readiness_requires_agreement_with_available_tracker_fence(self):
        self.stages[1]["ready_ns"] = "111"
        _, [row] = self.inspect()
        self.assertEqual(row["buffer_frame"], 2)
        self.assertIsNone(row["ready_ns"])
        self.assertEqual(row["first_refresh_status"], "readiness_unknown")


if __name__ == "__main__":
    unittest.main()
