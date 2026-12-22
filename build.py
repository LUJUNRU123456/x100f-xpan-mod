#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Fujifilm X100F (v2.12) v2.0 One-Command SD-Card RAM Boot Builder.

Features (100% RAM-only, ~1.03 MB instant SD-boot, ZERO internal flash writes):
  - True 4:3 Aspect Ratio unlocked (5328x4000 L / 3776x2832 M / 2672x2000 S)
    alongside stock 3:2 (6000x4000), 2.35:1 (6000x2560), and 65:24 XPan (6000x2208)
  - Accurate On-Screen Aspect Ratio Menu Labels (3:2, 4:3, 2.35:1, 65:24) in all UI languages
  - Optional Custom Hardware ISP Film Simulation Injector (up to 18+ .cube 3D LUTs across
    C1..C7 x 6 color Film Sims) with Dynamic On-Screen Film Simulation Renaming

Usage:
    # Aspect ratios + 4:3 unlock + renamed menus (zero external dependencies):
    python build.py path/to/FPUPDATE.DAT -o dist

    # Add one or more custom .cube LUTs (requires: pip install -r requirements-lut.txt):
    python build.py path/to/FPUPDATE.DAT -o dist --lut "C7:ASTIA:GR NegFilm:path/to/lut.cube"

    # Batch-import up to 18+ .cube LUTs from a JSON config:
    python build.py path/to/FPUPDATE.DAT -o dist --lut-config my_luts.json --lut-cache lut_cache.json
"""

import argparse
import pathlib
import sys

ROOT_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import build_fast_sd_boot  # noqa: E402
import build_scheme_e      # noqa: E402
import build_sd_boot       # noqa: E402
import build_v2_sd_boot    # noqa: E402
import verify_patch        # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(
        description=(
            "Build X100F v2.12 v2.0 SD-card RAM boot files "
            "(4:3 unlock + 2.35:1 + 65:24 XPan + renamed menus + optional custom .cube LUTs)."
        )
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
        help="Declarative base crop patch JSON (default: patches/x100f_v212_crop_v4.json)",
    )
    ap.add_argument(
        "--lut",
        action="append",
        default=[],
        help="Inject a custom .cube LUT: SLOT:FSIM:DISPLAY_NAME:PATH_TO_CUBE (repeatable)",
    )
    ap.add_argument(
        "--lut-config",
        default=None,
        help="JSON file mapping custom .cube LUTs to C1..C7 slots (see examples/luts_c5_c7_example.json)",
    )
    ap.add_argument(
        "--lut-cache",
        default=None,
        help="Optional JSON cache path to skip re-fitting unchanged .cube LUTs",
    )
    ap.add_argument(
        "--true-3dlut",
        action="store_true",
        help="v2.2 Scheme E mode: LiveView HW ISP preview + true in-camera 17^3 tetrahedral 3D LUT on still capture (writes LUTS/Lxx.BIN)",
    )
    ap.add_argument(
        "--no-postview",
        action="store_true",
        help="With --true-3dlut: skip grading the separate postview preview buffer",
    )
    ap.add_argument(
        "--no-43",
        action="store_true",
        help="Disable 4:3 aspect ratio unlock (keep 3:2, 2.35:1, 65:24 with renamed labels)",
    )
    ap.add_argument(
        "--no-qol",
        action="store_true",
        help="Disable WB shift / Kelvin / C1-C7 auto-memory QoL hooks",
    )
    ap.add_argument(
        "--v1-fast",
        action="store_true",
        help="Build legacy v1.0 1.02 MB micro fast boot (3 aspects, original 16:9 / 1:1 menu labels)",
    )
    ap.add_argument(
        "--full",
        action="store_true",
        help="Build legacy v1.0 44.97 MB full-RAM preloaded ffboot.bin fallback",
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

    if (args.v1_fast or args.full) and (args.lut or args.lut_config):
        print("ERROR: --lut / --lut-config are only supported in v2.0 mode (omit --v1-fast / --full).", file=sys.stderr)
        return 2

    if args.true_3dlut and (args.v1_fast or args.full):
        print("ERROR: --true-3dlut cannot be combined with --v1-fast / --full.", file=sys.stderr)
        return 2
    if args.true_3dlut and not (args.lut or args.lut_config):
        print("ERROR: --true-3dlut requires at least one --lut or --lut-config.", file=sys.stderr)
        return 2

    build_argv = [str(dat_path), str(out_dir), "--patch", str(patch_path)]
    if args.no_green_led:
        build_argv.append("--no-green-led")

    if args.full:
        print("[1/3] Building legacy v1.0 full-RAM SD-card boot image (44.97 MB ffboot.bin)...")
        rc = build_sd_boot.main(build_argv)
    elif args.v1_fast:
        print("[1/3] Building legacy v1.0 Micro Stage-1 Fast SD-card boot image (1.02 MB ffboot.bin)...")
        rc = build_fast_sd_boot.main(build_argv)
    elif args.true_3dlut:
        for spec in args.lut:
            build_argv.extend(["--lut", spec])
        if args.lut_config:
            build_argv.extend(["--lut-config", args.lut_config])
        if args.lut_cache:
            build_argv.extend(["--lut-cache", args.lut_cache])
        if args.no_postview:
            build_argv.append("--no-postview")
        print("[1/3] Building v2.2 True 3D LUT (Scheme E) SD-card boot image (~1.03 MB ffboot.bin + LUTS/)...")
        rc = build_scheme_e.main(build_argv)
    else:
        for spec in args.lut:
            build_argv.extend(["--lut", spec])
        if args.lut_config:
            build_argv.extend(["--lut-config", args.lut_config])
        if args.lut_cache:
            build_argv.extend(["--lut-cache", args.lut_cache])
        if args.no_43:
            build_argv.append("--no-43")
        if args.no_qol:
            build_argv.append("--no-qol")
        print("[1/3] Building v2.1 Micro Stage-1 Instant SD-card boot image (~1.03 MB ffboot.bin)...")
        rc = build_v2_sd_boot.main(build_argv)
    if rc != 0:
        return rc

    print("\n[2/3] Running post-build binary & static verification...")
    if args.true_3dlut:
        boot_bytes = (out_dir / "ffboot.bin").read_bytes()
        sys_bytes = (out_dir / "ffsys.bin").read_bytes()
        lut_files = sorted((out_dir / "LUTS").glob("L*.BIN"))
        assert len(sys_bytes) == 2048, f"Unexpected ffsys.bin size: {len(sys_bytes)}"
        assert len(boot_bytes) <= 0x00108000, f"ffboot.bin overflows MMU limit: {len(boot_bytes)}"
        assert len(lut_files) > 0, "No LUTS/L*.BIN files generated!"
        print(f"  PASS: ffsys.bin={len(sys_bytes)} B, ffboot.bin={len(boot_bytes)} B, LUTS={len(lut_files)} files")
    else:
        verify_patch.verify_built_directory(out_dir, patch_path, green_led=not args.no_green_led)

    print("\n[3/3] Ready! Copy these files to the root of a FAT32 SD card:")
    print(f"  - {out_dir / 'ffsys.bin'}")
    print(f"  - {out_dir / 'ffboot.bin'}")
    if args.true_3dlut:
        print(f"  - {out_dir / 'LUTS'} (copy the LUTS/ folder as-is)")
    print("\nHow to boot on Fujifilm X100F (v2.12):")
    print("  1. Insert the FAT32 SD card with ffsys.bin and ffboot.bin in the root folder.")
    print("  2. Press & hold the Rear Command Dial (inward) + top Metering button, then switch ON.")
    if args.full:
        print("  3. Rear LED lights solid green while loading (~6s), then boots with:")
        print("       - 3:2  -> 6000x4000 (Stock)")
        print("       - 16:9 -> 6000x2560 (2.35:1 CinemaScope)")
        print("       - 1:1  -> 6000x2208 (65:24 XPan)")
    elif args.v1_fast:
        print("  3. Rear LED flashes green and boots almost instantly (~1s) with:")
        print("       - 3:2  -> 6000x4000 (Stock)")
        print("       - 16:9 -> 6000x2560 (2.35:1 CinemaScope)")
        print("       - 1:1  -> 6000x2208 (65:24 XPan)")
    else:
        print("  3. Rear LED flashes green and boots almost instantly (~1s) with:")
        print("       - 3:2    -> 6000x4000 (Stock)")
        if not args.no_43:
            print("       - 4:3    -> 5328x4000 (Unlocked!)")
        print("       - 2.35:1 -> 6000x2560 (CinemaScope, renamed from 16:9)")
        print("       - 65:24  -> 6000x2208 (XPan, renamed from 1:1)")
        if args.lut or args.lut_config:
            print("       - Custom Hardware ISP Film Simulations active in your assigned C-slots")
            print("         (unassigned slots remain 100% stock Fujifilm colors & names)")
    print("  * Normal power-on (without holding buttons) boots 100% untouched stock firmware.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
