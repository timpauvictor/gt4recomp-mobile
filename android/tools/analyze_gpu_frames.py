#!/usr/bin/env python3
"""Join Vulkan GPU samples to Android handoffs using host monotonic timestamps."""

import argparse
from bisect import bisect_left
from collections import defaultdict
import csv
import json
import re
from pathlib import Path
from statistics import median

NS_PER_MS = 1_000_000
NOTICE_MATCH_NS = 500_000


def parse_log(lines):
    frames = {}
    submissions = defaultdict(dict)
    for line in lines:
        match = re.search(r"\b(gpu_present|gpu_submit)\s+(.*)", line)
        if not match:
            continue
        kind, fields = match.groups()
        row = dict(re.findall(r"(\w+)=([^\s]+)", fields))
        if not {"frame", "submit"}.issubset(row):
            continue
        frame, submit = int(row["frame"]), int(row["submit"])
        if kind == "gpu_present" and {"begin_ns", "end_ns", "result"}.issubset(row):
            frames[frame] = (submit, int(row["begin_ns"]), int(row["end_ns"]), int(row["result"]))
        elif kind == "gpu_submit" and {"gpu_ns", "ends_frame"}.issubset(row):
            submissions[frame][submit] = (float(row["gpu_ns"]), int(row["ends_frame"]), int(row.get("init", 0)))
    return frames, submissions


def distribution(values):
    values = sorted(values)
    if not values:
        return None
    return {
        "median_ms": round(median(values), 3),
        "p95_ms": round(values[(95 * len(values) - 1) // 100], 3),
    }


def analyze(log, handoffs):
    frames, submissions = parse_log(log)
    handoffs = sorted((int(r["present_start_ns"]), int(r["enqueue_ns"]), int(r["handoff_ns"]))
                      for r in handoffs)
    starts = [row[0] for row in handoffs]
    gaps = {row[0]: row[2] - previous[2] for previous, row in zip(handoffs, handoffs[1:])}
    groups = defaultdict(list)
    coverage = {"android_handoffs": len(handoffs), "host_present_rows": len(frames),
                "matched_handoffs": 0, "complete_gpu_frames": 0, "multiple_submits": 0,
                "dedicated_upload_excluded": 0}
    joined = []
    previous_submit = None
    for frame, (last_submit, host_begin, host_end, result) in sorted(frames.items()):
        first_submit = previous_submit + 1 if previous_submit is not None else None
        previous_submit = last_submit
        if result != 0 or host_end < host_begin or first_submit is None:
            continue
        index = bisect_left(starts, host_begin)
        if index == len(starts):
            continue
        start, enqueue, handoff = handoffs[index]
        if not (start <= min(host_end, host_begin + NOTICE_MATCH_NS) and handoff <= host_end):
            continue
        if index + 1 < len(starts) and starts[index + 1] <= host_end:
            continue
        if start not in gaps:
            continue
        coverage["matched_handoffs"] += 1
        packets = submissions.get(frame, {})
        if len(packets) != last_submit - first_submit + 1 or not packets:
            continue
        if min(packets) != first_submit or max(packets) != last_submit:
            continue
        if sum(ends_frame for _, ends_frame, _ in packets.values()) != 1 or packets[last_submit][1] != 1:
            continue
        gpu_ms = sum(duration for duration, _, _ in packets.values()) / NS_PER_MS
        if gpu_ms <= 0:
            continue
        coverage["complete_gpu_frames"] += 1
        coverage["multiple_submits"] += len(packets) > 1
        upload_excluded = any(init for _, _, init in packets.values())
        coverage["dedicated_upload_excluded"] += upload_excluded
        before_enqueue = (enqueue - start) / NS_PER_MS
        is_long = gaps[start] > 20 * NS_PER_MS
        groups["long_handoff" if is_long else "regular_handoff"].append((gpu_ms, before_enqueue))
        joined.append({
            "frame": frame, "first_submit": first_submit, "last_submit": last_submit,
            "handoff_ns": handoff, "previous_handoff_gap_ms": round(gaps[start]/NS_PER_MS, 3),
            "host_present_ms": round((host_end-host_begin)/NS_PER_MS, 3),
            "host_before_enqueue_ms": round(before_enqueue, 3), "gpu_submission_sum_ms": round(gpu_ms, 3),
            "dedicated_upload_excluded": int(upload_excluded),
        })
    cohorts = {}
    for name, samples in sorted(groups.items()):
        stalls = [gpu for gpu, pre in samples if pre >= 8]
        cohorts[name] = {
            "frames": len(samples),
            "gpu_submission_sum": distribution(gpu for gpu, _ in samples),
            "gpu_at_least_16_67_ms": sum(gpu >= 16.67 for gpu, _ in samples),
            "host_before_enqueue": distribution(pre for _, pre in samples),
            "host_before_enqueue_at_least_8_ms": len(stalls),
            "gpu_submission_sum_in_those_stalls": distribution(stalls),
            "gpu_under_8_ms_in_those_stalls": sum(gpu < 8 for gpu in stalls),
            "gpu_at_least_16_67_ms_in_those_stalls": sum(gpu >= 16.67 for gpu in stalls),
        }
    return {"coverage": coverage, "cohorts": cohorts}, joined


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Run directory with GPU log and handoff CSV")
    parser.add_argument("--frames-csv", type=Path, help="Write joined per-frame samples")
    args = parser.parse_args()
    try:
        with (args.run / "telemetry/vulkan-gpu-frames.log").open(encoding="utf-8") as log, (
            args.run / "gpu-handoffs.csv"
        ).open(encoding="utf-8", newline="") as handoffs:
            summary, joined = analyze(log, csv.DictReader(handoffs))
        if args.frames_csv and joined:
            with args.frames_csv.open("w", encoding="utf-8", newline="") as output:
                writer = csv.DictWriter(output, fieldnames=list(joined[0]))
                writer.writeheader()
                writer.writerows(joined)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Could not analyze GPU frame timing: {error}\n")
    if not summary["coverage"]["complete_gpu_frames"]:
        parser.exit(1, "No complete GPU frames matched the Android handoff trace\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
