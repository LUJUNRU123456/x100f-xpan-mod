#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Standalone static & post-build binary verifier for Fujifilm X100F v2.12
2.35:1 + XPan (65:24) patch and generated SD-card RAM boot files.

Zero external dependencies (Python 3.6+ standard library only).
"""

import argparse
import hashlib
import json
import pathlib
import struct

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_PATCH_PATH = PROJECT_ROOT / "patches" / "x100f_v212_crop_v4.json"

DATA_U32_RANGES = (
    (0x00F3C164, 0x00F3C8A0),
    (0x00F4303C, 0x00F43300),
    (0x015D1D08, 0x015D1D0C),
    (0x0158AEDC, 0x0158AEE0),
    (0x0158B3E0, 0x0158B3E4),
    (0x018AD1E8, 0x018AD330),
    (0x019BF2B4, 0x019BF500),
    (0x019C90CC, 0x019C9A00),
    (0x02A9CE20, 0x02A9CF00),
)

REQUIRED_JPEG_WHITELIST = (
    # Aspect 1 (3:2)
    (6000, 4000), (4240, 2832), (3008, 2000), (768, 512), (384, 256),
    # Aspect 2 (2.35:1)
    (6000, 2560), (4240, 1808), (3008, 1280), (768, 320), (384, 160),
    # Aspect 3 (XPan 65:24)
    (6000, 2208), (4240, 1568), (3008, 1104), (768, 288), (384, 144),
    # EXIF thumb & 640x480 preview
    (160, 120), (640, 480), (320, 240),
)


def is_data_u32(addr: int) -> bool:
    for lo, hi in DATA_U32_RANGES:
        if lo <= addr < hi:
            return True
    return False


def verify_ram_image(patched: bytes, patch: dict, green_led: bool = True) -> dict:
    assert len(patched) == 44969984, f"Unexpected ffboot/RAM size: {len(patched)}"
    touched = set()
    code_edits = 0

    for e in patch.get("u16_edits", []):
        addr = int(e["address"], 16)
        assert addr % 2 == 0, f"Unaligned u16 edit at 0x{addr:08x}"
        for b in (addr, addr + 1):
            assert b not in touched, f"Overlapping edit byte at 0x{b:08x}"
            touched.add(b)
        got = struct.unpack_from("<H", patched, addr)[0]
        assert got == e["new"], f"u16 mismatch at 0x{addr:08x}: got {got}, expected {e['new']}"

    for e in patch.get("u32_edits", []):
        addr = int(e["address"], 16)
        assert addr % 4 == 0, f"Unaligned u32 edit at 0x{addr:08x}"
        for b in range(addr, addr + 4):
            assert b not in touched, f"Overlapping edit byte at 0x{b:08x}"
            touched.add(b)
        new_v = int(e["new"], 16)
        got = struct.unpack_from("<I", patched, addr)[0]
        assert got == new_v, f"u32 mismatch at 0x{addr:08x}: got 0x{got:08x}, expected 0x{new_v:08x}"
        if not is_data_u32(addr):
            code_edits += 1
            if ((new_v >> 25) & 0x7) == 0b101:  # ARM B / BL
                imm24 = new_v & 0xFFFFFF
                if imm24 & 0x800000:
                    imm24 -= 0x1000000
                target = (addr + 8 + (imm24 << 2)) & 0xFFFFFFFF
                assert target % 4 == 0 and 0x00010000 <= target < len(patched), (
                    f"Invalid branch target 0x{target:08x} at 0x{addr:08x}"
                )

    # Check sec7 TABLE3 hardware JPEG whitelist & 16-pixel MCU alignment
    whitelist = set()
    for i in range(40):
        a = 0x028B7AC8 + i * 6
        w, h, _flag, _idx = struct.unpack_from("<HHBB", patched, a)
        if w > 0 and h > 0:
            whitelist.add((w, h))

    for w, h in REQUIRED_JPEG_WHITELIST:
        assert (w, h) in whitelist, f"Missing from 0x028b7ac8 HW JPEG whitelist: {(w, h)}"
        if (w, h) != (160, 120):
            assert w % 16 == 0 and h % 16 == 0, f"Non-16px-aligned JPEG size: {(w, h)}"

    # Check OVF VFP float ratios
    f_235 = struct.unpack("<f", struct.pack("<I", 0x3F23D70A))[0]
    f_xpan = struct.unpack("<f", struct.pack("<I", 0x3F0D4FDF))[0]
    assert abs(f_235 - 0.64) < 1e-6 and abs(f_xpan - 0.552) < 1e-6

    # Check ARM reset vector & optional early green LED hook
    reset_instr = struct.unpack_from("<I", patched, 0)[0]
    reset_lit = struct.unpack_from("<I", patched, 0x20)[0]
    assert reset_instr == 0xE59FF018, f"Unexpected reset instruction: 0x{reset_instr:08x}"
    if green_led:
        assert reset_lit == 0x00103000, f"Expected early green LED entry 0x00103000, got 0x{reset_lit:08x}"

    return {
        "u16_edits": len(patch.get("u16_edits", [])),
        "u32_edits": len(patch.get("u32_edits", [])),
        "code_u32_edits": code_edits,
        "whitelisted_jpeg_sizes": len(REQUIRED_JPEG_WHITELIST),
    }


def verify_built_directory(out_dir: pathlib.Path, patch_path: pathlib.Path, green_led: bool = True) -> None:
    manifest_path = out_dir / "build_manifest.json"
    ffsys_path = out_dir / "ffsys.bin"
    ffboot_path = out_dir / "ffboot.bin"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    patch = json.loads(patch_path.read_text(encoding="utf-8"))

    ffsys = ffsys_path.read_bytes()
    ffboot = ffboot_path.read_bytes()

    assert len(ffsys) == 2048, f"Expected 2048-byte ffsys.bin, got {len(ffsys)}"
    assert hashlib.sha256(ffsys).hexdigest() == manifest["files"]["ffsys.bin"]["sha256"]
    assert len(ffboot) == 44969984, f"Expected 44,969,984-byte ffboot.bin, got {len(ffboot)}"
    assert hashlib.sha256(ffboot).hexdigest() == manifest["files"]["ffboot.bin"]["sha256"]

    stats = verify_ram_image(ffboot, patch, green_led=green_led)
    print(
        f"VERIFIED OK: ffsys.bin ({len(ffsys)} B) + ffboot.bin ({len(ffboot):,} B), "
        f"{stats['u16_edits']} u16 + {stats['u32_edits']} u32 edits, "
        f"{stats['whitelisted_jpeg_sizes']} MCU-aligned JPEG sizes."
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify built SD-card boot directory")
    ap.add_argument("out_dir", help="Directory containing ffsys.bin, ffboot.bin, and build_manifest.json")
    ap.add_argument("--patch", default=str(DEFAULT_PATCH_PATH), help="Path to declarative patch JSON")
    ap.add_argument("--no-green-led", action="store_true", help="Expect stock reset literal instead of 0x00103000")
    args = ap.parse_args()
    verify_built_directory(
        pathlib.Path(args.out_dir),
        pathlib.Path(args.patch),
        green_led=not args.no_green_led,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
