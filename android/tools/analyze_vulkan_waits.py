#!/usr/bin/env python3
"""Summarize Vulkan host-call spans alongside SurfaceFlinger presentation gaps."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
import io
import json
import math
from pathlib import Path
import re
import statistics
import tarfile

SPAN = re.compile(r"vk_wait op=(\w+) begin_ns=(\d+) end_ns=(\d+) result=(-?\d+)")
NS_PER_MS = 1_000_000


@contextmanager
def open_run(path):
    if path.is_dir():
        with (path / "vulkan-waits.log").open(encoding="utf-8") as trace, (
            path / "present-times-ns.txt"
        ).open(encoding="utf-8") as timestamps:
            yield trace, timestamps
        return

    root = path.name.removesuffix(".tar.gz")
    with tarfile.open(path, "r:gz") as archive, (
        io.TextIOWrapper(archive.extractfile(f"{root}/vulkan-waits.log"), encoding="utf-8")
    ) as trace, (
        io.TextIOWrapper(archive.extractfile(f"{root}/present-times-ns.txt"), encoding="utf-8")
    ) as timestamps:
        yield trace, timestamps


def count_overlaps(spans, gaps):
    index = 0
    latest_end = 0
    overlaps = 0
    for start, end in gaps:
        while index < len(spans) and spans[index][0] < end:
            latest_end = max(latest_end, spans[index][1])
            index += 1
        overlaps += latest_end > start
    return overlaps


def summarize(trace, timestamps, threshold_ms):
    stamps = sorted({int(line) for line in timestamps if line.strip().isdecimal()})
    if len(stamps) < 2:
        raise ValueError("At least two presentation timestamps are required")
    by_operation = defaultdict(list)
    first, last = stamps[0], stamps[-1]
    parsed = 0
    for line in trace:
        match = SPAN.search(line)
        if not match:
            continue
        name, start, end, result = match.groups()
        start, end = int(start), int(end)
        if end < start:
            continue
        parsed += 1
        if start < last and end > first:
            by_operation[name].append((start, end, int(result)))
    threshold_ns = threshold_ms * NS_PER_MS
    gaps = [(start, end) for start, end in zip(stamps, stamps[1:])]
    long_gaps = [(start, end) for start, end in gaps if end - start > threshold_ns]
    regular_gaps = [(start, end) for start, end in gaps if end - start <= threshold_ns]
    operations = {}
    for name, spans in sorted(by_operation.items()):
        spans.sort()
        durations = sorted((end - start) / NS_PER_MS for start, end, _ in spans)
        long_spans = [span for span in spans if span[1] - span[0] > threshold_ns]
        operations[name] = {
            "spans": len(spans),
            "spans_over_threshold": len(long_spans),
            "long_gaps_overlapping_spans_over_threshold": count_overlaps(long_spans, long_gaps),
            "nonzero_results": sum(result != 0 for _, _, result in spans),
            "median_ms": round(statistics.median(durations), 3),
            "p95_ms": round(durations[(95 * len(durations) - 1) // 100], 3),
            "max_ms": round(durations[-1], 3),
            "overlapping_long_gaps": count_overlaps(spans, long_gaps),
            "overlapping_regular_gaps": count_overlaps(spans, regular_gaps),
        }
    return {
        "duration_seconds": round((last - first) / 1e9, 3),
        "display_intervals": len(gaps),
        "long_gap_threshold_ms": threshold_ms,
        "long_display_gaps": len(long_gaps),
        "max_display_gap_ms": round(max(end - start for start, end in gaps) / NS_PER_MS, 3),
        "trace_rows_parsed": parsed,
        "operations": operations,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Run directory or .tar.gz archive")
    parser.add_argument("--long-gap-ms", type=float, default=20.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not math.isfinite(args.long_gap_ms) or args.long_gap_ms <= 0:
        parser.error("--long-gap-ms must be positive and finite")
    try:
        with open_run(args.run) as (trace, timestamps):
            summary = summarize(trace, timestamps, args.long_gap_ms)
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        parser.exit(1, f"Could not analyze Vulkan waits: {error}\n")
    if args.json:
        print(json.dumps(summary, indent=2))
        return
    print(f"{summary['duration_seconds']} s; {summary['long_display_gaps']}/"
          f"{summary['display_intervals']} display intervals over {args.long_gap_ms:g} ms")
    print(f"Parsed {summary['trace_rows_parsed']} Vulkan spans including activity outside presentation capture")
    for name, counts in summary["operations"].items():
        print(f"{name}: {counts['spans']} spans, median {counts['median_ms']} ms, p95 {counts['p95_ms']} ms, "
              f"max {counts['max_ms']} ms; overlaps {counts['overlapping_long_gaps']} long and "
              f"{counts['overlapping_regular_gaps']} regular display intervals")


if __name__ == "__main__":
    main()
