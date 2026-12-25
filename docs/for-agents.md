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
and bisecting reliable. For automated CI/agent checks with assertions (radio, tuned Hz, registers, power pins, live
UART output, WAV audio analysis), use `emu/scenario.py` with JSON files in `tests/scenarios/`. Before flashing real
hardware, run `tools/hw_lint.py` to check header validity, `PA11` power latch, `BK4829` TX/PA registers, and unhandled
I/O; pack raw binaries into `.btf` with `tools/fwpack.py`. If starting a new firmware from scratch, copy
`examples/hello-rt950/` (zero-SDK 0BSD C template with linker script, `BK4829` ID read, `ST7789V` UI, `UART4`, and PTT).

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
- **Analog and power.** Dynamic battery drain and TX sag are available as an opt-in model (`adc1 BatteryAuto` / `battery_dynamic`), while thermal behaviour and charging are not modelled.
- **Missing devices.** USB and battery charging. Bluetooth (`USART1`, `PB9`), GPS (`USART3`, `PA8`), and SI4732 RDS (`0A`/`2A`) are modelled behaviourally; the SI4732 accepts an SSB patch download but does not run the patch code.
- **The stock firmware's resources.** Without a dump from a real radio, proprietary icons are absent; `tools/make_stock_fonts.py` generates 7 clean-room stand-in font tables so Stock V0.27/RadMod frequencies and menus are readable.
- **Speed.** About 7 s to start; after booting, the main firmwares run faster than real time (up to about 3×), an
  unrecognised one may be several times slower. Prefer one long run over many short ones.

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
  --then "0|shot" \
  --then '0|board Set "E3" false' --then "1|bk0 Radio" --then "0|shot" \
  --then '0|board Set "E3" true' --then "1|bk0 Radio"
# a Ferrite-family build starts in a setup wizard: press "HASH", "HASH", then "EXIT" for 1000 ms, a second apart
# read: emu/out/check/shot1.png, shot2.png; the "TX …"/"RX" lines in emu/out/check/state.txt
```

## Building your own firmware for it

The emulator runs application images linked at **0x08003000** (the stock bootloader occupies 0x08000000–0x08002FFF).
Ferrite-family builds (Ferrite, Hiram, RAD950) and PocketFox already are. Give `run.py` the raw image (`mcu.bin`), or
a release file unpacked with `tools/fwunpack.py`. An ELF with symbols helps you debug (GDB, symbolising PCs), but the
emulator itself never needs it.

## The MCP server: a live emulator as tools

`emu/mcp_server.py` keeps one emulator running and gives it to the agent as [MCP](https://modelcontextprotocol.io)
tools, so there is no Renode restart between steps and screenshots come back as images the agent can look at.

```bash
pip install mcp
claude mcp add rt950 -- python /path/to/repo/emu/mcp_server.py      # Claude Code; other clients: stdio command
```

| Tool | What it does |
|---|---|
| `boot(image, spi?, name?, exact?, flash?)` | Start the emulator with `mcu.bin` (and SPI image; `flash` = `w25q128` or `zbit4m`). The firmware has not run yet |
| `run_for(seconds)` | Advance virtual time; returns time, RX/TX and the PC. **Nothing happens between calls** |
| `screenshot()` | The display as a PNG image (also saved as `shotN.png`) |
| `press(key, ms)`, `hold(key, down)` | Front-panel keys: `MENU EXIT UP DOWN LEFT RIGHT VM SLOT STAR HASH 0-9`; `hold` also `PTT SIDE1 SIDE2` |
| `ptt(down)` | PTT |
| `knob(steps)` | Turn the EC11 rotary encoder (`PB4`/`PB5`): positive = CW/up, negative = CCW/down |
| `radio()` | `TX <Hz>` / `RX`, each BK4829's tuned frequency and the level it hears |
| `signal(mhz, dbm, ctcss_hz?)`, `clear_air()` | Carriers on the air (optionally with CTCSS) |
| `signal_audio(mhz, wav, dbm?, ctcss_hz?)` | Carrier with an attached WAV streamed into `adc1` when squelch (and CTCSS) opens |
| `audio_in(wav, loop)`, `audio_stop()` | WAV into the receive audio input (FT8, tones) |
| `adc_tone(hz1, hz2?, amp?)`, `adc_tone_stop()` | Live single/dual sine tone into `ADC1` (no WAV file needed) |
| `accessory(plugged)`, `audio_route()` | Toggle speaker-mic detect (`PC15`) and read `ACC_DET(PC15)`, `PE1`, `PB8`, `PC12` |
| `audio_out()` | The transmit audio / beep WAVs recorded so far |
| `gps_fix(lat, lon, alt?, force_power?)` | Enable NMEA-0183 GPS output on `USART3` (`$GPGGA`/`$GPVTG`/`$GPZDA`) |
| `power_status()` | Read `PWR_HOLD (PA11)`, `BT_PWR (PB9)`, `GPS_PWR_N (PA8)`, `SW (PE0)` |
| `indicators()` | Read `RED(PC13)`, `GREEN(PC14)`, `BL%(TMR8/PC6)`, `KEYBL%(TMR2/PB3)` |
| `bt_status()`, `bt_inject(text?, hex_bytes?, force_power?)` | Inspect/inject bytes into the Bluetooth UART (`USART1`, `PB9`) |
| `rds_set(ps?, rt?, pi?)` | Configure SI4732 RDS Group `0A` (PS) and `2A` (RadioText) |
| `si_station(freq, rssi?, snr?, ps?, rt?)`, `si_stations_clear()` | Register virtual SI4732 broadcast stations (FM: 10 kHz, AM/SW: kHz) for seek & auto-RDS |
| `send_dtmf(digits, chip?)` | Send DTMF digits (`0-9`, `A-D`, `*`, `#`): `REG_0B<11:8>`, `REG_02<11>`; says "not heard" when the decoder is off (`REG_24` bit 5) |
| `send_fsk(hex_bytes, chip?)`, `fsk_tx_read(chip?)` | Queue words into BK4829 FSK RX FIFO (`REG_5F`, sync/CRC/IRQs) and read TX words written to `REG_5F` |
| `signal_dcs(mhz, dcs, dbm?)` | Put a carrier with a CDCSS/DCS code (e.g. `"023N"`, `"023I"`, or `"0x763813"`) on the air |
| `mic_level(amplitude, chip?)` | Set BK4829 voice amplitude (`REG_64`) to drive VOX against `REG_46`/`REG_79` |
| `analyze_audio(wav)` | Analyze a 16-bit PCM WAV (duration, peak/RMS dBFS, dominant Hz, bursts, decoded DTMF) as JSON |
| `uart_read(port)`, `uart_write(text, port)` | Serial ports 1-5 (4 = programming cable; PocketFox's console) |
| `registers(chip, regs)` | BK4829 registers |
| `battery(mv)` | Battery voltage the firmware measures |
| `battery_dynamic(enable, base_mv?, sag_mv?, drain_mv_per_sec?, charge?, charge_mv_per_sec?, max_mv?)` | Opt-in dynamic battery drain, charging, and TX sag scaled by `BK4829 REG_36` |
| `adc_temp(celsius)` | Set AT32F403A internal `ADC1` ch16 temperature sensor (−40..125 °C) |
| `tx_power(chip?)` | Estimate BK4829 PA power tier (`OFF`, `WARN_BIAS0`, `TX LOW/MID/HIGH`) |
| `speaker_state(chip?)` | Read-only virtual speaker telemetry (`PE1`, `PC15`, `SQ`, `RSSI`, `T1/T2`, `AF`, `VOL`, `TX`) |
| `power_enforce(enable)`, `power_switch(on)` | Opt-in `PA11` `PWR_HOLD` latch enforcement (halts CPU with `POWER_OFF` when released) |
| `si_audio_status()` | Read SI4732 volume/mute (`0x4000`/`0x4001`), mode, signal, and SSB BFO/bandwidth (`0x0100`/`0x0101`) |
| `bk_interference(enable, chip?)` | Toggle opt-in BK4829 co-channel capture-effect interference and report `REG_43` RX bandwidth |
| `spi_dump(filename?)`, `spi_trace_reads(enable, min_addr?, max_addr?)` | Dump live SPI flash image (plus write/erase counters) and trace `0x03`/`0x0B` read ranges |
| `crash_report(elf?)` | Inspect Cortex-M4 SCB fault registers (`ICSR`/`CFSR`/`HFSR`/`MMFAR`/`BFAR`), unwind stacked frame, and optionally symbolize with an ELF |
| `lcd_watch(x0, y0, x1, y1, enable?, elf?, top?)` | Start/stop buffered `WatchRect` tracing; returns aggregated `(PC, LR)` callsites (+ C symbols with `elf`) |
| `monitor(command)` | Any Renode monitor command ([reference](user-guide.md#monitor-command-reference)) |
| `shutdown()` | Stop |

A session as an agent sees it (Hiram, from a real test run):

```
boot(image="work/hiram-tx/mcu.bin")   -> booted
run_for(6)                            -> virtual time 6.000 s, RX
press("MENU") + run_for(0.7)  ×9      -> through the setup wizard
signal(146.52, -73); run_for(1.5)
radio()                               -> RX | bk0 tuned 146520000 Hz, hears -73 dBm     (screen: S9)
ptt(true); run_for(1.5)
screenshot()                          -> "Can't transmit: Transmit is locked: the calibration is blank."
```

The last line is the firmware's own answer, not an emulator failure: this SPI image had no calibration. Give
`boot` an `spi` image made with `tools/make_calibration.py`. It then refuses 146.520 because no region is set; hold
`EXIT` for a second, type `1 4 5 5 0 0`, and PTT ends in `TX 145500000`.
