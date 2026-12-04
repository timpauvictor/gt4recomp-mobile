from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from analyze_pass_traffic import analyze


class PassTrafficTest(unittest.TestCase):
    def test_ordinary_classification_keeps_whole_pass_timing_and_close_reasons(self):
        prefix = (
            "gpu_pass_traffic frame=1 submit=10 stage=ordinary gpu_ns=1000000 width=1000 height=500 "
            "color_load=0 color_store=0 depth_load=-1 depth_store=-1 stencil_load=-1 stencil_store=-1 "
        )
        rows = [{
            "frame": "1", "first_submit": "10", "last_submit": "10",
            "scene_marker_misses": "0", "gpu_cohort": "over_60_hz_gpu_budget",
            "ordinary_seen": "6", "ordinary_samples": "3", "feedback_seen": "0", "feedback_samples": "0",
            "mixed_seen": "0", "mixed_samples": "0", "utility_seen": "0", "utility_samples": "0",
        }]
        capped = ",".join(f"{key * 8 + 2:x}:1:6" for key in range(8))
        logs = [
            prefix + "close=feedback_change ordinary_states=40102:3:90 unclassified_ordinary_draws=0 unclassified_ordinary_indices=0",
            prefix + "close=target_change ordinary_states=40102:2:60,3:1:2 unclassified_ordinary_draws=0 unclassified_ordinary_indices=0",
            prefix + f"close=submit ordinary_states={capped} unclassified_ordinary_draws=1 unclassified_ordinary_indices=9",
        ]
        cohort = analyze(logs, rows)["cohorts"]["over_60_hz_gpu_budget"]
        ordinary = cohort["stages"]["ordinary"]["ordinary_draw_states"]
        self.assertEqual(ordinary["estimated_unclassified_input_indices_per_frame"], 18)
        self.assertEqual(ordinary["states"][0]["estimated_input_indices_per_frame"], 300)
        self.assertEqual(ordinary["states"][0]["primitive_class"], "triangle")
        self.assertTrue(ordinary["states"][0]["shader_linear_filter"])
        self.assertTrue(ordinary["states"][0]["fixed_blend_enabled"])
        group = ordinary["pass_groups"]["single_state_0x040102"]
        self.assertEqual(group["estimated_whole_pass_ms_per_frame"], 2)
        self.assertEqual(group["close_reasons"]["feedback_change"]["samples"], 1)
        self.assertEqual(ordinary["pass_groups"]["multiple_states"]["samples"], 1)
        self.assertEqual(ordinary["pass_groups"]["capped"]["samples"], 1)
        with self.assertRaisesRegex(ValueError, "Invalid ordinary draw totals"):
            analyze([*logs[:2], logs[2].replace("ordinary_draws=1", "ordinary_draws=0")], rows)

    def test_load_area_and_close_cost_scale_with_sampled_passes(self):
        log = [
            "gpu_pass_traffic frame=1 submit=10 stage=feedback gpu_ns=3000000 width=1000 height=500 "
            "color_format=37 depth_format=0 color_load=0 color_store=0 depth_load=-1 depth_store=-1 "
            "stencil_load=-1 stencil_store=-1 declared_feedback=1 close=target_change"
        ]
        base = {
            "frame": "1", "first_submit": "10", "last_submit": "10",
            "scene_marker_misses": "0", "gpu_cohort": "over_60_hz_gpu_budget",
            "ordinary_seen": "0", "ordinary_samples": "0", "feedback_seen": "4", "feedback_samples": "1",
            "mixed_seen": "0", "mixed_samples": "0", "utility_seen": "0", "utility_samples": "0",
        }
        missed = {**base, "frame": "2", "scene_marker_misses": "1"}
        mismatched = {**base, "frame": "3"}
        report = analyze(log, [base, missed, mismatched])
        self.assertEqual(report["coverage"]["accepted_frames"], 1)
        self.assertEqual(report["coverage"]["excluded_marker_miss_frames"], 1)
        self.assertEqual(report["coverage"]["excluded_sample_count_mismatch_frames"], 1)
        feedback = report["cohorts"]["over_60_hz_gpu_budget"]["stages"]["feedback"]
        self.assertEqual(feedback["estimated_color_load_mpix_per_frame"], 2)
        self.assertEqual(feedback["close_reasons"]["target_change"]["estimated_ms_per_frame"], 12)
        self.assertEqual(feedback["feedback_barriers"], {"measured_samples": 0})
        self.assertEqual(feedback["split_draw_states"], {"measured_samples": 0})
        self.assertEqual(feedback["dominant_triangle_bounds"], {"measured_samples": 0})

        counts = (
            " one_barrier_draws=1 full_barrier_draws=2 full_barrier_subdraws=5"
            " color_barrier_calls=6 depth_barrier_calls=3"
        )
        report = analyze([log[0] + counts], [base])
        feedback = report["cohorts"]["over_60_hz_gpu_budget"]["stages"]["feedback"]["feedback_barriers"]
        self.assertEqual(feedback["measured_samples"], 1)
        self.assertEqual(feedback["estimated_counts_per_frame"]["full_barrier_subdraws"], 20)
        self.assertEqual(feedback["estimated_counts_per_frame"]["color_barrier_calls"], 24)
        self.assertEqual(feedback["pass_groups"]["split_full_barrier_draw"]["estimated_whole_pass_ms_per_frame"], 12)

        with self.assertRaisesRegex(ValueError, "Invalid feedback barrier counts"):
            analyze([log[0] + counts.replace("color_barrier_calls=6", "color_barrier_calls=7")], [base])

        states = " split_states=2:0:8144:0:1:4 unclassified_split_draws=0 unclassified_split_subdraws=0"
        report = analyze([log[0] + counts + states], [base])
        split = report["cohorts"]["over_60_hz_gpu_budget"]["stages"]["feedback"]["split_draw_states"]
        self.assertEqual(split["measured_samples"], 1)
        self.assertEqual(split["states"][0]["primitive_class"], "triangle")
        self.assertEqual(split["states"][0]["preliminary_overlap"], "unknown")
        self.assertEqual(split["states"][0]["shader_blend_abcd"], [0, 1, 0, 1])
        self.assertTrue(split["states"][0]["tex_is_framebuffer"])
        self.assertEqual(split["states"][0]["estimated_split_draws_per_frame"], 4)
        self.assertEqual(split["states"][0]["estimated_extra_subdraws_per_frame"], 12)
        self.assertEqual(split["states"][0]["extra_subdraw_share"], 1)
        with self.assertRaisesRegex(ValueError, "Invalid split draw totals"):
            analyze([log[0] + counts + states.replace(":1:4 ", ":1:3 ")], [base])

        bounds = " dominant_bound_hits=3 dominant_bound_disjoint=1 dominant_bound_capped=1"
        report = analyze([log[0] + counts + states + bounds], [base])
        result = report["cohorts"]["over_60_hz_gpu_budget"]["stages"]["feedback"]["dominant_triangle_bounds"]
        self.assertEqual(result["sampled_aggregate_hits"], 3)
        self.assertEqual(result["estimated_disjoint_hits_per_frame"], 4)
        self.assertEqual(result["estimated_capped_hits_per_frame"], 4)
        self.assertEqual(result["disjoint_share_of_all_hits"], 0.3333)
        with self.assertRaisesRegex(ValueError, "Invalid triangle bound counts"):
            analyze([log[0] + counts + states + bounds.replace("hits=3", "hits=1")], [base])


if __name__ == "__main__":
    unittest.main()
