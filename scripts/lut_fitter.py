#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Fujifilm X100F (v2.12 / X-Processor Pro) Hardware ISP .cube 3D LUT Fitter.

Fits any standard sRGB `.cube` 3D LUT onto the X100F's 4-stage hardware ISP
color pipeline (evaluated at zero CPU/latency cost in live EVF/LCD & JPEG):
  - Stage 1: 3x3 Color Correction Matrix (s13 fixed-point, /1024)
  - Stage 2: 28-point Independent R / G / B Cubic Bezier Tone Curves (14-bit)
  - Stage 3: 2x2 YCbCr Chroma Matrix (s13 fixed-point, /256)
  - Stage 4: 5-Band Luminance-Dependent Saturation Curves (slope + gain)
  - Stage 5: Bypassed to identity (OFF) so stock Fuji selective hue shifts do
             not contaminate the fitted custom LUT.

`numpy` and `scipy` are imported lazily ONLY when `fit_cube_to_x100f_hw()` is
invoked, so aspect-ratio-only builds work with Python standard library alone.
"""

import pathlib
import struct

# ---------------------------------------------------------------------------
# Verified X100F v2.12 RAM & ISP Hook Addresses
# ---------------------------------------------------------------------------
ACTIVE_CUSTOM_SLOT_ADDR = 0x0112307D  # u8 Prop 0x26 live bank: 0=C1..6=C7, 7=BASE

HOOK_SITES = {
    "mat3x3":   (0x014E07F8, 0xE92D4FF0),  # push {r4-r10, fp, lr} ; r0=out, r1=ctx
    "lv_curve": (0x014DEAF0, 0xE92D4810),  # push {r4, fp, lr}     ; r0=ctx, r1=lv
    "st_curve": (0x014E1388, 0xE92D4830),  # push {r4, r5, fp, lr} ; r0=ctx, r1=st
    "chroma2":  (0x014DC758, 0xE92D4BF0),  # push {r4-r9, fp, lr}  ; r0=ctx, r1=ch
    "luma5":    (0x014DCF94, 0xE92D4870),  # push {r4-r6, fp, lr}  ; r0=ctx, r1=ch
    "hue_off":  (0x014DD20C, 0xE92D4FF0),  # push {r4-r10, fp, lr} ; r0=ctx, r1=ch
}
HUE_IDENTITY_TARGET = 0x014DD238

SLOT_NAME_TO_ID = {
    "C1": 0,
    "C2": 1,
    "C3": 2,
    "C4": 3,
    "C5": 4,
    "C6": 5,
    "C7": 6,
    "BASE": 7,
}

FSIM_NAME_TO_CTX52 = {
    "STD": 0,
    "PROVIA": 0,
    "VELVIA": 4,
    "ASTIA": 5,
    "PRONEGSTD": 6,
    "PRO_NEG_STD": 6,
    "PRONEGHI": 7,
    "PRO_NEG_HI": 7,
    "CLASSICCHROME": 8,
    "CLASSIC_CHROME": 8,
}

ENTRY_SIZE = 0x100  # 256 bytes: 224B HW regs (Stages 1..4) + 32B UTF-16LE display name

# ---------------------------------------------------------------------------
# Stock X-Processor Pro PROVIA baseline (reference for sRGB <-> raw inversion)
# ---------------------------------------------------------------------------
STOCK_PROVIA_BRIGHT_WORDS = [
    0x02FE026C, 0x0362033E, 0x037C0374, 0x037E037E, 0x036A0372, 0x034E0356,
    0x03240340, 0x03000312, 0x02D602DC, 0x02A002C8, 0x0200022E,
]
STOCK_PROVIA_MAT_WORDS = [
    0x1FA90409, 0x0000004E, 0x04831FB8, 0x00001FC5, 0x1EED004C, 0x000004C7,
]
STOCK_PROVIA_CURVE_WORDS = [
    0x00C50000, 0x047203BB, 0x066B056D, 0x099C076D, 0x0DF50BE8, 0x15971291, 0x1DC2185F,
    0x253F21C8, 0x2B6528A9, 0x30092DAF, 0x336B31C2, 0x38DA36A2, 0x3CD83ADE, 0x3FFF3E9A,
]
STOCK_PROVIA_CHROMA_WORDS = [0x1FD60434, 0x006F0577]
STOCK_PROVIA_LUMA_BOUNDS_WORD = 0xE6C08040
STOCK_PROVIA_LUMA_BANDS_WORDS = [
    0x00D00080, 0x00E00040, 0x01000000, 0x013007C0, 0x01DC0700,
]
BRIGHT_WIDTHS = [64, 64, 128, 256, 512, 1024, 2048]
CURVE_WIDTHS = [64, 64, 128, 256, 512, 512, 512, 1024, 1024]
BOUNDS_4 = (64, 128, 192, 230)


def _signed_bits(v, bits):
    mask = (1 << bits) - 1
    v &= mask
    if v & (1 << (bits - 1)):
        v -= (1 << bits)
    return v


def _require_scientific_deps():
    try:
        import numpy as np
        from scipy.interpolate import CubicSpline
        from scipy.optimize import least_squares
        return np, CubicSpline, least_squares
    except ImportError as exc:
        raise ImportError(
            "Fitting .cube 3D LUTs requires numpy and scipy.\n"
            "Install them with: pip install -r requirements-lut.txt\n"
            "(Aspect-ratio-only builds do NOT require numpy/scipy.)"
        ) from exc


def pack_entry_256(slot_id, fsim_id, hw, display_name, flags=0x001F):
    """
    Pack a 256-byte (0x100) CustomFilterEntry using pure Python (no numpy needed):
      +0x00..0x03 (  4 B): u8 slot_id, u8 fsim_id, u16 flags (bit0..4 = Stages 1..5)
      +0x04..0x15 ( 18 B): 3x3 Color Matrix (9x s16)
      +0x16..0x1D (  8 B): 2x2 Chroma Matrix (4x s16)
      +0x1E..0x21 (  4 B): 4x u8 Luma band boundaries
      +0x22..0x35 ( 20 B): 5x (s16 slope, u16 gain) Luma-Chroma bands
      +0x36..0x37 (  2 B): reserved (0, 0)
      +0x38..0xDF (168 B): 3x28 u16 Bezier tone curves (R, G, B)
      +0xE0..0xFF ( 32 B): null-terminated UTF-16LE display name (max 15 chars)
    """
    buf = bytearray()
    buf.extend(struct.pack("<BBH", int(slot_id) & 0xFF, int(fsim_id) & 0xFF, int(flags) & 0xFFFF))

    for row in hw["matrix"]:
        for v in row:
            buf.extend(struct.pack("<h", int(v)))

    for v in hw["chroma"]:
        buf.extend(struct.pack("<h", int(v)))

    buf.extend(struct.pack("<4B", *[int(v) & 0xFF for v in hw["bounds"]]))

    bands = hw["bands"]
    for i in range(5):
        buf.extend(struct.pack("<hH", int(bands[i][0]), int(bands[i][1]) & 0x3FF))

    buf.extend(struct.pack("<BB", 0, 0))

    curves = hw["curves"]
    for ch in range(3):
        for v in curves[ch]:
            buf.extend(struct.pack("<H", int(v) & 0x3FFF))
    assert len(buf) == 0xE0

    name_u16 = str(display_name)[:15].encode("utf-16-le") + b"\x00\x00"
    assert len(name_u16) <= 32
    buf.extend(name_u16.ljust(32, b"\x00"))
    assert len(buf) == ENTRY_SIZE
    return bytes(buf)


def fit_cube_to_x100f_hw(cube_path):
    """
    Fit a standard sRGB `.cube` 3D LUT onto X100F hardware ISP registers.

    Returns:
      (hw_dict, metrics_dict) where `hw_dict` contains plain Python lists
      (JSON-serializable) for matrix, curves, chroma, bounds, and bands.
    """
    np, CubicSpline, least_squares = _require_scientific_deps()

    def decode_stock_provia():
        bright = []
        for w in STOCK_PROVIA_BRIGHT_WORDS:
            bright.append(w & 8191)
            bright.append((w >> 16) & 8191)
        mat = np.zeros((3, 3), dtype=np.int32)
        for row in range(3):
            w0 = STOCK_PROVIA_MAT_WORDS[row * 2]
            w1 = STOCK_PROVIA_MAT_WORDS[row * 2 + 1]
            mat[row, 0] = _signed_bits(w0, 13)
            mat[row, 1] = _signed_bits(w0 >> 16, 13)
            mat[row, 2] = _signed_bits(w1, 13)
        curve = []
        for w in STOCK_PROVIA_CURVE_WORDS:
            curve.append(w & 16383)
            curve.append((w >> 16) & 16383)
        chroma = np.array([
            _signed_bits(STOCK_PROVIA_CHROMA_WORDS[0], 13),
            _signed_bits(STOCK_PROVIA_CHROMA_WORDS[0] >> 16, 13),
            _signed_bits(STOCK_PROVIA_CHROMA_WORDS[1], 13),
            _signed_bits(STOCK_PROVIA_CHROMA_WORDS[1] >> 16, 13),
        ], dtype=np.int32)
        bounds = np.array([(STOCK_PROVIA_LUMA_BOUNDS_WORD >> (8 * i)) & 255 for i in range(4)], dtype=np.int32)
        bands = np.array([(_signed_bits(w, 11), (w >> 16) & 1023) for w in STOCK_PROVIA_LUMA_BANDS_WORDS], dtype=np.int32)
        return {
            "bright": np.array(bright, dtype=np.int32),
            "matrix": mat,
            "curves": np.array([curve, curve, curve], dtype=np.int32),
            "chroma": chroma,
            "bounds": bounds,
            "bands": bands,
        }

    def build_bezier_lut_int(points, widths):
        lut = np.empty(4096, dtype=np.int64)
        start = 0
        for k, width in enumerate(widths):
            xs = np.arange(start, min(start + width, 4096), dtype=np.int64)
            t = ((xs - start) << 9) // width
            u = 512 - t
            p0 = int(points[3 * k])
            p1 = int(points[3 * k + 1])
            p2 = int(points[3 * k + 2])
            p3 = int(points[3 * k + 3])
            lut[start : start + len(xs)] = (
                u * u * u * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t * t * t * p3 + (1 << 26)
            ) >> 27
            start += width
        return lut.astype(np.int32)

    def build_bezier_basis(widths):
        n_pts = 3 * len(widths) + 1
        B = np.zeros((4096, n_pts), dtype=np.float64)
        start = 0
        for k, width in enumerate(widths):
            end = min(start + width, 4096)
            t = np.arange(0, end - start, dtype=np.float64) / float(width)
            u = 1.0 - t
            B[start:end, 3 * k + 0] = u * u * u
            B[start:end, 3 * k + 1] = 3.0 * u * u * t
            B[start:end, 3 * k + 2] = 3.0 * u * t * t
            B[start:end, 3 * k + 3] = t * t * t
            start += width
        return B

    def ycbcr_to_srgb(ycbcr):
        Y = ycbcr[..., 0]
        Cb = ycbcr[..., 1] - 128.0
        Cr = ycbcr[..., 2] - 128.0
        R = Y + 1.402 * Cr
        G = Y - 0.344136 * Cb - 0.714136 * Cr
        B = Y + 1.772 * Cb
        return np.clip(np.stack([R, G, B], axis=-1) / 255.0, 0.0, 1.0)

    def film_develop_int(w_rgb, params):
        w = np.clip(w_rgb.astype(np.int32), 0, 16383)
        gain_lut = build_bezier_lut_int(params["bright"], BRIGHT_WIDTHS)
        curve_luts = [build_bezier_lut_int(params["curves"][c], CURVE_WIDTHS) for c in range(3)]
        mat = params["matrix"]
        c0, c1, c2, c3 = [int(v) for v in params["chroma"]]
        bounds = params["bounds"]
        bands = params["bands"]

        b = (3 * (w[..., 0] >> 2) + 7 * (w[..., 1] >> 2) + 6 * (w[..., 2] >> 2)) >> 4
        gain = gain_lut[b]
        x0 = np.minimum((w[..., 0] * gain) >> 11, 4095)
        x1 = np.minimum((w[..., 1] * gain) >> 11, 4095)
        x2 = np.minimum((w[..., 2] * gain) >> 11, 4095)

        rgb = []
        for ch in range(3):
            m = mat[ch]
            val = (((int(m[0]) * x0) >> 7) + ((int(m[1]) * x1) >> 7) + ((int(m[2]) * x2) >> 7) + 4) >> 3
            rgb.append(curve_luts[ch][np.clip(val, 0, 4095)] >> 6)
        r, g, bl = rgb[0], rgb[1], rgb[2]

        y = (((306 * r) >> 7) + ((601 * g) >> 7) + ((117 * bl) >> 7) + 4) >> 3
        cb = np.clip(((((c2 * (bl - y)) >> 8) + ((c3 * (r - y)) >> 8)) * 578) >> 10, -512, 511)
        cr = np.clip(((((c0 * (r - y)) >> 8) + ((c1 * (bl - y)) >> 8)) * 730) >> 10, -512, 511)

        band_idx = np.zeros_like(y)
        for bnd in bounds:
            band_idx += (int(bnd) <= y).astype(np.int32)
        f = bands[band_idx, 1] + ((bands[band_idx, 0] * y) >> 8)
        cb_out = np.clip(128 + ((cb * f + 512) >> 10), 0, 255)
        cr_out = np.clip(128 + ((cr * f + 512) >> 10), 0, 255)
        ycbcr = np.stack([y, cb_out, cr_out], axis=-1).astype(np.uint8)
        return ycbcr_to_srgb(ycbcr.astype(np.float64))

    def srgb_to_lab(rgb):
        rgb = np.clip(rgb.astype(np.float64), 0.0, 1.0)
        lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
        X = lin[..., 0] * 0.4124564 + lin[..., 1] * 0.3575761 + lin[..., 2] * 0.1804375
        Y = lin[..., 0] * 0.2126729 + lin[..., 1] * 0.7151522 + lin[..., 2] * 0.0721750
        Z = lin[..., 0] * 0.0193339 + lin[..., 1] * 0.1191920 + lin[..., 2] * 0.9503041
        x, y, z = X / 0.95047, Y / 1.00000, Z / 1.08883
        eps, kappa = 216.0 / 24389.0, 24389.0 / 27.0
        fx = np.where(x > eps, np.cbrt(x), (kappa * x + 16.0) / 116.0)
        fy = np.where(y > eps, np.cbrt(y), (kappa * y + 16.0) / 116.0)
        fz = np.where(z > eps, np.cbrt(z), (kappa * z + 16.0) / 116.0)
        return np.stack([116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)], axis=-1)

    def delta_e_2000(lab1, lab2):
        L1, a1, b1 = lab1[..., 0], lab1[..., 1], lab1[..., 2]
        L2, a2, b2 = lab2[..., 0], lab2[..., 1], lab2[..., 2]
        C1 = np.sqrt(a1 * a1 + b1 * b1)
        C2 = np.sqrt(a2 * a2 + b2 * b2)
        Cbar = 0.5 * (C1 + C2)
        Cbar7 = Cbar ** 7
        G = 0.5 * (1.0 - np.sqrt(Cbar7 / (Cbar7 + 25.0 ** 7)))
        a1p, a2p = (1.0 + G) * a1, (1.0 + G) * a2
        C1p = np.sqrt(a1p * a1p + b1 * b1)
        C2p = np.sqrt(a2p * a2p + b2 * b2)
        h1p = np.degrees(np.arctan2(b1, a1p)) % 360.0
        h2p = np.degrees(np.arctan2(b2, a2p)) % 360.0
        dLp, dCp = L2 - L1, C2p - C1p
        dhp = h2p - h1p
        dhp = np.where(dhp > 180.0, dhp - 360.0, np.where(dhp < -180.0, dhp + 360.0, dhp))
        dhp = np.where((C1p * C2p) == 0.0, 0.0, dhp)
        dHp = 2.0 * np.sqrt(C1p * C2p) * np.sin(np.radians(0.5 * dhp))
        Lbarp, Cbarp = 0.5 * (L1 + L2), 0.5 * (C1p + C2p)
        hsum, hdiff = h1p + h2p, np.abs(h1p - h2p)
        hbarp = np.where(
            (C1p * C2p) == 0.0, hsum,
            np.where(hdiff <= 180.0, 0.5 * hsum, np.where(hsum < 360.0, 0.5 * (hsum + 360.0), 0.5 * (hsum - 360.0))),
        )
        T = (
            1.0
            - 0.17 * np.cos(np.radians(hbarp - 30.0))
            + 0.24 * np.cos(np.radians(2.0 * hbarp))
            + 0.32 * np.cos(np.radians(3.0 * hbarp + 6.0))
            - 0.20 * np.cos(np.radians(4.0 * hbarp - 63.0))
        )
        dtheta = 30.0 * np.exp(-(((hbarp - 275.0) / 25.0) ** 2))
        Cbarp7 = Cbarp ** 7
        RC = 2.0 * np.sqrt(Cbarp7 / (Cbarp7 + 25.0 ** 7))
        L50 = (Lbarp - 50.0) ** 2
        SL = 1.0 + (0.015 * L50) / np.sqrt(20.0 + L50)
        SC = 1.0 + 0.045 * Cbarp
        SH = 1.0 + 0.015 * Cbarp * T
        RT = -np.sin(np.radians(2.0 * dtheta)) * RC
        return np.sqrt((dLp / SL) ** 2 + (dCp / SC) ** 2 + (dHp / SH) ** 2 + RT * (dCp / SC) * (dHp / SH))

    def parse_cube(path):
        size = None
        vals = []
        with pathlib.Path(path).open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                if s.startswith(("TITLE", "DOMAIN_MIN", "DOMAIN_MAX")):
                    continue
                if s.startswith("LUT_3D_SIZE"):
                    size = int(s.split()[1])
                    continue
                parts = s.split()
                if len(parts) == 3:
                    vals.append((float(parts[0]), float(parts[1]), float(parts[2])))
        arr = np.array(vals, dtype=np.float32)
        if size is None or len(arr) != size ** 3:
            raise ValueError(f"Invalid or unsupported .cube 3D LUT file: {path}")
        return arr.reshape((size, size, size, 3)).transpose(2, 1, 0, 3)

    def apply_cube_trilinear(rgb_float, lut):
        N = lut.shape[0]
        scaled = np.clip(rgb_float, 0.0, 1.0).astype(np.float32) * (N - 1)
        i0 = np.clip(np.floor(scaled).astype(np.int32), 0, N - 2)
        f = scaled - i0
        r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
        fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
        c00 = lut[r0, g0, b0] * (1 - fr) + lut[r0 + 1, g0, b0] * fr
        c10 = lut[r0, g0 + 1, b0] * (1 - fr) + lut[r0 + 1, g0 + 1, b0] * fr
        c01 = lut[r0, g0, b0 + 1] * (1 - fr) + lut[r0 + 1, g0, b0 + 1] * fr
        c11 = lut[r0, g0 + 1, b0 + 1] * (1 - fr) + lut[r0 + 1, g0 + 1, b0 + 1] * fr
        c0 = c00 * (1 - fg) + c10 * fg
        c1 = c01 * (1 - fg) + c11 * fg
        return np.clip(c0 * (1 - fb) + c1 * fb, 0.0, 1.0)

    lut = parse_cube(cube_path)
    provia = decode_stock_provia()
    B_CURVE = build_bezier_basis(CURVE_WIDTHS)
    KNOT_XS = np.array([0, 16, 32, 64, 128, 256, 448, 704, 1024, 1472, 2048, 2752, 3456, 4095], dtype=np.float64)
    xs_all = np.arange(4096, dtype=np.float64)
    M_sp = np.zeros((4096, len(KNOT_XS)), dtype=np.float64)
    for i in range(len(KNOT_XS)):
        e = np.zeros(len(KNOT_XS), dtype=np.float64)
        e[i] = 1.0
        M_sp[:, i] = CubicSpline(KNOT_XS, e, bc_type="natural")(xs_all)
    K2B_CURVE = np.linalg.pinv(B_CURVE) @ M_sp

    provia_bright_lut = build_bezier_lut_int(provia["bright"], BRIGHT_WIDTHS).astype(np.float64)
    curve_lut_f = build_bezier_lut_int(provia["curves"][0], CURVE_WIDTHS).astype(np.float64) / 64.0
    M_inv = np.linalg.inv(provia["matrix"].astype(np.float64) / 1024.0)
    bw_grid = np.arange(4096, dtype=np.float64)
    bx_grid = bw_grid * provia_bright_lut / 512.0

    def invert_provia(srgb_01):
        v_est = np.interp(np.clip(srgb_01, 0.0, 1.0) * 255.0, curve_lut_f, bw_grid)
        x_est = np.clip(v_est @ M_inv.T, 0.0, 4095.0)
        bx = (3.0 * x_est[..., 0] + 7.0 * x_est[..., 1] + 6.0 * x_est[..., 2]) / 16.0
        bw = np.interp(bx, bx_grid, bw_grid)
        g_est = np.maximum(np.interp(bw, bw_grid, provia_bright_lut), 64.0)
        w = np.clip(x_est * (2048.0 / g_est[..., None]), 0.0, 16383.0)
        for _ in range(4):
            srgb_pred = film_develop_int(np.round(w), provia)
            v_cur = np.interp(np.clip(srgb_pred, 0.0, 1.0) * 255.0, curve_lut_f, bw_grid)
            v_tgt = np.interp(np.clip(srgb_01, 0.0, 1.0) * 255.0, curve_lut_f, bw_grid)
            w = np.clip(w + 0.65 * ((v_tgt - v_cur) @ M_inv.T) * (2048.0 / g_est[..., None]), 0.0, 16383.0)
        return np.round(w).astype(np.float64)

    g1d = np.linspace(0.0, 1.0, 11, dtype=np.float32)
    rr, gg, bb = np.meshgrid(g1d, g1d, g1d, indexing="ij")
    srgb_grid = np.stack([rr.ravel(), gg.ravel(), bb.ravel()], axis=-1)
    gray_srgb = np.linspace(0.0, 1.0, 65, dtype=np.float32)[:, None] * np.ones((1, 3), dtype=np.float32)
    w_grid = invert_provia(srgb_grid)
    w_gray = invert_provia(gray_srgb)
    w_train = np.vstack([w_grid, w_gray])
    n_grid = len(w_grid)

    std_rt = film_develop_int(np.round(w_train), provia)
    tgt_srgb = apply_cube_trilinear(std_rt, lut).astype(np.float64)
    tgt_lab = srgb_to_lab(tgt_srgb)

    sat = np.max(std_rt, axis=-1) - np.min(std_rt, axis=-1)
    pt_w = np.where(sat < 0.75, 1.0, 0.45)
    pt_w[n_grid:] = 4.0
    sc = 1.0 + 0.045 * np.sqrt(tgt_lab[:, 1] ** 2 + tgt_lab[:, 2] ** 2)
    w_lab = np.stack([np.sqrt(pt_w), np.sqrt(pt_w) / sc, np.sqrt(pt_w) / sc], axis=-1).ravel()

    provia_curve_01 = build_bezier_lut_int(provia["curves"][0], CURVE_WIDTHS).astype(np.float64) / 16383.0
    gray_std_k = provia_curve_01[KNOT_XS.astype(np.int32)]
    gray_tgt_k = apply_cube_trilinear(np.stack([gray_std_k] * 3, axis=-1), lut).astype(np.float64)
    c_knots_init = gray_tgt_k.T * 16383.0
    pm = provia["matrix"].astype(np.float64)
    off_init = np.array([pm[0, 1], pm[0, 2], pm[1, 0], pm[1, 2], pm[2, 0], pm[2, 1]])
    theta0 = np.concatenate([
        off_init,
        c_knots_init.ravel(),
        provia["chroma"].astype(np.float64).ravel(),
        np.array([220.0, 240.0, 256.0, 250.0, 230.0, 210.0]),
    ])
    lb = np.concatenate([np.full(6, -700.0), np.full(42, 0.0), np.full(4, -2048.0), np.full(6, 100.0)])
    ub = np.concatenate([np.full(6, 700.0), np.full(42, 16383.0), np.full(4, 2200.0), np.full(6, 360.0)])
    theta0 = np.clip(theta0, lb + 1.0, ub - 1.0)

    b_idx_train = np.clip(
        ((3 * (w_train[:, 0].astype(np.int32) >> 2)
          + 7 * (w_train[:, 1].astype(np.int32) >> 2)
          + 6 * (w_train[:, 2].astype(np.int32) >> 2)) >> 4),
        0, 4095,
    )
    x_train = np.clip((w_train * provia_bright_lut[b_idx_train, None]) / 2048.0, 0.0, 4095.0)
    xs_b = [0.0, 64.0, 128.0, 192.0, 230.0, 255.0]

    def unpack(th):
        off = th[0:6]
        mat = np.array([
            [1024.0 - off[0] - off[1], off[0], off[1]],
            [off[2], 1024.0 - off[2] - off[3], off[3]],
            [off[4], off[5], 1024.0 - off[4] - off[5]],
        ], dtype=np.float64)
        return mat, th[6:48].reshape(3, 14), th[48:52], th[52:58]

    def luma_to_bands(luma_y):
        slopes = np.zeros(5, dtype=np.float64)
        gains = np.zeros(5, dtype=np.float64)
        for k in range(5):
            s = (luma_y[k + 1] - luma_y[k]) / (xs_b[k + 1] - xs_b[k]) * 256.0
            g = luma_y[k] - s * xs_b[k] / 256.0
            slopes[k] = np.clip(s, -1024.0, 1023.0)
            gains[k] = np.clip(g, 0.0, 1023.0)
        return slopes, gains

    def residuals(th):
        mat, c_knots, chroma, luma_y = unpack(th)
        v = np.clip((x_train @ mat.T) / 1024.0, 0.0, 4094.999)
        c_pts = np.clip(c_knots @ K2B_CURVE.T, 0.0, 16383.0)
        c_luts = np.clip(B_CURVE @ c_pts.T, 0.0, 16383.0) / 64.0
        vi = v.astype(np.int32)
        vf = v - vi
        rgb = np.empty_like(v)
        for ch in range(3):
            lc = c_luts[:, ch]
            rgb[:, ch] = lc[vi[:, ch]] * (1.0 - vf[:, ch]) + lc[vi[:, ch] + 1] * vf[:, ch]
        r, g, bl = rgb[:, 0], rgb[:, 1], rgb[:, 2]
        y = (306.0 * r + 601.0 * g + 117.0 * bl) / 1024.0
        c0, c1, c2, c3 = chroma
        cb = np.clip(((c2 * (bl - y) + c3 * (r - y)) / 256.0) * (578.0 / 1024.0), -512.0, 511.0)
        cr = np.clip(((c0 * (r - y) + c1 * (bl - y)) / 256.0) * (730.0 / 1024.0), -512.0, 511.0)
        slopes, gains = luma_to_bands(luma_y)
        bidx = np.zeros(len(y), dtype=np.int32)
        for bnd in BOUNDS_4:
            bidx += (bnd <= y).astype(np.int32)
        f = gains[bidx] + (slopes[bidx] * y) / 256.0
        cb_out = np.clip(128.0 + (cb * f) / 1024.0, 0.0, 255.0)
        cr_out = np.clip(128.0 + (cr * f) / 1024.0, 0.0, 255.0)
        pred_lab = srgb_to_lab(ycbcr_to_srgb(np.stack([y, cb_out, cr_out], axis=-1)))
        r_lab = (pred_lab - tgt_lab).ravel() * w_lab
        r_band_pen = []
        for k in range(5):
            s = (luma_y[k + 1] - luma_y[k]) / (xs_b[k + 1] - xs_b[k]) * 256.0
            g = luma_y[k] - s * xs_b[k] / 256.0
            r_band_pen.append(0.2 * min(g, 0.0))
            r_band_pen.append(0.2 * max(g - 1020.0, 0.0))
        r_mono = 0.05 * np.minimum(np.diff(c_knots, axis=1), 0.0).ravel()
        r_luma_sm = 0.08 * np.diff(luma_y, n=1)
        return np.concatenate([r_lab, r_mono, r_luma_sm, np.array(r_band_pen)])

    res = least_squares(
        residuals,
        theta0,
        bounds=(lb, ub),
        method="trf",
        x_scale="jac",
        max_nfev=150,
        ftol=1e-5,
        xtol=1e-5,
    )
    mat, c_knots, chroma, luma_y = unpack(res.x)
    slopes, gains = luma_to_bands(luma_y)
    hw_np = {
        "bright": provia["bright"].copy(),
        "matrix": np.clip(np.round(mat), -4096, 4095).astype(np.int32),
        "curves": np.clip(np.round(c_knots @ K2B_CURVE.T), 0, 16383).astype(np.int32),
        "chroma": np.clip(np.round(chroma), -4096, 4095).astype(np.int32),
        "bounds": np.array(BOUNDS_4, dtype=np.int32),
        "bands": np.stack([
            np.clip(np.round(slopes), -1024, 1023),
            np.clip(np.round(gains), 0, 1023),
        ], axis=-1).astype(np.int32),
    }

    hw_grid = film_develop_int(np.round(w_grid), hw_np)
    hw_gray = film_develop_int(np.round(w_gray), hw_np)
    de_grid = delta_e_2000(srgb_to_lab(hw_grid), tgt_lab[:n_grid])
    de_gray = delta_e_2000(srgb_to_lab(hw_gray), tgt_lab[n_grid:])
    metrics = {
        "grid_mean_de00": round(float(de_grid.mean()), 3),
        "grid_median_de00": round(float(np.median(de_grid)), 3),
        "grid_p95_de00": round(float(np.percentile(de_grid, 95)), 3),
        "gray_mean_de00": round(float(de_gray.mean()), 3),
        "gray_max_de00": round(float(de_gray.max()), 3),
    }
    hw_plain = {
        "matrix": hw_np["matrix"].tolist(),
        "curves": hw_np["curves"].tolist(),
        "chroma": hw_np["chroma"].tolist(),
        "bounds": hw_np["bounds"].tolist(),
        "bands": hw_np["bands"].tolist(),
    }
    return hw_plain, metrics
