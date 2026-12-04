"""Read-only Android telemetry probes for the replay harness."""

from datetime import datetime, timezone
import json
import math
import shlex
import subprocess
import threading
import time


# One shell invocation per sample, with paths as section headers. Permission
# errors go to the same file as the readings so absence is distinguishable
# from a real zero. Do not poll expensive Android services in the timed window.
SAMPLE_SCRIPT = r'''
read_files() {
    for file in "$@"; do
        printf '\n--- %s ---\n' "$file"
        if [ -e "$file" ]; then
            toybox cat "$file" 2>&1
        else
            printf 'Unavailable\n'
        fi
    done
}
read_files /proc/uptime /proc/stat /proc/meminfo /proc/pressure/cpu /proc/pressure/memory
read_files /proc/"$1"/stat /proc/"$1"/status /proc/"$1"/schedstat /proc/"$1"/io
for task in /proc/"$1"/task/[0-9]*; do
    read_files "$task/stat" "$task/schedstat"
done
for policy in /sys/devices/system/cpu/cpufreq/policy*; do
    read_files "$policy/scaling_cur_freq"
done
for zone in /sys/class/thermal/thermal_zone*; do
    read_files "$zone/type" "$zone/temp"
done
for gpu in /sys/class/devfreq/*gpu* /sys/class/devfreq/*mali* /sys/class/devfreq/*[0-9].mali; do
    read_files "$gpu/cur_freq" "$gpu/load"
done
'''


class Telemetry:
    def __init__(self, adb_args, output, package, pid):
        self.adb_args = adb_args
        self.output = output / "telemetry"
        self.package = package
        self.pid = pid
        self.output.mkdir()
        self.stop_sampling = threading.Event()
        self.worker = None
        self.trace_worker = None

    def capture(self, filename, *arguments):
        start = time.monotonic()
        wall_time = datetime.now(timezone.utc).isoformat()
        returncode = None
        error = ""
        stdout = b""
        try:
            result = subprocess.run(
                [*self.adb_args, *arguments], capture_output=True, timeout=8, check=False
            )
            stdout = result.stdout
            error = result.stderr.decode(errors="replace")
            returncode = result.returncode
        except subprocess.TimeoutExpired as failure:
            stdout = failure.stdout or b""
            error = f"Probe timed out. {(failure.stderr or b'').decode(errors='replace')}"
        except OSError as failure:
            error = str(failure)
        (self.output / filename).write_bytes(stdout)
        with (self.output / "probes.jsonl").open("a", encoding="utf-8") as manifest:
            manifest.write(json.dumps({
                "file": filename,
                "command": list(arguments),
                "utc": wall_time,
                "host_monotonic": start,
                "elapsed_seconds": round(time.monotonic() - start, 6),
                "returncode": returncode,
                "stderr": error,
            }) + "\n")

    def snapshot(self, phase):
        probes = {
            "battery": ("battery",),
            "thermal": ("thermalservice",),
            "power": ("power",),
            "memory": ("meminfo", self.pid),
            "display": ("display",),
            "surface-layers": ("SurfaceFlinger", "--list"),
            "gfxinfo": ("gfxinfo", self.package, "framestats"),
        }
        for name, arguments in probes.items():
            self.capture(f"{phase}-{name}.txt", "shell", "dumpsys", "-t", "2", *arguments)

    def before(self):
        self.capture(
            "device.txt", "shell",
            "for prop in ro.product.model ro.soc.model ro.board.platform "
            "ro.build.fingerprint ro.build.version.sdk; do "
            'printf "%s=" "$prop"; getprop "$prop"; done; uname -a',
        )
        self.capture("package.txt", "shell", "dumpsys", "-t", "2", "package", self.package)
        self.snapshot("before")

    def start(self, trace_seconds=None):
        self.worker = threading.Thread(target=self.sample, name="retroid-telemetry")
        self.worker.start()
        if trace_seconds is not None:
            self.trace_worker = threading.Thread(
                target=self.trace, args=(math.ceil(trace_seconds),), name="retroid-perfetto"
            )
            self.trace_worker.start()

    def trace(self, seconds):
        with (self.output / "scheduling.perfetto-trace").open("wb") as output:
            with (self.output / "perfetto-status.txt").open("w", encoding="utf-8") as status:
                try:
                    result = subprocess.run(
                        [*self.adb_args, "exec-out", "perfetto", "-o", "-", "-t", f"{seconds}s",
                         "-b", "64mb", "sched/sched_switch", "sched/sched_waking", "power/cpu_frequency",
                         "power/cpu_idle", "gfx", "view"],
                        stdout=output, stderr=subprocess.PIPE, timeout=seconds + 15, check=False,
                    )
                    status.write(f"Exit {result.returncode}\n")
                    status.write(result.stderr.decode(errors="replace"))
                except (OSError, subprocess.TimeoutExpired) as error:
                    status.write(f"Perfetto capture failed: {error}\n")

    def sample(self):
        index = 0
        while not self.stop_sampling.is_set():
            start = time.monotonic()
            # Positional parameter is the numeric PID validated by the harness.
            self.capture(
                f"sample-{index:04d}.txt", "shell", "sh", "-c",
                shlex.quote(SAMPLE_SCRIPT), "retroid-sample", self.pid,
            )
            index += 1
            self.stop_sampling.wait(max(0, 1.0 - (time.monotonic() - start)))

    def stop(self):
        self.stop_sampling.set()

    def wait(self):
        if self.worker is not None:
            self.worker.join()
        if self.trace_worker is not None:
            self.trace_worker.join()

    def after(self):
        self.wait()
        self.snapshot("after")
        self.capture(
            "game-process-logcat.txt", "logcat", "-d", "-v", "threadtime", f"--pid={self.pid}",
        )
        self.capture(
            "system-performance-logcat.txt", "logcat", "-d", "-t", "1000", "-v", "threadtime",
            "-s", "SurfaceFlinger", "thermalservice", "ThermalEngine", "AudioFlinger", "AudioTrack",
        )
