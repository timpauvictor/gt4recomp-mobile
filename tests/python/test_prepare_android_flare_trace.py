"""The Android flare trace accepts only the pinned unit and unique hook sites."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from prepare_android_flare_trace import generate


class PrepareAndroidFlareTraceTest(unittest.TestCase):
    source_text = (
        '#include "units.hpp"\n\nL_00497EF8:\n\nL_00497F30:\n\nL_00497838:\n\nL_00497F48:\n'
        '    st32((c.r[8].w[0] + 4u), c.r[30].w[0]);\n'
    )

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.pin = root / "pin.json"
        self.source = root / "unit_00E5.cpp"
        self.output = root / "generated" / "unit_00E5.cpp"
        self.pin_source(self.source_text)

    def pin_source(self, text):
        self.source.write_bytes(text.encode("utf-8"))
        self.pin.write_text(json.dumps({
            "target": "v200",
            "ee_units": {self.source.name: hashlib.sha256(self.source.read_bytes()).hexdigest()},
        }))

    def test_writes_a_separate_unit_with_all_hooks(self):
        generate(self.pin, self.source, self.output)
        generated = self.output.read_text()
        self.assertIn('#include "flare_producer_trace.inc"', generated)
        for hook in ("begin(", "complete(", "consumer(", "consumer_route(", "emitted_ref("):
            self.assertEqual(generated.count("gt4::android_flare_trace::" + hook), 1)
        self.assertEqual(self.source.read_text(), self.source_text)
        generate(self.pin, self.source, self.output)
        self.assertEqual(self.output.read_text(), generated)

    def test_generates_the_pinned_producer_route_unit(self):
        self.source = self.source.with_name("unit_00AE.cpp")
        self.pin_source('#include "units.hpp"\n\nL_003B88A0:\n')
        generate(self.pin, self.source, self.output.with_name(self.source.name))
        self.assertIn("gt4::android_flare_trace::producer_route(", self.output.with_name(self.source.name).read_text())

    def test_generates_pinned_readback_observers(self):
        for name, label, hook in (
            ("unit_0001.cpp", "00105A24", "wrapper"),
            ("unit_00E9.cpp", "004A5178", "producer"),
        ):
            with self.subTest(unit=name):
                self.source = self.source.with_name(name)
                self.pin_source(f'#include "units.hpp"\n\nL_{label}:\n')
                output = self.output.with_name(name)
                generate(self.pin, self.source, output)
                self.assertIn(f"gt4::android_fifo_trace::{hook}(", output.read_text())

    def test_rejects_different_input(self):
        self.source.write_text(self.source_text + "// different")
        with self.assertRaisesRegex(ValueError, "does not match its pin"):
            generate(self.pin, self.source, self.output)
        self.assertFalse(self.output.exists())

    def test_rejects_missing_or_duplicate_hook_anchor(self):
        for text in (
            self.source_text.replace("L_00497EF8:", "L_00497EF0:"),
            self.source_text + "\nL_00497EF8:\n",
        ):
            with self.subTest(text=text):
                self.pin_source(text)
                with self.assertRaisesRegex(ValueError, "exactly one hook anchor"):
                    generate(self.pin, self.source, self.output)
                self.assertFalse(self.output.exists())

    def test_never_overwrites_the_original(self):
        with self.assertRaisesRegex(ValueError, "separate path"):
            generate(self.pin, self.source, self.source)
        self.assertEqual(self.source.read_text(), self.source_text)


if __name__ == "__main__":
    unittest.main()
