#!/usr/bin/env python3
"""Read selected evidence or query a Perfetto trace from a local or archived run."""

import argparse
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile


THREAD_CPU_SQL = """
SELECT
    COALESCE(process.name, '') AS process,
    COALESCE(thread.name, '') AS thread,
    ROUND(SUM(sched.dur) / 1e6, 2) AS cpu_ms,
    COUNT(*) AS scheduled_slices
FROM sched
JOIN thread USING (utid)
LEFT JOIN process USING (upid)
WHERE sched.dur > 0 AND thread.tid != 0
GROUP BY thread.utid
ORDER BY cpu_ms DESC
"""


@contextmanager
def evidence(path, name):
    member = PurePosixPath(name)
    if not member.parts or member.is_absolute() or ".." in member.parts:
        raise ValueError("Use a file path relative to the run")
    if path.is_dir():
        with (path / member).open("rb") as source:
            yield source
    else:
        with tarfile.open(path, "r:gz") as archive:
            root = path.name.removesuffix(".tar.gz")
            record = archive.getmember(f"{root}/{member}")
            if not record.isfile():
                raise ValueError(f"Not a regular archive member: {name}")
            with archive.extractfile(record) as source:
                yield source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--file", help="Relative evidence file, such as telemetry/after-thermal.txt")
    modes.add_argument("--sql", type=Path, help="File containing a single SELECT query, optionally with CTEs")
    modes.add_argument("--thread-cpu", action="store_true", help="Rank threads by scheduled CPU time")
    parser.add_argument("--match", help="Only show lines matching this regular expression")
    parser.add_argument("--limit", type=int, default=20, help="Maximum output lines (default: 20)")
    parser.add_argument("--trace-processor", default="trace_processor_shell", help="Perfetto executable path")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    try:
        pattern = re.compile(args.match) if args.match else None
        if args.file:
            with evidence(args.run, args.file) as source:
                print_lines(source, pattern, args.limit)
            return
        sql = args.sql.read_text(encoding="utf-8") if args.sql else THREAD_CPU_SQL
        with tempfile.TemporaryDirectory(prefix="replay-trace-") as work:
            trace = Path(work) / "run.perfetto-trace"
            with evidence(args.run, "telemetry/scheduling.perfetto-trace") as source, trace.open("wb") as output:
                shutil.copyfileobj(source, output)
            bounded_sql = f"SELECT * FROM ({sql.strip().removesuffix(';')}) LIMIT {args.limit}"
            with tempfile.TemporaryFile() as results:
                subprocess.run([args.trace_processor, "-Q", bounded_sql, str(trace)], stdout=results, check=True)
                results.seek(0)
                print_lines(results, pattern, args.limit + 1)
    except (OSError, ValueError, KeyError, re.error, subprocess.CalledProcessError, tarfile.TarError) as error:
        parser.exit(1, f"Could not query replay evidence: {error}\n")


def print_lines(source, pattern, limit):
    for raw in source:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if pattern and not pattern.search(line):
            continue
        print(line[:500])
        limit -= 1
        if limit == 0:
            break


if __name__ == "__main__":
    main()
