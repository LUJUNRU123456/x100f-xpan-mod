# Upstream Attribution — FujiMod Recovery Assets

The files in this directory (`third_party/fujimod-recovery/`) are derived from or copied verbatim from the open-source **[FujiMod](https://github.com/justjake/fujimod)** project (`crates/recovery` and `catalog/recovery`), distributed under the **GNU General Public License, Version 2 (GPL-2.0)**.

## Included Files & Provenance

| File | Origin in `justjake/fujimod` | Role |
| :--- | :--- | :--- |
| `x100f-212.recipe.json` | Filtered `x100f-212` entry from `catalog/recovery/recipes.generated.json` | Section layout, DDR header slice offsets, and SHA-256 verification hashes for official Fujifilm X100F v2.12 firmware (`FPUPDATE.DAT`). Contains zero firmware code. |
| `x100f-212.green-led.json` | Filtered `x100f-212` entry from `catalog/recovery/green-led.generated.json` | SHA-256 proofs for verifying GPIO port/pin descriptors of the X100F rear status LED. Contains zero firmware code. |
| `xpp-preloaded.generated.{bin,json}` | `crates/recovery/assets/xpp-preloaded.generated.{bin,json}` | 80-byte position-independent ARM32 stub for X-Processor Pro (Agate) preloaded RAM startup (`crates/recovery/src/xpp.rs`). |
| `early-led-arm.generated.{bin,json}` | `crates/recovery/assets/early-led-arm.generated.{bin,json}` | 472-byte position-independent ARM32 GPIO writer (`crates/recovery/src/early_led.rs`) that lights the rear status LED green at RAM entry before handing control to the stock reset entry. |
| `green-led-arm.generated.{bin,json}` | `crates/recovery/assets/green-led-arm.generated.{bin,json}` | 372-byte standalone diagnostic ARM32 GPIO writer (`crates/recovery/src/green_led.rs`) that lights the rear status LED green and sleeps in `WFE`. |

## License

All files in this directory and the overall repository are licensed under **GPL-2.0** (see [`../../LICENSE`](../../LICENSE)). Special thanks to the **FujiMod** (`justjake/fujimod`) and **FujiHack** (`fujihack.org`) communities for their foundational research on Fujifilm camera internals and safe SD-card RAM boot tooling.
