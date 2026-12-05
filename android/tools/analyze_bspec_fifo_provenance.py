#!/usr/bin/env python3
"""Join opening FIFO reads to the pinned EE producers and renderer transfer setup."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from analyze_bspec_windows import MONOTONIC_LOG
from analyze_fifo_shader_waits import analyze


def join_reads(lines, pid):
    renderer = analyze(lines, pid)
    wrappers = {}
    producers = defaultdict(list)
    guests = []
    setups = []
    for line in lines:
        record = MONOTONIC_LOG.match(line)
        if not record or int(record[3]) != pid:
            continue
        event, _, payload = record[5].partition(" ")
        if record[4] == "GT4VulkanTiming" and event == "gs_fifo_trxdir_seen":
            fields = dict(field.split("=", 1) for field in payload.split())
            setups.append({key: int(value) for key, value in fields.items()})
            continue
        if record[4] != "GT4Recomp-game" or event not in ("gt4_fifo_wrapper", "gt4_fifo_producer", "gt4_fifo_guest"):
            continue
        fields = dict(field.split("=", 1) for field in payload.split())
        destination = fields["dst"]
        if event == "gt4_fifo_wrapper":
            wrappers[destination] = fields["caller"]
        elif event == "gt4_fifo_producer":
            fields["wrapper_caller"] = wrappers.pop(destination, None) if fields["caller"] == "00105a50" else None
            producers[destination].append(fields)
        else:
            guests.append(fields)

    joined = []
    for guest in guests:
        begin, end = int(guest["begin_ns"]), int(guest["end_ns"])
        fifo = [row for row in renderer if row["qwords"] == int(guest["qwords"]) and begin <= row["begin_ns"] <= end]
        if len(fifo) != 1:
            joined.append({"guest": guest, "match_error": "renderer FIFO missing or ambiguous"})
            continue
        transfer = fifo[0]
        identity = transfer.get("fifo_identity", {})
        source = identity.get("source", {})
        setup_lead = identity.get("setup_lead_ns")
        service_begin = transfer["service_begin_ns"]
        setup = None
        if setup_lead is not None and service_begin is not None:
            setup_begin = transfer["begin_ns"] - setup_lead
            matches = [row["time_ns"] for row in setups
                       if setup_begin <= row["time_ns"] <= service_begin and all(
                           row[key] == source.get(key) for key in ("sbp", "width", "height"))]
            if len(matches) == 1:
                setup = {"time_ns": matches[0], "lead_to_guest_ns": begin - matches[0],
                         "lead_to_service_ns": service_begin - matches[0]}
        producer = next((row for row in reversed(producers[guest["dst"]])
                         if int(row["time_ns"]) <= begin and all(
                             int(row[key]) == source.get(key) for key in ("sbp", "width", "height"))), None)
        joined.append({"guest": guest, "renderer": transfer, "producer": producer, "gs_setup": setup})
    return joined


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--pid", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(join_reads(args.log.read_text().splitlines(), args.pid), indent=2))


if __name__ == "__main__":
    main()
