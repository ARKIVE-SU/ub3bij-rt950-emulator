# User guide

Everything the emulator can do today, and how to ask for it. Commands in `code` are either shell commands or
**Renode monitor commands**: those go after `--then "SECONDS|"` in `run.py`, into `--extra`, or into the monitor of a
running emulator (the web panel uses the same commands).

Contents: [run.py](#runpy) · [web panel](#web-panel) · [keys](#keys-and-buttons) · [the air](#the-air-signals-for-the-receivers) ·
[audio in](#audio-in-receive) · [audio out](#audio-out-transmit-and-beeps) · [serial ports](#serial-ports) ·
[battery](#battery-and-analog-inputs) · [FT8 with PocketFox](#ft8-with-pocketfox) · [debugging](#debugging) ·
[regression](#regression) · [speed](#speed) · [all monitor commands](#monitor-command-reference)

---

## run.py

```
python emu/run.py IMAGE [--seconds S] [--then "S|CMD"]... [--extra CMD]... [--spi FILE] [--name NAME]
                        [--flash w25q128|zbit4m] [--boot] [--exact] [--trace] [--profile [N]]
                        [--serve PORT] [--uart4-port PORT] [--bt-port PORT]
```

| Option | Meaning |
|---|---|
| `IMAGE` | `work/<fw>/mcu.bin` from `tools/fwunpack.py` (loaded at 0x08003000, where the bootloader puts applications) |
| `--seconds S` | Virtual seconds to run first (default 2) |
| `--then "S\|CMD"` | Then run S more virtual seconds and execute monitor command CMD. `CMD` = `shot` takes a screenshot (`shotN.png`). Repeat as needed; they run in order |
| `--extra CMD` | A monitor command before the start (e.g. `adc1 BatteryMv 7000`, `logLevel -1 spi2.spiFlash`) |
| `--spi FILE` | SPI flash image (default: `spi.img` next to the image) |
| `--name NAME` | Output folder `emu/out/NAME/` (default: the firmware's folder name) |
| `--boot` | Also load the stock bootloader (`work/bootloader.bin` or the path in `RT950_BOOTLOADER`; not included) and start from 0x08000000 like the real radio |
| `--exact` | No fast paths: every byte goes through the modelled buses. Slower; use it to rule the fast paths out |
| `--fast` | Scale CPU `PerformanceInMips` to `0.25×` via `crm MipsScale` while keeping real 120/240 MHz timer frequencies |
| `--trace` | Log every peripheral access to `renode.log` (large) |
| `--profile [N]` | Sample `cpu PC` N times (default 40) across `--seconds`, print a top-10 hotspot histogram, and write `profile.txt` |
| `--serve PORT` | Interactive: start Renode with its monitor on TCP PORT and return (the web panel uses this) |
| `--flash PROFILE` | SPI flash chip profile: `w25q128` (16 MB, JEDEC `EF 40 18`, default) or `zbit4m` (4 MB, `5E 40 16`) |
| `--uart4-port PORT` | Expose UART4 (CPS/CHIRP/KISS/console) as a TCP socket server on `127.0.0.1:PORT` |
| `--bt-port PORT` | Expose USART1 (Bluetooth transparent UART) as a TCP socket server on `127.0.0.1:PORT` |

Outputs in `emu/out/<name>/`: `lcd.png`, `shotN.png`, `usart1-5.txt`, `play_<n>.wav`, `renode.log`, `state.txt`,
`run.resc`. Python callers can use `run.main([...])` with the same arguments.

## Start page

`start.bat` (or `python emu/start.py [--port 8950] [--no-browser]`) opens a page where you drop a firmware file, and
optionally a dump of the SPI flash, and press Run; the web panel then opens on port 8960 or the next free one.

**The radio remembers.** When the firmware writes to its SPI flash and has been quiet for two seconds, the panel saves the flash to
`work/NAME/spi.img`, so a setup wizard is needed once. The flash as it was before the first change stays in `spi.first.img`;
**reset** beside the firmware puts it back, and **check** always uses that one. Dropping the same firmware file again keeps the settings.
For the panel by itself: `python emu/webui.py IMAGE --keep FILE`.

**Apps for CEC Dock** (`/apps`) is the App Store of [CEC Dock](https://github.com/phdlee/RT950-AppStore). It loads the author's
catalogue, installs an app into the emulated flash (after checking its SHA-256 sum against the catalogue) and removes it.
A firmware release `.zip`, a `.cpk` package or a `.cecpatch` can also be dropped on the start page. From the command line:

```bash
python tools/fwunpack.py CECRT950ProBase_Radio.zip -o work/cec       # firmware, skin, SSB patch -> mcu.bin, spi.img
python tools/cec_apps.py fonts work/cec/spi.img                       # the letters apps write with, from the author's page
python tools/cec_apps.py store morse                                  # search the store
python tools/cec_apps.py get work/cec/spi.img cw-trainer              # download and install
python tools/cec_apps.py data fm                                      # shared data files: FM lists, repeaters, word lists
python tools/cec_apps.py get work/cec/spi.img moscow-fm-stations-ru-sample
python tools/cec_apps.py put work/cec/spi.img novel.ebk books/novel.ebk   # a file of yours to the radio's disk0
python tools/cec_apps.py list work/cec/spi.img                        # what is there and where, and the free room
```

The page installs the store's data files too (category **data files**). Files only the author's own Manager makes, such as
maps and airport lists, can be put with `put` when you have them.

**Report a problem** in the panel makes `rt950-report.zip` on your computer and opens a filled-in issue page. The zip holds your
words, the screen, the last keys, the model states and the last lines of the log, with your folders' names cut out. Nothing is
sent by itself.

**check** beside a loaded firmware runs `tools/preflight.py` on it in the background, usually under a minute: does it start,
keep the power on, draw on the screen, transmit on PTT and go back to receiving, and use only addresses the chip has. A
firmware that never draws anything fails. If PTT does nothing, the check skips a setup wizard, types 145.500 and tries once
more, which is what Ferrite and Hiram need; the report has a second screenshot with PTT held, so a refusal explains itself. "No problems found" is about the emulator, not a promise about your radio.

## Web panel

```
python emu/webui.py IMAGE [--spi FILE] [--flash w25q128|zbit4m] [--boot] [--host 127.0.0.1] [--port 8950] [--monitor 1350]
                      [--uart4-port PORT] [--bt-port PORT] [--slice 0.1] [--keep FILE]
```

Open http://127.0.0.1:8950 (pass `--host 0.0.0.0` in Docker or on a LAN). The emulator runs in slices of `--slice`
virtual seconds; between slices the panel applies your key presses and refreshes the screen. Shown: the screen, the
keypad, side keys, PTT, rotary encoder buttons (`↺ -1` / `↻ +1`), **TX/RX LEDs and PWM backlight readout** (`RED`/`GREEN`, `BL%` / `K%`), a **TRANSMITTING** badge with the frequency while the
firmware transmits, live power pin telemetry (`PWR_HOLD`, `BT_PWR`, `GPS_PWR_N`, `SW`), an **On the air** box (MHz, dBm,
CTCSS Hz, DCS code; the frequency follows the radio), a **GPS (USART3 NMEA)** box, a **Receive audio** box (pick or drop a WAV, MP3 or OGG file), a live **Transmit / beep
audio** player (`/audio-out/play_<n>.wav`, optional auto-play), a **live UART4 console** (with command input and clear),
a collapsible **DTMF / RDS / VOX** panel, a **Battery & Power** panel (voltage, TX sag, drain, **charging**, and **ADC1 ch16 temperature**), a live **Cortex-M fault alert banner** (`/crash` JSON), a **Scenario Recorder** (`● Rec` → `rt950_scenario.json` ready for `emu/scenario.py`), and an **RU / EN** language toggle (`?lang=ru` or `?lang=en`).
The keyboard works in any layout (0-9 * #, Enter MENU, Esc EXIT, arrows, [ ] knob, V, S, Space PTT, F1 F2 side keys),
and the page fits a phone: hold PTT with a finger.

## CPS over TCP

Start the emulator with `--uart4-port 9950` (either in `webui.py` or `run.py --serve 1350`) and connect with
`tools/cps_probe.py`:

```bash
python tools/cps_probe.py --port 9950 --monitor 1350 --read 0xF200
python tools/cps_probe.py --port 9950 --monitor 1350 --read 0xF200 --dump cal.bin --count 256
python tools/cps_probe.py --port 9950 --monitor 1350 --read 0xF200 --write-file cal.bin
```

### Your own radio's data, without a cable

`tools/ble_backup.py` reads a radio on stock firmware over Bluetooth (needs `pip install bleak`, already in the Windows archive, and Bluetooth ON in
the radio's menu). It has no write command. It saves the settings and channels, and beside them (`.cal`) the 8 KB of band
permission and calibration. Tried on a real RT-950 Pro with stock V0.29, and on V0.27 and V0.29 in the emulator
(`--bt-port`). Put the radio right next to the PC; a dropped link is picked up where it stopped. Keep the files
private.

```
python tools/ble_backup.py --scan
python tools/ble_backup.py --out my-radio.bin
```

### Channels as a table

`tools/channels.py` turns the channels of such a file into a CHIRP CSV, which CHIRP, RepeaterBook and spreadsheets know,
and puts an edited table back into a copy:

```
python tools/channels.py read my-radio.bin channels.csv
python tools/channels.py write my-radio.bin channels.csv new.bin
python tools/channels.py send my-radio.bin new.bin --tcp 9951   # into the emulator started with --bt-port 9951
```

The same without a command line: the start page (`start.bat`) has a link to a table where you read your radio
by Bluetooth (the Windows archive has all it needs; copies are kept in `work/radio-backups/`) or open a backup, edit
the channels or take a CSV, and save a new copy. **Show in the emulator** starts the last stock firmware you dropped on
the start page with these channels and settings (`tools/backup_flash.py`; the image is for the emulator only). The backup does not hold which
channel was open last, so another one may show first.
After such a reading the start page also gives stock and Ferrite your radio's own calibration, in place of the made-up one;
a flash dump you dropped yourself is left alone. A CSV from Excel with semicolons and decimal commas is fine too, and so is one that
counts from 0, as CHIRP's own files do: 0 becomes channel 1.

Moving to Ferrite: **Save CSV** writes the columns that Ferrite Console's channel import reads, a receive-only
channel's transmit frequency included. This follows Console's source; the import itself has not been tried.

The new list replaces the old one: a channel that is not in the table is empty in `new.bin`. Settings and fields that a CSV
doesn't have stay. A wrong row stops it before anything is written. Stock V0.29 in the emulator showed the names, power,
width, shift, CTCSS/DCS and AM as in the table. `send` first checks that the radio still holds the channels
of `my-radio.bin`. Stock erases its memory in parts of 128 channels, so `send` rewrites whole parts and saves a plan
(`new.bin.plan`) first: if the link drops, run the same command again at once. Switch the radio off and on afterwards. There
is no command that writes to a real radio. Names in Cyrillic are
stored, but whether a real radio shows them has not been checked. Channels 281 to 284 are left alone, as the vendor's program does.

It performs the RT-950 Pro handshake (`PROGRAMBT9000U`), reads the 16-byte band edges, verifies model `"RT-950      "`,
selects session key 0, reads (single block or multi-block `--dump`) or writes (`--write-file`, reading back the first
block to verify) 128-byte blocks, and closes the session cleanly.

## APRS 1200-baud AFSK packet generator

Generate a clean-room Bell 202 1200-baud AFSK AX.25 UI packet WAV (pure Python stdlib) to test APRS receive decoding
(`bk0 SignalAudio` or `adc1 Stream`):

```bash
python tools/aprsgen.py aprs.wav --src UB3BIJ-7 --dst APZ950-0 --path WIDE1-1 --info "!5545.00N/03737.00E>RT-950 Pro Emu"
```

## Hear what the firmware's sound settings do

Received sound passes the filters and gains the firmware has set in the BK4829 on its way to the ADC. `bk0 RxAudio` tells the
result in one line (`300 Hz -4.0 dB, 1000 Hz 0.0 dB, 3000 Hz -2.1 dB`, or `silent`). For the other direction, press PTT and
give a recording of a voice:

```text
board Press "E3" 5000
bk0 TxAudio "voice.wav" "on-air.wav"
```

`on-air.wav` is the voice as another radio would hear it, and the answer says how wide the deviation is and how often the
limiter works. The filter shapes are plain ones: Beken names the filters, not their curves. Use it to compare settings, not
as a measurement of the real radio. `python tools/check_radio_chip.py` checks that each setting acts.

## Tone/DTMF generator and WAV analyzer

Two pure-stdlib tools for closed-loop audio testing (repeater bursts, sub-audio tones, DTMF, checking recorded `play_*.wav`):

```bash
python tools/tonegen.py burst.wav --freq 1750 --dur 0.5
python tools/tonegen.py dtmf.wav --dtmf "123*0#A"
python tools/wavinfo.py emu/out/hiram/play_1.wav [--json]
```

## KISS TNC probe (`tools/kiss_probe.py`)

Send or decode KISS-framed AX.25 UI APRS packets over `--uart4-port` or `--bt-port`:

```bash
python tools/kiss_probe.py --port 9950 --send --src UB3BIJ-7 --dst APZ950 --path WIDE1-1 --info "!5545.00N/03737.00E>Test"
python tools/kiss_probe.py --port 9950 --monitor 1350 --listen --seconds 3
```

## Flashing through the stock bootloader

With `--boot --serve 1350 --uart4-port 9950`, `tools/flash_btf.py` holds the two side keys (`PA12` + `PE5`) during boot
to enter `UPDATE` mode, probes the bootloader (`0x0A`, `0x02`), and optionally writes a `.btf` file in 1 KB blocks
(`0x04`, `0x03`, `0x45`):

```bash
python tools/flash_btf.py --port 9950 --monitor 1350 --btf firmware.btf --quit
```

To pack your own raw application binary (`0x08003000`) into a `.btf` file (inverse of `fwunpack.py`, with header &
round-trip verification):

```bash
python tools/fwpack.py build/mcu.bin build/firmware.btf [--stamp-tag] [--key 32_HEX_CHARS]
```

## Hardware safety linter (`tools/hw_lint.py`)

Run static + live checks to catch real-radio pitfalls before flashing (header/SP/reset vector, CPU fault state,
`PA11` `PWR_HOLD`, display activity, `BK4829` TX PA bias & LDO/XTAL bits, unhandled peripheral addresses):

```bash
python tools/hw_lint.py work/hiram-tx/mcu.bin --seconds 3 [--ptt] [--boot] [--screenshot out.png] [--json]
```

With `--boot`, `hw_lint.py` and `preflight.py` load the real stock bootloader (`work/bootloader.bin` or `RT950_BOOTLOADER`)
and verify that it accepts the image and jumps into application code (`PC >= 0x08003000`).

## Starter firmware (`examples/hello-rt950/`)

Build, pack to `.btf`, lint, and run a minimal 0BSD bare-metal C firmware with no radio and no external SDK:

```bash
python examples/hello-rt950/build.py
python tools/hw_lint.py work/hello-rt950/mcu.bin --seconds 0.5
python emu/scenario.py tests/scenarios/hello_starter.json --image work/hello-rt950/mcu.bin
```

On Windows, drag and drop a `.btf`, `.ffw`, or `mcu.bin` file onto `start.bat` to unpack and start it in
one step (`start-webui.bat` is the same). On Linux, use `./start.sh path/to/firmware.btf`.

## Two radios in one virtual ether

```bash
python examples/hello-rt950/build.py
python emu/link_radios.py --a work/hello-rt950/mcu.bin --b work/hello-rt950/mcu.bin \
    --seconds 2 --slice 0.2 --uart-b "0.4|rx" --uart-a "0.6|tx" --assert-link
```

Ends with `Peak RX level heard: -73.0 dBm`. Also: `--then-a 'S|CMD'` / `--then-b` (monitor commands at second S),
`--spi-a` / `--spi-b`, `--fast`, `--json link.json`. Ferrite and Hiram transmit only with a calibration in the flash
(`tools/make_calibration.py`) and, while no region is set, on 144-146 MHz: leave the wizard and type 145.500 first.

Both sessions advance in **parallel** lockstep virtual-time slices. When either radio transmits (`bk0 RadioFull`), its frequency,
level (`--dbm`, default −73 dBm), and TX CTCSS tone are placed into the other radio's air, receiver `bk0 Level` is recorded
(`--assert-link` fails if no carrier was heard above −120 dBm), and the carrier is removed when TX stops.
New non-empty DAC recordings (`play_<n>.wav`) are automatically streamed to the receiver's `adc1` input unless
`--no-audio` is passed. Words written to either BK4829's FSK TX FIFO (`REG_5F`) during TX are also automatically
popped via `PopFskTxHex` and delivered to a tuned receiver via `SendFsk` unless `--no-fsk` is passed (`fsk_forwarded`
in `--json`). As on the radio, a packet leaves only with the modem on to transmit (REG_58 bit 0, REG_59 bit 11), and is heard
only by a firmware that has it on to receive (REG_58 bit 0, REG_59 bit 12), up to the length in REG_5D; each line says which.

PC keyboard: `0`–`9` `*` `#`; Enter = MENU; Esc / Backspace = EXIT; arrows = UP / DOWN / LEFT / RIGHT;
`[` / `]` = rotary encoder CCW / CW; `V` = V/M;
`S` = SLOT (A/B/C); Space = PTT; F1 / F2 = side keys. A click shorter than 0.4 s is a short press; holding longer is a
long press; PTT and the side keys follow the button exactly.

## MCP server (for AI agents)

```
pip install mcp
claude mcp add rt950 -- python /path/to/repo/emu/mcp_server.py
```

A live emulator as tools (`boot`, `run_for`, `screenshot`, `press`, `ptt`, `radio`, `signal`, `audio_in`,
`uart_read`, `uart_write`, `registers`, `monitor`, …). Details and an example session: [For AI agents](for-agents.md#the-mcp-server-a-live-emulator-as-tools).

## Keys and buttons

The key matrix (model `keypad`, our `Rt950Keypad.cs`, layout from Ferrite's `keys.rs`):

```
keypad Press "MENU" 150        press for 150 ms of virtual time
keypad Hold "5" true           hold until released: keypad Hold "5" false
keypad Keys                    list the names
```

Names: `MENU EXIT UP DOWN LEFT RIGHT VM SLOT STAR HASH 0 1 2 3 4 5 6 7 8 9`.

Lines outside the matrix (model `board`, `Rt950Board.cs`): PTT = PE3, side key 1 = PE5, side key 2 = PA12, all
active-low.

```
board Set "E3" false           PTT down (transmit)
board Set "E3" true            PTT up
board Press "E5" 1500          side key 1 held for 1.5 s
board Levels                   every driven pin
```

## The air: signals for the receivers

Both BK4829 models share one "air": a list of carriers (frequency, level). Each receiver reports, for the frequency the
firmware tuned it to (REG_38/39), the strongest carrier within 12.5 kHz (30 dB weaker when more than 6.25 kHz off),
else a −128 dBm noise floor. From that it answers RSSI (REG_67), noise (REG_65), glitch (REG_63) and squelch open
(REG_0C bit 1, against the firmware's threshold in REG_78).

```
bk0 Signal 146520000 -73       carrier at 146.520 MHz, -73 dBm (S9)
bk0 SignalTone 146520000 -73 88.5   the same with a CTCSS tone of 88.5 Hz
bk0 Remove 146520000
bk0 Clear                      empty air
bk0 Air                        list carriers
bk0 Level                      what chip 0 hears now (dBm)
bk0 Radio                      "TX 146520000" while either chip transmits, else "RX"
bk0 Peek 0x30                  read a register   ·   bk0 Poke 0x30 0xBFF1   write one
bk0 Trace true                 log every register access   ·   bk0 Stats
```

`bk0` is the VHF chip (CS# PE8), `bk1` the UHF chip (CS# PE15); the air is shared, so `Signal` on either is the same.
What the models do **not** do: demodulate, produce audio, model fading or interference. The firmware's receive audio
comes from [audio in](#audio-in-receive).

## Audio in (receive)

On the radio the BK4829's audio output (EARO) reaches the MCU on PA2 = ADC1 channel 2. Firmwares that process audio
(PocketFox for FT8, Ferrite/Hiram for tones) sample it with ADC1, triggered by TMR4, through DMA1 channel 1.

```
adc1 Stream @F:/path/to/file.wav           play a WAV into channels 2 and 3 (once)
adc1 Stream @file.wav true                 ... in a loop
adc1 StreamStatus                          position, file rate, the rate the firmware samples at
adc1 StreamStop
```

Any 16-bit PCM WAV, any sample rate, mono (or the first channel is used). The model reads the firmware's own timer
settings to know its sampling rate, low-passes the file below that rate's Nyquist frequency and resamples it, so a
12 kHz WSJT-X recording feeds PocketFox's 6.4 kHz capture correctly. Full scale of the WAV ≈ full scale of the ADC
(`adc1 Gain 0.5` to lower it).

## Audio out (transmit and beeps)

DAC1 (PA4) is the MCU's transmit audio into the BK4829 microphone input, and the source of key beeps. Every
playback (DAC1 enabled with DMA, or the triangle generator for beeps) is written to `emu/out/<name>/play_<n>.wav`
(16-bit, 48 kHz), closed when it stops.

```
dac Capture @file.wav    record DAC1 into this file from now   ·   dac Stop   ·   dac Status
```

## Serial ports

Every UART's output goes to `emu/out/<name>/usartN.txt`. Input: `sysbus.usart4 WriteChar 65` sends one byte
(here "A"). PocketFox's console is on UART4 (the programming cable port), 115200 8N1:

```python
def say(s):   # monitor commands that type a line into PocketFox's console
    return ["0|sysbus.usart4 WriteChar %d" % ord(c) for c in s + "\r"]
```

## Battery and analog inputs

```
adc1 BatteryMv 7400            battery voltage the firmware measures (ADC1 channel 1)
adc1 Channel 16 0x6EE          any channel's raw 12-bit value
```

## FT8 with PocketFox

PocketFox decodes FT8 from ADC1. Two things matter:

1. **Its clock.** FT8 is slotted on UTC 15-second boundaries. Set it through the console: `time <unix ms>`.
   PocketFox plans its first slot at power-on, before you can set the time, so start the audio **one slot later**.
2. **The audio.** Any FT8 recording (e.g. the test files of [ft8_lib](https://github.com/kgoba/ft8_lib/tree/master/test/wav))
   or a signal made with `emu/ft8gen.py`:

```bash
python emu/ft8gen.py "CQ UB3BIJ KO85" ft8.wav --hz 1000 --slots 2
```

A complete run (Python, using `run.main`):

```python
import sys; sys.path.insert(0, "emu"); import run
say = lambda s: ["0|sysbus.usart4 WriteChar %d" % ord(c) for c in s + "\r"]
T0 = 1765800000000                                     # a multiple of 15000 ms
then = ["3|"] + say("time %d" % T0) + ["15|adc1 Stream @F:/path/ft8.wav", "17|shot", "16|shot"]
run.main(["work/pocketfox-rt950pro-0.9.5/mcu.bin", "--name", "ft8", "--seconds", "0.1"]
         + sum([["--then", t] for t in then], []))
```

Decodes appear on screen and as `D` lines in `emu/out/ft8/usart4.txt`:

```
D 12:00:30  -3 +1.0 1290 CQ R7IW LN35
S 12:00:30 dec 4 cand 27 ms 329 ...
```

## Debugging

- **What the firmware touched that no model answers:** `emu/out/<name>/renode.log`, "Unhandled read/write" lines.
- **Every access to one device:** `--extra "sysbus LogPeripheralAccess sysbus.dma1 true"`.
- **Every SPI flash command:** `--extra "logLevel -1 spi2.spiFlash"`, or concise read-range logging: `--extra "spi2.spiFlash TraceReads true" --extra "spi2.spiFlash TraceMin 0xF000" --extra "spi2.spiFlash TraceMax 0xF2FF"`.
- **Differential SPI calibration → BK4829 trace:** `python tools/caltrace.py work/<fw>/mcu.bin --ptt --jobs 3 --report work/caltrace/report.md --json work/caltrace/report.json` (uses `TraceReads` to skip unread blocks automatically; pass `--all-blocks` to test every block).
- **Inspect or diff SPI flash images:** `python tools/spi_inspect.py spi.img` · `--hexdump 0xF200 --len 64` · `--diff before.img after.img`.
- **Compare BK4829 traces (hardware CSV/JSON vs `renode.log`):** `python tools/trace_diff.py hardware.csv emu/out/<run>/renode.log --writes-only --ignore-regs 0x67,0x65,0x63,0x02,0x0C --markdown work/diff.md`.
- **Visual LCD screenshot diff:** `python tools/screen_diff.py before.png after.png --out diff.png [--fail-on-diff]` (`emu/regress.py` generates `diff.png` automatically when a case differs).
- **Who draws a pixel:** `python rt950.py who-drew IMAGE --rect 60,40,85,50 [--pixel 100,230] [--elf app.elf] [--json]`
  wraps buffered `lcd WatchRect x0 y0 x1 y1 @who.txt` + `lcd WatchStop`, aggregates callsites by `(PC, LR)`, and symbolizes
  C file/line names via `arm-none-eabi-addr2line` when `--elf` is passed (offline: `--from-log watch.txt`).
- **Where it is now:** `state.txt` has the final PC and SP; Renode's `cpu PC`, `cpu GetRegister 14` work in `--then`.
- **GDB:** add `--extra "machine StartGdbServer 3333"` and `--serve 1350`, then `arm-none-eabi-gdb your.elf`,
  `target remote :3333`. Renode's GDB stub supports breakpoints, watchpoints and stepping.
- **Cortex-M4 crash / HardFault analyzer:** `python rt950.py crash work/<fw>/mcu.bin [--elf build/fw.elf] [--seconds 2]` decodes `ICSR`/`CFSR`/`HFSR`/`MMFAR`/`BFAR`, unwinds the stacked exception frame, and symbolizes faulting addresses (`hw_lint.py` and `preflight.py` run this check automatically).

## Regression

```bash
python tools/check_smoke.py           # fast clean-room self-test (no Renode or firmware needed)
python tools/check_radio_chip.py      # the BK4829's settings change sound, frequency, CTCSS, DTMF, packets
python tools/check_mcu_blocks.py      # clock enables, block resets, timer outputs, ADC sequences
python tools/check_bad_input.py       # wrong names and paths give a message, the emulator keeps running
python tools/audit_clean.py --strict  # SPDX headers, no binaries, no local/private paths
python tools/make_bundle.py --dry-run # stage & audit a clean-room portable ZIP bundle
python tools/hw_lint.py work/ferrite-0.9.14/mcu.bin --spi work/ferrite-0.9.14/spi-cal.img --ptt
python tools/preflight.py firmware.btf --ptt [--boot] --html report.html   # or --serve (port 8951)
python emu/scenario.py tests/scenarios/pocketfox_console.json --image work/pocketfox-rt950pro-0.9.5/mcu.bin
python emu/regress.py --save          # make references from this version (once, with your firmware files)
python emu/regress.py                 # later: every case must give the identical screen
```

`emu/scenario.py` runs declarative JSON test scenarios (`run_for`, `press`, `knob`, `signal`, `signal_dcs`, `mic_level`,
`gps_fix`, `uart_write`, `ft8_stream`, `aprs_stream`, `spi_dump`, `repeat`, plus assertions `assert_radio`, `assert_tuned_hz`, `assert_reg`, `assert_power`,
`assert_uart_contains`, `assert_audio`, `assert_screen_matches`). Example scenarios live in `tests/scenarios/`.

Inspect a `.ffw`, `.btf`, or raw `.bin` without unpacking to disk: `python tools/fwunpack.py firmware.btf --inspect [--json]`.

Cases (firmware folder, virtual seconds, keys) are in `CASES` at the top of `emu/regress.py`; cases whose
`work/<dir>/mcu.bin` is missing are skipped.

## Every new Ferrite, walked by itself

```
python tools/fw_watch.py --latest                              # the newest release, if it has not been walked yet
python tools/fw_watch.py work/my-build --against work/ferrite-0.9.18
```

Opens every item of every menu group (`MENU 0 n m`, 88 screens in 0.9.18), goes back, and checks each time that the
firmware is on its home screen again, that both receivers are set up as before (AM/FM, bandwidth) and that the CPU has not
faulted. Then it turns the knob on every line of the settings lists, restarts the radio and checks that the new values are
still there. The report `emu/out/watch/<new>-vs-<old>.html` shows every changed screen: old, new, difference. A changed
screen is not a bug by itself. About 7 minutes and 2.5 GB of memory (five emulators at once). It never keys the
transmitter.

## New versions of every firmware (`tools/new_versions.py`)

```
python tools/new_versions.py                                   # what twelve firmware projects have released on GitHub
python tools/new_versions.py --check [name]                    # download what is new, compare SHA-256, run the pre-flight check
```

Reports are in `work/new/`, and what was already checked is remembered there.

## Speed

Times real speed (1.0 = as fast as the radio) on a PC from 2012 (AMD FX-8350), version 0.2.17, `python tools/metrics.py speed`:

| Firmware | Switching on | Main screen | Keys pressed all the time |
|---|---|---|---|
| Stock V0.29 | 2.3 | 4.9 | 3.3 |
| Stock V0.27 with a full SPI flash | 0.9 | 4.7 | 2.1 |
| RadMod V1.0 Alpha2 | 2.0 | 3.7 | 2.9 |
| Ferrite 0.9.18 | 1.8 | 5.2 | 2.7 |
| Hiram | 1.1 | 5.5 | 2.6 |
| CEC Dock 1.9 with its skin and CEC Radio | 1.0 | 1.5 | 1.3 |
| nicAI950 | 4.8 | 8.0 | 2.6 |
| PocketFox 0.9.5 | 1.9 | 1.9 | 1.8 |
| BARA 2.3.2 | 2.9 | 1.0 | 1.3 |
| hello-rt950 | 2.1 | 2.5 | 1.7 |

Starting Renode takes about 7 s more (the very first start compiles the models, about 3 s longer). `run.py` runs as fast as it can; the web panel holds
the firmware to real time.

Where the speed comes from (`--exact` turns off all of it):

- **Fast paths:** the firmware's byte-by-byte drawing and flash routines are found by their machine code and hand their
  data to the model in one access. `run.py` prints the ones it found.
- **Idle detector** (`idle Status`, `idle Enabled false`): when a whole turn of the main loop changed neither memory nor
  registers, the CPU sleeps until the next interrupt.

Use `--fast` (`run.py --fast` / `webui.py --fast`) for interactive browsing and longer runs; default mode keeps exact 1.0× `PerformanceInMips`.

## Monitor command reference

| Device | Commands |
|---|---|
| `lcd` (display) | `Screenshot @f.ppm` · `Info` · `WatchRect x0 y0 x1 y1 @f.txt` · `WatchStop` · `PixelWrites` · `FastBytes` |
| `keypad` | `Press "NAME" ms` · `Hold "NAME" true/false` · `Keys` |
| `board` (PTT, side keys, knob, detects) | `Set "E3" false` · `Press "E5" ms` · `Knob steps` · `KnobClear` · `Accessory true/false` · `AudioRoute` · `Indicators` · `Levels` · `Power` · `PowerEnforce true/false` · `PowerSwitch true/false` |
| `gps` (NMEA-0183, USART3 / PA8) | `Fix lat lon [alt]` · `NoFix` · `SetTime y m d H M S` · `SendNow` · `ForcePower true` · `Enabled false` · `Status` |
| `bt` (BLE UART, USART1 / PB9) | `Inject "text"` · `InjectHex "06 52"` · `ForcePower true` · `Status` |
| `bk0`, `bk1` (BK4829) | `Signal hz dbm` · `SignalTone hz dbm toneHz` · `SignalDcs hz dbm "023N"` · `SignalAudio hz dbm toneHz "file.wav"` · `MicLevel amp` · `RxAudio` · `TxAudio "mic.wav" "air.wav"` · `RxGain` · `OnAirHz` · `CrystalHz` · `Interference true/false` · `RxBandwidth` · `Remove hz` · `Clear` · `Air` · `Level` · `Radio` · `RadioFull` · `TxPower` · `RadioPower` · `SpeakerState` · `Tone1Hz` · `Tone2Hz` · `SendDtmf "123#"` · `DtmfClear` · `SendFsk "DEADBEEF"` · `FskTxHex` · `PopFskTxHex` · `FskClear` · `Peek reg` · `Poke reg value` · `Trace true` · `Stats` · `TunedHz` · `Transmitting` · `TxToneHz` |
| `si` (SI4732) | `Status` (also shows SSB patch and RDS) · `AudioStatus` (vol, mute, SSB BFO/BW) · `PartNumber n` · `Rds "PS"` · `RdsText "text"` · `RdsClear` · `Station freq rssi snr "PS" "RT"` · `StationAudio freq rssi snr "PS" "RT" "file.wav"` · `Stations` · `StationsClear` · `Trace true` · `Rssi n` · `Snr n` |
| `adc1` | `Stream @f.wav [true]` · `StreamStop` · `StreamStatus` · `Tone hz [amp]` · `Tone2 hz1 hz2 [amp]` · `ToneStop` · `BatteryMv mv` · `BatteryAuto true/false` · `BatteryBaseMv mv` · `BatterySagMv mv` · `BatteryDrainMvPerSec r` · `BatteryCharge true/false` · `ChargeRateMvPerSec r` · `BatteryMaxMv mv` · `BatteryStatus` · `TempC deg` · `TempStatus` · `Channel n value` · `Value v` · `Gain g` · `Conversions` |
| `dac` | `Capture @f.wav` · `Stop` · `Status` · `OutDir "dir"` |
| `crm` (clocks) | `Clocks` (sclk / ahb / apb1 / apb2 now) · `Gated` (blocks switched off, writes lost without a clock, block resets) · `HextHz` |
| `dma1`, `dma2` | `Status` · `Transfers` |
| `timer3`, `timer8` | `Lazy` · `Frequency` |
| `flashCtrl` | `Erases` |
| `dwt` | `Step n` · `Reads` |
| `spi2.spiFlash` | `Stats` · `Summary` · `Dump "file.img"` · `TraceReads true/false` · `TraceMin addr` · `TraceMax addr` |
| `sysbus.usartN` | `WriteChar n` |
| Renode itself | `cpu PC` · `cpu GetRegister n` · `machine StartGdbServer 3333` · `sysbus ReadDoubleWord addr` · `logLevel` · see [Renode docs](https://renode.readthedocs.io) |
