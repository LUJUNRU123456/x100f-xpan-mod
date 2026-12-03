# X100F Firmware Mod v2.0 — 4:3 Unlock, 2.35:1, XPan (65:24) & Custom `.cube` ISP Film Simulations

**[English](#english) | [简体中文](#简体中文)**

---

<a id="english"></a>

## Overview (English)

A **100% SD-card RAM-boot** firmware modification for the **Fujifilm X100F (`v2.12`, X-Processor Pro / Agate)** that unlocks hidden hardware capabilities **without ever writing to internal flash or NVRAM**:

### What's New in v2.0
1. **True `4:3` Aspect Ratio Unlocked (`5328 × 4000` L / `3776 × 2832` M / `2672 × 2000` S)**:
   - Unlocks Fujifilm's dormant internal `Aspect 0 (4:3)` across Main Menu, Custom Edit, Q-Menu, Fn-Menu, LiveView, and the hardware JPEG encoder whitelist — giving you **four** simultaneous aspect ratios (`3:2`, `4:3`, `2.35:1`, `65:24`).
2. **Accurate On-Screen Aspect Ratio Menu Labels (All UI Languages)**:
   - Hooks `GetString(str_id, line_idx)` at `0x025DAB10` so menus display **`4:3`**, **`2.35:1`** *(instead of `16:9`)*, and **`65:24`** *(instead of `1:1`)* cleanly across L / M / S in Main Menu & Q-Menu.
3. **Extensible Custom Hardware ISP `.cube` Film Simulation Engine (up to 18+ LUTs across `C1–C7`)**:
   - Fits any standard sRGB `.cube` 3D LUT directly onto the **X-Processor Pro 4-stage hardware ISP pipeline** (`3×3 Matrix`, `28-pt Independent R/G/B Bezier Curves`, `2×2 Chroma Matrix`, `5-Band Luma-Chroma`, plus Stage 5 OFF bypass) — **zero lag** in EVF/LCD LiveView and straight-out-of-camera JPEG!
   - **Dynamic On-Screen Film Simulation Renaming**: Displays your custom LUT's exact name (e.g., `GR NegFilm`, `Classic Neg`, `Portra 400`) in Main Menu, Q-Menu, Custom Edit, and Info whenever you switch into an assigned `C1–C7` Custom Slot — and automatically reverts to **100% untouched stock Fujifilm colors & names** in unassigned slots (e.g., `C1–C4` / `BASE`).
4. **Still ~1.03 MB Instant Boot (`~1 s`) & Zero Brick Risk**:
   - Everything fits inside the unused free RAM gap (`0x00103000..0x00107C00`, safely below the ARMv7 L1 MMU table at `0x00108000`).
   - Normal power-on (without holding buttons) or removing the SD card boots **100% stock internal firmware**.
   - **Zero proprietary or copyrighted assets distributed**: Bring your own official `FPUPDATE.DAT` (and your own `.cube` LUTs if you use the custom film engine).

### Output Resolutions (v2.0)

| On-Screen Menu Label | Aspect Ratio | Large (L) | Medium (M) | Small (S) | Embedded Preview |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`3:2`** | **3:2** *(Stock)* | `6000 × 4000` (24.0 MP) | `4240 × 2832` (12.0 MP) | `3008 × 2000` (6.0 MP) | `768 × 512` |
| **`4:3`** | **4:3** *(Unlocked!)* | `5328 × 4000` (21.3 MP) | `3776 × 2832` (10.7 MP) | `2672 × 2000` (5.3 MP) | `768 × 576` |
| **`2.35:1`** *(was `16:9`)* | **2.35:1** *(Cinema)* | `6000 × 2560` (15.4 MP) | `4240 × 1808` (7.7 MP) | `3008 × 1280` (3.9 MP) | `768 × 320` |
| **`65:24`** *(was `1:1`)* | **65:24** *(XPan)* | `6000 × 2208` (13.2 MP) | `4240 × 1568` (6.6 MP) | `3008 × 1104` (3.3 MP) | `768 × 288` |

> **Hardware-Verified**: Tested on a real Fujifilm X100F (`v2.12`) across **JPEG (`FINE`)**, LCD, EVF, OVF bright-frame + VFP parallax, Q-Menu, Fn-Menu, Main Menu, Custom Edit (`C1–C7`), SD card saving, and in-camera Playback.

### Straight-Out-Of-Camera Sample Photos (`6000 × 2208`, XPan `65:24` JPEG)

*(Resized to `2000 × 736` for web preview; original in-camera JPEG outputs are `6000 × 2208` with zero post-cropping.)*

![X100F XPan 65:24 Sample — Architecture](assets/samples/sample_02_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Autumn Ginkgo & Crane](assets/samples/sample_05_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Autumn Maple](assets/samples/sample_01_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Monochrome Night Street](assets/samples/sample_07_xpan_65x24.jpg)

---

### Quick Start (English)

#### Prerequisites
1. **Camera**: Fujifilm X100F running firmware **`v2.12`** (check by holding `DISP/BACK` while powering ON; update to official `v2.12` first if older).
2. **Official Firmware File**: Download official X100F `v2.12` `FPUPDATE.DAT` from Fujifilm (`53,544,672` bytes, SHA-256: `c0d4c31985aaf793e060924fbfdfbd7cf205a27986cda43c1806688e01523f89`).
3. **Python**: Python `3.6+`.
   - **Aspect Ratios + `4:3` Unlock + Renamed Menus**: **Zero `pip` packages required** (standard library only).
   - **Custom `.cube` LUT Injection** *(optional)*: Install `pip install -r requirements-lut.txt` (`numpy` + `scipy`).
4. **SD Card**: Formatted as **FAT32** (`≤ 32 GB` SDHC cards format as FAT32 natively).

#### 1. Build `ffsys.bin` + `ffboot.bin`

**Option A — Aspect Ratios Only (`3:2` + `4:3` + `2.35:1` + `65:24` + Renamed Menus, zero `pip` deps):**
```bash
python build.py path/to/FPUPDATE.DAT -o dist
```

**Option B — Add Individual Custom `.cube` LUTs via CLI (`--lut SLOT:FSIM:NAME:PATH`):**
```bash
pip install -r requirements-lut.txt
python build.py path/to/FPUPDATE.DAT -o dist \
  --lut "C7:ASTIA:GR NegFilm:path/to/gr_negfilm.cube" \
  --lut "C7:PROVIA:Classic Neg:path/to/classic_neg.cube"
```
Supported slots: `C1`..`C7`, `BASE`. Supported base color Film Simulations: `PROVIA` (`STD`), `VELVIA`, `ASTIA`, `CLASSIC_CHROME`, `PRO_NEG_HI`, `PRO_NEG_STD`.

**Option C — Batch-Import up to 18+ `.cube` LUTs across `C5–C7` via JSON Config:**
Copy [`examples/luts_c5_c7_example.json`](examples/luts_c5_c7_example.json), point each `"cube"` entry to your own `.cube` files, and run:
```bash
python build.py path/to/FPUPDATE.DAT -o dist \
  --lut-config my_luts.json \
  --lut-cache lut_cache.json
```
*(Passing `--lut-cache` caches the fitted ISP register parameters by `.cube` SHA-256 so subsequent rebuilds finish in < 1 second! Legacy flags `--v1-fast` and `--full` remain available for v1.0 compatibility.)*

#### 2. Copy to FAT32 SD Card Root

Copy the two generated files from `dist/` directly to the **root directory** of your FAT32 SD card:
- `ffsys.bin` (`2,048` bytes)
- `ffboot.bin` (`~1.02–1.03 MB` depending on number of custom LUTs)

#### 3. Boot on Camera

1. Switch the camera **OFF** and insert the SD card (if `HIGH PERFORMANCE` mode was active, briefly pop the battery out and back in to ensure a cold boot).
2. **Press and hold TWO buttons simultaneously**:
   - **Rear Command Dial** (push straight inward toward the camera body — the thumb dial above the LCD, *not* the front dial), **AND**
   - **Top Metering (`AE`) button** (small round button next to the shutter speed dial).
3. While holding both buttons, flip the **Power switch to `ON`**.
4. The rear indicator LED flashes **green** and the camera boots **almost instantly (~1 second)**. Release the buttons once booted.
5. Open *Image Size* (Main Menu or Q-Menu) to choose **`3:2`**, **`4:3`**, **`2.35:1`**, or **`65:24`**, and switch to your assigned **`C1–C7`** Custom Slot to shoot with your custom hardware ISP Film Simulations!

> **Note**: Formatting the SD card in-camera erases the root directory (including `ffsys.bin` and `ffboot.bin`). Delete photos from `DCIM/` instead, or re-copy both `.bin` files to the card root after formatting.

---

<a id="简体中文"></a>

## 中文说明（v2.0）

本项目是为 **富士 Fujifilm X100F（固件版本 `v2.12`，X-Processor Pro / Agate 处理器）** 开发的 **100% 纯 SD 卡内存启动（RAM Boot）** 固件增强套件，在不刷写机身内部任何闪存（Flash）或配置区（NVRAM）的前提下，在 `v2.0` 中实现三大核心能力：

### v2.0 新增与核心特性
1. **原生解锁隐藏的 `4:3` 画幅（`5328 × 4000` L / `3776 × 2832` M / `2672 × 2000` S）**：
   - 打通富士固件内部原本屏蔽的 `Aspect 0 (4:3)`，在主菜单、自定义设置编辑、Q 键快捷菜单、Fn 快捷键菜单、实时取景及硬件 JPEG 编码白名单中全面开放——机内同时拥有 **`3:2`、`4:3`、`2.35:1`、`65:24`** 四种原生画幅！
2. **机内画幅菜单名称精准重命名（全语言生效）**：
   - 通过底层 `GetString`（`0x025DAB10`）Hook，在中文/英文等所有系统语言下将旧名称精准替换为 **`4:3`**、**`2.35:1`**（原 `16:9`）与 **`65:24`**（原 `1:1`），主菜单与 Q 菜单 L/M/S 全档位清晰直观。
3. **可扩展硬件 ISP 自定义 `.cube` 胶片模拟引擎（`C1–C7` 最多支持 18+ 套滤镜）**：
   - 将任意标准 sRGB `.cube` 3D LUT 直接数学拟合到 **X-Processor Pro 四级硬件 ISP 管线**（`3×3` 色彩矩阵 + 28 点独立 R/G/B 贝塞尔色调曲线 + `2×2` 色度矩阵 + 5 段亮度-饱和度曲线，并关闭第 5 级原厂色相偏移），EVF/LCD 实时取景与机内 JPEG 直出 **0 延迟、无软件后期断层**！
   - **机内胶片模拟名称动态跟随**：切换到已配置 LUT 的自定义档位（如 `C5–C7`）时，主菜单、Q 菜单与自定义编辑界面自动显示该 LUT 的自定义名称（例如 `GR NegFilm`、`Classic Neg`、`Portra 400` 等）；切回未配置档位（如 `C1–C4` / `BASE`）时，自动 100% 还原原厂富士胶片色彩与名称！
4. **~1.03 MB 秒开机 + 零变砖风险 + 版权合规**：
   - 所有补丁与滤镜表全部位于安全空闲内存区 `0x00103000..0x00107C00`（严守 `0x00108000` ARMv7 MMU 页表红线）。
   - 平时直接拨开机键 = **100% 原厂固件**；组合键开机 ≈ **1 秒极速进入增强系统**。
   - 仓库仅包含开源代码与配置模板，**不包含富士官方固件及任何第三方版权 `.cube` 文件**。

### v2.0 输出画幅与分辨率

| 菜单显示名称 | 实际画幅比例 | Large (L) | Medium (M) | Small (S) | 内嵌预览图 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`3:2`** | **3:2**（原厂） | `6000 × 4000` (24.0 MP) | `4240 × 2832` (12.0 MP) | `3008 × 2000` (6.0 MP) | `768 × 512` |
| **`4:3`** | **4:3**（v2.0 解锁） | `5328 × 4000` (21.3 MP) | `3776 × 2832` (10.7 MP) | `2672 × 2000` (5.3 MP) | `768 × 576` |
| **`2.35:1`**（原 `16:9`） | **2.35:1**（电影宽银幕） | `6000 × 2560` (15.4 MP) | `4240 × 1808` (7.7 MP) | `3008 × 1280` (3.9 MP) | `768 × 320` |
| **`65:24`**（原 `1:1`） | **65:24**（哈苏 XPan） | `6000 × 2208` (13.2 MP) | `4240 × 1568` (6.6 MP) | `3008 × 1104` (3.3 MP) | `768 × 288` |

---

### 快速开始（简体中文）

#### 准备工作
1. **确认机身固件版本为 `2.12`**：关机状态下按住背面 `DISP/BACK` 键开机查看版本；低于 `2.12` 请先升级至富士官方 `2.12`。
2. **下载官方 `2.12` 固件**：从富士官网下载 X100F `v2.12` 的 `FPUPDATE.DAT`（`53,544,672` 字节，SHA-256：`c0d4c31985aaf793e060924fbfdfbd7cf205a27986cda43c1806688e01523f89`）。
3. **Python 环境**：`Python 3.6+`。
   - **仅需四画幅（`3:2` + `4:3` + `2.35:1` + `65:24`）+ 菜单改名**：**无需安装任何第三方依赖**（纯标准库）。
   - **需要导入自定义 `.cube` 滤镜**：执行 `pip install -r requirements-lut.txt` 安装 `numpy` 与 `scipy`。
4. **FAT32 格式内存卡**：`32GB` 及以下 SDHC 卡默认即为 FAT32。

#### 第一步：一键生成启动文件

**方式一：四画幅 + `4:3` 解锁 + 菜单重命名（零依赖）：**
```bash
python build.py FPUPDATE.DAT路径 -o dist
```

**方式二：命令行直接挂入单个/多个 `.cube` 滤镜（`--lut 档位:底片:显示名:路径`）：**
```bash
pip install -r requirements-lut.txt
python build.py FPUPDATE.DAT路径 -o dist \
  --lut "C7:ASTIA:GR NegFilm:path/to/gr_negfilm.cube" \
  --lut "C7:PROVIA:Classic Neg:path/to/classic_neg.cube"
```
支持自定义档位：`C1`..`C7`、`BASE`；支持替换的彩色胶片槽位：`PROVIA`（`STD`）、`VELVIA`、`ASTIA`、`CLASSIC_CHROME`、`PRO_NEG_HI`、`PRO_NEG_STD`。

**方式三：通过 JSON 配置文件批量导入（如 `C5–C7` 共 18 套滤镜，保留 `C1–C4` 全原厂）：**
参考 [`examples/luts_c5_c7_example.json`](examples/luts_c5_c7_example.json) 填入你自己的 `.cube` 文件路径，然后运行：
```bash
python build.py FPUPDATE.DAT路径 -o dist \
  --lut-config my_luts.json \
  --lut-cache lut_cache.json
```
*（加上 `--lut-cache` 后会按 `.cube` 的 SHA-256 缓存拟合结果，后续修改名称或微调配置可在 1 秒内秒级重建；如需旧版 v1.0 构建，仍保留 `--v1-fast` 与 `--full` 参数。）*

#### 第二步：拷入 FAT32 SD 卡根目录

将 `dist/` 目录下生成的两个文件直接复制到 **FAT32 内存卡根目录**：
- `ffsys.bin`（`2,048` 字节）
- `ffboot.bin`（约 `1.02–1.03 MB`）

#### 第三步：组合键开机使用

1. 确认相机关机并插入 SD 卡（若机内开启了“高性能模式”，首次切换前建议拔插一次电池确保冷启动）。
2. **同时按住以下两个按键不放**：
   - **后指令波轮**（背屏右上方拇指波轮，垂直向机身内部按压，不是前波轮）；
   - **顶部测光键**（快门转盘旁的小圆键）。
3. 保持按住两键的同时拨动开机键至 **`ON`**。
4. 背部指示灯闪起**绿灯**，相机**约 1 秒即秒开机**进入取景界面，亮屏后松手即可。
5. 在主菜单或 Q 键菜单的“图像尺寸”中可直接选择 **`3:2`、`4:3`、`2.35:1`、`65:24`**；切换至已配置滤镜的 **`C1–C7`** 档位即可在取景器和直出 JPEG 中实时使用自定义胶片模拟！

---

## Repository Layout / 目录结构

- [`build.py`](build.py) — One-command v2.0 user entrypoint (`FPUPDATE.DAT` → verified `~1.03 MB` instant-boot `ffsys.bin` + `ffboot.bin`; supports `--lut`, `--lut-config`, `--lut-cache`, `--no-43`, plus `--v1-fast` and `--full` legacy modes).
- [`scripts/build_v2_sd_boot.py`](scripts/build_v2_sd_boot.py) — v2.0 Micro Stage-1 builder: in-memory `section-5` unpacking, `4:3` unlock (Main/Custom/Q/Fn menus + HW JPEG whitelist), universal `GetString` hook, and 6-hook Hardware ISP Custom Film Simulation engine.
- [`scripts/lut_fitter.py`](scripts/lut_fitter.py) — Standard sRGB `.cube` 3D LUT → X-Processor Pro 4-stage Hardware ISP register optimizer (lazy `numpy`/`scipy` import).
- [`examples/luts_c5_c7_example.json`](examples/luts_c5_c7_example.json) — Clean 18-slot JSON template (`C5–C7`) showing how to bind your own `.cube` LUTs while keeping `C1–C4` stock.
- [`requirements-lut.txt`](requirements-lut.txt) — Optional `numpy`/`scipy` requirements (only needed for `.cube` LUT fitting).
- [`patches/x100f_v212_crop_v4.json`](patches/x100f_v212_crop_v4.json) — Base declarative crop patch (`153` `u16` edits + `454` `u32` edits for `2.35:1` & `65:24` XPan).
- [`scripts/build_fast_sd_boot.py`](scripts/build_fast_sd_boot.py) — Shared 3-stage ARMv7 runtime RAM patcher with CP15 cache clean/invalidate (also legacy v1.0 fast builder).
- [`scripts/build_sd_boot.py`](scripts/build_sd_boot.py) — Shared `ffsys.bin` / early green LED builder & legacy 45 MB full-RAM fallback.
- [`scripts/inspect_dat.py`](scripts/inspect_dat.py) — `.DAT` container inspector, bitwise-NOT + `method4` LZSS decompressor, and crop geometry calculator.
- [`scripts/verify_patch.py`](scripts/verify_patch.py) — Post-build binary & static verifier for v1.0 and v2.0 builds (MMU headroom, ARM32 branches, Q/Fn icon regression guard, `4:3` whitelist, `GetString` & ISP hooks).
- [`docs/REVERSE_ENGINEERING.md`](docs/REVERSE_ENGINEERING.md) — Complete reverse-engineering writeup of X100F `v2.12` (crop pipelines, `4:3` unlock, `GetString` hook, and 4-stage ISP color engine).
- [`third_party/fujimod-recovery/`](third_party/fujimod-recovery/ATTRIBUTION.md) — Upstream GPL-2.0 X100F `v2.12` recipe, LED proofs, and tiny ARM32 preload/LED stubs from `justjake/fujimod`.

## Contributors & Acknowledgments / 贡献者与致谢

- **Contributors / 贡献者**:
  - **[@LUJUNRU123456](https://github.com/LUJUNRU123456)** — Project initiator, product direction & real-camera hardware verification on Fujifilm X100F (`v2.12`). / 项目发起、需求定义与富士 X100F 真机多轮实拍验证。
  - **Antigravity (Google DeepMind)** — ARMv7-A / VFPv3 firmware reverse engineering, 4-stage ISP LUT fitting engine, UI string/menu hooks, static verification & tooling. / 固件逆向分析、四级硬件 ISP 滤镜拟合引擎、UI 菜单与字符串 Hook、静态校验与构建工具开发。
- **Acknowledgments / 致谢**: Built upon the foundational SD-card recovery research and open-source specifications of **[FujiMod](https://github.com/justjake/fujimod)** (`justjake/fujimod`) and the **[FujiHack](https://fujihack.org/)** community.

## Disclaimer & License / 免责声明与开源协议

- **Disclaimer**: Provided "AS IS" without warranty of any kind. While SD-card RAM boot performs zero writes to internal flash, you use custom firmware tools at your own risk.
- **License**: Distributed under the **GNU General Public License v2.0 (GPL-2.0)** — see [`LICENSE`](LICENSE).
