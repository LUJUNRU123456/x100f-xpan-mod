# X100F CinemaScope (2.35:1) & XPan (65:24) Firmware Mod

**[English](#english) | [简体中文](#简体中文)**

---

<a id="english"></a>

## Overview (English)

A **100% SD-card RAM-boot** firmware modification for the **Fujifilm X100F (`v2.12`, X-Processor Pro / Agate)** that replaces the stock `16:9` and `1:1` aspect ratios with native **CinemaScope `2.35:1`** and **Hasselblad XPan `65:24`** panoramic framing—while keeping stock `3:2` completely intact.

- **Zero Internal Flash Modification & Instant Boot (`~1 s`, `1.02 MB`)**: Nothing is ever flashed or written to internal NOR/NAND flash or NVRAM. Switching the camera ON normally boots **100% untouched stock firmware**; holding the two-button SD-boot combo loads a compact **1.02 MB** Micro Stage-1 loader from the SD card (42× smaller than a full 45 MB RAM dump), lets stock hardware load the OS from internal NOR flash at full speed, and hot-patches `section-5`/`6`/`7` in DDR RAM on the fly (~1 second boot!).
- **Full Viewfinder Support (LCD + EVF + OVF + ERF)**:
  - Accurate real-time `2.35:1` and `65:24` letterbox bars across rear LCD, EVF, small EVF, Electronic Rangefinder (ERF), and Digital Split Image MF.
  - Updated **OVF optical bright frame** (both static and VFP floating-point focus-distance parallax compensation!).
- **Native In-Camera JPEG Capture & Playback**:
  - Full sensor width (`6000 px`), 16-pixel MCU-aligned L / M / S outputs and embedded previews, hardware JPEG encoder whitelist integration, and clean in-camera album Playback.
- **Zero Proprietary Code Distributed**: Contains only declarative patch offsets, pure Python 3 standard-library build scripts, and GPL-2.0 recovery stubs from [FujiMod](https://github.com/justjake/fujimod). Users supply their own official `FPUPDATE.DAT` from Fujifilm.

### Output Resolutions

| Menu Selection | Patched Aspect | Large (L) | Medium (M) | Small (S) | Embedded Preview |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`3:2`** | **3:2** *(Stock)* | `6000 × 4000` (24.0 MP) | `4240 × 2832` (12.0 MP) | `3008 × 2000` (6.0 MP) | `768 × 512` |
| **`16:9`** | **2.35:1** *(Cinema)* | `6000 × 2560` (15.4 MP) | `4240 × 1808` (7.7 MP) | `3008 × 1280` (3.9 MP) | `768 × 320` |
| **`1:1`** | **65:24** *(XPan)* | `6000 × 2208` (13.2 MP) | `4240 × 1568` (6.6 MP) | `3008 × 1104` (3.3 MP) | `768 × 288` |

> **Tested Configuration**: Hardware-verified on Fujifilm X100F (`v2.12`) in **JPEG (`FINE`)** mode across LCD, EVF, OVF, SD card saving, and in-camera Playback.

### Straight-Out-Of-Camera Sample Photos (`6000 × 2208`, XPan `65:24` JPEG)

*(Resized to `2000 × 736` for web preview; original in-camera JPEG outputs are `6000 × 2208` with zero post-cropping.)*

![X100F XPan 65:24 Sample — Architecture](assets/samples/sample_02_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Autumn Ginkgo & Crane](assets/samples/sample_05_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Autumn Maple](assets/samples/sample_01_xpan_65x24.jpg)
![X100F XPan 65:24 Sample — Monochrome Night Street](assets/samples/sample_07_xpan_65x24.jpg)

---

### Quick Start

#### Prerequisites
1. **Camera**: Fujifilm X100F running firmware **`v2.12`** (check by holding `DISP/BACK` while powering ON; if older, update to official `v2.12` first).
2. **Official Firmware File**: Download the official X100F `v2.12` `FPUPDATE.DAT` from Fujifilm (`53,544,672` bytes, SHA-256: `c0d4c31985aaf793e060924fbfdfbd7cf205a27986cda43c1806688e01523f89`).
3. **Python**: Python `3.6+` (standard library only — **zero `pip` packages required**).
4. **SD Card**: Formatted as **FAT32** (`≤ 32 GB` SDHC cards format as FAT32 natively).

#### 1. Build `ffsys.bin` + `ffboot.bin`

```bash
python build.py path/to/FPUPDATE.DAT -o dist
```

This verifies the official `FPUPDATE.DAT` SHA-256, builds the **1.02 MB Micro Stage-1 instant-boot** `ffboot.bin` (with early rear green LED indicator + 3-stage ARMv7 runtime patcher + all `607` edits from [`patches/x100f_v212_crop_v4.json`](patches/x100f_v212_crop_v4.json)), and runs post-build binary verification. *(Pass `--full` if you explicitly need the legacy `44.97 MB` preloaded full-RAM image.)*

#### 2. Copy to FAT32 SD Card Root

Copy the two generated files from `dist/` directly to the **root directory** of your FAT32 SD card:
- `ffsys.bin` (`2,048` bytes)
- `ffboot.bin` (`1,073,152` bytes / `1.02 MB`, or `44,969,984` bytes with `--full`)

#### 3. Boot on Camera

1. Switch the camera **OFF** and insert the SD card (if `HIGH PERFORMANCE` mode was active, briefly pop the battery out and back in to ensure a cold boot).
2. **Press and hold TWO buttons simultaneously**:
   - **Rear Command Dial** (push straight inward toward the camera body — the thumb dial above the LCD, *not* the front dial), **AND**
   - **Top Metering (`AE`) button** (small round button next to the shutter speed dial).
3. While holding both buttons, flip the **Power switch to `ON`**.
4. The rear indicator LED lights **green** and the camera boots **almost instantly (~1 second)** into the camera UI (vs ~6–8s with the legacy `--full` image). Release the buttons once booted.
5. Select **`16:9`** for **`2.35:1`** or **`1:1`** for **`XPan (65:24)`** in the *Image Size* menu!

> **Note**: Formatting the SD card in-camera erases the root directory (including `ffsys.bin` and `ffboot.bin`). Delete photos from `DCIM/` instead, or re-copy both `.bin` files to the card root after formatting.

---

<a id="简体中文"></a>

## 中文说明

本项目是为 **富士 Fujifilm X100F（固件版本 `v2.12`，X-Processor Pro / Agate 处理器）** 开发的 **100% 纯 SD 卡内存启动（RAM Boot）** 宽画幅固件补丁，在不损失原厂 `3:2` 的前提下，将机内原有的 `16:9` 与 `1:1` 档位替换为原生 **`2.35:1` 电影宽银幕** 与 **`65:24` 哈苏 XPan 宽画幅**。

### 核心特性
- **零刷机变砖风险 + 1.02 MB 秒开机**：不改写机身内部任何闪存（Flash）或配置区（NVRAM）。平时直接拨开机键 = **100% 原厂固件**；按组合键开机 = 仅从 SD 卡加载 **1.02 MB** 微型二段引导器（比完整 45 MB 镜像小 42 倍），由机身原厂闪存全速只读加载系统并在内存瞬间完成三段热补丁，实现**几乎与原厂无异的秒开机体验**！
- **全取景器原生适配（LCD + EVF + OVF + ERF）**：
  - 背屏 LCD、眼平 EVF、小尺寸 EVF、光学混合小窗 ERF 以及数码裂像对焦均显示精准的 `2.35:1` 与 `XPan` 上下遮幅黑边；
  - **OVF 光学取景器电子亮框及半按快门近摄视差补偿**（含 VFP 硬件浮点视差矩阵）已全量适配宽画幅比例。
- **机内 JPEG 直出与相册回放**：
  - 保留传感器完整 `6000` 像素横向宽度，L / M / S 三档尺寸与内嵌预览图均严格按 `16` 像素 MCU 对齐并写入硬件 JPEG 编码白名单，支持机内正常写卡与回放浏览（已在实机 `JPEG FINE` 模式下完整验证）。
- **100% 版权合规**：仓库不含一字节富士官方固件代码，仅提供偏移补丁与纯 Python 标准库构建脚本，玩家使用自己从富士官网下载的 `FPUPDATE.DAT` 在本地一键生成。

---

### 快速开始

#### 准备工作
1. **确认机身固件版本为 `2.12`**：关机状态下按住机身背面 `DISP/BACK` 键开机查看版本；若低于 `2.12`，请先用富士官方包升级至 `2.12`。
2. **下载官方 `2.12` 固件**：从富士官网下载 X100F `v2.12` 的 `FPUPDATE.DAT`（大小 `53,544,672` 字节，SHA-256：`c0d4c31985aaf793e060924fbfdfbd7cf205a27986cda43c1806688e01523f89`）。
3. **Python 环境**：系统安装有 `Python 3.6` 及以上版本即可（纯标准库实现，无需 `pip install` 任何第三方依赖）。
4. **FAT32 格式内存卡**：准备一张格式化为 **FAT32** 的 SD 卡（`32GB` 及以下容量默认即为 FAT32；大容量卡可用分区工具格式化为 FAT32）。

#### 第一步：一键生成启动文件

```bash
python build.py FPUPDATE.DAT路径 -o dist
```

脚本会自动校验官方固件 SHA-256，默认生成 **1.02 MB 秒开机极速引导版** `ffboot.bin`（含开机绿灯指示、三段式 ARMv7 内存热补丁引擎与 [`patches/x100f_v212_crop_v4.json`](patches/x100f_v212_crop_v4.json) 中的全部 `607` 处修改），并自动执行构建后校验。*（如需旧版 `44.97 MB` 全量内存预加载版，可加 `--full` 参数。）*

#### 第二步：拷入 SD 卡根目录

将 `dist/` 目录下生成的两个文件直接复制到 **FAT32 内存卡根目录**：
- `ffsys.bin`（`2,048` 字节）
- `ffboot.bin`（`1,073,152` 字节 / `1.02 MB`；若加 `--full` 则为 `44,969,984` 字节）

#### 第三步：组合键开机体验

1. 相机确认关机并插入 SD 卡（若机内开启了“高性能模式”，首次切换前建议拔插一下电池确保彻底冷启动）。
2. **同时按住以下两个按键不放**：
   - **后指令波轮**（背屏右上方拇指波轮，垂直向机身内部按压下去，注意不是镜头同侧的前波轮）；
   - **顶部测光键**（快门转盘旁的小圆键）。
3. 保持按住上述两键的同时，拨动开机键至 **`ON`**。
4. 背部指示灯亮起**绿灯**，相机**约 1 秒即秒开机**进入取景界面，亮屏后即可松手。
5. 进入菜单“图像尺寸”：
   - 选择 **`16:9`** 即为 **`2.35:1`（`6000×2560`）**；
   - 选择 **`1:1`** 即为 **`XPan 65:24`（`6000×2208`）**；
   - 选择 **`3:2`** 仍为原厂 **`6000×4000`**。

---

## Repository Layout / 目录结构

- [`build.py`](build.py) — One-command user entrypoint (`FPUPDATE.DAT` → verified `1.02 MB` instant-boot `ffsys.bin` + `ffboot.bin`; supports `--full` for legacy `45 MB` image).
- [`patches/x100f_v212_crop_v4.json`](patches/x100f_v212_crop_v4.json) — Declarative patch (`153` `u16` edits + `454` `u32` edits).
- [`scripts/generate_crop_v4_patch.py`](scripts/generate_crop_v4_patch.py) — Reproducible script that generates `x100f_v212_crop_v4.json` with strict stock-byte assertions.
- [`scripts/build_fast_sd_boot.py`](scripts/build_fast_sd_boot.py) — Default **1.02 MB Micro Stage-1 Fast SD-Boot** builder (stock `loader` + 3-stage ARMv7 runtime RAM patcher with CP15 cache clean/invalidate).
- [`scripts/build_sd_boot.py`](scripts/build_sd_boot.py) — Legacy 45 MB full-RAM SD-boot packager + shared `ffsys.bin` / early green LED builder.
- [`scripts/inspect_dat.py`](scripts/inspect_dat.py) — `.DAT` container inspector, bitwise-NOT + `method4` LZSS decompressor, and crop geometry calculator.
- [`scripts/verify_patch.py`](scripts/verify_patch.py) — Post-build binary & static verifier (ARM32 branch bounds, VFP constants, `0x028b7ac8` JPEG whitelist, 16px MCU alignment).
- [`docs/REVERSE_ENGINEERING.md`](docs/REVERSE_ENGINEERING.md) — Detailed technical writeup of every patched subsystem and address in X100F `v2.12`.
- [`third_party/fujimod-recovery/`](third_party/fujimod-recovery/ATTRIBUTION.md) — Upstream GPL-2.0 X100F `v2.12` recipe, LED proofs, and tiny ARM32 preload/LED stubs from `justjake/fujimod`.

## Contributors & Acknowledgments / 贡献者与致谢

- **Contributors / 贡献者**:
  - **[@LUJUNRU123456](https://github.com/LUJUNRU123456)** — Project initiator, product direction & real-camera hardware verification on Fujifilm X100F (`v2.12`). / 项目发起、需求定义与富士 X100F 真机多轮实拍验证。
  - **Antigravity (Google DeepMind)** — ARMv7-A / VFPv3 firmware reverse engineering, declarative patch synthesis, static verification & tooling. / 固件逆向分析、补丁编写、静态反汇编校验与一键构建工具开发。
- **Acknowledgments / 致谢**: Built upon the foundational SD-card recovery research and open-source specifications of **[FujiMod](https://github.com/justjake/fujimod)** (`justjake/fujimod`) and the **[FujiHack](https://fujihack.org/)** community.

## Disclaimer & License / 免责声明与开源协议

- **Disclaimer**: Provided "AS IS" without warranty of any kind. While SD-card RAM boot performs zero writes to internal flash, you use custom firmware tools at your own risk.
- **License**: Distributed under the **GNU General Public License v2.0 (GPL-2.0)** — see [`LICENSE`](LICENSE).
