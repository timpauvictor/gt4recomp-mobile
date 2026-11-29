#!/usr/bin/env python3
"""Classify SurfaceFlinger gaps by per-buffer readiness and latch timing."""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
import csv
import json
from pathlib import Path
import statistics

PENDING = (1 << 63) - 1
FENCE_MATCH_NS = 10_000
NS_PER_MS = 1_000_000


def valid_timestamp(value):
    return 0 < value < PENDING


def group_stages(rows):
    by_actual, by_ready = {}, {}
    for row in rows:
        if row["ready_events"] != "1" or row["latch_events"] != "1":
            continue
        if not all(row[f"{stage}_ns"].isdecimal() for stage in ("ready", "latch")):
            continue
        ready, latch = (int(row[f"{stage}_ns"]) for stage in ("ready", "latch"))
        queue_value = row.get("queue_ns", "")
        queue = int(queue_value) if queue_value.isdecimal() else None
        stages = ready, latch, queue
        by_ready.setdefault(ready, []).append(stages)
        if row["present_events"] == "1" and row["present_ns"].isdecimal():
            present = int(row["present_ns"])
            if max(ready, latch) <= present:
                by_actual.setdefault(present, []).append(stages)
    return by_actual, by_ready


def match_stages(timestamp, groups, keys, tolerance_ns):
    first = bisect_left(keys, timestamp - tolerance_ns)
    candidates = []
    last = bisect_right(keys, timestamp + tolerance_ns, lo=first)
    for key in keys[first:last]:
        candidates.extend(groups[key])
    return candidates[0] if len(candidates) == 1 else None


def classify(rows, refresh_ns, stages, long_gap_ns, tolerance_ns):
    if refresh_ns <= long_gap_ns / 2 or refresh_ns >= long_gap_ns:
        raise ValueError("Expected a long-gap threshold between one and two display refresh periods")
    frames = sorted({
        int(row["actual_present_ns"]): (int(row["desired_present_ns"]), int(row["frame_ready_ns"]))
        for row in rows if valid_timestamp(int(row["actual_present_ns"]))
    }.items())
    if len(frames) < 2:
        raise ValueError("At least two valid presentation timestamps are required")
    by_actual, by_ready = group_stages(stages)
    actual_keys, ready_keys = sorted(by_actual), sorted(by_ready)
    recorded_ready_counts = Counter(ready for _, (_, ready) in frames)
    sample_stages = {}
    ready_crosscheck = []
    linkage = Counter()
    for actual, (desired, recorded_ready) in frames:
        exact = match_stages(actual, by_actual, actual_keys, tolerance_ns)
        method = "present_fence"
        # FrameTracker may report desired time as its fallback for an invalid ready fence.
        valid_reported_ready = valid_timestamp(recorded_ready) and recorded_ready != desired
        if exact is None and valid_reported_ready and recorded_ready_counts[recorded_ready] == 1:
            exact = match_stages(recorded_ready, by_ready, ready_keys, FENCE_MATCH_NS)
            method = "ready_fence"
        if exact and max(exact[:2]) <= actual + FENCE_MATCH_NS:
            ready, latch, queue = exact
            linkage[method] += 1
            if valid_reported_ready:
                ready_crosscheck.append(abs(ready - recorded_ready))
        else:
            ready = recorded_ready if valid_reported_ready else None
            latch, queue = None, None
        if ready is None or ready > actual:
            ready, latch, queue = None, None, None
        sample_stages[actual] = ready, latch, queue

    queue_ages = sorted(actual - queue for actual, (_, _, queue) in sample_stages.items()
                        if queue is not None and queue <= actual)
    queue_to_present = None
    if queue_ages:
        queue_to_present = {
            "samples": len(queue_ages),
            "median_ms": round(statistics.median(queue_ages) / NS_PER_MS, 3),
            "p95_ms": round(queue_ages[(95 * len(queue_ages) - 1) // 100] / NS_PER_MS, 3),
        }

    counts = {"regular": Counter(), "long": Counter()}
    shifts = {"regular": [], "long": []}
    latch_shifts = {"regular": [], "long": []}
    queue_shifts = {"regular": [], "long": []}
    intervals = []
    for (previous, _), (actual, _) in zip(frames, frames[1:]):
        gap = actual - previous
        intervals.append(gap)
        cohort = "long" if gap > long_gap_ns else "regular"
        summary = counts[cohort]
        summary["intervals"] += 1
        ready, latch, queue = sample_stages[actual]
        earlier_ready, earlier_latch, earlier_queue = sample_stages[previous]
        if latch is not None:
            summary["linked_latches"] += 1
        if ready is None:
            summary["unknown_readiness"] += 1
            continue
        summary["valid_readiness"] += 1
        if earlier_ready is not None:
            readiness_excess = ready - earlier_ready - refresh_ns
            downstream_change = (actual - ready) - (previous - earlier_ready)
            shifts[cohort].append((readiness_excess, downstream_change))
            if queue is not None and earlier_queue is not None:
                queue_shifts[cohort].append((queue - earlier_queue - refresh_ns,
                                            (ready - queue) - (earlier_ready - earlier_queue)))
            if latch is not None and earlier_latch is not None:
                latch_shifts[cohort].append(((latch - ready) - (earlier_latch - earlier_ready),
                                            (actual - latch) - (previous - earlier_latch)))
        first_refresh = previous + refresh_ns
        if ready > first_refresh + tolerance_ns:
            summary["ready_after_first_refresh"] += 1
        elif ready >= first_refresh - tolerance_ns:
            summary["ready_near_first_refresh"] += 1
        elif latch is None:
            summary["ready_before_refresh_latch_unknown"] += 1
        elif latch > first_refresh + tolerance_ns:
            summary["ready_before_refresh_latched_after"] += 1
        elif latch >= first_refresh - tolerance_ns:
            summary["ready_before_refresh_latched_near"] += 1
        else:
            summary["ready_and_latched_before_first_refresh"] += 1
    decomposition = {}
    for cohort, samples in shifts.items():
        if not samples:
            continue
        waiting_before_latch = latch_shifts[cohort]
        result = {
            "paired_ready_intervals": len(samples),
            "ready_cadence_dominant": sum(before > after for before, after in samples),
            "downstream_delay_dominant": sum(after > before for before, after in samples),
            "median_ready_cadence_excess_ms": round(statistics.median(before for before, _ in samples) / NS_PER_MS, 3),
            "median_ready_to_present_change_ms": round(statistics.median(after for _, after in samples) / NS_PER_MS, 3),
            "paired_latch_intervals": len(waiting_before_latch),
        }
        if waiting_before_latch:
            result["median_ready_to_latch_change_ms"] = round(
                statistics.median(before for before, _ in waiting_before_latch) / NS_PER_MS, 3
            )
            result["median_latch_to_present_change_ms"] = round(
                statistics.median(after for _, after in waiting_before_latch) / NS_PER_MS, 3
            )
        paired_queues = queue_shifts[cohort]
        if paired_queues:
            result["paired_queue_intervals"] = len(paired_queues)
            result["queue_cadence_dominant"] = sum(before > after for before, after in paired_queues)
            result["median_queue_cadence_excess_ms"] = round(
                statistics.median(before for before, _ in paired_queues) / NS_PER_MS, 3
            )
            result["median_queue_to_ready_change_ms"] = round(
                statistics.median(after for _, after in paired_queues) / NS_PER_MS, 3
            )
        decomposition[cohort] = result
    return {
        "seconds": round((frames[-1][0] - frames[0][0]) / 1e9, 3),
        "refresh_ns": refresh_ns,
        "long_gap_ns": long_gap_ns,
        "timestamp_tolerance_ns": tolerance_ns,
        "median_gap_ms": round(statistics.median(intervals) / NS_PER_MS, 3),
        "max_gap_ms": round(max(intervals) / NS_PER_MS, 3),
        "stage_present_keys": len(actual_keys),
        "stage_ready_keys": len(ready_keys),
        "frame_linkage": linkage,
        "queue_to_present": queue_to_present,
        "ready_crosscheck_samples": len(ready_crosscheck),
        "ready_crosscheck_within_tolerance": sum(delta <= tolerance_ns for delta in ready_crosscheck),
        "ready_crosscheck_median_error_ns": statistics.median(ready_crosscheck) if ready_crosscheck else None,
        "intervals": counts,
        "decomposition": decomposition,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--stages", type=Path, help="Optional CSV from the FrameTracer stage query")
    parser.add_argument("--long-gap-ms", type=float, default=20)
    parser.add_argument("--tolerance-us", type=int, default=500)
    args = parser.parse_args()
    if args.tolerance_us < 0:
        parser.error("--tolerance-us must be nonnegative")
    try:
        stages = []
        if args.stages:
            with args.stages.open(encoding="utf-8", newline="") as source:
                stages = list(csv.DictReader(source))
        refresh = int((args.run / "surfaceflinger-refresh-ns.txt").read_text().strip())
        with (args.run / "surfaceflinger-frame-times.tsv").open(encoding="utf-8", newline="") as source:
            report = classify(csv.DictReader(source, delimiter="\t"), refresh, stages,
                              int(args.long_gap_ms * NS_PER_MS),
                              args.tolerance_us * 1000)
    except (OSError, ValueError, OverflowError, KeyError) as error:
        parser.exit(1, f"Could not analyze frame delivery: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
