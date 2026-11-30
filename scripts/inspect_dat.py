#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Fujifilm X100F (v2.12) firmware (.DAT) container inspector, unpacker,
method4 decompressor, and crop-geometry alignment checker.

Zero third-party dependencies (Python 3.8+ standard library only).
Read-only with respect to official .DAT files; never writes to camera flash.
"""

import argparse
import hashlib
import json
import math
import pathlib
import struct
import sys
from collections import Counter
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_RECIPE_PATH = (
    PROJECT_ROOT / "third_party" / "fujimod-recovery" / "x100f-212.recipe.json"
)
TARGET_FIRMWARE_ID = "x100f-212"
SENSOR_WIDTH = 6000
SENSOR_HEIGHT = 4000


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def invert_bytes(data: bytes) -> bytes:
    """Fujifilm FPUPDATE.DAT uses bitwise NOT (XOR 0xFF) obfuscation."""
    table = bytes(255 - i for i in range(256))
    return data.translate(table)


def shannon_entropy(data: bytes) -> float:
    if not data:
        return 0.0
    counts = Counter(data)
    total = len(data)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def decompress_method4(source: bytes) -> Tuple[bytes, Dict[str, int]]:
    """
    Decompress a Fujifilm method-4 LZ stream (2048-byte ring history).
    Header (20 bytes, little-endian u32 x 5):
      0: unpacked_size
      4: packed_size (includes 20-byte header)
      8: page_count (ceil(packed_size / 0x4000))
     12: page_size (0x4000)
     16: method (4)
    """
    if len(source) < 20:
        raise ValueError(f"method4 buffer too short ({len(source)} bytes)")
    unpacked_size, packed_size, page_count, page_size, method = struct.unpack_from(
        "<5I", source, 0
    )
    if page_size != 0x4000:
        raise ValueError(f"unexpected method4 page_size: {page_size:#x}")
    if method != 4:
        raise ValueError(f"unexpected compression method: {method}")
    if packed_size < 20 or packed_size > len(source):
        raise ValueError(
            f"invalid packed_size {packed_size} for buffer len {len(source)}"
        )
    expected_pages = (packed_size + 0x3FFF) // 0x4000
    if page_count != expected_pages:
        raise ValueError(
            f"page_count mismatch: header={page_count}, expected={expected_pages}"
        )

    body = memoryview(source)[20:packed_size]
    out = bytearray(unpacked_size)
    pos = 0
    i = 0
    n = len(body)
    literals = 0
    matches = 0

    while i < n:
        token = body[i]
        i += 1
        if token == 0:
            raise ValueError(f"zero-length method4 literal at body offset {i - 1}")
        if token < 128:
            if i + token > n:
                raise ValueError("truncated method4 literal")
            if pos + token > unpacked_size:
                raise ValueError("method4 literal overflows unpacked_size")
            out[pos : pos + token] = body[i : i + token]
            pos += token
            i += token
            literals += 1
        else:
            if i >= n:
                raise ValueError("truncated method4 back-reference")
            b2 = body[i]
            i += 1
            distance = ((token & 0x7F) << 4) | (b2 >> 4)
            length = b2 & 0x0F
            if distance == 0 or distance > pos or length == 0:
                raise ValueError(
                    f"invalid method4 match at body offset {i - 2}: "
                    f"dist={distance}, len={length}, pos={pos}"
                )
            if pos + length > unpacked_size:
                raise ValueError("method4 match overflows unpacked_size")
            # Copy byte-by-byte to preserve overlapping RLE semantics
            for _ in range(length):
                out[pos] = out[pos - distance]
                pos += 1
            matches += 1

    if pos != unpacked_size:
        raise ValueError(
            f"method4 decoded length mismatch: got {pos}, expected {unpacked_size}"
        )

    meta = {
        "unpacked_size": unpacked_size,
        "packed_size": packed_size,
        "page_count": page_count,
        "literals": literals,
        "matches": matches,
    }
    return bytes(out), meta


def load_recipe(
    recipe_path: pathlib.Path = DEFAULT_RECIPE_PATH,
    firmware_id: str = TARGET_FIRMWARE_ID,
) -> dict:
    data = json.loads(recipe_path.read_text(encoding="utf-8"))
    items = data.get("recipes", data) if isinstance(data, dict) else data
    for item in items:
        if item.get("firmware_id") == firmware_id:
            return item
    raise KeyError(f"firmware_id {firmware_id!r} not found in {recipe_path}")


def parse_dat_header(raw: bytes) -> dict:
    """Parse common Fujifilm Type-4 FPUPDATE.DAT header fields."""
    if len(raw) < 0x60:
        raise ValueError("DAT file too small to hold header")
    layout_type = struct.unpack_from("<I", raw, 0)[0]
    # Header bytes are NOT inverted; model string sits near offset 0x04..0x24
    # In Type-4 containers, model id is typically null-padded ASCII/UTF-16-like
    header_preview = raw[:0x25C]
    ascii_runs = []
    cur = bytearray()
    for b in header_preview:
        if 32 <= b < 127:
            cur.append(b)
        else:
            if len(cur) >= 4:
                ascii_runs.append(cur.decode("ascii"))
            cur.clear()
    if len(cur) >= 4:
        ascii_runs.append(cur.decode("ascii"))
    return {
        "file_size": len(raw),
        "layout_type": layout_type,
        "header_ascii_tokens": ascii_runs[:12],
    }


def extract_regions(raw_dat: bytes, recipe: dict) -> Tuple[List[dict], bytearray]:
    """Invert DAT payload, decode all planned regions, verify SHA-256, and assemble RAM."""
    inverted = invert_bytes(raw_dat)
    plan = recipe["plan"]
    ram = bytearray(plan["size"])
    results = []

    for reg in plan["regions"]:
        name = reg["name"]
        addr = reg["address"]
        src = reg["source"]
        offset = src["dat_offset"]
        size = src["size"]
        comp = src["compression"]
        expected_len = src["decoded_size"]
        expected_sha = src["sha256"]

        chunk = inverted[offset : offset + size]
        if len(chunk) != size:
            raise ValueError(f"region {name}: truncated DAT slice at {offset:#x}")

        if comp == "raw":
            decoded = chunk
            comp_meta = None
        elif comp == "method4":
            decoded, comp_meta = decompress_method4(chunk)
        else:
            raise ValueError(f"unsupported compression {comp!r}")

        if len(decoded) != expected_len:
            raise ValueError(
                f"region {name}: decoded len {len(decoded)} != {expected_len}"
            )
        actual_sha = sha256_hex(decoded)
        sha_ok = actual_sha == expected_sha
        if not sha_ok:
            raise ValueError(
                f"region {name}: SHA-256 mismatch\n"
                f"  expected: {expected_sha}\n"
                f"  actual:   {actual_sha}"
            )

        ram[addr : addr + len(decoded)] = decoded
        results.append(
            {
                "name": name,
                "ram_address": f"0x{addr:08x}",
                "dat_offset": f"0x{offset:08x}",
                "packed_size": size,
                "decoded_size": len(decoded),
                "compression": comp,
                "entropy": round(shannon_entropy(decoded), 3),
                "sha256_ok": sha_ok,
                "comp_meta": comp_meta,
            }
        )

    return results, ram


def verify_header_block(raw_dat: bytes, recipe: dict) -> dict:
    inverted = invert_bytes(raw_dat)
    pkg = recipe["packaging"]
    buf = bytearray()
    for part in pkg["header_parts"]:
        off = part["dat_offset"]
        sz = part["size"]
        buf.extend(inverted[off : off + sz])
    actual_sha = sha256_hex(bytes(buf))
    expected_sha = pkg["header_sha256"]
    return {
        "filename": pkg["header_filename"],
        "size": len(buf),
        "sha256": actual_sha,
        "sha256_ok": actual_sha == expected_sha,
    }


def crop_geometry_table() -> List[dict]:
    """
    Compute 16-pixel MCU-aligned crop dimensions for X100F (6000x4000 native sensor).
    Includes stock modes (3:2, 16:9, 1:1) and requested target modes (4:3, 2.35:1, 65:24 XPan).
    """
    targets = [
        ("3:2 (Stock)", 3, 2, True),
        ("16:9 (Stock)", 16, 9, True),
        ("1:1 (Stock)", 1, 1, True),
        ("4:3 (Target)", 4, 3, False),
        ("2.35:1 (Target)", 235, 100, False),
        ("65:24 XPan (Target)", 65, 24, False),
    ]
    rows = []
    for label, rw, rh, is_stock in targets:
        ratio = rw / rh
        native_ratio = SENSOR_WIDTH / SENSOR_HEIGHT  # 1.5
        if ratio >= native_ratio:
            # Wider than 3:2 -> keep full width, crop height
            w = SENSOR_WIDTH
            raw_h = w / ratio
            h16 = int(round(raw_h / 16.0)) * 16
            h32 = int(round(raw_h / 32.0)) * 32
            w16, w32 = w, (w // 32) * 32
        else:
            # Narrower than 3:2 -> keep full height, crop width
            h = SENSOR_HEIGHT
            raw_w = h * ratio
            w16 = int(round(raw_w / 16.0)) * 16
            w32 = int(round(raw_w / 32.0)) * 32
            h16, h32 = h, (h // 32) * 32

        x_off_16 = (SENSOR_WIDTH - w16) // 2
        y_off_16 = (SENSOR_HEIGHT - h16) // 2
        rows.append(
            {
                "label": label,
                "target_ratio": round(ratio, 4),
                "size_16px_aligned": f"{w16}x{h16}",
                "actual_ratio_16px": round(w16 / h16, 4),
                "origin_16px": f"({x_off_16}, {y_off_16})",
                "size_32px_aligned": f"{w32}x{h32}",
                "megapixels_16px": round((w16 * h16) / 1_000_000, 2),
                "is_stock": is_stock,
            }
        )
    return rows


def cmd_inspect(args: argparse.Namespace) -> int:
    dat_path = pathlib.Path(args.dat)
    if not dat_path.is_file():
        print(f"ERROR: DAT file not found: {dat_path}", file=sys.stderr)
        return 2

    recipe = load_recipe(pathlib.Path(args.recipe), args.firmware_id)
    raw = dat_path.read_bytes()
    dat_sha = sha256_hex(raw)
    hdr = parse_dat_header(raw)

    print("=== X100F Firmware Container Inspection ===")
    print(f"File:          {dat_path}")
    print(f"Size:          {len(raw):,} bytes (expected {recipe['source_size']:,})")
    print(f"SHA-256:       {dat_sha}")
    print(f"SHA-256 Match: {dat_sha == recipe['source_sha256']}")
    print(f"Layout Type:   {hdr['layout_type']}")
    print(f"Header ASCII:  {hdr['header_ascii_tokens']}")

    if len(raw) != recipe["source_size"] or dat_sha != recipe["source_sha256"]:
        print(
            "WARNING: Supplied DAT does not match x100f-212 recipe SHA-256. "
            "Skipping recipe-pinned section extraction.",
            file=sys.stderr,
        )
        return 1

    hdr_blk = verify_header_block(raw, recipe)
    print(
        f"\nBoot Header ({hdr_blk['filename']}): {hdr_blk['size']} bytes, "
        f"SHA-256 ok={hdr_blk['sha256_ok']}"
    )

    regions, _ = extract_regions(raw, recipe)
    print("\n=== Verified Regions ===")
    print(
        f"{'Region':<14} {'RAM Addr':<12} {'DAT Off':<12} "
        f"{'Packed':>10} {'Decoded':>10} {'Comp':<8} {'Entropy':>7} {'SHA'}"
    )
    for r in regions:
        print(
            f"{r['name']:<14} {r['ram_address']:<12} {r['dat_offset']:<12} "
            f"{r['packed_size']:>10,} {r['decoded_size']:>10,} "
            f"{r['compression']:<8} {r['entropy']:>7.3f} {'OK' if r['sha256_ok'] else 'FAIL'}"
        )
    print("\nAll region SHA-256 digests verified successfully.")
    return 0


def cmd_unpack(args: argparse.Namespace) -> int:
    dat_path = pathlib.Path(args.dat)
    out_dir = pathlib.Path(args.out_dir)
    recipe = load_recipe(pathlib.Path(args.recipe), args.firmware_id)

    raw = dat_path.read_bytes()
    if sha256_hex(raw) != recipe["source_sha256"]:
        print("ERROR: DAT SHA-256 does not match recipe x100f-212.", file=sys.stderr)
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    sections_dir = out_dir / "sections"
    sections_dir.mkdir(exist_ok=True)

    regions, ram = extract_regions(raw, recipe)
    for reg_meta, reg_spec in zip(regions, recipe["plan"]["regions"]):
        addr = reg_spec["address"]
        size = reg_spec["source"]["decoded_size"]
        (sections_dir / f"{reg_meta['name']}.bin").write_bytes(ram[addr : addr + size])

    # Export flat stock RAM image (read-only analysis input for Ghidra)
    ram_path = out_dir / "x100f_v212_ram_stock.bin"
    ram_path.write_bytes(ram)

    # Export memory_map.json for Ghidra loader script
    mem_map = {
        "firmware_id": recipe["firmware_id"],
        "source_sha256": recipe["source_sha256"],
        "ram_size": recipe["plan"]["size"],
        "entry": recipe["plan"]["entry"],
        "regions": regions,
        "bss": [
            {
                "name": b["name"],
                "address": f"0x{b['address']:08x}",
                "size": b["size"],
            }
            for b in recipe["plan"]["bss"]
        ],
    }
    (out_dir / "memory_map.json").write_text(
        json.dumps(mem_map, indent=2), encoding="utf-8"
    )
    print(f"Unpacked {len(regions)} sections + flat RAM image to {out_dir}")
    print(f"  Flat RAM image: {ram_path} ({len(ram):,} bytes)")
    print(f"  Memory map:     {out_dir / 'memory_map.json'}")
    return 0


def cmd_crop_table(_args: argparse.Namespace) -> int:
    rows = crop_geometry_table()
    print("=== Fujifilm X100F (6000x4000) Crop Geometry Alignment Table ===")
    print(
        f"{'Mode':<20} {'Target':>7} {'16px Aligned':>13} {'Actual':>7} "
        f"{'Origin (x,y)':>14} {'32px Aligned':>13} {'MP':>5}"
    )
    for r in rows:
        print(
            f"{r['label']:<20} {r['target_ratio']:>7.4f} {r['size_16px_aligned']:>13} "
            f"{r['actual_ratio_16px']:>7.4f} {r['origin_16px']:>14} "
            f"{r['size_32px_aligned']:>13} {r['megapixels_16px']:>5.2f}"
        )
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    """Self-test bit-flip, method4 decompressor (including overlapping matches), recipe & crop table."""
    # 1. Bit-flip roundtrip
    sample = bytes(range(256))
    assert invert_bytes(invert_bytes(sample)) == sample

    # 2. Synthetic method4 stream: literal "ABCD" (4 bytes), then overlapping match dist=2, len=6 -> "CDCDCD"
    body = bytes([4]) + b"ABCD" + bytes([0x80 | (2 >> 4), ((2 & 0xF) << 4) | 6])
    packed_size = 20 + len(body)
    header = struct.pack("<5I", 10, packed_size, 1, 0x4000, 4)
    decoded, meta = decompress_method4(header + body)
    assert decoded == b"ABCDCDCDCD", f"unexpected decode: {decoded!r}"
    assert meta["literals"] == 1 and meta["matches"] == 1

    # 3. Verify x100f-212 recipe loads cleanly and has no missing facts
    recipe = load_recipe(pathlib.Path(args.recipe), args.firmware_id)
    assert recipe["missing"] == [], f"recipe has missing items: {recipe['missing']}"
    assert len(recipe["plan"]["regions"]) == 10
    assert recipe["sd_boot_combination"]["usb"] is False

    # 4. Crop table sanity
    rows = crop_geometry_table()
    for r in rows:
        w, h = map(int, r["size_16px_aligned"].split("x"))
        assert 0 < w <= SENSOR_WIDTH and 0 < h <= SENSOR_HEIGHT
        assert w % 16 == 0 and h % 16 == 0

    print("SELFTEST PASSED: invert, method4, x100f-212 recipe, crop alignment all OK.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Fujifilm X100F .DAT firmware inspector & unpacker"
    )
    p.add_argument(
        "--recipe",
        default=str(DEFAULT_RECIPE_PATH),
        help="Path to fujimod recipes.generated.json",
    )
    p.add_argument(
        "--firmware-id",
        default=TARGET_FIRMWARE_ID,
        help="Target firmware ID in recipe catalog (default: x100f-212)",
    )
    sub = p.add_subparsers(dest="command")

    sp_ins = sub.add_parser("inspect", help="Inspect and verify official FPUPDATE.DAT")
    sp_ins.add_argument("dat", help="Path to official FPUPDATE.DAT")
    sp_ins.set_defaults(func=cmd_inspect)

    sp_unp = sub.add_parser("unpack", help="Unpack verified sections + RAM image for Ghidra")
    sp_unp.add_argument("dat", help="Path to official FPUPDATE.DAT")
    sp_unp.add_argument("out_dir", help="Output directory (e.g. firmware/unpacked)")
    sp_unp.set_defaults(func=cmd_unpack)

    sp_crop = sub.add_parser("crop-table", help="Show X100F aligned crop dimensions")
    sp_crop.set_defaults(func=cmd_crop_table)

    sp_test = sub.add_parser("selftest", help="Run built-in unit self-tests")
    sp_test.set_defaults(func=cmd_selftest)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.command:
        parser.error("command is required")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
