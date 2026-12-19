# Roadmap

This is a work in progress, published early so others can use it and help. Order is rough.

## Next

- **Portable Windows bundle** (Renode + emulator + open firmware, no Python install needed).
- **Live FM/AM waveform demodulation** (beyond squelch-gated carrier-attached WAV audio).

## Later

- A Linux / macOS one-command setup and a container image.
- Full CI regression on open-source builds (`tools/ci_check.yml` template already runs `tools/check_smoke.py`).

## Done

- Boots stock V0.27, Ferrite, Hiram, RAD950, nicAI950, PocketFox (with dummy SSB patch), RadMod.
- Display (with fast paths for Ferrite, Hiram, RAD950), keys, side keys, PTT, **EC11 rotary encoder** (`board Knob`, `PB4`/`PB5`), power pin telemetry (`PA11`/`PB9`/`PA8`/`PE0`).
- Two BK4829s (`AfterFall` read timing, separate `CTC1`/`CTC2`, **CDCSS/DCS** Golay(23,12), **VOX**, hysteresis squelch, interrupts, scan, **DTMF & FSK RX/TX FIFO**, shared air).
- **Two radios on one virtual ether** (`emu/link_radios.py`: carrier, CTCSS, finished WAV forwarding).
- **Receive audio from the air** (`bk0 SignalAudio`: squelch- and CTCSS-gated WAV streaming into `adc1`).
- **SI4732** (SSB patch download, configurable `PartNumber`, **RDS Group 0A/2A** generator).
- **SPI flash** profiles (`w25q128` 16 MB and `--flash zbit4m` 4 MB, JEDEC `5E 40 16`).
- **UART peripherals & bridges:** GPS NMEA-0183 (`USART3`, `PA8`), Bluetooth (`USART1`, `PB9`), TCP bridges (`--uart4-port`, `--bt-port`) and `tools/cps_probe.py` (read, multi-block `--dump`, `--write-file`; verified live against Stock V0.27).
- FT8 decoded by PocketFox from real recordings; FT8 signal generator; clean-room **APRS 1200-baud AFSK WAV generator** (`tools/aprsgen.py`); **tone/DTMF generator & WAV analyzer** (`tools/tonegen.py`, `tools/wavinfo.py`).
- Bilingual **RU/EN** web panel (`emu/webui.py`) with rotary knob, live **UART4 console**, DTMF/RDS controls, CTCSS, GPS, power telemetry, audio, keys.
- **Bootloader update tool** (`tools/flash_btf.py`, verified live against `--boot` with erase + reset), one-click launchers (`start-webui.bat`, `start-webui.sh`).
- Built-in profiler (`run.py --profile`), clean-room smoke suite (`tools/check_smoke.py`), hygiene/privacy auditor (`tools/audit_clean.py`), CI template (`tools/ci_check.yml`).
- Regression (8/8 pixel-identical); transmit audio capture; `At32GpioPort` input-pin warning cleanup.
- MCP server for AI agents (`emu/mcp_server.py`) with `knob`, `signal_dcs`, `mic_level`, `analyze_audio`, GPS, Bluetooth, power, RDS, `signal_audio`, DTMF, and FSK tools.
- All code our own, 0BSD (the FT8 generator is an MIT port of ft8_lib).
