#!/usr/bin/env python3
"""Start the first GT4 replay on the Retroid using verified ADB screen transitions."""

import argparse
import logging
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "io.github.moesuito.gt4recomp"
SCREEN_WIDTH, SCREEN_HEIGHT = 1334, 750

# Rectangles enclose stable UI details, avoiding the optional Android HUD.
CHECKPOINTS = {
    "play": ("01-launcher.png", (207, 583, 294, 616), 18),
    "title": ("02-title.png", (515, 140, 810, 277), 29),
    "opening credit": ("09-opening-credit.png", (450, 315, 889, 421), 21),
    "theater label": ("03-replay-theater-highlighted.png", (508, 555, 828, 586), 40),
    "theater": ("04-replay-list.png", (83, 22, 376, 67), 17),
    "replay tab": ("04-replay-list.png", (155, 236, 198, 287), 20),
    "first entry": ("04-replay-list.png", (320, 99, 480, 116), 28),
    "entry focus": ("05-first-entry-focused.png", (511, 150, 567, 202), 21),
    "playback action": ("06-playback-button.png", (65, 701, 470, 731), 19),
}


class ReplayError(Exception):
    """An ADB operation or screen transition failed."""


def run_command(argv, *, data=None, check=True):
    try:
        result = subprocess.run(
            argv, input=data, capture_output=True, timeout=12, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ReplayError(f"{argv[0]} failed: {error}") from error
    if check and result.returncode:
        details = (result.stderr or result.stdout).decode(errors="replace").strip()
        raise ReplayError(f"{' '.join(argv)} failed: {details or result.returncode}")
    return result.stdout


def crop(rgb, rectangle):
    left, top, right, bottom = rectangle
    return b"".join(
        rgb[(row * SCREEN_WIDTH + left) * 3 : (row * SCREEN_WIDTH + right) * 3]
        for row in range(top, bottom)
    )


def distance(first, second):
    return sum(abs(a - b) for a, b in zip(first, second, strict=True)) / len(first)


class ReplayRunner:
    def __init__(self, args, output):
        self.adb_args = [args.adb, "-s", args.serial]
        self.magick = args.magick
        self.references = args.references
        self.timeout = args.timeout
        self.output = output
        self.last_screen = None
        self.templates = {}
        self.step = "preflight"

    def adb(self, *args, check=True):
        return run_command([*self.adb_args, *args], check=check)

    def shell(self, *args, check=True):
        return self.adb("shell", *args, check=check).decode(errors="replace").strip()

    def decode(self, png):
        if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) < 24:
            raise ReplayError("ADB did not return a PNG screenshot")
        width, height = struct.unpack(">II", png[16:24])
        if (width, height) != (SCREEN_WIDTH, SCREEN_HEIGHT):
            raise ReplayError(
                f"This reference set requires {SCREEN_WIDTH}×{SCREEN_HEIGHT}, "
                f"but the screen is {width}×{height}"
            )
        return run_command(
            [self.magick, "png:-", "-alpha", "off", "-depth", "8", "rgb:-"], data=png
        )

    def load_templates(self):
        images = {}
        for name, (filename, rectangle, _) in CHECKPOINTS.items():
            if filename not in images:
                path = self.references / filename
                if name == "opening credit" and not path.is_file():
                    continue
                try:
                    images[filename] = self.decode(path.read_bytes())
                except OSError as error:
                    raise ReplayError(f"Could not read reference screenshot {path}: {error}") from error
            self.templates[name] = crop(images[filename], rectangle)

    def screen(self):
        screenshot = self.adb("exec-out", "screencap", "-p")
        if screenshot.startswith(b"\x89PNG\r\n\x1a\n"):
            self.last_screen = screenshot
        return self.decode(screenshot)

    def matches(self, name, rgb):
        _, rectangle, tolerance = CHECKPOINTS[name]
        score = distance(self.templates[name], crop(rgb, rectangle))
        logging.debug("%s difference %.1f (limit %s)", name, score, tolerance)
        return score <= tolerance

    def wait(self, step, ready, *, timeout=None):
        self.step = step
        logging.info("Waiting for %s", step)
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while time.monotonic() < deadline:
            result = ready()
            if result:
                return result
            time.sleep(0.35)
        raise ReplayError(f"Timed out waiting for {step}")

    def stage(self, name, match):
        def visible():
            rgb = self.screen()
            return rgb if match(rgb) else None

        return self.wait(name, visible)

    def checkpoint(self, name):
        return self.stage(name, lambda rgb: self.matches(name, rgb))

    def foreground(self):
        activities = self.shell("dumpsys", "activity", "activities")
        for name in ("topResumedActivity", "mResumedActivity", "ResumedActivity"):
            match = re.search(rf"^\s*{name}[:=].*? ([\w.]+/\.?[\w.]+)", activities, re.M)
            if match:
                return match.group(1)
        return ""

    def on_game(self):
        return self.foreground() == f"{PACKAGE}/.GameActivity"

    def key(self, name, *, long=False):
        if not self.on_game():
            raise ReplayError("GT4Recomp game activity lost focus")
        options = ("--longpress",) if long else ()
        logging.info("Sending %s%s", name, " (long press)" if long else "")
        self.shell("input", "keyevent", *options, f"KEYCODE_{name}")

    def select_theater(self):
        def highlighted(rgb):
            return self.matches("title", rgb) and self.matches("theater label", rgb)

        if highlighted(self.screen()):
            return

        for _ in range(7):
            self.key("DPAD_DOWN")
            time.sleep(0.45)
            rgb = self.screen()
            if highlighted(rgb):
                return
            if not self.matches("title", rgb):
                raise ReplayError("The title menu disappeared during navigation")

        raise ReplayError("Could not highlight Replay Theater with the D-pad")

    def wait_for_title(self):
        skipped_intro = False

        def at_title():
            nonlocal skipped_intro
            rgb = self.screen()
            if self.matches("title", rgb):
                return True
            if not skipped_intro and "opening credit" in self.templates:
                if self.matches("opening credit", rgb):
                    self.key("ENTER")
                    skipped_intro = True
            return False

        self.wait("GT4 title menu", at_title, timeout=self.timeout + 180)

    def verify_playback(self):
        previous = None
        changes = 0

        def advancing():
            nonlocal previous, changes
            if not self.on_game():
                raise ReplayError("GT4Recomp game activity lost focus during playback")
            rgb = self.screen()
            # Exclude the F7 button, frame-time graph, and bottom help ticker.
            scene = crop(rgb, (135, 246, 1000, 655))[::12]
            brightness = sum(scene) / len(scene)
            if brightness < 13 or self.matches("theater", rgb) or self.matches("title", rgb):
                previous = None
                changes = 0
                return False
            if previous is not None:
                changes = changes + 1 if distance(previous, scene) > 5 else 0
            previous = scene
            return changes >= 2

        self.wait("advancing replay playback", advancing)

    def run(self):
        if self.adb("get-state").strip() != b"device":
            raise ReplayError("The selected Android device is not authorized")
        launcher = self.shell(
            "cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.MAIN",
            "-c", "android.intent.category.LAUNCHER", PACKAGE,
        ).splitlines()
        if not launcher or not launcher[-1].startswith(f"{PACKAGE}/"):
            raise ReplayError("GT4Recomp is not installed or has no launcher activity")
        if self.shell("pidof", f"{PACKAGE}:game", check=False) or self.on_game():
            raise ReplayError("A GT4Recomp game session is already running. Close it in the launcher first.")

        self.load_templates()
        self.step = "opening the GT4Recomp launcher"
        self.shell("am", "start", "-W", "-a", "android.intent.action.MAIN",
                   "-c", "android.intent.category.LAUNCHER", "-n", launcher[-1])
        self.checkpoint("play")
        if self.foreground() != f"{PACKAGE}/.MainActivity":
            raise ReplayError("Expected GT4Recomp launcher to be in the foreground")
        self.shell("input", "tap", "250", "600")
        self.wait("game activity", self.on_game)

        self.wait_for_title()
        self.step = "navigating the title menu"
        self.select_theater()
        self.key("W", long=True)
        self.stage(
            "Replay Theater Replay tab",
            lambda rgb: self.matches("theater", rgb) and self.matches("replay tab", rgb),
        )
        if not self.matches("first entry", self.screen()):
            raise ReplayError("Replay list is empty or the first entry could not be recognized")
        (self.output / "first-entry.png").write_bytes(self.last_screen)

        self.key("DPAD_RIGHT")
        self.checkpoint("entry focus")
        self.key("W", long=True)
        self.key("DPAD_RIGHT")
        self.checkpoint("playback action")
        self.key("W", long=True)
        self.verify_playback()
        (self.output / "playback.png").write_bytes(self.last_screen)

    def save_failure(self):
        if self.last_screen is None:
            try:
                screenshot = self.adb("exec-out", "screencap", "-p")
                if screenshot.startswith(b"\x89PNG\r\n\x1a\n"):
                    self.last_screen = screenshot
            except ReplayError as error:
                logging.debug("Could not retrieve a failure screenshot: %s", error)
        if self.last_screen:
            (self.output / "last-screen.png").write_bytes(self.last_screen)
        try:
            logs = self.adb(
                "logcat", "-d", "-t", "3000", "-s", "GT4Recomp-launcher", "GT4Recomp-game"
            )
            (self.output / "game-logcat.txt").write_bytes(logs)
        except ReplayError as error:
            logging.debug("Could not retrieve game logs: %s", error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True, help="ADB device serial")
    parser.add_argument("--adb", default="adb", help="Path to the ADB executable")
    parser.add_argument("--magick", default="magick", help="Path to ImageMagick 7")
    parser.add_argument("--references", type=Path, default=ROOT / "private/retroid-evidence/replay-navigation",
                        help="Directory containing the supervised Retroid reference screenshots")
    parser.add_argument("--output", type=Path, default=ROOT / "private/retroid-evidence/replay-runs",
                        help="Parent directory for per-run logs and screenshots")
    parser.add_argument("--timeout", type=float, default=45, help="Seconds to wait per transition")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")

    args.output.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="run-", dir=args.output))
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[console, logging.FileHandler(output / "run.log", encoding="utf-8")],
    )
    runner = ReplayRunner(args, output)
    try:
        runner.run()
    except ReplayError as error:
        logging.error("%s: %s", runner.step, error)
        runner.save_failure()
        logging.info("Evidence: %s", output)
        return 1
    logging.info("The first replay is playing. Evidence: %s", output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
