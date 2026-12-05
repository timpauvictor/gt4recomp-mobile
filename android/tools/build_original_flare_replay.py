#!/usr/bin/env python3
"""Rebuild a tagged GS capture using paired original VU flare packets."""

import argparse
from collections import Counter
from pathlib import Path
import struct
import subprocess


PAIR_HEADER = struct.Struct("<5Q")
TRANSFER_HEADER = struct.Struct("<BBI")
FNV_OFFSET = 0xCBF29CE484222325
FNV_PRIME = 0x100000001B3


def read_pairs(path):
    data = path.read_bytes()
    offset = 0
    pairs = {}
    while offset < len(data):
        key, fingerprint, full_qwords, original_qwords, red = PAIR_HEADER.unpack_from(data, offset)
        offset += PAIR_HEADER.size
        end = offset + original_qwords * 16
        if (full_qwords not in (85, 121, 187) or end > len(data) or
                not ((red == 0 and original_qwords == 1) or (0 < red <= 255 and original_qwords == full_qwords))):
            raise ValueError(f"Invalid paired packet at byte {offset - PAIR_HEADER.size}")
        original = data[offset:end]
        if red == 0 and original[:2] != b"\x00\x80":
            raise ValueError("Zero-visibility original kick must have NLOOP=0 and EOP=1")
        pair_key = (key, fingerprint, full_qwords * 16)
        pair = (red, original)
        if pairs.setdefault(pair_key, pair) != pair:
            raise ValueError(f"Conflicting original kicks for {pair_key}")
        offset = end
    return pairs


def read_tags(path):
    tags = {}
    for row in path.read_text().splitlines():
        index, kind, generation, pixel, size, digest = row.split()
        index, generation, pixel, size = map(int, (index, generation, pixel, size))
        if index < 0 or index in tags or generation <= 0 or not 0 <= pixel < 512 or kind not in ("R", "G"):
            raise ValueError(f"Invalid flare tag: {row}")
        tags[index] = (kind, generation, pixel, size, int(digest, 16))
    return tags


def fingerprint(payload):
    result = FNV_OFFSET
    for byte in payload:
        result = ((result ^ byte) * FNV_PRIME) & 0xFFFFFFFFFFFFFFFF
    return result


def make_original_dump(raw, tags, pairs):
    crc, length = struct.unpack_from("<II", raw)
    offset = 8 + length + 0x2000
    if crc == 0xFFFFFFFF:
        offset += struct.unpack_from("<I", raw, 12)[0]
    if offset > len(raw):
        raise ValueError("Truncated GS dump header")
    output = bytearray(raw[:offset])
    read_tags = []
    counts = Counter()
    generations = set()
    index = 0
    while offset < len(raw):
        start = offset
        kind = raw[offset]
        if kind == 0:
            _, path, length = TRANSFER_HEADER.unpack_from(raw, start)
            offset += TRANSFER_HEADER.size + length
        elif kind in (1, 2, 3):
            offset += (0, 2, 5, 0x2001)[kind]
        else:
            raise ValueError(f"Unknown GS packet type {kind} at packet {index}")
        if offset > len(raw):
            raise ValueError(f"Truncated GS packet {index}")
        record = raw[start:offset]
        if index in tags:
            tag_kind, generation, pixel, size, digest = tags[index]
            if tag_kind == "R":
                if kind != 2 or size != 2048 or struct.unpack_from("<I", record, 1)[0] != 128:
                    raise ValueError(f"Invalid tagged read at packet {index}")
                generations.add(generation)
                read_tags.append(f"{index} R {generation} 0 {size} 0\n")
            else:
                if kind != 0 or path != 3 or length != size or fingerprint(record[TRANSFER_HEADER.size:]) != digest:
                    raise ValueError(f"Tagged transfer does not match packet {index}")
                if generation not in generations:
                    raise ValueError(f"No preceding flare read for packet {index}")
                key = (generation << 32 | pixel, digest, size)
                if key not in pairs:
                    raise ValueError(f"No original kick for packet {index}")
                red, original = pairs[key]
                record = TRANSFER_HEADER.pack(0, 3, len(original)) + original
                counts["zero" if red == 0 else "visible"] += 1
        output.extend(record)
        index += 1
    if any(tag >= index for tag in tags) or not counts:
        raise ValueError("Flare sidecar extends past the dump or contains no paired transfers")
    return output, "".join(read_tags), counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump", type=Path, help="Full-visibility .gs.zst capture")
    parser.add_argument("tags", type=Path, help="Verified sidecar for the capture")
    parser.add_argument("pairs", type=Path, help="Binary same-input VU packet pairs")
    parser.add_argument("original_dump", type=Path)
    parser.add_argument("original_tags", type=Path)
    args = parser.parse_args()
    paths = [item.resolve() for item in vars(args).values()]
    if len(set(paths)) != len(paths):
        parser.error("input and output files must be distinct")
    try:
        raw = subprocess.check_output(["zstd", "-dc", str(args.dump)])
        original, reads, counts = make_original_dump(raw, read_tags(args.tags), read_pairs(args.pairs))
        compressed = subprocess.check_output(["zstd", "-3", "-c"], input=original)
        args.original_dump.write_bytes(compressed)
        args.original_tags.write_text(reads)
    except (OSError, ValueError, struct.error, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Replaced {counts['visible']} visible and {counts['zero']} zero-visibility packets")


if __name__ == "__main__":
    main()
