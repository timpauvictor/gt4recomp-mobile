from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_frame_delivery import NS_PER_MS, PENDING, classify


def row(actual, ready, desired=1):
    return {
        "actual_present_ns": str(actual * NS_PER_MS),
        "frame_ready_ns": str(ready),
        "desired_present_ns": str(desired),
    }


def stage(ready, latch, present):
    return {
        "ready_events": "1",
        "latch_events": "1",
        "present_events": "1",
        "ready_ns": str(ready * NS_PER_MS),
        "latch_ns": str(latch * NS_PER_MS),
        "present_ns": str(present * NS_PER_MS),
    }


class FrameDeliveryAnalysisTest(unittest.TestCase):
    def test_links_ready_latch_and_present_in_same_clock(self):
        frames = [row(100, 95 * NS_PER_MS), row(116, 112 * NS_PER_MS), row(150, PENDING)]
        stages = [stage(95, 97, 100), stage(112, 114, 116), stage(128, 135, 150)]
        for record, queue_ms in zip(stages, (90, 108, 121)):
            record["queue_ns"] = str(queue_ms * NS_PER_MS)
        result = classify(frames, 16 * NS_PER_MS, stages, 20 * NS_PER_MS, 0)
        self.assertEqual(result["intervals"]["long"]["ready_before_refresh_latched_after"], 1)
        self.assertEqual(result["queue_to_present"], {"samples": 3, "median_ms": 10, "p95_ms": 29})
        self.assertEqual(result["decomposition"]["long"]["median_ready_cadence_excess_ms"], 0)
        self.assertEqual(result["decomposition"]["long"]["median_ready_to_latch_change_ms"], 5)
        self.assertEqual(result["decomposition"]["long"]["median_latch_to_present_change_ms"], 13)

    def test_does_not_infer_a_latch_from_ambiguous_stage_keys_or_ready_fallback(self):
        frames = [row(100, 95 * NS_PER_MS), row(132, 120 * NS_PER_MS, 120 * NS_PER_MS)]
        stages = [stage(105, 112, 132), stage(106, 113, 132)]
        result = classify(frames, 16 * NS_PER_MS, stages, 20 * NS_PER_MS, 0)
        self.assertEqual(result["intervals"]["long"]["unknown_readiness"], 1)
        self.assertNotIn("linked_latches", result["intervals"]["long"])


    def test_links_by_unique_gpu_ready_fence_when_trace_has_no_present_fence(self):
        frames = [row(100, 95 * NS_PER_MS), row(134, 131 * NS_PER_MS)]
        first = stage(95, 97, 100)
        second = stage(131, 132, 134)
        for record in (first, second):
            record.update(present_events="0", present_ns="[NULL]")
        result = classify(frames, 16 * NS_PER_MS, [first, second], 20 * NS_PER_MS, 0)
        self.assertEqual(result["frame_linkage"]["ready_fence"], 2)
        self.assertEqual(result["ready_crosscheck_median_error_ns"], 0)
        self.assertEqual(result["intervals"]["long"]["ready_after_first_refresh"], 1)
        self.assertEqual(result["decomposition"]["long"]["paired_latch_intervals"], 1)


if __name__ == "__main__":
    unittest.main()
