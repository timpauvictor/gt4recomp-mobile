import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_renderer_stack_profile import analyze


def interval(cohort, start, end, tid=7):
    return {"cohort": cohort, "renderer_tid": str(tid), "acquire_end_ns": str(start), "cpu_submit_ns": str(end)}


def sample(time, tid=7, leaf="Draw", dso="libgt4gs.so", caller="Flush"):
    return {"time_ns": str(time), "tid": str(tid), "leaf": leaf, "dso": dso, "caller": caller}


class RendererStackProfileTest(unittest.TestCase):
    def test_joins_same_thread_and_excludes_submit_endpoint(self):
        intervals = [interval("regular", 100, 120), interval("long", 135, 195), interval("long", 210, 230)]
        samples = [sample(100), sample(110, tid=8), sample(120),
                   sample(150, leaf="Submit", dso="mali.so"), sample(205), sample(240)]
        report = analyze(intervals, samples, 7, 100, 240)
        self.assertEqual(report["coverage"], {
            "samples_joined": 2, "samples_other_thread": 1, "samples_outside_eligible_windows": 2,
            "samples_outside_recording": 1, "stack_samples": 6, "tagged_intervals": 3,
        })
        self.assertEqual(report["cohorts"]["regular"]["top_leaf_functions"],
                         [{"dso": "libgt4gs.so", "leaf": "Draw", "samples": 1}])
        long = report["cohorts"]["long"]
        self.assertEqual((long["windows"], long["windows_with_samples"], long["samples"]), (2, 1, 1))
        self.assertEqual(long["top_leaf_caller_pairs"],
                         [{"dso": "mali.so", "leaf": "Submit", "caller": "Flush", "samples": 1}])

    def test_rejects_ambiguous_windows_and_partial_recording_coverage(self):
        intervals = [interval("regular", 90, 105), interval("regular", 115, 155),
                     interval("long", 120, 132), interval("long", 150, 169),
                     interval("long", 170, 201), interval("long", 175, 195, tid=8),
                     interval("long", 176, 190, tid=""), interval("long", "", 195),
                     interval("long", 180, 195)]
        report = analyze(intervals, [sample(125), sample(190)], 7, 100, 200)
        self.assertEqual(report["coverage"]["intervals_overlapping"], 3)
        self.assertEqual(report["coverage"]["intervals_outside_recording"], 2)
        self.assertEqual(report["coverage"]["intervals_other_thread"], 1)
        self.assertEqual(report["coverage"]["intervals_without_renderer_tid"], 1)
        self.assertEqual(report["coverage"]["intervals_without_window"], 1)
        self.assertEqual(report["coverage"]["samples_joined"], 1)


if __name__ == "__main__":
    unittest.main()
