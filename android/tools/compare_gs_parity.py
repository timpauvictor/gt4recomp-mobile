#!/usr/bin/env python3
"""Compare two complete GT4-dev GS dump playback logs."""

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import sys


START = re.compile(r"start expected_frames=(\d+)")
FRAME = re.compile(r"frame=(\d+) packet=(\d+) size=(\d+)x(\d+) sha256=([0-9a-f]{64})")
END = re.compile(r"end expected_frames=(\d+) observed_frames=(\d+) hashed_frames=(\d+)")
FIFO = re.compile(r"packet=(\d+) qwords=([1-9]\d*) sha256=([0-9a-f]{64})")


@dataclass(frozen=True)
class Frame:
    packet: int
    width: int
    height: int
    sha256: str


def parse_frames(lines):
    expected = None
    complete = False
    frames = []
    for line in lines:
        _, marker, record = line.strip().partition("GS parity ")
        if not marker or record.startswith("input: "):
            continue
        if complete:
            raise ValueError("Multiple parity sessions or records after completion")
        if start := START.fullmatch(record):
            if expected is not None or int(start[1]) == 0:
                raise ValueError("Duplicate or empty parity start")
            expected = int(start[1])
        elif match := FRAME.fullmatch(record):
            index, packet, width, height = map(int, match.groups()[:4])
            if expected is None or index != len(frames) + 1 or index > expected:
                raise ValueError(f"Unexpected parity frame {index}")
            if width == 0 or height == 0 or (frames and packet <= frames[-1].packet):
                raise ValueError(f"Invalid dimensions or packet order in parity frame {index}")
            frames.append(Frame(packet, width, height, match[5]))
        elif end := END.fullmatch(record):
            if expected is None or any(int(count) != expected for count in end.groups()) or len(frames) != expected:
                raise ValueError("Incomplete parity playback")
            complete = True
        else:
            raise ValueError(f"Invalid or failed parity record: {record}")
    if not complete:
        raise ValueError("Missing parity completion record")
    return frames


def compare(baseline, candidate):
    if len(baseline) != len(candidate):
        raise ValueError(f"Frame counts differ ({len(baseline)} vs {len(candidate)})")
    differences = [index for index, (a, b) in enumerate(zip(baseline, candidate), 1) if a != b]
    if differences:
        first = differences[0]
        raise ValueError(f"{len(differences)} frame(s) differ, first frame {first}: "
                         f"{baseline[first - 1]} vs {candidate[first - 1]}")


def parse_fifo(lines, expected_count):
    replies = {}
    last_packet = -1
    for line in lines:
        _, marker, record = line.strip().partition("GS FIFO parity ")
        if not marker:
            continue
        match = FIFO.fullmatch(record)
        if match is None:
            raise ValueError(f"Invalid FIFO parity record: {record}")
        packet, qwords = map(int, match.groups()[:2])
        if packet <= last_packet:
            raise ValueError(f"Unexpected FIFO packet {packet} after {last_packet}")
        replies[packet] = (qwords, match[3])
        last_packet = packet
    if len(replies) != expected_count:
        raise ValueError(f"Expected {expected_count} FIFO replies, found {len(replies)}")
    return replies


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--fifo-count", type=int, help="Require and compare this many FIFO replies")
    args = parser.parse_args()
    if args.fifo_count is not None and args.fifo_count < 0:
        parser.error("--fifo-count must be nonnegative")
    try:
        baseline_lines = args.baseline.read_text(encoding="utf-8").splitlines()
        candidate_lines = args.candidate.read_text(encoding="utf-8").splitlines()
        baseline = parse_frames(baseline_lines)
        candidate = parse_frames(candidate_lines)
        compare(baseline, candidate)
        if args.fifo_count is not None:
            baseline_fifo = parse_fifo(baseline_lines, args.fifo_count)
            candidate_fifo = parse_fifo(candidate_lines, args.fifo_count)
            for packet in sorted(baseline_fifo.keys() | candidate_fifo.keys()):
                if baseline_fifo.get(packet) != candidate_fifo.get(packet):
                    raise ValueError(f"FIFO reply differs at packet {packet}")
    except (OSError, ValueError) as error:
        print(f"GS parity check failed: {error}", file=sys.stderr)
        return 1
    print(f"GS parity: all {len(baseline)} frame SHA-256 hashes, packet indices and dimensions match")
    if args.fifo_count is not None:
        print(f"GS FIFO parity: all {args.fifo_count} reply sizes, packet indices and SHA-256 hashes match")
    return 0


if __name__ == "__main__":
    sys.exit(main())
