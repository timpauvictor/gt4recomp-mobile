#!/usr/bin/env python3
"""Summarize live replay-run directories and NAS archives without extracting them."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import statistics
import tarfile


@contextmanager
def run_files(path):
    if path.is_dir():
        def read(name):
            return (path / name).read_text(encoding="utf-8", errors="replace")
        yield read, [str(item.relative_to(path)) for item in path.glob("telemetry/sample-*.txt")]
        return

    with tarfile.open(path, "r:gz") as archive:
        members = {}
        for member in archive.getmembers():
            _, separator, name = member.name.partition("/")
            if separator and member.isfile():
                members[name] = member

        def read(name):
            if name not in members:
                raise FileNotFoundError(name)
            with archive.extractfile(members[name]) as source:
                return source.read().decode(errors="replace")

        yield read, sorted(name for name in members if re.fullmatch(r"telemetry/sample-\d+\.txt", name))


def read_optional(read, name):
    try:
        return read(name)
    except FileNotFoundError:
        return ""


def find_number(pattern, text, parse=float):
    matches = re.findall(pattern, text)
    return parse(matches[-1]) if matches else None


def display_stats(contents):
    stamps = sorted({int(line) for line in contents.splitlines() if line.isdecimal()})
    intervals = sorted((second - first) / 1e6 for first, second in zip(stamps, stamps[1:]))
    if not intervals:
        return {}
    return {
        "samples": len(stamps),
        "median_ms": round(statistics.median(intervals), 3),
        "p95_ms": round(intervals[(95 * len(intervals) - 1) // 100], 3),
        "max_ms": round(intervals[-1], 3),
        "over_20_ms": sum(delta > 20.0 for delta in intervals),
    }


def telemetry_stats(read, filenames):
    readings = {}
    for filename in filenames:
        contents = read(filename)
        sections = dict(re.findall(r"^--- (\S+) ---\n([^\n]*)", contents, re.MULTILINE))
        for path, value in sections.items():
            if not re.fullmatch(r"-?\d+", value.strip()):
                continue
            cpu = re.search(r"/cpufreq/(policy\d+)/scaling_cur_freq$", path)
            if cpu:
                key = f"cpu_khz:{cpu[1]}"
            elif "/devfreq/" in path and path.endswith(("/cur_freq", "/load")):
                key = "gpu_sysfs:" + path.split("/devfreq/", 1)[1]
            elif "/thermal/" in path and path.endswith("/temp"):
                key = "thermal_sysfs:" + sections.get(path.removesuffix("/temp") + "/type", path)
            else:
                continue
            readings.setdefault(key, []).append(int(value))
    return {
        name: {"samples": len(values), "min": min(values), "median": statistics.median(values), "max": max(values)}
        for name, values in sorted(readings.items())
    }


def summarize(path):
    with run_files(path) as (read, samples):
        log = read_optional(read, "game-logcat.txt")
        startup = read_optional(read, "game-start-logcat.txt")
        report_start = log.rfind("[perf] manual (F8):")
        report = log[report_start:] if report_start >= 0 else ""
        histogram = re.search(r"buckets\(ms\): [^\n]+", report)
        long_intervals = sum(
            int(count) for count in re.findall(r"(?:20-25|25-30|30-35|>=35)=(\d+)", histogram[0])
        ) if histogram else None
        marker = re.findall(r"private test build; ([^\n)]+)", startup + log)
        probes = [
            json.loads(line) for line in read_optional(read, "telemetry/probes.jsonl").splitlines() if line.strip()
        ]
        return {
            "run": path.name.removesuffix(".tar.gz"),
            "variant": marker[-1] if marker else None,
            "renderer": (re.findall(r"stream started \(renderer ([^)]+)\)", startup + log) or [None])[-1],
            "vblanks_per_second": find_number(r"= ([\d.]+) VBlanks/s", report),
            "duration_seconds": find_number(r"manual \(F8\): \d+ VBlank samples in ([\d.]+)s", report),
            "vblank_intervals": find_number(r"vblank_intervals=(\d+)", report, int),
            "vblank_at_least_20_ms": long_intervals,
            "vblank_p95_ms": find_number(r"frame ms: median [\d.]+ p95 ([\d.]+)", report),
            "audio_underruns": find_number(r"interval late_frames=\d+ audio_underruns=(\d+)", report, int),
            "graphics_drain_ms": find_number(r"EE gs_drain ms/frame=([\d.]+)", report),
            "display": display_stats(read_optional(read, "present-times-ns.txt")),
            "telemetry_samples": len(samples),
            "failed_probes": [probe["file"] for probe in probes if probe["returncode"] != 0],
            "device_readings": telemetry_stats(read, samples),
            "perfetto_status": read_optional(read, "telemetry/perfetto-status.txt").splitlines()[:1],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+", help="Run directories or .tar.gz archives")
    parser.add_argument("--json", action="store_true", help="Emit structured results")
    args = parser.parse_args()
    try:
        results = [summarize(path) for path in args.runs]
    except (OSError, tarfile.TarError) as error:
        parser.exit(1, f"Could not read replay evidence: {error}\n")
    if args.json:
        print(json.dumps(results, indent=2))
        return
    for run in results:
        display = run["display"]
        print(f"{run['run']} ({run['variant'] or 'unmarked'}, {run['renderer'] or 'unknown backend'})")
        print(f"  Game: {run['vblanks_per_second']} VBlanks/s, p95 {run['vblank_p95_ms']} ms, "
              f"≥20 ms {run['vblank_at_least_20_ms']}/{run['vblank_intervals']}, "
              f"{run['audio_underruns']} audio underruns, GS drain {run['graphics_drain_ms']} ms")
        if display:
            print(f"  Display: {display['samples']} timestamps, p95 {display['p95_ms']} ms, "
                  f">20 ms {display['over_20_ms']}/{display['samples'] - 1}")
        if run["telemetry_samples"]:
            print(f"  Device: {run['telemetry_samples']} telemetry samples")


if __name__ == "__main__":
    main()
