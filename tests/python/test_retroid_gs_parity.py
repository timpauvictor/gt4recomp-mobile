from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from compare_gs_parity import compare, parse_fifo, parse_frames


class GSParityTest(unittest.TestCase):
    def setUp(self):
        self.lines = [
            "[gt4gs] GS parity input: /example/gt4-parity-input.gs.zst",
            "[gt4gs] GS parity start expected_frames=2",
            f"[gt4gs] GS parity frame=1 packet=100 size=1280x896 sha256={'a' * 64}",
            f"[gt4gs] GS parity frame=2 packet=123 size=1280x896 sha256={'b' * 64}",
            "[gt4gs] GS parity end expected_frames=2 observed_frames=2 hashed_frames=2",
        ]

    def test_comparison_requires_matching_hashes_and_frame_identity(self):
        baseline = parse_frames(self.lines)
        compare(baseline, parse_frames(self.lines))
        for expected, changed in (
            ("1280x896", "640x448"),
            ("packet=123", "packet=124"),
            ("b" * 64, "c" * 64),
        ):
            lines = [line.replace(expected, changed) if "frame=2 " in line else line for line in self.lines]
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "first frame 2"):
                compare(baseline, parse_frames(lines))

    def test_rejects_missing_and_duplicate_frames(self):
        with self.assertRaisesRegex(ValueError, "Missing parity completion"):
            parse_frames(self.lines[:-1])
        with self.assertRaisesRegex(ValueError, "Incomplete parity playback"):
            parse_frames(self.lines[:3] + self.lines[4:])
        with self.assertRaisesRegex(ValueError, "Unexpected parity frame"):
            parse_frames(self.lines[:3] + self.lines[2:])

    def test_rejects_failed_snapshot_and_repeated_packet(self):
        lines = self.lines.copy()
        lines[3] = "[gt4gs] GS parity frame=2 packet=123 snapshot_failed"
        with self.assertRaisesRegex(ValueError, "Invalid or failed parity record"):
            parse_frames(lines)
        lines[3] = self.lines[3].replace("packet=123", "packet=100")
        with self.assertRaisesRegex(ValueError, "Invalid dimensions or packet order"):
            parse_frames(lines)

    def test_requires_complete_ordered_fifo_replies(self):
        first = f"[gt4gs] GS FIFO parity packet=103 qwords=128 sha256={'a' * 64}"
        second = f"[gt4gs] GS FIFO parity packet=122 qwords=128 sha256={'b' * 64}"
        self.assertEqual(parse_fifo([first, *self.lines, second], 2), {
            103: (128, "a" * 64),
            122: (128, "b" * 64),
        })
        with self.assertRaisesRegex(ValueError, "Expected 2 FIFO replies, found 1"):
            parse_fifo([first], 2)
        with self.assertRaisesRegex(ValueError, "Unexpected FIFO packet"):
            parse_fifo([second, first], 2)
        with self.assertRaisesRegex(ValueError, "Invalid FIFO parity record"):
            parse_fifo([first.replace("qwords=128", "qwords=0")], 1)


if __name__ == "__main__":
    unittest.main()
