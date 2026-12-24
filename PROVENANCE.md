# Provenance

Where every part of this repository came from, and under what terms. Kept so anyone can check that the project's
own code is free to use under [0BSD](LICENSE).

**Rule:** the code in this repository was written for this project. Other projects were used as sources of **facts**
(register addresses, pin assignments, protocol formats, chip behaviour) and of **ideas**; each one is credited below.
The only third-party code included is `emu/ft8gen.py` (MIT, marked in the file). Earlier private versions of this
emulator contained GPL-3.0 files from theint3rn's emulators; they were replaced by our own implementations before
publication and are not in this repository's history.

## Our code

| File | Written from | Credits for facts / ideas |
|---|---|---|
| `emu/rt950.repl` | Artery SVD (addresses, IRQ numbers), AT32F403A reference manual | Pin wiring: FerriteFW/ferrite `firmware/src/board.rs`. The approach of describing an AT32F403A radio in Renode: theint3rn's D168UV-EMU / D890UV-EMU |
| `emu/run.py` | — | Layout of a Renode-driven run script: theint3rn's emulators. Chip ID 0x70050344: Ferrite `chipid.rs` |
| `emu/webui.py` | — | Idea of a browser panel driving Renode's monitor over TCP in time slices: theint3rn's emulators |
| `emu/start.py`, `emu/channels_page.py`, `start.bat` | — | — |
| `emu/models/Rt950Idle.cs` | Our measurements of stock's main loop; FreeRTOS's idle task as seen in PocketFox's machine code | — |
| `emu/regress.py` | — | — |
| `tools/channels.py` | — | 32-byte channel record: facts from bartasx/Radtel-RT-950-PRO-bluetooth-reverse-engineering (MIT); columns: CHIRP's CSV format (facts) |
| `tools/fw_watch.py` | — | Menu layout: Ferrite's manual (facts) |
| `emu/mcp_server.py` | MCP Python SDK (MIT) as a dependency, not included | — |
| `emu/models/At32Crm.cs` | AT32F403A RM ch. 4 | PLL formula cross-checked with ArteryTek's firmware library `crm_clocks_freq_get` (Apache-2.0, facts only) |
| `emu/models/At32Timer.cs` | RM ch. 14 | Behaviour Ferrite's `hal/time_driver.rs` relies on |
| `emu/models/At32GpioPort.cs` | RM ch. 7; extends Renode's `STM32F1GPIOPort` (MIT) | — |
| `emu/models/At32Dma.cs` | RM ch. 9 | — |
| `emu/models/At32Adc.cs` | RM ch. 19 | Audio input pin and TMR4/DMA1 pacing: PocketFox (facts) |
| `emu/models/At32Dac.cs` | RM ch. 20 | Idea of capturing DAC output to a file: theint3rn's D890UV-EMU |
| `emu/models/At32Flash.cs` | RM ch. 5 | User system data / EOPB0 format: PocketFox `agent-docs/ram-224k.md` (facts) |
| `emu/models/Dwt.cs` | ARMv7-M architecture manual | Idea of advancing CYCCNT on each read: theint3rn's D890UV-EMU |
| `emu/models/Rt950Lcd.cs` | ST7789V datasheet | Wiring: Ferrite `board.rs`; `DataPixels16` fast path for Hiram/RAD950 16-bit pixel loops |
| `emu/models/Rt950Keypad.cs` | — | Matrix layout: Ferrite `crates/ferrite-core/src/keys.rs` (facts) |
| `emu/models/Rt950Gps.cs` | Standard NMEA-0183 (`$GPGGA`, `$GPVTG`, `$GPZDA`) | `USART3` 9600 / `PA8` `GPS_PWR_N`: Ferrite `board.rs`, community hardware notes (facts) |
| `emu/models/Rt950Bt.cs` | — | `USART1` (PA9/PA10) transparent UART bridge and `PB9` `BT_PWR_EN`: community notes (facts) |
| `tools/cps_probe.py` | — | RT-950 Pro CPS UART framing (`PROGRAMBT9000U`, `F`, `M`, `S`, `R`, `E`): community notes (facts) |
| `emu/models/Rt950Board.cs` | — | Pin roles: Ferrite `board.rs`, JKI757's pinout; `PA11` (`PWR_HOLD`) / `PB9` (`BT_PWR_EN`): Jason Martin (`jaymart1983`) |
| `tools/ble_backup.py` | Our own code, read only; checked against stock V0.27 in the emulator | BLE characteristics, handshake and memory ranges: facts from [bartasx](https://github.com/bartasx/Radtel-RT-950-PRO-bluetooth-reverse-engineering) (MIT) |
| `tools/make_menu_tiles.py` | Our own drawings | Where stock keeps its menu tiles, and their size: Ferrite's manual (BACKUP-12.3) and stock's behaviour in the emulator |
| `emu/models/Bk4829.cs` | Our own state machine; Beken BK4819 V3 register list (squelch, interrupts, CTCSS, scan); BK4829 power-on values, `REG_02` latch, `REG_37`, `REG_43` filter table, FIFO byte order and `REG_68` scale: facts from [dusansimic/bk4819-bk4829](https://github.com/dusansimic/bk4819-bk4829) (documents CC BY 4.0), with Ferrite's bench notes | 3-wire protocol: Ferrite `drivers/bk4829/src/wire.rs`; `AfterFall` read-timing fix and dual-BK4829 confirmation: Jason Martin (`jaymart1983`) |
| `emu/models/Si4732.cs` | Skyworks AN332 (incl. patch download: POWER_UP PATCH bit, 0x15/0x16 records; `FM_RDS_STATUS` 0A/2A groups) | Response values as in Ferrite's SI4732 test mock (facts); configurable `PartNumber` (`0x3F` seen on hardware by Jason Martin / `jaymart1983`) |
| `emu/link_radios.py` | — | Two-session lockstep virtual ether (carrier, CTCSS, WAV forwarding) |
| `tools/backup_flash.py` | Our own code; layout found by comparing our backups with the emulator's flash | — |
| `tools/check_smoke.py`, `tools/ci_check.yml` | — | Clean-room smoke test suite and GitHub Actions CI template |
| `tools/flash_btf.py`, `start-webui.bat` | — | Bootloader UART4 framing (`0x0A`, `0x02`, `0x04`, `0x03`, `0x45`, CRC-16/XMODEM): community notes (facts) |
| `tools/make_dummy_ssbpatch.py` | — | Bundle layout PFXSSB01: PocketFox `src/drivers/ssbpatch.c` (facts); contains no Silicon Labs code |
| `emu/models/W25qFlash.cs` | Winbond W25Q128JV datasheet | Zbit 4 MB profile (`--flash zbit4m`, JEDEC `5E 40 16`): Jason Martin (`jaymart1983`) |
| `tools/fwunpack.py` | — | BTF container format: Ferrite `tools/btf.py`, nicsure's 950Crypt / Hex2BTF950 (facts) |
| `tools/make_calibration.py` | — | Calibration sector layout: Ferrite `crates/ferrite-core/src/txcal.rs` (facts) |
| `tools/make_stock_fonts.py`, `tools/spiprobe.py` | Our measurements of the stock firmware in the emulator | — |
| Documentation, pictures | — | — |

Ferrite is licensed PolyForm Noncommercial 1.0.0. No Ferrite code is included; only facts about the hardware that
Ferrite documents are used.

## Third-party code and data

| File | Source | License |
|---|---|---|
| `emu/ft8gen.py` | Python port of [kgoba/ft8_lib](https://github.com/kgoba/ft8_lib) (commit 9fec6ca): message packing, CRC, LDPC encoder; generator and parity tables embedded | MIT — notice in the file |
| `ref/at32f403a.svd` | Artery's SVD, as shipped in the `at32f4xx-pac` crate 0.3.0 | MIT / Apache-2.0 (crate); register descriptions by ArteryTek |

The Windows archive in Releases (not this repository) also carries unmodified copies of
[Renode 1.17.1](https://github.com/renode/renode) (MIT; its components' licenses are in its `licenses` folder),
[Python](https://www.python.org) (PSF License, `python/LICENSE.txt`), [Pillow](https://python-pillow.org) (MIT-CMU),
[bleak](https://github.com/hbldh/bleak) (MIT), [PyWinRT](https://github.com/pywinrt/pywinrt) (MIT, `LICENSES/pywinrt-MIT.txt`),
async-timeout (Apache-2.0) and typing_extensions (PSF-2.0).

## Not included

Firmware images (stock, Ferrite, Hiram, RAD950, nicAI950, PocketFox, RadMod), SPI flash dumps from radios, the stock
bootloader, and manufacturers' PDF datasheets are **not** in this repository. Get firmware from its authors; links to
documents are in [docs/references.md](docs/references.md).
