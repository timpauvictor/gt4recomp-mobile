#!/usr/bin/env python3
"""Estimate scene costs from sparse Vulkan GPU timestamp samples."""

import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
import re

DRAW_KINDS = ("ordinary", "feedback", "target")
PASS_KINDS = ("ordinary", "feedback", "mixed", "utility")
NS_PER_MS = 1_000_000


def read_submissions(lines, record_name="gpu_scene", kinds=DRAW_KINDS):
    samples = {}
    pattern = re.compile(rf"\b{record_name}\s+(.*)")
    for line in lines:
        match = pattern.search(line)
        if not match:
            continue
        values = dict(re.findall(r"(\w+)=([^\s]+)", match[1]))
        key = int(values["frame"]), int(values["submit"])
        operations = {}
        for kind in kinds:
            elapsed = float(values[f"{kind}_ns"])
            seen = int(values[f"{kind}_seen"])
            count = int(values[f"{kind}_sampled"])
            if not math.isfinite(elapsed) or elapsed < 0 or not 0 <= count <= seen:
                raise ValueError(f"Invalid scene sample for frame {key[0]} submit {key[1]}")
            operations[kind] = (elapsed, seen, count)
        samples[key] = (operations, int(values["marker_missed"]), int(values.get("feedback_declared_seen", 0)))
    return samples


def analyze(lines, frame_rows, *, whole_render_passes=False):
    kinds = PASS_KINDS if whole_render_passes else DRAW_KINDS
    record = "gpu_renderpass" if whole_render_passes else "gpu_scene"
    submissions = read_submissions(lines, record, kinds)
    groups = defaultdict(list)
    summary = {
        "scene_submit_rows": len(submissions),
        "matched_frames": 0,
        "frames_missing_scene_rows": 0,
        "frames_with_marker_misses": 0,
    }
    if whole_render_passes:
        summary["feedback_declared_passes_seen"] = 0
    per_frame = []
    for row in frame_rows:
        frame = int(row["frame"])
        first, last = int(row["first_submit"]), int(row["last_submit"])
        records = [submissions.get((frame, submit)) for submit in range(first, last + 1)]
        if not records or any(record is None for record in records):
            summary["frames_missing_scene_rows"] += 1
            continue
        summary["matched_frames"] += 1
        misses = sum(missed for _, missed, _ in records)
        if whole_render_passes:
            summary["feedback_declared_passes_seen"] += sum(declared for _, _, declared in records)
        totals = {
            kind: tuple(sum(operations[kind][i] for operations, _, _ in records) for i in range(3))
            for kind in kinds
        }
        per_frame.append({
            **row,
            "scene_marker_misses": misses,
            **{f"{kind}_{name}": totals[kind][i] for kind in kinds
               for i, name in enumerate(("sample_ns", "seen", "samples"))},
        })
        if misses:
            summary["frames_with_marker_misses"] += 1
        else:
            groups[row["gpu_cohort"]].append((float(row["scene_ms"]), totals))

    summary["cohorts"] = {}
    for name, rows in sorted(groups.items()):
        operations = {}
        for kind in kinds:
            elapsed, seen, count = (sum(values[kind][i] for _, values in rows) for i in range(3))
            operations[kind] = {
                "seen": seen,
                "samples": count,
                "average_sample_us": round(elapsed / count / 1000, 3) if count else None,
                "estimated_ms_per_frame": round(elapsed / count * seen / len(rows) / NS_PER_MS, 3)
                if count else None,
            }
        summary["cohorts"][name] = {
            "frames_without_marker_misses": len(rows),
            "mean_scene_ms": round(sum(scene for scene, _ in rows) / len(rows), 3),
            "operations": operations,
        }
    return summary, per_frame


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--whole-render-passes", action="store_true", help="Analyze complete Vulkan render passes")
    args = parser.parse_args()
    output_name = "gpu-renderpass-per-frame.csv" if args.whole_render_passes else "gpu-scene-per-frame.csv"
    try:
        with (args.run / "telemetry/vulkan-gpu-frames.log").open(encoding="utf-8") as log, (
            args.run / "gpu-per-pass.csv"
        ).open(encoding="utf-8", newline="") as source:
            summary, rows = analyze(log, csv.DictReader(source), whole_render_passes=args.whole_render_passes)
        if not rows:
            raise ValueError("No complete frame groups matched the scene timing log")
        with (args.run / output_name).open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Could not analyze scene GPU samples: {error}\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
