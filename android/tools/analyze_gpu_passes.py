#!/usr/bin/env python3
"""Break down completed Retroid Vulkan frame timestamps by rendering stage."""

import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
import re
import statistics

STAGES = ("scene", "copy", "merge", "deinterlace", "present", "unclassified")
NS_PER_MS = 1_000_000
REFRESH_BUDGET_MS = 1000 / 60


def parse_passes(lines):
    by_submit = {}
    for line in lines:
        match = re.search(r"\bgpu_pass\s+(.*)", line)
        if not match:
            continue
        fields = dict(re.findall(r"(\w+)=([^\s]+)", match[1]))
        key = int(fields["frame"]), int(fields["submit"])
        values = tuple(float(fields[f"{stage}_ns"]) / NS_PER_MS for stage in STAGES)
        if not all(math.isfinite(value) and value >= 0 for value in values):
            raise ValueError(f"Invalid GPU pass timestamp on frame {key[0]} submit {key[1]}")
        by_submit[key] = (values, int(fields["copy_skipped"]), int(fields["capped"]))
    return by_submit


def summarize(log, frame_rows):
    passes = parse_passes(log)
    cohorts = defaultdict(list)
    summary = {
        "pass_rows": len(passes),
        "matched_frame_rows": 0,
        "complete_pass_frames": 0,
        "missing_pass_frames": 0,
        "capped_frames": 0,
        "frames_with_untimed_copies": 0,
        "timestamp_total_mismatch_frames": 0,
    }
    measured = []
    for row in frame_rows:
        summary["matched_frame_rows"] += 1
        frame = int(row["frame"])
        first, last = int(row["first_submit"]), int(row["last_submit"])
        records = [passes.get((frame, submit)) for submit in range(first, last + 1)]
        if not records or any(record is None for record in records):
            summary["missing_pass_frames"] += 1
            continue
        frame_capped = any(capped for _, _, capped in records)
        if frame_capped:
            summary["capped_frames"] += 1
        untimed_copies = sum(skipped for _, skipped, _ in records)
        summary["frames_with_untimed_copies"] += bool(untimed_copies)
        sums = tuple(sum(record[0][index] for record in records) for index in range(len(STAGES)))
        total = float(row["gpu_submission_sum_ms"])
        if abs(sum(sums) - total) > 0.002:
            summary["timestamp_total_mismatch_frames"] += 1
            continue
        summary["complete_pass_frames"] += 1
        if total >= REFRESH_BUDGET_MS:
            cohort = "over_60_hz_gpu_budget"
        elif total >= 4:
            cohort = "4ms_to_budget"
        else:
            cohort = "under_4ms"
        cohorts[cohort].append((total, sums))
        if cohort == "over_60_hz_gpu_budget" and not (untimed_copies or frame_capped):
            cohorts["over_budget_no_skipped_copies"].append((total, sums))
        measured.append({
            **row,
            **{f"{stage}_ms": round(value, 4) for stage, value in zip(STAGES, sums)},
            "untimed_copy_calls": untimed_copies,
            "pass_markers_capped": int(frame_capped),
            "gpu_cohort": cohort,
        })
    summary["cohorts"] = {}
    for name, rows in sorted(cohorts.items()):
        total_ms = sum(total for total, _ in rows)
        stages = {}
        for index, stage in enumerate(STAGES):
            values = sorted(gpu[index] for _, gpu in rows)
            stages[stage] = {
                "mean_ms": round(statistics.mean(values), 3),
                "median_ms": round(statistics.median(values), 3),
                "p95_ms": round(values[(95 * len(values) - 1) // 100], 3),
                "time_share_pct": round(100 * sum(values) / total_ms, 2) if total_ms else 0,
            }
        summary["cohorts"][name] = {
            "frames": len(rows),
            "mean_gpu_ms": round(total_ms / len(rows), 3),
            "stages": stages,
        }
    return summary, measured


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    try:
        with (args.run / "telemetry/vulkan-gpu-frames.log").open(encoding="utf-8") as log, (
            args.run / "gpu-per-frame.csv"
        ).open(encoding="utf-8", newline="") as frame_csv:
            summary, measured = summarize(log, csv.DictReader(frame_csv))
        if not measured:
            raise ValueError("No complete frame groups matched the GPU stage data")
        with (args.run / "gpu-per-pass.csv").open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=list(measured[0]))
            writer.writeheader()
            writer.writerows(measured)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Could not analyze GPU pass timing: {error}\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
