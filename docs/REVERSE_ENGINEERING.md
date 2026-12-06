# Reverse Engineering Notes: Fujifilm X100F (`v2.12`) Native 2.35:1 & XPan (65:24)

This document records the complete reverse-engineering architecture behind [`patches/x100f_v212_crop_v4.json`](../patches/x100f_v212_crop_v4.json) on the **Fujifilm X100F (`v2.12`, X-Processor Pro / Agate, ARMv7-A + VFPv3)**.

All addresses below refer to the flat unpacked RAM address space (`0x00000000 .. 0x02AE3000`, `44,969,984` bytes).

---

## 1. Aspect-Ratio Slot Mapping & MCU-Aligned Geometry

Stock X100F `v2.12` defines 4 internal aspect-ratio indices (`0..3`), of which `1`, `2`, and `3` are exposed in the *Image Size* menu:
- `asp = 0`: `4:3` (unexposed internal slot)
- `asp = 1`: `3:2` (`6000 × 4000` L / `4240 × 2832` M / `3008 × 2000` S) — **kept 100% stock**
- `asp = 2`: `16:9` → remapped to **`2.35:1` (`47:20` ≈ `2.350`)**
  - **L**: `6000 × 2560` (`2.3438:1`), **M**: `4240 × 1808` (`2.3451:1`), **S**: `3008 × 1280` (`2.3500:1`)
  - **Embedded Previews**: `768 × 320` (full), `384 × 160` (half)
- `asp = 3`: `1:1` → remapped to **`XPan 65:24` (`2.7083:1`)**
  - **L**: `6000 × 2208` (`2.7174:1`), **M**: `4240 × 1568` (`2.7041:1`), **S**: `3008 × 1104` (`2.7246:1`)
  - **Embedded Previews**: `768 × 288` (full), `384 × 144` (half)

Every patched main and preview dimension is an **exact multiple of 16 pixels** (`% 16 == 0`), satisfying YCbCr 4:2:2 / 4:2:0 hardware Resizer and JPEG MCU alignment constraints without fractional padding edge cases.

---

## 2. Firmware Multi-Section Architecture

X100F's imaging, viewfinder, and codec logic spans three main code/data sections:
1. **`section-5` (`0x00BF8000 .. 0x0112A9C0`)**: Core camera state, menu/exif dimension lookups, `0x00CDE47C..0x00CDEF7C` aspect-ratio scaling helpers, and `Table A` (`0x00F4303C`).
2. **`section-6` (`0x0146D100 .. 0x01AE18C0`)**: Still capture state machine (`reccont`), hardware Resizer (`RSZ`) driver, Face Detection (`FD`) framing, LiveView (`LVF` / `EVF` / `LCD` / `ERF`) stream & window controller, OVF electronic bright-frame renderer (static + VFP parallax), and PTP/USB dimension switches.
3. **`section-7` (`0x028AF8AC .. 0x02AC8360`)**: Hardware JPEG codec driver (`0x028B68BC` / `0x028B6A2C`), JPEG resolution whitelist (`0x028B7AC8`), and Playback / EXIF Q16 aspect classification tables (`0x02A9CE20`).

---

## 3. Dimension & Metadata Tables

| Section | Address | Structure | Role |
| :--- | :--- | :--- | :--- |
| `sec5` | `0x00F3C164` / `0x00F3C86C` | `u32[3][4]` (`WIDTH`, `HEIGHT`) | Primary `0x00CDEE84` / `0x00CDEF34` L/M/S dimension getters |
| `sec6` | `0x018AFD40` | `24 × 8B` (`sz, flag, asp, 0, u16 w, u16 h`) | Capture L/M/S resolution lookup (`TABLE 1`) |
| `sec6` | `0x019BFC00` | `48 × 16B` + preview tail at `0x019C0200..0x019C027F` | JPEG target bitrate & dimension table (`TABLE 2`) |
| `sec6` | `0x0147B788`, `0x0147DDA4`, `0x01482850` | ARM `movw` immediates | Three PTP / USB tethered L/M/S dimension switches |
| `sec7` | `0x028B7AC8` | `40 × 6B` (`u16 w, u16 h, u8 flag, u8 id`) | **Hardware JPEG Encoder Whitelist (`TABLE 3`)** — rows `4..9` (L/M/S) & rows `18..21` (`0x028B7B34..0x028B7B4A`, previews). Unmatched `(w, h)` triggers an intentional `b .` infinite halt at `0x028B6918` / `0x028B6B28`! |
| `sec7` | `0x02A9CE80` / `0x02A9CEB0` | `4 × 12B` per aspect (`w, h, pad, u32 ratio_q16`) | Playback / EXIF validator (`TABLE 4`, `ratio_q16 = 0x0002599A` for `2.35:1`, `0x0002B555` for `XPan`) |
| `sec7` | `0x02A9D034` | `8 × u16` | Full & half preview dimensions (`prev2`: `768×320`, `384×160`, `768×288`, `384×144`) |

---

## 4. Why Naive `1:1 -> XPan` Remapping Freezes the Camera (And How `v4` Fixes Every Stage)

Unlike `asp = 2` (`16:9`), which is already a full-sensor-width (`6000 px`) horizontal letterbox crop in stock firmware, **`asp = 3` (`1:1`) is hardcoded throughout `section-5` and `section-6` as a horizontal center-square crop (`4000 × 4000`)**. Merely changing dimension tables causes two distinct hardware deadlocks during capture:

### 4.1 Shutter-Press `RSZ_RANGE_ERROR!!` Deadlock (Fixed in `v3` & `v4`)
When `asp == 3`, stock `section-6` sets the YCbCr buffer stride to `height * 3` (`2208 * 3 = 6624` bytes) while passing `width = 6000` (`12,000` bytes/line) to the hardware Resizer (`0x015C64C4`), tripping `RSZ_RANGE_ERROR!!`:
- `0x015C5DD8`: Bypass `asp == 3` narrow stride branch (`b 0x015C5E28` → full `width * 2` stride).
- `0x015C5F80`, `0x015C5FAC`: Return Resizer mode `0`/`1` instead of `2` (`1:1` H-crop).
- `0x015C5FEC..0x015C5FF0`: Reference sensor width `[r0, #0x384]` instead of height `[r0, #0x388]`.
- `0x015C6F5C`: Use `width / width` (`1.0×`) coordinate scale instead of `height / height`.
- `0x015D1C48`, `0x015D1D08`, `0x015D21E4`: Allocate full `1500 × 1000` 1/4-resolution capture buffers for `asp == 3`.
- `0x00CDE4AC..0x00CDEC78` & `0x015E1924..0x015E1A64`: Fixed-point aspect scaling updated to `(w * 109 + 128) >> 8` (`2.35:1`) and `(w * 189 + 256) >> 9` (`XPan`) with full horizontal width.
- `0x0161A83C`, `0x0161A8CC`: Reference `[r4, #0x19B0]` width and `0x00CDEC88`.

### 4.2 Post-Capture Background `reccont` Hang & Missing SD Save (Fixed in `v4`)
After shutter exposure completes, background pipeline `0x015BF888` runs stages `0x12 .. 0x29` before writing the JPEG to FAT32 at `Stage 0x28` (`0x015C2CE8`):
1. **`Stage 0x14` (`0x015C18F4`) Hardware Face Detection Underflow Deadlock (`0x015C1944`)**:
   - Stock `0x015C1940: cmp r1, #3` treated `asp == 3` as narrower than `4:3`, computing `left_pillarbox = ((height * 4 / 3) - width) >> 1` using **unsigned** `lsr #1`.
   - For `XPan` (`6000 × 2208`), `2944 - 6000 = -3056` (`0xFFFFF410`), and unsigned `lsr #1` produced **`0x7FFFFA08` (`+2,147,482,120`)**! Passing `x = 0x7FFFFA08` to hardware Face Detection (`0x0180CFE4`) hung `0x00CCA958(0x30, ..., 0xFFFFFFFF)` forever—leaving the rear LED blinking red/green, preventing `Stage 0x1A` (JPEG encode) and `Stage 0x28` (SD write) from ever running, and locking up Playback on press!
   - **Fix**: `0x015C1944: b 0x015C1990` (`0xEA000011`) routes `asp == 3` into the landscape letterbox branch (`((6000 * 3 / 4) - 2208) / 2 = 1146`).
2. **`Stage 0x13` (`1024×768` Face Pyramid) & `Stage 0x16` (`640×480` Preview) Sub-Window Math (`0x01606024`)**:
   - `0x01606078`: `nop` so `asp == 3` dynamically computes `640 * 2208 / 6000 = 235` instead of `480`.
   - `0x016060B4..0x0160611C`: Rewritten so `1024`-wide pyramid computes height `436` (`asp == 2`) and `378` (`asp == 3`).
3. **Sensor Crop Box Initializer (`0x015C3CB4`: `0x015C3DC4..0x015C411C`)**:
   - Updates all three crop-box setup blocks (`B1`, `B2`, `B3`) so `asp == 2` and `asp == 3` store full sensor width in `[r4, #0x3A4]` / `[r4, #0x3AC]` and exact `2.35:1` / `XPan` heights in `[r4, #0x388]` / `[r4, #0x3A0]` / `[r4, #0x3A8]` / `[r4, #0x3B0]`.
4. **AF / Crop Coordinate Helpers (`0x0162017C` & `0x01620288`)**:
   - `0x0162019C..0x016201CC` & `0x016202A8..0x016202D8`: Passes un-cropped `3:2` reference dimensions (`6000 × 4000`) to `0x00CE536C` for both `asp == 2` and `asp == 3`.
5. **`Stage 0x19` Small YCbCr Resizer (`0x01606A48`)**:
   - Updates `asp == 2` and `asp == 3` small thumbnails to even landscape dimensions (`436×186`/`160`, `272×116`/`100`, `176×74`/`64`) while preserving `asp == 0` (`4:3`).

---

## 5. Viewfinder Architecture: LCD, EVF, ERF, and OVF Parallax

### 5.1 Hardware Display Window Crop-Bar Tables (`0x019C90CC`, `0x019C942C`, `0x019C9744`)
Real-time LiveView crop bars are programmed into display controller registers `+0x2A0` / `+0x2A4` via `0x017AB218 -> 0x01668050 -> 0x00C89F58 -> 0x00C8D87C` from three 9-word (`36`-byte) tables `(win_x, win_y, win_w, win_h, bar_top, bar_bot, bar_left, bar_right, flag)`:
- `0x019C942C`: Normal LiveView (LCD `720×480`, EVF `1024×682`, ERF `304×200`)
- `0x019C90CC`: Small/Reduced EVF LiveView (`864×576`)
- `0x019C9744`: Dual / Digital Split Image MF LiveView
- Row `1` (`16:9` → `2.35:1`) and Row `3` (`1:1` → `XPan`) are updated across all devices while Row `6` (Movie `16:9`) remains untouched! Auxiliary postview/UI tables (`0x00F4303C`, `0x018AD1E8`, `0x018AD5D8`, `0x019BF2B4`) are synchronized identically.

### 5.2 EVF `1:1` Narrow-Stream Overrides (`0x017A8EA8 .. 0x017B1AE0`)
In stock firmware, switching to EVF (`[0x01BF2940 + 0xE4] == 2`) with `asp == 3` overrides the `1024×682` `3:2` LiveView stream with a narrow `866×768` / `769×682` square stream and shifts the display buffer horizontally (`+0x154`). Ten surgical edits (`0x017A8EA8`, `0x017AADEC`, `0x017AAE04`, `0x017AB124`, `0x017AC914`, `0x017AF2A4`, `0x017AF2E8`, `0x017AF2EC`, `0x017AF514`, `0x017B1AE0`) bypass every `asp == 3` narrow-stream override so EVF, LCD, and ERF share the full-width `3:2` sensor feed.

### 5.3 OVF Optical Bright Frame & VFP Float Parallax (`0x015A3E2C` & `0x0158AA00`)
X100F's hybrid Optical Viewfinder renders an electronic bright frame overlay on the OVF panel:
1. **Static Bright Frame (`0x015A3E2C..0x015A3F4C`)**:
   - `asp == 2` (`2.35:1`): `x = 332..603`, `y = 182..297` (`271 × 115`)
   - `asp == 3` (`XPan`): `x = 332..603`, `y = 190..289` (`271 × 99`)
2. **Focus-Distance VFP Parallax Bright Frame (`0x0158AB4C..0x0158B3E0`)**:
   - All 5 aspect-dispatch sites (`0x0158AB50`, `0x0158ABE8`, `0x0158AC7C`, `0x0158AF4C`, `0x0158B20C`) plus float literals (`0x0158AEDC`, `0x0158B3E0`) are updated to preserve full `3:2` horizontal frame width while scaling `3:2` frame height by IEEE-754 `0.64f` (`0x3F23D70A`, `2560 / 4000`) for `2.35:1` and `0.552f` (`0x3F0D4FDF`, `2208 / 4000`) for `XPan`.

---

## 6. v2.0: Unlocking Dormant `Aspect 0 (4:3)` Across All Menus & HW JPEG

Although X100F `v2.12` already implements full sensor/Resizer/LiveView geometry for `asp = 0` (`4:3`: `5328×4000` L, `3776×2832` M, `2672×2000` S), three gates keep it hidden on stock firmware:

1. **Setting Capability Bitmask (`is_setting_value_allowed` @ `0x00BEC0B0`, table @ `0x00E4C698`)**:
   - Stock bytes at `0x00E4C698..0x00E4C69F` are `(0x00000000, 0x00000000)` (`4:3` disabled).
   - Setting `0x00E4C698 = 0x01010100` and `0x00E4C69C = 0x00010101` unlocks `L/M/S 4:3` (`vals 0, 4, 8`) across all still capture modes.
2. **Hardware JPEG Encoder Whitelist (`0x028B7AC8` in `section-7`)**:
   - Stock table ends at row `[29]` (`0x028B7B76`) with sentinel `(0, 0, flag=4, idx=0)`, followed by zero padding.
   - Expanding in-place at `0x028B7B76..0x028B7B8D` adds `[29] (5328, 4000, 1, 2)`, `[30] (3776, 2832, 1, 3)`, `[31] (2672, 2000, 1, 4)`, and moves the end sentinel to `[32] (0, 0, 4, 0)`.
3. **All Four `IMAGE SIZE` (`0x01C7`) Menu Descriptors in `section-5`**:
   - Every descriptor stores its value-list pointer at **`+0x10`** and its 48-byte display-row table pointer at **`+0x14`**:
     - **Main Menu (`0x00E631DC`)**: `+0x10 = 0x00E631EC (stock 0x00E9FF3C)`, `+0x14 = 0x00E631F0 (stock 0x00E86C80)`
     - **Custom Edit (`0x00E6EB5C`)**: `+0x10 = 0x00E6EB6C (stock 0x00E9FF3C)`, `+0x14 = 0x00E6EB70 (stock 0x00E86C80)`
     - **Q-Menu (`0x00E67E88`)**: `+0x10 = 0x00E67E98 (stock 0x00E6E548)`, `+0x14 = 0x00E67E9C (stock 0x00E9CC80)`
     - **Fn-Menu (`0x00E89750`)**: `+0x10 = 0x00E89760 (stock 0x00E90EFC)`, `+0x14 = 0x00E89764 (stock 0x00EA07B0)`
   - **Critical UI Invariant**: In Q-Menu 48-byte display rows, word 2 (`+0x08`) accepts a text `str_id` (shown on the top highlight bar), whereas word 4 (`+0x10`) **must** remain a valid tile bitmap icon ID (`0xFF000467..0xFF00046F`); similarly, Fn-Menu word 0 (`+0x00`) **must** remain a valid bitmap icon ID (`0xFF0004C6..0xFF0004CE`). Passing a non-icon ID there freezes the Q-Menu renderer on keypress; `verify_patch.py` enforces this invariant automatically on every build.

---

## 7. v2.0: Universal UTF-16LE `GetString` Hook (`0x025DAB10`)

X100F resolves every on-screen UI string across all languages through `GetString(uint32_t str_id, uint32_t line_idx)` at `0x025DAB10` in `section-7` (returning a `uint16_t*` UTF-16LE buffer).

- **Long-Jump Trampoline**: Because `0x025DAB10` is `38.6 MB` above our engine at `0x00104E00` (exceeding ARM32 `B`'s `±32 MB` range), we patch two words at `0x025DAB10..0x025DAB14` with `ldr pc, [pc, #-4]; .word hook_get_string`, displacing `push {r3, r4, fp, lr}; add fp, sp, #0xc`, and return on miss via `ldr pc, [pc, #-4]; .word 0x025DAB18`.
- **Static Aspect-Ratio String Overrides**:
  - Main Menu L/M/S (`\uf056/\uf057/\uf058`): `1657/1660/1663` → `2.35:1`, `1658/1661/1664` → `65:24`, and three verified unused single-line `str_id`s (`2693`, `2736`, `2750`) → `4:3`.
  - Q-Menu L/M/S (`\uf05b/\uf05c/\uf05d`): `1180/1183/1186` → `2.35`, `1181/1184/1187` → `65:24`.
- **Dynamic Film Simulation Renaming**:
  - Intercepts all 24 color Film Simulation `str_id`s across 4 UI contexts (Main Menu, Q-Menu, Custom Edit, Info):
    - `PROVIA (0)`: `248, 353, 1141, 1816`
    - `Velvia (4)`: `250, 356, 1142, 1817`
    - `ASTIA (5)`: `252, 359, 1143, 1818`
    - `PRO Neg.Std (6)`: `256, 365, 1145, 1821`
    - `PRO Neg.Hi (7)`: `254, 362, 1144, 1820`
    - `Classic Chrome (8)`: `49, 1059, 1150, 1819`
  - Reads live active Custom Slot byte `*(uint8_t*)0x0112307D` (`0..6` = `C1..C7`, `7` = `BASE`), searches the compact custom filter table at `0x00105400`, and returns `&entry->name_utf16` on match (or falls through to stock Fujifilm strings on miss!).

---

## 8. v2.0: Hardware ISP 4-Stage Custom Film Simulation Engine

Instead of post-processing 8-bit JPEGs on CPU, v2.0 intercepts the 6 X-Processor Pro film-development parameter builders in `section-6` and feeds hardware ISP register sets fitted directly from standard sRGB `.cube` 3D LUTs:

| Stage | Hook Site (`section-6`) | Stock Prologue | Role |
| :--- | :--- | :--- | :--- |
| **Stage 1** | `0x014E07F8` (`mat3x3`) | `push {r4-r10, fp, lr}` | Writes `3×3` `s13` color matrix (`[out+2..+19]`) + enable flag `[out+0]=1` |
| **Stage 2a** | `0x014DEAF0` (`lv_curve`) | `push {r4, fp, lr}` | Writes 3 × 28-point independent R/G/B 14-bit Bezier tone curves for LiveView (`+0x6C`) |
| **Stage 2b** | `0x014E1388` (`st_curve`) | `push {r4, r5, fp, lr}` | Writes 3 × 28-point independent R/G/B 14-bit Bezier tone curves for Still JPEG (`+0x4A`) |
| **Stage 3** | `0x014DC758` (`chroma2`) | `push {r4-r9, fp, lr}` | Writes `2×2` `s13` YCbCr chroma matrix (`+0x2A`) + enable `[ch+2]=1` |
| **Stage 4** | `0x014DCF94` (`luma5`) | `push {r4-r6, fp, lr}` | Writes 4 boundaries + 5 `(slope, gain)` luma-chroma bands (`+0x60`) + enable `[ch+5]=1` |
| **Stage 5** | `0x014DD20C` (`hue_off`) | `push {r4-r10, fp, lr}` | Routes custom slots to identity bypass `0x014DD238` so stock Fuji hue tables do not pollute fitted LUTs |

### Safe Free RAM Gap Memory Map (`0x00103000 .. 0x00107C00`)

All v2.0 code and tables live strictly below `section-0`'s ARMv7 L1 MMU page table (`0x00108000..0x0010C000`):

- `0x00103000..0x001033FF`: Early rear green LED startup indicator
- `0x00103400..0x0010363F`: Stage-1/2/3 runtime RAM patcher (`Hook 1/2/3` + `apply_patch_table` with CP15 `DCCMVAC` + `ICIALLU`)
- `0x00103640..0x00104DFF`: Compact binary `sec5`/`sec6`/`sec7` boot patch tables
- `0x00104E00..0x001053FF`: Unified ARM32 Engine (6 ISP hooks + `find_by_fsim` + `hook_get_string` + `4:3` capture/OVF hooks + WB/Custom QoL hooks)
- `0x00105400..`: `uint32_t count` + `N × 256 B` (`0x100`) `CustomFilterEntry` structs, followed by 16-byte-aligned UTF-16LE string tables and 12-item `IMAGE SIZE` menu tables (`<= 0x00107C00`, enforced by both builder and verifier).

---

## 9. v2.1: `4:3` (`asp = 0`) Capture Buffer & Viewfinder Framing Fixes

1. **Top-of-Photo Color Noise Fix (`0x0160874C` & `TABLE 4`)**:
   - The capture JPEG buffer size table at `0x018BFB8C` only defines `asp = 1..3`; querying `asp = 0` returned `0`, causing under-allocated JPEG stream buffers and chroma corruption at the top of `4:3` photos.
   - `hook_jpeg_bufsize_43` at `0x0160874C` maps `asp == 0` to `asp = 1` (`18.35 MB` L FINE pool) and populates `TABLE 4` (`0x02A9CE20..0x02A9CE46`) with `5328×4000`, `3776×2832`, `2672×2000`, and `640×480`.
2. **Full `4:3` Viewfinder Framing (LCD / EVF / SmallEVF / ERF / SplitMF / Postview / OVF)**:
   - Updates `row[0]` pillarbox coordinates across `Table A` (`0x00F4305C..0x00F4322C`), `LiveView` (`0x019C90E4..0x019C9958`), `Table D` (`0x018AD1E8..0x018AD2B4`), `disp16` (`0x018AD598..0x018AD636`), `Table E` (`0x019BF2C4..0x019BF438`), and OVF static bright frame (`0x015A3F18..0x015A3F28`, `x=347..588`, `y=150..329`).
   - `hook_ovf_parallax_43` at `0x0158A634` scales OVF VFP parallax `width_f` (`r2`) by `0.888f` (`0x3F6353F8`, `5328 / 6000`) whenever `*(uint8_t*)(*(uint32_t*)0x01B4FFB4 + 0x4D) == 0`.

---

## 10. v2.1: WB Shift, Manual Kelvin Persistence & `C1–C7` Auto-Memory Hooks

All persistence uses Fujifilm's own standard user-settings backup APIs (`0x00BB63F4` `write_custom_slot` -> NVRAM `0x0F44 + slot*0x100`), never raw flash writes.

| Patch Site | Section | Stock Word | Hook / Patch | Behavior |
| :--- | :--- | :--- | :--- | :--- |
| `0x014C00E8` | `sec6` | `0x0A000027` (`beq 0x014c018c`) | `0xEA000027` (`b 0x014c018c`) | Skips zeroing `bWbTuningRKelvin/BKelvin` when changing Kelvin steps |
| `0x00BEB740` | `sec5` | `0xEBFF2E2D` (`bl 0x00bb6ffc`) | `hook_custom_kelvin_guard` | Preserves live `bWb_Kelvin` (`0x01122F2B`) when loading a non-Kelvin `C` slot (`*(u8*)0x01122F2A != 8`) |
| `0x00BEB8FC` | `sec5` | `0xE3540007` (`cmp r4, #7`) | `hook_custom_wbshift_copy` | Saves/loads/resets 24 B WB Shift (`12 modes × (R, B)`) between `LIVE 0x01122F2C` and each slot's reserved 24 B at `C[slot]+0x0A` (`0x01123D7A + slot*0x100`, shadow `+0x1728`) |
| `0x014B8F24` | `sec6` | `0xEBFFFEE5` (`bl 0x014b8ac0`) | `hook_base_wbshift_restore` | Restores active slot WB Shift when Q-Menu `BASE` snapshot restore cancels a slot preview |
| `0x00BE24E0` | `sec5` | `0xE8BD88F0` (`pop {r4-r7,fp,pc}`) | `hook_auto_save_custom` | Auto-persists live recipe tweaks (12 custom properties + all 24 WB Shift properties `0x1F3..0x1FE`, `0x200..0x20B`) into active `C1–C7` via `0x00BB6FFC` + `0x00BB63F4` (guarded against factory reset, non-UI callers, Q-Menu `BASE` restore `0x014B8E18..0x014B8F2C`, `EDIT/SAVE CUSTOM SETTING`, and `BASE` slot) |


