# For AI agents: developing RT-950 Pro firmware against the emulator

This page is for AI coding agents (and the people who run them) that write or change firmware for the Radtel
RT-950 Pro. It says what the emulator lets an agent check without a radio, how to drive it, and — just as
important — what it cannot tell you. It is written to be read by an agent: plain commands, plain outputs.

## Why it matters

Firmware work is normally a loop that runs through a human: build, flash the radio over a cable, look at the screen,
press keys, listen, report back. An agent cannot do the middle part. That makes it guess, and guessing about
hardware is expensive: a wrong register write can leave a radio stuck in a boot loop or transmitting.

The emulator closes the loop in software:

```
edit code → build .btf/.bin → python emu/run.py … → read lcd.png, usart*.txt, play_*.wav, renode.log → edit code
```

Every step is a shell command with files as output, so an agent can do the whole loop alone, as many times as it
likes, with nothing at risk.

## What an agent can verify here

| Question | How | Output to read |
|---|---|---|
| Does the build boot at all, or fault? | `run.py IMAGE --seconds 3` | `state.txt` (PC, SP, halted?), `lcd.png`, `renode.log` |
| Where does it crash? | Same; PC/LR in `state.txt`; GDB via `machine StartGdbServer` | the PC, mapped with your `.map`/ELF |
| Does the screen show what I meant? | `--then "S|shot"` after each step | `shotN.png` (an agent with vision can read it) |
| Do the keys do what I meant? | `--then '0|keypad Press "MENU" 150'`, then a shot | `shotN.png` |
| Does the receiver react to a signal? | `--then "0|bk0 Signal 146520000 -73"` | S-meter on screen; `bk0 Peek` of registers |
| Does PTT start transmitting, on the right frequency, and stop? | `board Set "E3" false` / `true`; `bk0 Radio` | `TX 146520000` / `RX`, screen |
| What does it transmit (audio)? | DAC capture is automatic | `play_<n>.wav` — check tone frequency, level, length |
| Does audio processing work (FT8, tones)? | `adc1 Stream @input.wav` | decodes on screen / UART |
| What does it write to the serial console? | automatic | `usart1..5.txt` |
| Which registers does it program, in what order? | `bk0 Trace true`, `--extra "logLevel -1 spi2.spiFlash"`, `--trace` | `renode.log` |
| Did my change break other screens / firmwares? | `python emu/regress.py` | PASS / FAIL per case |
| Same input → same output? | Runs are deterministic for a given image and script | compare files |

Runs are **repeatable**: the same image and the same `--then` script give the same screens, which makes A/B checks
and bisecting reliable.

## What it cannot tell you (read this)

Be honest with your user about these; do not claim a change "works on the radio" because it works here.

- **RF performance and correctness.** The BK4829 model is behavioural: it reports RSSI, noise, glitch and squelch for
  carriers placed with `Signal`, and records that the firmware transmits. It does not model modulation, deviation,
  filters, AGC, sensitivity, spurious emissions, PA power or anything an RF test set would measure. A wrong BK4829
  register value that would ruin the real transmitter may look fine here.
- **Register semantics beyond what firmwares used so far.** Unknown registers are plain storage: writes are kept and
  read back. A firmware that waits for a status bit the model never sets will hang here but may work on the radio —
  and the other way round.
- **Timing.** The emulator is not cycle-accurate. Busy-wait delays on the DWT cycle counter end early on purpose;
  peripherals complete at once (SPI transfers, ADC conversions, flash erase). Code that depends on real durations,
  race windows or interrupt latency is not tested by this.
- **Analog and power.** No battery discharge, no supply sag on transmit, no thermal behaviour, no charging circuit.
- **Missing devices.** Bluetooth module, GPS, USB, SI4732 SSB patch download, RDS data. Code paths for these run
  against nothing (or against a minimal "always ready" stub for the SI4732).
- **The stock firmware's resources.** Without a dump from a real radio, stock fonts/icons are absent.
- **Speed.** Roughly 5–20× slower than real time. Plan scenarios in virtual seconds and keep them short.

Rule of thumb: the emulator is strong evidence for **logic** (state machines, UI, menus, protocol sequences,
register *sequences*, audio DSP on given input) and weak evidence for **anything physical**. Final verification of
RF behaviour must happen on a real radio, by a person, preferably into a dummy load.

## A working pattern

1. **Before changing anything**, run the unchanged firmware through your scenario and save the outputs (or
   `regress.py --save`). Now you have a baseline.
2. **Make the change, build, run the same scenario.** Compare screens and logs with the baseline.
3. **Look at `renode.log` for new "Unhandled" lines** — the firmware touched hardware no model answers; that is a
   gap in the emulator (tell your user) or a bug in your change.
4. **For transmit changes**, check `bk0 Radio`, the frequency, and the captured `play_<n>.wav`; never conclude more
   than "the firmware keys the transmitter and sends this audio".
5. **Report** to your user what was verified in the emulator and what still needs the radio.

Example: check that a build boots, shows the main screen and keys up on PTT.

```bash
python emu/run.py work/mybuild/mcu.bin --name check --seconds 6 \
  --then '0|keypad Press "HASH" 150' --then "1|shot" \
  --then '0|board Set "E3" false' --then "1|bk0 Radio" --then "0|shot" \
  --then '0|board Set "E3" true' --then "1|bk0 Radio"
# read: emu/out/check/shot1.png, shot2.png; the "TX …"/"RX" lines in emu/out/check/state.txt
```

## Building your own firmware for it

The emulator runs application images linked at **0x08003000** (the stock bootloader occupies 0x08000000–0x08002FFF).
Ferrite-family builds (Ferrite, Hiram, RAD950) and PocketFox already are. Give `run.py` the raw image (`mcu.bin`), or
a release file unpacked with `tools/fwunpack.py`. An ELF with symbols helps you debug (GDB, symbolising PCs), but the
emulator itself never needs it.

## Coming: an MCP server

Today an agent drives the emulator through shell commands and files. Planned (see the [roadmap](roadmap.md)): an
**MCP server** so agents can hold a live emulator session as tools — `boot(image)`, `run(seconds)`, `press(key)`,
`screenshot()`, `signal(hz, dbm)`, `audio_in(wav)`, `uart_read()`, `registers(chip)` — without restarting Renode for
every step. Until then, `run.py --serve PORT` gives a live Renode monitor on TCP that accepts every command in the
[user guide](user-guide.md#monitor-command-reference).
