#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Fujifilm X100F (v2.12) v2.2 True 3D LUT (Scheme E) SD-Card RAM Boot Builder:
  - LiveView (EVF/LCD): 60 fps zero-lag hardware ISP approximation (Stages 1-4)
  - Still Capture & Embedded Preview: True 17^3 (18x18x18 padded, 23.3 KB L1-resident)
    tetrahedral 3D LUT applied in-place to the packed 4:2:2 YCbCr buffer right before
    hardware JPEG encoding, with Still ISP forced to neutral stock PROVIA.
  - Dynamic SD LUT loader (`A:\\LUTS\\L00.BIN`..`L17.BIN`), cached in safe DRAM
    (`0x000F0100..0x000F5C20`), zero SD read overhead on consecutive shots.
  - Preserves ALL v2.1.0 features (4:3 unlock/framing, 65:24 XPan, 2.35:1, WB/Custom QoL).
  - 100% SD-card RAM boot only, zero NOR Flash writes, zero MMU overlap.
"""

import argparse
import json
import pathlib
import struct
import sys

import numpy as np

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
XPAN_MOD_ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import build_v2_sd_boot as v2  # noqa: E402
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
    invert_bytes,
    load_recipe,
    sha256_hex,
)
from lut_fitter import (  # noqa: E402
    ACTIVE_CUSTOM_SLOT_ADDR,
    FSIM_NAME_TO_CTX52,
    HOOK_SITES,
    SLOT_NAME_TO_ID,
    pack_entry_256,
)

# ---------------------------------------------------------------------------
# Scheme E Verified Safe DRAM Memory Map (inside unused upper L2 pool gap)
# Kernel L2 page table pool starts at 0x00088000 (uses <16 KB of 512 KB).
# 0x000E4000..0x000F8FFF is 100% unreferenced in bootloader + kernel, RWX cacheable.
# ---------------------------------------------------------------------------
SCHEME_E_TABLE_ADDR = 0x000E4000  # 48 KB filter table (up to 191 x 256B CustomFilterEntry structs!)
SCHEME_E_STATE_ADDR = 0x000F0000  # 64B state block:
#   +0x00: u8 active_3dlut_id  (0..N-1 or 0xFF=disabled)
#   +0x01: u8 in_still_isp     (1 while inside 0x014D7860)
#   +0x02: u8 loaded_lut_id    (0..N-1 currently in RAM, 0xFF=none)
#   +0x03: u8 reserved
#   +0x04: u32 last_graded_ptr0 (Main JPEG dedup guard, cleared per shot)
#   +0x08: u32 last_graded_ptr1 (Preview/Thumb dedup guard, cleared per shot)
#   +0x0C: u32 shot_counter     (diagnostic counter of graded buffers)
#   +0x10: char path_buf[32]    ("A:\\LUTS\\L00.BIN\0", writable!)

SCHEME_E_LUT_ADDR   = 0x000F0100  # 18*18*18*4 = 23,328 bytes (0x5B20, 0x000F0100..0x000F5C20)
SCHEME_E_LUT_BYTES  = 18 * 18 * 18 * 4  # 23328 (0x5B20)
SCHEME_E_LUT_CACHE  = 0x5B40            # 64-byte aligned cache maintenance size
SCHEME_E_CHUNK_ADDR = 0x000F7E00        # 256B L1-resident burst chunk buffer (22.8+0.25 KB << 32 KB L1!)
SCHEME_E_CHUNK_SIZE = 256               # 64 pixel-pairs = 128 pixels = 8 x 32B AXI bursts

SCHEME_E_CODE_ADDR  = 0x000F8000  # Scheme E ARM32 engine & hooks (~1.9 KB, max 4 KB)
SCHEME_E_CODE_LIMIT = 0x000F9000

# Verified X100F v2.12 Firmware Hook & API Addresses
STILL_ISP_ADDR      = 0x014D7860  # push {r4, r5, r6, r7, r8, fp, lr} (0xE92D49F0)
STILL_ISP_DISPLACED = 0xE92D49F0

JPEG_MAIN_ADDR      = 0x015C571C  # push {r4-r10, fp, lr} (0xE92D4FF0); r2 = ycbcr_desc
JPEG_MAIN_DISPLACED = 0xE92D4FF0

JPEG_POST_ADDR      = 0x015C1D38  # push {r4-r10, fp, lr} (0xE92D4FF0); r1 = ycbcr_desc
JPEG_POST_DISPLACED = 0xE92D4FF0

SD_RW_FILE_ADDR     = 0x014D5D18  # (char *writable_path, int mode(0=read), void *buf, u32 size) -> int err
CACHE_CLEAN_INV     = 0x00058F84  # (void *addr, u32 size) -> DCCIMVAC
CACHE_CLEAN         = 0x00058F8C  # (void *addr, u32 size) -> DCCMVAC
CACHE_INV           = 0x00058F94  # (void *addr, u32 size) -> DCIMVAC

# Verified X100F v2.12 Raw uITRON-on-ThreadX Kernel APIs (bypass OS_ERROR wrapper!)
OS_GET_TID_ADDR     = 0x00057E20  # () -> u32 current task ID
OS_GET_PRI_ADDR     = 0x0004E9D4  # (u32 tid, u32 *p_tskpri) -> int err (0=E_OK)
OS_CHG_PRI_ADDR     = 0x0004A620  # (u32 tid, u32 new_pri 1..255) -> int err (0=E_OK)
OS_SLEEP_ADDR       = 0x0004DE9C  # (u32 ticks) -> int err (tx_thread_sleep)
SCHEME_E_LOW_PRI    = 14          # Lowest real-task priority (stock tasks=1..13; idle0/idle1=15!)


# ---------------------------------------------------------------------------
# 18x18x18 Padded 17^3 sRGB -> Packed YCbCr (0x00_Cr_Cb_Y) Compiler
# ---------------------------------------------------------------------------
def parse_cube(path: pathlib.Path) -> np.ndarray:
    size = None
    data = []
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("LUT_3D_SIZE"):
                size = int(line.split()[1])
                continue
            if line[0].isalpha():
                continue
            parts = line.split()
            if len(parts) >= 3:
                data.append((float(parts[0]), float(parts[1]), float(parts[2])))
    if size is None or len(data) != size ** 3:
        raise ValueError(f"Invalid .cube file {path}: size={size}, entries={len(data)}")
    arr = np.array(data, dtype=np.float64)
    # Standard .cube order: R fastest, G middle, B slowest -> (R, G, B, 3)
    return arr.reshape(size, size, size, 3).transpose(2, 1, 0, 3)


def tetrahedral_eval_f64(lut: np.ndarray, pts: np.ndarray) -> np.ndarray:
    n = lut.shape[0]
    s = np.clip(pts, 0.0, 1.0) * (n - 1)
    i0 = np.minimum(np.floor(s).astype(np.int32), n - 2)
    f = s - i0
    fr, fg, fb = f[:, 0], f[:, 1], f[:, 2]
    r0, g0, b0 = i0[:, 0], i0[:, 1], i0[:, 2]
    r1, g1, b1 = r0 + 1, g0 + 1, b0 + 1
    c000 = lut[r0, g0, b0]
    c111 = lut[r1, g1, b1]
    out = np.empty_like(c000)

    def apply(m, v1, v2, w0, w1, w2, w3):
        if np.any(m):
            out[m] = (
                w0[m, None] * c000[m]
                + w1[m, None] * v1[m]
                + w2[m, None] * v2[m]
                + w3[m, None] * c111[m]
            )

    m1 = (fr >= fg) & (fg >= fb)
    apply(m1, lut[r1, g0, b0], lut[r1, g1, b0], 1 - fr, fr - fg, fg - fb, fb)
    m2 = (fr >= fb) & (fb > fg)
    apply(m2, lut[r1, g0, b0], lut[r1, g0, b1], 1 - fr, fr - fb, fb - fg, fg)
    m3 = (fb > fr) & (fr >= fg)
    apply(m3, lut[r0, g0, b1], lut[r1, g0, b1], 1 - fb, fb - fr, fr - fg, fg)
    m4 = (fg > fr) & (fr >= fb)
    apply(m4, lut[r0, g1, b0], lut[r1, g1, b0], 1 - fg, fg - fr, fr - fb, fb)
    m5 = (fg >= fb) & (fb > fr)
    apply(m5, lut[r0, g1, b0], lut[r0, g1, b1], 1 - fg, fg - fb, fb - fr, fr)
    m6 = ~(m1 | m2 | m3 | m4 | m5)
    apply(m6, lut[r0, g0, b1], lut[r0, g1, b1], 1 - fb, fb - fg, fg - fr, fr)
    return out


def compile_cube_to_lut18_bytes(cube_path: pathlib.Path) -> bytes:
    """Compile any .cube LUT into 18x18x18 x u32 (0x00_Cr_Cb_Y, 23,328 bytes)."""
    raw_lut = parse_cube(cube_path)
    g17 = np.linspace(0.0, 1.0, 17)
    R, G, B = np.meshgrid(g17, g17, g17, indexing="ij")
    pts = np.stack([R, G, B], axis=-1).reshape(-1, 3)
    out_rgb = np.clip(tetrahedral_eval_f64(raw_lut, pts), 0.0, 1.0)

    r = out_rgb[:, 0] * 255.0
    g = out_rgb[:, 1] * 255.0
    b = out_rgb[:, 2] * 255.0
    Y  = np.clip(np.round( 0.299    * r + 0.587    * g + 0.114    * b), 0, 255).astype(np.uint32)
    Cb = np.clip(np.round(-0.168736 * r - 0.331264 * g + 0.5      * b + 128.0), 0, 255).astype(np.uint32)
    Cr = np.clip(np.round( 0.5      * r - 0.418688 * g - 0.081312 * b + 128.0), 0, 255).astype(np.uint32)

    packed17 = (Y | (Cb << 8) | (Cr << 16)).reshape(17, 17, 17)
    lut18 = np.zeros((18, 18, 18), dtype="<u4")
    lut18[:17, :17, :17] = packed17
    lut18[17, :, :] = lut18[16, :, :]
    lut18[:, 17, :] = lut18[:, 16, :]
    lut18[:, :, 17] = lut18[:, :, 16]
    blob = lut18.tobytes()
    assert len(blob) == SCHEME_E_LUT_BYTES
    return blob


# ---------------------------------------------------------------------------
# ARMv7-A Instruction Encoding Helpers
# ---------------------------------------------------------------------------
def enc_movw(rd, imm16, cond=0xE):
    return (cond << 28) | 0x03000000 | ((imm16 & 0xF000) << 4) | (rd << 12) | (imm16 & 0xFFF)


def enc_movt(rd, imm16, cond=0xE):
    return (cond << 28) | 0x03400000 | ((imm16 & 0xF000) << 4) | (rd << 12) | (imm16 & 0xFFF)


def enc_mul(rd, rn, rm, cond=0xE):
    return (cond << 28) | 0x00000090 | (rd << 16) | (rm << 8) | rn


def enc_mla(rd, rn, rm, ra, cond=0xE):
    return (cond << 28) | 0x00200090 | (rd << 16) | (ra << 12) | (rm << 8) | rn


def enc_usat8(rd, rn, cond=0xE):
    return (cond << 28) | 0x06E80010 | (rd << 12) | rn


def enc_ubfx(rd, rn, lsb, width, cond=0xE):
    return (cond << 28) | 0x07E00050 | ((width - 1) << 16) | (rd << 12) | (lsb << 7) | rn


def enc_ldr_imm(rd, rn, imm12, cond=0xE):
    assert 0 <= imm12 < 4096
    return (cond << 28) | 0x05900000 | (rn << 16) | (rd << 12) | imm12


def enc_str_imm(rd, rn, imm12, cond=0xE):
    assert 0 <= imm12 < 4096
    return (cond << 28) | 0x05800000 | (rn << 16) | (rd << 12) | imm12


def enc_ldrb_imm(rd, rn, imm12, cond=0xE):
    assert 0 <= imm12 < 4096
    return (cond << 28) | 0x05D00000 | (rn << 16) | (rd << 12) | imm12


def enc_strb_imm(rd, rn, imm12, cond=0xE):
    assert 0 <= imm12 < 4096
    return (cond << 28) | 0x05C00000 | (rn << 16) | (rd << 12) | imm12


def enc_dp_reg(op, rd, rn, rm, shift_type=0, shift_imm=0, s=0, cond=0xE):
    # shift_type: 0=lsl, 1=lsr, 2=asr, 3=ror
    return (
        (cond << 28)
        | (op << 21)
        | (s << 20)
        | (rn << 16)
        | (rd << 12)
        | ((shift_imm & 31) << 7)
        | ((shift_type & 3) << 5)
        | rm
    )


def enc_dp_imm(op, rd, rn, imm8, rot=0, s=0, cond=0xE):
    # value = ror(imm8, rot*2)
    return (
        (cond << 28)
        | 0x02000000
        | (op << 21)
        | (s << 20)
        | (rn << 16)
        | (rd << 12)
        | ((rot & 15) << 8)
        | (imm8 & 0xFF)
    )


# Data-processing opcodes
OP_AND, OP_EOR, OP_SUB, OP_RSB, OP_ADD, OP_CMP, OP_ORR, OP_MOV, OP_BIC = (
    0x0, 0x1, 0x2, 0x3, 0x4, 0xA, 0xC, 0xD, 0xE
)


# ---------------------------------------------------------------------------
# Assemble Scheme E ARM32 Engine at SCHEME_E_CODE_ADDR (0x000F8000)
# ---------------------------------------------------------------------------
def assemble_scheme_e_engine(base_addr: int, filter_table_addr: int):
    words = []
    labels = {}
    branches = []
    lit_refs = []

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

    # =========================================================================
    # 1. find_filter_index(r0 = fsim_id) -> r0 = idx (0..N-1) or 0xFF if miss
    #    Clobbers: r0, r1, r2, r3, ip
    # =========================================================================
    label("find_filter_index")
    emit(enc_dp_reg(OP_MOV, 2, 0, 0))                # mov r2, r0 (fsim_id)
    emit_ldr_lit(1, ACTIVE_CUSTOM_SLOT_ADDR)
    emit(enc_ldrb_imm(1, 1, 0))                      # ldrb r1, [r1] (active slot)
    emit_ldr_lit(3, filter_table_addr)
    emit(0xE493C004)                                 # ldr ip, [r3], #4 (count; r3 = &entries[0])
    emit(enc_dp_imm(OP_CMP, 0, 12, 0, s=1))          # cmp ip, #0
    emit_b_lbl("ffi_miss", cond=0x0)                 # beq ffi_miss
    emit(enc_dp_imm(OP_MOV, 0, 0, 0))                # mov r0, #0 (idx = 0)

    label("ffi_loop")
    emit(enc_ldrb_imm(12, 3, 0))                     # Wait: don't clobber ip (count)!
    # Undo previous word and use r12=count, push nothing: pack slot|fsim into r1!
    words.pop()
    # Combine (fsim<<8)|slot in r1 so r2 is free as scratch!
    emit(enc_dp_reg(OP_ORR, 1, 1, 2, shift_type=0, shift_imm=8))  # orr r1, r1, r2, lsl #8

    label("ffi_loop2")
    emit(0xE1D320B0)                                 # ldrh r2, [r3, #0] (entry->slot | entry->fsim<<8)
    emit(enc_dp_reg(OP_CMP, 0, 2, 1, s=1))           # cmp r2, r1
    emit(0x012FFF1E)                                 # bxeq lr (r0 = idx!)
    emit(enc_dp_imm(OP_ADD, 3, 3, 1, rot=12))        # add r3, r3, #0x100
    emit(enc_dp_imm(OP_ADD, 0, 0, 1))                # add r0, r0, #1
    emit(enc_dp_imm(OP_SUB, 12, 12, 1, s=1))         # subs ip, ip, #1
    emit_b_lbl("ffi_loop2", cond=0x1)                # bne ffi_loop2

    label("ffi_miss")
    emit(enc_dp_imm(OP_MOV, 0, 0, 0xFF))             # mov r0, #0xFF
    emit(0xE12FFF1E)                                 # bx lr

    # =========================================================================
    # 2. hook_still_isp (0x014D7860: r0=out, r1=ctx)
    #    - Checks if (active_slot, ctx[0x52]) matches a custom LUT.
    #    - Clears last_graded_ptr0 & last_graded_ptr1 for this shot.
    #    - If matched: sets active_3dlut_id=idx, in_still_isp=1, ctx[0x52]=0 (PROVIA),
    #      calls stock 0x014D7860, then restores ctx[0x52] and in_still_isp=0!
    #    - If not matched: sets active_3dlut_id=0xFF, in_still_isp=0, chains stock!
    # =========================================================================
    label("hook_still_isp")
    emit(0xE92D407F)                                 # push {r0, r1, r2, r3, r4, r5, r6, lr}
    emit_ldr_lit(4, SCHEME_E_STATE_ADDR)             # r4 = STATE
    emit(enc_dp_imm(OP_MOV, 3, 0, 0))                # mov r3, #0
    emit(enc_str_imm(3, 4, 4))                       # str r3, [r4, #4]  (last_graded_ptr0 = 0)
    emit(enc_str_imm(3, 4, 8))                       # str r3, [r4, #8]  (last_graded_ptr1 = 0)
    emit(enc_dp_imm(OP_CMP, 0, 1, 0, s=1))           # cmp r1, #0 (ctx null check)
    emit_b_lbl("still_isp_miss", cond=0x0)
    emit(enc_ldrb_imm(5, 1, 0x52))                   # r5 = orig_fsim = ctx[0x52]
    emit(enc_dp_reg(OP_MOV, 0, 0, 5))                # r0 = orig_fsim
    emit_b_lbl("find_filter_index", is_bl=True)      # r0 = idx or 0xFF
    emit(enc_dp_imm(OP_CMP, 0, 0, 0xFF, s=1))        # cmp r0, #0xFF
    emit_b_lbl("still_isp_miss", cond=0x0)

    # Matched! r0 = idx, r4 = STATE, r5 = orig_fsim, [sp,#4] = ctx
    emit(enc_strb_imm(0, 4, 0))                      # STATE[0] = active_3dlut_id = idx
    emit(enc_dp_imm(OP_MOV, 3, 0, 1))                # mov r3, #1
    emit(enc_strb_imm(3, 4, 1))                      # STATE[1] = in_still_isp = 1
    emit(enc_ldr_imm(6, 13, 4))                      # r6 = ctx ([sp, #4])
    emit(enc_dp_imm(OP_MOV, 3, 0, 0))                # mov r3, #0 (PROVIA!)
    emit(enc_strb_imm(3, 6, 0x52))                   # ctx[0x52] = 0 (stock PROVIA!)

    # Reload original r0..r3 and call stock 0x014D7860 via trampoline
    emit(0xE89D000F)                                 # ldmia sp, {r0, r1, r2, r3}
    emit_b_lbl("trampoline_still_isp", is_bl=True)

    # Restore ctx[0x52] = orig_fsim, STATE[1] = in_still_isp = 0, return to caller!
    emit(enc_strb_imm(5, 6, 0x52))                   # ctx[0x52] = orig_fsim
    emit(enc_dp_imm(OP_MOV, 3, 0, 0))
    emit(enc_strb_imm(3, 4, 1))                      # STATE[1] = in_still_isp = 0
    emit(enc_str_imm(0, 13, 0))                      # preserve return value r0 across pop!
    emit(0xE8BD807F)                                 # pop {r0, r1, r2, r3, r4, r5, r6, pc}

    label("still_isp_miss")
    emit(enc_dp_imm(OP_MOV, 3, 0, 0xFF))
    emit(enc_strb_imm(3, 4, 0))                      # STATE[0] = 0xFF (disabled)
    emit(enc_dp_imm(OP_MOV, 3, 0, 0))
    emit(enc_strb_imm(3, 4, 1))                      # STATE[1] = 0
    emit(0xE8BD407F)                                 # pop {r0, r1, r2, r3, r4, r5, r6, lr}

    label("trampoline_still_isp")
    emit(STILL_ISP_DISPLACED)                        # push {r4-r8, fp, lr}
    emit_b_abs(STILL_ISP_ADDR + 4)                   # b 0x014D7864

    # =========================================================================
    # 3. hook_jpeg_main (0x015C571C: r2 = ycbcr_desc; has stack args!)
    # =========================================================================
    label("hook_jpeg_main")
    emit(0xE92D500F)                                 # push {r0, r1, r2, r3, ip, lr} (8B aligned!)
    emit(enc_dp_reg(OP_MOV, 0, 0, 2))                # r0 = ycbcr_desc
    emit_b_lbl("apply_3dlut_to_desc", is_bl=True)
    emit(0xE8BD500F)                                 # pop {r0, r1, r2, r3, ip, lr} (sp restored!)
    emit(JPEG_MAIN_DISPLACED)                        # push {r4-r10, fp, lr}
    emit_b_abs(JPEG_MAIN_ADDR + 4)                   # b 0x015C5720

    # =========================================================================
    # 4. hook_jpeg_postview (0x015C1D38: r1 = ycbcr_desc)
    # =========================================================================
    label("hook_jpeg_postview")
    emit(0xE92D500F)                                 # push {r0, r1, r2, r3, ip, lr} (8B aligned!)
    emit(enc_dp_reg(OP_MOV, 0, 0, 1))                # r0 = ycbcr_desc
    emit_b_lbl("apply_3dlut_to_desc", is_bl=True)
    emit(0xE8BD500F)                                 # pop {r0, r1, r2, r3, ip, lr}
    emit(JPEG_POST_DISPLACED)                        # push {r4-r10, fp, lr}
    emit_b_abs(JPEG_POST_ADDR + 4)                   # b 0x015C1D3C

    # =========================================================================
    # 5. apply_3dlut_to_desc(r0 = ycbcr_desc*)
    #    Validates descriptor, lazy-loads LUT from SD if needed, maintains cache,
    #    and runs grade_ycbcr_buffer in-place.
    # =========================================================================
    label("apply_3dlut_to_desc")
    emit(0xE92D47F0)                                 # push {r4-r10, lr} (8 words = 8B aligned!)
    emit_ldr_lit(4, SCHEME_E_STATE_ADDR)             # r4 = STATE
    emit(enc_ldrb_imm(5, 4, 0))                      # r5 = active_3dlut_id
    emit(enc_dp_imm(OP_CMP, 0, 5, 0xFF, s=1))        # cmp r5, #0xFF
    emit_b_lbl("apply_done", cond=0x0)               # beq apply_done (stock!)
    emit(enc_dp_imm(OP_CMP, 0, 0, 0, s=1))           # cmp desc, #0
    emit_b_lbl("apply_done", cond=0x0)

    # Extract ycbcr_desc fields: +0x04=buf, +0x0c=stride, +0x10=width_bytes, +0x14=height
    emit(enc_ldr_imm(6, 0, 0x04))                    # r6 = buf_ptr
    emit(enc_ldr_imm(7, 0, 0x0C))                    # r7 = stride
    emit(enc_ldr_imm(8, 0, 0x10))                    # r8 = width_bytes
    emit(enc_ldr_imm(9, 0, 0x14))                    # r9 = height

    # Sanity checks: 0x02B00000 <= buf_ptr < 0xC0000000 (covers DRAM bank 0, uncached alias, and bank 1 @ 0x80000000)
    emit_ldr_lit(1, 0x02B00000)
    emit(enc_dp_reg(OP_CMP, 0, 6, 1, s=1))
    emit_b_lbl("apply_done", cond=0x3)               # blo apply_done
    emit(enc_dp_imm(OP_CMP, 0, 6, 3, rot=1, s=1))    # cmp r6, #0xC0000000 (3 ror 2)
    emit_b_lbl("apply_done", cond=0x2)               # bhs apply_done

    # Sanity checks: 0 < width_bytes <= stride <= 32768, 0 < height <= 8192
    emit(enc_dp_imm(OP_CMP, 0, 8, 4, s=1))
    emit_b_lbl("apply_done", cond=0x3)               # blo apply_done
    emit(enc_dp_reg(OP_CMP, 0, 7, 8, s=1))           # cmp stride, width_bytes
    emit_b_lbl("apply_done", cond=0x3)               # blo apply_done
    emit(enc_dp_imm(OP_CMP, 0, 7, 0x80, rot=12, s=1))# cmp stride, #0x8000
    emit_b_lbl("apply_done", cond=0x8)               # bhi apply_done
    emit(enc_dp_imm(OP_CMP, 0, 9, 1, s=1))           # cmp height, #1
    emit_b_lbl("apply_done", cond=0x3)               # blo apply_done
    emit(enc_dp_imm(OP_CMP, 0, 9, 0x20, rot=12, s=1))# cmp height, #0x2000
    emit_b_lbl("apply_done", cond=0x8)               # bhi apply_done

    # Dedup check: skip if buf_ptr == last_graded_ptr0 or last_graded_ptr1
    emit(enc_ldr_imm(1, 4, 4))
    emit(enc_dp_reg(OP_CMP, 0, 6, 1, s=1))
    emit_b_lbl("apply_done", cond=0x0)
    emit(enc_ldr_imm(1, 4, 8))
    emit(enc_dp_reg(OP_CMP, 0, 6, 1, s=1))
    emit_b_lbl("apply_done", cond=0x0)

    # Lazy SD LUT load if loaded_lut_id != active_3dlut_id
    emit(enc_ldrb_imm(1, 4, 2))                      # r1 = loaded_lut_id
    emit(enc_dp_reg(OP_CMP, 0, 1, 5, s=1))
    emit_b_lbl("lut_ready", cond=0x0)                # beq lut_ready

    # Format "A:\LUTS\Lxx.BIN\0" at STATE + 0x10 (indices 9 and 10 are '0'..'9')
    # Compute tens = r5 / 10, ones = r5 % 10 via tiny subtraction loop
    emit(enc_dp_imm(OP_MOV, 1, 0, 0))                # r1 = tens = 0
    emit(enc_dp_reg(OP_MOV, 2, 0, 5))                # r2 = rem = active_3dlut_id
    label("div10_loop")
    emit(enc_dp_imm(OP_CMP, 0, 2, 10, s=1))
    emit_b_lbl("div10_done", cond=0x3)               # blo div10_done
    emit(enc_dp_imm(OP_SUB, 2, 2, 10))
    emit(enc_dp_imm(OP_ADD, 1, 1, 1))
    emit_b_lbl("div10_loop")
    label("div10_done")
    emit(enc_dp_imm(OP_ADD, 1, 1, 0x30))             # '0' + tens
    emit(enc_dp_imm(OP_ADD, 2, 2, 0x30))             # '0' + ones
    emit(enc_strb_imm(1, 4, 0x10 + 9))               # path_buf[9]
    emit(enc_strb_imm(2, 4, 0x10 + 10))              # path_buf[10]

    # Clean+Inv LUT buffer before DMA SD read
    emit_ldr_lit(0, SCHEME_E_LUT_ADDR)
    emit_ldr_lit(1, SCHEME_E_LUT_CACHE)
    emit_bl_abs(CACHE_CLEAN_INV)

    # SD_RW_FILE(path_buf, mode=0, dst=SCHEME_E_LUT_ADDR, size=SCHEME_E_LUT_BYTES)
    emit(enc_dp_imm(OP_ADD, 0, 4, 0x10))             # r0 = STATE + 0x10
    emit(enc_dp_imm(OP_MOV, 1, 0, 0))                # r1 = 0 (READ)
    emit_ldr_lit(2, SCHEME_E_LUT_ADDR)               # r2 = dst
    emit_ldr_lit(3, SCHEME_E_LUT_BYTES)              # r3 = 23328
    emit_bl_abs(SD_RW_FILE_ADDR)
    emit(enc_dp_imm(OP_CMP, 0, 0, 0, s=1))           # cmp err, #0
    emit_b_lbl("sd_read_ok", cond=0x0)
    # Read failed -> mark loaded_lut_id=0xFF and bail safely!
    emit(enc_dp_imm(OP_MOV, 1, 0, 0xFF))
    emit(enc_strb_imm(1, 4, 2))
    emit_b_lbl("apply_done")

    label("sd_read_ok")
    emit_ldr_lit(0, SCHEME_E_LUT_ADDR)
    emit_ldr_lit(1, SCHEME_E_LUT_CACHE)
    emit_bl_abs(CACHE_INV)
    emit(enc_strb_imm(5, 4, 2))                      # STATE[2] = loaded_lut_id = active_3dlut_id

    label("lut_ready")
    # Record buf_ptr in dedup slot (ptr0 if height > 1024 else ptr1)
    emit(enc_dp_imm(OP_CMP, 0, 9, 4, rot=12, s=1))   # cmp height, #1024 (4 << 8)
    emit(enc_str_imm(6, 4, 4, cond=0x8))             # strhi r6, [r4, #4]
    emit(enc_str_imm(6, 4, 8, cond=0x9))             # strls r6, [r4, #8]
    # Increment diagnostic counter STATE[0x0C]
    emit(enc_ldr_imm(1, 4, 0x0C))
    emit(enc_dp_imm(OP_ADD, 1, 1, 1))
    emit(enc_str_imm(1, 4, 0x0C))

    # Cache Invalidate YCbCr buffer BEFORE CPU reads DMA-written ISP output
    emit(enc_dp_reg(OP_MOV, 0, 0, 6))                # r0 = buf_ptr
    emit(enc_mul(1, 7, 9))                           # r1 = stride * height
    emit_bl_abs(CACHE_INV)

    # Run fast in-place 3D LUT pass: grade_ycbcr_buffer(buf_ptr, stride, width_bytes, height)
    emit(enc_dp_reg(OP_MOV, 0, 0, 6))
    emit(enc_dp_reg(OP_MOV, 1, 0, 7))
    emit(enc_dp_reg(OP_MOV, 2, 0, 8))
    emit(enc_dp_reg(OP_MOV, 3, 0, 9))
    emit_b_lbl("grade_ycbcr_buffer", is_bl=True)

    # Cache Clean YCbCr buffer AFTER CPU writes so HW JPEG DMA sees graded pixels!
    emit(enc_dp_reg(OP_MOV, 0, 0, 6))
    emit(enc_mul(1, 7, 9))
    emit_bl_abs(CACHE_CLEAN)

    label("apply_done")
    emit(0xE8BD87F0)                                 # pop {r4-r10, pc}

    # =========================================================================
    # 6. grade_ycbcr_buffer(r0=buf_ptr, r1=stride, r2=width_bytes, r3=height)
    #    Fast, non-blocking packed 4:2:2 [Y0, Y1, Cb, Cr] -> 18x18x18 3D LUT:
    #      - 256-byte L1-cached chunk buffer (0x000F7E00) with 32B LDMIA/STMIA
    #        AXI INCR8 bursts (eliminates single-word non-cacheable DRAM stalls
    #        while keeping 22.8 KB LUT + 0.25 KB chunk 100% hot in 32 KB L1!).
    #      - Co-sited ITU-R BT.601 4:2:2: Pixel 0 computes (Y0', Cb0', Cr0'),
    #        Pixel 1 computes Y1' only (or skips completely when Y1 == Y0).
    #      - Zero-movw shift-add 3D LUT base indexing (g0*72, r0*1296).
    #      - Non-blocking ThreadX scheduling (for full-res height > 1024):
    #        drops thread priority to 240 (AE/AF/Buttons/Shutter preempt in <10us!)
    #        + gentle 1-tick sleep every 64 rows, then restores original priority!
    #
    #    Stack layout (48 bytes, 8B aligned):
    #      [sp+0]  = row_ptr (DRAM start of current row)
    #      [sp+4]  = stride
    #      [sp+8]  = width_aligned (width_bytes & ~3)
    #      [sp+12] = rows_left
    #      [sp+16] = dR
    #      [sp+20] = dG
    #      [sp+24] = dB
    #      [sp+28] = pix0_packed (Y0' | (Cb0' << 16) | (Cr0' << 24))
    #      [sp+32] = cur_dram_ptr (DRAM cursor inside current row)
    #      [sp+36] = rem_bytes    (bytes left in current row)
    #      [sp+40] = saved_tid    (non-zero iff priority was lowered to 240)
    #      [sp+44] = saved_pri    (original priority; also non-zero iff height>1024)
    # =========================================================================
    label("grade_ycbcr_buffer")
    emit(0xE92D5FF0)                                 # push {r4-r11, ip, lr} (10 words = 8B aligned!)
    emit(enc_dp_imm(OP_SUB, 13, 13, 48))             # sub sp, sp, #48
    emit(enc_dp_imm(OP_BIC, 2, 2, 3))                # width_aligned = width_bytes & ~3
    emit(enc_str_imm(0, 13, 0))                      # [sp+0]  = row_ptr
    emit(enc_str_imm(1, 13, 4))                      # [sp+4]  = stride
    emit(enc_str_imm(2, 13, 8))                      # [sp+8]  = width_aligned
    emit(enc_str_imm(3, 13, 12))                     # [sp+12] = rows_left
    emit(enc_dp_imm(OP_MOV, 4, 0, 0))
    emit(enc_str_imm(4, 13, 40))                     # [sp+40] = saved_tid = 0
    emit(enc_str_imm(4, 13, 44))                     # [sp+44] = saved_pri = 0

    # If height > 1024 (full-res Main JPEG), drop priority to SCHEME_E_LOW_PRI (240)
    # so AE, AF, Buttons, UI, and Shutter stay 100% responsive during background grading!
    emit(enc_dp_imm(OP_CMP, 0, 3, 4, rot=12, s=1))   # cmp height, #1024 (4 << 8)
    emit_b_lbl("pri_init_done", cond=0x9)            # bls pri_init_done
    emit(enc_dp_imm(OP_MOV, 4, 0, 1))
    emit(enc_str_imm(4, 13, 44))                     # mark large-image yield active even if get_pri fails
    emit_bl_abs(OS_GET_TID_ADDR)                     # r0 = tid
    emit(enc_dp_imm(OP_CMP, 0, 0, 0, s=1))
    emit_b_lbl("pri_init_done", cond=0x0)            # beq pri_init_done
    emit(enc_dp_reg(OP_MOV, 4, 0, 0))                # r4 = tid
    emit(enc_dp_imm(OP_ADD, 1, 13, 44))              # r1 = &saved_pri ([sp+44])
    emit_bl_abs(OS_GET_PRI_ADDR)                     # err = get_pri(tid, &saved_pri)
    emit(enc_dp_imm(OP_CMP, 0, 0, 0, s=1))
    emit_b_lbl("pri_init_done", cond=0x1)            # bne pri_init_done
    emit(enc_dp_reg(OP_MOV, 0, 0, 4))                # r0 = tid
    emit(enc_dp_imm(OP_MOV, 1, 0, SCHEME_E_LOW_PRI)) # r1 = 240
    emit_bl_abs(OS_CHG_PRI_ADDR)                     # err = chg_pri(tid, 240)
    emit(enc_dp_imm(OP_CMP, 0, 0, 0, s=1))
    emit(enc_str_imm(4, 13, 40, cond=0x0))           # streq r4, [sp+40] (saved_tid = tid)

    label("pri_init_done")
    emit_ldr_lit(9, SCHEME_E_LUT_ADDR)               # r9 = LUT_BASE (preserved across all OS calls!)

    def emit_eval_pixel(tag: str, luma_only: bool = False):
        """
        Inline 18x18x18 tetrahedral LUT evaluation with shift-add indexing.
        Input : r0=R, r1=G, r2=B (0..255), r9=LUT_BASE
        Output: if luma_only: r0=Y' (0..255)
                else:         r0=Y', r1=Cb', r2=Cr' (0..255)
        Clobbers: r0..r7, ip, lr  (Preserves: r8, r9, r10, r11, sp)
        """
        # s = x + (x >> 7) in [0..256]
        emit(enc_dp_reg(OP_ADD, 0, 0, 0, shift_type=1, shift_imm=7))  # add r0, r0, r0, lsr #7
        emit(enc_dp_reg(OP_ADD, 1, 1, 1, shift_type=1, shift_imm=7))  # add r1, r1, r1, lsr #7
        emit(enc_dp_reg(OP_ADD, 2, 2, 2, shift_type=1, shift_imm=7))  # add r2, r2, r2, lsr #7

        # Grid indices (0..16)
        emit(enc_dp_reg(OP_MOV, 3, 0, 0, shift_type=1, shift_imm=4))  # r3 = r0_idx
        emit(enc_dp_reg(OP_MOV, 4, 0, 1, shift_type=1, shift_imm=4))  # r4 = g0_idx
        emit(enc_dp_reg(OP_MOV, 5, 0, 2, shift_type=1, shift_imm=4))  # r5 = b0_idx

        # Fractions (0..15)
        emit(enc_dp_imm(OP_AND, 0, 0, 15))                            # r0 = fr
        emit(enc_dp_imm(OP_AND, 1, 1, 15))                            # r1 = fg
        emit(enc_dp_imm(OP_AND, 2, 2, 15))                            # r2 = fb

        # Shift-add base address: ip = LUT_BASE + b0*4 + g0*72 + r0*1296
        # (72 = 64 + 8; 1296 = 1024 + 256 + 16 -> zero movw, zero mul stalls!)
        emit(enc_dp_reg(OP_ADD, 12, 9, 5, shift_type=0, shift_imm=2))   # ip = r9 + b0*4
        emit(enc_dp_reg(OP_ADD, 12, 12, 4, shift_type=0, shift_imm=6))  # + g0*64
        emit(enc_dp_reg(OP_ADD, 12, 12, 4, shift_type=0, shift_imm=3))  # + g0*8
        emit(enc_dp_reg(OP_ADD, 12, 12, 3, shift_type=0, shift_imm=10)) # + r0*1024
        emit(enc_dp_reg(OP_ADD, 12, 12, 3, shift_type=0, shift_imm=8))  # + r0*256
        emit(enc_dp_reg(OP_ADD, 12, 12, 3, shift_type=0, shift_imm=4))  # + r0*16

        # Load shared corners c000 (r4) and c111 (r7)
        emit(enc_ldr_imm(4, 12, 0))                                   # r4 = c000
        emit(enc_ldr_imm(7, 12, 1372))                                # r7 = c111

        # 6-way tetrahedral selector -> r5=c1, r6=c2, r0=w0, r1=w1, r2=w2, r3=w3
        emit(enc_dp_reg(OP_CMP, 0, 0, 1, s=1))                        # cmp fr, fg
        emit_b_lbl(f"{tag}_fg_gt_fr", cond=0xB)                       # blt (fr < fg)

        # Branch A: fr >= fg
        emit(enc_dp_reg(OP_CMP, 0, 1, 2, s=1))                        # cmp fg, fb
        emit_b_lbl(f"{tag}_a_fb_gt_fg", cond=0xB)                     # blt (fg < fb)
        # Case 1: fr >= fg >= fb
        emit(enc_ldr_imm(5, 12, 1296))                                # c100
        emit(enc_ldr_imm(6, 12, 1368))                                # c110
        emit(enc_dp_reg(OP_MOV, 3, 0, 2))                             # w3 = fb
        emit(enc_dp_reg(OP_SUB, 2, 1, 2))                             # w2 = fg - fb
        emit(enc_dp_reg(OP_SUB, 1, 0, 1))                             # w1 = fr - fg
        emit(enc_dp_imm(OP_RSB, 0, 0, 16))                            # w0 = 16 - fr
        emit_b_lbl(f"{tag}_interp")

        label(f"{tag}_a_fb_gt_fg")
        emit(enc_dp_reg(OP_CMP, 0, 0, 2, s=1))                        # cmp fr, fb
        emit_b_lbl(f"{tag}_c3", cond=0xB)                             # blt (fb > fr)
        # Case 2: fr >= fb > fg
        emit(enc_ldr_imm(5, 12, 1296))                                # c100
        emit(enc_ldr_imm(6, 12, 1300))                                # c101
        emit(enc_dp_reg(OP_MOV, 3, 0, 1))                             # w3 = fg
        emit(enc_dp_reg(OP_SUB, 1, 0, 2))                             # w1 = fr - fb
        emit(enc_dp_reg(OP_SUB, 2, 2, 3))                             # w2 = fb - fg
        emit(enc_dp_imm(OP_RSB, 0, 0, 16))                            # w0 = 16 - fr
        emit_b_lbl(f"{tag}_interp")

        label(f"{tag}_c3")
        # Case 3: fb > fr >= fg
        emit(enc_ldr_imm(5, 12, 4))                                   # c001
        emit(enc_ldr_imm(6, 12, 1300))                                # c101
        emit(enc_dp_reg(OP_MOV, 3, 0, 1))                             # w3 = fg
        emit(enc_dp_reg(OP_SUB, 12, 0, 1))                            # ip = fr - fg
        emit(enc_dp_reg(OP_SUB, 1, 2, 0))                             # w1 = fb - fr
        emit(enc_dp_imm(OP_RSB, 0, 2, 16))                            # w0 = 16 - fb
        emit(enc_dp_reg(OP_MOV, 2, 0, 12))                            # w2 = fr - fg
        emit_b_lbl(f"{tag}_interp")

        label(f"{tag}_fg_gt_fr")
        # Branch B: fg > fr
        emit(enc_dp_reg(OP_CMP, 0, 0, 2, s=1))                        # cmp fr, fb
        emit_b_lbl(f"{tag}_b_fb_gt_fr", cond=0xB)                     # blt (fb > fr)
        # Case 4: fg > fr >= fb
        emit(enc_ldr_imm(5, 12, 72))                                  # c010
        emit(enc_ldr_imm(6, 12, 1368))                                # c110
        emit(enc_dp_reg(OP_MOV, 3, 0, 2))                             # w3 = fb
        emit(enc_dp_reg(OP_SUB, 2, 0, 2))                             # w2 = fr - fb
        emit(enc_dp_reg(OP_SUB, 12, 1, 0))                            # ip = fg - fr
        emit(enc_dp_imm(OP_RSB, 0, 1, 16))                            # w0 = 16 - fg
        emit(enc_dp_reg(OP_MOV, 1, 0, 12))                            # w1 = fg - fr
        emit_b_lbl(f"{tag}_interp")

        label(f"{tag}_b_fb_gt_fr")
        emit(enc_dp_reg(OP_CMP, 0, 1, 2, s=1))                        # cmp fg, fb
        emit_b_lbl(f"{tag}_c6", cond=0xB)                             # blt (fb > fg)
        # Case 5: fg >= fb > fr
        emit(enc_ldr_imm(5, 12, 72))                                  # c010
        emit(enc_ldr_imm(6, 12, 76))                                  # c011
        emit(enc_dp_reg(OP_MOV, 3, 0, 0))                             # w3 = fr
        emit(enc_dp_imm(OP_RSB, 0, 1, 16))                            # w0 = 16 - fg
        emit(enc_dp_reg(OP_SUB, 1, 1, 2))                             # w1 = fg - fb
        emit(enc_dp_reg(OP_SUB, 2, 2, 3))                             # w2 = fb - fr
        emit_b_lbl(f"{tag}_interp")

        label(f"{tag}_c6")
        # Case 6: fb > fg > fr
        emit(enc_ldr_imm(5, 12, 4))                                   # c001
        emit(enc_ldr_imm(6, 12, 76))                                  # c011
        emit(enc_dp_reg(OP_MOV, 3, 0, 0))                             # w3 = fr
        emit(enc_dp_imm(OP_RSB, 0, 2, 16))                            # w0 = 16 - fb
        emit(enc_dp_reg(OP_SUB, 12, 2, 1))                            # ip = fb - fg
        emit(enc_dp_reg(OP_SUB, 2, 1, 3))                             # w2 = fg - fr
        emit(enc_dp_reg(OP_MOV, 1, 0, 12))                            # w1 = fb - fg

        label(f"{tag}_interp")
        if luma_only:
            # Scalar Y' only (co-sited 4:2:2 Pixel 1 -> saves ~26 insns/pair!)
            emit(enc_dp_imm(OP_AND, 14, 4, 0xFF))
            emit(enc_mul(12, 14, 0))
            emit(enc_dp_imm(OP_AND, 14, 5, 0xFF))
            emit(enc_mla(12, 14, 1, 12))
            emit(enc_dp_imm(OP_AND, 14, 6, 0xFF))
            emit(enc_mla(12, 14, 2, 12))
            emit(enc_dp_imm(OP_AND, 14, 7, 0xFF))
            emit(enc_mla(12, 14, 3, 12))
            emit(enc_dp_imm(OP_ADD, 12, 12, 8))
            emit(enc_dp_reg(OP_MOV, 0, 0, 12, shift_type=1, shift_imm=4))  # r0 = Y1'
        else:
            # SWAR (Cr<<16 | Y) in ip: bic lr, c_i, #0xFF00 (rot=12 -> 0xFF00)
            emit(enc_dp_imm(OP_BIC, 14, 4, 0xFF, rot=12))                 # bic lr, r4, #0xFF00
            emit(enc_mul(12, 14, 0))                                      # mul ip, lr, w0
            emit(enc_dp_imm(OP_BIC, 14, 5, 0xFF, rot=12))
            emit(enc_mla(12, 14, 1, 12))                                  # mla ip, lr, w1, ip
            emit(enc_dp_imm(OP_BIC, 14, 6, 0xFF, rot=12))
            emit(enc_mla(12, 14, 2, 12))                                  # mla ip, lr, w2, ip
            emit(enc_dp_imm(OP_BIC, 14, 7, 0xFF, rot=12))
            emit(enc_mla(12, 14, 3, 12))                                  # mla ip, lr, w3, ip
            emit(enc_dp_imm(OP_ADD, 12, 12, 8))                           # + 0x00000008
            emit(enc_dp_imm(OP_ADD, 12, 12, 8, rot=8))                    # + 0x00080000 (8 ror 16)

            # Scalar Cb in r4
            emit(enc_ubfx(14, 4, 8, 8))
            emit(enc_mul(4, 14, 0))
            emit(enc_ubfx(14, 5, 8, 8))
            emit(enc_mla(4, 14, 1, 4))
            emit(enc_ubfx(14, 6, 8, 8))
            emit(enc_mla(4, 14, 2, 4))
            emit(enc_ubfx(14, 7, 8, 8))
            emit(enc_mla(4, 14, 3, 4))
            emit(enc_dp_imm(OP_ADD, 4, 4, 8))

            # Final outputs: r0=Y', r1=Cb', r2=Cr'
            emit(enc_ubfx(0, 12, 4, 8))                                   # Y'  = (ip >> 4) & 0xFF
            emit(enc_dp_reg(OP_MOV, 1, 0, 4, shift_type=1, shift_imm=4))  # Cb' = r4 >> 4
            emit(enc_dp_reg(OP_MOV, 2, 0, 12, shift_type=1, shift_imm=20))# Cr' = ip >> 20

    # --- Outer row loop ---
    label("row_loop")
    emit(enc_ldr_imm(0, 13, 0))                      # r0 = row_ptr
    emit(enc_ldr_imm(1, 13, 8))                      # r1 = width_aligned
    emit(enc_str_imm(0, 13, 32))                     # [sp+32] = cur_dram_ptr
    emit(enc_str_imm(1, 13, 36))                     # [sp+36] = rem_bytes

    # --- 256-byte L1-cached chunk loop ---
    label("chunk_loop")
    emit(enc_ldr_imm(1, 13, 36))                     # r1 = rem_bytes
    emit(enc_dp_imm(OP_CMP, 0, 1, 0, s=1))
    emit_b_lbl("row_next", cond=0x0)                 # beq row_next
    emit(enc_ldr_imm(0, 13, 32))                     # r0 = cur_dram_ptr
    emit_ldr_lit(11, SCHEME_E_CHUNK_ADDR)            # r11 = CHUNK_BUF (0x000F7E00)
    emit(enc_dp_imm(OP_CMP, 0, 1, 1, rot=12, s=1))   # cmp rem_bytes, #256 (1 << 8)
    emit_b_lbl("chunk_tail_read", cond=0x3)          # blo chunk_tail_read

    # Burst Read 256 bytes: DRAM (r0) -> L1 CHUNK_BUF (r1) via 8 x 32B LDMIA/STMIA {r2-r8, ip}
    emit(0xF5D0F100)                                 # pld [r0, #256]
    emit(enc_dp_reg(OP_MOV, 1, 0, 11))               # r1 = CHUNK_BUF
    emit(enc_dp_imm(OP_MOV, 10, 0, 4))               # r10 = 4 iterations x 64B = 256B
    label("burst_rd_loop")
    emit(0xE8B011FC)                                 # ldmia r0!, {r2-r8, ip} (32B AXI burst)
    emit(0xE8A111FC)                                 # stmia r1!, {r2-r8, ip}
    emit(0xE8B011FC)                                 # ldmia r0!, {r2-r8, ip} (32B AXI burst)
    emit(0xE8A111FC)                                 # stmia r1!, {r2-r8, ip}
    emit(enc_dp_imm(OP_SUB, 10, 10, 1, s=1))
    emit_b_lbl("burst_rd_loop", cond=0x1)
    emit(enc_dp_reg(OP_MOV, 10, 0, 1))               # r10 = CHUNK_BUF + 256 (row_end)
    emit_b_lbl("pix_loop")

    # Tail Read (< 256 bytes, multiple of 4): DRAM (r0) -> L1 CHUNK_BUF (r11)
    label("chunk_tail_read")
    emit(enc_dp_reg(OP_ADD, 10, 11, 1))              # r10 = CHUNK_BUF + rem_bytes
    emit(enc_dp_reg(OP_MOV, 2, 0, 11))               # r2 = dst
    label("tail_rd_loop")
    emit(0xE4903004)                                 # ldr r3, [r0], #4
    emit(0xE4823004)                                 # str r3, [r2], #4
    emit(enc_dp_reg(OP_CMP, 0, 2, 10, s=1))
    emit_b_lbl("tail_rd_loop", cond=0x3)             # blo tail_rd_loop

    # --- Inner pixel-pair loop (100% L1 D-cache resident: r11=CHUNK_BUF .. r10=end) ---
    label("pix_loop")
    emit(enc_ldr_imm(8, 11, 0))                      # r8 = [Y0, Y1, Cb, Cr] (L1 hit!)

    # Shared chroma deltas: cb = Cb - 128, cr = Cr - 128
    emit(enc_ubfx(0, 8, 16, 8))                      # r0 = Cb
    emit(enc_dp_imm(OP_SUB, 0, 0, 128))              # r0 = cb
    emit(enc_dp_reg(OP_MOV, 1, 0, 8, shift_type=1, shift_imm=24)) # r1 = Cr
    emit(enc_dp_imm(OP_SUB, 1, 1, 128))              # r1 = cr

    emit(enc_movw(2, 359))
    emit(enc_mul(3, 1, 2))                           # 359*cr
    emit(enc_dp_imm(OP_ADD, 3, 3, 128))
    emit(enc_dp_reg(OP_MOV, 3, 0, 3, shift_type=2, shift_imm=8))  # r3 = dR

    emit(enc_movw(2, 454))
    emit(enc_mul(5, 0, 2))                           # 454*cb
    emit(enc_dp_imm(OP_ADD, 5, 5, 128))
    emit(enc_dp_reg(OP_MOV, 5, 0, 5, shift_type=2, shift_imm=8))  # r5 = dB

    emit(enc_movw(2, 88))
    emit(enc_mul(4, 0, 2))                           # 88*cb
    emit(enc_movw(2, 183))
    emit(enc_mla(4, 1, 2, 4))                        # 88*cb + 183*cr
    emit(enc_dp_imm(OP_RSB, 4, 4, 128))              # 128 - (88*cb + 183*cr)
    emit(enc_dp_reg(OP_MOV, 4, 0, 4, shift_type=2, shift_imm=8))  # r4 = dG

    # Save dR, dG, dB to [sp+16..24] for Pixel 1
    emit(enc_str_imm(3, 13, 16))
    emit(enc_str_imm(4, 13, 20))
    emit(enc_str_imm(5, 13, 24))

    # Pixel 0: Y0 -> clamped (R, G, B) in (r0, r1, r2)
    emit(enc_dp_imm(OP_AND, 6, 8, 0xFF))             # r6 = Y0
    emit(enc_dp_reg(OP_ADD, 0, 6, 3))
    emit(enc_usat8(0, 0))                            # R0
    emit(enc_dp_reg(OP_ADD, 1, 6, 4))
    emit(enc_usat8(1, 1))                            # G0
    emit(enc_dp_reg(OP_ADD, 2, 6, 5))
    emit(enc_usat8(2, 2))                            # B0

    emit_eval_pixel("p0", luma_only=False)
    # Now r0=Y0', r1=Cb0', r2=Cr0'

    # Pack shared Y0' | (Cb0' << 16) | (Cr0' << 24) in r0
    emit(enc_dp_reg(OP_ORR, 0, 0, 1, shift_type=0, shift_imm=16))
    emit(enc_dp_reg(OP_ORR, 0, 0, 2, shift_type=0, shift_imm=24))

    # Fast-path check: if Y1 == Y0, skip Pixel 1 completely!
    emit(enc_dp_imm(OP_AND, 6, 8, 0xFF))             # r6 = Y0
    emit(enc_ubfx(7, 8, 8, 8))                       # r7 = Y1
    emit(enc_dp_reg(OP_CMP, 0, 6, 7, s=1))
    emit_b_lbl("pix_diff", cond=0x1)                 # bne pix_diff

    # Same luma fast-path: insert Y0' into byte 1 (r0 already has Y0'|Cb0'<<16|Cr0'<<24)
    emit(enc_dp_imm(OP_AND, 1, 0, 0xFF))
    emit(enc_dp_reg(OP_ORR, 0, 0, 1, shift_type=0, shift_imm=8))
    emit_b_lbl("pix_store")

    label("pix_diff")
    # Save packed (Y0' | Cb0'<<16 | Cr0'<<24) to [sp+28]
    emit(enc_str_imm(0, 13, 28))

    # Reload dR, dG, dB and compute Pixel 1 clamped (R1, G1, B1) (r7 already = Y1!)
    emit(enc_ldr_imm(3, 13, 16))
    emit(enc_ldr_imm(4, 13, 20))
    emit(enc_ldr_imm(5, 13, 24))
    emit(enc_dp_reg(OP_ADD, 0, 7, 3))
    emit(enc_usat8(0, 0))                            # R1
    emit(enc_dp_reg(OP_ADD, 1, 7, 4))
    emit(enc_usat8(1, 1))                            # G1
    emit(enc_dp_reg(OP_ADD, 2, 7, 5))
    emit(enc_usat8(2, 2))                            # B1

    emit_eval_pixel("p1", luma_only=True)
    # Now r0 = Y1'; pack into [sp+28] in 2 instructions!
    emit(enc_ldr_imm(3, 13, 28))                     # r3 = Y0' | Cb0'<<16 | Cr0'<<24
    emit(enc_dp_reg(OP_ORR, 0, 3, 0, shift_type=0, shift_imm=8))  # Y0' | (Y1'<<8) | (Cb0'<<16) | (Cr0'<<24)

    label("pix_store")
    emit(0xE48B0004)                                 # str r0, [r11], #4 (L1 hit!)
    emit(enc_dp_reg(OP_CMP, 0, 11, 10, s=1))         # cmp r11, chunk_end
    emit_b_lbl("pix_loop", cond=0x3)                 # blo pix_loop

    # --- Write graded L1 chunk back to DRAM ---
    emit(enc_ldr_imm(1, 13, 32))                     # r1 = cur_dram_ptr
    emit_ldr_lit(0, SCHEME_E_CHUNK_ADDR)             # r0 = CHUNK_BUF
    emit(enc_ldr_imm(11, 13, 36))                    # r11 = rem_bytes
    emit(enc_dp_imm(OP_CMP, 0, 11, 1, rot=12, s=1))  # cmp rem_bytes, #256
    emit_b_lbl("chunk_tail_write", cond=0x3)         # blo chunk_tail_write

    # Burst Write 256 bytes: L1 CHUNK_BUF (r0) -> DRAM (r1) via 8 x 32B LDMIA/STMIA
    emit(enc_dp_imm(OP_MOV, 10, 0, 4))
    label("burst_wr_loop")
    emit(0xE8B011FC)                                 # ldmia r0!, {r2-r8, ip}
    emit(0xE8A111FC)                                 # stmia r1!, {r2-r8, ip} (32B AXI burst)
    emit(0xE8B011FC)                                 # ldmia r0!, {r2-r8, ip}
    emit(0xE8A111FC)                                 # stmia r1!, {r2-r8, ip} (32B AXI burst)
    emit(enc_dp_imm(OP_SUB, 10, 10, 1, s=1))
    emit_b_lbl("burst_wr_loop", cond=0x1)
    emit(enc_str_imm(1, 13, 32))                     # cur_dram_ptr += 256
    emit(enc_dp_imm(OP_SUB, 11, 11, 1, rot=12))      # rem_bytes -= 256
    emit(enc_str_imm(11, 13, 36))
    emit_b_lbl("chunk_loop")

    # Tail Write (< 256 bytes, multiple of 4): L1 CHUNK_BUF (r0) -> DRAM (r1)
    label("chunk_tail_write")
    emit(enc_dp_reg(OP_ADD, 10, 0, 11))              # r10 = CHUNK_BUF + rem_bytes
    label("tail_wr_loop")
    emit(0xE4903004)                                 # ldr r3, [r0], #4
    emit(0xE4813004)                                 # str r3, [r1], #4
    emit(enc_dp_reg(OP_CMP, 0, 0, 10, s=1))
    emit_b_lbl("tail_wr_loop", cond=0x3)             # blo tail_wr_loop

    # --- Advance row_ptr += stride, decrement rows_left, periodic 1-tick gentle yield ---
    label("row_next")
    emit(enc_ldr_imm(0, 13, 0))
    emit(enc_ldr_imm(1, 13, 4))
    emit(enc_dp_reg(OP_ADD, 0, 0, 1))
    emit(enc_str_imm(0, 13, 0))
    emit(enc_ldr_imm(3, 13, 12))
    emit(enc_dp_imm(OP_SUB, 3, 3, 1, s=1))           # subs r3, r3, #1
    emit(enc_str_imm(3, 13, 12))
    emit_b_lbl("grade_finish", cond=0x0)             # beq grade_finish

    # Gentle yield every 64 rows on large images ([sp+44] != 0)
    emit(enc_ldr_imm(1, 13, 44))                     # r1 = saved_pri (0 on small images)
    emit(enc_dp_imm(OP_CMP, 0, 1, 0, s=1))
    emit_b_lbl("row_loop", cond=0x0)                 # beq row_loop (small image)
    emit(enc_dp_imm(OP_AND, 2, 3, 0x3F, s=1))        # ands r2, rows_left, #63
    emit_b_lbl("row_loop", cond=0x1)                 # bne row_loop
    emit(enc_dp_imm(OP_MOV, 0, 0, 1))                # r0 = 1 tick (~1ms)
    emit_bl_abs(OS_SLEEP_ADDR)                       # tx_thread_sleep(1)
    emit_b_lbl("row_loop")

    # --- Restore original ThreadX priority before returning ---
    label("grade_finish")
    emit(enc_ldr_imm(0, 13, 40))                     # r0 = saved_tid
    emit(enc_dp_imm(OP_CMP, 0, 0, 0, s=1))
    emit_b_lbl("grade_pop", cond=0x0)                # beq grade_pop
    emit(enc_ldr_imm(1, 13, 44))                     # r1 = saved_pri
    emit_bl_abs(OS_CHG_PRI_ADDR)                     # chg_pri(tid, orig_pri)

    label("grade_pop")
    emit(enc_dp_imm(OP_ADD, 13, 13, 48))             # add sp, sp, #48
    emit(0xE8BD9FF0)                                 # pop {r4-r11, ip, pc}

    # --- Literal Pool ---
    pool_map = {}
    for idx, rd, val in lit_refs:
        if val not in pool_map:
            pool_map[val] = pc()
            emit(val)
        lit_pc = base_addr + idx * 4
        delta = pool_map[val] - (lit_pc + 8)
        assert 0 <= delta < 4096, f"Literal pool delta {delta} out of range"
        words[idx] = 0xE59F0000 | (rd << 12) | delta

    for idx, name, cond, is_bl in branches:
        src_pc = base_addr + idx * 4
        tgt = labels[name]
        words[idx] = (encode_bl(src_pc, tgt) & 0x0FFFFFFF) | (cond << 28) if is_bl else encode_b(src_pc, tgt, cond=cond)

    code_bytes = struct.pack(f"<{len(words)}I", *words)
    assert base_addr + len(code_bytes) <= SCHEME_E_CODE_LIMIT, (
        f"Scheme E code too big: {len(code_bytes)} B"
    )
    return code_bytes, labels


# ---------------------------------------------------------------------------
# Patch existing v2.1.0 find_custom_filter to bypass when STATE.in_still_isp != 0
# ---------------------------------------------------------------------------
def patch_v2_engine_for_scheme_e(engine_bytes: bytes, engine_base: int, labels: dict) -> bytes:
    """
    Redirect find_custom_filter (0x00104E00) via a 1-instruction jump to a tiny
    trampoline placed right at the end of engine_bytes (we have ~100 B spare before 0x00105400!):
      if (*(u8*)(SCHEME_E_STATE_ADDR + 1) != 0) return 0;
      <displaced cmp r0, #0>
      b find_custom_filter + 4
    Notice GetString calls find_by_fsim directly, so UI renaming stays 100% intact!
    """
    buf = bytearray(engine_bytes)
    fcf_addr = labels["find_custom_filter"]
    fcf_off = fcf_addr - engine_base
    orig_w0 = struct.unpack_from("<I", buf, fcf_off)[0]
    assert orig_w0 == 0xE3500000, f"Unexpected find_custom_filter[0]: 0x{orig_w0:08x}"

    tramp_addr = engine_base + len(buf)
    tramp = [
        enc_movw(3, SCHEME_E_STATE_ADDR & 0xFFFF),       # movw r3, #0x0000
        enc_movt(3, (SCHEME_E_STATE_ADDR >> 16) & 0xFFFF), # movt r3, #0x000F
        enc_ldrb_imm(3, 3, 1),                           # ldrb r3, [r3, #1] (in_still_isp)
        enc_dp_imm(OP_CMP, 0, 3, 0, s=1),                # cmp r3, #0
        enc_dp_imm(OP_MOV, 0, 0, 0, cond=0x1),           # movne r0, #0
        0x112FFF1E,                                      # bxne lr
        orig_w0,                                         # cmp r0, #0
        encode_b(tramp_addr + 7 * 4, fcf_addr + 4),      # b find_custom_filter + 4
    ]
    buf.extend(struct.pack(f"<{len(tramp)}I", *tramp))
    struct.pack_into("<I", buf, fcf_off, encode_b(fcf_addr, tramp_addr))
    # Redirect FILTER_TABLE_ADDR literal inside v2 engine -> SCHEME_E_TABLE_ADDR (0x000E4000)
    old_lit = struct.pack("<I", v2.FILTER_TABLE_ADDR)
    new_lit = struct.pack("<I", SCHEME_E_TABLE_ADDR)
    cnt = buf.count(old_lit)
    assert cnt == 1, f"Expected 1 literal of 0x{v2.FILTER_TABLE_ADDR:08x} in v2 engine, found {cnt}"
    pos = buf.index(old_lit)
    buf[pos : pos + 4] = new_lit

    assert engine_base + len(buf) <= v2.FILTER_TABLE_ADDR, (
        f"Patched v2 engine overflows FILTER_TABLE_ADDR: 0x{engine_base + len(buf):08x}"
    )
    return bytes(buf)


# ---------------------------------------------------------------------------
# Strict Bit-Exact ARMv7-A Emulator to Self-Test Assembled grade_ycbcr_buffer!
# ---------------------------------------------------------------------------
def self_test_arm32_lut_engine(code_bytes: bytes, base_addr: int, labels: dict, lut18_bytes: bytes):
    """Execute the ACTUAL assembled ARM32 machine code bytes on test YCbCr buffers
    and assert 100.00% bit-for-bit equality with Python reference math!"""
    mem = bytearray(0x100000)  # 1 MB sandbox covering 0x000F0000..0x000FFFFF
    # Map code at 0x000F8000, LUT at 0x000F0100, test YCbCr at 0x000FA000, stack at 0x000FFC00
    mem[base_addr : base_addr + len(code_bytes)] = code_bytes
    mem[SCHEME_E_LUT_ADDR : SCHEME_E_LUT_ADDR + len(lut18_bytes)] = lut18_bytes

    # Build 80x4 test packed 4:2:2 YCbCr buffer:
    #   w_bytes = 320 = 256B AXI burst chunk + 64B tail chunk (tests BOTH paths!)
    #   stride  = 328 > w_bytes (tests stride padding preservation!)
    rng = np.random.default_rng(12345)
    w_pairs, h = 80, 4
    w_bytes, stride = w_pairs * 4, w_pairs * 4 + 8
    y0 = rng.integers(0, 256, size=(h, w_pairs), dtype=np.uint8)
    y1 = rng.integers(0, 256, size=(h, w_pairs), dtype=np.uint8)
    # Inject identical pairs (tests fast path!) and extreme corners
    y1[0, :16] = y0[0, :16]
    cb = rng.integers(0, 256, size=(h, w_pairs), dtype=np.uint8)
    cr = rng.integers(0, 256, size=(h, w_pairs), dtype=np.uint8)
    # Extreme corners in row 0
    for j, (yy0, yy1, cbb, crr) in enumerate([
        (0, 0, 128, 128), (255, 255, 128, 128), (255, 0, 0, 255), (0, 255, 255, 0),
        (128, 129, 64, 192), (127, 128, 192, 64), (200, 50, 10, 240), (50, 200, 240, 10),
    ]):
        y0[0, j], y1[0, j], cb[0, j], cr[0, j] = yy0, yy1, cbb, crr

    buf_addr = 0x000FA000
    # Fill stride padding with 0xA5 sentinel to verify ZERO out-of-bounds writes!
    mem[buf_addr : buf_addr + stride * h] = b"\xA5" * (stride * h)
    for row in range(h):
        for col in range(w_pairs):
            p = buf_addr + row * stride + col * 4
            mem[p + 0] = int(y0[row, col])
            mem[p + 1] = int(y1[row, col])
            mem[p + 2] = int(cb[row, col])
            mem[p + 3] = int(cr[row, col])

    # Run ARM32 interpreter on grade_ycbcr_buffer(buf_addr, stride, w_bytes, h)
    def run_emu(buf_a, stride_a, w_bytes_a, h_a, max_steps=400000):
        regs = [0] * 16
        regs[0] = buf_a
        regs[1] = stride_a
        regs[2] = w_bytes_a
        regs[3] = h_a
        regs[13] = 0x000FFC00
        regs[14] = 0xDEADBEEF
        regs[15] = labels["grade_ycbcr_buffer"]
        N = Z = C = V = 0
        os_log = {"get_tid": 0, "get_pri": 0, "chg_pri": [], "sleep": []}

        def s32(x):
            x &= 0xFFFFFFFF
            return x - 0x100000000 if x & 0x80000000 else x

        def cond_ok(c):
            if c == 0xE: return True
            if c == 0x0: return Z == 1
            if c == 0x1: return Z == 0
            if c == 0x2: return C == 1
            if c == 0x3: return C == 0
            if c == 0x8: return C == 1 and Z == 0
            if c == 0x9: return C == 0 or Z == 1
            if c == 0xA: return N == V
            if c == 0xB: return N != V
            raise RuntimeError(f"Unsupported cond {c}")

        def ror32(v, s):
            s &= 31
            return ((v >> s) | ((v << (32 - s)) & 0xFFFFFFFF)) & 0xFFFFFFFF

        steps = 0
        while regs[15] != 0xDEADBEEF:
            pc_val = regs[15]
            # Intercept raw ThreadX/uITRON kernel API calls cleanly!
            if pc_val == OS_GET_TID_ADDR:
                os_log["get_tid"] += 1
                regs[0] = 42  # simulated task ID
                regs[1] = regs[2] = regs[3] = regs[12] = 0xCAFEBABE  # clobber caller-saved!
                regs[15] = regs[14]
                continue
            if pc_val == OS_GET_PRI_ADDR:
                os_log["get_pri"] += 1
                assert regs[0] == 42, f"Unexpected tid in get_pri: {regs[0]}"
                struct.pack_into("<I", mem, regs[1], 7)  # simulated original priority 7
                regs[0] = 0  # E_OK
                regs[1] = regs[2] = regs[3] = regs[12] = 0xCAFEBABE
                regs[15] = regs[14]
                continue
            if pc_val == OS_CHG_PRI_ADDR:
                os_log["chg_pri"].append((regs[0], regs[1]))
                regs[0] = 0  # E_OK
                regs[1] = regs[2] = regs[3] = regs[12] = 0xCAFEBABE
                regs[15] = regs[14]
                continue
            if pc_val == OS_SLEEP_ADDR:
                os_log["sleep"].append(regs[0])
                regs[0] = 0
                regs[1] = regs[2] = regs[3] = regs[12] = 0xCAFEBABE
                regs[15] = regs[14]
                continue

            steps += 1
            assert steps < max_steps, "Emulator loop timeout!"
            w = struct.unpack_from("<I", mem, pc_val)[0]
            regs[15] = pc_val + 4
            cond = (w >> 28) & 0xF
            if cond == 0xF:
                assert (w & 0xFF70F000) == 0xF550F000, f"Unknown F-cond insn 0x{w:08x}"
                continue
            if not cond_ok(cond):
                continue

            # Branch B / BL
            if (w & 0x0E000000) == 0x0A000000:
                imm24 = w & 0xFFFFFF
                if imm24 & 0x800000: imm24 -= 0x1000000
                if w & 0x01000000: regs[14] = pc_val + 4
                regs[15] = (pc_val + 8 + (imm24 << 2)) & 0xFFFFFFFF
                continue
            # PUSH / POP / LDMIA / STMIA
            if (w & 0x0E000000) == 0x08000000:
                rn = (w >> 16) & 0xF
                mask = w & 0xFFFF
                load = (w >> 20) & 1
                wb = (w >> 21) & 1
                up = (w >> 23) & 1
                pre = (w >> 24) & 1
                cnt = bin(mask).count("1")
                addr = regs[rn] if up else regs[rn] - cnt * 4
                if up and pre: addr += 4
                if not up and not pre: addr += 4
                cur = addr
                for r in range(16):
                    if (mask >> r) & 1:
                        if load:
                            regs[r] = struct.unpack_from("<I", mem, cur)[0]
                        else:
                            struct.pack_into("<I", mem, cur, regs[r] & 0xFFFFFFFF)
                        cur += 4
                if wb:
                    regs[rn] = (regs[rn] + cnt * 4) if up else (regs[rn] - cnt * 4)
                continue
            # MOVW / MOVT
            if (w & 0x0FF00000) == 0x03000000:
                rd = (w >> 12) & 0xF
                regs[rd] = ((w >> 4) & 0xF000) | (w & 0xFFF)
                continue
            if (w & 0x0FF00000) == 0x03400000:
                rd = (w >> 12) & 0xF
                imm = ((w >> 4) & 0xF000) | (w & 0xFFF)
                regs[rd] = (regs[rd] & 0xFFFF) | (imm << 16)
                continue
            # USAT #8
            if (w & 0x0FFF0FF0) == 0x06E80010:
                rd = (w >> 12) & 0xF
                rn = w & 0xF
                v = s32(regs[rn])
                regs[rd] = 0 if v < 0 else (255 if v > 255 else v)
                continue
            # UBFX
            if (w & 0x0FE00070) == 0x07E00050:
                rd = (w >> 12) & 0xF
                rn = w & 0xF
                lsb = (w >> 7) & 31
                width = ((w >> 16) & 31) + 1
                regs[rd] = (regs[rn] >> lsb) & ((1 << width) - 1)
                continue
            # MUL / MLA
            if (w & 0x0FC000F0) == 0x00000090:
                op = (w >> 21) & 1
                rd = (w >> 16) & 0xF
                ra = (w >> 12) & 0xF
                rm = (w >> 8) & 0xF
                rn = w & 0xF
                res = (regs[rn] * regs[rm] + (regs[ra] if op else 0)) & 0xFFFFFFFF
                regs[rd] = res
                continue
            # LDR / STR immediate (pre & post)
            if (w & 0x0C000000) == 0x04000000:
                pre = (w >> 24) & 1
                up = (w >> 23) & 1
                byte = (w >> 22) & 1
                wb = (w >> 21) & 1
                load = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                rd = (w >> 12) & 0xF
                imm = w & 0xFFF
                base = (pc_val + 8) if rn == 15 else regs[rn]
                off = imm if up else -imm
                addr = (base + off) if pre else base
                if load:
                    regs[rd] = mem[addr] if byte else struct.unpack_from("<I", mem, addr)[0]
                else:
                    if byte: mem[addr] = regs[rd] & 0xFF
                    else: struct.pack_into("<I", mem, addr, regs[rd] & 0xFFFFFFFF)
                if (not pre) or wb:
                    regs[rn] = (base + off) & 0xFFFFFFFF
                continue
            # Data processing
            if (w & 0x0C000000) == 0x00000000:
                is_imm = (w >> 25) & 1
                op = (w >> 21) & 0xF
                s_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                rd = (w >> 12) & 0xF
                if is_imm:
                    op2 = ror32(w & 0xFF, ((w >> 8) & 0xF) * 2)
                else:
                    rm = w & 0xF
                    sh_t = (w >> 5) & 3
                    sh_i = (w >> 7) & 31
                    v = regs[rm] & 0xFFFFFFFF
                    if sh_t == 0: op2 = (v << sh_i) & 0xFFFFFFFF
                    elif sh_t == 1: op2 = v >> (sh_i if sh_i else 32)
                    elif sh_t == 2: op2 = (s32(v) >> (sh_i if sh_i else 32)) & 0xFFFFFFFF
                    else: op2 = ror32(v, sh_i)
                a = regs[rn] & 0xFFFFFFFF
                if op == OP_AND: res = a & op2
                elif op == OP_ORR: res = a | op2
                elif op == OP_BIC: res = a & (~op2 & 0xFFFFFFFF)
                elif op == OP_MOV: res = op2
                elif op == OP_ADD:
                    full = a + op2
                    res = full & 0xFFFFFFFF
                    if s_bit:
                        C = 1 if full > 0xFFFFFFFF else 0
                        V = 1 if ((~(a ^ op2) & (a ^ res)) >> 31) else 0
                elif op in (OP_SUB, OP_CMP):
                    full = a - op2
                    res = full & 0xFFFFFFFF
                    if s_bit:
                        C = 1 if a >= op2 else 0
                        V = 1 if (((a ^ op2) & (a ^ res)) >> 31) else 0
                elif op == OP_RSB:
                    full = op2 - a
                    res = full & 0xFFFFFFFF
                    if s_bit:
                        C = 1 if op2 >= a else 0
                        V = 1 if (((op2 ^ a) & (op2 ^ res)) >> 31) else 0
                else:
                    raise RuntimeError(f"Unsupported DP op {op} at 0x{pc_val:08x}: 0x{w:08x}")
                if s_bit:
                    N = (res >> 31) & 1
                    Z = 1 if res == 0 else 0
                if op != OP_CMP:
                    regs[rd] = res
                continue
            raise RuntimeError(f"Unhandled ARM32 insn at 0x{pc_val:08x}: 0x{w:08x}")
        assert regs[13] == 0x000FFC00, f"SP unbalanced: 0x{regs[13]:08x}"
        return steps, os_log

    steps, os_log_small = run_emu(buf_addr, stride, w_bytes, h)
    assert os_log_small == {"get_tid": 0, "get_pri": 0, "chg_pri": [], "sleep": []}, f"Unexpected OS calls on small image: {os_log_small}"

    for row in range(h):
        pad_start = buf_addr + row * stride + w_bytes
        assert mem[pad_start : pad_start + 8] == b"\xA5" * 8, f"Stride padding clobbered on row {row}!"

    # Compare EVERY SINGLE BYTE against Python co-sited 4:2:2 reference!
    lut_u32 = np.frombuffer(lut18_bytes, dtype="<u4")

    def ref_eval(Y_v, Cb_v, Cr_v):
        cb_s = int(Cb_v) - 128
        cr_s = int(Cr_v) - 128
        dR = (359 * cr_s + 128) >> 8
        dG = (128 - 88 * cb_s - 183 * cr_s) >> 8
        dB = (454 * cb_s + 128) >> 8
        R = max(0, min(255, int(Y_v) + dR))
        G = max(0, min(255, int(Y_v) + dG))
        B = max(0, min(255, int(Y_v) + dB))
        sR = R + (R >> 7); r0, fr = sR >> 4, sR & 15
        sG = G + (G >> 7); g0, fg = sG >> 4, sG & 15
        sB = B + (B >> 7); b0, fb = sB >> 4, sB & 15
        base = r0 * 324 + g0 * 18 + b0
        c0, c3 = int(lut_u32[base]), int(lut_u32[base + 343])
        if fr >= fg:
            if fg >= fb:
                c1, c2 = int(lut_u32[base + 324]), int(lut_u32[base + 342])
                w0, w1, w2, w3 = 16 - fr, fr - fg, fg - fb, fb
            elif fr >= fb:
                c1, c2 = int(lut_u32[base + 324]), int(lut_u32[base + 325])
                w0, w1, w2, w3 = 16 - fr, fr - fb, fb - fg, fg
            else:
                c1, c2 = int(lut_u32[base + 1]), int(lut_u32[base + 325])
                w0, w1, w2, w3 = 16 - fb, fb - fr, fr - fg, fg
        else:
            if fr >= fb:
                c1, c2 = int(lut_u32[base + 18]), int(lut_u32[base + 342])
                w0, w1, w2, w3 = 16 - fg, fg - fr, fr - fb, fb
            elif fg >= fb:
                c1, c2 = int(lut_u32[base + 18]), int(lut_u32[base + 19])
                w0, w1, w2, w3 = 16 - fg, fg - fb, fb - fr, fr
            else:
                c1, c2 = int(lut_u32[base + 1]), int(lut_u32[base + 19])
                w0, w1, w2, w3 = 16 - fb, fb - fg, fg - fr, fr
        yc = ((c0 & 0xFF00FF) * w0 + (c1 & 0xFF00FF) * w1 + (c2 & 0xFF00FF) * w2 + (c3 & 0xFF00FF) * w3 + 0x00080008)
        cb_acc = (((c0 >> 8) & 0xFF) * w0 + ((c1 >> 8) & 0xFF) * w1 + ((c2 >> 8) & 0xFF) * w2 + ((c3 >> 8) & 0xFF) * w3 + 8)
        return (yc >> 4) & 0xFF, (cb_acc >> 4) & 0xFF, (yc >> 20) & 0xFF

    for row in range(h):
        for col in range(w_pairs):
            p = buf_addr + row * stride + col * 4
            got = (mem[p], mem[p + 1], mem[p + 2], mem[p + 3])
            Y0p, Cb0p, Cr0p = ref_eval(y0[row, col], cb[row, col], cr[row, col])
            if y1[row, col] == y0[row, col]:
                exp = (Y0p, Y0p, Cb0p, Cr0p)
            else:
                Y1p, _, _ = ref_eval(y1[row, col], cb[row, col], cr[row, col])
                exp = (Y0p, Y1p, Cb0p, Cr0p)
            assert got == exp, f"Mismatch at ({row},{col}): got={got}, exp={exp}"

    # Second pass: verify ThreadX priority drop + periodic yield + priority restore on height=1025!
    _, os_log_large = run_emu(buf_addr, 4, 4, 1025, max_steps=400000)
    assert os_log_large["get_tid"] == 1, os_log_large
    assert os_log_large["get_pri"] == 1, os_log_large
    assert os_log_large["chg_pri"] == [(42, SCHEME_E_LOW_PRI), (42, 7)], os_log_large
    assert os_log_large["sleep"] == [1] * (1024 // 64), os_log_large

    print(
        f"  [PASS] ARM32 emulator self-test: {w_pairs * h * 2} pixels ({steps:,} insns, "
        f"{steps/(w_pairs*h*2):.1f} insns/px) 100.00% bit-exact + OS pri/yield verified!"
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build X100F v2.12 Scheme E True 3D LUT PoC")
    ap.add_argument("dat", help="Path to official X100F v2.12 FPUPDATE.DAT")
    ap.add_argument("out_dir", help="Output directory for ffsys.bin, ffboot.bin, and LUTS/")
    ap.add_argument("--lut", action="append", default=[], help="Inject a custom .cube LUT: SLOT:FSIM:NAME:PATH")
    ap.add_argument("--lut-config", default=None, help="JSON config defining custom .cube LUTs")
    ap.add_argument("--lut-cache", default=None, help="Optional ISP fit cache JSON")
    ap.add_argument("--patch", default=str(XPAN_MOD_ROOT / "patches" / "x100f_v212_crop_v4.json"), help="Base crop patch JSON")
    ap.add_argument("--no-green-led", action="store_true", help="Disable early rear green LED startup indicator")
    ap.add_argument("--no-postview", action="store_true", help="Only grade full-res/thumb (skip Postview)")
    args = ap.parse_args(argv)

    dat_path = pathlib.Path(args.dat)
    out_dir = pathlib.Path(args.out_dir)
    patch_path = pathlib.Path(args.patch)
    cache_path = pathlib.Path(args.lut_cache) if args.lut_cache else None

    recipe = load_recipe(DEFAULT_RECIPE_PATH, TARGET_FIRMWARE_ID)
    raw_dat = dat_path.read_bytes()
    assert len(raw_dat) == recipe["source_size"] and sha256_hex(raw_dat) == recipe["source_sha256"]
    patch_v4 = json.loads(patch_path.read_text(encoding="utf-8"))

    # 0. Extend FSIM_NAME_TO_CTX52 and FSIM_STR_ID_MAP with verified X100F Monochrome slots
    #    (SEPIA=3, ACROS=10, ACROS+Ye=11, ACROS+R=12, ACROS+G=13 — verified from EEPROM & sec5!)
    extra_fsims = {
        "SEPIA": 3,
        "ACROS": 10,
        "ACROS_YE": 11,
        "ACROS_R": 12,
        "ACROS_G": 13,
    }
    FSIM_NAME_TO_CTX52.update(extra_fsims)
    v2.FSIM_NAME_TO_CTX52.update(extra_fsims)
    extra_sids = [
        # SEPIA (3)
        (266, 3), (380, 3), (382, 3), (1151, 3), (1826, 3),
        # ACROS (10)
        (2604, 10), (2388, 10), (2600, 10),
        # ACROS+Ye (11)
        (2605, 11), (2389, 11), (2601, 11),
        # ACROS+R (12)
        (2606, 12), (2390, 12), (2602, 12),
        # ACROS+G (13)
        (2607, 13), (2391, 13), (2603, 13),
    ]
    for pair in extra_sids:
        if pair not in v2.FSIM_STR_ID_MAP:
            v2.FSIM_STR_ID_MAP.append(pair)

    # 1. Load & fit HW ISP preview params + compile 18x18x18 SD 3D LUT binaries!
    specs = v2.load_lut_specs(args.lut, args.lut_config)
    assert specs, "Scheme E requires at least 1 custom .cube LUT!"
    fitted = v2.fit_or_load_luts(specs, cache_path=cache_path)

    luts_dir = out_dir / "LUTS"
    luts_dir.mkdir(parents=True, exist_ok=True)
    for old_lut in luts_dir.glob("L*.BIN"):
        old_lut.unlink()
    compiled_luts = []
    for idx, (sp, hw, metrics) in enumerate(fitted):
        lut_bin = compile_cube_to_lut18_bytes(sp["cube"])
        lut_name = f"L{idx:02d}.BIN"
        (luts_dir / lut_name).write_bytes(lut_bin)
        compiled_luts.append((idx, lut_name, sp, lut_bin))
    print(f"  Compiled {len(compiled_luts)} x 18^3 L1-resident LUTs into {luts_dir} ({len(compiled_luts)*SCHEME_E_LUT_BYTES:,} B total)")

    # 2. Invert DAT & extract stock loader + section-5
    inverted = invert_bytes(raw_dat)
    ffsys = build_ffsys(inverted, recipe)
    loader_reg = next(r for r in recipe["plan"]["regions"] if r["name"] == "loader")
    loader_bytes = inverted[loader_reg["source"]["dat_offset"] : loader_reg["source"]["dat_offset"] + loader_reg["source"]["size"]]
    sec5_base, sec5_bytes = v2.extract_section5(inverted, recipe)

    def sec5_u32(addr):
        return struct.unpack_from("<I", sec5_bytes, addr - sec5_base)[0]

    # 3. Pack Custom Filter Table at SCHEME_E_TABLE_ADDR (0x000E4000, up to 48 KB = 191 LUTs!)
    entries_bin = bytearray(struct.pack("<I", len(fitted)))
    for sp, hw, _ in fitted:
        entries_bin.extend(pack_entry_256(SLOT_NAME_TO_ID[sp["slot"]], FSIM_NAME_TO_CTX52[sp["fsim"]], hw, sp["name"]))
    assert SCHEME_E_TABLE_ADDR + len(entries_bin) <= SCHEME_E_STATE_ADDR, "Filter table overflows STATE!"

    # 4. Pack UI strings & 4:3 menus at v2.FILTER_TABLE_ADDR + 0x10 (0x00105410)
    #    so static_map_addr != v2.FILTER_TABLE_ADDR and literal pool keeps them separate!
    str_blob_addr = v2.FILTER_TABLE_ADDR + 0x10
    str_blob, static_map_addr, fsim_map_addr, str_pool_addr = v2.build_string_tables_blob(
        str_blob_addr, enable_43=True, enable_fsim_rename=True
    )
    menu_blob_addr = (str_blob_addr + len(str_blob) + 15) & ~15
    menu_blob, vals_addr, main_disp_addr, qmenu_disp_addr, fn_disp_addr = v2.build_imgsize_menu_tables(
        menu_blob_addr, sec5_base, sec5_bytes
    )
    payload_end = menu_blob_addr + len(menu_blob)
    image_size = max(0x00106000, (payload_end + 0xFFF) & ~0xFFF)
    assert image_size <= v2.SAFE_RAM_LIMIT, f"image_size 0x{image_size:08x} > 0x{v2.SAFE_RAM_LIMIT:08x}"

    # 5. Assemble v2.1.0 engine + patch find_custom_filter & redirect filter table to 0x000E4000!
    engine_bytes, labels = v2.assemble_unified_engine(
        v2.ENGINE_ADDR, v2.FILTER_TABLE_ADDR, static_map_addr, fsim_map_addr, str_pool_addr
    )
    engine_bytes = patch_v2_engine_for_scheme_e(engine_bytes, v2.ENGINE_ADDR, labels)

    # 6. Assemble Scheme E ARM32 3D LUT Engine at 0x000F8000 & run bit-exact emulator self-test!
    se_bytes, se_labels = assemble_scheme_e_engine(SCHEME_E_CODE_ADDR, SCHEME_E_TABLE_ADDR)
    print(f"  Scheme E ARM32 engine: 0x{SCHEME_E_CODE_ADDR:08x}..0x{SCHEME_E_CODE_ADDR + len(se_bytes):08x} ({len(se_bytes):,} B)")
    self_test_arm32_lut_engine(se_bytes, SCHEME_E_CODE_ADDR, se_labels, compiled_luts[0][3])

    # 7. Collect ALL v2.1.0 edits + Scheme E section-6 hooks!
    sec_u32 = {5: [], 6: [], 7: []}
    sec_u16 = {5: [], 6: [], 7: []}

    def classify(addr):
        if SEC5_RANGE[0] <= addr < SEC5_RANGE[1]: return 5
        if SEC6_RANGE[0] <= addr < SEC6_RANGE[1]: return 6
        if SEC7_RANGE[0] <= addr < SEC7_RANGE[1]: return 7
        raise ValueError(f"Edit 0x{addr:08x} out of range")

    for e in patch_v4.get("u32_edits", []):
        a = int(e["address"], 16)
        sec_u32[classify(a)].append((a, int(e["new"], 16)))
    for e in patch_v4.get("u16_edits", []):
        a = int(e["address"], 16)
        sec_u16[classify(a)].append((a, int(e["new"])))

    # 4:3 unlock + framing (with strict stock-word assertions matching build_v2_sd_boot.py!)
    assert sec5_u32(0x00E4C698) == 0 and sec5_u32(0x00E4C69C) == 0
    sec_u32[5].append((0x00E4C698, 0x01010100))
    sec_u32[5].append((0x00E4C69C, 0x00010101))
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
    wl_addr = 0x028B7B76
    for w, h, fl, idx_v in [(5328, 4000, 1, 2), (3776, 2832, 1, 3), (2672, 2000, 1, 4), (0, 0, 4, 0)]:
        sec_u16[7].extend([(wl_addr, w), (wl_addr + 2, h), (wl_addr + 4, (idx_v << 8) | fl)])
        wl_addr += 6
    sec_u32[5].extend(v2.ASPECT43_SEC5_U32)
    sec_u32[6].extend(v2.ASPECT43_SEC6_U32)
    sec_u16[6].extend(v2.ASPECT43_SEC6_U16)
    sec_u16[7].extend(v2.ASPECT43_SEC7_U16)
    sec_u32[6].append((v2.JPEG_BUFSIZE_43_ADDR, encode_b(v2.JPEG_BUFSIZE_43_ADDR, labels["hook_jpeg_bufsize_43"])))
    sec_u32[6].append((v2.OVF_PARALLAX_43_ADDR, encode_b(v2.OVF_PARALLAX_43_ADDR, labels["hook_ovf_parallax_43"])))

    # 6 ISP hooks (LiveView approximation; bypassed during Still Capture via in_still_isp!)
    for site_key, lbl_name in [
        ("mat3x3", "hook_mat3x3"), ("lv_curve", "hook_lv_curve"), ("st_curve", "hook_st_curve"),
        ("chroma2", "hook_chroma2"), ("luma5", "hook_luma5"), ("hue_off", "hook_hue_off"),
    ]:
        addr = HOOK_SITES[site_key][0]
        sec_u32[6].append((addr, encode_b(addr, labels[lbl_name])))

    # Scheme E Still ISP + JPEG Main + (optional) Postview hooks in section-6!
    existing_s6 = {a for a, _ in sec_u32[6]}
    for addr, lbl in [(STILL_ISP_ADDR, "hook_still_isp"), (JPEG_MAIN_ADDR, "hook_jpeg_main")] + (
        [] if args.no_postview else [(JPEG_POST_ADDR, "hook_jpeg_postview")]
    ):
        assert addr not in existing_s6, f"Hook collision at 0x{addr:08x}"
        sec_u32[6].append((addr, encode_b(addr, se_labels[lbl])))

    # GetString hook in section-7
    sec_u32[7].append((v2.GET_STRING_ADDR, 0xE51FF004))
    sec_u32[7].append((v2.GET_STRING_ADDR + 4, labels["hook_get_string"]))

    # WB / Custom QoL hooks
    sec_u32[5].append((v2.CUSTOM_KELVIN_GUARD_ADDR, encode_b(v2.CUSTOM_KELVIN_GUARD_ADDR, labels["hook_custom_kelvin_guard"])))
    sec_u32[5].append((v2.CUSTOM_WBSHIFT_COPY_ADDR, encode_b(v2.CUSTOM_WBSHIFT_COPY_ADDR, labels["hook_custom_wbshift_copy"])))
    sec_u32[5].append((v2.CUSTOM_AUTO_SAVE_ADDR, encode_b(v2.CUSTOM_AUTO_SAVE_ADDR, labels["hook_auto_save_custom"])))
    sec_u32[6].append((v2.WB_KELVIN_SHIFT_KEEP_ADDR, 0xEA000027))
    sec_u32[6].append((v2.BASE_WBSHIFT_RESTORE_ADDR, encode_b(v2.BASE_WBSHIFT_RESTORE_ADDR, labels["hook_base_wbshift_restore"])))

    # Boot chain Hook 2 & 3
    sec_u32[5].append((0x00CC0B5C, encode_b(0x00CC0B5C, HOOK2_ADDR)))
    sec_u32[5].append((0x00CC0C38, encode_b(0x00CC0C38, HOOK3_ADDR)))

    # 8. Assemble final ffboot.bin RAM image
    fast_ram = bytearray(image_size)
    fast_ram[0:0x40000] = loader_bytes
    if not args.no_green_led:
        install_early_green_led(inverted, recipe, fast_ram)

    # Initialize Scheme E State Block at 0x000F0000
    state_init = bytearray(64)
    state_init[0] = 0xFF  # active_3dlut_id = disabled
    state_init[1] = 0x00  # in_still_isp = 0
    state_init[2] = 0xFF  # loaded_lut_id = none
    path_tmpl = b"A:\\LUTS\\L00.BIN\x00"
    state_init[0x10 : 0x10 + len(path_tmpl)] = path_tmpl
    fast_ram[SCHEME_E_STATE_ADDR : SCHEME_E_STATE_ADDR + 64] = state_init
    fast_ram[SCHEME_E_CODE_ADDR : SCHEME_E_CODE_ADDR + len(se_bytes)] = se_bytes

    t5 = pack_section_table(sec_u32[5], sec_u16[5])
    t6 = pack_section_table(sec_u32[6], sec_u16[6])
    t7 = pack_section_table(sec_u32[7], sec_u16[7])
    addr_t5 = TABLES_BASE
    addr_t6 = addr_t5 + len(t5)
    addr_t7 = addr_t6 + len(t6)
    tables_end = addr_t7 + len(t7)
    assert tables_end <= v2.ENGINE_ADDR, f"Tables overflow into ENGINE_ADDR: 0x{tables_end:08x}"

    fast_ram[addr_t5:addr_t6] = t5
    fast_ram[addr_t6:addr_t7] = t6
    fast_ram[addr_t7:tables_end] = t7
    fast_ram[HOOK1_ADDR : HOOK1_ADDR + len(assemble_hook1(HOOK1_ADDR, addr_t5))] = assemble_hook1(HOOK1_ADDR, addr_t5)
    hook2_bin = assemble_tail_hook(HOOK2_ADDR, 0x015C1944, 0x1A000011, addr_t6, 0xE8BD89F0)
    hook3_bin = assemble_tail_hook(HOOK3_ADDR, 0x028B7AE0, 0x0D301770, addr_t7, 0xE8BD88F0)
    apply_bin = assemble_apply_patch_table(APPLY_ADDR)
    fast_ram[HOOK2_ADDR : HOOK2_ADDR + len(hook2_bin)] = hook2_bin
    fast_ram[HOOK3_ADDR : HOOK3_ADDR + len(hook3_bin)] = hook3_bin
    fast_ram[APPLY_ADDR : APPLY_ADDR + len(apply_bin)] = apply_bin
    fast_ram[v2.ENGINE_ADDR : v2.ENGINE_ADDR + len(engine_bytes)] = engine_bytes
    fast_ram[SCHEME_E_TABLE_ADDR : SCHEME_E_TABLE_ADDR + len(entries_bin)] = entries_bin
    fast_ram[str_blob_addr : str_blob_addr + len(str_blob)] = str_blob
    fast_ram[menu_blob_addr : menu_blob_addr + len(menu_blob)] = menu_blob

    assert u32(fast_ram, 0x00000698) == 0xEB00009C
    put_u32(fast_ram, 0x00000698, encode_bl(0x00000698, HOOK1_ADDR))

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ffsys.bin").write_bytes(ffsys)
    (out_dir / "ffboot.bin").write_bytes(fast_ram)

    manifest = {
        "mode": "scheme-e-3dlut-poc",
        "ffsys_size": len(ffsys),
        "ffboot_size": len(fast_ram),
        "mmu_headroom_bytes": 0x00108000 - image_size,
        "scheme_e": {
            "state_addr": f"0x{SCHEME_E_STATE_ADDR:08x}",
            "lut_cache_addr": f"0x{SCHEME_E_LUT_ADDR:08x}",
            "code_addr": f"0x{SCHEME_E_CODE_ADDR:08x}..0x{SCHEME_E_CODE_ADDR + len(se_bytes):08x}",
            "hooks": {
                "still_isp": {"site": f"0x{STILL_ISP_ADDR:08x}", "handler": f"0x{se_labels['hook_still_isp']:08x}"},
                "jpeg_main": {"site": f"0x{JPEG_MAIN_ADDR:08x}", "handler": f"0x{se_labels['hook_jpeg_main']:08x}"},
                "jpeg_postview": None if args.no_postview else {
                    "site": f"0x{JPEG_POST_ADDR:08x}", "handler": f"0x{se_labels['hook_jpeg_postview']:08x}"
                },
            },
            "luts": [
                {"idx": idx, "file": f"LUTS/{fn}", "slot": sp["slot"], "fsim": sp["fsim"], "name": sp["name"]}
                for idx, fn, sp, _ in compiled_luts
            ],
        },
    }
    (out_dir / "scheme_e_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print("=== X100F Scheme E True 3D LUT PoC Build Succeeded ===")
    print(f"  ffsys.bin : {len(ffsys):,} B")
    print(f"  ffboot.bin: {len(fast_ram):,} B (MMU headroom {0x00108000 - image_size:,} B)")
    print(f"  LUTS/     : {len(compiled_luts)} files (L00.BIN..L{len(compiled_luts)-1:02d}.BIN)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
