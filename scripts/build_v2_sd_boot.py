#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Fujifilm X100F (v2.12) v2.0 Micro Stage-1 Instant SD-Boot Builder (~1.03 MB).

What v2.0 builds from a single stock official `FPUPDATE.DAT` (no pre-unpacked RAM needed):
  1. True 4:3 Aspect Ratio Unlocked (5328x4000 L / 3776x2832 M / 2672x2000 S)
     across Main Menu, Custom Edit, Q-Menu, Fn-Menu, and HW JPEG Whitelist
     alongside stock 3:2 (6000x4000), 2.35:1 (6000x2560), and 65:24 XPan (6000x2208).
  2. Accurate On-Screen Aspect Ratio Menu Labels (all camera UI languages):
     3:2, 4:3, 2.35:1 (was 16:9), and 65:24 (was 1:1).
  3. Optional Extensible Custom Hardware ISP Film Simulation Injector (up to 18+
     `.cube` 3D LUTs across C1..C7 x 6 color Film Sims) with Dynamic On-Screen
     Film Simulation Renaming (unassigned slots stay 100% untouched stock Fuji!).

Zero internal NOR Flash / NVRAM writes. 100% RAM-only inside 0x00103000..0x00107C00
(safely below the ARMv7 L1 MMU table at 0x00108000).
"""

import argparse
import json
import pathlib
import struct
import sys

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from build_fast_sd_boot import (  # noqa: E402
    APPLY_ADDR,
    HOOK1_ADDR,
    HOOK2_ADDR,
    HOOK3_ADDR,
    SEC5_RANGE,
    SEC6_RANGE,
    SEC7_RANGE,
    TABLES_BASE,
    assemble_apply_patch_table,
    assemble_hook1,
    assemble_tail_hook,
    encode_b,
    encode_ldr_pc,
    pack_section_table,
)
from build_sd_boot import (  # noqa: E402
    build_ffsys,
    encode_bl,
    install_early_green_led,
    put_u32,
    u32,
)
from inspect_dat import (  # noqa: E402
    DEFAULT_RECIPE_PATH,
    TARGET_FIRMWARE_ID,
    decompress_method4,
    invert_bytes,
    load_recipe,
    sha256_hex,
)
from lut_fitter import (  # noqa: E402
    ACTIVE_CUSTOM_SLOT_ADDR,
    ENTRY_SIZE,
    FSIM_NAME_TO_CTX52,
    HOOK_SITES,
    HUE_IDENTITY_TARGET,
    SLOT_NAME_TO_ID,
    fit_cube_to_x100f_hw,
    pack_entry_256,
)

# ---------------------------------------------------------------------------
# Safe Free RAM Gap Memory Map (0x00103000..0x00107C00, MMU starts @ 0x00108000)
# ---------------------------------------------------------------------------
ENGINE_ADDR = 0x00104E00          # Unified ARM32 engine (6 ISP + GetString + 4:3 + WB/Custom QoL hooks)
FILTER_TABLE_ADDR = 0x00105400    # 4B count + N x 256B CustomFilterEntry structs (keeps 18 LUTs <= 0x00107000!)
SAFE_RAM_LIMIT = 0x00107C00       # Keep >= 1 KB margin below L1 MMU @ 0x00108000

# GetString(str_id, line_idx) hook in section-7 (long-jumped via ldr pc,[pc,#-4])
GET_STRING_ADDR = 0x025DAB10
GET_STRING_DISPLACED_0 = 0xE92D4818  # push {r3, r4, fp, lr}
GET_STRING_DISPLACED_1 = 0xE28DB00C  # add fp, sp, #0xc

# 4:3 (asp=0) critical capture & OVF hooks in section-6
JPEG_BUFSIZE_43_ADDR = 0x0160874C       # ldrb r3, [r0, #0x426] (0xE5D03426) -> map asp=0 to asp=1 (18.35MB)
OVF_PARALLAX_43_ADDR = 0x0158A634       # push {r3-r10, fp, lr} (0xE92D4FF8) -> scale width_f by 0.888f when asp=0
OVF_PARALLAX_43_DISPLACED = 0xE92D4FF8
OVF_STATE_PTR_ADDR = 0x01B4FFB4         # 0x01B4D898 + 0x271C -> *(u8*)(ptr + 0x4D) == current OVF aspect
OVF_SCALE_43_F32 = 0x3F6353F8           # IEEE-754 float32(5328 / 6000) = 0.888f

# WB & Custom Setting (C1..C7) QoL hooks (all persisted via Fuji's own NVRAM backup APIs!)
WB_KELVIN_SHIFT_KEEP_ADDR = 0x014C00E8  # stock 0x0A000027 (beq 0x014c018c) -> 0xEA000027 (b 0x014c018c)
CUSTOM_KELVIN_GUARD_ADDR  = 0x00BEB740  # stock 0xEBFF2E2D (bl 0x00bb6ffc) in copy_custom_settings (0x00BEB690)
CUSTOM_WBSHIFT_COPY_ADDR  = 0x00BEB8FC  # stock 0xE3540007 (cmp r4, #7) in copy_custom_settings (0x00BEB690)
CUSTOM_AUTO_SAVE_ADDR     = 0x00BE24E0  # stock 0xE8BD88F0 (pop {r4-r7,fp,pc}) in set_prop_BE2490 (0x00BE2490)
BASE_WBSHIFT_RESTORE_ADDR = 0x014B8F24  # stock 0xEBFFFEE5 (bl 0x014b8ac0) in BASE Q-menu restore (0x014B8B3C)

SET_PROPERTY_ADDR         = 0x00BB6FFC  # SET_PROPERTY(prop, val, bank, slot)
WRITE_CUSTOM_SLOT_ADDR    = 0x00BB63F4  # write_custom_slot(buf, slot) -> NVRAM 0xF44 + slot*0x100
LIVE_WB_MODE_ADDR         = 0x01122F2A  # 0x01122E2C + 0x0FE (bWb, backup enum 8 == Kelvin)
LIVE_WBSHIFT_ADDR         = 0x01122F2C  # 0x01122E2C + 0x100 (24B: 12 WB modes x (R, B))
CUSTOM_SLOT_BASE_ADDR     = 0x01123D70  # C1..C7 RAM bank 0 base (stride 0x100)
CUSTOM_WBSHIFT_BASE_ADDR  = 0x01123D7A  # C1..C7 + 0x0A (24B reserved WB shift per slot, stock all 0x09)
SETTINGS_BANK_STRIDE      = 0x00001728  # shadow bank 1 offset
IN_CUSTOM_EDIT_ADDR       = 0x011AC6D0  # 0x0119D998 + 0xED38 (1 while inside EDIT/SAVE CUSTOM SETTING)
CUR_MENU_DESC_PTR_ADDR    = 0x01114EC0  # *(u32*)0x01114EC0 -> current menu descriptor (*(u8*)desc == menu_id)
SET_PROP_S_RET_ADDR       = 0x00B510A4  # return addr inside UI wrapper 0x00B51098
BASE_RESTORE_LO           = 0x014B8E18  # start of 0x014B8B3C(0x5B) BASE snapshot restore
APPLY_CUSTOM_ISP_ADDR     = 0x014B8AC0  # applies loaded custom settings + WB shift to live ISP/UI

# 4:3 (asp=0) LiveView / Postview / UI / OVF static / TABLE4 patches
# All addresses verified disjoint from patches/x100f_v212_crop_v4.json.
ASPECT43_SEC5_U32 = [
    # Table A row[0] (4:3): LCD720 (640x480, L/R=40), EVF (910x682, L/R=57), EVFsmall (768x576, L/R=48)
    (0x00F4305C, 40),  (0x00F43060, 40),  (0x00F43064, 640), (0x00F4306C, 40),
    (0x00F4313C, 57),  (0x00F43140, 57),  (0x00F43144, 910), (0x00F4314C, 57),
    (0x00F4321C, 48),  (0x00F43220, 48),  (0x00F43224, 768), (0x00F4322C, 128),
]

ASPECT43_SEC6_U32 = [
    # Normal LiveView row[0] (0x019C942C): LCD (40,40), EVF (57,57), ERF (19,19)
    (0x019C9444, 40),  (0x019C9448, 40),
    (0x019C9540, 57),  (0x019C9544, 57),
    (0x019C963C, 19),  (0x019C9640, 19),
    # Small EVF LiveView row[0] (0x019C90CC): LCD (40,40), SmallEVF (48,48), dev2 (48,48)
    (0x019C90E4, 40),  (0x019C90E8, 40),
    (0x019C91E0, 48),  (0x019C91E4, 48),
    (0x019C92DC, 48),  (0x019C92E0, 48),
    # Dual / Split MF LiveView row[0] (0x019C9744): LCD (67,235), EVF1/2 (93,333)
    (0x019C975C, 67),  (0x019C9760, 235),
    (0x019C9858, 93),  (0x019C985C, 333),
    (0x019C9954, 93),  (0x019C9958, 333),
    # Table D asp=0 (0x018AD1E8): g0 (36,27,568,426), EVF (57,43,910,682), EVFsmall (128,96,768,576)
    (0x018AD1E8, 36),  (0x018AD1EC, 27),  (0x018AD1F0, 568), (0x018AD1F4, 426),
    (0x018AD268, 57),  (0x018AD26C, 43),  (0x018AD270, 910), (0x018AD274, 682),
    (0x018AD2A8, 128), (0x018AD2AC, 96),  (0x018AD2B0, 768), (0x018AD2B4, 576),
    # Table E row[0] (0x019BF2B4, Postview): LCD720, EVF, EVFsmall
    (0x019BF2C4, 40),  (0x019BF2CC, 40),
    (0x019BF374, 57),  (0x019BF378, 43),  (0x019BF37C, 57),  (0x019BF380, 43),  (0x019BF384, 910), (0x019BF388, 682),
    (0x019BF424, 128), (0x019BF428, 96),  (0x019BF42C, 128), (0x019BF430, 96),  (0x019BF434, 768), (0x019BF438, 576),
    # OVF Static Electronic Bright Frame asp=0 (0x015A3F18..0x015A3F28): x=347..588 (0x15B..0x24C), y=150..329 (b 0x015A3F08)
    (0x015A3F18, 0xE300115B),  # movw r1, #0x15b (x_left=347)
    (0x015A3F1C, 0xE50B1014),  # str  r1, [fp, #-0x14]
    (0x015A3F20, 0xE300124C),  # movw r1, #0x24c (x_right=588)
    (0x015A3F24, 0xE50B1010),  # str  r1, [fp, #-0x10]
    (0x015A3F28, 0xEAFFFFF6),  # b    0x015a3f08 (y_top=0x96, y_bot=0x149 -> 0x015a3eb4)
]

ASPECT43_SEC6_U16 = [
    # disp16 LCD720 asp=0 (0x018AD598): use 720x480 stream with 40..680 active 4:3
    (0x018AD598, 0),    (0x018AD59C, 720),  (0x018AD5A8, 720),  (0x018AD5AA, 480),
    (0x018AD5B4, 0),    (0x018AD5B6, 0),
    # disp16 EVF asp=0 (0x018AD618): use 1024x682 @ y=43 stream with 57..967 active 4:3
    (0x018AD61A, 43),   (0x018AD61E, 682),  (0x018AD620, 57),   (0x018AD622, 43),
    (0x018AD624, 910),  (0x018AD626, 682),  (0x018AD62A, 682),  (0x018AD634, 0),   (0x018AD636, 0),
]

ASPECT43_SEC7_U16 = [
    # TABLE 4 Playback / EXIF validator asp=0 (0x02A9CE20..0x02A9CE4F, stock was 0x0!)
    (0x02A9CE20, 5328), (0x02A9CE22, 4000),  # L 4:3
    (0x02A9CE2C, 3776), (0x02A9CE2E, 2832),  # M 4:3
    (0x02A9CE38, 2672), (0x02A9CE3A, 2000),  # S 4:3
    (0x02A9CE44, 640),  (0x02A9CE46, 480),   # Embedded preview 4:3
]

# Unused 1-line 0x00010154 str_ids verified across X100F language tables for L/M/S 4:3
STRID_L_43 = 2693  # 0x0A85
STRID_M_43 = 2736  # 0x0AB0
STRID_S_43 = 2750  # 0x0ABE

# PUA glyphs verified from X100F bitmap font:
#   Main Menu: \uf056=L, \uf057=M, \uf058=S
#   Q-Menu:    \uf05b=L, \uf05c=M, \uf05d=S
STATIC_ASPECT_STRINGS_BASE = [
    (1657, "\uf056 2.35:1"),
    (1658, "\uf056 65:24"),
    (1660, "\uf057 2.35:1"),
    (1661, "\uf057 65:24"),
    (1663, "\uf058 2.35:1"),
    (1664, "\uf058 65:24"),
    (1180, "\uf05b2.35"),
    (1181, "\uf05b65:24"),
    (1183, "\uf05c2.35"),
    (1184, "\uf05c65:24"),
    (1186, "\uf05d2.35"),
    (1187, "\uf05d65:24"),
]
STATIC_ASPECT_STRINGS_43 = [
    (STRID_L_43, "\uf056 4:3"),
    (STRID_M_43, "\uf057 4:3"),
    (STRID_S_43, "\uf058 4:3"),
]

# All 24 Film Simulation str_ids (4 UI contexts x 6 color films -> ctx+0x52 fsim_id)
FSIM_STR_ID_MAP = [
    # PROVIA (0)
    (248, 0), (353, 0), (1141, 0), (1816, 0),
    # Velvia (4)
    (250, 4), (356, 4), (1142, 4), (1817, 4),
    # ASTIA (5)
    (252, 5), (359, 5), (1143, 5), (1818, 5),
    # PRO Neg.Std (6)
    (256, 6), (365, 6), (1145, 6), (1821, 6),
    # PRO Neg.Hi (7)
    (254, 7), (362, 7), (1144, 7), (1820, 7),
    # Classic Chrome (8)
    (49, 8), (1059, 8), (1150, 8), (1819, 8),
]


def extract_section5(inverted_dat, recipe):
    """Decompress ONLY section-5 in memory from FPUPDATE.DAT and verify its SHA-256."""
    reg = next(r for r in recipe["plan"]["regions"] if r["name"] == "section-5")
    src = reg["source"]
    chunk = inverted_dat[src["dat_offset"] : src["dat_offset"] + src["size"]]
    decoded, _ = decompress_method4(chunk)
    assert len(decoded) == src["decoded_size"]
    assert sha256_hex(decoded) == src["sha256"], "section-5 SHA-256 mismatch!"
    return reg["address"], decoded


def build_string_tables_blob(base_addr, enable_43=True, enable_fsim_rename=True):
    """
    Pack:
      - static_map: [{u16 str_id, u16 pool_off}, ..., {0, 0}]
      - fsim_map:   [{u16 str_id, u16 fsim_id}, ..., {0, 0}]
      - str_pool:   null-terminated UTF-16LE strings
    """
    static_strings = list(STATIC_ASPECT_STRINGS_BASE)
    if enable_43:
        static_strings.extend(STATIC_ASPECT_STRINGS_43)

    fsim_pairs = list(FSIM_STR_ID_MAP) if enable_fsim_rename else []

    static_map_addr = base_addr
    fsim_map_addr = static_map_addr + (len(static_strings) + 1) * 4
    str_pool_addr = (fsim_map_addr + (len(fsim_pairs) + 1) * 4 + 3) & ~3

    pool = bytearray()
    static_bin = bytearray()
    for sid, txt in static_strings:
        off = len(pool)
        pool.extend(txt.encode("utf-16-le") + b"\x00\x00")
        if len(pool) & 1:
            pool.append(0)
        static_bin.extend(struct.pack("<HH", sid, off))
    static_bin.extend(struct.pack("<HH", 0, 0))

    fsim_bin = bytearray()
    for sid, fid in fsim_pairs:
        fsim_bin.extend(struct.pack("<HH", sid, fid))
    fsim_bin.extend(struct.pack("<HH", 0, 0))

    blob = bytearray()
    blob.extend(static_bin)
    blob.extend(fsim_bin)
    while len(blob) % 4 != 0:
        blob.append(0)
    assert base_addr + len(blob) == str_pool_addr
    blob.extend(pool)
    while len(blob) % 4 != 0:
        blob.append(0)
    return bytes(blob), static_map_addr, fsim_map_addr, str_pool_addr


def build_imgsize_menu_tables(base_addr, sec5_base, sec5_bytes):
    """
    Build 12-item IMAGE SIZE tables (unlocking L 4:3, M 4:3, S 4:3 alongside 3:2, 2.35:1, 65:24):
      Values: [1 (L 3:2), 0 (L 4:3), 2 (L 2.35), 3 (L 65:24),
               5 (M 3:2), 4 (M 4:3), 6 (M 2.35), 7 (M 65:24),
               9 (S 3:2), 8 (S 4:3), 10(S 2.35), 11(S 65:24), 0x7FFFFFFE]
    """
    def sec5_slice(addr, size):
        off = addr - sec5_base
        assert 0 <= off and off + size <= len(sec5_bytes)
        return sec5_bytes[off : off + size]

    vals_order = [1, 0, 2, 3, 5, 4, 6, 7, 9, 8, 10, 11]
    vals_bin = bytearray()
    for v in vals_order:
        vals_bin.extend(struct.pack("<II", v, 0))
    vals_bin.extend(struct.pack("<II", 0x7FFFFFFE, 0))

    # (val_id, stock_row_idx, main_str_id, qmenu_str_id, fn_icon_fallback_row)
    row_spec = [
        (1,  0, 1656,       1179,       0),  # L 3:2
        (0,  0, STRID_L_43, STRID_L_43, 0),  # L 4:3 (unlocked!)
        (2,  1, 1657,       1180,       1),  # L 2.35:1
        (3,  2, 1658,       1181,       2),  # L 65:24
        (5,  3, 1659,       1182,       3),  # M 3:2
        (4,  3, STRID_M_43, STRID_M_43, 3),  # M 4:3 (unlocked!)
        (6,  4, 1660,       1183,       4),  # M 2.35:1
        (7,  5, 1661,       1184,       5),  # M 65:24
        (9,  6, 1662,       1185,       6),  # S 3:2
        (8,  6, STRID_S_43, STRID_S_43, 6),  # S 4:3 (unlocked!)
        (10, 7, 1663,       1186,       7),  # S 2.35:1
        (11, 8, 1664,       1187,       8),  # S 65:24
    ]
    sentinel_48 = b"\xFF" * 48

    # 1. Main Menu / Custom Edit 12-item display table (0x00E86C80 format, 48B per row)
    main_disp = bytearray()
    for val_id, stock_r, main_sid, _, _ in row_spec:
        row = bytearray(sec5_slice(0x00E86C80 + stock_r * 48, 48))
        if val_id in (1, 5, 9):
            struct.pack_into("<I", row, 8, main_sid)
        else:
            # Replace misleading stock 16:9 / 1:1 bitmap icon with crisp text str_id
            struct.pack_into("<I", row, 4, main_sid)
            struct.pack_into("<I", row, 8, main_sid)
        main_disp.extend(row)
    main_disp.extend(sentinel_48)

    # 2. Q-Menu 12-item display table (0x00E9CC80 format, 48B per row)
    #    Word 2 (+0x08) = top highlight text str_id
    #    Word 4 (+0x10) = MUST stay a valid bitmap icon (0xFF000467..0xFF00046F)!
    qmenu_disp = bytearray()
    for val_id, stock_r, _, q_sid, _ in row_spec:
        row = bytearray(sec5_slice(0x00E9CC80 + stock_r * 48, 48))
        icon_id = struct.unpack_from("<I", row, 16)[0]
        assert 0xFF000467 <= icon_id <= 0xFF00046F, f"Unexpected Q-Menu icon 0x{icon_id:08x}"
        struct.pack_into("<I", row, 8, q_sid)
        qmenu_disp.extend(row)
    qmenu_disp.extend(sentinel_48)

    # 3. Fn-Menu 12-item display table (0x00EA07B0 format, 48B per row)
    #    Word 0 (+0x00) = MUST stay a valid bitmap icon (0xFF0004C6..0xFF0004CE)!
    fn_disp = bytearray()
    for val_id, _, _, _, fn_r in row_spec:
        row = bytearray(sec5_slice(0x00EA07B0 + fn_r * 48, 48))
        icon_id = struct.unpack_from("<I", row, 0)[0]
        assert 0xFF0004C6 <= icon_id <= 0xFF0004CE, f"Unexpected Fn-Menu icon 0x{icon_id:08x}"
        fn_disp.extend(row)
    fn_disp.extend(sentinel_48)

    vals_addr = base_addr
    main_addr = vals_addr + len(vals_bin)
    qmenu_addr = main_addr + len(main_disp)
    fn_addr = qmenu_addr + len(qmenu_disp)
    blob = bytes(vals_bin) + bytes(main_disp) + bytes(qmenu_disp) + bytes(fn_disp)
    return blob, vals_addr, main_addr, qmenu_addr, fn_addr


def assemble_unified_engine(base_addr, table_addr, static_map_addr, fsim_map_addr, str_pool_addr):
    """Assemble ARM32 6-hook ISP Engine (0x100 entry stride) + Dynamic/Aspect GetString Hook."""
    words = []
    lits = []
    lit_refs = []
    labels = {}
    branches = []

    def pc():
        return base_addr + len(words) * 4

    def label(name):
        labels[name] = pc()

    def emit(w):
        words.append(w & 0xFFFFFFFF)

    def emit_ldr_lit(rd, val):
        lit_refs.append((len(words), rd, val & 0xFFFFFFFF))
        words.append(0)

    def emit_b_lbl(name, cond=0xE, is_bl=False):
        branches.append((len(words), name, cond, is_bl))
        words.append(0)

    def emit_b_abs(target, cond=0xE):
        emit(encode_b(pc(), target, cond=cond))

    def emit_bl_abs(target):
        emit(encode_bl(pc(), target))

    # 1. find_custom_filter(r0 = ctx) -> r0 = entry* or 0
    label("find_custom_filter")
    emit(0xE3500000)                  # cmp r0, #0
    emit(0x012FFF1E)                  # bxeq lr
    emit(0xE5D02052)                  # ldrb r2, [r0, #0x52] ; fsim_id
    emit(0xE1A00002)                  # mov r0, r2 -> fall through to find_by_fsim

    # 1b. find_by_fsim(r0 = fsim_id) -> r0 = entry* or 0
    label("find_by_fsim")
    emit(0xE1A02000)                  # mov r2, r0
    emit_ldr_lit(1, ACTIVE_CUSTOM_SLOT_ADDR)
    emit(0xE5D11000)                  # ldrb r1, [r1]        ; active slot (0..6=C1..C7, 7=BASE)
    emit_ldr_lit(3, table_addr)       # r3 = FILTER_TABLE_ADDR
    emit(0xE493C004)                  # ldr ip, [r3], #4     ; ip = count, r3 = &entries[0]
    emit(0xE35C0000)                  # cmp ip, #0
    emit_b_lbl("find_miss", cond=0x0)

    label("find_loop")
    emit(0xE5D30000)                  # ldrb r0, [r3, #0]    ; entry->slot
    emit(0xE1500001)                  # cmp r0, r1
    emit(0x05D30001)                  # ldrbeq r0, [r3, #1]  ; entry->fsim
    emit(0x01500002)                  # cmpeq r0, r2
    emit(0x01A00003)                  # moveq r0, r3
    emit(0x012FFF1E)                  # bxeq lr
    emit(0xE2833C01)                  # add r3, r3, #0x100   ; stride = 256 bytes
    emit(0xE25CC001)                  # subs ip, ip, #1
    emit_b_lbl("find_loop", cond=0x1)

    label("find_miss")
    emit(0xE3A00000)                  # mov r0, #0
    emit(0xE12FFF1E)                  # bx lr

    # 2. copy_rgb_curves(r0 = entry*, r1 = dst_curve_r_base)
    label("copy_rgb_curves")
    emit(0xE2800038)                  # add r0, r0, #0x38
    emit(0xE3A0C003)                  # mov ip, #3
    label("curve_ch_loop")
    emit(0xE3A0201C)                  # mov r2, #28
    label("curve_pt_loop")
    emit(0xE0D030B2)                  # ldrh r3, [r0], #2
    emit(0xE0C130B2)                  # strh r3, [r1], #2
    emit(0xE2522001)                  # subs r2, r2, #1
    emit_b_lbl("curve_pt_loop", cond=0x1)
    emit(0xE3033FFF)                  # movw r3, #0x3fff
    emit(0xE0C130B2)                  # strh r3, [r1], #2
    emit(0xE3A03000)                  # mov r3, #0
    emit(0xE0C130B2)                  # strh r3, [r1], #2
    emit(0xE25CC001)                  # subs ip, ip, #1
    emit_b_lbl("curve_ch_loop", cond=0x1)
    emit(0xE12FFF1E)                  # bx lr

    # 3. hook_mat3x3 (0x014E07F8)
    label("hook_mat3x3")
    emit(0xE92D400F)
    emit(0xE1A00001)
    emit_b_lbl("find_custom_filter", is_bl=True)
    emit(0xE3500000)
    emit_b_lbl("mat3x3_miss", cond=0x0)
    emit(0xE1D020B2)
    emit(0xE3120001)
    emit_b_lbl("mat3x3_miss", cond=0x0)
    emit(0xE59D1000)
    emit(0xE3A02001)
    emit(0xE5C12000)
    emit(0xE2800004)
    emit(0xE2811002)
    emit(0xE3A02009)
    label("mat3x3_loop")
    emit(0xE0D030B2)
    emit(0xE0C130B2)
    emit(0xE2522001)
    emit_b_lbl("mat3x3_loop", cond=0x1)
    emit(0xE8BD800F)
    label("mat3x3_miss")
    emit(0xE8BD400F)
    emit(HOOK_SITES["mat3x3"][1])
    emit_b_abs(HOOK_SITES["mat3x3"][0] + 4)

    # 4. hook_lv_curve (0x014DEAF0)
    label("hook_lv_curve")
    emit(0xE92D400F)
    emit_b_lbl("find_custom_filter", is_bl=True)
    emit(0xE3500000)
    emit_b_lbl("lv_curve_miss", cond=0x0)
    emit(0xE1D020B2)
    emit(0xE3120002)
    emit_b_lbl("lv_curve_miss", cond=0x0)
    emit(0xE59D1004)
    emit(0xE281106C)
    emit_b_lbl("copy_rgb_curves", is_bl=True)
    emit(0xE8BD800F)
    label("lv_curve_miss")
    emit(0xE8BD400F)
    emit(HOOK_SITES["lv_curve"][1])
    emit_b_abs(HOOK_SITES["lv_curve"][0] + 4)

    # 5. hook_st_curve (0x014E1388)
    label("hook_st_curve")
    emit(0xE92D400F)
    emit_b_lbl("find_custom_filter", is_bl=True)
    emit(0xE3500000)
    emit_b_lbl("st_curve_miss", cond=0x0)
    emit(0xE1D020B2)
    emit(0xE3120002)
    emit_b_lbl("st_curve_miss", cond=0x0)
    emit(0xE59D1004)
    emit(0xE281104A)
    emit_b_lbl("copy_rgb_curves", is_bl=True)
    emit(0xE8BD800F)
    label("st_curve_miss")
    emit(0xE8BD400F)
    emit(HOOK_SITES["st_curve"][1])
    emit_b_abs(HOOK_SITES["st_curve"][0] + 4)

    # 6. hook_chroma2 (0x014DC758)
    label("hook_chroma2")
    emit(0xE92D400F)
    emit_b_lbl("find_custom_filter", is_bl=True)
    emit(0xE3500000)
    emit_b_lbl("chroma2_miss", cond=0x0)
    emit(0xE1D020B2)
    emit(0xE3120004)
    emit_b_lbl("chroma2_miss", cond=0x0)
    emit(0xE59D1004)
    emit(0xE3A02001)
    emit(0xE5C12002)
    emit(0xE2800016)
    emit(0xE281102A)
    emit(0xE3A02004)
    label("chroma2_loop")
    emit(0xE0D030B2)
    emit(0xE0C130B2)
    emit(0xE2522001)
    emit_b_lbl("chroma2_loop", cond=0x1)
    emit(0xE8BD800F)
    label("chroma2_miss")
    emit(0xE8BD400F)
    emit(HOOK_SITES["chroma2"][1])
    emit_b_abs(HOOK_SITES["chroma2"][0] + 4)

    # 7. hook_luma5 (0x014DCF94)
    label("hook_luma5")
    emit(0xE92D400F)
    emit_b_lbl("find_custom_filter", is_bl=True)
    emit(0xE3500000)
    emit_b_lbl("luma5_miss", cond=0x0)
    emit(0xE1D020B2)
    emit(0xE3120008)
    emit_b_lbl("luma5_miss", cond=0x0)
    emit(0xE59D1004)
    emit(0xE3A02001)
    emit(0xE5C12005)
    emit(0xE280001E)
    emit(0xE2811060)
    emit(0xE3A02004)
    label("luma5_bnd_loop")
    emit(0xE4D03001)
    emit(0xE4C13001)
    emit(0xE2522001)
    emit_b_lbl("luma5_bnd_loop", cond=0x1)
    emit(0xE3A0200A)
    label("luma5_band_loop")
    emit(0xE0D030B2)
    emit(0xE0C130B2)
    emit(0xE2522001)
    emit_b_lbl("luma5_band_loop", cond=0x1)
    emit(0xE8BD800F)
    label("luma5_miss")
    emit(0xE8BD400F)
    emit(HOOK_SITES["luma5"][1])
    emit_b_abs(HOOK_SITES["luma5"][0] + 4)

    # 8. hook_hue_off (0x014DD20C): Force Stage 5 identity OFF for custom LUTs
    label("hook_hue_off")
    emit(0xE92D400F)
    emit_b_lbl("find_custom_filter", is_bl=True)
    emit(0xE3500000)
    emit_b_lbl("hue_off_miss", cond=0x0)
    emit(0xE1D020B2)
    emit(0xE3120010)
    emit_b_lbl("hue_off_miss", cond=0x0)
    emit(0xE8BD400F)
    emit(0xE92D4FF0)
    emit(0xE28DB020)
    emit(0xE24DD0DC)
    emit(0xE1A05000)
    emit(0xE1A04001)
    emit_b_abs(HUE_IDENTITY_TARGET)
    label("hue_off_miss")
    emit(0xE8BD400F)
    emit(HOOK_SITES["hue_off"][1])
    emit_b_abs(HOOK_SITES["hue_off"][0] + 4)

    # 9. hook_get_string (0x025DAB10, long-jumped via ldr pc,[pc,#-4])
    label("hook_get_string")
    emit(0xE3510000)                      # cmp r1, #0
    emit_b_lbl("get_str_miss", cond=0x1)  # bne get_str_miss

    # 9a. Static Aspect Ratio overrides (L/M/S 4:3, 2.35:1, 65:24)
    emit_ldr_lit(2, static_map_addr)
    label("smap_loop")
    emit(0xE0D230B2)                      # ldrh r3, [r2], #2
    emit(0xE3530000)                      # cmp r3, #0
    emit_b_lbl("smap_done", cond=0x0)
    emit(0xE0D2C0B2)                      # ldrh ip, [r2], #2
    emit(0xE1530000)                      # cmp r3, r0
    emit_b_lbl("smap_loop", cond=0x1)
    emit_ldr_lit(0, str_pool_addr)
    emit(0xE080000C)                      # add r0, r0, ip
    emit(0xE12FFF1E)                      # bx lr

    # 9b. Dynamic Film Simulation overrides (only when active C-slot matches)
    label("smap_done")
    emit_ldr_lit(2, fsim_map_addr)
    label("fmap_loop")
    emit(0xE0D230B2)                      # ldrh r3, [r2], #2
    emit(0xE3530000)                      # cmp r3, #0
    emit_b_lbl("get_str_miss", cond=0x0)
    emit(0xE0D2C0B2)                      # ldrh ip, [r2], #2
    emit(0xE1530000)                      # cmp r3, r0
    emit_b_lbl("fmap_loop", cond=0x1)
    emit(0xE92D400F)                      # push {r0, r1, r2, r3, lr}
    emit(0xE1A0000C)                      # mov r0, ip
    emit_b_lbl("find_by_fsim", is_bl=True)
    emit(0xE3500000)                      # cmp r0, #0
    emit_b_lbl("fmap_miss_pop", cond=0x0)
    emit(0xE28000E0)                      # add r0, r0, #0xE0 ; &entry->name_utf16[0]
    emit(0xE1D030B0)                      # ldrh r3, [r0]
    emit(0xE3530000)                      # cmp r3, #0
    emit_b_lbl("fmap_miss_pop", cond=0x0)
    emit(0xE28DD004)                      # add sp, sp, #4
    emit(0xE8BD800E)                      # pop {r1, r2, r3, pc}
    label("fmap_miss_pop")
    emit(0xE8BD400F)                      # pop {r0, r1, r2, r3, lr}

    label("get_str_miss")
    emit(GET_STRING_DISPLACED_0)          # push {r3, r4, fp, lr}
    emit(GET_STRING_DISPLACED_1)          # add fp, sp, #0xc
    emit(0xE51FF004)                      # ldr pc, [pc, #-4]
    emit(GET_STRING_ADDR + 8)             # .word 0x025DAB18

    # 10. hook_jpeg_bufsize_43 (0x0160874C): Fix 4:3 (asp=0) 0-byte JPEG buffer alloc!
    #     0x018BFB8C only lists asp=1..3; mapping asp=0 -> asp=1 gives 4:3 full 3:2 pool size (18.35 MB L FINE).
    label("hook_jpeg_bufsize_43")
    emit(0xE5D03426)                      # ldrb r3, [r0, #0x426]
    emit(0xE3530000)                      # cmp r3, #0
    emit(0x03A03001)                      # moveq r3, #1
    emit_b_abs(JPEG_BUFSIZE_43_ADDR + 4)  # b 0x01608750

    # 11. hook_ovf_parallax_43 (0x0158A634): Scale OVF VFP parallax width_f (r2) by 0.888f when asp == 0 (4:3)
    label("hook_ovf_parallax_43")
    emit(0xE92D000B)                      # push {r0, r1, r3}
    emit_ldr_lit(3, OVF_STATE_PTR_ADDR)   # ldr r3, =0x01B4FFB4
    emit(0xE5933000)                      # ldr r3, [r3]
    emit(0xE3530000)                      # cmp r3, #0
    emit_b_lbl("ovf43_done", cond=0x0)    # beq ovf43_done
    emit(0xE5D3304D)                      # ldrb r3, [r3, #0x4d]
    emit(0xE3530000)                      # cmp r3, #0
    emit_b_lbl("ovf43_done", cond=0x1)    # bne ovf43_done
    emit(0xEE170A10)                      # vmov r0, s14
    emit(0xEE171A90)                      # vmov r1, s15
    emit(0xEE072A10)                      # vmov s14, r2
    emit_ldr_lit(3, OVF_SCALE_43_F32)     # ldr r3, =0x3F6353F8 (5328/6000 = 0.888f)
    emit(0xEE073A90)                      # vmov s15, r3
    emit(0xEE277A27)                      # vmul.f32 s14, s14, s15
    emit(0xEE172A10)                      # vmov r2, s14
    emit(0xEE070A10)                      # vmov s14, r0
    emit(0xEE071A90)                      # vmov s15, r1
    label("ovf43_done")
    emit(0xE8BD000B)                      # pop {r0, r1, r3}
    emit(OVF_PARALLAX_43_DISPLACED)       # push {r3-r10, fp, lr}
    emit_b_abs(OVF_PARALLAX_43_ADDR + 4)  # b 0x0158A638

    # 12. hook_custom_kelvin_guard (0x00BEB740): Preserve LIVE bWb_Kelvin when loading a non-Kelvin C-slot
    label("hook_custom_kelvin_guard")
    emit(0xE3540007)                      # cmp r4, #7 (dst == LIVE?)
    emit(0x03560000)                      # cmpeq r6, #0 (not factory reset?)
    emit_b_lbl("kelvin_do_set", cond=0x1) # bne kelvin_do_set
    emit_ldr_lit(12, LIVE_WB_MODE_ADDR)   # ldr ip, =0x01122F2A (LIVE bWb, just updated by 0x00BEB718)
    emit(0xE5DCC000)                      # ldrb ip, [ip]
    emit(0xE35C0008)                      # cmp ip, #8 (bWb == Kelvin?)
    emit_b_lbl("kelvin_skip", cond=0x1)   # bne kelvin_skip (keep last manual Kelvin!)
    label("kelvin_do_set")
    emit_bl_abs(SET_PROPERTY_ADDR)        # bl 0x00BB6FFC
    label("kelvin_skip")
    emit_b_abs(CUSTOM_KELVIN_GUARD_ADDR + 4)  # b 0x00BEB744

    # 13a. Helper: copy_wbshift_slot_to_live(r0 = slot 0..6) -> copies 24B C[slot]+0x0A -> LIVE+0x100 (+shadow)
    label("copy_wbshift_slot_to_live")
    emit_ldr_lit(1, CUSTOM_WBSHIFT_BASE_ADDR)  # r1 = 0x01123D7A
    emit(0xE0811400)                           # add r1, r1, r0, lsl #8
    emit_ldr_lit(2, LIVE_WBSHIFT_ADDR)         # r2 = 0x01122F2C
    emit_ldr_lit(3, SETTINGS_BANK_STRIDE)      # r3 = 0x00001728
    emit(0xE3A0C018)                           # mov ip, #24
    label("wb_s2l_loop")
    emit(0xE4D10001)                           # ldrb r0, [r1], #1
    emit(0xE3500012)                           # cmp r0, #18
    emit(0x83A00009)                           # movhi r0, #9 (sanitize out-of-range -> R0/B0)
    emit(0xE7C20003)                           # strb r0, [r2, r3] (shadow bank 1)
    emit(0xE4C20001)                           # strb r0, [r2], #1 (main bank 0)
    emit(0xE25CC001)                           # subs ip, ip, #1
    emit_b_lbl("wb_s2l_loop", cond=0x1)        # bne wb_s2l_loop
    emit(0xE12FFF1E)                           # bx lr

    # 13b. Helper: copy_wbshift_live_to_slot(r0 = slot 0..6) -> copies 24B LIVE+0x100 -> C[slot]+0x0A (+shadow)
    label("copy_wbshift_live_to_slot")
    emit_ldr_lit(1, LIVE_WBSHIFT_ADDR)         # r1 = 0x01122F2C
    emit_ldr_lit(2, CUSTOM_WBSHIFT_BASE_ADDR)  # r2 = 0x01123D7A
    emit(0xE0822400)                           # add r2, r2, r0, lsl #8
    emit_ldr_lit(3, SETTINGS_BANK_STRIDE)      # r3 = 0x00001728
    emit(0xE3A0C018)                           # mov ip, #24
    label("wb_l2s_loop")
    emit(0xE4D10001)                           # ldrb r0, [r1], #1
    emit(0xE7C20003)                           # strb r0, [r2, r3] (shadow bank 1)
    emit(0xE4C20001)                           # strb r0, [r2], #1 (main bank 0)
    emit(0xE25CC001)                           # subs ip, ip, #1
    emit_b_lbl("wb_l2s_loop", cond=0x1)        # bne wb_l2s_loop
    emit(0xE12FFF1E)                           # bx lr

    # 14. hook_custom_wbshift_copy (0x00BEB8FC): Save/Load/Reset per-slot 24B WB Shift inside C1..C7
    label("hook_custom_wbshift_copy")
    emit(0xE3560000)                           # cmp r6, #0 (reset_flag?)
    emit_b_lbl("wb_not_reset", cond=0x0)       # beq wb_not_reset
    # Case 1: RESET CUSTOM SETTING -> reset C[r4]+0x0A..+0x21 (+shadow) to 0x09 (R0,B0)
    emit(0xE3540007)                           # cmp r4, #7
    emit_b_lbl("wb_copy_done", cond=0x2)       # bhs wb_copy_done
    emit_ldr_lit(2, CUSTOM_WBSHIFT_BASE_ADDR)  # r2 = 0x01123D7A
    emit(0xE0822404)                           # add r2, r2, r4, lsl #8
    emit_ldr_lit(3, SETTINGS_BANK_STRIDE)      # r3 = 0x00001728
    emit(0xE3A00009)                           # mov r0, #9
    emit(0xE3A0C018)                           # mov ip, #24
    label("wb_reset_loop")
    emit(0xE7C20003)                           # strb r0, [r2, r3]
    emit(0xE4C20001)                           # strb r0, [r2], #1
    emit(0xE25CC001)                           # subs ip, ip, #1
    emit_b_lbl("wb_reset_loop", cond=0x1)      # bne wb_reset_loop
    emit_b_lbl("wb_copy_done")
    # Case 2: SAVE CURRENT SETTINGS (src==7 LIVE, dst<7 C[r4])
    label("wb_not_reset")
    emit(0xE3550007)                           # cmp r5, #7
    emit_b_lbl("wb_check_load", cond=0x1)      # bne wb_check_load
    emit(0xE3540007)                           # cmp r4, #7
    emit_b_lbl("wb_copy_done", cond=0x2)       # bhs wb_copy_done
    emit(0xE1A00004)                           # mov r0, r4
    emit_b_lbl("copy_wbshift_live_to_slot", is_bl=True)
    emit_b_lbl("wb_copy_done")
    # Case 3: SELECT CUSTOM SETTING (src<7 C[r5], dst==7 LIVE)
    label("wb_check_load")
    emit(0xE3540007)                           # cmp r4, #7
    emit_b_lbl("wb_copy_done", cond=0x1)       # bne wb_copy_done
    emit(0xE3550007)                           # cmp r5, #7
    emit_b_lbl("wb_copy_done", cond=0x2)       # bhs wb_copy_done
    emit(0xE1A00005)                           # mov r0, r5
    emit_b_lbl("copy_wbshift_slot_to_live", is_bl=True)
    label("wb_copy_done")
    emit(0xE3540007)                           # cmp r4, #7 (displaced instruction)
    emit_b_abs(CUSTOM_WBSHIFT_COPY_ADDR + 4)   # b 0x00BEB900

    # 15. hook_base_wbshift_restore (0x014B8F24): Restore slot WB shift on Q-Menu BASE cancel/preview
    label("hook_base_wbshift_restore")
    emit_ldr_lit(0, ACTIVE_CUSTOM_SLOT_ADDR)   # r0 = 0x0112307D
    emit(0xE5D00000)                           # ldrb r0, [r0]
    emit(0xE3500007)                           # cmp r0, #7
    emit_b_lbl("base_wb_skip", cond=0x2)       # bhs base_wb_skip
    emit_b_lbl("copy_wbshift_slot_to_live", is_bl=True)
    label("base_wb_skip")
    emit_bl_abs(APPLY_CUSTOM_ISP_ADDR)         # bl 0x014B8AC0
    emit_b_abs(BASE_WBSHIFT_RESTORE_ADDR + 4)  # b 0x014B8F28

    # 16. hook_auto_save_custom (0x00BE24E0): Auto-persist live recipe & WB shift tweaks into active C1..C7
    label("auto_prop_tbl")
    emit(0x01AE002A)                           # u16 0x002A (Grain), 0x01AE (bWb)
    emit(0x01B001AF)                           # u16 0x01AF (bWb_Kelvin), 0x01B0 (DR)
    emit(0x01D701D6)                           # u16 0x01D6 (Color), 0x01D7 (Sharpness)
    emit(0x01E201D8)                           # u16 0x01D8 (FilmSim), 0x01E2 (NR)
    emit(0x01EE01ED)                           # u16 0x01ED (Highlight), 0x01EE (Shadow)
    emit(0x01F001EF)                           # u16 0x01EF (AcrosFilter), 0x01F0 (MonoFilter)
    emit(0x00000000)                           # terminator

    label("hook_auto_save_custom")
    # Guard 1: ignore reset sentinel val == 0x1AFFFFFF
    emit(0xE3E004E5)                           # mvn r0, #0xe5000000 (0x1AFFFFFF)
    emit(0xE1560000)                           # cmp r6, r0
    emit_b_lbl("auto_done", cond=0x0)          # beq auto_done
    # Guard 2: require UI wrapper 0x00B51098 (saved lr == 0x00B510A4)
    emit(0xE59B0000)                           # ldr r0, [fp, #0]
    emit_ldr_lit(1, SET_PROP_S_RET_ADDR)       # ldr r1, =0x00B510A4
    emit(0xE1500001)                           # cmp r0, r1
    emit_b_lbl("auto_done", cond=0x1)          # bne auto_done
    # Guard 3: exclude Q-Menu BASE snapshot restore (caller lr in 0x014B8E18..0x014B8F2C)
    emit(0xE51B0004)                           # ldr r0, [fp, #-4] (0x00B51098's fp)
    emit(0xE5901000)                           # ldr r1, [r0, #0]  (caller lr)
    emit_ldr_lit(2, BASE_RESTORE_LO)           # ldr r2, =0x014B8E18
    emit(0xE0411002)                           # sub r1, r1, r2
    emit(0xE3510F45)                           # cmp r1, #0x114
    emit_b_lbl("auto_done", cond=0x9)          # bls auto_done
    # Guard 4: exclude EDIT/SAVE CUSTOM SETTING (*(u8*)0x011AC6D0 != 0)
    emit_ldr_lit(0, IN_CUSTOM_EDIT_ADDR)       # r0 = 0x011AC6D0
    emit(0xE5D01000)                           # ldrb r1, [r0]
    emit(0xE3510000)                           # cmp r1, #0
    emit_b_lbl("auto_done", cond=0x1)          # bne auto_done
    # Guard 5: resolve target custom slot r5 (0..6; >=7 BASE -> skip)
    emit_ldr_lit(2, ACTIVE_CUSTOM_SLOT_ADDR)   # r2 = 0x0112307D
    emit(0xE5D25000)                           # ldrb r5, [r2]
    emit_ldr_lit(2, CUR_MENU_DESC_PTR_ADDR)    # r2 = 0x01114EC0
    emit(0xE5922000)                           # ldr r2, [r2]
    emit(0xE3520000)                           # cmp r2, #0
    emit_b_lbl("auto_have_slot", cond=0x0)     # beq auto_have_slot
    emit(0xE5D22000)                           # ldrb r2, [r2] (menu_id)
    emit(0xE3520003)                           # cmp r2, #3 (Q-Menu?)
    emit_b_lbl("auto_have_slot", cond=0x1)     # bne auto_have_slot
    emit(0xE5D02001)                           # ldrb r2, [r0, #1] (*(u8*)0x011AC6D1 Q-Menu slot)
    emit(0xE3520007)                           # cmp r2, #7
    emit(0x31A05002)                           # movlo r5, r2
    label("auto_have_slot")
    emit(0xE3550007)                           # cmp r5, #7
    emit_b_lbl("auto_done", cond=0x2)          # bhs auto_done
    # Check WB Shift R (0x1F3..0x1FE) or B (0x200..0x20B)
    emit(0xE30001F3)                           # movw r0, #0x1f3
    emit(0xE0471000)                           # sub r1, r7, r0
    emit(0xE351000B)                           # cmp r1, #11
    emit_b_lbl("auto_save_wbshift", cond=0x9)  # bls auto_save_wbshift
    emit(0xE2471C02)                           # sub r1, r7, #0x200
    emit(0xE351000B)                           # cmp r1, #11
    emit_b_lbl("auto_save_wbshift", cond=0x9)  # bls auto_save_wbshift
    # Check 12-entry custom recipe property table
    emit_ldr_lit(2, labels["auto_prop_tbl"])   # ldr r2, =auto_prop_tbl
    label("auto_tbl_loop")
    emit(0xE0D230B2)                           # ldrh r3, [r2], #2
    emit(0xE3530000)                           # cmp r3, #0
    emit_b_lbl("auto_done", cond=0x0)          # beq auto_done
    emit(0xE1530007)                           # cmp r3, r7
    emit_b_lbl("auto_tbl_loop", cond=0x1)      # bne auto_tbl_loop
    # Persist recipe prop r7=r6 into C[r5] bank 0
    emit(0xE1A00007)                           # mov r0, r7
    emit(0xE1A01006)                           # mov r1, r6
    emit(0xE3A02000)                           # mov r2, #0
    emit(0xE1A03005)                           # mov r3, r5
    emit_bl_abs(SET_PROPERTY_ADDR)             # bl 0x00BB6FFC
    emit_b_lbl("auto_flush_slot")
    label("auto_save_wbshift")
    emit(0xE1A00005)                           # mov r0, r5
    emit_b_lbl("copy_wbshift_live_to_slot", is_bl=True)
    label("auto_flush_slot")
    emit_ldr_lit(0, CUSTOM_SLOT_BASE_ADDR)     # r0 = 0x01123D70
    emit(0xE0800405)                           # add r0, r0, r5, lsl #8
    emit(0xE1A01005)                           # mov r1, r5
    emit_bl_abs(WRITE_CUSTOM_SLOT_ADDR)        # bl 0x00BB63F4 (persist to NVRAM)
    label("auto_done")
    emit(0xE8BD88F0)                           # pop {r4, r5, r6, r7, fp, pc} (displaced return)

    # Append literal pool
    lit_start = pc()
    lit_map = {}
    for widx, rd, val in lit_refs:
        if val not in lit_map:
            lit_map[val] = lit_start + len(lits) * 4
            lits.append(val)
        words[widx] = encode_ldr_pc(rd, base_addr + widx * 4, lit_map[val])

    # Patch internal branches
    for widx, target_name, cond, is_bl in branches:
        at = base_addr + widx * 4
        tgt = labels[target_name]
        if is_bl:
            assert cond == 0xE
            words[widx] = encode_bl(at, tgt)
        else:
            words[widx] = encode_b(at, tgt, cond=cond)

    words.extend(lits)
    code_bytes = struct.pack(f"<{len(words)}I", *words)
    assert base_addr + len(code_bytes) <= table_addr, (
        f"Engine overflows into filter table (0x{base_addr + len(code_bytes):08x} > 0x{table_addr:08x})"
    )
    return code_bytes, labels


def parse_lut_spec_arg(spec_str):
    """Parse `--lut SLOT:FSIM:NAME:PATH` (handles Windows drive letters like C:\\...)."""
    parts = spec_str.split(":", 3)
    if len(parts) != 4:
        raise ValueError(
            f"Invalid --lut format {spec_str!r}. Expected SLOT:FSIM:DISPLAY_NAME:PATH_TO_CUBE "
            f"(e.g. C7:ASTIA:GR NegFilm:my_lut.cube)"
        )
    slot, fsim, disp_name, cube_str = [p.strip() for p in parts]
    return {
        "slot": slot.upper(),
        "fsim": fsim.upper(),
        "name": disp_name,
        "cube": pathlib.Path(cube_str),
    }


def load_lut_specs(lut_args, lut_config_path):
    """Combine `--lut-config` JSON and repeatable `--lut` CLI flags and validate."""
    specs = []
    if lut_config_path:
        cfg_path = pathlib.Path(lut_config_path)
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        items = raw.get("filters", raw) if isinstance(raw, dict) else raw
        base_dir = cfg_path.resolve().parent
        for item in items:
            cpath = pathlib.Path(item["cube"])
            if not cpath.is_absolute():
                cpath = (base_dir / cpath).resolve()
            specs.append({
                "slot": str(item["slot"]).strip().upper(),
                "fsim": str(item["fsim"]).strip().upper(),
                "name": str(item["name"]).strip(),
                "cube": cpath,
            })

    for s in lut_args or []:
        specs.append(parse_lut_spec_arg(s))

    seen = set()
    for sp in specs:
        if sp["slot"] not in SLOT_NAME_TO_ID:
            raise ValueError(f"Unknown slot {sp['slot']!r}. Valid: {sorted(SLOT_NAME_TO_ID)}")
        if sp["fsim"] not in FSIM_NAME_TO_CTX52:
            raise ValueError(f"Unknown film simulation {sp['fsim']!r}. Valid: {sorted(FSIM_NAME_TO_CTX52)}")
        if not sp["name"]:
            raise ValueError(f"Display name cannot be empty for {sp['slot']}:{sp['fsim']}")
        key = (SLOT_NAME_TO_ID[sp["slot"]], FSIM_NAME_TO_CTX52[sp["fsim"]])
        if key in seen:
            raise ValueError(f"Duplicate custom LUT assignment for {sp['slot']}:{sp['fsim']}")
        seen.add(key)
        if not sp["cube"].is_file():
            raise FileNotFoundError(f"Custom .cube LUT file not found: {sp['cube']}")
    return specs


def fit_or_load_luts(specs, cache_path=None):
    cache = {}
    if cache_path and cache_path.is_file():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    fitted = []
    dirty = False
    total = len(specs)
    for idx, sp in enumerate(specs, 1):
        cube_path = sp["cube"]
        sha = sha256_hex(cube_path.read_bytes())
        ckey = cube_path.name
        cached = cache.get(ckey) or cache.get(sha)
        if cached and cached.get("sha256") == sha:
            hw = cached["hw"]
            metrics = cached["metrics"]
            print(
                f"  [{idx:2d}/{total}] CACHED  {sp['slot']:4s}:{sp['fsim']:14s} -> "
                f"{sp['name']:15s} (dE00={metrics['grid_mean_de00']:.2f})"
            )
        else:
            print(
                f"  [{idx:2d}/{total}] FITTING {sp['slot']:4s}:{sp['fsim']:14s} -> "
                f"{sp['name']:15s} ({cube_path.name}) ...",
                flush=True,
            )
            hw, metrics = fit_cube_to_x100f_hw(cube_path)
            print(
                f"          -> mean dE00={metrics['grid_mean_de00']:.2f} "
                f"(median={metrics['grid_median_de00']:.2f}, gray={metrics['gray_mean_de00']:.2f})",
                flush=True,
            )
            if cache_path:
                cache[ckey] = {
                    "sha256": sha,
                    "path": str(cube_path),
                    "metrics": metrics,
                    "hw": hw,
                }
                dirty = True
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")
        fitted.append((sp, hw, metrics))

    if dirty and cache_path:
        cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    return fitted


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Build X100F v2.12 v2.0 Micro Stage-1 SD-Boot (4:3 Unlock + Renamed Menus + Optional Custom .cube LUTs)"
    )
    ap.add_argument("dat", help="Path to official X100F v2.12 FPUPDATE.DAT")
    ap.add_argument("out_dir", help="Output directory for ffsys.bin & ffboot.bin")
    ap.add_argument(
        "--patch",
        default=str(PROJECT_ROOT / "patches" / "x100f_v212_crop_v4.json"),
        help="Base declarative crop patch JSON (default: patches/x100f_v212_crop_v4.json)",
    )
    ap.add_argument(
        "--lut",
        action="append",
        default=[],
        help="Add a custom .cube LUT: SLOT:FSIM:DISPLAY_NAME:PATH_TO_CUBE (repeatable, e.g. C7:ASTIA:GR NegFilm:lut.cube)",
    )
    ap.add_argument(
        "--lut-config",
        default=None,
        help="JSON config file defining custom .cube LUT slots (see examples/luts_c5_c7_example.json)",
    )
    ap.add_argument(
        "--lut-cache",
        default=None,
        help="Optional JSON cache path to reuse fitted ISP registers across rebuilds",
    )
    ap.add_argument("--no-43", action="store_true", help="Disable 4:3 aspect ratio unlock (keep 3 aspects)")
    ap.add_argument("--no-qol", action="store_true", help="Disable WB shift / Kelvin / C1-C7 auto-memory QoL hooks")
    ap.add_argument("--no-green-led", action="store_true", help="Disable early rear green LED")
    args = ap.parse_args(argv)

    dat_path = pathlib.Path(args.dat)
    out_dir = pathlib.Path(args.out_dir)
    patch_path = pathlib.Path(args.patch)
    cache_path = pathlib.Path(args.lut_cache) if args.lut_cache else None
    enable_43 = not args.no_43
    enable_qol = not args.no_qol

    recipe = load_recipe(DEFAULT_RECIPE_PATH, TARGET_FIRMWARE_ID)
    raw_dat = dat_path.read_bytes()
    if len(raw_dat) != recipe["source_size"] or sha256_hex(raw_dat) != recipe["source_sha256"]:
        print("ERROR: Official FPUPDATE.DAT SHA-256 / size mismatch!", file=sys.stderr)
        return 1

    patch_v4 = json.loads(patch_path.read_text(encoding="utf-8"))
    assert patch_v4["firmware_id"] == recipe["firmware_id"]
    assert patch_v4["source_sha256"] == recipe["source_sha256"]

    # 1. Parse & fit any requested custom .cube LUTs (zero pip deps if none requested!)
    specs = load_lut_specs(args.lut, args.lut_config)
    fitted = fit_or_load_luts(specs, cache_path=cache_path) if specs else []

    # 2. Invert DAT & extract stock loader + section-5 in memory
    inverted = invert_bytes(raw_dat)
    ffsys = build_ffsys(inverted, recipe)

    loader_reg = next(r for r in recipe["plan"]["regions"] if r["name"] == "loader")
    loader_off = loader_reg["source"]["dat_offset"]
    loader_sz = loader_reg["source"]["size"]
    loader_bytes = inverted[loader_off : loader_off + loader_sz]
    assert len(loader_bytes) == 0x40000
    assert sha256_hex(loader_bytes) == loader_reg["source"]["sha256"]

    sec5_base, sec5_bytes = extract_section5(inverted, recipe)

    def sec5_u32(addr):
        return struct.unpack_from("<I", sec5_bytes, addr - sec5_base)[0]

    # 3. Pack Custom Filter Table at FILTER_TABLE_ADDR (0x00105400)
    entries_bin = bytearray()
    entries_bin.extend(struct.pack("<I", len(fitted)))
    filter_manifests = []
    for sp, hw, metrics in fitted:
        slot_id = SLOT_NAME_TO_ID[sp["slot"]]
        fsim_id = FSIM_NAME_TO_CTX52[sp["fsim"]]
        entries_bin.extend(pack_entry_256(slot_id, fsim_id, hw, sp["name"]))
        filter_manifests.append({
            "slot": sp["slot"],
            "fsim": sp["fsim"],
            "display_name": sp["name"],
            "cube_file": sp["cube"].name,
            "metrics": metrics,
        })

    # 4. Pack UI String Tables + (optional) 12-item 4:3 IMAGE SIZE Menu Tables
    str_blob_addr = (FILTER_TABLE_ADDR + len(entries_bin) + 15) & ~15
    str_blob, static_map_addr, fsim_map_addr, str_pool_addr = build_string_tables_blob(
        str_blob_addr,
        enable_43=enable_43,
        enable_fsim_rename=bool(fitted),
    )

    menu_blob = b""
    menu_blob_addr = (str_blob_addr + len(str_blob) + 15) & ~15
    vals_addr = main_disp_addr = qmenu_disp_addr = fn_disp_addr = 0
    if enable_43:
        menu_blob, vals_addr, main_disp_addr, qmenu_disp_addr, fn_disp_addr = build_imgsize_menu_tables(
            menu_blob_addr, sec5_base, sec5_bytes
        )
        payload_end = menu_blob_addr + len(menu_blob)
    else:
        payload_end = str_blob_addr + len(str_blob)

    image_size = max(0x00106000, (payload_end + 0xFFF) & ~0xFFF)
    if image_size > SAFE_RAM_LIMIT:
        raise ValueError(
            f"Payload size 0x{image_size:08x} exceeds safe RAM limit 0x{SAFE_RAM_LIMIT:08x} "
            f"(too many custom LUTs; reduce count below ~22)."
        )

    # 5. Assemble Unified ARM32 Engine at ENGINE_ADDR (0x00104E00)
    engine_bytes, labels = assemble_unified_engine(
        ENGINE_ADDR, FILTER_TABLE_ADDR, static_map_addr, fsim_map_addr, str_pool_addr
    )

    # 6. Collect base v4 crop edits + 4:3 unlock + GetString hook + optional 6 ISP hooks
    sec_u32 = {5: [], 6: [], 7: []}
    sec_u16 = {5: [], 6: [], 7: []}

    def classify(addr):
        if SEC5_RANGE[0] <= addr < SEC5_RANGE[1]:
            return 5
        if SEC6_RANGE[0] <= addr < SEC6_RANGE[1]:
            return 6
        if SEC7_RANGE[0] <= addr < SEC7_RANGE[1]:
            return 7
        raise ValueError(f"Edit address 0x{addr:08x} outside section-5/6/7!")

    for e in patch_v4.get("u32_edits", []):
        a = int(e["address"], 16)
        sec_u32[classify(a)].append((a, int(e["new"], 16)))
    for e in patch_v4.get("u16_edits", []):
        a = int(e["address"], 16)
        sec_u16[classify(a)].append((a, int(e["new"])))

    if enable_43:
        # 6a. Unlock Aspect 0 (4:3) in is_setting_value_allowed (0x00E4C698..0x00E4C69F)
        assert sec5_u32(0x00E4C698) == 0 and sec5_u32(0x00E4C69C) == 0
        sec_u32[5].append((0x00E4C698, 0x01010100))
        sec_u32[5].append((0x00E4C69C, 0x00010101))

        # 6b. Redirect all 4 IMAGE SIZE descriptors (+0x10=vals, +0x14=disp) with strict stock asserts
        menu_ptr_patches = [
            (0x00E631EC, 0x00E9FF3C, vals_addr),        # Main Menu vals
            (0x00E631F0, 0x00E86C80, main_disp_addr),   # Main Menu disp
            (0x00E6EB6C, 0x00E9FF3C, vals_addr),        # Custom Edit vals
            (0x00E6EB70, 0x00E86C80, main_disp_addr),   # Custom Edit disp
            (0x00E67E98, 0x00E6E548, vals_addr),        # Q-Menu vals
            (0x00E67E9C, 0x00E9CC80, qmenu_disp_addr),  # Q-Menu disp
            (0x00E89760, 0x00E90EFC, vals_addr),        # Fn-Menu vals
            (0x00E89764, 0x00EA07B0, fn_disp_addr),     # Fn-Menu disp
        ]
        for p_addr, expected_old, new_ptr in menu_ptr_patches:
            got_old = sec5_u32(p_addr)
            assert got_old == expected_old, (
                f"Menu ptr mismatch at 0x{p_addr:08x}: got 0x{got_old:08x}, expected 0x{expected_old:08x}"
            )
            sec_u32[5].append((p_addr, new_ptr))

        # 6c. Add 4:3 L/M/S resolutions to sec7 HW JPEG whitelist (0x028B7B76..0x028B7B8D)
        wl_43 = [
            (5328, 4000, 1, 2),  # [29] L 4:3
            (3776, 2832, 1, 3),  # [30] M 4:3
            (2672, 2000, 1, 4),  # [31] S 4:3
            (0,    0,    4, 0),  # [32] end sentinel
        ]
        wl_addr = 0x028B7B76
        for w, h, fl, idx_v in wl_43:
            sec_u16[7].append((wl_addr + 0, w))
            sec_u16[7].append((wl_addr + 2, h))
            sec_u16[7].append((wl_addr + 4, (idx_v << 8) | fl))
            wl_addr += 6

        # 6c2. Fix 4:3 top-of-photo color noise (0x0160874C JPEG buffer size + TABLE 4)
        #      and full 4:3 viewfinder framing (LCD/EVF/SmallEVF/ERF/SplitMF/Postview/OVF)
        sec_u32[5].extend(ASPECT43_SEC5_U32)
        sec_u32[6].extend(ASPECT43_SEC6_U32)
        sec_u16[6].extend(ASPECT43_SEC6_U16)
        sec_u16[7].extend(ASPECT43_SEC7_U16)
        sec_u32[6].append((JPEG_BUFSIZE_43_ADDR, encode_b(JPEG_BUFSIZE_43_ADDR, labels["hook_jpeg_bufsize_43"])))
        sec_u32[6].append((OVF_PARALLAX_43_ADDR, encode_b(OVF_PARALLAX_43_ADDR, labels["hook_ovf_parallax_43"])))

    # 6d. Install 6 section-6 ISP hooks ONLY if custom LUTs were requested
    isp_hooks_manifest = {}
    if fitted:
        existing_s6 = {a for a, _ in sec_u32[6]}
        hook_map = [
            ("mat3x3", "hook_mat3x3"),
            ("lv_curve", "hook_lv_curve"),
            ("st_curve", "hook_st_curve"),
            ("chroma2", "hook_chroma2"),
            ("luma5", "hook_luma5"),
            ("hue_off", "hook_hue_off"),
        ]
        for site_key, lbl_name in hook_map:
            addr = HOOK_SITES[site_key][0]
            assert addr not in existing_s6
            sec_u32[6].append((addr, encode_b(addr, labels[lbl_name])))
            isp_hooks_manifest[site_key] = {
                "site": f"0x{addr:08x}",
                "handler": f"0x{labels[lbl_name]:08x}",
            }

    # 6e. Install section-7 GetString(str_id, line_idx) long-jump hook at 0x025DAB10
    existing_s7 = {a for a, _ in sec_u32[7]}
    assert GET_STRING_ADDR not in existing_s7 and (GET_STRING_ADDR + 4) not in existing_s7
    sec_u32[7].append((GET_STRING_ADDR, 0xE51FF004))               # ldr pc, [pc, #-4]
    sec_u32[7].append((GET_STRING_ADDR + 4, labels["hook_get_string"]))

    # 6e2. Install WB Shift / Kelvin / C1-C7 Auto-Save QoL hooks (NVRAM-persisted via Fuji APIs)
    qol_hooks_manifest = {}
    if enable_qol:
        assert sec5_u32(CUSTOM_KELVIN_GUARD_ADDR) == 0xEBFF2E2D, (
            f"Unexpected stock word at 0x{CUSTOM_KELVIN_GUARD_ADDR:08x}: 0x{sec5_u32(CUSTOM_KELVIN_GUARD_ADDR):08x}"
        )
        assert sec5_u32(CUSTOM_WBSHIFT_COPY_ADDR) == 0xE3540007, (
            f"Unexpected stock word at 0x{CUSTOM_WBSHIFT_COPY_ADDR:08x}: 0x{sec5_u32(CUSTOM_WBSHIFT_COPY_ADDR):08x}"
        )
        assert sec5_u32(CUSTOM_AUTO_SAVE_ADDR) == 0xE8BD88F0, (
            f"Unexpected stock word at 0x{CUSTOM_AUTO_SAVE_ADDR:08x}: 0x{sec5_u32(CUSTOM_AUTO_SAVE_ADDR):08x}"
        )
        sec_u32[5].append((
            CUSTOM_KELVIN_GUARD_ADDR,
            encode_b(CUSTOM_KELVIN_GUARD_ADDR, labels["hook_custom_kelvin_guard"]),
        ))
        sec_u32[5].append((
            CUSTOM_WBSHIFT_COPY_ADDR,
            encode_b(CUSTOM_WBSHIFT_COPY_ADDR, labels["hook_custom_wbshift_copy"]),
        ))
        sec_u32[5].append((
            CUSTOM_AUTO_SAVE_ADDR,
            encode_b(CUSTOM_AUTO_SAVE_ADDR, labels["hook_auto_save_custom"]),
        ))
        sec_u32[6].append((WB_KELVIN_SHIFT_KEEP_ADDR, 0xEA000027))  # b 0x014c018c (keep WB shift across K steps)
        sec_u32[6].append((
            BASE_WBSHIFT_RESTORE_ADDR,
            encode_b(BASE_WBSHIFT_RESTORE_ADDR, labels["hook_base_wbshift_restore"]),
        ))
        qol_hooks_manifest = {
            "wb_kelvin_shift_keep": {
                "site": f"0x{WB_KELVIN_SHIFT_KEEP_ADDR:08x}",
                "patch": "0xea000027",
            },
            "custom_kelvin_guard": {
                "site": f"0x{CUSTOM_KELVIN_GUARD_ADDR:08x}",
                "handler": f"0x{labels['hook_custom_kelvin_guard']:08x}",
            },
            "custom_wbshift_copy": {
                "site": f"0x{CUSTOM_WBSHIFT_COPY_ADDR:08x}",
                "handler": f"0x{labels['hook_custom_wbshift_copy']:08x}",
            },
            "custom_auto_save": {
                "site": f"0x{CUSTOM_AUTO_SAVE_ADDR:08x}",
                "handler": f"0x{labels['hook_auto_save_custom']:08x}",
            },
            "base_wbshift_restore": {
                "site": f"0x{BASE_WBSHIFT_RESTORE_ADDR:08x}",
                "handler": f"0x{labels['hook_base_wbshift_restore']:08x}",
            },
        }

    # 6f. Boot chain Hook 2 & Hook 3 in section-5
    sec_u32[5].append((0x00CC0B5C, encode_b(0x00CC0B5C, HOOK2_ADDR)))
    sec_u32[5].append((0x00CC0C38, encode_b(0x00CC0C38, HOOK3_ADDR)))

    # 7. Assemble final ~1.03 MB ffboot.bin RAM image
    fast_ram = bytearray(image_size)
    fast_ram[0:0x40000] = loader_bytes

    led_info = None
    if not args.no_green_led:
        led_info = install_early_green_led(inverted, recipe, fast_ram)

    t5 = pack_section_table(sec_u32[5], sec_u16[5])
    t6 = pack_section_table(sec_u32[6], sec_u16[6])
    t7 = pack_section_table(sec_u32[7], sec_u16[7])

    addr_t5 = TABLES_BASE
    addr_t6 = addr_t5 + len(t5)
    addr_t7 = addr_t6 + len(t6)
    tables_end = addr_t7 + len(t7)
    assert tables_end <= ENGINE_ADDR, (
        f"Boot patch tables overflow into ENGINE_ADDR (0x{tables_end:08x} > 0x{ENGINE_ADDR:08x})"
    )

    fast_ram[addr_t5:addr_t6] = t5
    fast_ram[addr_t6:addr_t7] = t6
    fast_ram[addr_t7:tables_end] = t7

    apply_bin = assemble_apply_patch_table(APPLY_ADDR)
    hook1_bin = assemble_hook1(HOOK1_ADDR, addr_t5)
    hook2_bin = assemble_tail_hook(HOOK2_ADDR, 0x015C1944, 0x1A000011, addr_t6, 0xE8BD89F0)
    hook3_bin = assemble_tail_hook(HOOK3_ADDR, 0x028B7AE0, 0x0D301770, addr_t7, 0xE8BD88F0)

    assert APPLY_ADDR + len(apply_bin) <= TABLES_BASE
    fast_ram[HOOK1_ADDR : HOOK1_ADDR + len(hook1_bin)] = hook1_bin
    fast_ram[HOOK2_ADDR : HOOK2_ADDR + len(hook2_bin)] = hook2_bin
    fast_ram[HOOK3_ADDR : HOOK3_ADDR + len(hook3_bin)] = hook3_bin
    fast_ram[APPLY_ADDR : APPLY_ADDR + len(apply_bin)] = apply_bin
    fast_ram[ENGINE_ADDR : ENGINE_ADDR + len(engine_bytes)] = engine_bytes
    fast_ram[FILTER_TABLE_ADDR : FILTER_TABLE_ADDR + len(entries_bin)] = entries_bin
    fast_ram[str_blob_addr : str_blob_addr + len(str_blob)] = str_blob
    if enable_43:
        fast_ram[menu_blob_addr : menu_blob_addr + len(menu_blob)] = menu_blob

    assert u32(fast_ram, 0x00000698) == 0xEB00009C
    put_u32(fast_ram, 0x00000698, encode_bl(0x00000698, HOOK1_ADDR))

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ffsys.bin").write_bytes(ffsys)
    (out_dir / "ffboot.bin").write_bytes(fast_ram)

    manifest = {
        "firmware_id": recipe["firmware_id"],
        "version": "2.1.0",
        "mode": "micro-fast-sd-boot-v2",
        "patch_name": patch_v4["name"],
        "features": {
            "aspect_43_unlocked": enable_43,
            "aspect_menus_renamed": True,
            "wb_custom_qol": enable_qol,
            "custom_lut_count": len(fitted),
            "dynamic_fsim_rename": bool(fitted),
        },
        "files": {
            "ffsys.bin": {"size": len(ffsys), "sha256": sha256_hex(ffsys)},
            "ffboot.bin": {"size": len(fast_ram), "sha256": sha256_hex(bytes(fast_ram))},
        },
        "memory_map": {
            "boot_tables": f"0x{TABLES_BASE:08x}..0x{tables_end:08x}",
            "engine": f"0x{ENGINE_ADDR:08x}..0x{ENGINE_ADDR + len(engine_bytes):08x}",
            "filter_table": f"0x{FILTER_TABLE_ADDR:08x}..0x{FILTER_TABLE_ADDR + len(entries_bin):08x}",
            "ui_strings": f"0x{str_blob_addr:08x}..0x{str_blob_addr + len(str_blob):08x}",
            "imgsize_menus": f"0x{menu_blob_addr:08x}..0x{payload_end:08x}" if enable_43 else None,
            "image_size": f"0x{image_size:08x}",
            "mmu_headroom_bytes": 0x00108000 - image_size,
        },
        "hooks": {
            "get_string": {
                "site": f"0x{GET_STRING_ADDR:08x}",
                "handler": f"0x{labels['hook_get_string']:08x}",
            },
            **isp_hooks_manifest,
            **qol_hooks_manifest,
        },
        "aspect_unlock_43": {
            "enabled": enable_43,
            "vals_addr": f"0x{vals_addr:08x}" if enable_43 else None,
            "main_disp_addr": f"0x{main_disp_addr:08x}" if enable_43 else None,
            "qmenu_disp_addr": f"0x{qmenu_disp_addr:08x}" if enable_43 else None,
            "fn_disp_addr": f"0x{fn_disp_addr:08x}" if enable_43 else None,
        },
        "filters": filter_manifests,
        "early_green_led": led_info,
    }
    (out_dir / "build_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print("=== X100F v2.12 v2.1 Micro Fast SD-Boot Build Succeeded ===")
    print(f"  ffsys.bin : {len(ffsys):,} B (SHA-256 {manifest['files']['ffsys.bin']['sha256'][:16]}...)")
    print(
        f"  ffboot.bin: {len(fast_ram):,} B / {len(fast_ram) / (1024 * 1024):.2f} MB "
        f"(MMU headroom {manifest['memory_map']['mmu_headroom_bytes']:,} B)"
    )
    print(
        f"  Features  : 4:3={'ON' if enable_43 else 'OFF'}, "
        f"WB/Custom-QoL={'ON' if enable_qol else 'OFF'}, "
        f"Aspect-Rename=ON, Custom-LUTs={len(fitted)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
