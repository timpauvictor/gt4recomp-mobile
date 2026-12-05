"""Check marker-scoped comparison of B-Spec captures."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))
from analyze_bspec_windows import read_timeline, summarize


class BSpecWindowTests(unittest.TestCase):
    def test_joins_only_current_game_and_keeps_all_race_seconds(self):
        timeline = read_timeline([
            " 123.250 100 101 I GT4Recomp-game: race camera hook 2 at vblank 7",
            " 123.250  99 101 I GT4Recomp-game: race camera hook 2 at vblank 6",
            " 134.300 100 102 I GT4VulkanTiming: vk_spirv_compile source_hash=one begin_ns=134270000000 end_ns=134300000000",
            " 134.300  99 102 I GT4VulkanTiming: vk_spirv_compile source_hash=other begin_ns=134270000000 end_ns=134300000000",
        ], 100)
        before, driving = summarize([
            123_250_000_000, 123_266_666_666, 134_260_000_000, 134_316_000_000,
        ], timeline, [(0, 10), (10, 35)], 20)
        self.assertEqual(before["long_gap_count"], 0)
        self.assertEqual(before["shader_misses"], 0)
        self.assertEqual(driving["max_gap_ms"], 56)
        self.assertEqual(driving["shader_misses"], 1)
        self.assertEqual(driving["worst_gaps"][0]["overlapping_shader_hashes"], ["one"])

    def test_requires_marker_and_preserves_unknown_probe_coverage(self):
        marker = " 123.250 100 101 I GT4Recomp-game: race camera hook 2 at vblank 7"
        with self.assertRaisesRegex(ValueError, "no race camera marker"):
            read_timeline([marker], 200)
        row, = summarize([], read_timeline([marker], 100), [(0, 10)], 20)
        self.assertIsNone(row["max_gap_ms"])
        self.assertIsNone(row["shader_misses"])
        self.assertIsNone(row["vulkan_readback_ms"])

    def test_reports_ordered_replies_and_atlas_misses_by_window(self):
        timeline = read_timeline([
            " 123.250 100 101 I GT4Recomp-game: race camera hook 2 at vblank 7",
            " 129.300 100 101 I GT4Recomp-game: gt4_flare_ordered_reply generation=1 result=gpu",
            " 134.300 100 101 I GT4Recomp-game: gt4_flare_ordered_reply generation=2 result=exact",
            " 138.300 100 103 I GT4VulkanTiming: gs_flare_snapshot_lookup generation=1 pixel=4 found=0",
            " 139.300  99 103 I GT4VulkanTiming: gs_flare_snapshot_lookup generation=1 pixel=4 found=0",
        ], 100)
        opening, steady = summarize([], timeline, [(0, 10), (10, 35)], 20)
        self.assertEqual(opening["ordered_flare"], {"gpu_replies": 1, "exact_replies": 0, "atlas_lookup_misses": 0})
        self.assertEqual(steady["ordered_flare"], {"gpu_replies": 0, "exact_replies": 1, "atlas_lookup_misses": 1})

    def test_attributes_pipeline_phases_by_overlap(self):
        timeline = read_timeline([
            " 100.000 77 78 I GT4Recomp-game: race camera hook 2 at vblank 42",
            " 100.100 77 78 I GT4VulkanTiming: vk_tfx_pipeline selector=abc worker=0 hybrid=0 "
            "success=1 begin_ns=100020000000 modules_end_ns=100025000000 "
            "driver_begin_ns=100026000000 end_ns=100100000000",
        ], 77)
        row, = summarize([100_000_000_000, 100_110_000_000], timeline, [(0, 1)], 20)
        event = row["worst_gap_events"][0][0]
        self.assertEqual(event["selector"], "abc")
        self.assertEqual(event["overlap_ms"], 80)
        self.assertEqual(event["module_lookup_ms"], 5)
        self.assertEqual(event["driver_create_ms"], 74)
