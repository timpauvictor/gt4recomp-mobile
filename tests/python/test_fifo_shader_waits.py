"""Checks for attribution of shader compile spans to guest FIFO waits."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))
from analyze_fifo_shader_waits import analyze


def row(pid, tid, message):
    return f" 5.110 {pid} {tid} I GT4VulkanTiming: {message}"


class FifoShaderWaitTests(unittest.TestCase):
    def test_join_matches_the_process_and_renderer_thread(self):
        rows = [
            row(11, 20, "gs_fifo frame=50 qwords=512 begin_ns=1000000 end_ns=12000000"),
            row(11, 21, "vk_readback mode=submit fence=12 begin_ns=8000000 end_ns=11000000"),
            row(11, 21, "vk_spirv_compile source_hash=real begin_ns=500000 end_ns=6000000"),
            row(11, 21, "vk_spirv_compile source_hash=late begin_ns=11000000 end_ns=14000000"),
            row(11, 90, "vk_spirv_compile source_hash=worker begin_ns=500000 end_ns=11000000"),
            row(12, 21, "vk_spirv_compile source_hash=other_app begin_ns=2000000 end_ns=9000000"),
        ]
        request, = analyze(rows, pid=11, qwords=512)
        self.assertEqual(request["gs_tid"], 21)
        self.assertEqual(request["pre_download_ms"], 7.0)
        self.assertEqual(request["gs_shader_compile_ms"], 6.0)
        self.assertEqual(request["gs_shader_compile_before_download_ms"], 5.0)
        self.assertEqual(request["shader_hashes"], ["real", "late"])
        self.assertEqual(request["forced_submits"], 1)

    def test_old_capture_does_not_imply_zero_shader_work(self):
        rows = [
            row(11, 20, "gs_fifo frame=50 qwords=512 begin_ns=1000000 end_ns=12000000"),
            row(11, 21, "vk_readback mode=wait fence=10 begin_ns=8000000 end_ns=11000000"),
        ]
        old_request, = analyze(rows)
        self.assertIsNone(old_request["gs_shader_compile_ms"])
        traced_request, = analyze([row(11, 21, "vk_spirv_trace enabled"), *rows])
        self.assertEqual(traced_request["gs_shader_compile_ms"], 0.0)
        self.assertEqual(traced_request["forced_submits"], 0)

    def test_service_splits_queued_work_and_ignores_other_threads(self):
        rows = [
            row(11, 20, "gs_fifo frame=50 qwords=512 begin_ns=1000000 end_ns=12000000"),
            row(11, 21, "gs_fifo_phase phase=service qwords=512 begin_ns=5000000 end_ns=11000000"),
            row(11, 21, "gs_fifo_phase phase=drain_before qwords=512 begin_ns=5100000 end_ns=7900000"),
            row(11, 22, "gs_fifo_phase phase=drain_before qwords=512 begin_ns=5100000 end_ns=7900000"),
            row(11, 21, "vk_readback mode=submit fence=12 begin_ns=8000000 end_ns=9500000"),
            row(11, 22, "vk_readback mode=submit fence=12 begin_ns=8000000 end_ns=9500000"),
        ]
        request, = analyze(rows)
        self.assertEqual(request["gs_tid"], 21)
        self.assertEqual(request["queue_to_service_ms"], 4.0)
        self.assertEqual(request["service_ms"], 6.0)
        self.assertEqual(request["service_phases_ms"], {"drain_before": 2.8})
        self.assertEqual(request["service_before_download_ms"], 3.0)
        self.assertEqual(request["download_ms"], 1.5)

    def test_service_with_shader_trace_and_no_download(self):
        rows = [
            row(11, 21, "vk_spirv_trace enabled"),
            row(11, 20, "gs_fifo frame=50 qwords=128 begin_ns=1000000 end_ns=12000000"),
            row(11, 21, "gs_fifo_phase phase=service qwords=128 begin_ns=11000000 end_ns=11900000"),
            row(11, 21, "vk_spirv_compile source_hash=queued begin_ns=5000000 end_ns=6000000"),
        ]
        request, = analyze(rows)
        self.assertEqual(request["queue_to_service_ms"], 10.0)
        self.assertEqual(request["download_flushes"], 0)
        self.assertEqual(request["gs_shader_compile_ms"], 1.0)
        self.assertIsNone(request["gs_shader_compile_before_download_ms"])

    def test_identity_joins_the_request_and_source_on_their_own_threads(self):
        src = "gs_fifo_source qwords=128 direction=1 sbp=32 sbw=2 psm=0 x=0 y=1 width=64 height=8"
        rows = [
            row(11, 22, f"{src} time_ns=6000000"),
            row(11, 21, f"{src} time_ns=9000000"),
            row(11, 21, "gs_fifo_phase phase=service qwords=128 begin_ns=5000000 end_ns=8000000"),
            row(11, 21, f"{src} time_ns=6000000"),
            row(11, 20, "gs_fifo frame=50 qwords=128 begin_ns=1000000 end_ns=10000000"),
            row(11, 90, "gs_fifo_identity request=3 begin_ns=1000000 setup_ns=9 sha256=other_thread"),
            row(11, 20, "gs_fifo_identity request=4 begin_ns=1000000 setup_ns=997000 sha256=reply"),
        ]
        request, = analyze(rows)
        self.assertEqual(request["fifo_identity"], {
            "request_id": 4, "setup_lead_ns": 3000, "sha256": "reply",
            "source": {"direction": 1, "sbp": 32, "sbw": 2, "psm": 0, "x": 0,
                       "y": 1, "width": 64, "height": 8},
        })
