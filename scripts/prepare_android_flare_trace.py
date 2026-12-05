#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Generate the v2.00 Android flare-producer trace from a pinned EE unit."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory


HOOKS = {
    '#include "units.hpp"\n': '#include "flare_producer_trace.inc"\n',
    "\nL_00497EF8:\n": "    gt4::android_flare_trace::begin(c.r[5].w[0]);\n",
    "\nL_00497F30:\n": "    gt4::android_flare_trace::complete();\n",
    "\nL_00497838:\n": "    gt4::android_flare_trace::consumer(c.r[31].w[0], c.r[6].w[0], c.r[7].w[0]);\n",
}


def generate(manifest, source, output):
    pin = json.loads(manifest.read_text(encoding="utf-8"))
    if pin.get("target") != "v200" or pin.get("ee_unit") != source.name:
        raise ValueError("Expected the pinned v2.00 flare EE unit")
    if source.resolve() == output.resolve():
        raise ValueError("The generated unit must have a separate path")
    original = source.read_bytes()
    if hashlib.sha256(original).hexdigest() != pin.get("ee_unit_sha256"):
        raise ValueError(f"{source}: original EE unit does not match its pin")

    text = original.decode("utf-8")
    for anchor, hook in HOOKS.items():
        if text.count(anchor) != 1:
            raise ValueError(f"Expected exactly one hook anchor: {anchor.strip()}")
        text = text.replace(anchor, anchor + hook, 1)

    output.parent.mkdir(parents=True, exist_ok=True)
    generated = text.encode("utf-8")
    if not output.exists() or output.read_bytes() != generated:
        with TemporaryDirectory(dir=output.parent) as folder:
            staged = Path(folder) / output.name
            staged.write_bytes(generated)
            staged.replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        generate(args.manifest, args.source, args.output)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
