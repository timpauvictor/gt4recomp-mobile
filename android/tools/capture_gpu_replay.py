#!/usr/bin/env python3
"""Capture a GT4-dev replay using the timed replay runner and opt-in Vulkan probes."""

import argparse
from contextlib import contextmanager
import math
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

MODES = {
    "frame": "GT4_VULKAN_GPU_FRAME_TIMING",
    "stage": "GT4_VULKAN_GPU_PASS_TIMING",
    "scene": "GT4_VULKAN_GPU_SCENE_TIMING",
    "renderpass": "GT4_VULKAN_GPU_RENDERPASS_TIMING",
    "traffic": "GT4_VULKAN_GPU_PASS_TRAFFIC",
}
PACKAGE = "io.github.moesuito.gt4localx"
DEBUG_ENV = f"/sdcard/Android/data/{PACKAGE}/files/debug.env"


@contextmanager
def timing_setting(adb, work, setting, backup_dir):
    original = backup_dir / ".gpu-debug.env.backup"
    if original.exists():
        raise ValueError(f"A previous capture left a debug settings backup at {original}")
    state = subprocess.check_output(
        [*adb, "shell", f"if test -f {DEBUG_ENV}; then printf present; fi"],
        text=True, timeout=15,
    )
    exists = state == "present"
    if exists:
        try:
            subprocess.run([*adb, "pull", DEBUG_ENV, str(original)], check=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            original.unlink(missing_ok=True)
            raise
        original.chmod(0o600)
    lines = original.read_text().splitlines() if exists else []
    lines = [line for line in lines if line.split("=", 1)[0].strip() not in MODES.values()]
    config = work / "capture.env"
    config.write_text("\n".join([*lines, setting + "=1"]) + "\n", encoding="utf-8")
    try:
        subprocess.run([*adb, "push", str(config), DEBUG_ENV], check=True, timeout=30)
        yield
    finally:
        subprocess.run([*adb, "wait-for-device"], check=True, timeout=20)
        restore = ["push", str(original), DEBUG_ENV] if exists else ["shell", "rm", "-f", DEBUG_ENV]
        subprocess.run([*adb, *restore], check=True, timeout=30)
        original.unlink(missing_ok=True)


def capture(args):
    try:
        import fcntl
    except ImportError as error:
        raise ValueError("The capture helper requires a POSIX host") from error
    adb = [args.adb, "-s", args.serial]
    runner = [sys.executable, str(args.replay_runner)]
    help_text = subprocess.check_output([*runner, "--help"], text=True, timeout=15)
    if "--display-timing" not in help_text or "--target" not in help_text:
        raise ValueError("Use the timed GT4-dev replay runner (for example, task/205-retroid-telemetry)")
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / ".gpu-replay.lock").open("w") as lock, TemporaryDirectory(prefix="gt4-gpu-replay-") as temp:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(f"Another GPU capture is using {args.output}") from error
        return capture_locked(args, adb, runner, Path(temp))


def capture_locked(args, adb, runner, work):
    if args.restart:
        subprocess.run([*adb, "shell", "input", "keyevent", "KEYCODE_HOME"], check=True, timeout=15)
        time.sleep(3)
        subprocess.run([*adb, "shell", "am", "force-stop", PACKAGE], check=True, timeout=15)
        time.sleep(12)
    remote = f"/data/misc/perfetto-traces/gt4-gpu-{uuid4().hex}.pftrace"
    trace_seconds = math.ceil(args.seconds) + 80
    template = Path(__file__).with_name("retroid_frame_capture.pbtxt").read_text()
    template = re.sub(r"(?m)^duration_ms: \d+$", f"duration_ms: {trace_seconds * 1000}", template)
    trace_config = work / "capture.pbtxt"
    trace_config.write_text(template, encoding="utf-8")

    with timing_setting(adb, work, MODES[args.mode], args.output), (
        work / "vulkan-gpu-frames.log"
    ).open("wb") as log:
        collector = subprocess.Popen(
            [*adb, "logcat", "-v", "threadtime", "-T", "1", "-s", "GT4VulkanGPUFrame:I", "GT4VulkanTiming:I"],
            stdout=log,
        )
        try:
            status = subprocess.run([*adb, "shell", "-T", "perfetto", "-D", "--txt", "-c", "-", "-o", remote],
                                    input=template, text=True, capture_output=True, timeout=35)
            status.check_returncode()
            trace_deadline = time.monotonic() + trace_seconds + 2
            command = [*runner, "--target", "dev", "--serial", args.serial, "--adb", args.adb,
                       "--magick", args.magick, "--capture-seconds", str(args.seconds),
                       "--display-timing", "--output", str(args.output)]
            if args.references:
                command.extend(["--references", str(args.references)])
            run = None
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as replay:
                for line in replay.stdout:
                    print(line, end="", flush=True)
                    if " Evidence: " in line:
                        run = Path(line.rsplit(" Evidence: ", 1)[-1].strip()).resolve()
                replay_status = replay.wait()
            if run is None or run.parent != args.output.resolve() or not run.is_dir():
                raise ValueError("The timed runner did not return a run folder under the requested output")
            telemetry = run / "telemetry"
            telemetry.mkdir(exist_ok=True)
            (telemetry / trace_config.name).write_bytes(trace_config.read_bytes())
            (telemetry / "gpu-timing-mode.txt").write_text(MODES[args.mode] + "=1\n", encoding="utf-8")
            (telemetry / "perfetto-status.txt").write_text(status.stdout + status.stderr, encoding="utf-8")
            time.sleep(max(0, trace_deadline - time.monotonic()))
            subprocess.run([*adb, "wait-for-device"], check=True, timeout=20)
            temporary_trace = telemetry / ".scheduling.perfetto-trace.part"
            subprocess.run([*adb, "pull", remote, str(temporary_trace)], check=True, timeout=180)
            if temporary_trace.stat().st_size == 0:
                raise ValueError("Perfetto returned an empty trace")
            temporary_trace.replace(telemetry / "scheduling.perfetto-trace")
            subprocess.run([*adb, "shell", "rm", remote], check=True, timeout=15)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"{error} (device trace path: {remote})") from error
        finally:
            if collector.poll() is None:
                collector.terminate()
            collector.wait(timeout=10)
        log.flush()
        (telemetry / "vulkan-gpu-frames.log").write_bytes(Path(log.name).read_bytes())
    print(f"GPU capture saved in {run}")
    return replay_status, run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--replay-runner", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("private/retroid-evidence/replay-runs"))
    parser.add_argument("--references", type=Path)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--magick", default="magick")
    parser.add_argument("--trace-processor", help="Generate GPU reports after capture using this executable")
    parser.add_argument("--restart", action="store_true", help="Close GT4-dev before starting the benchmark")
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be positive and finite")
    try:
        status, run = capture(args)
        if status == 0 and args.trace_processor:
            from analyze_gpu_capture import generate_reports
            generate_reports(run, args.trace_processor)
        return status
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f"GPU capture failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
