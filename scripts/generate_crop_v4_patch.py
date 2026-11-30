#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Generate declarative JSON patch patches/x100f_v212_crop_v4.json for Fujifilm X100F v2.12:

Builds on all hardware-verified v2/v3 fixes and resolves ALL remaining v3 real-camera bugs:
  1. Fixes post-capture hang, missing SD-card JPEG save, and Playback entry freeze:
     - 0x015c1944 (Stage 0x14 Face Detection): routes Aspect 3 (XPan 6000x2208) into the
       landscape letterbox branch (((w * 3 / 4) - h) / 2 = 1146) instead of 1:1 square
       pillarbox ((2944 - 6000) >> 1 = 0x7ffffa08 unsigned underflow -> HW FD deadlock
       before Stage 0x1A JPEG encode & Stage 0x28 FAT32 SD write).
     - 0x01606078 & 0x016060b4..0x0160611c (Stage 0x13 1024x768 face pyramid & Stage 0x16
       640x480 preview sub-window helper): computes true 2.35:1 (436 / 273) and XPan
       (378 / 235) sub-window heights instead of 16:9 (576) or 1:1 square (768 / 480).
     - 0x015c3dc4..0x015c411c (0x015c3cb4 sensor crop box initializer): sets full sensor
       width and true 2.35:1 / XPan heights in [r4,#0x388/#0x3a0/#0x3a4/#0x3a8/#0x3ac/#0x3b0].
     - 0x0162019c..0x016201cc & 0x016202a8..0x016202d8 (AF / crop coordinate helpers):
       passes full 3:2 reference box (6000x4000 / 4240x2826 / 3008x2005) to 0x00ce536c
       for BOTH Aspect 2 and Aspect 3 instead of 1:1 (h*3/2 = 3312).
     - 0x01606a90..0x01606c18 (Stage 0x19 small YCbCr resizer helper): even landscape
       dimensions (436x186/160, 272x116/100, 176x74/64) for Aspect 2 & Aspect 3 while
       preserving Aspect 0 (4:3).
     - MCU-aligned embedded preview sizes (768x320, 384x160 for 2.35:1; 768x288, 384x144
       for XPan — exact multiples of 16) synchronized across:
         * sec7 TABLE3 HW JPEG whitelist (0x028b7b34..0x028b7b4a, rows 18..21)
         * sec7 TABLE4 preview entries (0x02a9cea4, 0x02a9ced4)
         * sec7 prev2 table (0x02a9d034..0x02a9d042)
         * sec6 TABLE2 preview bitrate rows (0x019c0208..0x019c027a)
  2. Fixes EVF & Hybrid Viewfinder (OVF / ERF / LCD) framing for XPan & 2.35:1:
     - EVF / LiveView Aspect-3 1:1 square stream & window overrides bypassed:
       0x017a8ea8, 0x017aadec, 0x017aae04, 0x017ab124, 0x017ac914,
       0x017af2a4, 0x017af2e8..0x017af2ec, 0x017af514, 0x017b1ae0.
     - OVF static electronic bright frame (0x015a3e98..0x015a3f34): 2.35:1 (332..603, 182..297)
       and XPan (332..603, 190..289).
     - OVF VFP float parallax bright frame (0x0158ab50..0x0158b3e0): updates all 5 aspect
       branches to full 3:2 width with vertical scale 0.64f (2.35:1) and 0.552f (XPan).
"""

import json
import pathlib
import struct

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
RAM_PATH = PROJECT_ROOT / "firmware" / "unpacked" / "x100f_v212_ram_stock.bin"
PATCH_OUT = PROJECT_ROOT / "patches" / "x100f_v212_crop_v4.json"
SOURCE_SHA256 = "c0d4c31985aaf793e060924fbfdfbd7cf205a27986cda43c1806688e01523f89"


def arm_movw(rd: int, imm16: int) -> int:
    assert 0 <= rd <= 15 and 0 <= imm16 <= 0xFFFF
    return 0xE3000000 | (rd << 12) | ((imm16 & 0xF000) << 4) | (imm16 & 0xFFF)


def main() -> int:
    ram = RAM_PATH.read_bytes()
    u16_edits = []
    u32_edits = []
    seen_bytes = {}

    def mark_bytes(addr: int, size: int, what: str) -> None:
        for b in range(addr, addr + size):
            if b in seen_bytes:
                raise AssertionError(
                    f"Overlapping edit at 0x{b:08x}: '{what}' collides with '{seen_bytes[b]}'"
                )
            seen_bytes[b] = what

    def edit_u16(addr: int, expected: int, new: int, what: str) -> None:
        got = struct.unpack_from("<H", ram, addr)[0]
        assert got == expected, f"u16 mismatch at 0x{addr:08x} ({what}): got {got}, expected {expected}"
        if new != expected:
            mark_bytes(addr, 2, what)
            u16_edits.append({"address": f"0x{addr:08x}", "old": expected, "new": new, "what": what})

    def edit_u32(addr: int, expected: int, new: int, what: str) -> None:
        got = struct.unpack_from("<I", ram, addr)[0]
        assert got == expected, f"u32 mismatch at 0x{addr:08x} ({what}): got 0x{got:08x}, expected 0x{expected:08x}"
        if new != expected:
            mark_bytes(addr, 4, what)
            u32_edits.append(
                {
                    "address": f"0x{addr:08x}",
                    "old": f"0x{expected:08x}",
                    "new": f"0x{new:08x}",
                    "what": what,
                }
            )

    def edit_u32_seq(base: int, old_vals: tuple, new_vals: tuple, label: str) -> None:
        assert len(old_vals) == len(new_vals), f"Length mismatch for {label}"
        for i, (ov, nv) in enumerate(zip(old_vals, new_vals)):
            edit_u32(base + i * 4, ov, nv, f"{label}[{i}]")

    stock_wh = {
        (0, 0): (6000, 4000), (0, 1): (6000, 4000), (0, 2): (6000, 3376), (0, 3): (4000, 4000),
        (1, 0): (4240, 2832), (1, 1): (4240, 2832), (1, 2): (4240, 2384), (1, 3): (2832, 2832),
        (2, 0): (3008, 2000), (2, 1): (3008, 2000), (2, 2): (3008, 1688), (2, 3): (2000, 2000),
    }
    new_wh = {
        (0, 0): (5328, 4000), (0, 1): (6000, 4000), (0, 2): (6000, 2560), (0, 3): (6000, 2208),
        (1, 0): (3776, 2832), (1, 1): (4240, 2832), (1, 2): (4240, 1808), (1, 3): (4240, 1568),
        (2, 0): (2672, 2000), (2, 1): (3008, 2000), (2, 2): (3008, 1280), (2, 3): (3008, 1104),
    }

    # =========================================================================
    # 1. section-5 WIDTH (0x00f3c164) & HEIGHT (0x00f3c86c)
    # =========================================================================
    for sz in (0, 1, 2):
        for asp in (0, 2, 3):
            ow, oh = stock_wh[(sz, asp)]
            nw, nh = new_wh[(sz, asp)]
            edit_u32(0x00F3C164 + (sz * 4 + asp) * 4, ow, nw, f"sec5 WIDTH[sz={sz}][asp={asp}]")
            edit_u32(0x00F3C86C + (sz * 4 + asp) * 4, oh, nh, f"sec5 HEIGHT[sz={sz}][asp={asp}]")

    # =========================================================================
    # 2. section-6 TABLE1 (0x018afd40)
    # =========================================================================
    for row_idx in range(24):
        addr = 0x018AFD40 + row_idx * 8
        sz, flag, asp, pad, w, h = struct.unpack_from("<BBBBHH", ram, addr)
        assert pad == 0 and (w, h) == stock_wh[(sz, asp)]
        nw, nh = new_wh[(sz, asp)]
        edit_u16(addr + 4, w, nw, f"sec6 TABLE1[row={row_idx} sz={sz} asp={asp}] w")
        edit_u16(addr + 6, h, nh, f"sec6 TABLE1[row={row_idx} sz={sz} asp={asp}] h")

    # =========================================================================
    # 3. section-6 TABLE2 (0x019bfc00 main L/M/S + 0x019c0200 preview tail)
    # =========================================================================
    for row_idx in range(48):
        addr = 0x019BFC00 + row_idx * 16
        asp = row_idx // 12
        sz = (row_idx % 6) // 2
        w, h = struct.unpack_from("<HH", ram, addr + 8)
        assert (w, h) == stock_wh[(sz, asp)]
        nw, nh = new_wh[(sz, asp)]
        edit_u16(addr + 8, w, nw, f"sec6 TABLE2[row={row_idx} sz={sz} asp={asp}] w")
        edit_u16(addr + 10, h, nh, f"sec6 TABLE2[row={row_idx} sz={sz} asp={asp}] h")

    # Preview rows in TABLE2 tail (MCU-aligned multiples of 16!)
    for addr, (ow, oh), (nw, nh), tag in [
        (0x019C0200, (768, 432), (768, 320), "sec6 TABLE2 prev asp2 full A"),
        (0x019C0210, (768, 432), (768, 320), "sec6 TABLE2 prev asp2 full B"),
        (0x019C0220, (384, 216), (384, 160), "sec6 TABLE2 prev asp2 half A"),
        (0x019C0230, (384, 216), (384, 160), "sec6 TABLE2 prev asp2 half B"),
        (0x019C0240, (480, 480), (768, 288), "sec6 TABLE2 prev asp3 full A"),
        (0x019C0250, (480, 480), (768, 288), "sec6 TABLE2 prev asp3 full B"),
        (0x019C0260, (240, 240), (384, 144), "sec6 TABLE2 prev asp3 half A"),
        (0x019C0270, (240, 240), (384, 144), "sec6 TABLE2 prev asp3 half B"),
    ]:
        edit_u16(addr + 8, ow, nw, f"{tag} w")
        edit_u16(addr + 10, oh, nh, f"{tag} h")

    # =========================================================================
    # 4. section-7 TABLE3 HW JPEG Whitelist (0x028b7ae0 L/M/S + 0x028b7b34 previews)
    # =========================================================================
    for addr, sz, asp in [
        (0x028B7AE0, 0, 2), (0x028B7AE6, 1, 2), (0x028B7AEC, 2, 2),
        (0x028B7AF2, 0, 3), (0x028B7AF8, 1, 3), (0x028B7AFE, 2, 3),
    ]:
        ow, oh = stock_wh[(sz, asp)]
        nw, nh = new_wh[(sz, asp)]
        edit_u16(addr + 0, ow, nw, f"sec7 TABLE3[sz={sz} asp={asp}] w")
        edit_u16(addr + 2, oh, nh, f"sec7 TABLE3[sz={sz} asp={asp}] h")

    # Preview rows 18..21 in sec7 TABLE3 whitelist (prevents 0x028b6918/0x028b6b28 b . hang!)
    for addr, (ow, oh), (nw, nh), tag in [
        (0x028B7B34, (768, 432), (768, 320), "sec7 TABLE3[row=18 prev asp2 full]"),
        (0x028B7B3A, (384, 216), (384, 160), "sec7 TABLE3[row=19 prev asp2 half]"),
        (0x028B7B40, (480, 480), (768, 288), "sec7 TABLE3[row=20 prev asp3 full]"),
        (0x028B7B46, (240, 240), (384, 144), "sec7 TABLE3[row=21 prev asp3 half]"),
    ]:
        edit_u16(addr + 0, ow, nw, f"{tag} w")
        edit_u16(addr + 2, oh, nh, f"{tag} h")

    # =========================================================================
    # 5. section-7 TABLE4 (0x02a9ce80 / 0x02a9ceb0) & preview pairs (0x02a9d034)
    #    Synced to MCU-aligned (768, 320)/(384, 160) & (768, 288)/(384, 144)
    # =========================================================================
    for base, asp, (opw, oph), (npw, nph), oq16, nq16 in [
        (0x02A9CE80, 2, (768, 432), (768, 320), 0x0001C71C, 0x0002599A),
        (0x02A9CEB0, 3, (480, 480), (768, 288), 0x00010000, 0x0002B555),
    ]:
        for sz in (0, 1, 2):
            a = base + sz * 12
            ow, oh = stock_wh[(sz, asp)]
            nw, nh = new_wh[(sz, asp)]
            edit_u16(a + 0, ow, nw, f"sec7 TABLE4[sz={sz} asp={asp}] w")
            edit_u16(a + 2, oh, nh, f"sec7 TABLE4[sz={sz} asp={asp}] h")
            edit_u32(a + 8, oq16, nq16, f"sec7 TABLE4[sz={sz} asp={asp}] ratio_q16")
        pa = base + 3 * 12
        edit_u16(pa + 0, opw, npw, f"sec7 TABLE4[prev asp={asp}] w")
        edit_u16(pa + 2, oph, nph, f"sec7 TABLE4[prev asp={asp}] h")
        edit_u32(pa + 8, oq16, nq16, f"sec7 TABLE4[prev asp={asp}] ratio_q16")

    for off, old_v, new_v, tag in [
        (0x02A9D034, 768, 768, "prev2 asp2 w"),
        (0x02A9D036, 432, 320, "prev2 asp2 h"),
        (0x02A9D038, 384, 384, "prev2 asp2 half_w"),
        (0x02A9D03A, 216, 160, "prev2 asp2 half_h"),
        (0x02A9D03C, 480, 768, "prev2 asp3 w"),
        (0x02A9D03E, 480, 288, "prev2 asp3 h"),
        (0x02A9D040, 240, 384, "prev2 asp3 half_w"),
        (0x02A9D042, 240, 144, "prev2 asp3 half_h"),
    ]:
        edit_u16(off, old_v, new_v, tag)

    # =========================================================================
    # 6. Auxiliary display/postview/AF tables (disp16, Table A, Table D, Table E)
    # =========================================================================
    def patch_disp_u16(addr: int, old_vals: tuple, new_vals: tuple, label: str) -> None:
        for i in range(16):
            edit_u16(addr + i * 2, old_vals[i], new_vals[i], f"disp16 {label}[{i}]")

    patch_disp_u16(
        0x018AD5D8,
        (0, 0, 720, 480, 0, 37, 720, 405, 720, 480, 1024, 0, 0, 0, 0, 0),
        (0, 0, 720, 480, 0, 87, 720, 306, 720, 480, 1024, 0, 0, 0, 0, 0),
        "720x480_asp2",
    )
    patch_disp_u16(
        0x018AD5F8,
        (0, 0, 720, 480, 120, 0, 480, 480, 720, 480, 1024, 0, 0, 0, 0, 0),
        (0, 0, 720, 480, 0, 107, 720, 266, 720, 480, 1024, 0, 0, 0, 0, 0),
        "720x480_asp3",
    )
    patch_disp_u16(
        0x018AD658,
        (0, 43, 1024, 682, 0, 96, 1024, 576, 1024, 682, 1024, 0, 0, 0, 0, 0),
        (0, 43, 1024, 682, 0, 166, 1024, 436, 1024, 682, 1024, 0, 0, 0, 0, 0),
        "EVF_asp2",
    )
    patch_disp_u16(
        0x018AD678,
        (127, 0, 866, 768, 128, 0, 768, 768, 769, 682, 1024, 0, 170, 0, 0, 0),
        (0, 43, 1024, 682, 0, 195, 1024, 378, 1024, 682, 1024, 0, 0, 0, 0, 0),
        "EVF_asp3",
    )
    patch_disp_u16(
        0x018AD6D8,
        (0, 60, 640, 360, 0, 60, 640, 360, 640, 360, 640, 0, 0, 0, 60, 0),
        (0, 104, 640, 272, 0, 104, 640, 272, 640, 272, 640, 0, 0, 0, 104, 0),
        "LCD640_asp2",
    )
    patch_disp_u16(
        0x018AD6F8,
        (80, 0, 480, 480, 80, 0, 480, 480, 480, 480, 640, 0, 80, 0, 0, 0),
        (0, 122, 640, 236, 0, 122, 640, 236, 640, 236, 640, 0, 0, 0, 122, 0),
        "LCD640_asp3",
    )

    # Table A (0x00f4303c)
    edit_u32_seq(0x00F430AC, (720, 480, 720, 480, 0, 0, 37, 38, 0, 0, 720, 405, 0, 37), (720, 480, 720, 480, 0, 0, 87, 87, 0, 0, 720, 306, 0, 87), "TableA_LCD720_asp2")
    edit_u32_seq(0x00F430E4, (720, 480, 720, 480, 0, 0, 0, 0, 120, 120, 480, 480, 120, 0), (720, 480, 720, 480, 0, 0, 107, 107, 0, 0, 720, 266, 0, 107), "TableA_LCD720_asp3")
    edit_u32_seq(0x00F4318C, (1024, 768, 1024, 682, 0, 43, 53, 53, 0, 0, 1024, 576, 0, 96), (1024, 768, 1024, 682, 0, 43, 123, 123, 0, 0, 1024, 436, 0, 166), "TableA_EVF_asp2")
    edit_u32_seq(0x00F431C4, (1024, 768, 866, 768, 127, 0, 0, 0, 1, 97, 768, 768, 128, 0), (1024, 768, 1024, 682, 0, 43, 152, 152, 0, 0, 1024, 378, 0, 195), "TableA_EVF_asp3")
    edit_u32_seq(0x00F4326C, (1024, 768, 864, 576, 80, 96, 45, 45, 0, 0, 864, 486, 80, 141), (1024, 768, 864, 576, 80, 96, 104, 104, 0, 0, 864, 368, 80, 200), "TableA_EVFsmall_asp2")
    edit_u32_seq(0x00F432A4, (1024, 768, 729, 648, 188, 60, 0, 0, 0, 81, 648, 648, 188, 60), (1024, 768, 864, 576, 80, 96, 128, 128, 0, 0, 864, 320, 80, 224), "TableA_EVFsmall_asp3")

    # Table D (0x018ad1e8)
    edit_u32_seq(0x018AD208, (0, 60, 640, 360), (0, 104, 640, 272), "TableD_g0_asp2")
    edit_u32_seq(0x018AD218, (107, 27, 426, 426), (0, 122, 640, 236), "TableD_g0_asp3")
    edit_u32_seq(0x018AD248, (0, 37, 720, 405), (0, 87, 720, 306), "TableD_LCD720_asp2")
    edit_u32_seq(0x018AD258, (120, 0, 480, 480), (0, 107, 720, 266), "TableD_LCD720_asp3")
    edit_u32_seq(0x018AD288, (0, 96, 1024, 576), (0, 166, 1024, 436), "TableD_EVF_asp2")
    edit_u32_seq(0x018AD298, (128, 0, 768, 768), (0, 195, 1024, 378), "TableD_EVF_asp3")
    edit_u32_seq(0x018AD2C8, (80, 141, 864, 486), (80, 200, 864, 368), "TableD_EVFsmall_asp2")
    edit_u32_seq(0x018AD2D8, (188, 60, 648, 648), (80, 224, 864, 320), "TableD_EVFsmall_asp3")
    edit_u32_seq(0x018AD308, (0, 60, 640, 360), (0, 104, 640, 272), "TableD_g4_asp2")
    edit_u32_seq(0x018AD318, (80, 0, 480, 480), (0, 122, 640, 236), "TableD_g4_asp3")

    # Table E (0x019bf2b4, postview/quick-review)
    edit_u32_seq(0x019BF30C, (720, 480, 3, 2, 0, 37, 0, 38, 720, 405, 0), (720, 480, 3, 2, 0, 87, 0, 87, 720, 306, 0), "TableE_LCD720_asp2")
    edit_u32_seq(0x019BF338, (720, 480, 3, 2, 120, 0, 120, 0, 480, 480, 0), (720, 480, 3, 2, 0, 107, 0, 107, 720, 266, 0), "TableE_LCD720_asp3")
    edit_u32_seq(0x019BF3BC, (1024, 768, 4, 3, 0, 96, 0, 96, 1024, 576, 0), (1024, 768, 4, 3, 0, 166, 0, 166, 1024, 436, 0), "TableE_EVF_asp2")
    edit_u32_seq(0x019BF3E8, (1024, 768, 4, 3, 128, 0, 128, 0, 768, 768, 0), (1024, 768, 4, 3, 0, 195, 0, 195, 1024, 378, 0), "TableE_EVF_asp3")
    edit_u32_seq(0x019BF46C, (1024, 768, 4, 3, 80, 141, 80, 141, 864, 486, 0), (1024, 768, 4, 3, 80, 200, 80, 200, 864, 368, 0), "TableE_EVFsmall_asp2")
    edit_u32_seq(0x019BF498, (1024, 768, 4, 3, 188, 60, 188, 60, 648, 648, 1), (1024, 768, 4, 3, 80, 224, 80, 224, 864, 320, 1), "TableE_EVFsmall_asp3")

    # =========================================================================
    # 7. REC-MODE LIVEVIEW HARDWARE WINDOW CROP TABLES (0x019c90cc / 0x019c942c / 0x019c9744)
    # =========================================================================
    edit_u32_seq(0x019C9450, (0, 0, 720, 480, 37, 38, 0, 0, 0), (0, 0, 720, 480, 87, 87, 0, 0, 0), "LV_Norm_LCD_235")
    edit_u32_seq(0x019C9498, (0, 0, 720, 480, 0, 0, 120, 120, 0), (0, 0, 720, 480, 107, 107, 0, 0, 0), "LV_Norm_LCD_xpan")
    edit_u32_seq(0x019C954C, (0, 43, 1024, 682, 53, 53, 0, 0, 0), (0, 43, 1024, 682, 123, 123, 0, 0, 0), "LV_Norm_EVF_235")
    edit_u32_seq(0x019C9594, (127, 0, 866, 768, 0, 0, 1, 97, 0), (0, 43, 1024, 682, 152, 152, 0, 0, 0), "LV_Norm_EVF_xpan")
    edit_u32_seq(0x019C9648, (720, 568, 304, 200, 16, 16, 2, 2, 0), (720, 568, 304, 200, 36, 36, 2, 2, 0), "LV_Norm_ERF_235")
    edit_u32_seq(0x019C9690, (720, 568, 304, 200, 0, 0, 52, 52, 0), (720, 568, 304, 200, 45, 45, 2, 2, 0), "LV_Norm_ERF_xpan")

    edit_u32_seq(0x019C90F0, (0, 0, 720, 480, 37, 38, 0, 0, 0), (0, 0, 720, 480, 87, 87, 0, 0, 0), "LV_Small_LCD_235")
    edit_u32_seq(0x019C9138, (0, 0, 720, 480, 0, 0, 120, 120, 0), (0, 0, 720, 480, 107, 107, 0, 0, 0), "LV_Small_LCD_xpan")
    edit_u32_seq(0x019C91EC, (80, 96, 864, 576, 45, 45, 0, 0, 0), (80, 96, 864, 576, 104, 104, 0, 0, 0), "LV_Small_EVF_235")
    edit_u32_seq(0x019C9234, (188, 60, 729, 648, 0, 0, 0, 81, 0), (80, 96, 864, 576, 128, 128, 0, 0, 0), "LV_Small_EVF_xpan")
    edit_u32_seq(0x019C92E8, (80, 96, 864, 576, 45, 45, 0, 0, 0), (80, 96, 864, 576, 104, 104, 0, 0, 0), "LV_Small_dev2_235")
    edit_u32_seq(0x019C9330, (80, 96, 864, 576, 0, 0, 144, 144, 0), (80, 96, 864, 576, 128, 128, 0, 0, 0), "LV_Small_dev2_xpan")

    edit_u32_seq(0x019C9768, (0, 0, 720, 480, 108, 108, 40, 208, 0), (0, 0, 720, 480, 140, 140, 40, 208, 0), "LV_Split_LCD_235")
    edit_u32_seq(0x019C97B0, (0, 0, 720, 480, 83, 83, 119, 287, 0), (0, 0, 720, 480, 153, 153, 40, 208, 0), "LV_Split_LCD_xpan")
    edit_u32_seq(0x019C9864, (0, 43, 1024, 682, 152, 152, 56, 296, 0), (0, 43, 1024, 682, 198, 198, 56, 296, 0), "LV_Split_EVF1_235")
    edit_u32_seq(0x019C98AC, (0, 43, 1024, 682, 117, 117, 168, 408, 0), (0, 43, 1024, 682, 217, 217, 56, 296, 0), "LV_Split_EVF1_xpan")
    edit_u32_seq(0x019C9960, (0, 43, 1024, 682, 152, 152, 56, 296, 0), (0, 43, 1024, 682, 198, 198, 56, 296, 0), "LV_Split_EVF2_235")
    edit_u32_seq(0x019C99A8, (0, 43, 1024, 682, 117, 117, 168, 408, 0), (0, 43, 1024, 682, 217, 217, 56, 296, 0), "LV_Split_EVF2_xpan")

    # =========================================================================
    # 8. section-5 ARM32 aspect math (0x00cde4ac..0x00cdec78)
    # =========================================================================
    edit_u32(0x00CDE4AC, 0xE3A0C001, 0xE3A0C018, "asp3 den: mov ip, #24 (65:24)")
    edit_u32(0x00CDE4B0, 0xE1A0200C, 0xE3A02041, "asp3 num: mov r2, #65 (65:24)")
    edit_u32(0x00CDE4B8, 0xE3A0C009, 0xE3A0C014, "asp2 den: mov ip, #20 (47:20)")
    edit_u32(0x00CDE4BC, 0xE3A02010, 0xE3A0202F, "asp2 num: mov r2, #47 (47:20)")

    edit_u32(0x00CDE744, 0x1A000007, 0xEA000007, "asp3 full width A: b 0x00cde768")
    edit_u32(0x00CDEC78, 0x1AFFFF45, 0xEAFFFF45, "asp3 full width B: b 0x00cde994")

    for base_addr, tag in ((0x00CDE84C, "A"), (0x00CDEA78, "B")):
        edit_u32(base_addr + 0x00, 0xE0801180, 0xE3A0306D, f"asp2 scale {tag}: mov r3, #109")
        edit_u32(base_addr + 0x04, 0xE281300F, 0xE0010390, f"asp2 scale {tag}: mul r1, r0, r3")
        edit_u32(base_addr + 0x08, 0xE3510000, 0xE2811080, f"asp2 scale {tag}: add r1, r1, #128")
        edit_u32(base_addr + 0x0C, 0xB1A01003, 0xE1A01441, f"asp2 scale {tag}: mov r1, r1, asr #8")
        edit_u32(base_addr + 0x10, 0xE1A01241, 0xE1A00000, f"asp2 scale {tag}: nop")

    fixed_asp3_seq = (
        0xE59423AC,  # ldr r2, [r4, #0x3ac]
        0xE59433A4,  # ldr r3, [r4, #0x3a4]
        0xE0633002,  # rsb r3, r3, r2
        0xE0203A90,  # mla r0, r0, r10, r3
        0xE3A030BD,  # mov r3, #189
        0xE0010390,  # mul r1, r0, r3
        0xE2811C01,  # add r1, r1, #256
        0xE1A014C1,  # mov r1, r1, asr #9
        0xE1A00000,  # nop
    )
    old_asp3_A = (
        0xE1A00080, 0xE3053556, 0xE3453555, 0xE0C32093, 0xE0431FC0,
        0xE59423AC, 0xE59433A4, 0xE0633002, 0xE0213A91,
    )
    old_asp3_B = (
        0xE1A00080, 0xE3053556, 0xE3453555, 0xE0C31093, 0xE0430FC0,
        0xE59423AC, 0xE59433A4, 0xE0632002, 0xE0212A90,
    )
    edit_u32_seq(0x00CDE7A4, old_asp3_A, fixed_asp3_seq, "asp3_fixed_A")
    edit_u32_seq(0x00CDE9D0, old_asp3_B, fixed_asp3_seq, "asp3_fixed_B")

    # =========================================================================
    # 9. section-6 Resizer / Capture Pipeline Fixes (v3 verified + v4 Stage 13..28 fixes)
    # =========================================================================
    # --- v3 verified Resizer fixes ---
    edit_u32(0x015C5DD8, 0x1A000012, 0xEA000012, "A1a RSZ stride: b 0x015c5e28")
    edit_u32(0x015C5F80, 0x03A00002, 0x03A00000, "A1b RSZ mode0: moveq r0, #0")
    edit_u32(0x015C5FAC, 0x03A00002, 0x03A00001, "A1b RSZ mode1: moveq r0, #1")
    edit_u32(0x015C5FEC, 0x05904388, 0xE5904384, "A1c sensor ref: ldr r4, [r0, #0x384]")
    edit_u32(0x015C5FF0, 0x15904384, 0xE1A00000, "A1c sensor ref: nop")
    edit_u32(0x015C6F5C, 0x1A000004, 0xEA000004, "sec6 coord scale: b 0x015c6f74")
    edit_u32(0x015D1C48, 0xE3510002, 0xE3510003, "A2 1/4-res buf: cmp r1, #3")
    edit_u32(0x015D1D08, 0x015D1D60, 0x015D1D30, "A2 1/4-res box: asp3 -> 0x015d1d30")
    edit_u32(0x015D21E4, 0xE3510002, 0xE3510003, "A3 1/4-res buf2: cmp r1, #3")

    edit_u32(0x015E1924, 0x1A000007, 0xEA000007, "A4 sec6 asp3 full width: b 0x015e1948")
    old_a4_asp3 = (
        0xE1A00080, 0xE3053556, 0xE3453555, 0xE0C31093, 0xE0430FC0, 0xE51B3050,
        0xE59323AC, 0xE59333A4, 0xE0632002, 0xE0272890, 0xE0877FA7, 0xE1A070C7,
    )
    new_a4_asp3 = (
        0xE51B3050,  # ldr r3, [fp, #-0x50]
        0xE59323AC,  # ldr r2, [r3, #0x3ac]
        0xE59333A4,  # ldr r3, [r3, #0x3a4]
        0xE0632002,  # rsb r2, r3, r2
        0xE0202890,  # mla r0, r0, r8, r2
        0xE3A030BD,  # mov r3, #189
        0xE0070390,  # mul r7, r0, r3
        0xE2877C02,  # add r7, r7, #512
        0xE1A07547,  # mov r7, r7, asr #10
        0xE1A00000,  # nop
        0xE1A00000,  # nop
        0xE1A00000,  # nop
    )
    edit_u32_seq(0x015E1998, old_a4_asp3, new_a4_asp3, "A4_sec6_asp3_halfh")

    old_a4_asp2 = (0xE0807180, 0xE287301F, 0xE3570000, 0xB1A07003, 0xE1A072C7)
    new_a4_asp2 = (
        0xE3A0306D,  # mov r3, #109
        0xE0070390,  # mul r7, r0, r3
        0xE2877C01,  # add r7, r7, #256
        0xE1A074C7,  # mov r7, r7, asr #9
        0xE1A00000,  # nop
    )
    edit_u32_seq(0x015E1A54, old_a4_asp2, new_a4_asp2, "A4_sec6_asp2_halfh")

    edit_u32(0x0161A83C, 0x030139AC, 0x030139B0, "A5 width ref: movweq r3, #0x19b0")
    edit_u32(0x0161A8CC, 0x1A000007, 0xEA000007, "A5 width scale: b 0x0161a8f0")

    # --- NEW v4.1: Stage 0x14 (0x015c18f4) Hardware Face Detection Deadlock Fix ---
    edit_u32(
        0x015C1944,
        0x1A000011,
        0xEA000011,
        "v4 Stage14 FD letterbox: b 0x015c1990 (prevents 0x7ffffa08 underflow hang)",
    )

    # --- NEW v4.2: Stage 0x13 & 0x16 Sub-Window Helper (0x01606024) ---
    edit_u32(
        0x01606078,
        0x0A00000A,
        0xE1A00000,
        "v4 Stage16 640x480 subwin: nop (asp3 uses dynamic w*h/W = 235 instead of 480)",
    )
    old_16060b4 = (
        0xE3570002, 0x0A000004, 0xE3570003, 0x0A00000F, 0xE3570001, 0x1A000010,
        0xEA000004, 0xE5916010, 0xE1A060A6, 0xE086C186, 0xE1A0022C, 0xEA00000E,
        0xE5916010, 0xE1A060A6, 0xE1A0C086, 0xE30A3AAB, 0xE34A3AAA, 0xE08C2C93,
        0xE1A000AC, 0xEA000006, 0xE5916014, 0xE1A00006, 0xEA000003, 0xE5916010,
        0xE1A060A6, 0xE086C086, 0xE1A0012C,
    )
    new_16060b4 = (
        0xE5916010,  # 0x016060b4: ldr r6, [r1, #0x10]
        0xE1A060A6,  # 0x016060b8: mov r6, r6, lsr #1
        0xE3570002,  # 0x016060bc: cmp r7, #2
        0x0A000004,  # 0x016060c0: beq 0x016060d8 (asp2 -> 2.35:1)
        0xE3570003,  # 0x016060c4: cmp r7, #3
        0x0A000007,  # 0x016060c8: beq 0x016060ec (asp3 -> XPan)
        0xE3570001,  # 0x016060cc: cmp r7, #1
        0x0A00000A,  # 0x016060d0: beq 0x01606100 (asp1 -> 3:2)
        0xEA00000F,  # 0x016060d4: b   0x01606118 (asp0 -> 4:3)
        0xE3A0306D,  # 0x016060d8: mov r3, #109
        0xE00C0396,  # 0x016060dc: mul ip, r6, r3
        0xE28CC080,  # 0x016060e0: add ip, ip, #128
        0xE1A0042C,  # 0x016060e4: mov r0, ip, lsr #8
        0xEA00000C,  # 0x016060e8: b   0x01606120
        0xE3A030BD,  # 0x016060ec: mov r3, #189
        0xE00C0396,  # 0x016060f0: mul ip, r6, r3
        0xE28CCC01,  # 0x016060f4: add ip, ip, #256
        0xE1A004AC,  # 0x016060f8: mov r0, ip, lsr #9
        0xEA000007,  # 0x016060fc: b   0x01606120
        0xE1A0C086,  # 0x01606100: mov ip, r6, lsl #1
        0xE30A3AAB,  # 0x01606104: movw r3, #0xaaab
        0xE34A3AAA,  # 0x01606108: movt r3, #0xaaaa
        0xE08C2C93,  # 0x0160610c: umull r2, ip, r3, ip
        0xE1A000AC,  # 0x01606110: mov r0, ip, lsr #1
        0xEA000001,  # 0x01606114: b   0x01606120
        0xE086C086,  # 0x01606118: add ip, r6, r6, lsl #1
        0xE1A0012C,  # 0x0160611c: mov r0, ip, lsr #2
    )
    edit_u32_seq(0x016060B4, old_16060b4, new_16060b4, "v4_Stage13_subwin_1024x768")

    # --- NEW v4.3: Sensor Crop Box Initializer (0x015c3cb4: B1, B2, B3) ---
    old_b1 = (
        0xE3530001, 0x1A000005, 0xE1A03088, 0xE3059556, 0xE3459555, 0xE0C90399,
        0xE0499FC3, 0xEA00000C, 0xE3530002, 0x1A000005, 0xE0889188, 0xE289300F,
        0xE3590000, 0xB1A09003, 0xE1A09249, 0xEA000004,
    )
    new_b1 = (
        0xE3530002,  # 0x015c3dc4: cmp r3, #2
        0x3A00000D,  # 0x015c3dc8: bcc 0x015c3e04 (asp0/asp1 -> r8*2/3)
        0x03A0306D,  # 0x015c3dcc: moveq r3, #109
        0x13A030BD,  # 0x015c3dd0: movne r3, #189
        0xE0090398,  # 0x015c3dd4: mul r9, r8, r3
        0x02899080,  # 0x015c3dd8: addeq r9, r9, #128
        0x12899C01,  # 0x015c3ddc: addne r9, r9, #256
        0x01A09449,  # 0x015c3de0: moveq r9, r9, asr #8
        0x11A094C9,  # 0x015c3de4: movne r9, r9, asr #9
        0xEA00000A,  # 0x015c3de8: b 0x015c3e18
        0xE1A00000,  # 0x015c3dec: nop
        0xE1A00000,  # 0x015c3df0: nop
        0xE1A00000,  # 0x015c3df4: nop
        0xE1A00000,  # 0x015c3df8: nop
        0xE1A00000,  # 0x015c3dfc: nop
        0xE1A00000,  # 0x015c3e00: nop
    )
    edit_u32_seq(0x015C3DC4, old_b1, new_b1, "v4_sensor_crop_B1")

    old_b2 = (
        0xE3530001, 0x1A000005, 0xE1A03080, 0xE305C556, 0xE345C555, 0xE0CC239C,
        0xE04CCFC3, 0xEA0000F4, 0xE3530002, 0x1A000005, 0xE080C180, 0xE28C300F,
        0xE35C0000, 0xB1A0C003, 0xE1A0C24C, 0xEA0000EC,
    )
    new_b2 = (
        0xE3530002,  # 0x015c3e30: cmp r3, #2
        0x3A00000D,  # 0x015c3e34: bcc 0x015c3e70 (asp0/asp1 -> r0*2/3 & full width)
        0x03A0206D,  # 0x015c3e38: moveq r2, #109
        0x13A020BD,  # 0x015c3e3c: movne r2, #189
        0xE00C0290,  # 0x015c3e40: mul ip, r0, r2
        0x028CC080,  # 0x015c3e44: addeq ip, ip, #128
        0x128CCC01,  # 0x015c3e48: addne ip, ip, #256
        0x01A0C44C,  # 0x015c3e4c: moveq ip, ip, asr #8
        0x11A0C4CC,  # 0x015c3e50: movne ip, ip, asr #9
        0xEA0000F2,  # 0x015c3e54: b 0x015c4224
        0xE1A00000,  # 0x015c3e58: nop
        0xE1A00000,  # 0x015c3e5c: nop
        0xE1A00000,  # 0x015c3e60: nop
        0xE1A00000,  # 0x015c3e64: nop
        0xE1A00000,  # 0x015c3e68: nop
        0xEA0000EC,  # 0x015c3e6c: b 0x015c4224 (kept)
    )
    edit_u32_seq(0x015C3E30, old_b2, new_b2, "v4_sensor_crop_B2")

    old_b3 = (
        0xE3530001, 0x1A000005, 0xE1A0208C, 0xE30A3AAB, 0xE34A3AAA, 0xE083E293,
        0xE1A030A3, 0xEA00005A, 0xE3530002, 0x008C318C, 0x01A03223, 0x0A000056,
    )
    new_b3 = (
        0xE3530002,  # 0x015c40f0: cmp r3, #2
        0x3A000009,  # 0x015c40f4: bcc 0x015c4120 (asp0/asp1 -> ip*2/3 & full width)
        0x03A0206D,  # 0x015c40f8: moveq r2, #109
        0x13A020BD,  # 0x015c40fc: movne r2, #189
        0xE003029C,  # 0x015c4100: mul r3, ip, r2
        0x02833080,  # 0x015c4104: addeq r3, r3, #128
        0x12833C01,  # 0x015c4108: addne r3, r3, #256
        0x01A03423,  # 0x015c410c: moveq r3, r3, lsr #8
        0x11A034A3,  # 0x015c4110: movne r3, r3, lsr #9
        0xEA000058,  # 0x015c4114: b 0x015c427c
        0xE1A00000,  # 0x015c4118: nop
        0xE1A00000,  # 0x015c411c: nop
    )
    edit_u32_seq(0x015C40F0, old_b3, new_b3, "v4_sensor_crop_B3")

    # --- NEW v4.4: AF / Crop Coordinate Helpers (0x0162017c & 0x01620288) ---
    edit_u32(0x0162019C, 0x1A000005, 0xEA000005, "v4 AF crop X: b 0x016201b8 (asp3 full width)")
    edit_u32(0x016201C4, 0x1A000009, 0x3A000009, "v4 AF crop X: bcc 0x016201f0 (asp2 & asp3 -> w*2/3)")
    edit_u32(0x016201CC, 0xE3A01002, 0xE1A01004, "v4 AF crop X: mov r1, r4")

    edit_u32(0x016202A8, 0x1A000005, 0xEA000005, "v4 AF crop Y: b 0x016202c4 (asp3 full width)")
    edit_u32(0x016202D0, 0x1A000009, 0x3A000009, "v4 AF crop Y: bcc 0x016202fc (asp2 & asp3 -> w*2/3)")
    edit_u32(0x016202D8, 0xE3A01002, 0xE1A01004, "v4 AF crop Y: mov r1, r4")

    # --- NEW v4.5: Stage 0x19 Small YCbCr Resizer Helper (0x01606a48) ---
    # Case r0=3, r2=1 (w=436): asp2 -> 436x186, asp3 -> 436x160, asp0 -> 436x326
    edit_u32(0x01606A90, 0xE3A030F5, 0xE3A030BA, "v4 Stage19 436 asp2: mov r3, #186")
    edit_u32_seq(
        0x01606AA4,
        (0x03002146, 0x05832000, 0x059B3004, 0x05832000, 0x13A02F6D, 0x15832000, 0x13003146, 0x159BC004, 0x158C3000),
        (0xE3A02F6D, 0xE5832000, 0x03A030A0, 0x13003146, 0xE59BC004, 0xE58C3000, 0xE1A00000, 0xE1A00000, 0xE1A00000),
        "v4_Stage19_436_asp3_asp0",
    )
    # Case r0=3, r2=0 (w=272): asp2 -> 272x116, asp3 -> 272x100, asp0 -> 272x204
    edit_u32(0x01606AFC, 0xE3A03099, 0xE3A03074, "v4 Stage19 272a asp2: mov r3, #116")
    edit_u32_seq(
        0x01606B10,
        (0x03A020CC, 0x05832000, 0x059B3004, 0x05832000, 0x13A02E11, 0x15832000, 0x13A030CC, 0x159BC004, 0x158C3000),
        (0xE3A02E11, 0xE5832000, 0x03A03064, 0x13A030CC, 0xE59BC004, 0xE58C3000, 0xE1A00000, 0xE1A00000, 0xE1A00000),
        "v4_Stage19_272a_asp3_asp0",
    )
    # Case r0=5 (w=176): asp2 -> 176x74, asp3 -> 176x64, asp0 -> 176x132
    edit_u32(0x01606B70, 0xE3A03063, 0xE3A0304A, "v4 Stage19 176 asp2: mov r3, #74")
    edit_u32_seq(
        0x01606B84,
        (0x03A02084, 0x05832000, 0x059B3004, 0x05832000, 0x13A020B0, 0x15832000, 0x13A03084, 0x159BC004, 0x158C3000),
        (0xE3A020B0, 0xE5832000, 0x03A03040, 0x13A03084, 0xE59BC004, 0xE58C3000, 0xE1A00000, 0xE1A00000, 0xE1A00000),
        "v4_Stage19_176_asp3_asp0",
    )
    # Case r0=2 (w=272): asp2 -> 272x116, asp3 -> 272x100, asp0 -> 272x204
    edit_u32(0x01606BE4, 0xE3A03099, 0xE3A03074, "v4 Stage19 272b asp2: mov r3, #116")
    edit_u32_seq(
        0x01606BF8,
        (0x03A020CC, 0x05832000, 0x059B3004, 0x05832000, 0x13A02E11, 0x15832000, 0x13A030CC, 0x159BC004, 0x158C3000),
        (0xE3A02E11, 0xE5832000, 0x03A03064, 0x13A030CC, 0xE59BC004, 0xE58C3000, 0xE1A00000, 0xE1A00000, 0xE1A00000),
        "v4_Stage19_272b_asp3_asp0",
    )

    # =========================================================================
    # 10. NEW v4.6: EVF / LiveView / OVF Hybrid Viewfinder Fixes
    # =========================================================================
    # 10a. Bypass all Aspect-3 (1:1 narrow square stream) overrides in 0x017a8db0..0x017b1b00
    edit_u32(0x017A8EA8, 0x0A00005A, 0xE1A00000, "v4 LV stream: nop (asp3 uses full 3:2 LV stream)")
    edit_u32(0x017AADEC, 0x03A00005, 0x03A00004, "v4 LV mode8: moveq r0, #4 (landscape row 4)")
    edit_u32(0x017AAE04, 0x0A000005, 0xE1A00000, "v4 LV movie: nop (movie uses 16:9 row 6)")
    edit_u32(0x017AB124, 0x1A000023, 0xEA000023, "v4 EVF stream: b 0x017ab1b8 (bypass EVF 769/648 1:1 crop)")
    edit_u32(0x017AC914, 0x0A000004, 0xE1A00000, "v4 EVF +0xe98: nop (asp3 uses 1024x682 / 720x480)")
    edit_u32(0x017AF2A4, 0x0A000036, 0xE1A00000, "v4 LV2 stream: nop (bypass 866x768 1:1 branch)")
    edit_u32(0x017AF2E8, 0x03A07000, 0xE1A00000, "v4 LV2 flagA: nop")
    edit_u32(0x017AF2EC, 0x0A00001A, 0xE1A00000, "v4 LV2 flagB: nop")
    edit_u32(0x017AF514, 0x1A00000B, 0xEA00000B, "v4 LV coord: b 0x017af548 (bypass 1:1 h*4/3)")
    edit_u32(0x017B1AE0, 0x0A000001, 0xE1A00000, "v4 LV is_1to1: nop (return 0 for asp3)")

    # 10b. OVF static electronic bright frame (0x015a3e2c..0x015a3f4c)
    edit_u32(0x015A3E98, 0x0300313B, 0x03003129, "v4 OVF static asp2 y_bot=297 (0x129)")
    edit_u32(0x015A3F34, 0xE3A010A4, 0xE3A010B6, "v4 OVF static asp2 y_top=182 (0xb6)")
    edit_u32(0x015A3EE8, 0xE300316E, 0xE300314C, "v4 OVF static asp3 x_left=332 (0x14c)")
    edit_u32(0x015A3EF0, 0xE3003239, 0xE300325B, "v4 OVF static asp3 x_right=603 (0x25b)")
    edit_u32(0x015A3EF8, 0xE3A0308A, 0xE3A030BE, "v4 OVF static asp3 y_top=190 (0xbe)")
    edit_u32(0x015A3F00, 0xE3003155, 0xE3003121, "v4 OVF static asp3 y_bot=289 (0x121)")

    # 10c. OVF VFP float parallax bright frame (0x0158ab38..0x0158b3e0)
    # Site 1 (0x0158ab50..0x0158ab78)
    edit_u32_seq(
        0x0158AB50,
        (
            0xE3530002, 0x1A000004, 0xEDDF7ADF, 0xED1B7A21, 0xEE677A27, 0xE51B2088,
            0xEA000003, 0xE3530003, 0xED5B7A21, 0x0E172A90, 0x151B2088,
        ),
        (
            0xE51B2088,  # ldr r2, [fp, #-0x88]
            0xED5B7A21,  # vldr s15, [fp, #-0x84]
            0xE3530002,  # cmp r3, #2
            0x3A000006,  # bcc 0x0158ab7c
            0x030D370A,  # movweq r3, #0xd70a
            0x03433F23,  # movteq r3, #0x3f23 (0.64f)
            0x13043FDF,  # movwne r3, #0x4fdf
            0x13433F0D,  # movtne r3, #0x3f0d (0.552f)
            0xEE073A10,  # vmov s14, r3
            0xEE677A27,  # vmul.f32 s15, s14, s15
            0xE1A00000,  # nop
        ),
        "v4_OVF_parallax_site1",
    )
    # Site 2 (0x0158abe8..0x0158ac10)
    edit_u32_seq(
        0x0158ABE8,
        (
            0xE3530002, 0x1A000004, 0xEDDF7AB9, 0xED1B7A0D, 0xEE677A27, 0xE51B2038,
            0xEA000003, 0xE3530003, 0xED5B7A0D, 0x0E172A90, 0x151B2038,
        ),
        (
            0xE51B2038,  # ldr r2, [fp, #-0x38]
            0xED5B7A0D,  # vldr s15, [fp, #-0x34]
            0xE3530002,  # cmp r3, #2
            0x3A000006,  # bcc 0x0158ac14
            0x030D370A,  # movweq r3, #0xd70a
            0x03433F23,  # movteq r3, #0x3f23 (0.64f)
            0x13043FDF,  # movwne r3, #0x4fdf
            0x13433F0D,  # movtne r3, #0x3f0d (0.552f)
            0xEE073A10,  # vmov s14, r3
            0xEE677A27,  # vmul.f32 s15, s14, s15
            0xE1A00000,  # nop
        ),
        "v4_OVF_parallax_site2",
    )
    # Site 3 (0x0158ac7c, 0x0158ace8, 0x0158acf8..0x0158ad10)
    edit_u32(0x0158AC7C, 0x1A00001D, 0xEA00001D, "v4 OVF parallax site3: b 0x0158acf8")
    edit_u32(0x0158ACE8, 0xED9F7A7B, 0xEE07CA10, "v4 OVF parallax site3: vmov s14, ip")
    edit_u32_seq(
        0x0158ACF8,
        (0xE3520003, 0x1A000011, 0xE24B102C, 0xE0812203, 0xED525A16, 0xE2432001, 0xE0812202),
        (
            0xE3520002,  # cmp r2, #2
            0x3A000011,  # bcc 0x0158ad48
            0x030DC70A,  # movweq ip, #0xd70a
            0x0343CF23,  # movteq ip, #0x3f23 (0.64f)
            0x1304CFDF,  # movwne ip, #0x4fdf
            0x1343CF0D,  # movtne ip, #0x3f0d (0.552f)
            0xEAFFFFDA,  # b 0x0158ac80
        ),
        "v4_OVF_parallax_site3_disp",
    )
    # Site 4 (0x0158af4c, 0x0158af50, 0x0158afbc..0x0158afd4)
    edit_u32(0x0158AF4C, 0x1A00001A, 0xEA00001A, "v4 OVF parallax site4: b 0x0158afbc")
    edit_u32(0x0158AF50, 0xED1F9A1F, 0xEE093A10, "v4 OVF parallax site4: vmov s18, r3")
    edit_u32_seq(
        0x0158AFBC,
        (0xE3530003, 0x1A000016, 0xE51B3084, 0xE24B00EC, 0xE51B1080, 0xE1A02003, 0xEBFFFD96),
        (
            0xE3530002,  # cmp r3, #2
            0x3A000016,  # bcc 0x0158b020
            0x030D370A,  # movweq r3, #0xd70a
            0x03433F23,  # movteq r3, #0x3f23 (0.64f)
            0x13043FDF,  # movwne r3, #0x4fdf
            0x13433F0D,  # movtne r3, #0x3f0d (0.552f)
            0xEAFFFFDD,  # b 0x0158af50
        ),
        "v4_OVF_parallax_site4_disp",
    )
    # Site 5 (0x0158b20c, 0x0158b214, 0x0158b290..0x0158b2a8)
    edit_u32(0x0158B20C, 0x1A00001F, 0xEA00001F, "v4 OVF parallax site5: b 0x0158b290")
    edit_u32(0x0158B214, 0xED9F9A71, 0xEE093A10, "v4 OVF parallax site5: vmov s18, r3")
    edit_u32_seq(
        0x0158B290,
        (0xE3530003, 0x1A00001A, 0xEEB87AC7, 0xE24B00EC, 0xE3A01000, 0xE34414FA, 0xEE172A10),
        (
            0xE3530002,  # cmp r3, #2
            0x3A00001A,  # bcc 0x0158b304
            0x030D370A,  # movweq r3, #0xd70a
            0x03433F23,  # movteq r3, #0x3f23 (0.64f)
            0x13043FDF,  # movwne r3, #0x4fdf
            0x13433F0D,  # movtne r3, #0x3f0d (0.552f)
            0xEAFFFFD8,  # b 0x0158b210
        ),
        "v4_OVF_parallax_site5_disp",
    )
    # Also update literal pool floats 0x0158aedc & 0x0158b3e0 (0.84551281f -> 0.64f)
    edit_u32(0x0158AEDC, 0x3F587387, 0x3F23D70A, "v4 OVF literal1: 0.64f (2.35:1)")
    edit_u32(0x0158B3E0, 0x3F587387, 0x3F23D70A, "v4 OVF literal2: 0.64f (2.35:1)")

    # =========================================================================
    # 11. Sync all 3 section-6 PTP L/M/S switches (0x0147b788, 0x0147dda4, 0x01482850)
    # =========================================================================
    edit_u32(0x0147B78C, 0xE3A02ED3, arm_movw(2, 2560), "PTP1 L asp2 h=2560")
    edit_u32(0x0147B7A8, 0xE3A01EFA, arm_movw(1, 6000), "PTP1 L asp3 w=6000")
    edit_u32(0x0147B7AC, 0xE1A02001, arm_movw(2, 2208), "PTP1 L asp3 h=2208")
    edit_u32(0x0147B830, 0xE3A02E95, arm_movw(2, 1808), "PTP1 M asp2 h=1808")
    edit_u32(0x0147B84C, 0xE3A01EB1, arm_movw(1, 4240), "PTP1 M asp3 w=4240")
    edit_u32(0x0147B850, 0xE1A02001, arm_movw(2, 1568), "PTP1 M asp3 h=1568")
    edit_u32(0x0147B8D4, 0xE3002698, arm_movw(2, 1280), "PTP1 S asp2 h=1280")
    edit_u32(0x0147B8F0, 0xE3A01E7D, arm_movw(1, 3008), "PTP1 S asp3 w=3008")
    edit_u32(0x0147B8F4, 0xE1A02001, arm_movw(2, 1104), "PTP1 S asp3 h=1104")

    edit_u32(0x0147DDA8, 0xE3A02ED3, arm_movw(2, 2560), "PTP2 L asp2 h=2560")
    edit_u32(0x0147DDC0, 0xE3A01EFA, arm_movw(1, 6000), "PTP2 L asp3 w=6000")
    edit_u32(0x0147DDC4, 0xE1A02001, arm_movw(2, 2208), "PTP2 L asp3 h=2208")
    edit_u32(0x0147DDFC, 0xE3A02E95, arm_movw(2, 1808), "PTP2 M asp2 h=1808")
    edit_u32(0x0147DE14, 0xE3A01EB1, arm_movw(1, 4240), "PTP2 M asp3 w=4240")
    edit_u32(0x0147DE18, 0xE1A02001, arm_movw(2, 1568), "PTP2 M asp3 h=1568")
    edit_u32(0x0147DE50, 0xE3002698, arm_movw(2, 1280), "PTP2 S asp2 h=1280")
    edit_u32(0x0147DE68, 0xE3A01E7D, arm_movw(1, 3008), "PTP2 S asp3 w=3008")
    edit_u32(0x0147DE6C, 0xE1A02001, arm_movw(2, 1104), "PTP2 S asp3 h=1104")

    edit_u32(0x01482854, 0xE3002698, arm_movw(2, 1280), "PTP3 S asp2 h=1280")
    edit_u32(0x0148287C, 0xE3A01E7D, arm_movw(1, 3008), "PTP3 S asp3 w=3008")
    edit_u32(0x01482880, 0xE1A02001, arm_movw(2, 1104), "PTP3 S asp3 h=1104")
    edit_u32(0x014828D8, 0xE3A02E95, arm_movw(2, 1808), "PTP3 M asp2 h=1808")
    edit_u32(0x01482900, 0xE3A01EB1, arm_movw(1, 4240), "PTP3 M asp3 w=4240")
    edit_u32(0x01482904, 0xE1A02001, arm_movw(2, 1568), "PTP3 M asp3 h=1568")
    edit_u32(0x0148295C, 0xE3A02ED3, arm_movw(2, 2560), "PTP3 L asp2 h=2560")
    edit_u32(0x01482984, 0xE3A01EFA, arm_movw(1, 6000), "PTP3 L asp3 w=6000")
    edit_u32(0x01482988, 0xE1A02001, arm_movw(2, 2208), "PTP3 L asp3 h=2208")

    patch = {
        "name": "x100f-v212-crop-235-xpan-v4",
        "firmware_id": "x100f-212",
        "source_sha256": SOURCE_SHA256,
        "description": (
            "PoC v4: Fixes post-capture hang, missing SD-card JPEG save, Playback freeze "
            "(Stage 0x13/0x14/0x16/0x19 + 0x015c3cb4 + 0x0162017c/0x01620288 + MCU-aligned "
            "768x320/768x288 preview whitelist in 0x028b7ac8), AND fixes EVF + OVF hybrid "
            "viewfinder framing (EVF 1:1 stream overrides bypassed + OVF static & VFP "
            "parallax bright frames updated for 2.35:1 and XPan). Pure SD-card RAM boot."
        ),
        "u16_edits": u16_edits,
        "u32_edits": u32_edits,
    }
    PATCH_OUT.parent.mkdir(parents=True, exist_ok=True)
    PATCH_OUT.write_text(json.dumps(patch, indent=2), encoding="utf-8")
    print(f"Generated {PATCH_OUT}: {len(u16_edits)} u16_edits, {len(u32_edits)} u32_edits.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
