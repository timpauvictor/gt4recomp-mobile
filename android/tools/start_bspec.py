#!/usr/bin/env python3
"""Run a Ford Mustang B-Spec race on the Retroid and capture presentation timing."""

import argparse
import json
import logging
import math
from pathlib import Path
import shlex
import subprocess
import tempfile
import time
import unicodedata

from start_replay import CHECKPOINTS, PACKAGE, ROOT, SCREEN_WIDTH, ReplayError, ReplayRunner, crop, distance

DEV_PACKAGE = "io.github.moesuito.gt4localx"
WORLD_CIRCUITS = (
    ("Nürburgring Nordschleife", "Nürburgring"),
    ("Mazda Raceway Laguna Seca", "Laguna Seca"),
    ("Tsukuba Circuit", "Tsukuba"),
    ("Fuji Speedway 90's", "FISCO 90's"),
    ("Infineon Raceway – Sports Car Course", "Infineon SP"),
    ("Twin Ring Motegi – West Short Course", "Motegi West"),
    ("Twin Ring Motegi Super Speedway", "Motegi Super"),
    ("Suzuka Circuit East Course", "Suzuka East"),
)
MENU_CHECKS = {
    "arcade selected": ("03.png", (535, 553, 812, 594), 37),
    "single race": ("04-arcade.png", (82, 700, 1245, 732), 21),
    "single race icon": ("04-arcade.png", (221, 93, 363, 205), 28),
    "world circuits": ("05-track.png", (141, 125, 563, 197), 44),
    "car selection": ("07-tsukuba.png", (93, 74, 491, 104), 25),
    "ford selected": ("08-manufacturers.png", (277, 169, 458, 235), 29),
    "ford lineup": ("09-ford.png", (527, 626, 808, 664), 28),
    "mustang": ("10-mustang.png", (455, 627, 875, 661), 28),
    "color": ("11-color.png", (470, 630, 850, 663), 32),
    "options": ("12-difficulty.png", (518, 164, 850, 199), 23),
    "a-spec": ("13-grid.png", (454, 699, 885, 738), 22),
    "b-spec": ("14-bspec.png", (454, 699, 885, 738), 22),
    "a-spec cursor": ("13-grid.png", (350, 624, 380, 650), 20),
    "b-spec cursor": ("14-bspec.png", (509, 624, 540, 650), 20),
    "grid headset": ("13-grid.png", (478, 595, 493, 615), 16),
    "racing": ("15-running.png", (396, 32, 941, 124), 24),
    "results": ("19-finish-check.png", (571, 627, 763, 667), 24),
}


def normalized(value):
    return "".join(char for char in unicodedata.normalize("NFKD", value.casefold())
                   if char.isalnum())


def track_number(value):
    for number, names in enumerate(WORLD_CIRCUITS, 1):
        if normalized(value) in {str(number), *(normalized(name) for name in names)}:
            return number
    raise argparse.ArgumentTypeError("Unknown World Circuit. Use --list-tracks for names and indices.")


def selected_thumbnail(rgb):
    # Selected cards have an orange strip below their thumbnail, even when the carousel scrolls.
    row = crop(rgb, (0, 658, SCREEN_WIDTH, 659))
    orange = [x for x in range(20, SCREEN_WIDTH - 20)
              if row[x * 3] > 130 and row[x * 3] - row[x * 3 + 1] > 22
              and row[x * 3 + 1] - row[x * 3 + 2] > 22]
    # Bright scenery beside the carousel can contribute isolated orange pixels.
    sections = []
    for x in orange:
        if not sections or x - sections[-1][-1] > 12:
            sections.append([])
        sections[-1].append(x)
    tiles = [section for section in sections
             if len(section) >= 170 and 200 <= section[-1] - section[0] <= 233]
    if len(tiles) != 1:
        return None
    tile = tiles[0]
    center = (tile[0] + tile[-1]) // 2
    return crop(rgb, (center - 77, 553, center + 77, 602))


def presentation_rows(output):
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 3 and all(field.isdecimal() for field in fields):
            desired, actual, ready = map(int, fields)
            if 0 < actual < (1 << 63) - 1:
                yield actual, (desired, actual, ready)


class BSpecRunner(ReplayRunner):
    def __init__(self, args, output):
        super().__init__(args, output)
        self.args = args
        self.package = DEV_PACKAGE if args.target == "dev" else PACKAGE
        self.courses = []

    def has_activity(self, name):
        package, _, activity = self.foreground().partition("/")
        return package == self.package and activity.rsplit(".", 1)[-1] == name

    def on_game(self):
        return self.has_activity("GameActivity")

    def load_templates(self):
        try:
            for label, (filename, rectangle, _) in MENU_CHECKS.items():
                self.templates[label] = crop(self.decode((self.args.bspec_references / filename).read_bytes()), rectangle)
            for label in ("play", "title", "opening credit"):
                filename, rectangle, _ = CHECKPOINTS[label]
                self.templates[label] = crop(self.decode((self.references / filename).read_bytes()), rectangle)
            for number in range(1, len(WORLD_CIRCUITS) + 1):
                path = self.args.bspec_references / "world-inventory" / f"{number}.png"
                thumbnail = selected_thumbnail(self.decode(path.read_bytes()))
                if thumbnail is None:
                    raise ReplayError(f"Reference lacks a selected World Circuit: {path}")
                self.courses.append(thumbnail)
        except OSError as error:
            raise ReplayError(f"Could not read the Retroid reference set: {error}") from error

    def matches(self, label, rgb):
        checks = MENU_CHECKS if label in MENU_CHECKS else CHECKPOINTS
        _, rectangle, tolerance = checks[label]
        region = crop(rgb, rectangle)
        if label in ("a-spec", "b-spec") and max(region) < 120:
            # The loading overlay dims a copy of the footer before inputs are accepted.
            return False
        return distance(self.templates[label], region) <= tolerance

    def confirm(self):
        self.key("W", long=True)

    def grid_highlights(self, mode, rgb):
        # Android's gesture bar can cover the footer while the race grid is live.
        return self.matches(mode, rgb) or (
            self.matches("grid headset", rgb) and self.matches(f"{mode} cursor", rgb)
        )

    def screenshot(self, name):
        (self.output / f"{name}.png").write_bytes(self.last_screen)

    def open_title(self):
        if self.adb("get-state").strip() != b"device":
            raise ReplayError("The selected Android device is not authorized")
        self.load_templates()
        existing = self.shell("pidof", f"{self.package}:game", check=False)
        if existing or self.on_game():
            if not self.args.restart:
                raise ReplayError("Game already running. Close it first or pass --restart.")
            self.shell("am", "force-stop", self.package)
            time.sleep(6)
        # Resolve after stopping the game. The active launcher alias can change with the game state.
        activity = self.shell("cmd", "package", "resolve-activity", "--brief", "-a",
                              "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER",
                              self.package).splitlines()
        if not activity or not activity[-1].startswith(f"{self.package}/"):
            raise ReplayError(f"No launcher found for {self.package}")
        entry = activity[-1]
        if entry.endswith(".GameActivity"):
            entry = f"{self.package}/io.github.moesuito.gt4recomp.LaunchGateActivity"
        self.shell("am", "start", "-W", "-n", entry)
        try:
            self.wait("launcher Play button", lambda: self.matches("play", self.screen()), timeout=8)
        except ReplayError:
            # Some dev launchers route a stale Resume shortcut into an empty GameActivity.
            if not self.args.restart or not self.on_game():
                raise
            self.shell("am", "force-stop", self.package)
            time.sleep(6)
            self.shell("am", "start", "-W", "-n",
                       f"{self.package}/io.github.moesuito.gt4recomp.LaunchGateActivity")
            self.checkpoint("play")
        if not self.has_activity("MainActivity"):
            raise ReplayError("Expected the selected package's launcher")
        self.shell("input", "tap", "250", "600")
        self.wait("game activity", self.on_game)
        self.wait_for_title()

    def selected_track(self):
        rgb = self.screen()
        thumb = selected_thumbnail(rgb)
        if thumb is None:
            return None
        scores = sorted((distance(thumb, ref), index)
                        for index, ref in enumerate(self.courses, 1))
        if scores[0][0] > 22 or scores[1][0] - scores[0][0] < 5:
            return None
        return scores[0][1]

    def choose_track(self):
        index = self.wait("recognized World Circuit", self.selected_track)
        while index != self.args.track:
            next_index = index + (1 if index < self.args.track else -1)
            direction = "DPAD_RIGHT" if index < self.args.track else "DPAD_LEFT"
            label = f"World Circuit {next_index}: {WORLD_CIRCUITS[next_index - 1][0]}"
            for attempt in range(3):
                self.key(direction)
                try:
                    self.wait(label, lambda: self.selected_track() == next_index, timeout=4)
                    break
                except ReplayError:
                    if attempt == 2 or self.selected_track() != index:
                        raise
            index = next_index
        self.screenshot("track")

    def stage_race(self):
        self.checkpoint("arcade selected")
        self.confirm()
        # Android can cover the mode footer with the gesture bar after a restart.
        self.stage("single race", lambda rgb: self.matches("single race", rgb)
                   or self.matches("single race icon", rgb))
        self.confirm()
        self.checkpoint("world circuits")
        self.confirm()
        self.choose_track()
        self.confirm()
        self.checkpoint("car selection")
        self.confirm()
        self.checkpoint("ford selected")
        self.confirm()
        self.checkpoint("ford lineup")
        for _ in range(2):
            self.key("DPAD_RIGHT")
            time.sleep(0.35)
        self.checkpoint("mustang")
        self.screenshot("car")
        self.confirm()
        self.checkpoint("color")
        self.confirm()
        self.checkpoint("options")
        self.confirm()
        self.stage("a-spec", lambda rgb: self.grid_highlights("a-spec", rgb))
        # The footer is drawn before the grid accepts input. Recheck it after each move.
        for _ in range(3):
            time.sleep(0.8)
            self.key("DPAD_RIGHT")
            try:
                self.wait("B-Spec: Director's Mode",
                          lambda: self.grid_highlights("b-spec", self.screen()), timeout=2)
                self.screenshot("grid")
                return
            except ReplayError:
                if not self.grid_highlights("a-spec", self.screen()):
                    raise
        raise ReplayError("The grid did not accept the B-Spec selection")

    def mark(self, label):
        marker = f"{self.output.name}:{label}"
        self.shell("log", "-t", "GT4BSPEC", marker)
        entries = self.shell("logcat", "-d", "-v", "monotonic", "-s", "GT4BSPEC").splitlines()
        line = next((line for line in reversed(entries) if line.endswith(f": {marker}")), None)
        if line is None:
            logging.warning("Could not read Android timing marker %s", label)
        else:
            with (self.output / "markers.log").open("a", encoding="utf-8") as output:
                output.write(line + "\n")

    def capture_race(self, pid):
        layers = self.shell("dumpsys", "SurfaceFlinger", "--list").splitlines()
        layer = next((line for line in layers if self.package + "/" in line
                      and "SurfaceView" in line and "(BLAST)" in line), None)
        if layer is None:
            raise ReplayError("Game SurfaceView presentation layer not found")

        def latency():
            return self.shell("dumpsys", "SurfaceFlinger", "--latency", shlex.quote(layer))

        initial = latency()
        refresh = initial.partition("\n")[0].strip()
        if not refresh.isdecimal() or int(refresh) <= 0:
            raise ReplayError("SurfaceFlinger did not return the game layer's refresh interval")
        (self.output / "surfaceflinger-refresh-ns.txt").write_text(refresh + "\n")
        before = max(dict(presentation_rows(initial)), default=0)
        frames = {}
        self.step = "starting B-Spec"
        started = False
        self.mark("director_selected")
        self.confirm()
        deadline = time.monotonic() + self.args.race_timeout
        startup_deadline = time.monotonic() + self.timeout
        screen_due = 0
        capture_end = None
        try:
            while time.monotonic() < deadline:
                if self.shell("pidof", f"{self.package}:game", check=False) != pid or not self.on_game():
                    raise ReplayError("The game process changed or lost focus during the race")
                frames.update((stamp, row) for stamp, row in presentation_rows(latency()) if stamp > before)
                now = time.monotonic()
                if now >= screen_due:
                    rgb = self.screen()
                    if not started and self.matches("racing", rgb):
                        started = True
                        self.step = "waiting for B-Spec Results"
                        self.mark("race_view_visible")
                        self.screenshot("race-start")
                        if self.args.capture_seconds is not None:
                            capture_end = now + self.args.capture_seconds
                    if started and self.matches("results", rgb):
                        self.mark("results_visible")
                        self.screenshot("results")
                        if len(frames) < 2:
                            raise ReplayError("Results appeared but presentation timing was unavailable")
                        return
                    screen_due = now + 2
                if capture_end is not None and now >= capture_end:
                    self.screen()
                    self.mark("capture_window_complete")
                    self.screenshot("race-window-end")
                    if len(frames) < 2:
                        raise ReplayError("The capture window ended without presentation timings")
                    return
                if not started and now >= startup_deadline:
                    raise ReplayError("The B-Spec broadcast view never appeared")
                time.sleep(0.55)
            raise ReplayError("Timed out waiting for B-Spec Results")
        finally:
            (self.output / "present-times-ns.txt").write_text(
                "".join(f"{stamp}\n" for stamp in sorted(frames)))
            with (self.output / "surfaceflinger-frame-times.tsv").open("w") as timing:
                timing.write("desired_present_ns\tactual_present_ns\tframe_ready_ns\n")
                for stamp in sorted(frames):
                    timing.write("\t".join(map(str, frames[stamp])) + "\n")

    def run(self):
        self.open_title()
        pid = self.shell("pidof", f"{self.package}:game")
        if not pid.isdecimal():
            raise ReplayError("Expected exactly one game process")
        self.stage_race()
        if self.args.stage_only:
            return
        (self.output / "run.json").write_text(json.dumps({
            "track": WORLD_CIRCUITS[self.args.track - 1][0], "track_index": self.args.track,
            "car": "Ford Mustang GT '05", "package": self.package, "pid": int(pid),
            "capture_seconds": self.args.capture_seconds,
        }, indent=2) + "\n")
        with (self.output / "game.log").open("wb") as log:
            self.mark("profiling_started")
            command = [*self.adb_args, "logcat", "-T", "1", "-v", "monotonic",
                       "--pid=" + pid, "-s", "GT4Recomp-game", "GT4VulkanTiming"]
            with subprocess.Popen(command, stdout=log) as collector:
                try:
                    self.capture_race(pid)
                finally:
                    collector.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-tracks", action="store_true", help="List the verified World Circuits in carousel order")
    parser.add_argument("--track", type=track_number, help="World Circuit name or 1-based index from --list-tracks")
    parser.add_argument("--serial", help="ADB device serial")
    parser.add_argument("--target", choices=("dev", "stable"), default="dev")
    parser.add_argument("--restart", action="store_true", help="Close an existing session of the selected package")
    capture = parser.add_mutually_exclusive_group()
    capture.add_argument("--stage-only", action="store_true", help="Stop with Director's Mode highlighted at the grid")
    capture.add_argument("--capture-seconds", type=float, help="End capture this many seconds after the race view appears")
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--magick", default="magick")
    parser.add_argument("--references", type=Path, default=ROOT / "private/retroid-evidence/replay-navigation")
    parser.add_argument("--bspec-references", type=Path, default=ROOT / "private/retroid-evidence/bspec-research")
    parser.add_argument("--output", type=Path, default=ROOT / "private/retroid-evidence/bspec-runs")
    parser.add_argument("--timeout", type=float, default=45, help="Seconds allowed for a menu transition")
    parser.add_argument("--race-timeout", type=float, default=1800, help="Seconds allowed to reach Results")
    args = parser.parse_args()
    if args.list_tracks:
        for index, names in enumerate(WORLD_CIRCUITS, 1):
            print(f"{index}. {names[0]}")
        return 0
    if args.serial is None or args.track is None:
        parser.error("--serial and --track are required to run a race")
    if not all(math.isfinite(value) and value > 0 for value in (args.timeout, args.race_timeout)):
        parser.error("Timeouts must be positive and finite")
    if args.capture_seconds is not None and not 0 < args.capture_seconds <= args.race_timeout:
        parser.error("--capture-seconds must be positive and at most --race-timeout")

    args.output.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="run-", dir=args.output))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(output / "run.log", encoding="utf-8")])
    runner = BSpecRunner(args, output)
    try:
        runner.run()
    except (ReplayError, OSError) as error:
        logging.error("%s: %s", runner.step, error)
        runner.save_failure()
        logging.info("Evidence: %s", output)
        return 1
    logging.info("Evidence: %s", output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
