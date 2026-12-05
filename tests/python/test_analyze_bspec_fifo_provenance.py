"""The guest FIFO attribution requires a matching transfer and buffer."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))
from analyze_bspec_fifo_provenance import join_reads


class BSpecFifoProvenanceTest(unittest.TestCase):
    def test_matches_wrapper_destination_and_renderer_descriptor(self):
        game = " 100.000 101 102 I GT4Recomp-game: "
        gs = " 100.000 101 103 I GT4VulkanTiming: "
        rows = join_reads([
            game + "gt4_fifo_wrapper caller=00393c08 dst=00100000",
            game + "gt4_fifo_producer caller=00105a50 sbp=144 dst=00100000 width=64 height=32 time_ns=100",
            game + "gt4_fifo_watch id=1 dst=00100000 qwords=256 end_ns=500",
            game + "gt4_fifo_first_dma id=1 channel=2 source=00100000 overlap=4096 exact=1 time_ns=800",
            game + "gt4_fifo_guest dst=00100000 qwords=256 begin_ns=200 end_ns=500",
            gs + "gs_fifo_trxdir_seen sbp=144 width=64 height=32 time_ns=295",
            gs + "gs_fifo_phase phase=service qwords=256 begin_ns=310 end_ns=380",
            gs + "gs_fifo_source qwords=256 direction=1 sbp=144 sbw=1 psm=2 x=0 y=0 width=64 height=32 time_ns=330",
            gs + "gs_fifo frame=7 qwords=256 begin_ns=300 end_ns=400",
            gs + "gs_fifo_identity request=5 begin_ns=300 setup_ns=290 sha256=sample",
        ], 101)
        self.assertEqual(rows[0]["producer"]["wrapper_caller"], "00393c08")
        self.assertEqual(rows[0]["renderer"]["fifo_identity"]["setup_lead_ns"], 10)
        self.assertEqual(rows[0]["gs_setup"]["lead_to_service_ns"], 15)
        self.assertEqual(rows[0]["gs_setup"]["lead_to_guest_ns"], -95)
        self.assertEqual(rows[0]["first_dma"]["after_reply_ns"], 300)
