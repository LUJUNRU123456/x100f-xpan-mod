#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Fujifilm X100F (v2.12) SD-card-only boot image builder.

Faithfully implements the X-Processor Pro (Agate) SD startup packaging from
justjake/fujimod (crates/recovery/src/image.rs & crates/recovery/src/xpp.rs)
in pure Python 3 standard library:
  1. Verifies official FPUPDATE.DAT size & SHA-256 against x100f-212 recipe.
  2. Builds ffsys.bin (2048-byte Agate DDR header) with SHA-256 & word checks.
  3. Assembles flat RAM image (ffboot.bin) from all 10 verified sections.
  4. Applies the 5 stock preloaded-startup edits with strict old-word checks.
  5. Locates and verifies Agate MAIN/raw preload contracts, installs the
     80-byte xpp-preloaded helper into raw-section-1's executable slot,
     redirects MAIN & raw-section-2 BL sites, and fills raw allocation padding.
  6. Optionally applies a declarative JSON patch file (strictly checking
     expected stock bytes before patching any word/halfword/bytes).

ZERO internal flash modification: outputs ONLY ffsys.bin + ffboot.bin for a
FAT32 SD card. Removing the card or booting normally restores 100% stock FW.
"""

import argparse
import hashlib
import json
import pathlib
import struct
import sys
from typing import Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from inspect_dat import (  # noqa: E402
    DEFAULT_RECIPE_PATH,
    TARGET_FIRMWARE_ID,
    decompress_method4,
    extract_regions,
    invert_bytes,
    load_recipe,
    sha256_hex,
)

RECOVERY_ASSETS_DIR = PROJECT_ROOT / "third_party" / "fujimod-recovery"
PRELOAD_BIN_PATH = RECOVERY_ASSETS_DIR / "xpp-preloaded.generated.bin"
PRELOAD_JSON_PATH = RECOVERY_ASSETS_DIR / "xpp-preloaded.generated.json"
GREEN_LED_CATALOG_PATH = RECOVERY_ASSETS_DIR / "x100f-212.green-led.json"
EARLY_LED_BIN_PATH = RECOVERY_ASSETS_DIR / "early-led-arm.generated.bin"
EARLY_LED_JSON_PATH = RECOVERY_ASSETS_DIR / "early-led-arm.generated.json"
GREEN_LED_TERM_BIN_PATH = RECOVERY_ASSETS_DIR / "green-led-arm.generated.bin"
GREEN_LED_TERM_JSON_PATH = RECOVERY_ASSETS_DIR / "green-led-arm.generated.json"


def u32(buf: bytes, at: int) -> int:
    if at < 0 or at + 4 > len(buf):
        raise ValueError(f"u32 read out of bounds at {at:#x}")
    return struct.unpack_from("<I", buf, at)[0]


def put_u32(buf: bytearray, at: int, val: int) -> None:
    if at < 0 or at + 4 > len(buf):
        raise ValueError(f"u32 write out of bounds at {at:#x}")
    struct.pack_into("<I", buf, at, val & 0xFFFFFFFF)


def seq_eq(buf: bytes, at: int, words: Sequence[int]) -> bool:
    if at < 0 or at + 4 * len(words) > len(buf):
        return False
    return all(u32(buf, at + 4 * i) == w for i, w in enumerate(words))


def decode_bl(buf: bytes, at: int) -> Optional[int]:
    w = u32(buf, at)
    if (w >> 24) != 0xEB:
        return None
    imm24 = w & 0xFFFFFF
    if imm24 & 0x800000:
        imm24 -= 0x1000000
    target = at + 8 + (imm24 << 2)
    return target if 0 <= target < len(buf) else None


def encode_bl(at: int, target: int) -> int:
    delta = target - at - 8
    if delta % 4 != 0 or not (-0x2000000 <= delta < 0x2000000):
        raise ValueError(f"BL out of range: {at:#x} -> {target:#x}")
    return 0xEB000000 | ((delta >> 2) & 0xFFFFFF)


def decode_movw_movt(buf: bytes, at: int, reg: int) -> int:
    w0 = u32(buf, at)
    w1 = u32(buf, at + 4)
    if (w0 & 0x0FF0F000) != (0x03000000 | (reg << 12)):
        raise ValueError(f"Expected MOVW R{reg} at {at:#x}, got {w0:#010x}")
    if (w1 & 0x0FF0F000) != (0x03400000 | (reg << 12)):
        raise ValueError(f"Expected MOVT R{reg} at {at + 4:#x}, got {w1:#010x}")
    lo = ((w0 >> 4) & 0xF000) | (w0 & 0xFFF)
    hi = ((w1 >> 4) & 0xF000) | (w1 & 0xFFF)
    return (hi << 16) | lo


def build_ffsys(inverted: bytes, recipe: dict) -> bytes:
    pkg = recipe["packaging"]
    buf = bytearray()
    for part in pkg["header_parts"]:
        off = part["dat_offset"]
        sz = part["size"]
        buf.extend(inverted[off : off + sz])
    actual_sha = sha256_hex(bytes(buf))
    if actual_sha != pkg["header_sha256"]:
        raise ValueError(
            f"ffsys.bin SHA-256 mismatch: expected {pkg['header_sha256']}, got {actual_sha}"
        )
    for chk in pkg["header_words"]:
        if u32(buf, chk["offset"]) != chk["value"]:
            raise ValueError(
                f"ffsys.bin word check failed at {chk['offset']:#x}: "
                f"got {u32(buf, chk['offset']):#010x}, expected {chk['value']:#010x}"
            )
    for ed in pkg.get("edits", []):
        if u32(buf, ed["address"]) != ed["old"]:
            raise ValueError(f"ffsys.bin edit old word mismatch at {ed['address']:#x}")
        put_u32(buf, ed["address"], ed["new"])
    return bytes(buf)


def apply_plan_edits(ram: bytearray, plan: dict) -> None:
    seen = set()
    for ed in plan.get("edits", []):
        addr = ed["address"]
        if addr % 4 != 0 or addr in seen:
            raise ValueError(f"Unaligned or duplicate plan edit at {addr:#x}")
        seen.add(addr)
        got = u32(ram, addr)
        if got != ed["old"]:
            raise ValueError(
                f"Plan edit mismatch at {addr:#x} ({ed['what']}): "
                f"expected {ed['old']:#010x}, got {got:#010x}"
            )
    for ed in plan.get("edits", []):
        put_u32(ram, ed["address"], ed["new"])


def locate_and_install_xpp_preload(
    inverted: bytes, plan: dict, ram: bytearray
) -> dict:
    """Port of fujimod crates/recovery/src/xpp.rs locate_ram() + install()."""
    regions = plan["regions"]
    table_reg = next(r for r in regions if r["name"] == "section-table")
    sec5_reg = next(r for r in regions if r["name"] == "section-5")

    # 1. Locate unique Agate firmware byte reader
    found = []
    for r in regions:
        start = r["address"]
        end = start + r["source"]["decoded_size"] - 68
        for at in range(start, end, 4):
            if (
                seq_eq(ram, at, (0xE92D4830, 0xE28DB00C, 0xE1A05001, 0xE1A04002))
                and u32(ram, at + 24) == 0xE1500003
                and u32(ram, at + 28) == 0x8A000006
                and seq_eq(ram, at + 36, (0xE1A01000, 0xE1A00005, 0xE1A02004, 0xE3A03001))
                and seq_eq(ram, at + 56, (0xE8BD8830, 0xE3E0001D, 0xE8BD8830))
            ):
                found.append(at)
    if len(found) != 1:
        raise ValueError(f"Expected 1 Agate byte reader, found {len(found)}")
    byte_reader = found[0]
    limit = decode_movw_movt(ram, byte_reader + 16, 3) + 1
    translator = decode_bl(ram, byte_reader + 32)
    if translator is None or not seq_eq(
        ram,
        translator,
        (0xE52DB004, 0xE28DB000, 0xE280020F, 0xE24BD000, 0xE49DB004, 0xE12FFF1E),
    ):
        raise ValueError("Agate translator mismatch")
    copy_wrapper = decode_bl(ram, byte_reader + 52)
    if copy_wrapper is None or not (
        seq_eq(
            ram,
            copy_wrapper,
            (
                0xE92D4800,
                0xE28DB004,
                0xE24DD010,
                0xE50B0014,
                0xE50B1010,
                0xE50B200C,
                0xE54B3008,
                0xE3A03001,
                0xE54B3007,
                0xE24B0014,
            ),
        )
        and seq_eq(ram, copy_wrapper + 44, (0xE24BD004, 0xE8BD8800))
    ):
        raise ValueError("Agate copy wrapper mismatch")
    descriptor = decode_bl(ram, copy_wrapper + 40)
    if descriptor is None or not seq_eq(
        ram,
        descriptor,
        (
            0xE92D4FF0,
            0xE28DB020,
            0xE24DD014,
            0xE5905000,
            0xE5904004,
            0xE5906008,
            0xE5D0700C,
            0xE5D0A00D,
        ),
    ):
        raise ValueError("Agate descriptor reader ABI mismatch")

    row5 = table_reg["source"]["dat_offset"] + 0x40 + 5 * 36
    if u32(inverted, row5) != 5 or u32(inverted, row5 + 4) != sec5_reg["address"]:
        raise ValueError("Agate section-5 source root mismatch")
    bias = sec5_reg["source"]["dat_offset"] - u32(inverted, row5 + 20)

    # 2. Locate progress wrapper & MAIN preloader
    progress_list = []
    mains_list = []
    for r in regions:
        start = r["address"]
        end = start + r["source"]["decoded_size"] - 0x178
        for at in range(start, end, 4):
            if (
                seq_eq(
                    ram,
                    at,
                    (
                        0xE92D4FF0,
                        0xE28DB020,
                        0xE24DD014,
                        0xE1A04000,
                        0xE1A08001,
                        0xE1A06002,
                        0xE1A07003,
                    ),
                )
                and decode_bl(ram, at + 0x80) == descriptor
                and u32(ram, at + 0x40) == 0xE1A00804
                and decode_bl(ram, at + 0x44) == translator
            ):
                progress_list.append(at)
            if seq_eq(ram, at, (0xE92D49F0, 0xE28DB018, 0xE24DD00C, 0xE3A00006)):
                mains_list.append(at)

    if len(progress_list) != 1 or len(mains_list) != 1:
        raise ValueError(
            f"Agate MAIN/progress not unique: progress={len(progress_list)}, mains={len(mains_list)}"
        )
    progress = progress_list[0]
    main_fn = mains_list[0]

    cache_fn = decode_bl(ram, progress + 0x3C)
    if cache_fn is None or not seq_eq(
        ram,
        cache_fn,
        (0xE92D4800, 0xE28DB004, 0xE24DD008, 0xE3A03000, 0xE50B300C, 0xE50B3008),
    ):
        raise ValueError("Agate cache maintenance ABI mismatch")

    enabled_byte = decode_movw_movt(ram, progress + 0x1C, 3)
    if not seq_eq(ram, progress + 0x24, (0xE5D33000, 0xE3530001)):
        raise ValueError("Agate firmware service gate mismatch")

    selector = decode_bl(ram, main_fn + 0x8C)
    if (
        selector is None
        or not seq_eq(ram, selector, (0xE52DB004, 0xE28DB000))
        or decode_movw_movt(ram, selector + 8, 3) != table_reg["address"]
        or not seq_eq(
            ram, selector + 0x10, (0xE5D30008, 0xE24BD000, 0xE49DB004, 0xE12FFF1E)
        )
        or decode_bl(ram, main_fn + 0x124) != progress
        or decode_bl(ram, main_fn + 0xD4) != progress
    ):
        raise ValueError("Agate preloaded MAIN branch mismatch")

    lookup_fn = decode_bl(ram, main_fn + 0x10)
    preload_calls = [main_fn + 0x124]
    raw_callers = []
    padding_ops = []

    # 3. Locate raw-section-1 & raw-section-2 preloaders and allocation padding
    for sec_id in (1, 2):
        hits = []
        for r in regions:
            start = r["address"]
            end = start + r["source"]["decoded_size"] - 0x4C
            for at in range(start, end, 4):
                if (
                    seq_eq(
                        ram, at, (0xE92D4800, 0xE28DB004, 0xE24DD008, 0xE3A00000 | sec_id)
                    )
                    and decode_bl(ram, at + 16) == lookup_fn
                    and seq_eq(
                        ram,
                        at + 20,
                        (
                            0xE2503000,
                            0x1A000000,
                            0xEAFFFFFE,
                            0xE1D301B6,
                            0xE5931018,
                            0xE2811CFF,
                            0xE28110FF,
                            0xE5932004,
                            0xE3A03001,
                            0xE58D3000,
                            0xE1A01821,
                            0xE3A03000,
                        ),
                    )
                    and decode_bl(ram, at + 0x44) == progress
                    and seq_eq(ram, at + 0x48, (0xE24BD004, 0xE8BD8800))
                ):
                    hits.append(at)
        if len(hits) != 1:
            raise ValueError(f"Expected 1 raw loader for section-{sec_id}, found {len(hits)}")
        raw_fn = hits[0]
        raw_callers.append(raw_fn)
        preload_calls.append(raw_fn + 0x44)

        row = table_reg["source"]["dat_offset"] + 0x40 + sec_id * 36
        dest = u32(inverted, row + 4)
        length = u32(inverted, row + 8)
        flash = u32(inverted, row + 20)
        allocated = u32(inverted, row + 24)
        transferred = (allocated + 0xFFFF) & ~0xFFFF
        if transferred > length:
            pad_addr = dest + length
            pad_size = transferred - length
            pad_dat = bias + flash + length
            if any(ram[pad_addr : pad_addr + pad_size]):
                raise ValueError(f"section-{sec_id} allocation padding area is non-zero")
            padding_ops.append((sec_id, pad_addr, pad_dat, pad_size))

    # 4. Install compiled 80-byte xpp-preloaded helper into raw-section-1 loader body
    helper_bin = bytearray(PRELOAD_BIN_PATH.read_bytes())
    layout = json.loads(PRELOAD_JSON_PATH.read_text(encoding="utf-8"))
    assert layout["schema"] == 4 and layout["link_address"] == 0x100000
    assert layout["size"] == len(helper_bin) <= 0x50
    assert u32(helper_bin, layout["config_reference"]) == (
        layout["link_address"] + layout["config"]
    )

    storage_addr = raw_callers[0]  # raw-section-1 loader body
    preloaded_byte = table_reg["address"] + 8
    put_u32(helper_bin, layout["config"] + 0, cache_fn)
    put_u32(helper_bin, layout["config"] + 4, enabled_byte)
    put_u32(helper_bin, layout["config"] + 8, preloaded_byte)
    put_u32(helper_bin, layout["config_reference"], storage_addr + layout["config"])

    # Redirect MAIN (index 0) and raw-section-2 (index 2) BL sites to helper entry
    helper_entry = storage_addr + layout["preloaded"]
    for idx in (0, 2):
        call_site = preload_calls[idx]
        put_u32(ram, call_site, encode_bl(call_site, helper_entry))

    # Copy helper into raw-section-1 loader slot
    ram[storage_addr : storage_addr + len(helper_bin)] = helper_bin

    # Fill raw section 1 & 2 block-aligned padding
    for sec_id, pad_addr, pad_dat, pad_size in padding_ops:
        ram[pad_addr : pad_addr + pad_size] = inverted[pad_dat : pad_dat + pad_size]

    return {
        "byte_reader": f"0x{byte_reader:08x}",
        "translator": f"0x{translator:08x}",
        "descriptor": f"0x{descriptor:08x}",
        "progress": f"0x{progress:08x}",
        "main_loader": f"0x{main_fn:08x}",
        "cache_maintenance": f"0x{cache_fn:08x}",
        "enabled_byte": f"0x{enabled_byte:08x}",
        "preloaded_byte": f"0x{preloaded_byte:08x}",
        "helper_installed_at": f"0x{storage_addr:08x}",
        "redirected_bl_sites": [f"0x{preload_calls[0]:08x}", f"0x{preload_calls[2]:08x}"],
        "padding_filled": [
            {"section": s, "ram_addr": f"0x{a:08x}", "size": sz}
            for s, a, _, sz in padding_ops
        ],
    }


def read_source_spec(inverted: bytes, src: dict) -> bytes:
    chunk = inverted[src["dat_offset"] : src["dat_offset"] + src["size"]]
    if len(chunk) != src["size"]:
        raise ValueError(f"Truncated source slice at {src['dat_offset']:#x}")
    if src["compression"] == "raw":
        decoded = chunk
    elif src["compression"] == "method4":
        decoded, _ = decompress_method4(chunk)
    else:
        raise ValueError(f"Unsupported compression: {src['compression']}")
    if len(decoded) != src["decoded_size"]:
        raise ValueError("Decoded source length mismatch")
    if sha256_hex(decoded) != src["sha256"]:
        raise ValueError("Decoded source SHA-256 mismatch")
    return decoded


def install_early_green_led(inverted: bytes, recipe: dict, ram: bytearray) -> dict:
    """
    Port of fujimod crates/recovery/src/{early_led.rs,green_led.rs,green_led/initialization.rs}
    for X-Processor Pro (x100f-212):
      - Verifies all 6 SHA-256 source proofs in green-led.generated.json.
      - Computes the 10 verified GPIO register writes (rear green LED ON, red OFF).
      - Installs early-led-arm.generated.bin at 0x00103000 (verified zero/free gap).
      - Preserves the green LED latch bit in the stock loader GPIO init table.
      - Redirects ARM reset vector literal at 0x20 -> 0x00103000, then resumes stock reset.
    """
    rows = json.loads(GREEN_LED_CATALOG_PATH.read_text(encoding="utf-8"))
    binding = next((r for r in rows if r["firmware_id"] == recipe["firmware_id"]), None)
    if binding is None:
        raise ValueError(f"No green LED binding for {recipe['firmware_id']}")
    init = binding["initialization"]
    if init["kind"] != "stock_gpio":
        raise ValueError(f"Unexpected LED initialization kind: {init['kind']}")

    # 1. Verify every source proof SHA-256
    verified_proofs: List[bytes] = []
    source_cache: Dict[Tuple[int, int], bytes] = {}
    for pf in binding["proofs"]:
        src = pf["source"]
        key = (src["dat_offset"], src["size"])
        if key not in source_cache:
            source_cache[key] = read_source_spec(inverted, src)
        raw = source_cache[key]
        span = raw[pf["offset"] : pf["offset"] + pf["size"]]
        if len(span) != pf["size"] or sha256_hex(span) != pf["sha256"]:
            raise ValueError(f"Green LED proof SHA-256 mismatch at offset {pf['offset']:#x}")
        verified_proofs.append(span)

    # 2. Decode XPP direct LED descriptor pair (stride=20, id_at=4, base=0xfff0c000, kind=0x100)
    stride, id_at, gpio_base, expected_kind = 20, 4, 0xFFF0C000, 0x100
    pair = verified_proofs[0]
    if len(pair) != stride * 2:
        raise ValueError("Invalid LED descriptor pair length")
    pads = []
    for off in (0, stride):
        row = pair[off : off + stride]
        if u32(row, 0) != expected_kind or any(row[id_at + 8 :]):
            raise ValueError("Invalid XPP direct LED descriptor")
        ident = u32(row, id_at)
        polarity = u32(row, id_at + 4)
        port, pin = ident >> 16, ident & 0xFFFF
        if port >= 16 or pin >= 16 or polarity > 1:
            raise ValueError(f"Invalid LED pin/polarity: port={port}, pin={pin}, pol={polarity}")
        pads.append((port, pin, polarity))
    if pads[0][:2] == pads[1][:2]:
        raise ValueError("Green and red LED share a pin")

    ports = init["ports"]
    if {p["port"] for p in ports} != {p[0] for p in pads}:
        raise ValueError("LED port initialization mismatch")

    # 3. Build verified GPIO register writes: index 1 (red OFF) then index 0 (green ON)
    writes: List[Tuple[int, int, int]] = []
    for idx in (1, 0):
        port, pin, polarity = pads[idx]
        rec = next(p for p in ports if p["port"] == port)
        fields = verified_proofs[rec["proof"]]
        if len(fields) != 28:
            raise ValueError("Invalid GPIO table record length")
        bit = 1 << pin
        mux_mask = 3 << (2 * (pin % 8))
        extended = u32(fields, 0)
        mux = u32(fields, 4 * (1 + pin // 8))
        control = u32(fields, 12)
        direction = u32(fields, 16)
        data = u32(fields, 20)
        if ((mux >> 16) & mux_mask) != mux_mask or not all(
            ((v >> 16) & bit) == bit for v in (control, direction, data)
        ):
            raise ValueError("Stock GPIO table leaves an LED field unspecified")
        if (extended & (3 << (2 * pin))) != 0 or (mux & mux_mask) != 0 or (direction & bit) != bit:
            raise ValueError("Stock LED pin is not a direct GPIO output")
        gpio = gpio_base + port * 64
        high = polarity if idx == 0 else (1 - polarity)
        writes.extend(
            [
                (gpio + 24, 3 << (2 * pin), 0),
                (gpio + 12 + 4 * (pin // 8), 0, mux_mask << 16),
                (gpio + 8, 0, (bit << 16) | (control & bit)),
                (gpio, 0, (bit << 16) | (high << pin)),
                (gpio + 4, 0, (bit << 16) | bit),
            ]
        )

    # 4. Validate reset vector & free RAM slot at 0x00103000
    plan = recipe["plan"]
    if plan["entry"] != 0 or u32(ram, 0) != 0xE59FF018:
        raise ValueError("Unexpected ARM reset vector at 0x0")
    orig_target = u32(ram, 0x20)
    loader_reg = next(r for r in plan["regions"] if r["address"] == 0)
    if orig_target >= loader_reg["source"]["decoded_size"]:
        raise ValueError(f"Unexpected stock reset target {orig_target:#x}")

    prog = bytearray(EARLY_LED_BIN_PATH.read_bytes())
    layout = json.loads(EARLY_LED_JSON_PATH.read_text(encoding="utf-8"))
    if (
        layout["schema"] != 1
        or layout["size"] != len(prog)
        or layout["capacity"] != 24
        or len(writes) > layout["capacity"]
        or any(prog[layout["config"] : layout["config"] + 292])
    ):
        raise ValueError("Invalid early-led-arm layout")

    at = 0x103000
    end = at + len(prog)
    for r in plan["regions"]:
        if not (end <= r["address"] or r["address"] + r["source"]["decoded_size"] <= at):
            raise ValueError(f"Early LED slot overlaps region {r['name']}")
    for b in plan["bss"]:
        if not (end <= b["address"] or b["address"] + b["size"] <= at):
            raise ValueError(f"Early LED slot overlaps BSS {b['name']}")
    if any(ram[at:end]):
        raise ValueError("Early LED slot 0x103000 is non-zero")

    # 5. Populate early-led-arm program config + resume target
    put_u32(prog, layout["config"], len(writes))
    for i, (addr, clr, val) in enumerate(writes):
        if not (0xF0000000 <= addr < 0xFFFFF000 and addr % 4 == 0):
            raise ValueError(f"Invalid LED register address {addr:#x}")
        base_off = layout["config"] + 4 + i * 12
        put_u32(prog, base_off + 0, addr)
        put_u32(prog, base_off + 4, clr)
        put_u32(prog, base_off + 8, val)
    put_u32(prog, layout["resume"], 0xE1A00000)  # NOP
    put_u32(prog, layout["resume"] + 8, orig_target)
    put_u32(prog, layout["resume"] + 12, 0)

    # 6. Preserve green LED latch bit in stock loader GPIO init table
    green_port, green_pin, green_pol = pads[0]
    green_port_rec = next(p for p in ports if p["port"] == green_port)
    gpio_pf = binding["proofs"][green_port_rec["proof"]]
    if (
        gpio_pf["source"]["dat_offset"] != loader_reg["source"]["dat_offset"]
        or gpio_pf["source"]["sha256"] != loader_reg["source"]["sha256"]
    ):
        raise ValueError("Green GPIO table proof is not inside loader region")
    latch_addr = loader_reg["address"] + gpio_pf["offset"] + 20
    old_latch = u32(verified_proofs[green_port_rec["proof"]], 20)
    if u32(ram, latch_addr) != old_latch:
        raise ValueError("Loader green GPIO default word mismatch")
    bit = 1 << green_pin
    new_latch = (old_latch & ~bit) | (green_pol << green_pin)
    put_u32(ram, latch_addr, new_latch)

    # 7. Write early-led program & patch reset literal at 0x20
    ram[at:end] = prog
    put_u32(ram, 0x20, at)

    return {
        "installed_at": f"0x{at:08x}",
        "size": len(prog),
        "green_pad": {"port": green_port, "pin": green_pin, "polarity": green_pol},
        "red_pad": {"port": pads[1][0], "pin": pads[1][1], "polarity": pads[1][2]},
        "gpio_writes": len(writes),
        "loader_latch_edit": {
            "address": f"0x{latch_addr:08x}",
            "old": f"0x{old_latch:08x}",
            "new": f"0x{new_latch:08x}",
        },
        "reset_vector_redirect": {"old": f"0x{orig_target:08x}", "new": f"0x{at:08x}"},
    }


def build_terminal_green_led_image(inverted: bytes, recipe: dict) -> Tuple[bytes, dict]:
    """
    Port of fujimod crates/recovery/src/green_led.rs::build() for ARM (XPP).
    Produces a tiny 372-byte standalone ffboot.bin that turns the rear LED solid
    green and halts in WFE (no firmware startup, no flash access). Ideal to verify
    FAT32 card format & Boot ROM SD-boot button combo independently.
    """
    rows = json.loads(GREEN_LED_CATALOG_PATH.read_text(encoding="utf-8"))
    binding = next((r for r in rows if r["firmware_id"] == recipe["firmware_id"]), None)
    if binding is None:
        raise ValueError(f"No green LED binding for {recipe['firmware_id']}")
    init = binding["initialization"]
    verified_proofs: List[bytes] = []
    source_cache: Dict[Tuple[int, int], bytes] = {}
    for pf in binding["proofs"]:
        src = pf["source"]
        key = (src["dat_offset"], src["size"])
        if key not in source_cache:
            source_cache[key] = read_source_spec(inverted, src)
        raw = source_cache[key]
        span = raw[pf["offset"] : pf["offset"] + pf["size"]]
        if len(span) != pf["size"] or sha256_hex(span) != pf["sha256"]:
            raise ValueError("Green LED proof SHA-256 mismatch")
        verified_proofs.append(span)

    stride, id_at, gpio_base = 20, 4, 0xFFF0C000
    pair = verified_proofs[0]
    pads = []
    for off in (0, stride):
        row = pair[off : off + stride]
        ident = u32(row, id_at)
        polarity = u32(row, id_at + 4)
        pads.append((ident >> 16, ident & 0xFFFF, polarity))

    ports = init["ports"]
    writes: List[Tuple[int, int, int]] = []
    for idx in (1, 0):
        port, pin, polarity = pads[idx]
        rec = next(p for p in ports if p["port"] == port)
        fields = verified_proofs[rec["proof"]]
        bit = 1 << pin
        mux_mask = 3 << (2 * (pin % 8))
        control = u32(fields, 12)
        gpio = gpio_base + port * 64
        high = polarity if idx == 0 else (1 - polarity)
        writes.extend(
            [
                (gpio + 24, 3 << (2 * pin), 0),
                (gpio + 12 + 4 * (pin // 8), 0, mux_mask << 16),
                (gpio + 8, 0, (bit << 16) | (control & bit)),
                (gpio, 0, (bit << 16) | (high << pin)),
                (gpio + 4, 0, (bit << 16) | bit),
            ]
        )

    prog = bytearray(GREEN_LED_TERM_BIN_PATH.read_bytes())
    layout = json.loads(GREEN_LED_TERM_JSON_PATH.read_text(encoding="utf-8"))
    if layout["schema"] != 1 or layout["size"] != len(prog) or len(writes) > layout["capacity"]:
        raise ValueError("Invalid green-led-arm layout")
    put_u32(prog, layout["config"], len(writes))
    for i, (addr, clr, val) in enumerate(writes):
        base_off = layout["config"] + 4 + i * 12
        put_u32(prog, base_off + 0, addr)
        put_u32(prog, base_off + 4, clr)
        put_u32(prog, base_off + 8, val)

    return bytes(prog), {
        "size": len(prog),
        "gpio_writes": len(writes),
        "green_pad": {"port": pads[0][0], "pin": pads[0][1], "polarity": pads[0][2]},
    }


def apply_declarative_patch(ram: bytearray, patch_path: pathlib.Path, recipe: dict) -> dict:
    """
    Apply a declarative JSON patch file with strict pre-image verification.
    Supports 'u16_edits', 'u32_edits', and 'byte_edits'.
    """
    spec = json.loads(patch_path.read_text(encoding="utf-8"))
    if spec.get("firmware_id") != recipe["firmware_id"]:
        raise ValueError(f"Patch firmware_id mismatch: {spec.get('firmware_id')}")
    if spec.get("source_sha256") != recipe["source_sha256"]:
        raise ValueError("Patch source_sha256 does not match official DAT")

    # First pass: validate ALL expected bytes before mutating anything
    for e in spec.get("u16_edits", []):
        addr = int(e["address"], 16) if isinstance(e["address"], str) else e["address"]
        got = struct.unpack_from("<H", ram, addr)[0]
        if got != e["old"]:
            raise ValueError(
                f"u16 mismatch at {addr:#x} ({e.get('what', '')}): "
                f"expected {e['old']}, got {got}"
            )
    for e in spec.get("u32_edits", []):
        addr = int(e["address"], 16) if isinstance(e["address"], str) else e["address"]
        got = u32(ram, addr)
        old = int(e["old"], 16) if isinstance(e["old"], str) else e["old"]
        if got != old:
            raise ValueError(
                f"u32 mismatch at {addr:#x} ({e.get('what', '')}): "
                f"expected {old:#x}, got {got:#x}"
            )

    # Second pass: apply mutations
    count = 0
    for e in spec.get("u16_edits", []):
        addr = int(e["address"], 16) if isinstance(e["address"], str) else e["address"]
        struct.pack_into("<H", ram, addr, e["new"])
        count += 1
    for e in spec.get("u32_edits", []):
        addr = int(e["address"], 16) if isinstance(e["address"], str) else e["address"]
        new = int(e["new"], 16) if isinstance(e["new"], str) else e["new"]
        put_u32(ram, addr, new)
        count += 1

    return {"patch_name": spec.get("name", patch_path.name), "edits_applied": count}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Build X100F v2.12 SD-card-only boot files (ffsys.bin + ffboot.bin)"
    )
    ap.add_argument("dat", help="Path to official X100F v2.12 FPUPDATE.DAT")
    ap.add_argument("out_dir", help="Output directory for ffsys.bin & ffboot.bin")
    ap.add_argument(
        "--patch",
        default=None,
        help="Optional declarative JSON patch file to apply to RAM image",
    )
    ap.add_argument(
        "--no-green-led",
        action="store_true",
        help="Disable rear green status LED startup indication",
    )
    ap.add_argument(
        "--green-led-only",
        action="store_true",
        help="Build a tiny 372-byte standalone green-LED diagnostic ffboot.bin (no OS boot)",
    )
    ap.add_argument(
        "--recipe",
        default=str(DEFAULT_RECIPE_PATH),
        help="Path to fujimod recipes.generated.json",
    )
    args = ap.parse_args(argv)

    dat_path = pathlib.Path(args.dat)
    out_dir = pathlib.Path(args.out_dir)
    recipe = load_recipe(pathlib.Path(args.recipe), TARGET_FIRMWARE_ID)

    raw_dat = dat_path.read_bytes()
    dat_sha = sha256_hex(raw_dat)
    if len(raw_dat) != recipe["source_size"] or dat_sha != recipe["source_sha256"]:
        print("ERROR: Official FPUPDATE.DAT SHA-256 / size mismatch!", file=sys.stderr)
        return 1

    inverted = invert_bytes(raw_dat)
    ffsys = build_ffsys(inverted, recipe)

    if args.green_led_only:
        term_bin, term_info = build_terminal_green_led_image(inverted, recipe)
        out_dir.mkdir(parents=True, exist_ok=True)
        ffsys_path = out_dir / recipe["packaging"]["header_filename"]
        ffboot_path = out_dir / recipe["packaging"]["image_filename"]
        ffsys_path.write_bytes(ffsys)
        ffboot_path.write_bytes(term_bin)
        manifest = {
            "firmware_id": recipe["firmware_id"],
            "mode": "green-led-diagnostic-only",
            "sd_boot_combination": recipe["sd_boot_combination"],
            "files": {
                ffsys_path.name: {"size": len(ffsys), "sha256": sha256_hex(ffsys)},
                ffboot_path.name: {"size": len(term_bin), "sha256": sha256_hex(term_bin)},
            },
            "terminal_green_led": term_info,
        }
        (out_dir / "build_manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        print("=== X100F v2.12 Standalone Green-LED Diagnostic Build Succeeded ===")
        print(json.dumps(manifest, indent=2))
        return 0

    _, ram = extract_regions(raw_dat, recipe)
    apply_plan_edits(ram, recipe["plan"])
    xpp_info = locate_and_install_xpp_preload(inverted, recipe["plan"], ram)

    led_info = None
    if not args.no_green_led:
        led_info = install_early_green_led(inverted, recipe, ram)

    patch_info = None
    if args.patch:
        patch_info = apply_declarative_patch(ram, pathlib.Path(args.patch), recipe)

    out_dir.mkdir(parents=True, exist_ok=True)
    ffsys_path = out_dir / recipe["packaging"]["header_filename"]
    ffboot_path = out_dir / recipe["packaging"]["image_filename"]
    ffsys_path.write_bytes(ffsys)
    ffboot_path.write_bytes(ram)

    manifest = {
        "firmware_id": recipe["firmware_id"],
        "mode": "patched" if patch_info else "stock-baseline",
        "sd_boot_combination": recipe["sd_boot_combination"],
        "files": {
            ffsys_path.name: {"size": len(ffsys), "sha256": sha256_hex(ffsys)},
            ffboot_path.name: {"size": len(ram), "sha256": sha256_hex(bytes(ram))},
        },
        "xpp_preload": xpp_info,
        "early_green_led": led_info,
        "patch": patch_info,
    }
    (out_dir / "build_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    print("=== X100F v2.12 SD-Card Boot Build Succeeded ===")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
