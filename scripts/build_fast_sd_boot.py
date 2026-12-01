#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Fujifilm X100F (v2.12) Micro Stage-1 Fast SD-Card RAM Boot Builder (~1.02 MB ffboot.bin).

Instead of loading an uncompressed 44.97 MB RAM image over BootROM's slow SDIO (~6-8s),
this builds a ~1.02 MB ffboot.bin containing ONLY:
  1. Stock X100F v2.12 `loader` (0x00000000..0x00040000, 256 KB) with:
       - Early rear green LED startup indicator at 0x00103000 (verified on hardware)
       - Single BL hook at 0x00000698 (bl 0x00000910 -> bl 0x00103400)
  2. Compact ARM32 runtime patcher (0x00103400..0x00103600) + compact v4 patch tables
     (~5 KB at 0x00103640) for section-5, section-6, and section-7.

Boot flow (100% SD-card RAM only, ZERO writes to internal NOR flash or NVRAM):
  - BootROM reads ~1.02 MB ffboot.bin in ~0.15s and jumps to 0x00103000 (green LED ON).
  - Stock `loader` runs at full hardware speed and loads section-0/3/4/5 from internal
    NOR flash (read-only).
  - Hook 1 (0x00103400) verifies v2.12 sentinels in section-5, applies section-5 edits
    in DDR RAM, and installs tail hooks at 0x00CC0B5C (section-6 loader epilogue) and
    0x00CC0C38 (section-7 loader epilogue).
  - When section-5 loads section-6 and section-7 from fast internal NOR flash, Hook 2
    (0x00103500) and Hook 3 (0x00103540) verify sentinels and apply section-6 / section-7
    edits in DDR RAM with full ARMv7 CP15 D-cache clean + I-cache invalidate.
  - Normal power-on (without holding buttons) or removing the SD card boots 100% stock.
"""

import argparse
import json
import pathlib
import struct
import sys

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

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

# Memory layout inside the unused 0x00080000..0x001E0000 gap
# (below section-0's L1 MMU table at 0x00108000..0x0010C000, above CPU stacks at 0x00080000..0x00085000)
FAST_IMAGE_SIZE = 0x00106000  # 1,073,152 bytes (~1.02 MB)
HOOK1_ADDR = 0x00103400
HOOK2_ADDR = 0x00103500
HOOK3_ADDR = 0x00103540
APPLY_ADDR = 0x00103580
TABLES_BASE = 0x00103640

SEC5_RANGE = (0x00B51000, 0x00F63000)
SEC6_RANGE = (0x0135C000, 0x01A00000)
SEC7_RANGE = (0x022FA000, 0x02AE3000)


def encode_b(at: int, target: int, cond: int = 0xE) -> int:
    delta = target - at - 8
    assert delta % 4 == 0 and -0x2000000 <= delta < 0x2000000, f"B out of range: {at:#x} -> {target:#x}"
    return (cond << 28) | 0x0A000000 | ((delta >> 2) & 0xFFFFFF)


def encode_ldr_pc(rd: int, at: int, lit_addr: int) -> int:
    delta = lit_addr - (at + 8)
    assert 0 <= delta < 0x1000 and delta % 4 == 0, f"LDR literal out of range: {at:#x} -> {lit_addr:#x}"
    return 0xE59F0000 | (rd << 12) | delta


def pack_section_table(u32_list, u16_list) -> bytes:
    buf = bytearray()
    buf.extend(struct.pack("<I", len(u32_list)))
    for addr, val in u32_list:
        buf.extend(struct.pack("<II", addr, val))
    buf.extend(struct.pack("<I", len(u16_list)))
    for addr, val in u16_list:
        buf.extend(struct.pack("<II", addr, val & 0xFFFF))
    return bytes(buf)


def assemble_apply_patch_table(base: int) -> bytes:
    """
    void apply_patch_table(const uint32_t *table_ptr)
    Applies u32 edits then u16 edits, cleaning each D-cache line (DCCMVAC)
    and invalidating I-cache (ICIALLU) + DSB + ISB before returning.
    """
    words = []
    pc = lambda: base + len(words) * 4

    words.append(0xE4901004)  # ldr r1, [r0], #4       ; u32_count
    words.append(0xE3510000)  # cmp r1, #0
    idx_beq_u16 = len(words)
    words.append(0)           # beq .do_u16

    loop_u32 = pc()
    words.append(0xE4902004)  # ldr r2, [r0], #4       ; addr
    words.append(0xE4903004)  # ldr r3, [r0], #4       ; val
    words.append(0xE5823000)  # str r3, [r2]
    words.append(0xEE072F3A)  # mcr p15, 0, r2, c7, c10, 1  ; DCCMVAC
    words.append(0xE2511001)  # subs r1, r1, #1
    words.append(encode_b(pc(), loop_u32, cond=0x1))  # bne .loop_u32

    do_u16 = pc()
    words[idx_beq_u16] = encode_b(base + idx_beq_u16 * 4, do_u16, cond=0x0)

    words.append(0xE4901004)  # ldr r1, [r0], #4       ; u16_count
    words.append(0xE3510000)  # cmp r1, #0
    idx_beq_done = len(words)
    words.append(0)           # beq .done_cache

    loop_u16 = pc()
    words.append(0xE4902004)  # ldr r2, [r0], #4       ; addr
    words.append(0xE4903004)  # ldr r3, [r0], #4       ; val
    words.append(0xE1C230B0)  # strh r3, [r2]
    words.append(0xEE072F3A)  # mcr p15, 0, r2, c7, c10, 1  ; DCCMVAC
    words.append(0xE2511001)  # subs r1, r1, #1
    words.append(encode_b(pc(), loop_u16, cond=0x1))  # bne .loop_u16

    done_cache = pc()
    words[idx_beq_done] = encode_b(base + idx_beq_done * 4, done_cache, cond=0x0)

    words.append(0xF57FF04F)  # dsb sy
    words.append(0xE3A03000)  # mov r3, #0
    words.append(0xEE073F15)  # mcr p15, 0, r3, c7, c5, 0   ; ICIALLU
    words.append(0xF57FF04F)  # dsb sy
    words.append(0xF57FF06F)  # isb sy
    words.append(0xE12FFF1E)  # bx lr

    return struct.pack(f"<{len(words)}I", *words)


def assemble_hook1(base: int, table_sec5_addr: int) -> bytes:
    """
    Hook 1 @ 0x00103400 (called from loader 0x00000698 instead of bl 0x00000910).
    Loads section-5 from fast internal NOR flash, checks 3 stock v2.12 sentinels,
    applies section-5 edits (including installing Hook 2 & Hook 3 tail branches),
    and returns stock r0.
    """
    words = []
    lits = []
    pc = lambda: base + len(words) * 4
    lit_base = base + 0x70

    def add_lit(val: int) -> int:
        addr = lit_base + len(lits) * 4
        lits.append(val)
        return addr

    words.append(0xE92D4010)                      # push {r4, lr}
    words.append(encode_bl(pc(), 0x00000910))     # bl 0x00000910 (stock sec5 flash load)
    words.append(0xE1A04000)                      # mov r4, r0
    words.append(0xE3540000)                      # cmp r4, #0
    idx_b1 = len(words); words.append(0)          # bne .ret

    # Sentinel 1: [0x00F3C164] == 6000
    words.append(encode_ldr_pc(0, pc(), add_lit(0x00F3C164)))
    words.append(0xE5901000)                      # ldr r1, [r0]
    words.append(0xE3012770)                      # movw r2, #6000
    words.append(0xE1510002)                      # cmp r1, r2
    idx_b2 = len(words); words.append(0)          # bne .ret

    # Sentinel 2: [0x00CC0B5C] == 0xE8BD89F0
    words.append(encode_ldr_pc(0, pc(), add_lit(0x00CC0B5C)))
    words.append(0xE5901000)                      # ldr r1, [r0]
    words.append(encode_ldr_pc(2, pc(), add_lit(0xE8BD89F0)))
    words.append(0xE1510002)                      # cmp r1, r2
    idx_b3 = len(words); words.append(0)          # bne .ret

    # Sentinel 3: [0x00CC0C38] == 0xE8BD88F0
    words.append(encode_ldr_pc(0, pc(), add_lit(0x00CC0C38)))
    words.append(0xE5901000)                      # ldr r1, [r0]
    words.append(encode_ldr_pc(2, pc(), add_lit(0xE8BD88F0)))
    words.append(0xE1510002)                      # cmp r1, r2
    idx_b4 = len(words); words.append(0)          # bne .ret

    # Apply section-5 patch table (also installs Hook 2 & Hook 3)
    words.append(encode_ldr_pc(0, pc(), add_lit(table_sec5_addr)))
    words.append(encode_bl(pc(), APPLY_ADDR))     # bl apply_patch_table

    ret_addr = pc()
    for idx in (idx_b1, idx_b2, idx_b3, idx_b4):
        words[idx] = encode_b(base + idx * 4, ret_addr, cond=0x1)

    words.append(0xE1A00004)                      # mov r0, r4
    words.append(0xE8BD8010)                      # pop {r4, pc}

    assert len(words) * 4 <= 0x70, f"Hook 1 code too large: {len(words)*4}"
    while len(words) * 4 < 0x70:
        words.append(0xE1A00000)
    words.extend(lits)
    assert len(words) * 4 <= 0x100
    return struct.pack(f"<{len(words)}I", *words)


def assemble_tail_hook(base: int, sentinel_addr: int, sentinel_val: int, table_addr: int, displaced_pop: int) -> bytes:
    """
    Hook 2 (0x00103500) / Hook 3 (0x00103540):
    Jumped to from displaced epilogue pop of section-6 / section-7 loader.
    Verifies stock sentinel, applies patch table + cache clean/invalidate,
    restores regs, and executes displaced epilogue pop.
    """
    words = []
    lits = []
    pc = lambda: base + len(words) * 4
    lit_base = base + 0x30

    def add_lit(val: int) -> int:
        addr = lit_base + len(lits) * 4
        lits.append(val)
        return addr

    words.append(0xE92D400F)                      # push {r0, r1, r2, r3, lr}
    words.append(encode_ldr_pc(0, pc(), add_lit(sentinel_addr)))
    words.append(0xE5901000)                      # ldr r1, [r0]
    words.append(encode_ldr_pc(2, pc(), add_lit(sentinel_val)))
    words.append(0xE1510002)                      # cmp r1, r2
    idx_bne = len(words); words.append(0)         # bne .done
    words.append(encode_ldr_pc(0, pc(), add_lit(table_addr)))
    words.append(encode_bl(pc(), APPLY_ADDR))     # bl apply_patch_table

    done_addr = pc()
    words[idx_bne] = encode_b(base + idx_bne * 4, done_addr, cond=0x1)
    words.append(0xE8BD400F)                      # pop {r0, r1, r2, r3, lr}
    words.append(displaced_pop)

    assert len(words) * 4 <= 0x30, f"Tail hook too large: {len(words)*4}"
    while len(words) * 4 < 0x30:
        words.append(0xE1A00000)
    words.extend(lits)
    assert len(words) * 4 <= 0x40
    return struct.pack(f"<{len(words)}I", *words)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Build ~1.02 MB Micro Stage-1 Fast SD-Card RAM Boot for X100F v2.12"
    )
    ap.add_argument("dat", help="Path to official X100F v2.12 FPUPDATE.DAT")
    ap.add_argument("out_dir", help="Output directory for fast ffsys.bin & ffboot.bin")
    ap.add_argument(
        "--patch",
        default=str(PROJECT_ROOT / "patches" / "x100f_v212_crop_v4.json"),
        help="Declarative JSON patch file (default: patches/x100f_v212_crop_v4.json)",
    )
    ap.add_argument("--no-green-led", action="store_true", help="Disable early rear green LED")
    args = ap.parse_args(argv)

    dat_path = pathlib.Path(args.dat)
    out_dir = pathlib.Path(args.out_dir)
    patch_path = pathlib.Path(args.patch)

    recipe = load_recipe(DEFAULT_RECIPE_PATH, TARGET_FIRMWARE_ID)
    raw_dat = dat_path.read_bytes()
    if len(raw_dat) != recipe["source_size"] or sha256_hex(raw_dat) != recipe["source_sha256"]:
        print("ERROR: Official FPUPDATE.DAT SHA-256 / size mismatch!", file=sys.stderr)
        return 1

    patch = json.loads(patch_path.read_text(encoding="utf-8"))
    assert patch["firmware_id"] == recipe["firmware_id"]
    assert patch["source_sha256"] == recipe["source_sha256"]

    inverted = invert_bytes(raw_dat)
    ffsys = build_ffsys(inverted, recipe)

    # 1. Extract ONLY stock `loader` (0x00000000..0x00040000, 256 KB) into our 1.02 MB buffer
    loader_reg = next(r for r in recipe["plan"]["regions"] if r["name"] == "loader")
    loader_off = loader_reg["source"]["dat_offset"]
    loader_sz = loader_reg["source"]["size"]
    loader_bytes = inverted[loader_off : loader_off + loader_sz]
    assert len(loader_bytes) == 0x40000
    assert sha256_hex(loader_bytes) == loader_reg["source"]["sha256"]

    fast_ram = bytearray(FAST_IMAGE_SIZE)
    fast_ram[0:0x40000] = loader_bytes

    # 2. Install early rear green LED indicator at 0x00103000
    led_info = None
    if not args.no_green_led:
        led_info = install_early_green_led(inverted, recipe, fast_ram)

    # 3. Partition all patch edits into section-5, section-6, section-7
    sec_u32 = {5: [], 6: [], 7: []}
    sec_u16 = {5: [], 6: [], 7: []}

    def classify(addr: int) -> int:
        if SEC5_RANGE[0] <= addr < SEC5_RANGE[1]:
            return 5
        if SEC6_RANGE[0] <= addr < SEC6_RANGE[1]:
            return 6
        if SEC7_RANGE[0] <= addr < SEC7_RANGE[1]:
            return 7
        raise ValueError(f"Edit address 0x{addr:08x} outside section-5/6/7!")

    for e in patch.get("u32_edits", []):
        addr = int(e["address"], 16)
        val = int(e["new"], 16)
        sec_u32[classify(addr)].append((addr, val))

    for e in patch.get("u16_edits", []):
        addr = int(e["address"], 16)
        val = int(e["new"])
        sec_u16[classify(addr)].append((addr, val))

    # Append Hook 2 & Hook 3 tail branches into section-5 u32 table so Hook 1 installs them atomically
    sec_u32[5].append((0x00CC0B5C, encode_b(0x00CC0B5C, HOOK2_ADDR)))
    sec_u32[5].append((0x00CC0C38, encode_b(0x00CC0C38, HOOK3_ADDR)))

    # 4. Pack compact binary patch tables starting at TABLES_BASE (0x00103640)
    t5 = pack_section_table(sec_u32[5], sec_u16[5])
    t6 = pack_section_table(sec_u32[6], sec_u16[6])
    t7 = pack_section_table(sec_u32[7], sec_u16[7])

    addr_t5 = TABLES_BASE
    addr_t6 = addr_t5 + len(t5)
    addr_t7 = addr_t6 + len(t6)
    tables_end = addr_t7 + len(t7)
    assert tables_end <= FAST_IMAGE_SIZE, f"Tables overflow FAST_IMAGE_SIZE: 0x{tables_end:08x}"

    fast_ram[addr_t5:addr_t6] = t5
    fast_ram[addr_t6:addr_t7] = t6
    fast_ram[addr_t7:tables_end] = t7

    # 5. Assemble ARM32 runtime patcher + Hook 1 / Hook 2 / Hook 3
    apply_bin = assemble_apply_patch_table(APPLY_ADDR)
    hook1_bin = assemble_hook1(HOOK1_ADDR, addr_t5)
    hook2_bin = assemble_tail_hook(HOOK2_ADDR, 0x015C1944, 0x1A000011, addr_t6, 0xE8BD89F0)
    hook3_bin = assemble_tail_hook(HOOK3_ADDR, 0x028B7AE0, 0x0D301770, addr_t7, 0xE8BD88F0)

    assert APPLY_ADDR + len(apply_bin) <= TABLES_BASE
    fast_ram[HOOK1_ADDR : HOOK1_ADDR + len(hook1_bin)] = hook1_bin
    fast_ram[HOOK2_ADDR : HOOK2_ADDR + len(hook2_bin)] = hook2_bin
    fast_ram[HOOK3_ADDR : HOOK3_ADDR + len(hook3_bin)] = hook3_bin
    fast_ram[APPLY_ADDR : APPLY_ADDR + len(apply_bin)] = apply_bin

    # 6. Install single BL hook in stock loader at 0x00000698 (bl 0x00000910 -> bl 0x00103400)
    assert u32(fast_ram, 0x00000698) == 0xEB00009C, f"Unexpected word at 0x698: 0x{u32(fast_ram, 0x698):08x}"
    put_u32(fast_ram, 0x00000698, encode_bl(0x00000698, HOOK1_ADDR))

    # 7. Write ffsys.bin, ffboot.bin, and manifest
    out_dir.mkdir(parents=True, exist_ok=True)
    ffsys_path = out_dir / "ffsys.bin"
    ffboot_path = out_dir / "ffboot.bin"
    ffsys_path.write_bytes(ffsys)
    ffboot_path.write_bytes(fast_ram)

    manifest = {
        "firmware_id": recipe["firmware_id"],
        "mode": "micro-fast-sd-boot",
        "patch_name": patch["name"],
        "files": {
            "ffsys.bin": {"size": len(ffsys), "sha256": sha256_hex(ffsys)},
            "ffboot.bin": {"size": len(fast_ram), "sha256": sha256_hex(bytes(fast_ram))},
        },
        "hooks": {
            "loader_bl_site": "0x00000698",
            "hook1_sec5": f"0x{HOOK1_ADDR:08x}",
            "hook2_sec6": f"0x{HOOK2_ADDR:08x}",
            "hook3_sec7": f"0x{HOOK3_ADDR:08x}",
            "apply_fn": f"0x{APPLY_ADDR:08x}",
            "tables_range": f"0x{TABLES_BASE:08x}..0x{tables_end:08x}",
            "sec5_edits": {"u32": len(sec_u32[5]), "u16": len(sec_u16[5])},
            "sec6_edits": {"u32": len(sec_u32[6]), "u16": len(sec_u16[6])},
            "sec7_edits": {"u32": len(sec_u32[7]), "u16": len(sec_u16[7])},
        },
        "early_green_led": led_info,
    }
    (out_dir / "build_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("=== X100F v2.12 Micro Fast SD-Boot Build Succeeded ===")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
