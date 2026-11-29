#!/usr/bin/env python3
"""Summarize attachment policies and close reasons for sampled Vulkan render passes."""

import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
import re

STAGES = ("ordinary", "feedback", "mixed", "utility")
POLICY_FIELDS = ("color_load", "color_store", "depth_load", "depth_store", "stencil_load", "stencil_store")
BARRIER_FIELDS = ("one_barrier_draws", "full_barrier_draws", "full_barrier_subdraws",
                  "color_barrier_calls", "depth_barrier_calls")


def read_samples(lines):
    submissions = defaultdict(list)
    for line in lines:
        match = re.search(r"\bgpu_pass_traffic\s+(.*)", line)
        if not match:
            continue
        fields = dict(re.findall(r"(\w+)=([^\s]+)", match[1]))
        stage = fields["stage"]
        ns = float(fields["gpu_ns"])
        width, height = int(fields["width"]), int(fields["height"])
        if stage not in STAGES or not math.isfinite(ns) or ns < 0 or min(width, height) < 0:
            raise ValueError(f"Invalid pass traffic row in frame {fields['frame']}")
        barriers = None
        if any(field in fields for field in BARRIER_FIELDS):
            barriers = {field: int(fields[field]) for field in BARRIER_FIELDS}
            full_draws = barriers["full_barrier_draws"]
            subdraws = barriers["full_barrier_subdraws"]
            batches = barriers["one_barrier_draws"] + subdraws
            if (min(barriers.values()) < 0 or subdraws < full_draws or
                    (full_draws == 0 and subdraws != 0) or
                    max(barriers["color_barrier_calls"], barriers["depth_barrier_calls"]) > batches):
                raise ValueError(f"Invalid feedback barrier counts in frame {fields['frame']}")
        submissions[int(fields["frame"]), int(fields["submit"])].append({
            "stage": stage,
            "ms": ns / 1_000_000,
            "pixels": width * height,
            "close": fields["close"],
            "barriers": barriers,
            **{policy: int(fields[policy]) for policy in POLICY_FIELDS},
        })
    return submissions


def summarize_barriers(operations, ratio):
    measured = [item for item in operations if item["barriers"] is not None]
    if len(measured) != len(operations):
        return {"measured_samples": len(measured)}

    groups = defaultdict(list)
    for item in measured:
        barriers = item["barriers"]
        if barriers["full_barrier_subdraws"] > barriers["full_barrier_draws"]:
            group = "split_full_barrier_draw"
        elif barriers["full_barrier_draws"]:
            group = "single_batch_full_barrier_draw"
        elif barriers["one_barrier_draws"]:
            group = "one_barrier_draw_only"
        else:
            group = "no_barrier_draw"
        groups[group].append(item)

    return {
        "measured_samples": len(measured),
        "estimated_counts_per_frame": {
            field: round(sum(item["barriers"][field] for item in measured) * ratio, 3)
            for field in BARRIER_FIELDS
        },
        "pass_groups": {
            kind: {
                "samples": len(items),
                "estimated_passes_per_frame": round(len(items) * ratio, 3),
                "estimated_whole_pass_ms_per_frame": round(sum(item["ms"] for item in items) * ratio, 3),
            }
            for kind, items in sorted(groups.items())
        },
    }


def analyze(lines, frame_rows):
    submissions = read_samples(lines)
    groups = defaultdict(list)
    counts = Counter()
    for row in frame_rows:
        counts["frame_rows"] += 1
        if int(row["scene_marker_misses"]):
            counts["excluded_marker_miss_frames"] += 1
            continue
        frame = int(row["frame"])
        first, last = int(row["first_submit"]), int(row["last_submit"])
        samples = [sample for submit in range(first, last + 1)
                   for sample in submissions.get((frame, submit), ())]
        sampled = Counter(sample["stage"] for sample in samples)
        if any(sampled[stage] != int(row[f"{stage}_samples"]) for stage in STAGES):
            counts["excluded_sample_count_mismatch_frames"] += 1
            continue
        counts["accepted_frames"] += 1
        counts["accepted_samples"] += len(samples)
        groups[row["gpu_cohort"]].append((row, samples))
    cohorts = {}
    for name, frames in sorted(groups.items()):
        stages = {}
        for stage in STAGES:
            operations = [item for _, samples in frames for item in samples if item["stage"] == stage]
            seen = sum(int(row[f"{stage}_seen"]) for row, _ in frames)
            if not operations:
                continue
            ratio = seen / len(operations) / len(frames)
            breakdown = defaultdict(list)
            for item in operations:
                breakdown[item["close"]].append(item)
            stages[stage] = {
                "seen": seen,
                "samples": len(operations),
                "mean_us_per_sample": round(sum(item["ms"] for item in operations) * 1000 / len(operations), 3),
                "estimated_ms_per_frame": round(sum(item["ms"] for item in operations) * ratio, 3),
                "estimated_color_load_mpix_per_frame": round(
                    sum(item["pixels"] for item in operations if item["color_load"] == 0) * ratio / 1e6, 3
                ),
                "estimated_color_store_mpix_per_frame": round(
                    sum(item["pixels"] for item in operations if item["color_store"] == 0) * ratio / 1e6, 3
                ),
                "attachment_policies": {
                    field: dict(sorted(Counter(item[field] for item in operations).items()))
                    for field in POLICY_FIELDS
                },
                "close_reasons": {
                    reason: {"samples": len(items),
                             "estimated_ms_per_frame": round(sum(item["ms"] for item in items) * ratio, 3)}
                    for reason, items in sorted(breakdown.items())
                },
                "feedback_barriers": summarize_barriers(operations, ratio),
            }
        cohorts[name] = {"frames": len(frames), "stages": stages}
    return {"coverage": dict(counts), "cohorts": cohorts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    try:
        with (args.run / "telemetry/vulkan-gpu-frames.log").open(encoding="utf-8") as source, (
            args.run / "gpu-renderpass-per-frame.csv"
        ).open(encoding="utf-8", newline="") as frame_rows:
            report = analyze(source, csv.DictReader(frame_rows))
        if not report["coverage"].get("accepted_samples"):
            raise ValueError("No pass traffic samples joined to complete frames")
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Could not analyze pass traffic: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
