"""Checks for the Retroid B-Spec command's track selection and device input."""

import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "android/tools"))

from start_bspec import BSpecRunner, MENU_CHECKS, presentation_rows, selected_thumbnail, track_number
from start_replay import SCREEN_HEIGHT, SCREEN_WIDTH, crop


class BSpecRunnerTests(unittest.TestCase):
    def test_track_aliases_and_indices(self):
        self.assertEqual(track_number("Nurburgring"), 1)
        self.assertEqual(track_number("Mazda Raceway Laguna Seca"), 2)
        self.assertEqual(track_number("8"), 8)
        self.assertEqual(track_number("Motegi West"), 6)
        for name in ("9", "Suzuka", "Motegi"):
            with self.subTest(name=name), self.assertRaises(argparse.ArgumentTypeError):
                track_number(name)

    def test_dev_accepts_fully_qualified_activity_in_dev_package(self):
        runner = BSpecRunner(argparse.Namespace(
            target="dev", adb="adb", serial="serial", magick="magick",
            references=None, timeout=5,
        ), None)
        with patch.object(runner, "foreground", return_value=(
            "io.github.moesuito.gt4localx/io.github.moesuito.gt4recomp.GameActivity"
        )):
            self.assertTrue(runner.on_game())
        with patch.object(runner, "foreground", return_value="io.github.moesuito.gt4recomp/.GameActivity"):
            self.assertFalse(runner.on_game())

    def test_selected_track_thumbnail_ignores_isolated_orange_pixels(self):
        image = bytearray(SCREEN_WIDTH * SCREEN_HEIGHT * 3)
        scanline = 658 * SCREEN_WIDTH * 3
        orange = bytes((200, 151, 70))
        image[scanline + 300 * 3:scanline + 523 * 3] = orange * 223
        image[scanline + 800 * 3:scanline + 801 * 3] = orange
        thumbnail = selected_thumbnail(image)
        self.assertIsNotNone(thumbnail)
        self.assertEqual(len(thumbnail), 154 * 49 * 3)

    def test_grid_footer_rejects_dimmed_loading_overlay(self):
        runner = BSpecRunner(argparse.Namespace(
            target="dev", adb="adb", serial="serial", magick="magick",
            references=None, timeout=5,
        ), None)
        dimmed = bytes((65,)) * (SCREEN_WIDTH * SCREEN_HEIGHT * 3)
        runner.templates["a-spec"] = crop(dimmed, MENU_CHECKS["a-spec"][1])
        self.assertFalse(runner.matches("a-spec", dimmed))

    def test_grid_cursor_fallback_requires_the_grid_icon(self):
        runner = BSpecRunner(argparse.Namespace(
            target="dev", adb="adb", serial="serial", magick="magick",
            references=None, timeout=5,
        ), None)
        with patch.object(runner, "matches", side_effect=lambda label, screen: label in screen):
            covered_footer = {"a-spec cursor", "grid headset"}
            self.assertTrue(runner.grid_highlights("a-spec", covered_footer))
            self.assertFalse(runner.grid_highlights("b-spec", covered_footer))
            self.assertFalse(runner.grid_highlights("a-spec", {"a-spec cursor"}))

    def test_presentation_rows_skip_refresh_and_pending_fences(self):
        raw = "16666667\n1 0 1\n15 9223372036854775807 18\n22 30 27\n"
        self.assertEqual(list(presentation_rows(raw)), [(30, (22, 30, 27))])


    def test_capture_stops_at_results_and_exports_replay_timing_format(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            runner = BSpecRunner(argparse.Namespace(
                target="dev", adb="adb", serial="serial", magick="magick",
                references=None, timeout=5, race_timeout=30, capture_seconds=None,
            ), output)
            runner.last_screen = b"screenshot"
            replies = iter((
                "16666667\n1 10 9",
                "16666667\n1 10 9\n11 20 19",
                "16666667\n11 20 19\n21 30 29",
            ))

            def shell(*args, **kwargs):
                if args[0] == "pidof":
                    return "123"
                if args[0] == "log":
                    return ""
                if args[-1] == "--list":
                    return "SurfaceView[io.github.moesuito.gt4localx/.GameActivity](BLAST)#12"
                return next(replies)

            with (
                patch.object(runner, "shell", side_effect=shell),
                patch.object(runner, "on_game", return_value=True),
                patch.object(runner, "confirm"),
                patch.object(runner, "mark"),
                patch.object(runner, "screen", side_effect=["racing", "results"]),
                patch.object(runner, "matches", side_effect=lambda label, screen: label == screen),
                patch("start_bspec.time.monotonic", side_effect=[0, 0, 1, 1, 4, 4]),
                patch("start_bspec.time.sleep"),
            ):
                runner.capture_race("123")
            self.assertEqual((output / "surfaceflinger-refresh-ns.txt").read_text(), "16666667\n")
            self.assertEqual((output / "present-times-ns.txt").read_text(), "20\n30\n")
            self.assertEqual((output / "surfaceflinger-frame-times.tsv").read_text(),
                             "desired_present_ns\tactual_present_ns\tframe_ready_ns\n"
                             "11\t20\t19\n21\t30\t29\n")
            self.assertTrue((output / "race-start.png").is_file())
            self.assertTrue((output / "results.png").is_file())


    def test_bounded_capture_ends_while_race_is_still_running(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            runner = BSpecRunner(argparse.Namespace(
                target="dev", adb="adb", serial="serial", magick="magick",
                references=None, timeout=5, race_timeout=30, capture_seconds=2,
            ), output)
            runner.last_screen = b"screenshot"
            responses = iter((
                "SurfaceView[io.github.moesuito.gt4localx/.GameActivity](BLAST)#12",
                "16666667\n1 10 9", "123", "16666667\n1 10 9\n11 20 19",
                "123", "16666667\n11 20 19\n21 30 29",
            ))
            with (
                patch.object(runner, "shell", side_effect=lambda *args, **kwargs: next(responses)),
                patch.object(runner, "on_game", return_value=True),
                patch.object(runner, "confirm"),
                patch.object(runner, "mark") as mark,
                patch.object(runner, "screen", return_value="racing"),
                patch.object(runner, "matches", side_effect=lambda label, screen: label == screen),
                patch("start_bspec.time.monotonic", side_effect=[0, 0, 1, 1, 4, 4]),
                patch("start_bspec.time.sleep"),
            ):
                runner.capture_race("123")
            self.assertTrue((output / "race-window-end.png").is_file())
            self.assertFalse((output / "results.png").is_file())
            self.assertEqual(mark.call_args.args, ("capture_window_complete",))
