#!/usr/bin/env python3
"""Add malisx2 to an existing GT4-dev APK before alignment and signing."""

import argparse
import struct
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile


def enable_native_extraction(manifest):
    data = bytearray(manifest)
    kind, header_size, size = struct.unpack_from("<HHI", data)
    if kind != 3 or size != len(data):
        raise ValueError("Expected an Android binary XML manifest")
    resource_id = 0x010104EA
    resource_indices = set()
    found = []
    offset = header_size
    while offset < size:
        kind, header, length = struct.unpack_from("<HHI", data, offset)
        if not 8 <= header <= length <= size - offset:
            raise ValueError("Invalid binary XML chunk")
        if kind == 0x0180:  # Resource map, indexed by the string pool.
            resource_indices = {index for index, (value,) in enumerate(
                struct.iter_unpack("<I", data[offset + header:offset + length]))
                if value == resource_id}
        if kind == 0x0102:  # Start element with its attribute array.
            extension = offset + header
            start, width, count = struct.unpack_from("<HHH", data, extension + 8)
            if width < 20 or extension + start + width * count > offset + length:
                raise ValueError("Invalid binary XML attributes")
            for index in range(count):
                attribute = extension + start + width * index
                name = struct.unpack_from("<I", data, attribute + 4)[0]
                if name not in resource_indices:
                    continue
                value_size, _, value_type = struct.unpack_from("<HBB", data, attribute + 12)
                if value_size != 8 or value_type != 0x12:
                    raise ValueError("Expected a typed boolean extractNativeLibs")
                found.append(attribute + 16)
        offset += length
    if len(found) != 1:
        raise ValueError("Expected exactly one extractNativeLibs attribute")
    struct.pack_into("<I", data, found[0], 0xFFFFFFFF)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("base_apk", "renderer", "driver", "main_hook", "hook_impl", "output"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    libraries = {
        "lib/arm64-v8a/libgt4gs.so": args.renderer,
        "lib/arm64-v8a/libvulkan_malisx2.so": args.driver,
        "lib/arm64-v8a/libmain_hook.so": args.main_hook,
        "lib/arm64-v8a/libhook_impl.so": args.hook_impl,
    }
    if args.base_apk.resolve() == args.output.resolve():
        parser.error("Use a separate output path to preserve the base APK")
    with ZipFile(args.base_apk) as original:
        if "lib/arm64-v8a/libgt4gs.so" not in original.namelist():
            raise ValueError("Base APK is missing the ARM64 renderer")
        manifest = enable_native_extraction(original.read("AndroidManifest.xml"))
        with ZipFile(args.output, "w") as patched:
            for entry in original.infolist():
                name = entry.filename
                if name in libraries or (
                    name.startswith("META-INF/") and
                    name.upper().endswith((".SF", ".RSA", ".DSA", ".EC", "MANIFEST.MF"))
                ):
                    continue
                contents = manifest if name == "AndroidManifest.xml" else original.read(entry)
                entry.extra = b""
                patched.writestr(entry, contents)
            for name, path in libraries.items():
                patched.write(path, name, compress_type=ZIP_STORED)


if __name__ == "__main__":
    main()
