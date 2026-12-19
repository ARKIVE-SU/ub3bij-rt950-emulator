# Hello RT-950 Pro (0BSD starter firmware)

A tiny, self-contained bare-metal C firmware template for the Radtel RT-950 Pro (`AT32F403A`, linked at `0x08003000`,
zero external SDK dependencies). Great starting point for writing your own firmware — by hand or with an AI agent —
even without a radio on your desk.

What it does:
1. Latches `PA11` (`PWR_HOLD`) high so a real radio stays powered on.
2. Turns on LCD backlight (`PC6`) and green RX LED (`PC14`).
3. Prints `"Hello RT-950 Pro! (0BSD starter)"` to `UART4` (`PC10`/`PC11`, 115200 8N1).
4. Bit-bangs `BK4829 #0 REG_00` (`AfterFall` timing) and prints `"BK4829 VHF ID: 0x4829"`.
5. Initializes the `ST7789V` display and draws a status screen.
6. Polls `PTT` (`PE3`, active-low): holding PTT flips LEDs (`PC13` red / `PC14` green), updates the screen to `TX ACTIVE`,
   and logs `PTT DOWN` / `PTT UP` on `UART4`.

## Build, lint, and run (60 seconds)

Requires `arm-none-eabi-gcc` (Arm GNU Toolchain).

```bash
python examples/hello-rt950/build.py
python tools/hw_lint.py work/hello-rt950/mcu.bin --seconds 0.5
python emu/scenario.py tests/scenarios/hello_starter.json --image work/hello-rt950/mcu.bin
python emu/webui.py work/hello-rt950/mcu.bin
```

Build outputs (`hello.elf`, `mcu.bin`, `hello.btf`) go into `work/hello-rt950/` (gitignored).
