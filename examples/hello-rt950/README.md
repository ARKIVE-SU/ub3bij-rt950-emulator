# Hello RT-950 Pro (0BSD starter firmware)

A tiny, self-contained bare-metal C firmware template for the Radtel RT-950 Pro (`AT32F403A`, linked at `0x08003000`,
zero external SDK dependencies). Great starting point for writing your own firmware — by hand or with an AI agent —
even without a radio on your desk.

What it does:
1. Latches `PA11` (`PWR_HOLD`) high so a real radio stays powered on.
2. Turns on LCD backlight (`PC6`) and green RX LED (`PC14`).
3. Prints `"Hello RT-950 Pro! (0BSD starter)"` to `UART4` (`PC10`/`PC11`, 115200 8N1).
4. Bit-bangs `BK4829 #0 REG_00` (`AfterFall` timing) and prints `"BK4829 VHF ID: 0x4829"`.
5. Reads live battery voltage from `ADC1` channel 1 (`PA1`) and prints `"VBAT: <mv> mV"`.
6. Initializes the `ST7789V` display and draws a status screen (including live `VBAT`).
7. Polls `PTT` (`PE3`, active-low): holding PTT flips LEDs (`PC13` red / `PC14` green), drives `BK4829 #0` TX on
   146.520 MHz (`REG_36=0xAA3F`, `REG_37=0x9F1F`) with a 1750 Hz tone (`REG_70`/`REG_71`), updates the screen to
   `TX ACTIVE`, and logs `PTT DOWN` / `PTT UP` on `UART4`. Releasing PTT cleanly returns to RX.
8. Non-blocking `UART4` command console (`115200 8N1`): `help`, `id`, `vbat`, `temp` (`ADC1` ch16 internal temp sensor),
   `rx` (tune 146.520 MHz RX), `tx` (key 146.520 MHz TX), `rssi` (reads `BK4829 REG_67` & squelch bit `REG_0C<1>`),
   `fsktx` (sends `CAFEBABE` via `BK4829 REG_5F`), and `fskrx` (reads `REG_0B` and 2 words from `REG_5F`).

## Build, lint, and run (60 seconds)

Requires `arm-none-eabi-gcc` (Arm GNU Toolchain).

```bash
python examples/hello-rt950/build.py
python tools/hw_lint.py work/hello-rt950/mcu.bin --seconds 0.5
python emu/scenario.py tests/scenarios/hello_starter.json --image work/hello-rt950/mcu.bin
python emu/webui.py work/hello-rt950/mcu.bin
```

Build outputs (`hello.elf`, `mcu.bin`, `hello.btf`) go into `work/hello-rt950/` (gitignored).
