"""Verify the bundled shader compiler identity uses compiler bytes only."""

import hashlib
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "third_party/armsx2/cmake/GSShaderCompilerId.cmake"
CMAKE = shutil.which("cmake")


@unittest.skipUnless(CMAKE, "CMake is required to generate the compiler identity")
class ShaderCompilerIdentityTests(unittest.TestCase):
    def test_archive_contents_control_the_fingerprint(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            first = folder / "shaderc.a"
            second = folder / "relocated.a"
            header = folder / "compiler-id.h"
            payload = b"first compiler archive"
            first.write_bytes(payload)
            second.write_bytes(payload)

            def generate(archive):
                subprocess.run([CMAKE, f"-DINPUT={archive}", f"-DOUT={header}", "-P", str(SCRIPT)],
                               check=True, capture_output=True)
                return header.read_bytes()

            expected = hashlib.sha256(payload).hexdigest().encode()
            original = generate(first)
            self.assertIn(b"sha256:" + expected, original)
            self.assertEqual(generate(second), original)
            second.write_bytes(b"changed compiler archive")
            self.assertNotEqual(generate(second), original)
