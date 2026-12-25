# Getting started

From nothing to a firmware running on the emulated RT-950 Pro, in about ten minutes. Most commands are also available
through the single root CLI `python rt950.py --help` (`setup`, `check`, `webui`, `run`, `inspect`, `spi`, `diff`, `smoke`, `regress`).

> Work in progress: tested on Windows 10/11 and confirmed running on Linux (Renode 1.17.1). Use `start.bat`
> (Windows) or `./start.sh` (Linux) for one-step launch.

## 0. Windows without installing anything

По-русски: [быстрый старт](ru/00-bystryj-start.md).

Download [`rt950-emulator-windows.zip`](https://github.com/ARKIVE-SU/ub3bij-rt950-emulator/releases/latest/download/rt950-emulator-windows.zip), unpack it anywhere
and run `start.bat`. Python and Renode are inside. The start page (http://127.0.0.1:8950) opens in the browser:

- **No firmware: show the example** runs our own small firmware;
- **check** beside a loaded firmware looks for trouble before you flash it;
- drop a `.btf`, `.ffw` or `mcu.bin` file (for CEC Dock its whole `.zip`) to load a firmware, and a 4 or 16 MB dump of a radio's
  SPI flash to use its real fonts, icons and settings. Without a dump, stand-in fonts and icons are drawn for stock;
- **Apps for CEC Dock** is that firmware's App Store: install apps, skins and games, then switch the radio on;
- the radio keeps its settings between runs; **reset** beside a firmware takes it back to how it was loaded.

Everything stays on your computer. Close the black window to stop the emulator. `start.bat` also works in a clone of
this repository: it then uses the installed Python and downloads Renode the first time. The rest of this page is for
working with the scripts.

## 0a. Linux

```bash
git clone https://github.com/ARKIVE-SU/ub3bij-rt950-emulator
cd ub3bij-rt950-emulator
./start.sh                       # or ./start.sh firmware.btf
```

Needs Python 3.10+; Pillow (`sudo apt install python3-pil`) for stock firmware's stand-in fonts. The first start downloads
Renode, about 70 MB, and checks its SHA-256. Tried on Ubuntu 24.04. The same start page opens as on Windows.

## 0b. Docker

```bash
docker build -t rt950-emu .
docker run --rm -p 127.0.0.1:8950:8950 -v "$(pwd)/work:/app/work" rt950-emu work/myfw/mcu.bin --host 0.0.0.0
```

The radio's panel is then at http://127.0.0.1:8950. The image is about 1 GB; it was built and run on 24 December 2026.

## 1. What you need

| Piece | Why | Where |
|---|---|---|
| **Renode 1.17.1** | The emulation engine (CPU, buses, our device models) | [github.com/renode/renode/releases/tag/v1.17.1](https://github.com/renode/renode/releases/tag/v1.17.1): `renode-1.17.1.windows-portable.zip` (Windows) or the Linux portable package |
| **Python 3.10+** | The run scripts, the web panel, the tools | [python.org](https://www.python.org) |
| **Pillow** | Screenshots to PNG | `pip install pillow` |
| **numpy, scipy** | Only for the audio tools (`ft8gen.py`, preparing WAVs) | `pip install numpy scipy` |
| **A firmware file** | What to run. None is included in this repository | see step 3 |

## 2. Put Renode where the scripts look for it

The easiest way is the one-command installer:

```bash
python tools/setup_renode.py --install   # downloads official portable Renode 1.17.1 (Windows / Linux)
python tools/setup_renode.py --check
```

Or manually unpack portable Renode into `tools-bin/renode_1.17.1-portable/` inside this repository, so that
`tools-bin/renode_1.17.1-portable/renode.exe` exists. Or leave it anywhere and set the environment variable:

```bash
export RENODE=/opt/renode/renode          # Linux / macOS
set RENODE=C:\renode\renode.exe           # Windows cmd
$env:RENODE = "C:\renode\renode.exe"      # Windows PowerShell
```

Renode compiles our C# device models (`emu/models/*.cs`) itself when a run starts; there is no build step.

## 3. Get a firmware file

Use firmware you are allowed to use, from its official source:

| Firmware | Where to get it | File |
|---|---|---|
| Ferrite | [FerriteFW/ferrite releases](https://github.com/FerriteFW/ferrite/releases) | `.btf` |
| Hiram / RAD950 | [hiramfirmware.org](https://hiramfirmware.org) · [rad950.org](https://rad950.org) | `.ffw` |
| PocketFox (FT8) | the PocketFox-RT950Pro project's releases | `.btf` |
| BARA | [its releases](https://github.com/jeypnet/KG5ZZB-BARA-RT-950-Pro/releases) | `.btf`, and from 2.2 on its `.ext.bin` next to it |
| Stock Radtel | Radtel's support site | `.BTF` |

Unpack it:

```bash
python tools/fwunpack.py Ferrite-0.9.14.btf
```

This writes `work/<name>/mcu.bin` (the application image, linked at 0x08003000), `work/<name>/spi.img` (a 16 MB
SPI flash image; `.ffw` files may carry SPI contents of their own) and `work/<name>/info.json` (what was found:
size, vector table, model tag). `work/` is ignored by git: firmware never goes into this repository.

### Firmware-specific extras

- **Ferrite** checks the factory calibration sector in the SPI flash. Until you have a dump of your own radio, write a
  stand-in one (made-up PA curves, real layout):
  `python tools/make_calibration.py work/ferrite-0.9.14/spi.img work/ferrite-0.9.14/spi-cal.img`
  then run with `--spi work/ferrite-0.9.14/spi-cal.img`.
- **Stock firmware** draws fonts and icons from the SPI flash (0x090000 and up). They are Radtel's and not public.
  Best: read the flash of your own radio and use that as `spi.img`. For a quick look,
  `python tools/make_stock_fonts.py IN.img OUT.img` draws stand-in digits so the frequency is readable.
  Stock's main-menu pictures are not in the `.BTF` either: `python tools/make_menu_tiles.py work/<folder>` draws our
  own set (`icons.bin`, picked up by `run.py`); without it the menu shows white squares, as a radio without them does.
- **BARA** 2.2 and newer keep part of the program in a second file, `NAME.ext.bin`. Drop both on the start page, or leave
  it next to the `.btf` (or name it with `--pack`) for `fwunpack.py`. An empty flash image gets three channels, as BARA
  shows only "Empty" without any.
- **PocketFox** rewrites the chip's option bytes on its first start to get 224 KB of RAM and restarts itself; the
  emulator does this like the real chip, you will see `# RAM 224 KB written (try 1), restarting` in `usart4.txt`.

## 4. First run

```bash
python emu/run.py work/ferrite-0.9.14/mcu.bin --seconds 3
```

Renode starts without a window, runs 3 seconds of **virtual** time (this takes longer in real time, see the
[user guide](user-guide.md#speed)), and the script prints where the firmware got to. Results are in
`emu/out/<name>/`:

| File | What it is |
|---|---|
| `lcd.png` | The screen at the end (2× scale) |
| `usart1.txt` … `usart5.txt` | Everything the firmware wrote to each serial port (PocketFox's console is UART4) |
| `play_<n>.wav` | Each sound the firmware played through the DAC (beeps, transmit audio) |
| `renode.log` | Renode's log: peripheral accesses no model answers, warnings |
| `state.txt` | The monitor's answers: PC, stack pointer, instruction count, display state |
| `run.resc` | The exact Renode script that was run: open it to see how everything is wired |

## 5. Press keys, take screenshots

`--then "SECONDS|COMMAND"` runs more virtual time, then a Renode monitor command. `shot` takes a screenshot.

```bash
python emu/run.py work/hiram-tx/mcu.bin --seconds 6 \
    --then '0|keypad Press "HASH" 150' \
    --then '1|keypad Press "HASH" 150' \
    --then '1|keypad Press "EXIT" 1000' \
    --then "2|shot" \
    --then '0|bk0 Signal 146520000 -73' \
    --then "1|shot"
```

That boots Hiram, leaves its setup wizard (`#` twice, then BACK held for a second), takes `shot1.png`, puts a −73 dBm carrier on
146.520 MHz and takes `shot2.png` with the S-meter up.

## 6. The web panel

```bash
python emu/webui.py work/hiram-tx/mcu.bin
```

Open **http://127.0.0.1:8950**. You get the live screen and the radio's keys; your PC keyboard works too
(0–9 * #, Enter = MENU, Esc = EXIT, arrows, Space = PTT). Panels on the right put a signal on the air and feed a WAV
into the receiver. A quick click is a short press; holding a key past 0.4 s is a long press.

## 7. Docker and portable bundle

Run in a container without installing Renode or Python locally:

```bash
docker build -t rt950-emu .
docker run --rm -p 8950:8950 -v "$(pwd)/work:/app/work" rt950-emu work/hiram-tx/mcu.bin --host 0.0.0.0
```

To pack a clean-room portable ZIP archive (audited automatically with `tools/audit_clean.py --strict`; pass `--renode-dir`
to include portable Renode):

```bash
python tools/make_bundle.py --out rt950-emulator-portable.zip
```

## 8. Build your own firmware from scratch

A tiny zero-SDK 0BSD bare-metal C starter firmware is included in `examples/hello-rt950/` (latches `PA11`, reads
`BK4829 #0 ID == 0x4829`, draws an `ST7789V` status screen, logs to `UART4`, and reacts to `PTT`):

```bash
python examples/hello-rt950/build.py
python tools/hw_lint.py work/hello-rt950/mcu.bin --seconds 0.5
python emu/scenario.py tests/scenarios/hello_starter.json --image work/hello-rt950/mcu.bin
```

## 9. Next

- Everything the emulator can do: **[User guide](user-guide.md)**
- Using it from an AI agent: **[For AI agents](for-agents.md)**
- How it is built, to change or extend it: **[How it works](architecture.md)**
