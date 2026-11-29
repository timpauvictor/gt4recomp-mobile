#!/usr/bin/env python3
"""Export timestamped leaf samples using the Android NDK simpleperf library."""

import argparse
import csv
from importlib import import_module
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--simpleperf-dir", type=Path, required=True, help="NDK simpleperf directory")
    parser.add_argument("--symfs", type=Path, help="Directory with matching binaries and symbols")
    args = parser.parse_args()

    sys.path.insert(0, str(args.simpleperf_dir.resolve()))
    try:
        lib = import_module("simpleperf_report_lib").ReportLib()
        try:
            lib.SetRecordFile(str(args.record))
            if args.symfs:
                lib.SetSymfs(str(args.symfs))
            metadata = lib.MetaInfo()
            if metadata.get("clockid") != "monotonic":
                raise ValueError("The capture must use simpleperf --clockid monotonic")

            start_ns = end_ns = None
            tids = set()
            count = 0
            with args.output.open("w", encoding="utf-8", newline="") as output:
                writer = csv.writer(output)
                writer.writerow(["time_ns", "tid", "leaf", "dso", "caller", "caller_dso"])
                while (sample := lib.GetNextSample()) is not None:
                    symbol = lib.GetSymbolOfCurrentSample()
                    callchain = lib.GetCallChainOfCurrentSample()
                    caller = callchain.entries[0].symbol if callchain.nr else None
                    writer.writerow([sample.time, sample.tid, symbol.symbol_name, symbol.dso_name,
                                     caller.symbol_name if caller else "", caller.dso_name if caller else ""])
                    start_ns = sample.time if start_ns is None else min(start_ns, sample.time)
                    end_ns = sample.time if end_ns is None else max(end_ns, sample.time)
                    tids.add(sample.tid)
                    count += 1
            print(json.dumps({"samples": count, "tids": sorted(tids),
                              "first_sample_ns": start_ns, "last_sample_ns": end_ns}, indent=2))
        finally:
            lib.Close()
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"Could not export simpleperf samples: {error}\n")


if __name__ == "__main__":
    main()
