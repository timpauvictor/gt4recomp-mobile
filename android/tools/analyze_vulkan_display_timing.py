#!/usr/bin/env python3
"""Join tagged Vulkan presents to GPU samples and exact display timestamps."""

import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
import re
from statistics import median

from analyze_display_gaps import timestamp
from analyze_frame_delivery import valid_timestamp

RECORD = re.compile(r"\b(display_present|display_actual|gpu_submit) (.*)")
SUBOPTIMAL = 1000001003
NS_PER_MS = 1_000_000


def parse_timing_records(lines):
    presents = defaultdict(list)
    actuals = defaultdict(list)
    submissions = defaultdict(list)
    for line in lines:
        match = RECORD.search(line)
        if not match:
            continue
        kind, fields = match.groups()
        row = dict(re.findall(r"(\w+)=([^\s]+)", fields))
        if kind == "gpu_submit":
            key = int(row["frame"]), int(row["submit"])
            submissions[key].append((float(row["gpu_ns"]), int(row["ends_frame"])))
        else:
            key = int(row["generation"]), int(row["present_id"])
            if kind == "display_present":
                presents[key].append(tuple(int(row[field]) for field in
                                           ("frame", "submit", "begin_ns", "end_ns", "result", "frame_valid")))
            else:
                actuals[key].append(int(row["actual_ns"]))
    return presents, actuals, submissions


def analyze(lines, display_rows, gap_ns=20 * NS_PER_MS):
    if gap_ns <= 0:
        raise ValueError("Display gap threshold must be positive")
    presents, actuals, submissions = parse_timing_records(lines)
    observed = defaultdict(list)
    for row in display_rows:
        if (present := timestamp(row, "actual_present_ns")) is not None:
            observed[present].append(row)
    display_times = sorted(observed)
    if len(display_times) < 2:
        raise ValueError("At least two display timestamps are required")

    present_count_at_actual = Counter(
        t for times in actuals.values() for t in set(times) if valid_timestamp(t)
    )
    coverage = Counter({
        "surface_present_timestamps": len(display_times),
        "present_tag_records": sum(map(len, presents.values())),
        "vulkan_actual_records": sum(map(len, actuals.values())),
        "duplicate_present_tag_keys": sum(len(rows) != 1 for rows in presents.values()),
        "tagged_present_keys_without_actual": len(presents.keys() - actuals.keys()),
    })
    matched = {}
    for key, times in actuals.items():
        if len(times) != 1:
            coverage["duplicate_actual_keys"] += 1
            continue
        actual, = times
        if not valid_timestamp(actual):
            coverage["invalid_vulkan_actual"] += 1
            continue
        if not display_times[0] <= actual <= display_times[-1]:
            coverage["vulkan_actual_outside_window"] += 1
            continue
        coverage["vulkan_actual_in_window"] += 1
        if present_count_at_actual[actual] != 1 or len(observed.get(actual, ())) > 1:
            coverage["ambiguous_display_timestamp"] += 1
            continue
        if actual not in observed:
            coverage["no_exact_surface_timestamp"] += 1
            continue
        coverage["exact_surface_timestamp"] += 1
        rows = presents.get(key, ())
        if len(rows) != 1:
            coverage["missing_or_ambiguous_present_tag"] += 1
            continue
        (frame, submit, begin, end, result, frame_valid), = rows
        if result not in (0, SUBOPTIMAL) or not 0 < begin <= min(end, actual):
            coverage["failed_present_or_invalid_timestamps"] += 1
            continue
        coverage["surface_present_with_vulkan_tag"] += 1

        gpu_ms = None
        gpu_rows = submissions.get((frame, submit), ())
        if frame_valid == 1 and len(gpu_rows) == 1:
            (duration, ends_frame), = gpu_rows
            if math.isfinite(duration) and duration > 0 and ends_frame == 1:
                gpu_ms = round(duration / NS_PER_MS, 6)
                coverage["surface_present_with_gpu_final_submit"] += 1

        source, = observed[actual]
        ready = timestamp(source, "frame_ready_ns")
        if ready == timestamp(source, "desired_present_ns") or (ready is not None and ready > actual):
            ready = None
        matched[actual] = {
            "swapchain_generation": key[0],
            "present_id": key[1],
            "gpu_frame": frame if frame_valid == 1 else None,
            "submit": submit,
            "present_begin_ns": begin,
            "present_end_ns": end,
            "surface_ready_ns": ready,
            # Duration of the final graphics submission, not a completion timestamp.
            "gpu_final_submit_ms": gpu_ms,
        }

    gaps = []
    linked_intervals = defaultdict(list)
    for previous, actual in zip(display_times, display_times[1:]):
        gap = actual - previous
        record = matched.get(actual, {})
        cohort = "long" if gap > gap_ns else "regular"
        if record:
            linked_intervals[cohort].append(record)
        if gap <= gap_ns:
            continue
        coverage["long_display_gaps"] += 1
        coverage["long_gaps_with_vulkan_tag"] += bool(record)
        coverage["long_gaps_with_gpu_final_submit"] += record.get("gpu_final_submit_ms") is not None
        gaps.append({
            "gap_ms": round(gap / NS_PER_MS, 6),
            "previous_present_ns": previous,
            "actual_present_ns": actual,
            **{field: record.get(field) for field in OUTPUT_FIELDS},
        })
    gaps.sort(key=lambda row: (-row["gap_ms"], row["actual_present_ns"]))
    cohorts = {}
    for name, records in sorted(linked_intervals.items()):
        gpu = [row["gpu_final_submit_ms"] for row in records if row["gpu_final_submit_ms"] is not None]
        present = [(row["present_end_ns"] - row["present_begin_ns"]) / NS_PER_MS for row in records]
        cohorts[name] = {
            "tagged_intervals": len(records),
            "gpu_samples": len(gpu),
            "median_gpu_final_submit_ms": round(median(gpu), 6) if gpu else None,
            "median_vulkan_present_call_ms": round(median(present), 6),
        }
    return {"coverage": dict(sorted(coverage.items())), "long_gap_ns": gap_ns, "cohorts": cohorts}, gaps


OUTPUT_FIELDS = ("swapchain_generation", "present_id", "gpu_frame", "submit", "present_begin_ns",
                 "present_end_ns", "surface_ready_ns", "gpu_final_submit_ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--log", type=Path, help="Override the Vulkan log path")
    parser.add_argument("--csv", type=Path, help="Write all long gaps in descending duration")
    parser.add_argument("--long-gap-ms", type=float, default=20)
    args = parser.parse_args()
    try:
        log_path = args.log or args.run / "telemetry/vulkan-gpu-frames.log"
        with log_path.open(encoding="utf-8") as log, (
            args.run / "surfaceflinger-frame-times.tsv"
        ).open(encoding="utf-8", newline="") as frames:
            report, gaps = analyze(log, csv.DictReader(frames, delimiter="\t"), int(args.long_gap_ms * NS_PER_MS))
        if args.csv and gaps:
            with args.csv.open("w", encoding="utf-8", newline="") as output:
                writer = csv.DictWriter(output, fieldnames=list(gaps[0]))
                writer.writeheader()
                writer.writerows(gaps)
    except (OSError, OverflowError, ValueError, KeyError) as error:
        parser.exit(1, f"Could not analyze tagged display timing: {error}\n")
    print(json.dumps({**report, "worst_gaps": gaps[:5]}, indent=2))


if __name__ == "__main__":
    main()
