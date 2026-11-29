#!/usr/bin/env python3
"""Report individual display gaps using exact SurfaceFlinger buffer evidence."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

from analyze_frame_delivery import NS_PER_MS, valid_timestamp


def timestamp(row, key):
    value = row.get(key, "")
    return int(value) if value.isdecimal() and valid_timestamp(int(value)) else None


def stage_index(stages):
    by_present = defaultdict(list)
    for row in stages:
        present = timestamp(row, "present_ns")
        if row["present_events"] == "1" and present is not None:
            by_present[present].append(row)
    return by_present


def match_buffer(frame, present, by_present):
    candidates = by_present.get(present, ())
    reported_ready = timestamp(frame, "frame_ready_ns")
    if reported_ready == timestamp(frame, "desired_present_ns"):
        reported_ready = None
    if len(candidates) > 1 and reported_ready is not None:
        # Resolve a shared display-present fence by the exact acquire-fence timestamp.
        candidates = [
            row for row in candidates if row["ready_events"] == "1" and
            timestamp(row, "ready_ns") == reported_ready
        ]
    if len(candidates) != 1:
        return {}
    row, = candidates
    ready = timestamp(row, "ready_ns") if row["ready_events"] == "1" else None
    latch = timestamp(row, "latch_ns") if row["latch_events"] == "1" else None
    queue = timestamp(row, "queue_ns")
    if ready is not None and reported_ready is not None and ready != reported_ready:
        ready = None
    return {
        "layer_name": row["layer_name"],
        "buffer_frame": int(row["frame_number"]),
        "buffer_track": row["buffer_track"],
        "queue_ns": queue if queue is not None and queue <= present else None,
        "ready_ns": ready if ready is not None and ready <= present else None,
        "latch_ns": latch if latch is not None and latch <= present else None,
    }


def first_refresh_status(buffer, refresh, tolerance):
    ready = buffer.get("ready_ns")
    if ready is None:
        return "readiness_unknown"
    if ready > refresh + tolerance:
        return "ready_after_expected_refresh"
    if ready >= refresh - tolerance:
        return "ready_near_expected_refresh"
    latch = buffer.get("latch_ns")
    if latch is None:
        return "ready_before_expected_refresh_latch_unknown"
    if latch > refresh + tolerance:
        return "ready_before_expected_refresh_latched_after"
    if latch >= refresh - tolerance:
        return "ready_before_expected_refresh_latched_near"
    return "ready_and_latched_before_expected_refresh"


def inspect_gaps(frames, stages, handoffs, refresh_ns, gap_ns, tolerance_ns):
    if not 0 <= tolerance_ns < refresh_ns < gap_ns < 2 * refresh_ns:
        raise ValueError("Expected positive refresh and a gap threshold between one and two refresh periods")
    measured = defaultdict(list)
    for row in frames:
        present = timestamp(row, "actual_present_ns")
        if present is not None:
            measured[present].append(row)
    if len(measured) < 2:
        raise ValueError("At least two actual presentation timestamps are required")

    by_present = stage_index(stages)
    presents = sorted(measured)
    buffers = [
        match_buffer(rows[0], present, by_present) if len(rows) == 1 else {}
        for present in presents for rows in (measured[present],)
    ]
    # These are events within the gap window, not associations to either buffer.
    handoff_times = sorted({
        instant for row in handoffs if (instant := timestamp(row, "handoff_ns")) is not None
    })
    classifications = Counter()
    gaps = []
    for previous, present, earlier, buffer in zip(presents, presents[1:], buffers, buffers[1:]):
        gap = present - previous
        if gap <= gap_ns:
            continue
        first_refresh = previous + refresh_ns
        status = first_refresh_status(buffer, first_refresh, tolerance_ns)
        classifications[status] += 1
        first_handoff = bisect_right(handoff_times, previous)
        end_handoff = bisect_right(handoff_times, present)
        gaps.append({
            "gap_ms": round(gap / NS_PER_MS, 6),
            "previous_present_ns": previous,
            "present_ns": present,
            "expected_first_refresh_ns": first_refresh,
            "first_refresh_status": status,
            **{f"previous_{key}": earlier.get(key) for key in BUFFER_FIELDS},
            **{key: buffer.get(key) for key in BUFFER_FIELDS},
            "handoffs_in_gap": end_handoff - first_handoff,
            "last_handoff_in_gap_ns": handoff_times[end_handoff - 1] if end_handoff > first_handoff else None,
        })
    gaps.sort(key=lambda row: (-row["gap_ms"], row["present_ns"]))
    summary = {
        "display_intervals": len(presents) - 1,
        "linked_display_frames": sum(bool(buffer) for buffer in buffers),
        "long_display_gaps": len(gaps),
        "long_gaps_with_both_buffer_keys": sum(
            row["buffer_frame"] is not None and row["previous_buffer_frame"] is not None for row in gaps
        ),
        "expected_refresh_status": classifications,
        "refresh_ns": refresh_ns,
        "long_gap_ns": gap_ns,
        "refresh_tolerance_ns": tolerance_ns,
        "handoff_events_in_input": len(handoff_times),
        "handoff_columns_are_window_context_only": True,
    }
    return summary, gaps


BUFFER_FIELDS = ("layer_name", "buffer_frame", "buffer_track", "queue_ns", "ready_ns", "latch_ns")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--stages", type=Path, required=True, help="CSV from retroid_frame_stages.sql")
    parser.add_argument("--csv", type=Path, help="Write all long gaps in descending duration")
    parser.add_argument("--long-gap-ms", type=float, default=20)
    parser.add_argument("--tolerance-us", type=int, default=500)
    args = parser.parse_args()
    try:
        refresh = int((args.run / "surfaceflinger-refresh-ns.txt").read_text().strip())
        with (args.run / "surfaceflinger-frame-times.tsv").open(encoding="utf-8", newline="") as frames, (
            args.stages.open(encoding="utf-8", newline="")
        ) as stages:
            handoffs = []
            source_path = args.run / "gpu-handoffs.csv"
            if source_path.is_file():
                with source_path.open(encoding="utf-8", newline="") as source:
                    handoffs = list(csv.DictReader(source))
            summary, gaps = inspect_gaps(
                csv.DictReader(frames, delimiter="\t"), csv.DictReader(stages), handoffs,
                refresh, int(args.long_gap_ms * NS_PER_MS), args.tolerance_us * 1000,
            )
        if args.csv and gaps:
            with args.csv.open("w", encoding="utf-8", newline="") as output:
                writer = csv.DictWriter(output, fieldnames=list(gaps[0]))
                writer.writeheader()
                writer.writerows(gaps)
    except (OSError, ValueError, OverflowError, KeyError) as error:
        parser.exit(1, f"Could not analyze display gaps: {error}\n")
    print(json.dumps({**summary, "worst_gaps": gaps[:5]}, indent=2))


if __name__ == "__main__":
    main()
