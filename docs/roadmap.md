# Roadmap

This is a work in progress, published early so others can use it and help. Order is rough.

## Next

- **Live FM/AM waveform demodulation** (beyond squelch-gated carrier-attached WAV audio).
- **Automated Linux CI run** of open-source firmware builds alongside `tools/check_smoke.py`.

## Later

- Full release publishing of pre-built portable bundles on GitHub Releases.

## Done

- Boots stock V0.27, Ferrite, Hiram, RAD950, nicAI950, PocketFox (with dummy SSB patch), RadMod.
- Display (with fast paths for Ferrite, Hiram, RAD950), keys, side keys, PTT, **EC11 rotary encoder** (`board Knob`, `PB4`/`PB5`), **accessory detect & audio routing** (`board Accessory`, `board AudioRoute`: `PC15`/`PE1`/`PB8`/`PC12`), power pin telemetry (`PA11`/`PB9`/`PA8`/`PE0`).
- Two BK4829s (`AfterFall` read timing, separate `CTC1`/`CTC2`, **CDCSS/DCS** Golay(23,12), **VOX**, hysteresis squelch, interrupts, scan, **DTMF & FSK RX/TX FIFO**, shared air).
- **Two radios on one virtual ether** (`emu/link_radios.py`: parallel lockstep, carrier, CTCSS, **BK4829 FSK TX→RX packet relay**, finished WAV forwarding, `--uart-a`/`--uart-b`, `--assert-link`, `--json`).
- **Receive audio from the air** (`bk0 SignalAudio`: squelch- and CTCSS-gated WAV streaming into `adc1`).
- **SI4732** (SSB patch download, configurable `PartNumber`, **RDS Group 0A/2A** generator, **virtual broadcast stations & FM/AM seek**).
- **SPI flash** profiles (`w25q128` 16 MB and `--flash zbit4m` 4 MB, JEDEC `5E 40 16`).
- **UART peripherals & bridges:** GPS NMEA-0183 (`USART3`, `PA8`), Bluetooth (`USART1`, `PB9`), TCP bridges (`--uart4-port`, `--bt-port`) and `tools/cps_probe.py` (read, multi-block `--dump`, `--write-file`; verified live against Stock V0.27).
- FT8 decoded by PocketFox from real recordings; FT8 signal generator; clean-room **APRS 1200-baud AFSK WAV generator** (`tools/aprsgen.py`); **tone/DTMF generator & WAV analyzer** (`tools/tonegen.py`, `tools/wavinfo.py`).
- Bilingual **RU/EN** web panel (`emu/webui.py`) with `--host`, **TX/RX LEDs & PWM backlight readout**, live **browser audio player** (`/audio-out`), **Cortex-M fault alert banner** (`/crash`), **Scenario Recorder** (`● Rec` → `/record.json`), **Battery/Charge/Temp controls**, rotary knob, live **UART4 console**, DTMF/RDS/VOX/DCS controls, CTCSS, GPS, power telemetry, audio, keys.
- **Container & portable bundle:** `Dockerfile` (Renode 1.17.1 + Python 3.11) and `tools/make_bundle.py` (audited clean-room ZIP builder, optional `--renode-dir`).
- **Auto-closing DAC WAVs** (`At32Dac.cs` closes triangle-mode `play_<n>.wav` after 200 ms `TMR6` idle).
- **Bootloader update tool** (`tools/flash_btf.py`, verified live against `--boot` with erase + reset), one-click launchers (`start-webui.bat`, `start-webui.sh`).
- Built-in profiler (`run.py --profile`), clean-room smoke suite (`tools/check_smoke.py`), hygiene/privacy auditor (`tools/audit_clean.py`), CI template (`tools/ci_check.yml`).
- **Live ADC1 tone synthesizer** (`adc1 Tone`, `Tone2`, `ToneStop`) without needing a WAV file.
- **KISS TNC & AX.25 UI probe** (`tools/kiss_probe.py`) over `--uart4-port` or `--bt-port`.
- **Starter firmware template** (`examples/hello-rt950/`: zero-SDK 0BSD bare-metal C, compiles to ~3 KB, packs with `fwpack.py`, passes `hw_lint.py` with `0 FAIL, 0 WARN`, verified by `tests/scenarios/hello_starter.json`).
- **`.btf` firmware packer** (`tools/fwpack.py`, verified round-trip with `fwunpack.py`) and **hardware safety linter** (`tools/hw_lint.py`).
- **Declarative JSON scenario runner** (`emu/scenario.py` + `tests/scenarios/*.json`) with radio, PA power, battery, speaker, halt, register, power, UART, and WAV audio assertions.
- **BK4829 selectivity, capture effect & audio telemetry:** `REG_43` narrow 12.5 kHz / wide 25 kHz filter (`RxBandwidth`), opt-in `Interference` (co-channel noise/glitch), `REG_6F` AF level, `TONE1`/`TONE2` (`REG_70..72`), PA power estimator (`TxPower`/`RadioPower`), and read-only `SpeakerState`.
- **SI4732 audio & SSB telemetry:** volume/mute (`0x4000`/`0x4001`), SSB BFO/bandwidth (`0x0100`/`0x0101`), `StationAudio` WAV streaming into `adc1` gated by mute/volume/power.
- **Dynamic battery, charging, temp sensor & power latch:** opt-in `adc1 BatteryAuto` (drain, charging via `BatteryCharge`/`ChargeRateMvPerSec`/`BatteryMaxMv`, and TX sag scaled by `REG_36`), `adc1 TempC`/`TempStatus` (`ch16`), `board PowerEnforce`/`PowerSwitch` (`PA11` latch halt).
- **Animated demo GIF builder** (`tools/make_demo_gif.py` + `docs/media/stock-fonts-demo.gif`): creates captioned looping GIF showcases from emulator LCD screenshots.
- **Full Stock V0.27 / RadMod stand-in fonts** (`tools/make_stock_fonts.py`): renders all 7 verified SPI font tables (large/small, plain and selected-band RGB565 digits + `13×24`, `8×16`, `6×12` 1-bpp ASCII) so frequencies, VFO labels, and menus are readable without a dump.
- **BK4829 trace exporter & diff tool** (`tools/trace_diff.py`): compares real-hardware CSV/JSON captures against `renode.log` (or two firmware runs) with volatile register filtering.
- **Turnkey CI kit for firmware authors** (`tools/setup_renode.py`, `tools/ci_firmware_template.yml`, `docs/ci-for-firmware-authors.md`): one-command portable Renode 1.17.1 setup and ready-to-copy GitHub Actions pre-flight workflow.
- **Pre-flight & debugging tools:** `tools/preflight.py` (drag-and-drop Web UI & CLI), `tools/crash_report.py` (`HardFault`/SCB decoder + `--elf`), **`tools/who_drew.py`** (`rt950.py who-drew` buffered `WatchRect` tracer + `--elf` symbolizer), `tools/screen_diff.py`, `tools/spi_inspect.py`.
- **Hardware map & bootloader safety:** CC0 EN/RU `docs/hardware-map.html`, `hw_lint.py --ptt` / `--boot` / `--screenshot`, `preflight.py --boot` (CLI + Web UI auto-detection via `/health`), and `0x7E0` stock bootloader tag validation across `fwunpack.py`/`fwpack.py`/`hello-rt950`.
- **W25Q read-range tracer & read-guided `caltrace.py`:** opt-in `W25qFlash` `TraceReads` / `TraceMin` / `TraceMax` logs exact `0x03`/`0x0B` read ranges per CS transaction, skipping unread calibration blocks automatically.
- **`hello-rt950` v2 & portable bundle checksums:** live `ADC1` ch1 `VBAT` readout, `BK4829 #0` TX + 1750 Hz tone on PTT (`preflight.py --ptt` → `0 FAIL, 0 WARN`), and `make_bundle.py --sha256`.
- **Automated end-to-end FT8 scenario:** `scenario.py` `ft8_stream` op synthesizes FT8 WAVs via `ft8gen.py` on the fly; `tests/scenarios/pocketfox_ft8_decode.json` verifies live PocketFox decode of `CQ UB3BIJ KO85` with zero binary WAVs in git.
- Regression (8/8 pixel-identical); transmit audio capture; `At32GpioPort` input-pin warning cleanup.
- MCP server for AI agents (`emu/mcp_server.py`) with `knob`, `indicators`, `signal_dcs`, `mic_level`, `analyze_audio`, `si_station`, `adc_tone`, `accessory`, `audio_route`, GPS, Bluetooth, power, RDS, `signal_audio`, DTMF, and FSK tools.
- All code our own, 0BSD (the FT8 generator is an MIT port of ft8_lib).
