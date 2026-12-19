# Roadmap

This is a work in progress, published early so others can use it and help. Order is rough.

## Next

- **Bootloader update path** (flash a `.btf` through the emulated stock bootloader).
- **C# model build cache** to shave ~10 s off every `run.py` / `regress.py` start.
- **Portable Windows bundle** (Renode + emulator + open firmware, no Python install needed).
- **Live FM/AM waveform demodulation** (beyond squelch-gated carrier-attached WAV audio).

## Later

- A Linux / macOS one-command setup and a container image.
- Full CI regression on open-source builds (`tools/ci_check.yml` template already runs `tools/check_smoke.py`).

## Done

- Boots stock V0.27, Ferrite, Hiram, RAD950, nicAI950, PocketFox (with dummy SSB patch), RadMod.
- Display (with fast paths for Ferrite, Hiram, RAD950), keys, side keys, PTT, power pin telemetry (`PA11`/`PB9`/`PA8`/`PE0`).
- Two BK4829s (`AfterFall` read timing, separate `CTC1`/`CTC2`, hysteresis squelch, interrupts, scan, shared air).
- **Two radios on one virtual ether** (`emu/link_radios.py`: carrier, CTCSS, finished WAV forwarding).
- **Receive audio from the air** (`bk0 SignalAudio`: squelch- and CTCSS-gated WAV streaming into `adc1`).
- **SI4732** (SSB patch download, configurable `PartNumber`, **RDS Group 0A/2A** generator).
- **SPI flash** profiles (`w25q128` 16 MB and `--flash zbit4m` 4 MB, JEDEC `5E 40 16`).
- **UART peripherals & bridges:** GPS NMEA-0183 (`USART3`, `PA8`), Bluetooth (`USART1`, `PB9`), TCP bridges (`--uart4-port`, `--bt-port`) and `tools/cps_probe.py` (verified live against Stock V0.27).
- FT8 decoded by PocketFox from real recordings; FT8 signal generator.
- Bilingual **RU/EN** web panel (`emu/webui.py`) with CTCSS, GPS, power telemetry, audio, keys.
- Built-in profiler (`run.py --profile`), clean-room smoke suite (`tools/check_smoke.py`), CI template (`tools/ci_check.yml`).
- Regression (8/8 pixel-identical); transmit audio capture.
- MCP server for AI agents (`emu/mcp_server.py`) with GPS, Bluetooth, power, RDS, and `signal_audio` tools.
- All code our own, 0BSD (the FT8 generator is an MIT port of ft8_lib).
