# X100F Firmware Mod (`v2.2`)

**[English](#english) | [简体中文](#简体中文)**

---

<a id="english"></a>

## English

SD-card RAM-boot firmware mod for **Fujifilm X100F (`v2.12`)**. Boots in ~1 s (`~1.03 MB`) without writing to internal flash; normal power-on boots stock firmware.

### Features

- **4 Native Aspect Ratios**: `3:2` (stock), `4:3` (unlocked, with LCD/EVF/OVF framing), `2.35:1` (was `16:9`), and `65:24` XPan (was `1:1`), with updated menu labels across all languages.
- **Optional Custom `.cube` Film Simulations**:
  - **Hardware ISP Mode** (default): fits `.cube` LUTs onto the X-Processor Pro hardware ISP with zero capture delay.
  - **True 3D LUT Mode** (`--true-3dlut`, `v2.2`): 60 fps hardware ISP preview in LiveView, plus an in-camera `18×18×18` padded `17³` tetrahedral 3D LUT applied before JPEG encoding (supports color and monochrome slots including `ACROS`, `ACROS+Ye/R/G`, `SEPIA`). Runs at background ThreadX priority `14` with `256 B` L1-cached burst chunks so AE, AF, buttons, and continuous shooting stay responsive while saving.
- **WB & Custom Slot (`C1–C7`) Memory** (`v2.1`):
  - Changing manual Kelvin keeps the current `R/B` WB Shift instead of resetting to `(0, 0)`.
  - Last manual Kelvin value is preserved when switching WB modes or non-Kelvin `C` slots.
  - Live recipe tweaks in `C1–C7` auto-save back to that slot (persisted via Fujifilm's own NVRAM backup API).
  - Each `C1–C7` slot stores its own independent WB Shift.

### Output Resolutions

| Menu Label | Aspect | Large (L) | Medium (M) | Small (S) | Preview |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `3:2` | 3:2 | `6000 × 4000` | `4240 × 2832` | `3008 × 2000` | `768 × 512` |
| `4:3` | 4:3 | `5328 × 4000` | `3776 × 2832` | `2672 × 2000` | `768 × 576` |
| `2.35:1` | 2.35:1 | `6000 × 2560` | `4240 × 1808` | `3008 × 1280` | `768 × 320` |
| `65:24` | 65:24 | `6000 × 2208` | `4240 × 1568` | `3008 × 1104` | `768 × 288` |

### Sample Photos (`6000 × 2208`, XPan `65:24` SOOC JPEG)

*(Resized to `2000 × 736` for web preview.)*

![X100F XPan 65:24 Sample — Architecture](assets/samples/sample_02_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Autumn Ginkgo & Crane](assets/samples/sample_05_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Autumn Maple](assets/samples/sample_01_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Monochrome Night Street](assets/samples/sample_07_xpan_65x24.jpg)

### Quick Start

**Requirements**: X100F on `v2.12`, official `FPUPDATE.DAT` (`53,544,672` B, SHA-256 `c0d4c31985aaf793e060924fbfdfbd7cf205a27986cda43c1806688e01523f89`), Python `3.6+`, FAT32 SD card. *(No third-party packages needed unless fitting `.cube` LUTs, which requires `pip install -r requirements-lut.txt`.)*

```bash
# Default build (4 aspects + renamed menus + WB/C1-C7 memory, no pip deps)
python build.py path/to/FPUPDATE.DAT -o dist

# With individual .cube LUTs (slots: C1..C7/BASE; sims: PROVIA/VELVIA/ASTIA/CLASSIC_CHROME/PRO_NEG_HI/PRO_NEG_STD)
python build.py path/to/FPUPDATE.DAT -o dist \
  --lut "C7:ASTIA:GR NegFilm:path/to/lut.cube"

# Batch import via JSON (see examples/luts_c5_c7_example.json)
python build.py path/to/FPUPDATE.DAT -o dist \
  --lut-config my_luts.json --lut-cache lut_cache.json

# v2.2 True 3D LUT mode (outputs ffsys.bin, ffboot.bin, and LUTS/Lxx.BIN)
python build.py path/to/FPUPDATE.DAT -o dist --true-3dlut \
  --lut-config my_luts.json --lut-cache lut_cache.json
```

Optional flags: `--true-3dlut`, `--no-postview`, `--no-43`, `--no-qol`, `--no-green-led`, `--v1-fast`, `--full`.

**Install & Boot**:
1. Copy `dist/ffsys.bin` and `dist/ffboot.bin` to the root of a **FAT32** SD card (plus `dist/LUTS/` if built with `--true-3dlut`).
2. Camera OFF → hold **Rear Command Dial (press inward)** + **Top Metering (`AE`) button** → switch **ON**.
3. Release once the rear LED flashes green and the screen turns on (~1 s).

*(In-camera SD formatting erases `ffsys.bin` / `ffboot.bin`; delete files inside `DCIM/` instead or copy both files back after formatting.)*

---

<a id="简体中文"></a>

## 简体中文

富士 **X100F（`v2.12`）** SD 卡内存启动固件补丁。约 1 秒开机（`~1.03 MB`），不刷写机身内部闪存，正常拨开机键仍是原厂固件。

### 功能

- **四种原生画幅**：保留 `3:2`，解锁 `4:3`（含 LCD/EVF/OVF 取景框线），`16:9` 改为 `2.35:1`，`1:1` 改为 `65:24`（XPan），并同步修改各语言菜单显示名称。
- **自定义 `.cube` 胶片模拟（可选）**：
  - **硬件 ISP 模式**（默认）：将 `.cube` 拟合至机内硬件 ISP，零额外拍照延迟。
  - **真 3D LUT 模式**（`--true-3dlut`，`v2.2` 新增）：取景保持硬件 ISP 60 fps 预览，成片编码前在机内执行真 `18×18×18` 四面体 3D LUT（支持 `ACROS` / `ACROS+Ye/R/G` / `SEPIA` 等黑白槽位）。通过 `256 B` L1 突发块读写和 ThreadX 后台优先级 `14` 调度，写卡期间曝光、对焦、按键和连拍不受影响。
- **白平衡与自定义档位（`C1–C7`）记忆**（`v2.1` 新增）：
  - 手动色温（K）切换档位时保留当前 `R/B` 色偏，不再清零。
  - 切换其他白平衡或非 K 档预设后，保留上次使用的手动色温，不再重置回 `10000K`。
  - 在 `C1–C7` 中微调胶片模拟、白平衡、色温、高光/阴影等参数会自动保存回该档位（关机保留）。
  - `C1–C7` 各自独立记忆白平衡色偏。

### 输出分辨率

| 菜单显示 | 比例 | L | M | S | 内嵌预览 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `3:2` | 3:2 | `6000 × 4000` | `4240 × 2832` | `3008 × 2000` | `768 × 512` |
| `4:3` | 4:3 | `5328 × 4000` | `3776 × 2832` | `2672 × 2000` | `768 × 576` |
| `2.35:1` | 2.35:1 | `6000 × 2560` | `4240 × 1808` | `3008 × 1280` | `768 × 320` |
| `65:24` | 65:24 | `6000 × 2208` | `4240 × 1568` | `3008 × 1104` | `768 × 288` |

### 使用方法

**准备**：机身固件 `v2.12`、富士官方 `FPUPDATE.DAT`（`53,544,672` 字节，SHA-256 `c0d4c31985aaf793e060924fbfdfbd7cf205a27986cda43c1806688e01523f89`）、Python `3.6+`、FAT32 格式 SD 卡。*（不导入 `.cube` 无需第三方库；导入 `.cube` 需先 `pip install -r requirements-lut.txt`。）*

```bash
# 默认构建（四画幅 + 菜单改名 + 白平衡/C档记忆，零依赖）
python build.py FPUPDATE.DAT路径 -o dist

# 挂入单个/多个 .cube 滤镜
python build.py FPUPDATE.DAT路径 -o dist \
  --lut "C7:ASTIA:GR NegFilm:path/to/lut.cube"

# 通过 JSON 批量导入（模板见 examples/luts_c5_c7_example.json）
python build.py FPUPDATE.DAT路径 -o dist \
  --lut-config my_luts.json --lut-cache lut_cache.json

# v2.2 真 3D LUT 模式（会额外生成 LUTS/Lxx.BIN 目录）
python build.py FPUPDATE.DAT路径 -o dist --true-3dlut \
  --lut-config my_luts.json --lut-cache lut_cache.json
```

可选参数：`--true-3dlut`、`--no-postview`、`--no-43`、`--no-qol`、`--no-green-led`、`--v1-fast`、`--full`。

**拷贝与启动**：
1. 将 `dist/ffsys.bin` 和 `dist/ffboot.bin` 复制到 **FAT32** SD 卡根目录（若使用 `--true-3dlut`，同时拷入 `dist/LUTS/` 文件夹）。
2. 关机状态下同时按住 **后指令波轮（向机身内按压）** + **顶部测光键**，再拨动开机键至 `ON`。
3. 背部绿灯闪起并亮屏后松手（约 1 秒）。

*（注意：机内格式化会清除根目录的启动文件，删照片请删 `DCIM/` 或格式化后重新拷入。）*

---

## Repository Layout / 目录结构

- [`build.py`](build.py) — CLI entrypoint (`FPUPDATE.DAT` → verified `ffsys.bin` + `ffboot.bin`).
- [`scripts/build_v2_sd_boot.py`](scripts/build_v2_sd_boot.py) — Micro Stage-1 builder (`4:3`, `GetString`, ISP LUT engine, WB/Custom QoL hooks).
- [`scripts/build_scheme_e.py`](scripts/build_scheme_e.py) — `v2.2` True 3D LUT (`--true-3dlut`) ARM32 engine, SD LUT loader & non-blocking ThreadX scheduler.
- [`scripts/lut_fitter.py`](scripts/lut_fitter.py) — sRGB `.cube` → X-Processor Pro 4-stage ISP fitter.
- [`scripts/verify_patch.py`](scripts/verify_patch.py) — Post-build binary & static verifier.
- [`patches/x100f_v212_crop_v4.json`](patches/x100f_v212_crop_v4.json) — Base `2.35:1` / `65:24` crop patch table.
- [`examples/luts_c5_c7_example.json`](examples/luts_c5_c7_example.json) — Example 18-LUT JSON config (`C5–C7`).
- [`docs/REVERSE_ENGINEERING.md`](docs/REVERSE_ENGINEERING.md) — Technical notes & memory addresses.
- [`third_party/fujimod-recovery/`](third_party/fujimod-recovery/ATTRIBUTION.md) — Upstream GPL-2.0 X100F `v2.12` recovery recipe & stubs (`justjake/fujimod`).

## Contributors & Acknowledgments / 贡献者与致谢

- **[@LUJUNRU123456](https://github.com/LUJUNRU123456)** — Project initiator, requirements & X100F real-hardware testing.
- **Antigravity (Google DeepMind)** — Firmware reverse engineering, ARM32 hooks, ISP LUT fitter & build/verification tooling.
- Built upon **[FujiMod](https://github.com/justjake/fujimod)** and **[FujiHack](https://fujihack.org/)**.

## Disclaimer & License

Provided "AS IS" without warranty of any kind; use at your own risk. No official firmware or third-party `.cube` files are distributed in this repository.

Licensed under **GNU General Public License v2.0 (GPL-2.0)** — see [`LICENSE`](LICENSE).
