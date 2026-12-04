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
