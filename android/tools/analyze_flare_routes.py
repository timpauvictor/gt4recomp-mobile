#!/usr/bin/env python3
"""Join Android flare producer state, DMA references and renderer GIF observations."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from analyze_bspec_windows import MONOTONIC_LOG


def physical(address):
    return int(address, 16) & 0x1fffffff


def summarize(log, pid):
    producers = {}
    table_addresses = {}
    consumer_destinations = defaultdict(set)
    routes = defaultdict(Counter)
    references = defaultdict(set)
    packets = defaultdict(Counter)
    replies = set()
    pending = None
    for line in log:
        item = MONOTONIC_LOG.match(line)
        if not item or int(item[3]) != pid:
            continue
        event, _, args = item[5].partition(" ")
        if event not in (
            "gt4_flare_pre_fifo", "gt4_flare_table", "gt4_flare_consumer_family",
            "gt4_flare_emitted_ref", "gs_flare_read", "gs_flare_path1",
        ):
            continue
        fields = dict(field.split("=", 1) for field in args.split())
        if event == "gt4_flare_pre_fifo":
            pending = fields
        elif event == "gt4_flare_table":
            generation = int(fields["gen"])
            table_addresses[generation] = physical(fields["base"])
            if pending and physical(pending["dst"]) == table_addresses[generation]:
                producers[generation] = pending
            pending = None
        elif event == "gt4_flare_consumer_family":
            generation = int(fields["gen"])
            routes[generation][fields["caller"]] += 1
            consumer_destinations[generation].add(physical(fields["dst"]))
        elif event == "gt4_flare_emitted_ref":
            references[int(fields["gen"])].add(int(fields["offset"]) // 16)
        elif event == "gs_flare_read":
            replies.add(int(fields["generation"]))
        elif event == "gs_flare_path1":
            packets[int(fields["generation"])][int(fields["qwords"])] += 1

    states = Counter(tuple(fields[key] for key in (
        "caller", "n2568", "f2600", "f2604", "f2608", "n2612", "n6216",
    )) for fields in producers.values())
    return {
        "accurate_fifo_replies": len(replies),
        "matched_pre_fifo_observations": len(producers),
        "pre_fifo_state_counts": [{"state": state, "count": count} for state, count in states.most_common()],
        "without_pre_fifo_observation": sorted(replies - producers.keys()),
        "without_consumer_entry": sorted(replies - routes.keys()),
        "with_consumer_address_mismatch": sorted(
            generation for generation in replies & consumer_destinations.keys()
            if consumer_destinations[generation] != {table_addresses.get(generation)}
        ),
        "without_emitted_table_ref": sorted(replies - references.keys()),
        "without_tagged_path1": sorted(replies - packets.keys()),
        "generations": [{
            "generation": generation,
            "pre_fifo": producers.get(generation),
            "consumer_callers": dict(routes[generation]),
            "table_qwords_referenced": sorted(references[generation]),
            "path1_packet_sizes": dict(packets[generation]),
        } for generation in sorted(replies | producers.keys() | routes.keys() | references.keys() | packets.keys())],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--pid", type=int, required=True)
    args = parser.parse_args()
    with args.log.open() as log:
        print(json.dumps(summarize(log, args.pid), indent=2))


if __name__ == "__main__":
    main()
