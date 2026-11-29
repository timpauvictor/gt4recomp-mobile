#!/usr/bin/env python3
"""Compare CPU samples in exactly joined renderer acquire-to-submit windows."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
import json
from pathlib import Path
from statistics import median


SAMPLE_FIELDS = {"time_ns", "tid", "leaf", "dso"}
INTERVAL_FIELDS = {"cohort", "renderer_tid", "acquire_end_ns", "cpu_submit_ns"}
COHORTS = ("regular", "long")


@dataclass(frozen=True, order=True)
class Window:
    start: int
    end: int
    cohort: str


def eligible_windows(intervals, tid, start_ns, end_ns, coverage):
    candidates = []
    for row in intervals:
        coverage["tagged_intervals"] += 1
        if row["cohort"] not in COHORTS:
            raise ValueError(f"Unknown interval cohort {row['cohort']!r}")
        if not row["renderer_tid"]:
            coverage["intervals_without_renderer_tid"] += 1
            continue
        if int(row["renderer_tid"]) != tid:
            coverage["intervals_other_thread"] += 1
            continue
        if not row["acquire_end_ns"] or not row["cpu_submit_ns"]:
            coverage["intervals_without_window"] += 1
            continue
        begin, end = int(row["acquire_end_ns"]), int(row["cpu_submit_ns"])
        if not 0 < begin < end:
            coverage["intervals_invalid_window"] += 1
        elif not start_ns <= begin < end <= end_ns:
            coverage["intervals_outside_recording"] += 1
        else:
            candidates.append(Window(begin, end, row["cohort"]))

    windows = []
    group = []
    boundary = 0
    for window in sorted(candidates):
        if group and window.start >= boundary:
            if len(group) == 1:
                windows.extend(group)
            else:
                coverage["intervals_overlapping"] += len(group)
            group.clear()
        group.append(window)
        boundary = max(boundary, window.end)
    if len(group) == 1:
        windows.extend(group)
    elif group:
        coverage["intervals_overlapping"] += len(group)
    return windows


def analyze(intervals, samples, tid, start_ns, end_ns, top=12):
    if tid <= 0 or not 0 < start_ns < end_ns or top <= 0:
        raise ValueError("Expected positive TID, ordered recording times and a positive report limit")
    coverage = Counter()
    windows = eligible_windows(intervals, tid, start_ns, end_ns, coverage)
    starts = [window.start for window in windows]
    by_window = Counter()
    dsos = defaultdict(Counter)
    functions = defaultdict(Counter)
    callers = defaultdict(Counter)
    for row in samples:
        coverage["stack_samples"] += 1
        if int(row["tid"]) != tid:
            coverage["samples_other_thread"] += 1
            continue
        instant = int(row["time_ns"])
        if not start_ns <= instant < end_ns:
            coverage["samples_outside_recording"] += 1
            continue
        index = bisect_right(starts, instant) - 1
        if index < 0 or instant >= windows[index].end:
            coverage["samples_outside_eligible_windows"] += 1
            continue
        coverage["samples_joined"] += 1
        by_window[index] += 1
        cohort = windows[index].cohort
        dso = row["dso"].strip() or "[unknown]"
        leaf = row["leaf"].strip() or "[unknown]"
        dsos[cohort][dso] += 1
        functions[cohort][dso, leaf] += 1
        if caller := (row.get("caller") or "").strip():
            callers[cohort][dso, leaf, caller] += 1

    cohorts = {}
    for cohort in COHORTS:
        indices = [index for index, window in enumerate(windows) if window.cohort == cohort]
        counts = [by_window[index] for index in indices]
        durations_ms = [(windows[index].end - windows[index].start) / 1e6 for index in indices]
        cohorts[cohort] = {
            "windows": len(indices),
            "windows_with_samples": sum(count > 0 for count in counts),
            "median_window_ms": round(median(durations_ms), 6) if durations_ms else None,
            "samples": sum(counts),
            "top_leaf_dsos": [{"dso": dso, "samples": count} for dso, count in dsos[cohort].most_common(top)],
            "top_leaf_functions": [{"dso": dso, "leaf": leaf, "samples": count}
                                   for (dso, leaf), count in functions[cohort].most_common(top)],
            "top_leaf_caller_pairs": [{"dso": dso, "leaf": leaf, "caller": caller, "samples": count}
                                      for (dso, leaf, caller), count in callers[cohort].most_common(top)],
        }
    return {
        "renderer_tid": tid,
        "recording_start_ns": start_ns,
        "recording_end_ns": end_ns,
        "coverage": dict(sorted(coverage.items())),
        "cohorts": cohorts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("intervals", type=Path, help="Vulkan analyzer --intervals-csv output")
    parser.add_argument("samples", type=Path, help="Sample CSV with monotonic time_ns, tid, leaf, dso and optional caller")
    parser.add_argument("--tid", type=int, required=True)
    parser.add_argument("--start-ns", type=int, required=True, help="Monotonic recording coverage start")
    parser.add_argument("--end-ns", type=int, required=True, help="Monotonic recording coverage end, exclusive")
    parser.add_argument("--top", type=int, default=12)
    args = parser.parse_args()
    try:
        with args.intervals.open(encoding="utf-8", newline="") as intervals, (
            args.samples.open(encoding="utf-8", newline="")
        ) as samples:
            frames, stacks = csv.DictReader(intervals), csv.DictReader(samples)
            if not INTERVAL_FIELDS <= set(frames.fieldnames or ()) or not SAMPLE_FIELDS <= set(stacks.fieldnames or ()):
                raise ValueError("Missing required columns in intervals or samples")
            report = analyze(frames, stacks, args.tid, args.start_ns, args.end_ns, args.top)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Could not analyze renderer profile: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
