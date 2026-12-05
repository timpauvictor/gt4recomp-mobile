#!/usr/bin/env python3
"""Compare presentation and Vulkan timing in fixed B-Spec race windows."""

import argparse
from collections import Counter
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
from statistics import median


NS_PER_SECOND = 1_000_000_000
NS_PER_MS = 1_000_000
MONOTONIC_LOG = re.compile(r"^\s*(\d+)\.(\d{3})\s+(\d+)\s+\d+ [A-Z] (\S+):\s+(.*)$")
FIFO_EVENTS = {"gs_fifo", "vk_readback", "vk_spirv_compile"}
TFX_EVENTS = {"vk_tfx_pipeline", "vk_tfx_precompile_wait", "vk_wait"}


@dataclass
class Timeline:
    origin: int | None = None
    shader_trace: bool = False
    wait_trace: bool = False
    spans: list = field(default_factory=list)
    submits: list = field(default_factory=list)
    flare_events: list = field(default_factory=list)


def read_timeline(lines, pid):
    timeline = Timeline()
    for line in lines:
        match = MONOTONIC_LOG.match(line)
        if not match or int(match[3]) != pid:
            continue
        seconds, millis, _, tag, message = match.groups()
        if tag == "GT4Recomp-game" and timeline.origin is None and "race camera hook 2 at vblank" in message:
            timeline.origin = int(seconds) * NS_PER_SECOND + int(millis) * NS_PER_MS
        elif tag == "GT4VulkanTiming" and message == "vk_spirv_trace enabled":
            timeline.shader_trace = True
            timeline.wait_trace = True
        elif tag == "GT4VulkanTiming" and message.partition(" ")[0] in FIFO_EVENTS | TFX_EVENTS:
            name, _, payload = message.partition(" ")
            fields = dict(field.split("=", 1) for field in payload.split())
            start, end = int(fields["begin_ns"]), int(fields["end_ns"])
            if 0 < start <= end:
                timeline.spans.append((name, start, end, fields))
                timeline.shader_trace |= name == "vk_spirv_compile"
                timeline.wait_trace |= name in FIFO_EVENTS or name == "vk_wait"
        elif tag == "GT4Recomp-game" and message.startswith("gt4_flare_ordered_reply "):
            fields = dict(field.split("=", 1) for field in message.split()[1:])
            if fields.get("result") in ("gpu", "exact"):
                timestamp = int(seconds) * NS_PER_SECOND + int(millis) * NS_PER_MS
                timeline.flare_events.append((timestamp, fields["result"]))
        elif tag == "GT4VulkanTiming" and message.startswith("gs_flare_snapshot_lookup ") and message.endswith("found=0"):
            timestamp = int(seconds) * NS_PER_SECOND + int(millis) * NS_PER_MS
            timeline.flare_events.append((timestamp, "atlas_miss"))
        elif tag == "GT4VulkanGPUFrame" and message.startswith("gpu_submit "):
            fields = dict(field.split("=", 1) for field in message.split()[1:])
            if fields.get("ends_frame") == "1":
                timeline.submits.append((int(fields["cpu_submit_ns"]), float(fields["gpu_ns"]) / NS_PER_MS))
    if timeline.origin is None:
        raise ValueError("The game PID has no race camera marker")
    return timeline


def explain_opening_gap(first, last, spans):
    records = []
    for name, begin, end, fields in spans:
        overlap_ns = min(last, end) - max(first, begin)
        if overlap_ns <= 0 or name not in TFX_EVENTS | {"vk_spirv_compile", "vk_readback", "gs_fifo"}:
            continue
        record = {
            "event": name,
            "wall_ms": round((end - begin) / NS_PER_MS, 3),
            "overlap_ms": round(overlap_ns / NS_PER_MS, 3),
            **{key: fields[key] for key in ("selector", "worker", "hybrid", "op", "source_hash") if key in fields},
        }
        if name == "vk_tfx_pipeline":
            record["module_lookup_ms"] = round((int(fields["modules_end_ns"]) - begin) / NS_PER_MS, 3)
            record["driver_create_ms"] = round((end - int(fields["driver_begin_ns"])) / NS_PER_MS, 3)
        records.append(record)
    return sorted(records, key=lambda record: record["overlap_ms"], reverse=True)[:8]


def summarize(timestamps, timeline, windows, threshold_ms):
    origin = timeline.origin
    frames = sorted(set(timestamp for timestamp in timestamps if 0 < timestamp < (1 << 63) - 1))
    results = []
    tfx_traced = any(name == "vk_tfx_pipeline" for name, *_ in timeline.spans)
    for first, last in windows:
        start = origin + round(first * NS_PER_SECOND)
        stop = origin + round(last * NS_PER_SECOND)
        selected = [frame for frame in frames if start <= frame < stop]
        gaps = [(a, b) for a, b in zip(selected, selected[1:])]
        row = {
            "window_seconds": [first, last],
            "present_intervals": len(gaps),
            "coverage_seconds": round((selected[-1] - selected[0]) / NS_PER_SECOND, 3) if gaps else 0,
            "max_gap_ms": round(max((b - a for a, b in gaps), default=0) / NS_PER_MS, 3) if gaps else None,
            "long_gap_count": sum(b - a > threshold_ms * NS_PER_MS for a, b in gaps),
        }
        visible_spans = [record for record in timeline.spans if record[1] < stop and record[2] > start]
        shaders = [fields for name, _, _, fields in visible_spans if name == "vk_spirv_compile"]
        row["shader_misses"] = len(shaders) if timeline.shader_trace else None
        readback_ns = sum(min(end, stop) - max(begin, start)
                          for name, begin, end, _ in visible_spans if name == "vk_readback")
        row["vulkan_readback_ms"] = round(readback_ns / NS_PER_MS, 3) if timeline.wait_trace else None
        gpu_ms = [duration for timestamp, duration in timeline.submits if start <= timestamp < stop]
        row["gpu_final_submit_ms"] = round(median(gpu_ms), 3) if gpu_ms else None
        if timeline.flare_events:
            counts = Counter(event for timestamp, event in timeline.flare_events if start <= timestamp < stop)
            row["ordered_flare"] = {
                "gpu_replies": counts["gpu"],
                "exact_replies": counts["exact"],
                "atlas_lookup_misses": counts["atlas_miss"],
            }
        worst = sorted(
            ((a, b) for a, b in gaps if b - a > threshold_ms * NS_PER_MS),
            key=lambda gap: gap[1] - gap[0], reverse=True,
        )[:3]
        row["worst_gaps"] = [
            {
                "begin_seconds": round((a - origin) / NS_PER_SECOND, 3),
                "gap_ms": round((b - a) / NS_PER_MS, 3),
                "overlapping_fifo_qwords": sorted({int(fields["qwords"]) for name, begin, end, fields in visible_spans
                                                    if name == "gs_fifo" and begin < b and end > a}),
                "overlapping_shader_hashes": sorted({fields["source_hash"] for name, begin, end, fields in visible_spans
                                                      if name == "vk_spirv_compile" and begin < b and end > a}),
            }
            for a, b in worst
        ]
        if tfx_traced:
            row["worst_gap_events"] = [explain_opening_gap(a, b, visible_spans) for a, b in worst]
        results.append(row)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+", help="Directories created by start_bspec.py")
    parser.add_argument("--window", metavar=("START", "END"), type=float, nargs=2, action="append",
                        help="Seconds from the race camera marker, can be repeated")
    parser.add_argument("--log", type=Path, help="Use a separate monotonic logcat capture for a single run")
    parser.add_argument("--long-gap-ms", type=float, default=20)
    args = parser.parse_args()
    windows = args.window or [(0, 10), (10, 35)]
    if any(not math.isfinite(first) or not math.isfinite(last) or not first < last for first, last in windows):
        parser.error("Each window needs a finite start and a greater finite end")
    if not math.isfinite(args.long_gap_ms) or args.long_gap_ms <= 0:
        parser.error("--long-gap-ms must be positive and finite")
    if args.log and len(args.runs) != 1:
        parser.error("--log requires exactly one run")
    results = []
    for run in args.runs:
        try:
            metadata = json.loads((run / "run.json").read_text(encoding="utf-8"))
            pid = int(metadata["pid"])
            with (args.log or run / "game.log").open(encoding="utf-8") as source:
                timeline = read_timeline(source, pid)
            timestamps = (run / "present-times-ns.txt").read_text(encoding="utf-8").splitlines()
            rows = summarize((int(timestamp) for timestamp in timestamps), timeline, windows, args.long_gap_ms)
        except (OSError, ValueError, KeyError) as error:
            parser.exit(1, f"{run}: {error}\n")
        results.append({"run": str(run), "track": metadata["track"], "race_camera_ns": timeline.origin, "windows": rows})
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
