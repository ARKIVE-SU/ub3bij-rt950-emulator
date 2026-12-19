<!-- SPDX-License-Identifier: CC0-1.0 -->
# Automated CI & Pre-Flight Checks for Firmware Authors

Add the UB3BIJ RT-950 Pro Emulator to your firmware repository so every push and pull request is automatically checked before anyone flashes a real radio.

## 1. One-command Renode setup

```bash
python tools/setup_renode.py --check
python tools/setup_renode.py --install
```

It downloads the official portable **Renode 1.17.1** build for Windows or Linux into `tools-bin/renode_1.17.1-portable/` (override with `--platform linux|windows` or `RENODE=/path/to/renode`).

## 2. Copy the GitHub Actions template

Copy [`tools/ci_firmware_template.yml`](../tools/ci_firmware_template.yml) into your firmware repo as `.github/workflows/rt950-emu.yml`, then fill in:

- your firmware build step,
- `FIRMWARE_BTF` (path to the `.btf` or `.ffw` artifact),
- optional `SCENARIO_JSON` + `MCU_BIN` to test keys, knob, UART, GPS, CTCSS/DCS, or WAV audio.

On every CI run, GitHub uploads `preflight-report.html` (standalone RU/EN report with an embedded LCD screenshot) and `preflight-report.json`.

## 3. Run the exact same pipeline locally

```bash
python examples/hello-rt950/build.py
python tools/preflight.py work/hello-rt950/hello.btf --seconds 0.5 --ptt --html work/ci-dryrun/preflight.html --json work/ci-dryrun/preflight.json
python emu/scenario.py tests/scenarios/hello_starter.json --image work/hello-rt950/mcu.bin
```

## What CI catches automatically

| Check | Why it matters on a real radio |
|---|---|
| Vector table & `0x3E0` + `0x7E0` tags | The 12 KB stock bootloader checks `"RT-950      "` at `0x080037E0` (`0x7E0`) — without it the radio hangs on the update screen. |
| Boot & fault state | Catches HardFaults, zero PC, or halted CPU at startup. |
| `PA11` (`PWR_HOLD`) latch | Real hardware powers off as soon as the user releases the power switch if `PA11` is not held high. |
| ST7789V LCD activity | Verifies the firmware actually writes pixels to the display. |
| `BK4829` TX PA/LDO safety (`--ptt`) | Flags TX active with PA bias `0` or DSP/XTAL/BG off, and fails if TX stays stuck after PTT release. |
| Unhandled peripheral I/O | Highlights missing drivers or wrong register addresses in `renode.log`. |

> **Honest limit:** the emulator models chip logic and behavior, not RF physics. Real transmit Watts, SWR, harmonics, and PA thermals must always be tested on real hardware with a dummy load.

## Быстрый старт (RU)

1. Установка Renode 1.17.1 одной командой: `python tools/setup_renode.py --install`.
2. Скопируйте `tools/ci_firmware_template.yml` в `.github/workflows/rt950-emu.yml` своего репозитория прошивки и укажите команду сборки + путь к `.btf`/`.ffw`.
3. На каждом коммите GitHub Actions прогонит `preflight.py --ptt`, проверит теги загрузчика (`0x3E0` и `0x7E0`), `PA11`, экран, регистры `BK4829` при PTT и прикрепит готовый HTML-отчёт со скриншотом экрана.
