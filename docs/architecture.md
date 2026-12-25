# How it works

## The pieces

```
 firmware file (.btf / .ffw)
        │  tools/fwunpack.py
        ▼
 work/<fw>/mcu.bin  +  spi.img
        │
        │  emu/run.py  writes a Renode script (run.resc) and starts Renode
        ▼
 ┌──────────────────────────── Renode 1.17.1 ─────────────────────────────┐
 │  Cortex-M4F CPU (Renode)  ── executes the firmware's real instructions │
 │  emu/rt950.repl           ── the platform: which device lives where,   │
 │                              which pin goes to which model, IRQ lines  │
 │  emu/models/*.cs          ── our device models, compiled at start      │
 │  Renode built-ins         ── NVIC, EXTI, UART, I²C, SPI, F1 AFIO, most │
 │                              timers                                    │
 └────────────────────────────────────────────────────────────────────────┘
        │ screenshots, UART logs, WAVs, logs
        ▼
 emu/out/<name>/        emu/webui.py drives the same thing live over Renode's monitor (TCP)
```

## The platform file (`emu/rt950.repl`)

A Renode platform description: one entry per device with its address, interrupt line and pin connections. Two
halves: the **MCU** (memory, NVIC, DMA, EXTI, GPIO ports, UARTs, I²C, SPI, timers, CRM, flash controller, ADC, DAC,
DWT, watchdog — addresses and interrupt numbers from Artery's SVD) and the **board** (display, keys, BK4829s, SI4732,
SPI flash, wired to the GPIO pins listed in [hardware.md](hardware.md)). Off-chip devices that are not memory-mapped
sit at dummy addresses in 0x5FFF0xxx only because Renode wants every peripheral to have one.

## Models

All in `emu/models/`, C#, compiled by Renode when the run starts. Each file begins with a comment that explains what
it models, where the facts came from, and its monitor commands.

| Model | Why we wrote it |
|---|---|
| `At32Wdt.cs` | Watchdog that restarts a firmware which stops feeding it; pin remap registers (JTAG off or on) |
| `At32Crm.cs` | Clock tree from the registers; pushes frequencies to SysTick, timers, ADC/DAC pacing and the CPU's MIPS |
| `At32Timer.cs` | TMR3/TMR8. Renode's STM32_Timer lost counter writes made while stopped and set the update flag despite OVFS; Ferrite's time driver depends on both. Has a lazy mode: a timer with no interrupt enabled (the 31.7 kHz backlight PWM) is computed from virtual time instead of ticking |
| `At32GpioPort.cs` | Renode's F1 GPIO port with fixes: bit-banged inputs (SDA reads) reach the CPU; alternate-function input pins read back |
| `At32Dma.cs` | DMA1/DMA2 in the F1 layout; peripheral requests on GPIO inputs; Renode's STM32G0DMA did not move data in this layout |
| `At32Adc.cs` | ADC1-3: battery, temperature, Vref; audio stream from WAV, paced by whichever timer the firmware chose as the trigger, low-passed and resampled |
| `At32Dac.cs` | DAC with WAV capture of every playback; triangle generator for beeps paced by TMR6 |
| `At32Flash.cs` | Flash controller: unlock keys, erases, option-byte area, the USD register (PocketFox's 224 KB RAM switch) |
| `At32Spi.cs` | SPI1-3; the byte exchanged is ready at once |
| `Rt950Bus.cs` | A short way from the CPU to the peripherals past Renode's general checks; same results, `fastBus Status` |
| `Rt950Idle.cs` | Finds that a main loop has nothing to do and sleeps until the next interrupt |
| `Dwt.cs` | CYCCNT jumps ahead on each read so busy-waits end |
| `Rt950Lcd.cs` | ST7789V on the 8080 bus; screenshot; pixel watch; fast-path entry points |
| `Rt950Keypad.cs` | The 4×4 matrix plus grounded keys, by name |
| `Rt950Board.cs` | PTT, side keys, detect lines held at board levels |
| `Bk4829.cs` | Two transceivers on one 3-wire bus, the shared air, RSSI/noise/squelch/transmit |
| `Si4732.cs` | Command set over bit-banged I²C, always ready, configurable RSSI/SNR |
| `W25qFlash.cs` | W25Q128JV commands (Renode's generic flash decoded 0x35 as a Micron command) |

## Fast paths

A firmware spends most of its time moving bytes over GPIO-driven buses: every pixel to the display is several GPIO
writes, every SPI flash byte a full SPI transaction. Each of those is a trip from the CPU emulation into a model. A
fast path recognises a firmware routine **by its machine code** (so it works for any build of that firmware family,
without symbols), and replaces it with a few words of our own code that do the same work inside the model at once, then returns:

- Ferrite family: SPI flash bulk read → `W25qFlash.BulkRead`.
- Stock and CEC Dock: block reads of the SPI flash → the same.
- Display data and fill routines (several firmware families) → `Rt950Lcd.DataBytes` / `DataPixels16` / `Repeat`.

The result is identical (the regression checks this); `run.py --exact` turns them off.

## Time

Renode runs virtual time. The CPU executes `PerformanceInMips` instructions per virtual second (set from the
firmware's clock: 120 or 240). Peripherals tick on virtual-time clock entries. Nothing depends on wall time, so runs
are repeatable. Models that would need very fast ticks are written to avoid them (lazy timers; the ADC computes how
many conversions a millisecond holds and makes them in one go).

## Adding a firmware family or a device

1. Run the firmware. `renode.log` lists every access to an address no model answers ("Unhandled read/write").
2. Find what it is (reference manual, the firmware's source if open, datasheets).
3. Add or extend a model in `emu/models/`, add it to `MODELS_CS` in `run.py` and to `rt950.repl`.
4. Run `emu/regress.py` so the other firmwares still give identical screens.
5. Record where the facts came from in `PROVENANCE.md`.
