<p align="center"><img src="docs/media/hero.png" alt="UB3BIJ RT-950 Pro Emulator: Hiram, PocketFox, Ferrite running in the emulator" width="100%"></p>

<h1 align="center">UB3BIJ · RT-950 Pro Emulator</h1>

<p align="center">
<b>Run unmodified Radtel RT-950 Pro firmware on a PC.</b><br>
See the screen, press the keys, put signals on the air, feed it audio, record what it transmits.<br>
<i>No radio, no flashing, no RF emitted.</i>
</p>

<p align="center">
<img alt="status" src="https://img.shields.io/badge/status-work%20in%20progress-e5473a">
<img alt="license" src="https://img.shields.io/badge/license-0BSD-d9b06a">
<img alt="docs license" src="https://img.shields.io/badge/docs-CC0-d9b06a">
<img alt="Renode" src="https://img.shields.io/badge/built%20on-Renode%201.17.1-6fe39a">
<img alt="platform" src="https://img.shields.io/badge/Windows%20%7C%20Linux-f4ecdf">
</p>

<p align="center"><a href="https://github.com/ARKIVE-SU/ub3bij-rt950-emulator/releases/latest/download/rt950-emulator-windows.zip"><b>⬇ Download for Windows</b></a> (nothing to install: unpack, run <code>start.bat</code>)<br>
<a href="docs/ru/00-bystryj-start.md"><b>По-русски: скачать и запустить за пять минут</b></a></p>

<p align="center"><a href="https://ub3bij.ru/rt950/"><b>🌐 Project page: ub3bij.ru/rt950</b></a></p>

<p align="center">💋 New: <a href="https://github.com/ARKIVE-SU/ub3bij-rt950-firmware"><b>UB3BIJ, my own pink firmware for this radio</b></a>. Drop its <code>.ffw</code> on the emulator, or <a href="https://ub3bij.ru/firmware/">press it in the browser</a></p>

<p align="center"><a href="README.ru.md">Читать по-русски</a> · <a href="docs/getting-started.md">Getting started</a> · <a href="docs/user-guide.md">User guide</a> · <a href="docs/ci-for-firmware-authors.md">CI for firmware authors</a> · <a href="docs/hardware-map.html">Hardware map</a> · <a href="docs/for-agents.md">For AI agents</a> · <a href="docs/architecture.md">How it works</a> · <a href="docs/roadmap.md">Roadmap</a></p>

---

> [!WARNING]
> **Work in progress.** This emulator is young (first published December 2026) and is developed in the open.
> It already boots more than ten different firmwares and decodes real FT8 off-air recordings, but much of the radio is
> modelled only as far as the firmwares need it. Read [What works](#what-works) before you rely on it.
> New pieces are published here as they are finished.

## What this is

The **Radtel RT-950 Pro** is a handheld transceiver built around an **Artery AT32F403A** (Cortex-M4F, 1 MB flash,
up to 224 KB RAM), two **Beken BK4829** RF transceivers, a **Skyworks SI4732** broadcast/HF receiver, an **ST7789V**
colour display and a **W25Q128** SPI flash. A small but busy community writes firmware for it: the stock Radtel
firmware, [Ferrite](https://github.com/FerriteFW/ferrite), [Hiram / RAD950](https://rad950.org), PocketFox (FT8),
BARA, [CEC Dock](https://github.com/phdlee/RT950-AppStore) with its App Store, nicFW / nicAI950, RadMod and others.

This project is a **whole-machine emulator** of that radio for [Renode](https://renode.io). It loads the **same
binary file you would flash** (a `.btf` / `.ffw` release, unpacked with `tools/fwunpack.py`) and runs it on a
simulated RT-950 Pro: the CPU executes the firmware's real instructions, and every chip the firmware talks to is a
model that answers the way the hardware does.

## Who it is for

| You are… | What the emulator gives you |
|---|---|
| **A firmware developer** (Ferrite, Hiram, PocketFox, nicFW, your own) | Boot your build without flashing a radio. Reproduce a crash at boot and step through it with GDB, find which code draws a pixel, check a UI change on every firmware version in one command. Exercise transmit logic with **no RF leaving the room**. |
| **An AI coding agent**, or someone driving one | A closed loop without hardware: build → run headless → read the screen as a PNG, the UART log, the transmit audio as WAV → change → repeat. An **MCP server** (`emu/mcp_server.py`) gives an agent a live emulator as tools: boot, run, press keys, PTT, put signals on the air, read the screen as an image. See [For AI agents](docs/for-agents.md) for an honest account of what this does and does not give you. |
| **A tester / CI** | `emu/regress.py` runs every firmware through a scripted scenario and compares the screen pixel for pixel. |
| **A reverse engineer** | Trace every peripheral access, every SPI flash command, every BK4829 register write; map a firmware's resources (see [the stock SPI map](docs/ru/06-stock-spi-map.md)). |
| **A radio amateur** | Try a firmware's menus before you flash it. [Read your own radio by Bluetooth](docs/user-guide.md#your-own-radios-data-without-a-cable) (stock firmware, reading only), edit its channels as a table or a CHIRP CSV, and see the result in the emulator; show a firmware on a big screen, learn how the radio works inside. |

It is **not** a replacement for a real radio: the RF chips are behavioural models (they report signal strength and
squelch, they do not demodulate), and it is not cycle-accurate. See [Limitations](#limitations).

## What works

Tested firmwares (December 2026). "Reaches" means the firmware's own code runs to that screen on the emulated radio.

| Firmware | State in the emulator |
|---|---|
| **Hiram** (RAD950-Mode, TX build) | Setup wizard → main screen with three VFOs; keys and side keys; the **S-meter rises** for a carrier put "on the air"; **PTT transmits** (region US) and the transmit audio is captured; menus; key beeps recorded as WAV. |
| **PocketFox 0.9.5** (FT8) | Boots at 240 MHz with 224 KB RAM; **decodes real FT8 recordings** (4 of the 5 stations in an ft8_lib test file; it misses the −16 dB one); clock set through its console. Shows "no SSB patch" as shipped (the patch is not ours to give); with a dummy patch bundle (`tools/make_dummy_ssbpatch.py`) it loads the patch into the emulated SI4732 and opens its FT8 screen on 10 m. |
| **Ferrite 0.9.14, 0.9.17, 0.9.18** | Passes its MCU / SPI flash / BK4829 / SI4732 self-checks; setup wizard, menus, key help; **transmits on PTT** on 145.500 with a calibration in the flash (0.9.17, 0.9.18). |
| **RAD950** | Setup wizard. |
| **nicAI950** | Main screen; battery reads 7.59 V. |
| **BARA 2.0.0, 2.3.2** | Main screen with channels, S-meter, menus, bands, Scope. 2.2 and newer come as two files, `.btf` and `.ext.bin`: give the emulator both. FT8 and SSB need the SSB patch from BARA App, which is not ours to give. |
| **Stock V0.27, V0.29** | Main screen and menus with keys. Proprietary fonts/icons live in the radio's SPI flash (not public); `tools/make_stock_fonts.py` now generates all **7 stand-in font tables** (large/small digits, plain and for the selected band, plus 3 ASCII menu fonts) so frequencies, VFO labels, and menu text are completely readable without a dump. |
| **RadMod V1.0 Alpha2** | Same as stock. |
| **CEC Dock** beta 0.5 (firmware 1.9) | Skin, icon menu, setup, and its **App Store**: the start page installs apps, skins and keyboards from the author's catalogue, and they run: 112 of the 113 apps in the December 2026 catalogue were started and answer the keys (3D games at 0.6 to 1 of real time). CEC Digital **decodes FT8** from a WAV. |
| **PocketFox 1.0.0-rc1, Ferrite XL, BARA for BT-9000, Monkey Talkie JL1, Dipole, rt950-community** | Newest releases on 25 December 2026: start, draw their screens and pass the pre-flight check. Not walked further than that. |

Hardware covered: CPU and clocks (120 / 240 MHz, from the firmware's own settings), interrupts, DMA, timers, GPIO,
flash controller and option bytes, ADC (battery; receive audio in), DAC (transmit audio and beeps out), UARTs,
SPI flash (`w25q128` 16 MB or `--flash zbit4m` 4 MB, JEDEC `5E 40 16`), display (with fast paths for Ferrite, Hiram
and RAD950), key matrix, side keys and PTT, accessory detect & audio route pins (`board Accessory`, `board AudioRoute`: `PC15`/`PE1`/`PB8`/`PC12`), power/enable pin telemetry (`board Power`: `PA11`, `PB9`, `PA8`, `PE0`),
GPS NMEA-0183 (`USART3`, `PA8`, disabled by default), Bluetooth transparent UART (`USART1`, `PB9`, `--bt-port`),
CPS/CHIRP TCP bridge on `UART4` (`--uart4-port`, verified with `tools/cps_probe.py`), two BK4829 (`AfterFall` read
timing, register file, RSSI, noise,
squelch with hysteresis, interrupts, CTCSS detection with separate `CTC1`/`CTC2`, CDCSS/DCS Golay(23,12), VOX, `REG_43` narrow/wide selectivity, opt-in `Interference` capture effect, `REG_6F` AF level, frequency scan, DTMF & FSK RX/TX FIFO, receive and transmit sound path (filters, emphasis, gains, limiter); shared "air"),
SI4732 (command set, SSB patch download, configurable `PartNumber`, RDS Group 0A/2A generator, virtual broadcast stations & FM/AM seek, `AudioStatus` vol/mute/SSB BFO/BW & `StationAudio` WAV streaming, always ready), watchdog (a firmware that stops feeding it is restarted, as on the radio), pin remapping.
Tools: `emu/link_radios.py` links two emulated radios in one shared virtual ether in parallel (`--fast`, `--uart-a`/`--uart-b`, `--assert-link`, `--json`: carrier, CTCSS, RX dBm, WAV audio);
`bk0 SignalAudio` plays a carrier-attached WAV into `adc1` when squelch opens; `adc1 Tone`/`Tone2` synthesizes live
tones into `adc1`; `tools/aprsgen.py` generates clean-room 1200-baud AFSK APRS WAV packets; `tools/kiss_probe.py`
frames/decodes KISS AX.25 APRS over TCP; `tools/tonegen.py` / `tools/wavinfo.py` generate and analyze tones/DTMF WAVs; `start-webui.bat` / `start-webui.sh` launch the Web UI in one step;
`run.py --profile` samples PC hotspots; `tools/check_smoke.py` runs clean-room smoke checks; `tools/audit_clean.py` checks SPDX headers and clean-room hygiene; `tools/fwpack.py` packs raw `.bin` images into `.btf`;
`tools/hw_lint.py` checks real-radio safety invariants (header, Cortex-M4 fault state via `tools/crash_report.py`, `PA11` latch, `BK4829` TX/PA registers, unhandled I/O, optional `--ptt` active TX/release check, `--boot` real-bootloader handoff verification, `--elf`, and `--screenshot`);
`tools/crash_report.py` diagnoses silent Cortex-M4 `HardFault` / `BusFault` / `MemManage` / `UsageFault` traps (`ICSR`/`CFSR`/`HFSR`/`MMFAR`/`BFAR`, stacked exception frame unwind, and `arm-none-eabi-addr2line` symbolization with `--elf`);
`tools/preflight.py` (`start-preflight.bat` / `start-preflight.sh`) provides a one-click drag-and-drop `.btf`/`.ffw`/`.bin` pre-flight checker (with optional `--boot` bootloader check) and a standalone RU/EN HTML report with embedded LCD screenshot;
`tools/setup_renode.py` installs portable Renode 1.17.1 in one command and `tools/ci_firmware_template.yml` adds automated pre-flight CI to any firmware repository (see [CI for firmware authors](docs/ci-for-firmware-authors.md));
`tools/caltrace.py` traces which SPI calibration bytes affect which BK4829 register writes (differential RX/TX pass, accelerated by opt-in `W25qFlash` `TraceReads` read-range logging);
`tools/spi_inspect.py` maps, annotates, hexdumps, and diffs SPI flash images (known calibration and font regions, sector/byte hunks; pair with `spi2.spiFlash Dump` / `scenario.py` `spi_dump`);
`tools/trace_diff.py` exports and compares BK4829 register traces between real-hardware logic analyzer captures (CSV/JSON) and `renode.log`;
`tools/screen_diff.py` compares two LCD PNG screenshots with pixel counts, bounding box, `lcd WatchRect` hint, and a 3-panel `Before | Diff | After` highlight (auto-generated by `emu/regress.py` on failure);
`tools/make_demo_gif.py` builds captioned animated GIF showcases from LCD screenshots (example: [Stock V0.27 + 7 stand-in fonts](docs/media/stock-fonts-demo.gif));
`rt950.py` is the unified root CLI entry point (`python rt950.py webui|check|lint|run|scenario|inspect|spi|diff|smoke|regress|bundle|...`);
`examples/hello-rt950/` is a zero-SDK 0BSD bare-metal C starter firmware (LCD, interactive `UART4` console `help`/`id`/`vbat`/`rx`/`tx`/`rssi`, BK4829 ID & RX RSSI/SQ, live `ADC1` VBAT, PTT → BK4829 TX + 1750 Hz tone; passes `preflight.py --ptt` with `0 FAIL, 0 WARN`);
`docs/hardware-map.html` is an interactive EN/RU hardware coverage diagram;
`tools/make_bundle.py` builds a clean portable ZIP (with optional `--sha256` checksum; `Dockerfile` runs the emulator in a container);
`emu/scenario.py` runs declarative JSON firmware tests (`tests/scenarios/`, including `ft8_stream` end-to-end PocketFox FT8 decode `pocketfox_ft8_decode.json`, `aprs_stream`, `spi_dump`, and visual `assert_screen_matches`);
`webui.py` has a RU/EN toggle, `--host`, TX/RX LEDs and backlight readout, PA power tier badge,
live audio playback (`/audio-out`), Web Audio virtual speaker (BK4829 `TONE1`/`TONE2` & squelch hiss gated by `PE1`),
dynamic Battery & Power panel (`adc1 BatteryAuto` TX sag & drain), opt-in `PA11` power-latch enforcement (`board PowerEnforce`),
rotary encoder knob (`[`/`]`), live UART4 console, Save PNG / Save SPI downloads (`/lcd.png?download=1`, `/spi-dump`, `SPI` telemetry), and DCS/DTMF/RDS/VOX controls.

## Quick start

**Windows, one click:** download `rt950-emulator-windows.zip` from [Releases](https://github.com/ARKIVE-SU/ub3bij-rt950-emulator/releases/latest), unpack it and
run `start.bat`. Python and Renode are inside; nothing is installed. The start page opens in the browser: press
**show the example**, or drop a `.btf` / `.ffw` file there. No radio firmware is included except our own small demo.
The link **the radio's channels as a table** on that page reads your radio by Bluetooth, edits its channels and shows them
in the emulator. It never writes to a radio. **check** beside a firmware looks for trouble before you flash it.
**Apps for CEC Dock** opens its App Store. The emulated radio remembers its settings; **reset** beside a firmware forgets them.
Something wrong? **Report a problem** in the radio's panel makes a zip to attach to an
[issue](https://github.com/ARKIVE-SU/ub3bij-rt950-emulator/issues): your words, the screen, the last keys and the log, no personal files.

**From the source:**

```bash
# Quick unified CLI (python rt950.py --help lists every command):
python rt950.py setup --install                          # portable Renode 1.17.1 (Windows / Linux)
python rt950.py check firmware.btf --ptt --html r.html   # pre-flight safety check
python rt950.py webui work/hiram-tx/mcu.bin --fast       # browser UI with live 4x Fast toggle
python rt950.py inspect firmware.btf                     # read-only header/tag/key check
python rt950.py smoke                                    # clean-room self-test
```

Or run the individual scripts directly:

```bash
# 1. Renode 1.17.1: unpack the portable build into tools-bin/renode_1.17.1-portable/ (or set RENODE=/path/to/renode)
# 2. Python 3.10+ with Pillow (screenshots); numpy and scipy for the audio tools
pip install pillow numpy scipy
# 3. a firmware file you are allowed to use, e.g. a Ferrite or Hiram release
python tools/fwunpack.py hiram-tx.ffw                    # -> work/hiram-tx/mcu.bin, spi.img
# 4. run it for 6 virtual seconds, press # (setup, page 1), take a screenshot
python emu/run.py work/hiram-tx/mcu.bin --seconds 6 --then '0|keypad Press "HASH" 150' --then "1|shot"
# 5. or play with it in the browser
python emu/webui.py work/hiram-tx/mcu.bin                # then open http://127.0.0.1:8950
```

Full instructions: **[Getting started](docs/getting-started.md)** · everything you can do: **[User guide](docs/user-guide.md)**.

## Highlights

- **Unmodified binaries.** No firmware patches, no symbol files needed. Speed-ups ("fast paths") find firmware
  routines by their machine code and do the same work in the model; `--exact` turns them off.
- **The air.** `bk0 Signal 146520000 -73` puts a carrier on 146.520 MHz at −73 dBm; both receivers see it, with the
  right fall-off off channel. The web panel has a box for it.
- **Audio both ways.** `adc1 Stream @rx.wav` feeds any WAV into the receive-audio ADC (filtered and resampled to the
  rate the firmware samples at); every DAC playback (transmit audio, beeps) is saved as `play_<n>.wav`.
- **FT8 end to end.** `emu/ft8gen.py "CQ UB3BIJ KO85" out.wav` makes a valid FT8 signal; PocketFox decodes it.
- **Clock tree from the registers.** A firmware that runs the core at 240 MHz gets its timers, SysTick and CPU speed
  scaled to match, with no per-firmware settings.
- **Regression in one command.** `python emu/regress.py` (the references are made from your own firmware files).

## Limitations

The honest list; the plan to fix them is in [the roadmap](docs/roadmap.md).

- **Speed:** on a desktop PC from 2012 (AMD FX-8350) the ten firmwares measured run at 1.0 (BARA) to 8 times real time on
  their main screens (the web panel holds them to 100%), and at 1.3 to 3.3 with keys pressed all the time. The emulator
  starts in about 7 s; the first seconds of a boot run at 0.9 to 4.8 of real time. A firmware
  that draws through a routine the emulator does not recognise is slower while it draws. Measure your own: `python tools/metrics.py speed work/NAME/mcu.bin`.
- **How much of the hardware:** of the 272 registers and chip commands that eight firmwares use in their first seconds, 237
  (87%) do something in the emulator: they change a level, an event, the sound or the picture, or what the emulator
  calculates from them (panel voltages, the voice on the air). The rest are kept without effect: nine BK4829 registers
  nobody has described publicly, seven of its fine adjustments, the gamma and fine timing of the display, and 15 processor
  registers such as ADC sampling times. `python tools/metrics.py coverage work/NAME/mcu.bin` lists them for your firmware;
  `--deep` presses every key first. (0.2.13 and 0.2.14 said 79% and 92%: that count took every known processor
  register as working. Counted as now, they were 69% and 82%.)
- **RF is behavioural.** The BK4829 model keeps registers, reports RSSI / noise / squelch for the carriers you place
  and knows when the firmware transmits. It does not demodulate or modulate: receive audio is the WAV you feed in,
  passed through the filters and gains the firmware has set.
- **Not cycle-accurate.** Busy-wait delays end early on purpose; code that measures its own speed sees odd numbers.
- **Missing:** USB, running the SI4732 SSB patch (the download is emulated, the patch code is not), battery charging, the stock
  bootloader's update mode (the bootloader itself can be loaded with `--boot`).
- **Stock resources:** the stock firmware's fonts and icons are in the radio's SPI flash. They are Radtel's and are
  not distributed here; read them from your own radio (for example with a read-only flash backup tool).
- **No firmware is included.** Bring your own files, under their own licenses.

## Documentation

| Document | What is in it |
|---|---|
| [Getting started](docs/getting-started.md) | Install, get a firmware file, first run, first screenshot |
| [User guide](docs/user-guide.md) | `run.py`, the web panel, every monitor command, audio, the air, FT8, regression |
| [For AI agents](docs/for-agents.md) | How an agent can use the emulator to develop firmware, honestly: what it can verify and what it cannot |
| [How it works](docs/architecture.md) | Renode, the platform file, each model, fast paths, clocks, timing |
| [Hardware map](docs/hardware.md) | RT-950 Pro chips, pins and buses as the emulator wires them |
| [References](docs/references.md) | Datasheets, firmware projects and community knowledge this work stands on |
| [Roadmap](docs/roadmap.md) | What is next: two linked radios, receive audio from the air model, speed |
| [Provenance](PROVENANCE.md) | Where every idea and fact came from |
| [Журнал работ (RU)](docs/ru/05-zhurnal.md) | Day-by-day development log, in Russian |

## License

Everything written for this project is released under the **[0BSD license](LICENSE)** (code) and
**[CC0 1.0](LICENSES/CC0-1.0.txt)** (documentation and pictures made by the project): use it for anything, with or
without credit. Exceptions, each marked in the file itself:

- `emu/ft8gen.py` is a port of [ft8_lib](https://github.com/kgoba/ft8_lib) and stays under its **MIT** license.
- `ref/at32f403a.svd` is Artery's device description as shipped in the
  [at32f4xx-pac](https://github.com/kossnikita/at32f4xx-pac) crate (MIT / Apache-2.0).
- Screenshots show **third-party firmware** (Hiram, Ferrite, PocketFox, Radtel stock, …). What those screens show
  belongs to the firmware authors; they are here only to document what the emulator runs.

Firmware names are used only to say what the emulator runs; this project is not affiliated with Radtel or with any
firmware project.

## Thanks

To the people whose public work made this possible: the [Renode](https://renode.io) team at Antmicro;
Alex Harvey VA7IF and the [Ferrite](https://github.com/FerriteFW/ferrite) project, whose open source told us how the
hardware is wired; [JKI757](https://github.com/JKI757/radtel-950-pro) for the pinout and the V0.27 analysis;
theint3rn, whose [D168UV-EMU](https://github.com/theint3rn/D168UV-EMU) showed that an AT32F403A radio can be emulated
in Renode; Matt Murphy NQ6N and the RAD950 / Hiram project; SQ5FOX for PocketFox; Kārlis Goba for ft8_lib;
nicsure for nicFW and the BK4829 register table; Dušan Simić for the open [BK4819/BK4829 knowledge base](https://github.com/dusansimic/bk4819-bk4829); Jason Martin (`jaymart1983`) for the `Bk4829.cs` read-timing bug report and hardware confirmations (`2×BK4829`, Zbit 4 MB flash, `PA11`/`PB9`, `SI4732` PN). Details in [PROVENANCE.md](PROVENANCE.md).

<p align="center"><sub>Made at the UB3BIJ station, KO85, Moscow · <a href="https://ub3bij.ru">ub3bij.ru</a> · 73 & 88</sub></p>
