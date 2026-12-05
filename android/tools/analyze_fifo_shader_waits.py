#!/usr/bin/env python3
"""Join guest FIFO requests to GS service, Vulkan downloads and shader compilation."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import re


PREFIX = re.compile(r"^\s*\d+\.\d+\s+(\d+)\s+(\d+)\s+[A-Z]\s+GT4VulkanTiming:\s+")
EVENTS = {"gs_fifo", "gs_fifo_phase", "gs_fifo_source", "gs_fifo_identity",
          "vk_readback", "vk_spirv_compile"}
NS_PER_MS = 1_000_000
TRANSFER_FIELDS = ("direction", "sbp", "sbw", "psm", "x", "y", "width", "height")


@dataclass(frozen=True)
class Span:
    tid: int
    begin: int
    end: int
    fields: dict


def analyze(lines, pid=None, qwords=None):
    by_pid = defaultdict(lambda: defaultdict(list))
    identities = {}
    shader_tracing = set()
    for line in lines:
        prefix = PREFIX.match(line)
        if not prefix:
            continue
        process, thread = map(int, prefix.groups())
        if pid is not None and process != pid:
            continue
        record = line[prefix.end():].split()
        if record == ["vk_spirv_trace", "enabled"]:
            shader_tracing.add(process)
            continue
        if not record or record[0] not in EVENTS:
            continue
        name, *args = record
        if name == "vk_spirv_compile":
            shader_tracing.add(process)
        fields = dict(item.split("=", 1) for item in args)
        if name == "gs_fifo_identity":
            identities[(process, thread, int(fields["begin_ns"]))] = fields
            continue
        if name == "gs_fifo_source":
            timestamp = int(fields["time_ns"])
            by_pid[process][name].append(Span(thread, timestamp, timestamp, fields))
            continue
        begin, end = int(fields["begin_ns"]), int(fields["end_ns"])
        if begin > 0 and end >= begin:
            by_pid[process][name].append(Span(thread, begin, end, fields))

    result = []
    for process, records in by_pid.items():
        for request in records["gs_fifo"]:
            size = int(request.fields["qwords"])
            if qwords is not None and size != qwords:
                continue
            traced = process in shader_tracing
            phases = [span for span in records["gs_fifo_phase"]
                      if request.begin <= span.begin <= span.end <= request.end
                      and int(span.fields["qwords"]) == size]
            services = [span for span in phases if span.fields["phase"] == "service"]
            service = services[0] if len(services) == 1 else None
            downloads = [span for span in records["vk_readback"]
                         if request.begin <= span.begin <= span.end <= request.end]
            threads = {span.tid for span in downloads}
            gs_tid = next(iter(threads)) if len(threads) == 1 else None
            if service is not None:
                gs_tid = service.tid
                downloads = [span for span in downloads if span.tid == service.tid
                             and service.begin <= span.begin <= span.end <= service.end]
            phase_ms = defaultdict(float)
            if service is not None:
                for span in phases:
                    name = span.fields["phase"]
                    if (name != "service" and span.tid == service.tid
                            and service.begin <= span.begin <= span.end <= service.end):
                        phase_ms[name] += (span.end - span.begin) / NS_PER_MS
            first_download = min((span.begin for span in downloads), default=None)
            compiles = [span for span in records["vk_spirv_compile"]
                        if span.tid == gs_tid and span.begin < request.end and span.end > request.begin]
            shader_ns = sum(min(span.end, request.end) - max(span.begin, request.begin)
                            for span in compiles)
            shader_before_ns = sum(max(0, min(span.end, first_download) - max(span.begin, request.begin))
                                   for span in compiles) if first_download is not None else None
            result.append({
                "pid": process,
                "gs_tid": gs_tid,
                "frame": int(request.fields["frame"]),
                "qwords": size,
                "begin_ns": request.begin,
                "fifo_ms": round((request.end - request.begin) / NS_PER_MS, 3),
                "queue_to_service_ms": (round((service.begin - request.begin) / NS_PER_MS, 3)
                                        if service is not None else None),
                "service_begin_ns": service.begin if service is not None else None,
                "service_ms": (round((service.end - service.begin) / NS_PER_MS, 3)
                               if service is not None else None),
                "service_phases_ms": {name: round(ms, 3) for name, ms in phase_ms.items()},
                "service_before_download_ms": (round((first_download - service.begin) / NS_PER_MS, 3)
                                                if service is not None and first_download is not None else None),
                "download_flushes": len(downloads),
                "forced_submits": sum(span.fields["mode"] == "submit" for span in downloads),
                "download_ms": round(sum(span.end - span.begin for span in downloads) / NS_PER_MS, 3),
                "pre_download_ms": (round((first_download - request.begin) / NS_PER_MS, 3)
                                    if first_download is not None else None),
                "gs_shader_compile_ms": round(shader_ns / NS_PER_MS, 3) if traced and gs_tid is not None else None,
                "gs_shader_compile_before_download_ms": (round(shader_before_ns / NS_PER_MS, 3)
                                                         if traced and shader_before_ns is not None else None),
                "shader_hashes": [span.fields["source_hash"] for span in compiles],
            })
            identity = identities.get((process, request.tid, request.begin))
            if identity is not None:
                setup_ns = int(identity["setup_ns"])
                fifo_identity = {
                    "request_id": int(identity["request"]),
                    "sha256": identity["sha256"],
                    "setup_lead_ns": request.begin - setup_ns if 0 < setup_ns <= request.begin else None,
                }
                if service is not None:
                    sources = [span.fields for span in records["gs_fifo_source"]
                               if span.tid == service.tid and service.begin <= span.begin <= service.end
                               and int(span.fields["qwords"]) == size]
                    if len(sources) == 1:
                        fifo_identity["source"] = {field: int(sources[0][field]) for field in TRANSFER_FIELDS}
                result[-1]["fifo_identity"] = fifo_identity
    return sorted(result, key=lambda entry: entry["begin_ns"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="Android logcat capture with -v monotonic")
    parser.add_argument("--pid", type=int, help="Only analyze this game process")
    parser.add_argument("--qwords", type=int, help="Only analyze FIFO requests of this size")
    parser.add_argument("--limit", type=int, default=10, help="Show this many slowest FIFO requests")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    try:
        with args.log.open(encoding="utf-8") as source:
            rows = analyze(source, args.pid, args.qwords)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Could not analyze FIFO timings: {error}\n")
    if not rows:
        parser.exit(1, "No matching guest FIFO records\n")
    print(json.dumps({
        "requests": len(rows),
        "slowest": sorted(rows, key=lambda entry: entry["fifo_ms"], reverse=True)[:args.limit],
    }, indent=2))


if __name__ == "__main__":
    main()
