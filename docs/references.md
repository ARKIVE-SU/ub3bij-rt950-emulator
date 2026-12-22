# References

Documents and projects this emulator was built from. Manufacturers' PDFs are linked, not copied: get them from the
source.

## Chips

| Document | Where |
|---|---|
| AT32F403A/407 reference manual and datasheet (Artery) | [arterychip.com → AT32F403A](https://www.arterychip.com/en/product/AT32F403A.jsp), documents tab |
| AT32F403A/407 getting-started guide (AN0023) | [PDF](https://www.arterychip.com/download/APNOTE/AN0023_AT32F403A_407_Get_started_guide_EN_V2.0.3.pdf) |
| AT32F403A SVD (register map) | in this repo, `ref/at32f403a.svd`, from the [at32f4xx-pac](https://github.com/kossnikita/at32f4xx-pac) crate ([docs.rs](https://docs.rs/at32f4xx-pac)) |
| ARMv7-M Architecture Reference Manual | [developer.arm.com](https://developer.arm.com/documentation/ddi0403/latest/) |
| SI4732 programming guide AN332 (Skyworks) | [PDF](https://www.skyworksinc.com/-/media/skyworks/sL/documents/public/application-notes/aN332.pdf) |
| W25Q128JV datasheet (Winbond) | [winbond.com](https://www.winbond.com/hq/product/code-storage-flash-memory/serial-nor-flash/) |
| ST7789V datasheet (Sitronix) | widely mirrored; search "ST7789V datasheet" |
| BK4829 | no public datasheet. Its sibling BK4819 has public Beken documents (datasheet, V3 register list, application note), mirrored in [amnemonic/Quansheng_UV-K5_Firmware/hardware](https://github.com/amnemonic/Quansheng_UV-K5_Firmware/tree/main/hardware); the model follows the register list, corrected for the BK4829 from the open knowledge base [dusansimic/bk4819-bk4829](https://github.com/dusansimic/bk4819-bk4829) |

## The radio and its firmware

| Project | What it gave us |
|---|---|
| [FerriteFW/ferrite](https://github.com/FerriteFW/ferrite) | Open board support for the RT-950 Pro: pins, BK4829 and SI4732 drivers, calibration format, key matrix. Most hardware facts here were read there first |
| [JKI757/radtel-950-pro](https://github.com/JKI757/radtel-950-pro) | Pinout and analysis of the stock V0.27 firmware |
| [Hiram / RAD950](https://rad950.org), [hiramfirmware.org](https://hiramfirmware.org) | Firmware tested in the emulator |
| [nicsure's 950Crypt](https://nicsure.github.io/950Crypt/) | Firmware container format |
| PocketFox by SQ5FOX | FT8 firmware; the audio path facts |

## Emulation

| Project | |
|---|---|
| [Renode](https://renode.io) ([docs](https://renode.readthedocs.io), [1.17.1](https://github.com/renode/renode/releases/tag/v1.17.1)) | The emulation framework (MIT) |
| [theint3rn/D168UV-EMU](https://github.com/theint3rn/D168UV-EMU), [D890UV-EMU](https://github.com/theint3rn/D890UV-EMU) | Renode emulators of other AT32-based radios; showed the approach works |
| [sq5bpf/k5emulator](https://github.com/sq5bpf/k5emulator), [MCKero6423/uv-k5-v3-emulator](https://github.com/MCKero6423/uv-k5-v3-emulator) | Quansheng UV-K5 emulators |
| [egzumer/uv-k5-firmware-custom](https://github.com/egzumer/uv-k5-firmware-custom), [qrp73/K5TOOL](https://github.com/qrp73/K5TOOL) | BK4819 knowledge from the UV-K5 world |
| [Intro to Renode (Memfault)](https://interrupt.memfault.com/blog/intro-to-renode) | A good first read on Renode |
| [Tame the QEMU (SSTIC 2024)](https://sstic.org/media/SSTIC2024/SSTIC-actes/tame_the_qemu_debug_firmware_on_custom_emulated_bo/SSTIC2024-Article-tame_the_qemu_debug_firmware_on_custom_emulated_board-cauquil_gwqDg32.pdf) | Emulating custom boards to debug firmware |

## FT8

| | |
|---|---|
| [kgoba/ft8_lib](https://github.com/kgoba/ft8_lib) | FT8 encoder/decoder; `emu/ft8gen.py` is a port of its encoder; its [test recordings](https://github.com/kgoba/ft8_lib/tree/master/test/wav) decode in PocketFox under the emulator |
| [WSJT-X](https://wsjt.sourceforge.io/wsjtx.html) | The FT8 protocol |

## In Russian

Notes written while building the emulator, in [docs/ru/](ru/): how the Quansheng emulators are made, the working
journal, the stock firmware's SPI flash map.
