from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from capture_gpu_replay import DEBUG_ENV, timing_setting


class GPUCaptureSettingsTest(unittest.TestCase):
    def test_restores_original_bytes_on_capture_error(self):
        adb = ["adb", "-s", "device"]
        original = b"keep=value\r\nGT4_VULKAN_GPU_SCENE_TIMING=1\r\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            writes = []

            def run(command, **kwargs):
                action = command[3]
                if action == "pull":
                    Path(command[-1]).write_bytes(original)
                elif action == "push":
                    self.assertEqual(command[-1], DEBUG_ENV)
                    writes.append(Path(command[-2]).read_bytes())
                return subprocess.CompletedProcess(command, 0)

            with patch("capture_gpu_replay.subprocess.check_output", return_value="present"), (
                patch("capture_gpu_replay.subprocess.run", side_effect=run)
            ):
                with self.assertRaisesRegex(ValueError, "capture failed"):
                    with timing_setting(adb, root, "GT4_VULKAN_GPU_PASS_TRAFFIC", root):
                        raise ValueError("capture failed")

            self.assertEqual(writes, [b"keep=value\nGT4_VULKAN_GPU_PASS_TRAFFIC=1\n", original])
            self.assertFalse((root / ".gpu-debug.env.backup").exists())


if __name__ == "__main__":
    unittest.main()
