#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Generate the v2.00 Android flare-producer trace from a pinned EE unit."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory


DMA_HOOKS = {
    '#include "units.hpp"\n': '#include "flare_producer_trace.inc"\n',
    "\nL_00497EF8:\n": "    gt4::android_flare_trace::begin(c.r[31].w[0], c.r[4].w[0], c.r[5].w[0]);\n",
    "\nL_00497F30:\n": "    gt4::android_flare_trace::complete();\n",
    "\nL_00497F48:\n": (
        "    gt4::android_flare_trace::consumer_route(c.r[31].w[0], c.r[4].w[0],"
        " ld32(c.r[4].w[0] + 56u));\n"
    ),
    "    st32((c.r[8].w[0] + 4u), c.r[30].w[0]);\n": (
        "    gt4::android_flare_trace::emitted_ref(c.r[30].w[0], c.r[8].w[0]);\n"
    ),
    "\nL_00497838:\n": "    gt4::android_flare_trace::consumer(c.r[31].w[0], c.r[6].w[0], c.r[7].w[0]);\n",
}


ROUTE_HOOKS = {
    '#include "units.hpp"\n': '#include "flare_producer_trace.inc"\n',
    "\nL_003B88A0:\n": (
        "    gt4::android_flare_trace::producer_route(ld32(c.r[29].w[0] + 8u),"
        " c.r[16].w[0], ld32(c.r[16].w[0] + 260u), ld32(c.r[16].w[0] + 2568u),"
        " ld32(c.r[16].w[0] + 2600u), ld32(c.r[16].w[0] + 2604u),"
        " ld32(c.r[16].w[0] + 2608u), ld32(c.r[16].w[0] + 2612u),"
        " ld32(c.r[16].w[0] + 6216u));\n"
    ),
}


READBACK_HOOKS = {
    "unit_0001.cpp": {
        '#include "units.hpp"\n': '#include "fifo_producer_trace.inc"\n',
        "\nL_00105A24:\n": (
            "    if (gt4::android_fifo_trace::enabled())"
            " gt4::android_fifo_trace::wrapper(ld32(c.r[29].w[0] + 24u), c.r[18].w[0]);\n"
        ),
    },
    "unit_00E9.cpp": {
        '#include "units.hpp"\n': '#include "fifo_producer_trace.inc"\n',
        "\nL_004A5178:\n": (
            "    gt4::android_fifo_trace::producer(c.r[31].w[0], c.r[4].w[0], c.r[5].w[0],"
            " c.r[9].w[0], c.r[10].w[0], c.r[11].w[0]);\n"
        ),
    },
}


def generate(manifest, source, output):
    pin = json.loads(manifest.read_text(encoding="utf-8"))
    hooks = {"unit_00AE.cpp": ROUTE_HOOKS, "unit_00E5.cpp": DMA_HOOKS, **READBACK_HOOKS}.get(source.name)
    units = pin.get("ee_units", {})
    if pin.get("target") != "v200" or hooks is None or source.name not in units:
        raise ValueError("Expected the pinned v2.00 flare EE unit")
    if source.resolve() == output.resolve():
        raise ValueError("The generated unit must have a separate path")
    original = source.read_bytes()
    if hashlib.sha256(original).hexdigest() != units[source.name]:
        raise ValueError(f"{source}: original EE unit does not match its pin")

    text = original.decode("utf-8")
    for anchor, hook in hooks.items():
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
