# RT-950 Pro hardware, as the emulator sees it

Facts collected from public sources — Ferrite's open-source board support (`firmware/src/board.rs` and drivers),
JKI757's pinout and V0.27 analysis, Artery's reference manual and SVD, chip datasheets — and confirmed by running
real firmware in the emulator. Where a fact came from is in [PROVENANCE.md](../PROVENANCE.md). Corrections welcome.

## Chips

| Part | Role | Emulator model |
|---|---|---|
| **Artery AT32F403AVGT7** — Cortex-M4F, up to 240 MHz, 1 MB flash, 96 KB RAM (224 KB with EOPB0) | MCU | Renode Cortex-M4F + our AT32 peripheral models |
| **Beken BK4829** ×2 | VHF (chip 0) and UHF (chip 1) transceivers | `Bk4829.cs` |
| **Skyworks SI4732** | AM / FM broadcast, shortwave (SSB with a patch) | `Si4732.cs` |
| **ST7789V**-type controller, 240×320 TFT | Display, 8-bit 8080 parallel bus | `Rt950Lcd.cs` |
| **Winbond W25Q128** (16 MB) or **Zbit 4 MB** (`--flash zbit4m`, JEDEC `5E 40 16`) | SPI NOR flash: settings, channels, calibration, stock fonts and splash | `W25qFlash.cs` |
| Key matrix 4×4 + 4 grounded keys | Front panel | `Rt950Keypad.cs` |
| GPS (NMEA-0183) | `USART3` (PB10/PB11, 9600 8N1), power `PA8` active-low | `Rt950Gps.cs` |
| Bluetooth module | On `USART1` (PA9/PA10, 115200 / 9600 KISS), power `PB9` active-high | `Rt950Bt.cs` |

## Memory map (MCU)

| Address | What |
|---|---|
| 0x08000000–0x08002FFF | Stock bootloader (12 KB) |
| 0x08003000– | Application (what firmware files contain) |
| 0x20000000 | SRAM, 96 KB, or 224 KB when the user system data's EOPB0 byte says so |
| 0x1FFFF000 | Factory information: flash size, 96-bit UID; 0x1FFFF800 user system data (option bytes) |
| 0xE0042000 | DEBUG IDCODE (0x70050344 for AT32F403AVGT7; Ferrite checks it) |

## Pins and buses

| Function | Pins | Notes |
|---|---|---|
| Display data | PD8–PD15 | 8-bit bus |
| Display WR# / CS# / D/C# | PD0 / PD1 / PD3 | byte latched on WR# rising |
| Key matrix rows | PC0–PC3 | driven by firmware |
| Key matrix columns | PD7, PD6, PD5, PD4 | read, pulled up |
| PTT | PE3 | active low |
| Side keys | PE5, PA12 | active low |
| Other key / detect inputs | PE2, PE6, PB4/PB5 (encoder), PC7, PC8, PC15 | idle high in the model |
| Power switch sense | PE0 | low = on |
| Main power hold latch | PA11 | active-high (`PWR_HOLD`, cleared on shutdown); read via `board Power` |
| Bluetooth power enable | PB9 | active-high (`BT_PWR_EN`); read via `board Power` |
| GPS power enable | PA8 | active-low (`GPS_PWR_N`); wired to `gps@0`, read via `board Power` |
| BK4829 3-wire bus | SCK PE10, SDA PE11 (both ways), CS# PE8 (VHF) / PE15 (UHF) | 8-bit address (bit 7 = read) + 16-bit data, MSB first, `AfterFall` read timing |
| SI4732 I²C (bit-banged) | SCL PB6, SDA PB7, RST# PA6 | address 0x11; `GET_REV` PN configurable (`si PartNumber 0x3F`) |
| SPI flash | SPI2 (PB13/14/15), CS# PB12 | |
| Battery | PA1 = ADC1 channel 1 | mV ≈ (raw >> 4) × 48.2 |
| Receive audio (BK4829 EARO) | PA2 = ADC1 channel 2 | sampled with TMR4 CH4 trigger → DMA1 channel 1 |
| Transmit audio → BK4829 mic | PA4 = DAC1 | TMR6-paced, DMA2 channel 3; PC12 high routes it |
| PA drive level | PA5 = DAC2 | static value |
| Clock of BARA 2.3 | TMR5 | 32 bits wide: CTRL1 bit 10 (PMEN), only in TMR2 and TMR5 |
| Backlight | TMR8 PWM, ≈31.7 kHz | |
| Programming cable / console | UART4 | PocketFox console 115200 8N1; CPS/KISS via `--uart4-port` and `tools/cps_probe.py` |
| Bluetooth transparent UART | USART1 (PA9/PA10) | 115200 8N1 (9600 KISS); `--bt-port` or `Rt950Bt.cs` |
| GPS NMEA input | USART3 (PB10/PB11) | 9600 8N1; `$GPGGA`, `$GPVTG`, `$GPZDA` from `Rt950Gps.cs` |

## SPI flash layout (stock V0.27)

Measured by tracing the stock firmware's reads in the emulator; details in
[docs/ru/06-stock-spi-map.md](ru/06-stock-spi-map.md) (Russian).

| Address | Content |
|---|---|
| 0x000000–0x012FFF | Channels, settings, state |
| 0x00F000 | Factory calibration (PA curves, battery gauge, tuning block) |
| 0x090000 | Splash, 240×320 RGB565 |
| 0x15C000 | ASCII font, 39 bytes per character |
| 0x1CCF00 | Large digits, 19×26 RGB565 little-endian, 988 bytes each |

## Clocks

The emulator does not assume a clock: `At32Crm.cs` works it out from the CRM registers the firmware writes
(PLL source and multiplier, AHB/APB dividers). Stock, Ferrite, Hiram and nicAI950 run at **120 MHz**; PocketFox at
**240 MHz** (HEXT 8 MHz / 2 × 60).

## What a firmware must do that is easy to forget

The emulator shows these as the radio does, and `tools/preflight.py` names them:

- **Display:** wake it (0x11), switch it on (0x29), send 0x21, and set the rotation 0x36 to 0xC0 (the glass is mounted upside down; the chip itself starts at 0x00). Every working firmware sends 0x21; without it this panel is
  expected to show negative colours. After its reset the panel takes 18-bit pixels until 0x3A says 16-bit (0x55).
- **Knob:** PB4 belongs to JTAG after a reset. Free it with SWJTAG = 010 in IOMUX_REMAP (0x40010004) or REMAP7.
- **Watchdog:** Ferrite and Hiram run it at 6.5 s. A firmware that hangs is restarted; CRM_CTRLSTS bit 29 tells it why.
  `wdt Status` shows it, `wdt Bites false` only reports.

- **Clock enables and resets** (CRM 0x0C to 0x1C): a timer, ADC, DAC or DMA whose clock the firmware switches off takes no writes
  and reads 0; a block reset restores its registers. A clock that was never switched on is not held against the firmware:
  on the radio the bootloader may have done it. `crm Gated` tells.

## BK4829 registers the models answer

| Register | Meaning | Model |
|---|---|---|
| REG_00 | Chip ID | 0x4829 |
| REG_38/39 | Frequency, 10 Hz units | read to know where the receiver listens |
| REG_30 | Mode; bit 1 = transmit chain on (receive = 0xBFF1) | transmit detection |
| REG_67 | RSSI, dBm = value / 2 − 160 | from the air |
| REG_65 | Noise | falls as the signal rises |
| REG_63 | Glitch count | 0 on a carrier, 40 on noise |
| REG_0C | bit 0 interrupt pending, bit 1 squelch open, bit 10 CTCSS found | from the air |
| REG_78, REG_4D/4E/4F | Squelch open / close thresholds: RSSI, noise, glitch | read; squelch has hysteresis |
| REG_3F / REG_02 | Interrupt enables / flags (squelch found 3, lost 2, CTCSS found 7, lost 6); writing REG_02 clears | events |
| REG_07 / REG_51 | CTCSS tone (`CTC1` = Hz × 20.64888, mode `<15:13>` = 0) & mode (`REG_51<12>`) | `CTC1` kept separate from `CTC2` (`0x21CD`) writes; compared with carrier tone when `REG_51<12>` = 1 |
| REG_68 | CTCSS scan result | the carrier's tone |
| REG_32 bit 0, REG_0D/0E | Frequency scan on / strongest carrier found (10 Hz) | from the air |
| REG_40 bit 12, REG_50 bit 15 | Deviation on, transmit audio muted | `bk0 TxPower` says NO-DEVIATION or MUTED |
| REG_52 | CTCSS window: how far off a tone may be, to be found and to be kept (0.1 Hz or 0.1 % steps) | as set |
| REG_58 bit 0, REG_59 bits 11, 12, REG_5D | FSK modem on, to transmit, to receive; packet length | a packet is sent or heard only so |
| REG_58 modes, REG_5A/5B, REG_5C bit 6 | FSK or FFSK, sync bytes, CRC | must agree between two radios, else the packet is not heard |
| REG_24 bits 5, 4, REG_09 | DTMF decoder on; its tone coefficients, 128 × cos(2πf / 8400) | a digit is heard only so |
| REG_3B, REG_3C `<15:8>` | The crystal the chip is told it has, 5 Hz steps | moves the real frequency (`OnAirHz`) against `CrystalHz` |
| REG_7E bits 15, 14:12, REG_10 to 14 | AGC fixed at one entry of the gain table | RSSI moves with the gain (as on the UV-K5; not measured here) |
| REG_47, REG_48, REG_43 bit 2, REG_30 bit 9 | Sound output, its gains, on or off | gain or silence at the ADC; 0 dB = the stock setting 0xB2BF |
| REG_2B, REG_2F `<13:8>`, REG_28 `<11:9>` | Receive: 300 Hz and 3 kHz filters, de-emphasis and its gain, DC filter | `bk0 RxAudio` tells the response |
| REG_54/55, REG_75; REG_44/45, REG_74 | Response at 300 and 3000 Hz, receive; transmit | the values with a known meaning in dB; others count as 0 dB |
| REG_7D `<5:0>`, REG_2C `<5:0>`, REG_29, REG_2F `<7:0>`, REG_40 `<11:0>`, REG_43 `<8:6>` | Transmit: microphone and pre-emphasis gain, DC filter, soft limiter, deviation, filter | `bk0 TxAudio`; the microphone gain also moves VOX |
| REG_73 bit 4 | AFC off | with the DC filter off too, a carrier off frequency gives a steady voltage |
| REG_00 write bit 15 | Soft reset | power-on values (BK4819 V3 register list) |
| others | — | plain storage |

Register meanings follow Beken's BK4829 register table (V1.0, 2023) and its BK4819 V3 register list; the firmwares' own writes
(interrupt enables 0x07FE, squelch thresholds, CTCSS words) match it.
