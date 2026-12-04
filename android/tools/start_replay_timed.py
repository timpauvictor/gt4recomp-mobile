#!/usr/bin/env python3
"""Start a GT4 replay on the Retroid using verified ADB screen transitions."""

import argparse
import json
import logging
import math
from pathlib import Path
import re
import shlex
import struct
import subprocess
import tempfile
import time

from analyze_replay_runs import summarize
from replay_run_archive import configured_destination, rotate_runs
from retroid_telemetry import Telemetry


ROOT = Path(__file__).resolve().parents[2]
ACTIVITY_NAMESPACE = "io.github.moesuito.gt4recomp"
PACKAGES = {"retail": ACTIVITY_NAMESPACE, "dev": "io.github.moesuito.gt4localx"}
SHARED_REFERENCES = ROOT / "private/retroid-evidence/replay-navigation"
DEV_REFERENCES = ROOT / "private/retroid-evidence/replay-navigation-dev"
SCREEN_WIDTH, SCREEN_HEIGHT = 1334, 750
REPLAY_ROW_HEIGHT = 128
ROW_CHECKPOINTS = {"entry thumbnail", "replay identity", "entry focus"}
REPORT_START = "[perf] manual interval started (F7)"
REPORT_END = "[perf] manual (F8):"
REPORT_TOTALS = "[perf] audio frames/frame:"

# Rectangles enclose stable UI details, avoiding the optional Android HUD.
CHECKPOINTS = {
    "play": ("01-launcher.png", (207, 583, 294, 616), 18),
    "title": ("02-title.png", (515, 140, 810, 277), 29),
    "opening credit": ("09-opening-credit.png", (450, 315, 889, 421), 21),
    "theater label": ("03-replay-theater-highlighted.png", (508, 555, 828, 586), 40),
    "theater": ("04-replay-list.png", (83, 22, 376, 67), 17),
    "replay tab": ("04-replay-list.png", (155, 236, 198, 287), 20),
    "entry thumbnail": ("04-replay-list.png", (320, 99, 480, 116), 28),
    "replay identity": ("04-replay-list.png", (525, 102, 780, 153), 16),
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
        self.target = args.target
        self.package = PACKAGES[self.target]
        self.magick = args.magick
        self.references = args.references or (DEV_REFERENCES if self.target == "dev" else SHARED_REFERENCES)
        self.timeout = args.timeout
        self.capture_seconds = args.capture_seconds
        self.display_timing = args.display_timing
        self.telemetry_enabled = args.telemetry
        self.perfetto = args.perfetto
        self.telemetry = None
        self.replay_row = args.replay_row or (2 if self.target == "dev" else 1)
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
        if self.target == "dev" and not (self.references / "04-replay-list.png").is_file():
            raise ReplayError(f"Capture the dev replay list as {self.references / '04-replay-list.png'} first")
        images = {}
        for name, (filename, _, _) in CHECKPOINTS.items():
            if filename not in images:
                path = self.references / filename
                if not path.is_file():
                    if self.target == "dev":
                        path = SHARED_REFERENCES / filename
                    if name == "opening credit" and not path.is_file():
                        continue
                try:
                    images[filename] = self.decode(path.read_bytes())
                except OSError as error:
                    raise ReplayError(f"Could not read reference screenshot {path}: {error}") from error
            self.templates[name] = crop(images[filename], self.checkpoint_rectangle(name))

    def checkpoint_rectangle(self, name):
        if name == "playback action" and self.target == "dev":
            # The footer scrolls. The dev profile shows the highlighted play button without a HUD over it.
            return 1197, 116, 1257, 154
        _, (left, top, right, bottom), _ = CHECKPOINTS[name]
        if name in ROW_CHECKPOINTS:
            offset = (self.replay_row - 1) * REPLAY_ROW_HEIGHT
            return left, top + offset, right, bottom + offset
        return left, top, right, bottom

    def screen(self):
        screenshot = self.adb("exec-out", "screencap", "-p")
        if screenshot.startswith(b"\x89PNG\r\n\x1a\n"):
            self.last_screen = screenshot
        return self.decode(screenshot)

    def matches(self, name, rgb):
        _, _, tolerance = CHECKPOINTS[name]
        score = distance(self.templates[name], crop(rgb, self.checkpoint_rectangle(name)))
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

    def on_activity(self, name):
        package, _, activity = self.foreground().partition("/")
        if activity.startswith("."):
            activity = package + activity
        return package == self.package and activity == f"{ACTIVITY_NAMESPACE}.{name}"

    def on_game(self):
        return self.on_activity("GameActivity")

    def game_pid(self):
        return self.shell("pidof", f"{self.package}:game", check=False)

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

    def capture_performance(self):
        pid = self.game_pid()
        if not pid.isdecimal():
            raise ReplayError(f"Expected one game process, found {pid!r}")

        def game_log():
            return self.adb("logcat", "-d", "-v", "threadtime", f"--pid={pid}", "-s", "GT4Recomp-game")

        def tap_report():
            if not self.on_game() or self.game_pid() != pid:
                raise ReplayError("The game session changed during performance capture")
            self.shell("input", "tap", "45", "45")

        def wait_for_marker(step, marker, earlier, *, complete=None):
            def fresh_log():
                logs = game_log()
                lines = logs.splitlines()
                for index in range(len(lines) - 1, -1, -1):
                    if marker in lines[index]:
                        if lines[index] in earlier:
                            return None
                        if complete is None or any(complete in line for line in lines[index + 1:]):
                            return logs
                        return None
                return None

            return self.wait(step, fresh_log)

        self.step = "starting the F7 performance capture"
        startup = game_log()
        (self.output / "game-start-logcat.txt").write_bytes(startup)
        before = set(startup.splitlines())
        layer = self.presentation_layer() if self.display_timing else None
        earlier_presents = self.present_times(layer) if layer else set()
        start = time.monotonic()
        tap_report()
        wait_for_marker("F7 performance interval to start", REPORT_START.encode(), before)
        logging.info("Capturing %.1f seconds of replay performance", self.capture_seconds)
        if self.telemetry:
            self.telemetry.start(self.capture_seconds if self.perfetto else None)
        try:
            deadline = start + self.capture_seconds
            if layer:
                self.capture_present_times(layer, earlier_presents, deadline)
            else:
                time.sleep(max(0, deadline - time.monotonic()))
        finally:
            if self.telemetry:
                self.telemetry.stop()
            self.step = "ending the F8 performance capture"
            tap_report()
        logs = wait_for_marker(
            "fresh F8 performance report", REPORT_END.encode(), before, complete=REPORT_TOTALS.encode()
        )
        (self.output / "game-logcat.txt").write_bytes(logs)
        lines = logs.decode(errors="replace").splitlines()
        logging.info("%s", next(line.split(REPORT_END, 1)[1].strip()
                               for line in reversed(lines) if REPORT_END in line))
        if self.telemetry:
            self.telemetry.after()
        self.verify_playback()

    def presentation_layer(self):
        prefix = f"SurfaceView[{self.package}/{ACTIVITY_NAMESPACE}.GameActivity](BLAST)#"
        layers = self.shell("dumpsys", "SurfaceFlinger", "--list").splitlines()
        matching = [layer for layer in layers if layer.startswith(prefix)]
        if len(matching) != 1:
            raise ReplayError(f"Expected one game SurfaceFlinger layer, found {len(matching)}")
        return matching[0]

    def present_times(self, layer):
        lines = self.shell("dumpsys", "SurfaceFlinger", "--latency", shlex.quote(layer)).splitlines()
        timestamps = set()
        for line in lines[1:]:
            fields = line.split()
            if len(fields) == 3 and fields[1].isdecimal():
                actual_present = int(fields[1])
                if 0 < actual_present < (1 << 63) - 1:
                    timestamps.add(actual_present)
        return timestamps

    def capture_present_times(self, layer, earlier, deadline):
        timestamps = set()
        cutoff = max(earlier, default=0)
        while True:
            timestamps.update(stamp for stamp in self.present_times(layer) if stamp > cutoff)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # The device retains 128 timestamps. Poll within that window at 60 Hz.
            time.sleep(min(1.0, remaining))
        (self.output / "present-times-ns.txt").write_text(
            f"# Actual present timestamps (ns) for {layer}\n"
            + "".join(f"{stamp}\n" for stamp in sorted(timestamps)),
            encoding="utf-8",
        )
        logging.info("Saved %s SurfaceFlinger presentation timestamps", len(timestamps))
        if not timestamps:
            raise ReplayError("SurfaceFlinger produced no actual presentation timestamps")

    def run(self):
        if self.adb("get-state").strip() != b"device":
            raise ReplayError("The selected Android device is not authorized")
        launcher = self.shell(
            "cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.MAIN",
            "-c", "android.intent.category.LAUNCHER", self.package,
        ).splitlines()
        if not launcher or not launcher[-1].startswith(f"{self.package}/"):
            raise ReplayError(f"{self.package} is not installed or has no launcher activity")
        if self.game_pid() or self.on_game():
            raise ReplayError("A GT4Recomp game session is already running. Close it in the launcher first.")

        logging.info("Targeting %s (%s), replay row %s", self.target, self.package, self.replay_row)
        self.load_templates()
        self.step = "opening the GT4Recomp launcher"
        self.shell("am", "start", "-W", "-a", "android.intent.action.MAIN",
                   "-c", "android.intent.category.LAUNCHER", "-n", launcher[-1])
        self.checkpoint("play")
        if not self.on_activity("MainActivity"):
            raise ReplayError("Expected GT4Recomp launcher to be in the foreground")
        self.shell("input", "tap", "250", "600")
        self.wait("game activity", self.on_game)

        if self.telemetry_enabled:
            pid = self.game_pid()
            if not pid.isdecimal():
                raise ReplayError(f"Expected one game process, found {pid!r}")
            self.telemetry = Telemetry(self.adb_args, self.output, self.package, pid)
            self.telemetry.before()
        self.wait_for_title()
        self.step = "navigating the title menu"
        self.select_theater()
        self.key("W", long=True)
        self.stage(
            "Replay Theater Replay tab",
            lambda rgb: self.matches("theater", rgb) and self.matches("replay tab", rgb),
        )
        entry = self.screen()
        if not self.matches("entry thumbnail", entry):
            raise ReplayError(f"Replay row {self.replay_row} is missing or its thumbnail differs from the reference")
        if (self.target == "dev" or self.replay_row != 1) and not self.matches("replay identity", entry):
            raise ReplayError(f"Replay row {self.replay_row} differs from the reference")
        evidence_name = "first-entry.png" if self.replay_row == 1 else "selected-entry.png"
        (self.output / evidence_name).write_bytes(self.last_screen)

        self.key("DPAD_RIGHT")
        for _ in range(self.replay_row - 1):
            time.sleep(0.45)
            self.key("DPAD_DOWN")
        self.checkpoint("entry focus")
        self.key("W", long=True)
        self.key("DPAD_RIGHT")
        self.checkpoint("playback action")
        self.key("W", long=True)
        self.verify_playback()
        (self.output / "playback.png").write_bytes(self.last_screen)
        if self.capture_seconds is not None:
            self.capture_performance()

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
    parser.add_argument("--target", choices=PACKAGES, default="retail", help="Installed app (default: retail)")
    parser.add_argument("--replay-row", type=int, choices=range(1, 5), help="Visible replay row (default: retail 1, dev 2)")
    parser.add_argument("--adb", default="adb", help="Path to the ADB executable")
    parser.add_argument("--magick", default="magick", help="Path to ImageMagick 7")
    parser.add_argument("--references", type=Path, help="Override the target's reference screenshot directory")
    parser.add_argument("--output", type=Path, default=ROOT / "private/retroid-evidence/replay-runs",
                        help="Parent directory for per-run logs and screenshots")
    parser.add_argument("--timeout", type=float, default=45, help="Seconds to wait per transition")
    parser.add_argument("--capture-seconds", type=float, help="Capture an F7/F8 report during replay playback")
    parser.add_argument("--display-timing", action="store_true", help="Also collect Android presentation timestamps")
    parser.add_argument("--telemetry", action="store_true", help="Save device and process telemetry alongside F7/F8")
    parser.add_argument("--perfetto", action="store_true", help="Also save an Android scheduling and graphics trace")
    parser.add_argument("--archive-dir", type=Path, default=configured_destination(),
                        help="NAS folder for completed runs beyond the newest ten")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.capture_seconds is not None and (not math.isfinite(args.capture_seconds) or args.capture_seconds <= 0):
        parser.error("--capture-seconds must be positive")
    if args.display_timing and args.capture_seconds is None:
        parser.error("--display-timing requires --capture-seconds")
    if args.telemetry and args.capture_seconds is None:
        parser.error("--telemetry requires --capture-seconds")
    if args.perfetto and not args.telemetry:
        parser.error("--perfetto requires --telemetry")

    args.output.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="run-", dir=args.output))
    in_progress = output / ".in-progress"
    in_progress.touch()
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[console, logging.FileHandler(output / "run.log", encoding="utf-8")],
    )
    runner = ReplayRunner(args, output)
    status = 0
    try:
        runner.run()
    except ReplayError as error:
        logging.error("%s: %s", runner.step, error)
        runner.save_failure()
        logging.info("Evidence: %s", output)
        status = 1
    else:
        logging.info("Replay row %s is playing. Evidence: %s", runner.replay_row, output)
    if runner.telemetry:
        runner.telemetry.stop()
        runner.telemetry.wait()
    (output / "summary.json").write_text(json.dumps(summarize(output), indent=2) + "\n", encoding="utf-8")
    (output / "run-metadata.json").write_text(json.dumps({
        "target": runner.target,
        "replay_row": runner.replay_row,
        "capture_seconds": args.capture_seconds,
        "display_timing": args.display_timing,
        "telemetry": args.telemetry,
        "perfetto": args.perfetto,
        "success": status == 0,
    }, indent=2) + "\n", encoding="utf-8")
    in_progress.unlink()
    if args.archive_dir is not None:
        try:
            for archived in rotate_runs(args.output, args.archive_dir):
                logging.info("Archived %s", archived)
        except OSError as error:
            logging.error("Rotation stopped. Unarchived records remain local: %s", error)
            status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(main())
