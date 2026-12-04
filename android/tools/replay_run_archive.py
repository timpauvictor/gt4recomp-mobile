"""Rotate completed replay runs into verified NAS archives."""

import argparse
import fcntl
import gzip
import hashlib
import os
from pathlib import Path
import shutil
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "private/retroid-evidence/replay-runs"
KEEP_RUNS = 10


def configured_destination():
    config = RUNS.parent / "archive-dir.txt"
    if config.is_file():
        value = config.read_text(encoding="utf-8").strip()
        if value:
            return Path(value).expanduser()
    return None


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def archive_run(run, destination):
    archive = destination / f"{run.name}.tar.gz"
    with tempfile.TemporaryDirectory(prefix="replay-archive-") as work:
        local = Path(work) / archive.name
        with local.open("wb") as output, gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w|") as bundle:
                bundle.add(run, arcname=run.name)
        expected = digest(local)
        if not archive.exists():
            with tempfile.NamedTemporaryFile(dir=destination, prefix=f".{run.name}-", delete=False) as output:
                partial = Path(output.name)
                try:
                    with local.open("rb") as source:
                        shutil.copyfileobj(source, output)
                    output.close()
                    if digest(partial) != expected:
                        raise OSError(f"Archive transfer checksum differs for {run.name}")
                    os.replace(partial, archive)
                finally:
                    partial.unlink(missing_ok=True)
        if digest(archive) != expected:
            raise OSError(f"Existing archive differs from local run: {archive}")
        shutil.rmtree(run)
    return archive


def completed_runs(root, include_legacy):
    runs = []
    for run in root.glob("run-*"):
        if not run.is_dir() or run.is_symlink() or (run / ".in-progress").exists():
            continue
        metadata = run / "run-metadata.json"
        if metadata.is_file():
            runs.append(run)
        elif (run / "run.log").is_file():
            # Earlier harness versions ended every completed run with an Evidence line.
            log = (run / "run.log").read_text(encoding="utf-8", errors="replace")
            if include_legacy or "Evidence:" in log:
                runs.append(run)
    return sorted(runs, key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)


def rotate_runs(root, destination, *, include_legacy=False):
    # Reject a missing mount rather than creating an archive tree in its place.
    if not destination.parent.is_dir():
        raise OSError(f"Archive share is unavailable: {destination.parent}")
    destination.mkdir(exist_ok=True)
    with (root / ".rotation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        archived = []
        for run in completed_runs(root, include_legacy)[KEEP_RUNS:]:
            archived.append(archive_run(run, destination))
        return archived


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=RUNS)
    parser.add_argument("--archive-dir", type=Path, default=configured_destination())
    parser.add_argument("--include-legacy", action="store_true",
                        help="Include old runs without a completion line; use when no old harness is running")
    args = parser.parse_args()
    if args.archive_dir is None:
        parser.error("Set --archive-dir or private/retroid-evidence/archive-dir.txt")
    try:
        for archive in rotate_runs(args.runs, args.archive_dir, include_legacy=args.include_legacy):
            print(archive)
    except OSError as error:
        parser.exit(1, f"Rotation stopped: {error}\n")


if __name__ == "__main__":
    main()
