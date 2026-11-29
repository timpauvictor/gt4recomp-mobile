#!/usr/bin/env python3
"""Verify a Retroid GPU capture and generate the reports supported by its logs."""

import argparse
import csv
import json
from pathlib import Path
import subprocess

import analyze_gpu_frames
import analyze_gpu_passes
import analyze_gpu_scene
import analyze_pass_traffic
from capture_gpu_replay import MODES


REQUIRED_RECORD = {
    MODES["frame"]: "gpu_submit",
    MODES["stage"]: "gpu_pass",
    MODES["scene"]: "gpu_scene",
    MODES["renderpass"]: "gpu_renderpass",
    MODES["traffic"]: "gpu_pass_traffic",
}
HEALTH_SQL = """
SELECT TO_MONOTONIC(MIN(ts)) AS start_ns, TO_MONOTONIC(MAX(ts+dur)) AS end_ns
FROM sched WHERE dur > 0;
SELECT name,idx,value FROM stats WHERE value > 0 AND
  (name LIKE '%overwrit%' OR name LIKE '%overrun_delta%'
   OR name LIKE '%packet_loss%' OR name LIKE '%discarded%');
"""


def write_report(run, name, summary, rows=(), *, csv_name=None):
    (run / f"{name}-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if rows:
        with (run / f"{csv_name or name}.csv").open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def generate_reports(run, processor):
    timestamps = [int(line) for line in (run / "present-times-ns.txt").read_text().splitlines()
                  if line.isdecimal()]
    if len(timestamps) < 2:
        raise ValueError("At least two SurfaceFlinger presentation timestamps are required")
    start, end = min(timestamps), max(timestamps)
    sql = Path(__file__).with_name("retroid_gpu_handoffs.sql").read_text()
    sql = sql.replace("START_NS", str(start)).replace("END_NS", str(end)) + HEALTH_SQL
    telemetry = run / "telemetry"
    trace = telemetry / "scheduling.perfetto-trace"
    result = subprocess.run([processor, "--no-agent", "query", "-f", "-", str(trace)],
                            input=sql, text=True, stdout=subprocess.PIPE, check=True)
    handoffs, bounds_csv, loss_csv = result.stdout.strip().split("\n\n")
    (telemetry / "gpu-trace-health.csv").write_text(f"{bounds_csv}\n\n{loss_csv}\n", encoding="utf-8")
    bounds = next(csv.DictReader(bounds_csv.splitlines()), None)
    if bounds is None or not int(bounds["start_ns"]) <= start < end <= int(bounds["end_ns"]):
        raise ValueError("The scheduler trace does not cover the measured display interval")
    if list(csv.DictReader(loss_csv.splitlines())):
        raise ValueError("The trace reported lost events. See telemetry/gpu-trace-health.csv")
    (run / "gpu-handoffs.csv").write_text(handoffs + "\n", encoding="utf-8")
    log = (telemetry / "vulkan-gpu-frames.log").read_text().splitlines()
    mode_file = telemetry / "gpu-timing-mode.txt"
    if mode_file.is_file():
        mode = mode_file.read_text().strip().split("=", 1)[0]
        record = REQUIRED_RECORD.get(mode)
        if record and not any(f": {record} " in line for line in log):
            raise ValueError(f"The log has no {record} records for {mode}")
    frames, frame_rows = analyze_gpu_frames.analyze(log, csv.DictReader(handoffs.splitlines()))
    if not frame_rows:
        raise ValueError("No complete GPU frame groups joined to the handoff trace")
    write_report(run, "gpu-frame", frames, frame_rows, csv_name="gpu-per-frame")
    if not any("gpu_pass " in line for line in log):
        return
    broad, broad_rows = analyze_gpu_passes.summarize(log, frame_rows)
    if not broad_rows:
        raise ValueError("No broad pass groups joined to the GPU frames")
    write_report(run, "gpu-pass", broad, broad_rows, csv_name="gpu-per-pass")
    whole = any("gpu_renderpass " in line for line in log)
    if whole or any("gpu_scene " in line for line in log):
        scene, scene_rows = analyze_gpu_scene.analyze(log, broad_rows, whole_render_passes=whole)
        if not scene_rows:
            raise ValueError("No scene or render-pass groups joined to the GPU frames")
        name = "gpu-renderpass" if whole else "gpu-scene"
        write_report(run, name, scene, scene_rows, csv_name=f"{name}-per-frame")
        if whole and any("gpu_pass_traffic " in line for line in log):
            traffic = analyze_pass_traffic.analyze(log, scene_rows)
            if not traffic["coverage"].get("accepted_samples"):
                raise ValueError("No pass traffic samples joined to render passes")
            write_report(run, "gpu-pass-traffic", traffic)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--trace-processor", default="trace_processor")
    args = parser.parse_args()
    try:
        generate_reports(args.run, args.trace_processor)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Could not analyze GPU capture: {error}\n")
    print(f"GPU reports saved in {args.run}")


if __name__ == "__main__":
    main()
