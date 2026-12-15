# Roadmap

This is a work in progress, published early so others can use it and help. Order is rough.

## Next

- **MCP server for AI agents.** A live emulator session as tools: `boot(image)`, `run(seconds)`, `press(key)`,
  `screenshot()`, `signal(hz, dbm)`, `audio_in(wav)`, `uart_read()`, `uart_write()`, `registers(chip)`. No Renode
  restart between steps. See [for-agents.md](for-agents.md).
- **Two radios on one air.** Transmit audio of one emulated radio becomes receive audio of another: test FT8 QSOs,
  CTCSS/DCS, DTMF between firmwares.
- **Receive audio from the air model**: a carrier with an attached WAV, demodulated FM into ADC1, instead of a
  separate `adc1 Stream`.
- **Speed.** Profile where Renode spends time per firmware; more fast paths; translation-cache tuning.

## Later

- UART-attached devices: Bluetooth module, GPS (NMEA from a file).
- SI4732 SSB patch download and RDS.
- Programming-cable protocol on UART4, so CPS / CHIRP-style tools can talk to the emulated radio.
- Bootloader update path (flash a `.btf` through the emulated stock bootloader).
- A Linux / macOS one-command setup and a container image.
- CI: run the regression on every push with firmware the CI may legally use (open-source builds).

## Done

- Boots stock V0.27, Ferrite, Hiram, RAD950, nicAI950, PocketFox, RadMod.
- Display, keys, side keys, PTT, two BK4829s with a shared air, SI4732, SPI flash, ADC/DAC/DMA/timers, clock tree.
- FT8 decoded by PocketFox from real recordings; FT8 signal generator.
- Web panel; regression; transmit audio capture.
- All code our own, 0BSD (the FT8 generator is an MIT port of ft8_lib).
