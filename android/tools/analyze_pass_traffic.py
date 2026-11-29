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
PRIMITIVE_CLASSES = {0: "point", 1: "line", 2: "triangle", 3: "sprite", 7: "invalid"}
PRELIMINARY_OVERLAPS = ("unknown", "yes", "no")
TRIANGLE_BOUND_FIELDS = ("dominant_bound_hits", "dominant_bound_disjoint", "dominant_bound_capped")
ORDINARY_FIELDS = ("ordinary_states", "unclassified_ordinary_draws", "unclassified_ordinary_indices")


def read_ordinary_states(fields):
    if not any(key in fields for key in ORDINARY_FIELDS):
        return None
    encoded, overflow_draws, overflow_indices = (fields[key] for key in ORDINARY_FIELDS)
    overflow_draws, overflow_indices = int(overflow_draws), int(overflow_indices)
    states = {}
    for entry in ([] if encoded == "-" else encoded.split(",")):
        key, draws, indices = entry.split(":")
        key, draws, indices = int(key, 16), int(draws), int(indices)
        if (key in states or not 0 <= key < 1 << 22 or key & 7 not in PRIMITIVE_CLASSES or
                draws <= 0 or indices < 0):
            raise ValueError(f"Invalid ordinary draw state in frame {fields['frame']}")
        states[key] = draws, indices
    if (len(states) > 8 or min(overflow_draws, overflow_indices) < 0 or
            (overflow_draws and len(states) != 8) or (not overflow_draws and overflow_indices) or
            bool(states) != (fields["stage"] in ("ordinary", "mixed"))):
        raise ValueError(f"Invalid ordinary draw totals in frame {fields['frame']}")
    return states, overflow_draws, overflow_indices


def read_triangle_bounds(fields):
    if not any(key in fields for key in TRIANGLE_BOUND_FIELDS):
        return None
    hits, disjoint, capped = (int(fields[key]) for key in TRIANGLE_BOUND_FIELDS)
    if min(hits, disjoint, capped) < 0 or disjoint + capped > hits:
        raise ValueError(f"Invalid triangle bound counts in frame {fields['frame']}")
    return hits, disjoint, capped


def read_split_states(fields, barriers):
    keys = ("split_states", "unclassified_split_draws", "unclassified_split_subdraws")
    if not any(key in fields for key in keys):
        return None
    encoded, unclassified_draws, unclassified_subdraws = (fields[key] for key in keys)
    unclassified_draws = int(unclassified_draws)
    unclassified_subdraws = int(unclassified_subdraws)
    states = {}
    for entry in ([] if encoded == "-" else encoded.split(",")):
        primitive, overlap, shader, fixed_blend, draws, subdraws = entry.split(":")
        key = int(primitive), int(overlap), int(shader, 16), int(fixed_blend, 16)
        draws, subdraws = int(draws), int(subdraws)
        if (key in states or key[0] not in PRIMITIVE_CLASSES or not 0 <= key[1] < len(PRELIMINARY_OVERLAPS) or
                not 0 <= key[2] < 1 << 24 or not 0 <= key[3] < 1 << 32 or draws <= 0 or subdraws < 2 * draws):
            raise ValueError(f"Invalid split draw state in frame {fields['frame']}")
        states[key] = draws, subdraws

    counted_draws = unclassified_draws + sum(draws for draws, _ in states.values())
    counted_subdraws = unclassified_subdraws + sum(subdraws for _, subdraws in states.values())
    if (barriers is None or len(states) > 8 or unclassified_draws < 0 or
            unclassified_subdraws < 2 * unclassified_draws or (not unclassified_draws and unclassified_subdraws) or
            (unclassified_draws and len(states) != 8) or counted_draws > barriers["full_barrier_draws"] or
            counted_subdraws - counted_draws != barriers["full_barrier_subdraws"] - barriers["full_barrier_draws"]):
        raise ValueError(f"Invalid split draw totals in frame {fields['frame']}")
    return states, unclassified_draws, unclassified_subdraws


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
            "split_states": read_split_states(fields, barriers),
            "triangle_bounds": read_triangle_bounds(fields),
            "ordinary_states": read_ordinary_states(fields),
            **{policy: int(fields[policy]) for policy in POLICY_FIELDS},
        })
    return submissions


def summarize_ordinary_states(operations, ratio):
    measured = [item for item in operations if item["ordinary_states"] is not None]
    result = {"measured_samples": len(measured)}
    if len(measured) != len(operations):
        return result

    draws_by_key, indices_by_key = Counter(), Counter()
    overflow_draws = overflow_indices = 0
    pass_groups = defaultdict(list)
    for item in measured:
        states, draws, indices = item["ordinary_states"]
        overflow_draws += draws
        overflow_indices += indices
        for key, (state_draws, state_indices) in states.items():
            draws_by_key[key] += state_draws
            indices_by_key[key] += state_indices
        if draws:
            group = "capped"
        elif len(states) > 1:
            group = "multiple_states"
        else:
            group = f"single_state_0x{next(iter(states)):06x}"
        pass_groups[group].append(item)

    groups = {}
    for group, items in sorted(pass_groups.items()):
        by_close = defaultdict(list)
        for item in items:
            by_close[item["close"]].append(item)
        groups[group] = {
            "samples": len(items),
            "estimated_passes_per_frame": round(len(items) * ratio, 3),
            "estimated_whole_pass_ms_per_frame": round(sum(item["ms"] for item in items) * ratio, 3),
            "close_reasons": {
                close: {"samples": len(closing),
                        "estimated_whole_pass_ms_per_frame": round(sum(item["ms"] for item in closing) * ratio, 3)}
                for close, closing in sorted(by_close.items())
            },
        }

    result.update({
        "estimated_unclassified_draws_per_frame": round(overflow_draws * ratio, 3),
        "estimated_unclassified_input_indices_per_frame": round(overflow_indices * ratio, 3),
        "states": [
            {
                "key": f"0x{key:06x}",
                "primitive_class": PRIMITIVE_CLASSES[key & 7],
                "texture_function": (key >> 3) & 7,
                "palette_format": (key >> 6) & 3,
                "shader_linear_filter": bool(key & (1 << 8)),
                "point_sampler": bool(key & (1 << 9)),
                "alpha_test": (key >> 10) & 7,
                "fog": bool(key & (1 << 13)),
                "shuffle": bool(key & (1 << 14)),
                "channel_fetch": (key >> 15) & 7,
                "fixed_blend_enabled": bool(key & (1 << 18)),
                "manual_lod": bool(key & (1 << 19)),
                "automatic_lod": bool(key & (1 << 20)),
                "color_output_disabled": bool(key & (1 << 21)),
                "estimated_draws_per_frame": round(draws_by_key[key] * ratio, 3),
                "estimated_input_indices_per_frame": round(indices_by_key[key] * ratio, 3),
            }
            for key in sorted(draws_by_key, key=lambda key: (-draws_by_key[key], key))
        ],
        "pass_groups": groups,
    })
    return result


def summarize_triangle_bounds(operations, ratio):
    measured = [item["triangle_bounds"] for item in operations if item["triangle_bounds"] is not None]
    result = {"measured_samples": len(measured)}
    if len(measured) != len(operations):
        return result

    hits, disjoint, capped = map(sum, zip(*measured))
    result.update({
        "sampled_aggregate_hits": hits,
        "sampled_disjoint_hits": disjoint,
        "sampled_capped_hits": capped,
        "estimated_aggregate_hits_per_frame": round(hits * ratio, 3),
        "estimated_disjoint_hits_per_frame": round(disjoint * ratio, 3),
        "estimated_capped_hits_per_frame": round(capped * ratio, 3),
        "disjoint_share_of_all_hits": round(disjoint / hits, 4) if hits else None,
    })
    return result


def summarize_split_states(operations, ratio):
    measured = [item["split_states"] for item in operations if item["split_states"] is not None]
    result = {"measured_samples": len(measured)}
    if len(measured) != len(operations):
        return result

    draws_by_state = Counter()
    subdraws_by_state = Counter()
    unclassified_extra = 0
    for states, unclassified_draws, unclassified_subdraws in measured:
        unclassified_extra += unclassified_subdraws - unclassified_draws
        for key, (draws, subdraws) in states.items():
            draws_by_state[key] += draws
            subdraws_by_state[key] += subdraws

    extra_by_state = subdraws_by_state - draws_by_state
    total_extra = unclassified_extra + sum(extra_by_state.values())
    result["estimated_unclassified_extra_subdraws_per_frame"] = round(unclassified_extra * ratio, 3)
    result["states"] = []
    for (primitive, overlap, shader, fixed_blend), extra in sorted(extra_by_state.items(), key=lambda item: (-item[1], item[0])):
        key = primitive, overlap, shader, fixed_blend
        result["states"].append({
            "primitive_class": PRIMITIVE_CLASSES[primitive],
            "preliminary_overlap": PRELIMINARY_OVERLAPS[overlap],
            "shader_state": f"0x{shader:06x}",
            "shader_blend_abcd": [(shader >> shift) & 3 for shift in (0, 2, 4, 6)],
            "shader_blend_mix": (shader >> 8) & 3,
            "shader_blend_hw": (shader >> 10) & 7,
            "per_pixel_alpha_blend": bool(shader & (1 << 13)),
            "masked_destination_alpha": bool(shader & (1 << 14)),
            "tex_is_framebuffer": bool(shader & (1 << 15)),
            "framebuffer_mask": bool(shader & (1 << 16)),
            "destination_alpha_test": (shader >> 17) & 7,
            "alpha_fail": (shader >> 21) & 7,
            "fixed_blend_key": f"0x{fixed_blend:08x}",
            "estimated_split_draws_per_frame": round(draws_by_state[key] * ratio, 3),
            "estimated_extra_subdraws_per_frame": round(extra * ratio, 3),
            "extra_subdraw_share": round(extra / total_extra, 4),
        })
    return result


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
                "split_draw_states": summarize_split_states(operations, ratio),
                "dominant_triangle_bounds": summarize_triangle_bounds(operations, ratio),
            }
            if stage in ("ordinary", "mixed"):
                stages[stage]["ordinary_draw_states"] = summarize_ordinary_states(operations, ratio)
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
