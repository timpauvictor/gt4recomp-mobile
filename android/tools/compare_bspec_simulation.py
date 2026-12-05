#!/usr/bin/env python3
"""Compare replayed race clocks and simulation digests at matching VBlanks."""

import argparse
import csv
from pathlib import Path
import re


def read_race_state(path, start, stop):
    rows = {}
    previous = -1
    with path.open(newline="") as log:
        reader = csv.DictReader(log)
        required = {"vblank", "race", "rendered", "clock", "digest"}
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError(f"{path}: missing race-state fields")
        for row in reader:
            vblank = int(row["vblank"])
            if not start <= vblank <= stop:
                continue
            if vblank <= previous:
                raise ValueError(f"{path}: duplicate or unordered VBlank {vblank}")
            previous = vblank
            if row["race"] != "1" or row["rendered"] != "1":
                raise ValueError(f"{path}: selected interval contains a non-racing or skipped frame at VBlank {vblank}")
            clock = int(row["clock"])
            digest = row["digest"]
            if clock < 0 or not re.fullmatch(r"[0-9a-f]{16}", digest) or digest == "0000000000000000":
                raise ValueError(f"{path}: invalid race state at VBlank {vblank}")
            rows[vblank] = (clock, digest)
    if not rows or min(rows) != start or max(rows) != stop:
        raise ValueError(f"{path}: missing one or both interval endpoints {start}–{stop}")
    if len({clock for clock, _ in rows.values()}) < 2:
        raise ValueError(f"{path}: race clock did not advance in selected interval")
    return rows


GS_FRAME_HASH = re.compile(r"\bgs_live_frame frame=(\d+) size=(\d+x\d+) sha256=([0-9a-f]{64})$")


def read_gs_frames(path, first, last):
    frames = {}
    with path.open() as log:
        for line in log:
            match = GS_FRAME_HASH.search(line.rstrip())
            if not match:
                continue
            ordinal = int(match[1])
            if first <= ordinal <= last:
                if ordinal in frames:
                    raise ValueError(f"{path}: duplicate GS frame {ordinal}")
                frames[ordinal] = (match[2], match[3])
    missing = set(range(first, last + 1)) - frames.keys()
    if missing:
        raise ValueError(f"{path}: missing GS frame {min(missing)}")
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--start", type=int, required=True, help="First race VBlank to include")
    parser.add_argument("--stop", type=int, required=True, help="Last race VBlank to include")
    parser.add_argument("--gs-frame-logs", type=Path, nargs=2, metavar=("REFERENCE", "CANDIDATE"))
    parser.add_argument("--gs-frame-range", type=int, nargs=2, metavar=("FIRST", "LAST"))
    args = parser.parse_args()
    if bool(args.gs_frame_logs) != bool(args.gs_frame_range):
        parser.error("--gs-frame-logs and --gs-frame-range must be used together")
    if args.gs_frame_range and not 0 < args.gs_frame_range[0] <= args.gs_frame_range[1] < args.gs_frame_range[0] + 240:
        parser.error("expected an inclusive range of 1 to 240 positive GS frame ordinals")
    if not 0 < args.start < args.stop:
        parser.error("expected 0 < start < stop")
    try:
        reference = read_race_state(args.reference, args.start, args.stop)
        candidate = read_race_state(args.candidate, args.start, args.stop)
        if reference.keys() != candidate.keys():
            missing = min(reference.keys() ^ candidate.keys())
            raise ValueError(f"Race-state coverage differs at VBlank {missing}")
        for vblank, original in reference.items():
            if original != candidate[vblank]:
                kind = "clock" if original[0] != candidate[vblank][0] else "simulation digest"
                raise ValueError(f"First {kind} mismatch at VBlank {vblank}")
        if args.gs_frame_logs:
            first, last = args.gs_frame_range
            original_frames = read_gs_frames(args.gs_frame_logs[0], first, last)
            candidate_frames = read_gs_frames(args.gs_frame_logs[1], first, last)
            for ordinal in sorted(original_frames):
                if original_frames[ordinal] != candidate_frames[ordinal]:
                    raise ValueError(f"First composed GS frame mismatch at VSync {ordinal}")
            print(f"All {last - first + 1} composed GS frames match across VSyncs {first}–{last}")
    except (OSError, ValueError, TypeError) as error:
        parser.exit(1, f"{error}\n")
    print(f"All {len(reference)} race clocks and simulation digests match across VBlanks {args.start}–{args.stop}")


if __name__ == "__main__":
    main()
