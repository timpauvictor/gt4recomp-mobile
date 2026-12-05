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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--start", type=int, required=True, help="First race VBlank to include")
    parser.add_argument("--stop", type=int, required=True, help="Last race VBlank to include")
    args = parser.parse_args()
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
    except (OSError, ValueError, TypeError) as error:
        parser.exit(1, f"{error}\n")
    print(f"All {len(reference)} race clocks and simulation digests match across VBlanks {args.start}–{args.stop}")


if __name__ == "__main__":
    main()
