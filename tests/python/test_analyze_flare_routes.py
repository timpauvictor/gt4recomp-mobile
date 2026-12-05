"""Verify the flare route analyzer distinguishes absent and observed evidence."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android" / "tools"))
from analyze_flare_routes import summarize


class AnalyzeFlareRoutesTest(unittest.TestCase):
    def test_joins_matching_addresses_and_reports_missing_observations(self):
        def event(message, pid=10):
            return f" 100.001 {pid} 22 I GT4Recomp-game: {message}\n"

        log = [
            event("gt4_flare_pre_fifo dst=20001000 caller=0033f140 n2568=0 f2600=0 "
                  "f2604=0 f2608=0 n2612=2 n6216=0"),
            event("gt4_flare_table gen=1 base=00001000"),
            event("gs_flare_read generation=1"),
            event("gt4_flare_consumer_family gen=1 caller=0033abcd dst=00001000"),
            event("gt4_flare_emitted_ref gen=1 ref=00001010 packet=00003000 offset=16"),
            event("gs_flare_path1 generation=1 pixel=4 qwords=121"),
            event("gs_flare_read generation=2"),
            event("gt4_flare_consumer_family gen=2 caller=0033abcd dst=00003000"),
            event("gs_flare_read generation=3", pid=11),
        ]
        report = summarize(log, 10)
        self.assertEqual(report["accurate_fifo_replies"], 2)
        self.assertEqual(report["matched_pre_fifo_observations"], 1)
        self.assertEqual(report["without_pre_fifo_observation"], [2])
        self.assertEqual(report["without_emitted_table_ref"], [2])
        self.assertEqual(report["with_consumer_address_mismatch"], [2])
        self.assertEqual(report["without_tagged_path1"], [2])
        self.assertEqual(report["generations"][0]["table_qwords_referenced"], [1])
        self.assertEqual(report["generations"][0]["path1_packet_sizes"], {121: 1})


    def test_ordered_reply_is_joined_without_counting_it_as_ordinary_fifo(self):
        report = summarize([
            " 100.000 10 22 I GT4Recomp-game: gt4_flare_ordered_reply generation=1 result=gpu",
            " 100.001 10 22 I GT4VulkanTiming: gs_flare_path1 generation=1 pixel=4 qwords=187",
        ], 10)
        self.assertEqual(report["accurate_fifo_replies"], 0)
        self.assertEqual(report["ordered_fifo_replies"], {"gpu": 1})
        self.assertEqual(report["without_tagged_path1"], [])
        self.assertEqual(report["generations"][0]["ordered_reply"], "gpu")
