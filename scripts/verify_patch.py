#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Standalone static & post-build binary verifier for Fujifilm X100F v2.12
v1.0 & v2.0 SD-card RAM boot packages (4:3 unlock, 2.35:1, 65:24 XPan,
renamed menus, and custom hardware ISP .cube LUT engine).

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

ISP_HOOK_ADDRS = (
    0x014E07F8,  # mat3x3
    0x014DEAF0,  # lv_curve
    0x014E1388,  # st_curve
    0x014DC758,  # chroma2
    0x014DCF94,  # luma5
    0x014DD20C,  # hue_off
)


def is_data_u32(addr: int) -> bool:
    for lo, hi in DATA_U32_RANGES:
        if lo <= addr < hi:
            return True
    return False


def _decode_arm_b_target(at: int, instr: int) -> int:
    assert (instr & 0xFF000000) == 0xEA000000, f"Expected unconditional ARM B at 0x{at:08x}, got 0x{instr:08x}"
    imm24 = instr & 0xFFFFFF
    if imm24 & 0x800000:
        imm24 -= 0x1000000
    return (at + 8 + (imm24 << 2)) & 0xFFFFFFFF


def _parse_fast_tables(ffboot: bytes):
    t5_addr = struct.unpack_from("<I", ffboot, 0x00103484)[0]
    t6_addr = struct.unpack_from("<I", ffboot, 0x00103538)[0]
    t7_addr = struct.unpack_from("<I", ffboot, 0x00103578)[0]

    got_u32 = {}
    got_u16 = {}
    max_end = 0
    for tbl_addr in (t5_addr, t6_addr, t7_addr):
        p = tbl_addr
        n32 = struct.unpack_from("<I", ffboot, p)[0]
        p += 4
        for _ in range(n32):
            addr, val = struct.unpack_from("<2I", ffboot, p)
            p += 8
            assert addr not in got_u32, f"Duplicate u32 edit in boot table at 0x{addr:08x}"
            got_u32[addr] = val
        n16 = struct.unpack_from("<I", ffboot, p)[0]
        p += 4
        for _ in range(n16):
            addr, val = struct.unpack_from("<2I", ffboot, p)
            p += 8
            assert addr not in got_u16, f"Duplicate u16 edit in boot table at 0x{addr:08x}"
            got_u16[addr] = val
        if p > max_end:
            max_end = p
    return got_u32, got_u16, max_end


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
            if ((new_v >> 25) & 0x7) == 0b101:
                imm24 = new_v & 0xFFFFFF
                if imm24 & 0x800000:
                    imm24 -= 0x1000000
                target = (addr + 8 + (imm24 << 2)) & 0xFFFFFFFF
                assert target % 4 == 0 and 0x00010000 <= target < len(patched), (
                    f"Invalid branch target 0x{target:08x} at 0x{addr:08x}"
                )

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

    f_235 = struct.unpack("<f", struct.pack("<I", 0x3F23D70A))[0]
    f_xpan = struct.unpack("<f", struct.pack("<I", 0x3F0D4FDF))[0]
    assert abs(f_235 - 0.64) < 1e-6 and abs(f_xpan - 0.552) < 1e-6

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


def verify_fast_image(ffboot: bytes, patch: dict, green_led: bool = True) -> dict:
    assert len(ffboot) == 0x00106000, f"Unexpected fast ffboot size: {len(ffboot)}"

    reset_instr = struct.unpack_from("<I", ffboot, 0)[0]
    reset_lit = struct.unpack_from("<I", ffboot, 0x20)[0]
    assert reset_instr == 0xE59FF018, f"Unexpected reset instruction: 0x{reset_instr:08x}"
    if green_led:
        assert reset_lit == 0x00103000, f"Expected early green LED entry 0x00103000, got 0x{reset_lit:08x}"

    bl_word = struct.unpack_from("<I", ffboot, 0x00000698)[0]
    assert bl_word == 0xEB040B58, f"Unexpected loader hook at 0x00000698: 0x{bl_word:08x}"

    got_u32, got_u16, _ = _parse_fast_tables(ffboot)

    exp_u32 = {int(e["address"], 16): int(e["new"], 16) for e in patch.get("u32_edits", [])}
    exp_u16 = {int(e["address"], 16): int(e["new"]) for e in patch.get("u16_edits", [])}
    exp_u32[0x00CC0B5C] = 0xEA000000 | (((0x00103500 - (0x00CC0B5C + 8)) >> 2) & 0xFFFFFF)
    exp_u32[0x00CC0C38] = 0xEA000000 | (((0x00103540 - (0x00CC0C38 + 8)) >> 2) & 0xFFFFFF)

    assert got_u32 == exp_u32, "Fast-boot u32 patch tables mismatch declarative patch JSON!"
    assert got_u16 == exp_u16, "Fast-boot u16 patch tables mismatch declarative patch JSON!"

    return {
        "u16_edits": len(exp_u16),
        "u32_edits": len(patch.get("u32_edits", [])),
        "tail_hooks": 2,
    }


def verify_v2_image(ffboot: bytes, patch: dict, manifest: dict, green_led: bool = True) -> dict:
    assert 0x00106000 <= len(ffboot) <= 0x00107C00, (
        f"v2 ffboot.bin size 0x{len(ffboot):08x} outside safe MMU range 0x00106000..0x00107C00!"
    )
    assert len(ffboot) % 0x1000 == 0, f"v2 ffboot.bin size must be 4KB aligned, got 0x{len(ffboot):08x}"

    reset_instr = struct.unpack_from("<I", ffboot, 0)[0]
    reset_lit = struct.unpack_from("<I", ffboot, 0x20)[0]
    assert reset_instr == 0xE59FF018, f"Unexpected reset instruction: 0x{reset_instr:08x}"
    if green_led:
        assert reset_lit == 0x00103000, f"Expected early green LED entry 0x00103000, got 0x{reset_lit:08x}"

    bl_word = struct.unpack_from("<I", ffboot, 0x00000698)[0]
    assert bl_word == 0xEB040B58, f"Unexpected loader hook at 0x00000698: 0x{bl_word:08x}"

    got_u32, got_u16, tables_end = _parse_fast_tables(ffboot)
    assert tables_end <= 0x00104E00, f"Boot patch tables overlap ENGINE_ADDR (0x{tables_end:08x} > 0x00104E00)"

    # 1. Verify all base v4 crop patch edits are present verbatim
    for e in patch.get("u32_edits", []):
        addr = int(e["address"], 16)
        exp = int(e["new"], 16)
        assert got_u32.get(addr) == exp, f"Missing/corrupt v4 u32 edit at 0x{addr:08x}"
    for e in patch.get("u16_edits", []):
        addr = int(e["address"], 16)
        exp = int(e["new"])
        assert got_u16.get(addr) == exp, f"Missing/corrupt v4 u16 edit at 0x{addr:08x}"

    # 2. Verify boot chain tail hooks
    assert _decode_arm_b_target(0x00CC0B5C, got_u32[0x00CC0B5C]) == 0x00103500
    assert _decode_arm_b_target(0x00CC0C38, got_u32[0x00CC0C38]) == 0x00103540

    # 3. Verify GetString long-jump hook at 0x025DAB10..0x025DAB14
    assert got_u32.get(0x025DAB10) == 0xE51FF004, "Missing ldr pc,[pc,#-4] at GetString 0x025DAB10"
    gs_handler = got_u32.get(0x025DAB14, 0)
    assert 0x00104E00 <= gs_handler < 0x00105400, f"Invalid GetString handler 0x{gs_handler:08x}"

    # 4. Verify 4:3 unlock & Q/Fn menu icon safety (regression guard against Q-button freeze!)
    feats = manifest.get("features", {})
    enable_43 = bool(feats.get("aspect_43_unlocked", False))
    if enable_43:
        assert got_u32.get(0x00E4C698) == 0x01010100 and got_u32.get(0x00E4C69C) == 0x00010101

        vals_addr = got_u32[0x00E631EC]
        main_disp = got_u32[0x00E631F0]
        assert got_u32[0x00E6EB6C] == vals_addr and got_u32[0x00E6EB70] == main_disp
        assert got_u32[0x00E67E98] == vals_addr
        qmenu_disp = got_u32[0x00E67E9C]
        assert got_u32[0x00E89760] == vals_addr
        fn_disp = got_u32[0x00E89764]

        # Validate 12-item vals list + sentinel
        vals = [struct.unpack_from("<I", ffboot, vals_addr + i * 8)[0] for i in range(13)]
        assert vals == [1, 0, 2, 3, 5, 4, 6, 7, 9, 8, 10, 11, 0x7FFFFFFE], f"Corrupt IMAGE SIZE vals: {vals}"

        # Validate Q-Menu tile icons (+0x10) and Fn-Menu icons (+0x00)
        for i in range(12):
            q_icon = struct.unpack_from("<I", ffboot, qmenu_disp + i * 48 + 16)[0]
            assert 0xFF000467 <= q_icon <= 0xFF00046F, f"Invalid Q-Menu row {i} icon 0x{q_icon:08x}"
            fn_icon = struct.unpack_from("<I", ffboot, fn_disp + i * 48 + 0)[0]
            assert 0xFF0004C6 <= fn_icon <= 0xFF0004CE, f"Invalid Fn-Menu row {i} icon 0x{fn_icon:08x}"

        # Validate 4:3 HW JPEG whitelist entries
        exp_wl = [
            (0x028B7B76, 5328), (0x028B7B78, 4000), (0x028B7B7A, 0x0201),
            (0x028B7B7C, 3776), (0x028B7B7E, 2832), (0x028B7B80, 0x0301),
            (0x028B7B82, 2672), (0x028B7B84, 2000), (0x028B7B86, 0x0401),
            (0x028B7B88, 0),    (0x028B7B8A, 0),    (0x028B7B8C, 0x0004),
        ]
        for a, exp_v in exp_wl:
            assert got_u16.get(a) == exp_v, f"4:3 JPEG whitelist mismatch at 0x{a:08x}"

        # Validate 4:3 JPEG buffer size fix (prevents 0-byte alloc / top-of-photo color noise!)
        jb_tgt = _decode_arm_b_target(0x0160874C, got_u32[0x0160874C])
        assert 0x00104E00 <= jb_tgt < 0x00105400, f"Invalid 4:3 JPEG bufsize hook target 0x{jb_tgt:08x}"
        # Validate 4:3 OVF VFP parallax hook & LiveView/TABLE4 patches
        ovf_tgt = _decode_arm_b_target(0x0158A634, got_u32[0x0158A634])
        assert 0x00104E00 <= ovf_tgt < 0x00105400, f"Invalid 4:3 OVF parallax hook target 0x{ovf_tgt:08x}"
        assert got_u32.get(0x019C9444) == 40 and got_u32.get(0x019C9448) == 40, "Missing LCD 4:3 crop bars"
        assert got_u32.get(0x019C9540) == 57 and got_u32.get(0x019C9544) == 57, "Missing EVF 4:3 crop bars"
        assert got_u16.get(0x02A9CE20) == 5328 and got_u16.get(0x02A9CE22) == 4000, "Missing TABLE4 L 4:3"

    # 5. Verify WB Shift / Kelvin / C1-C7 Auto-Memory QoL hooks
    enable_qol = bool(feats.get("wb_custom_qol", False))
    if enable_qol:
        assert got_u32.get(0x014C00E8) == 0xEA000027, (
            f"WB Kelvin shift-keep patch mismatch at 0x014C00E8: got {got_u32.get(0x014C00E8)}"
        )
        for site in (0x00BEB740, 0x00BEB8FC, 0x00BE24E0, 0x014B8F24):
            assert site in got_u32, f"Missing QoL hook at 0x{site:08x}"
            tgt = _decode_arm_b_target(site, got_u32[site])
            assert 0x00104E00 <= tgt < 0x00105400, (
                f"QoL hook 0x{site:08x} target 0x{tgt:08x} out of engine range"
            )

    # 6. Verify custom LUT filter table & optional 6 section-6 ISP hooks
    lut_count = struct.unpack_from("<I", ffboot, 0x00105400)[0]
    assert lut_count == len(manifest.get("filters", [])), (
        f"Filter count mismatch: table={lut_count}, manifest={len(manifest.get('filters', []))}"
    )
    if lut_count > 0:
        for site in ISP_HOOK_ADDRS:
            assert site in got_u32, f"Missing ISP hook at 0x{site:08x}"
            tgt = _decode_arm_b_target(site, got_u32[site])
            assert 0x00104E00 <= tgt < 0x00105400, f"ISP hook 0x{site:08x} target 0x{tgt:08x} out of engine range"
    else:
        for site in ISP_HOOK_ADDRS:
            assert site not in got_u32, f"Unexpected ISP hook at 0x{site:08x} when lut_count == 0"

    return {
        "u16_edits": len(got_u16),
        "u32_edits": len(got_u32),
        "aspect_43": enable_43,
        "wb_custom_qol": enable_qol,
        "lut_count": lut_count,
        "mmu_headroom": 0x00108000 - len(ffboot),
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
    assert hashlib.sha256(ffboot).hexdigest() == manifest["files"]["ffboot.bin"]["sha256"]

    mode = manifest.get("mode")
    if mode == "micro-fast-sd-boot-v2":
        stats = verify_v2_image(ffboot, patch, manifest, green_led=green_led)
        print(
            f"VERIFIED OK (v2.0 micro-fast-sd-boot): ffsys.bin ({len(ffsys)} B) + "
            f"ffboot.bin ({len(ffboot):,} B / {len(ffboot)/(1024*1024):.2f} MB, "
            f"MMU headroom {stats['mmu_headroom']:,} B), "
            f"{stats['u16_edits']} u16 + {stats['u32_edits']} u32 edits, "
            f"4:3={'ON' if stats['aspect_43'] else 'OFF'}, "
            f"QoL={'ON' if stats['wb_custom_qol'] else 'OFF'}, LUTs={stats['lut_count']}."
        )
    elif mode == "micro-fast-sd-boot":
        stats = verify_fast_image(ffboot, patch, green_led=green_led)
        print(
            f"VERIFIED OK (micro-fast-sd-boot): ffsys.bin ({len(ffsys)} B) + ffboot.bin ({len(ffboot):,} B / 1.02 MB), "
            f"{stats['u16_edits']} u16 + {stats['u32_edits']} u32 edits + {stats['tail_hooks']} runtime tail hooks."
        )
    else:
        assert len(ffboot) == 44969984, f"Expected 44,969,984-byte ffboot.bin, got {len(ffboot)}"
        stats = verify_ram_image(ffboot, patch, green_led=green_led)
        print(
            f"VERIFIED OK (full-ram-sd-boot): ffsys.bin ({len(ffsys)} B) + ffboot.bin ({len(ffboot):,} B), "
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
