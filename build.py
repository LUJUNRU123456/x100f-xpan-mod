#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Fujifilm X100F (v2.12) one-command SD-card RAM boot builder (2.35:1 + XPan 65:24).

Usage:
    python build.py path/to/FPUPDATE.DAT -o dist

Zero internal flash writes: generates ONLY ffsys.bin + ffboot.bin for a FAT32 SD card.
Normal power-on boots 100% untouched stock internal firmware.
"""

import argparse
import pathlib
import sys

ROOT_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import build_sd_boot  # noqa: E402
import verify_patch   # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Build X100F v2.12 SD-card RAM boot files with native 2.35:1 & XPan (65:24) aspect ratios."
    )
    ap.add_argument(
        "dat",
        help="Path to official Fujifilm X100F v2.12 firmware file (FPUPDATE.DAT)",
    )
    ap.add_argument(
        "-o",
        "--out-dir",
        default=str(ROOT_DIR / "dist"),
        help="Output directory for ffsys.bin and ffboot.bin (default: ./dist)",
    )
    ap.add_argument(
        "--patch",
        default=str(ROOT_DIR / "patches" / "x100f_v212_crop_v4.json"),
        help="Declarative patch JSON (default: patches/x100f_v212_crop_v4.json)",
    )
    ap.add_argument(
        "--no-green-led",
        action="store_true",
        help="Disable early rear green LED startup indicator",
    )
    args = ap.parse_args()

    dat_path = pathlib.Path(args.dat)
    out_dir = pathlib.Path(args.out_dir)
    patch_path = pathlib.Path(args.patch)

    if not dat_path.is_file():
        print(f"ERROR: Official firmware file not found: {dat_path}", file=sys.stderr)
        return 2

    print("[1/3] Building SD-card RAM boot image (ffsys.bin + ffboot.bin)...")
    build_argv = [str(dat_path), str(out_dir), "--patch", str(patch_path)]
    if args.no_green_led:
        build_argv.append("--no-green-led")
    rc = build_sd_boot.main(build_argv)
    if rc != 0:
        return rc

    print("\n[2/3] Running post-build binary & static verification...")
    verify_patch.verify_built_directory(out_dir, patch_path, green_led=not args.no_green_led)

    print("\n[3/3] Ready! Copy these two files to the root of a FAT32 SD card:")
    print(f"  - {out_dir / 'ffsys.bin'}")
    print(f"  - {out_dir / 'ffboot.bin'}")
    print("\nHow to boot on Fujifilm X100F (v2.12):")
    print("  1. Insert the FAT32 SD card with ffsys.bin and ffboot.bin in the root folder.")
    print("  2. Press & hold the Rear Command Dial (inward) + top Metering button, then switch ON.")
    print("  3. Rear LED lights solid green while loading (~6s), then boots with:")
    print("       - 3:2  -> 6000x4000 (Stock)")
    print("       - 16:9 -> 6000x2560 (2.35:1 CinemaScope)")
    print("       - 1:1  -> 6000x2208 (65:24 XPan)")
    print("  * Normal power-on (without holding buttons) boots 100% untouched stock firmware.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
