// SPDX-License-Identifier: 0BSD
// Minimal bare-metal starter firmware for the Radtel RT-950 Pro (AT32F403A).
// Clean-room, zero external SDK dependencies. Demonstrates:
//   - Power latch (PA11 PWR_HOLD = 1)
//   - Front-panel LEDs (PC13 red TX, PC14 green RX) and LCD backlight (PC6)
//   - UART4 serial console (PC10/PC11, 115200 8N1 at default 8 MHz HICK)
//   - Bit-banged 3-wire BK4829 #0 ID read (REG_00 == 0x4829, AfterFall timing)
//   - ADC1 channel 1 battery readout (PA1 -> VBAT mV on UART4 and LCD)
//   - ST7789V 8-bit 8080 LCD drawing (PD8-PD15, PD0 WR#, PD1 CS#, PD3 D/C#)
//   - Live PTT polling (PE3, active-low) -> LEDs, LCD, BK4829 TX + 1750 Hz tone, UART4 log
#include <stdint.h>

#define REG32(addr) (*(volatile uint32_t *)(addr))

#define CRM_BASE    0x40021000u
#define CRM_APB2EN  REG32(CRM_BASE + 0x18u)
#define CRM_APB1EN  REG32(CRM_BASE + 0x1Cu)

#define GPIOA_BASE  0x40010800u
#define GPIOB_BASE  0x40010C00u
#define GPIOC_BASE  0x40011000u
#define GPIOD_BASE  0x40011400u
#define GPIOE_BASE  0x40011800u

#define GPIO_CFGLR(b) REG32((b) + 0x00u)
#define GPIO_CFGHR(b) REG32((b) + 0x04u)
#define GPIO_IDT(b)   REG32((b) + 0x08u)
#define GPIO_ODT(b)   REG32((b) + 0x0Cu)
#define GPIO_SCR(b)   REG32((b) + 0x10u)
#define GPIO_CLR(b)   REG32((b) + 0x14u)

#define UART4_BASE  0x40004C00u
#define UART4_STS   REG32(UART4_BASE + 0x00u)
#define UART4_DT    REG32(UART4_BASE + 0x04u)
#define UART4_BAUDR REG32(UART4_BASE + 0x08u)
#define UART4_CTRL1 REG32(UART4_BASE + 0x0Cu)

#define ADC1_BASE   0x40012400u
#define ADC1_STS    REG32(ADC1_BASE + 0x00u)
#define ADC1_CTRL2  REG32(ADC1_BASE + 0x08u)
#define ADC1_OSQ3   REG32(ADC1_BASE + 0x34u)
#define ADC1_ODT    REG32(ADC1_BASE + 0x4Cu)

#define LCD_W 240u
#define LCD_H 320u

// RGB565 palette
#define COL_BG     0x0842u  // deep slate navy
#define COL_BAR    0x1295u  // cobalt header
#define COL_WHITE  0xFFFFu
#define COL_CYAN   0x4F7Fu
#define COL_GREEN  0x2E8Bu
#define COL_RED    0xE986u
#define COL_MUTED  0x9CD3u

extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;

static void delay_nop(volatile uint32_t n) {
    while (n--) {
        __asm volatile("nop");
    }
}

static void gpio_mode(uint32_t base, uint32_t pin, uint32_t mode_cnf) {
    volatile uint32_t *reg = (pin < 8u) ? &GPIO_CFGLR(base) : &GPIO_CFGHR(base);
    uint32_t shift = (pin & 7u) * 4u;
    uint32_t v = *reg;
    v &= ~(0xFu << shift);
    v |= (mode_cnf & 0xFu) << shift;
    *reg = v;
}

static inline void gpio_set(uint32_t base, uint32_t pin) { GPIO_SCR(base) = 1u << pin; }
static inline void gpio_clr(uint32_t base, uint32_t pin) { GPIO_CLR(base) = 1u << pin; }
static inline uint32_t gpio_get(uint32_t base, uint32_t pin) { return (GPIO_IDT(base) >> pin) & 1u; }

// ---- UART4 (115200 8N1 at default 8 MHz HICK) ----
static void uart4_init(void) {
    gpio_mode(GPIOC_BASE, 10, 0xBu);  // PC10 TX: AF push-pull 50 MHz
    gpio_set(GPIOC_BASE, 11);
    gpio_mode(GPIOC_BASE, 11, 0x8u);  // PC11 RX: input pull-up
    UART4_BAUDR = 0x0045u;            // 8,000,000 / 115,200 ~= 69.4
    UART4_CTRL1 = 0x200Cu;            // UEN | TEN | REN
}

static void uart4_putc(char c) {
    while ((UART4_STS & 0x80u) == 0u) {}
    UART4_DT = (uint8_t)c;
}

static void uart4_puts(const char *s) {
    while (*s) {
        uart4_putc(*s++);
    }
}

static void uart4_put_hex16(uint16_t v) {
    static const char hex[] = "0123456789ABCDEF";
    uart4_puts("0x");
    for (int i = 12; i >= 0; i -= 4) {
        uart4_putc(hex[(v >> i) & 0xFu]);
    }
}

static void fmt_u32(char out[11], uint32_t v) {
    char tmp[10];
    int n = 0;
    if (v == 0u) {
        out[0] = '0';
        out[1] = '\0';
        return;
    }
    while (v > 0u && n < 10) {
        tmp[n++] = (char)('0' + (v % 10u));
        v /= 10u;
    }
    for (int i = 0; i < n; i++) {
        out[i] = tmp[n - 1 - i];
    }
    out[n] = '\0';
}

static void uart4_put_u32(uint32_t v) {
    char buf[11];
    fmt_u32(buf, v);
    uart4_puts(buf);
}

// ---- ADC1 channel reader (ch1 = PA1 battery, ch16 = internal temp sensor) ----
static uint32_t adc1_read_ch(uint32_t ch) {
    ADC1_OSQ3 = ch & 0x1Fu;
    ADC1_CTRL2 = (1u << 0) | (1u << 22);  // ADCON | OCSWTRG
    while ((ADC1_STS & 0x02u) == 0u) {}
    return ADC1_ODT & 0xFFFu;
}

static uint32_t adc1_read_vbat_mv(void) {
    gpio_mode(GPIOA_BASE, 1, 0x0u);   // PA1 analog input
    uint32_t raw = adc1_read_ch(1u);
    return ((raw >> 4) * 482u) / 10u; // matches At32Adc / Ferrite scaling
}

// ---- BK4829 #0 (VHF) 3-wire write ----
static void bk4829_write0(uint8_t reg, uint16_t val) {
    gpio_set(GPIOE_BASE, 15);
    gpio_set(GPIOE_BASE, 8);
    gpio_clr(GPIOE_BASE, 10);
    gpio_mode(GPIOE_BASE, 8, 0x3u);
    gpio_mode(GPIOE_BASE, 15, 0x3u);
    gpio_mode(GPIOE_BASE, 10, 0x3u);
    gpio_mode(GPIOE_BASE, 11, 0x3u);

    uint8_t addr = (uint8_t)(reg & 0x7Fu);  // bit 7 = 0 -> write
    gpio_clr(GPIOE_BASE, 8);                // CS# low
    for (int i = 7; i >= 0; i--) {
        if ((addr >> i) & 1u) gpio_set(GPIOE_BASE, 11);
        else                  gpio_clr(GPIOE_BASE, 11);
        gpio_set(GPIOE_BASE, 10);
        delay_nop(2);
        gpio_clr(GPIOE_BASE, 10);
        delay_nop(2);
    }
    for (int i = 15; i >= 0; i--) {
        if ((val >> i) & 1u) gpio_set(GPIOE_BASE, 11);
        else                 gpio_clr(GPIOE_BASE, 11);
        gpio_set(GPIOE_BASE, 10);
        delay_nop(2);
        gpio_clr(GPIOE_BASE, 10);
        delay_nop(2);
    }
    gpio_set(GPIOE_BASE, 8);                // CS# high
}

// ---- BK4829 #0 (VHF) 3-wire read with AfterFall timing ----
// PE8 = CS# (VHF), PE15 = CS# (UHF), PE10 = SCK, PE11 = SDA
static uint16_t bk4829_read0(uint8_t reg) {
    gpio_set(GPIOE_BASE, 15);
    gpio_set(GPIOE_BASE, 8);
    gpio_clr(GPIOE_BASE, 10);
    gpio_mode(GPIOE_BASE, 8, 0x3u);
    gpio_mode(GPIOE_BASE, 15, 0x3u);
    gpio_mode(GPIOE_BASE, 10, 0x3u);
    gpio_mode(GPIOE_BASE, 11, 0x3u);

    uint8_t addr = (uint8_t)(0x80u | (reg & 0x7Fu));
    gpio_clr(GPIOE_BASE, 8);  // CS# low
    for (int i = 7; i >= 0; i--) {
        if ((addr >> i) & 1u) gpio_set(GPIOE_BASE, 11);
        else                  gpio_clr(GPIOE_BASE, 11);
        gpio_set(GPIOE_BASE, 10);
        delay_nop(2);
        if (i > 0) {
            gpio_clr(GPIOE_BASE, 10);
            delay_nop(2);
        }
    }

    // Switch SDA (PE11) to input with pull-up before reading 16 bits.
    gpio_set(GPIOE_BASE, 11);
    gpio_mode(GPIOE_BASE, 11, 0x8u);

    uint16_t val = 0;
    for (int i = 0; i < 16; i++) {
        gpio_clr(GPIOE_BASE, 10);  // AfterFall: chip drives next bit on SCK falling edge
        delay_nop(2);
        val = (uint16_t)((val << 1) | gpio_get(GPIOE_BASE, 11));
        gpio_set(GPIOE_BASE, 10);
        delay_nop(2);
    }
    gpio_clr(GPIOE_BASE, 10);
    gpio_set(GPIOE_BASE, 8);
    return val;
}

// ---- ST7789V 8-bit 8080 display (PD8-PD15 data, PD0 WR#, PD1 CS#, PD3 D/C#) ----
static inline void lcd_bus_write(uint8_t b) {
    GPIO_CLR(GPIOD_BASE) = 0xFF00u | 1u;  // data lines low + WR# low
    GPIO_SCR(GPIOD_BASE) = (uint32_t)b << 8;
    GPIO_SCR(GPIOD_BASE) = 1u;            // WR# rising latches byte
}

static void lcd_cmd(uint8_t cmd) {
    gpio_clr(GPIOD_BASE, 3);  // D/C# = 0 (command)
    lcd_bus_write(cmd);
}

static void lcd_data(uint8_t d) {
    gpio_set(GPIOD_BASE, 3);  // D/C# = 1 (data)
    lcd_bus_write(d);
}

static void lcd_window(uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1) {
    lcd_cmd(0x2Au);
    lcd_data((uint8_t)(x0 >> 8)); lcd_data((uint8_t)x0);
    lcd_data((uint8_t)(x1 >> 8)); lcd_data((uint8_t)x1);
    lcd_cmd(0x2Bu);
    lcd_data((uint8_t)(y0 >> 8)); lcd_data((uint8_t)y0);
    lcd_data((uint8_t)(y1 >> 8)); lcd_data((uint8_t)y1);
    lcd_cmd(0x2Cu);
    gpio_set(GPIOD_BASE, 3);
}

static void lcd_fill_rect(uint16_t x, uint16_t y, uint16_t w, uint16_t h, uint16_t col) {
    uint8_t hi = (uint8_t)(col >> 8);
    uint8_t lo = (uint8_t)col;
    uint32_t count = (uint32_t)w * (uint32_t)h;
    gpio_clr(GPIOD_BASE, 1);  // CS# low
    lcd_window(x, y, (uint16_t)(x + w - 1u), (uint16_t)(y + h - 1u));
    while (count--) {
        lcd_bus_write(hi);
        lcd_bus_write(lo);
    }
    gpio_set(GPIOD_BASE, 1);  // CS# high
}

static void lcd_init(void) {
    gpio_set(GPIOD_BASE, 0);  // WR# idle high
    gpio_set(GPIOD_BASE, 1);  // CS# idle high
    gpio_set(GPIOD_BASE, 3);
    GPIO_CFGLR(GPIOD_BASE) = (GPIO_CFGLR(GPIOD_BASE) & ~0x0000F0FFu) | 0x00003033u;  // PD0, PD1, PD3 out PP
    GPIO_CFGHR(GPIOD_BASE) = 0x33333333u;                                             // PD8-PD15 out PP
    gpio_clr(GPIOD_BASE, 1);
    lcd_cmd(0x11u);  // SLPOUT
    lcd_cmd(0x3Au); lcd_data(0x55u);  // COLMOD: RGB565
    lcd_cmd(0x36u); lcd_data(0xC0u);  // MADCTL: the glass is mounted upside down
    lcd_cmd(0x21u);  // INVON: this panel shows negative colours without it
    lcd_cmd(0x29u);  // DISPON
    gpio_set(GPIOD_BASE, 1);
}

// Compact 5x7 font (5 columns, LSB = top row) for starter UI text.
static const uint8_t *glyph5x7(char c) {
    static const uint8_t sp[5]  = {0x00,0x00,0x00,0x00,0x00};
    static const uint8_t dash[5]= {0x08,0x08,0x08,0x08,0x08};
    static const uint8_t dot[5] = {0x00,0x60,0x60,0x00,0x00};
    static const uint8_t col[5] = {0x00,0x36,0x36,0x00,0x00};
    static const uint8_t digs[10][5] = {
        {0x3E,0x51,0x49,0x45,0x3E},{0x00,0x42,0x7F,0x40,0x00},
        {0x42,0x61,0x51,0x49,0x46},{0x21,0x41,0x45,0x4B,0x31},
        {0x18,0x14,0x12,0x7F,0x10},{0x27,0x45,0x45,0x45,0x39},
        {0x3C,0x4A,0x49,0x49,0x30},{0x01,0x71,0x09,0x05,0x03},
        {0x36,0x49,0x49,0x49,0x36},{0x06,0x49,0x49,0x29,0x1E},
    };
    static const uint8_t alpha[26][5] = {
        {0x7E,0x11,0x11,0x11,0x7E}, // A
        {0x7F,0x49,0x49,0x49,0x36}, // B
        {0x3E,0x41,0x41,0x41,0x22}, // C
        {0x7F,0x41,0x41,0x22,0x1C}, // D
        {0x7F,0x49,0x49,0x49,0x41}, // E
        {0x7F,0x09,0x09,0x09,0x01}, // F
        {0x3E,0x41,0x49,0x49,0x7A}, // G
        {0x7F,0x08,0x08,0x08,0x7F}, // H
        {0x00,0x41,0x7F,0x41,0x00}, // I
        {0x20,0x40,0x41,0x3F,0x01}, // J
        {0x7F,0x08,0x14,0x22,0x41}, // K
        {0x7F,0x40,0x40,0x40,0x40}, // L
        {0x7F,0x02,0x0C,0x02,0x7F}, // M
        {0x7F,0x04,0x08,0x10,0x7F}, // N
        {0x3E,0x41,0x41,0x41,0x3E}, // O
        {0x7F,0x09,0x09,0x09,0x06}, // P
        {0x3E,0x41,0x51,0x21,0x5E}, // Q
        {0x7F,0x09,0x19,0x29,0x46}, // R
        {0x46,0x49,0x49,0x49,0x31}, // S
        {0x01,0x01,0x7F,0x01,0x01}, // T
        {0x3F,0x40,0x40,0x40,0x3F}, // U
        {0x1F,0x20,0x40,0x20,0x1F}, // V
        {0x3F,0x40,0x38,0x40,0x3F}, // W
        {0x63,0x14,0x08,0x14,0x63}, // X
        {0x07,0x08,0x70,0x08,0x07}, // Y
        {0x61,0x51,0x49,0x45,0x43}, // Z
    };
    if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
    if (c >= '0' && c <= '9') return digs[c - '0'];
    if (c >= 'A' && c <= 'Z') return alpha[c - 'A'];
    if (c == '-') return dash;
    if (c == '.') return dot;
    if (c == ':') return col;
    return sp;
}

static void lcd_text(uint16_t x, uint16_t y, const char *s, uint16_t fg, uint16_t bg, uint16_t scale) {
    while (*s) {
        const uint8_t *g = glyph5x7(*s++);
        uint16_t gw = (uint16_t)(6u * scale);
        uint16_t gh = (uint16_t)(7u * scale);
        gpio_clr(GPIOD_BASE, 1);
        lcd_window(x, y, (uint16_t)(x + gw - 1u), (uint16_t)(y + gh - 1u));
        for (uint16_t row = 0; row < 7u; row++) {
            for (uint16_t sy = 0; sy < scale; sy++) {
                for (uint16_t col = 0; col < 6u; col++) {
                    uint16_t px = (col < 5u && ((g[col] >> row) & 1u)) ? fg : bg;
                    uint8_t hi = (uint8_t)(px >> 8), lo = (uint8_t)px;
                    for (uint16_t sx = 0; sx < scale; sx++) {
                        lcd_bus_write(hi);
                        lcd_bus_write(lo);
                    }
                }
            }
        }
        gpio_set(GPIOD_BASE, 1);
        x = (uint16_t)(x + gw);
    }
}

static void draw_status(int tx) {
    uint16_t col = tx ? COL_RED : COL_GREEN;
    lcd_fill_rect(20, 210, 200, 54, col);
    lcd_text(tx ? 68 : 74, 224, tx ? "TX ACTIVE" : "RX READY", COL_WHITE, col, 2);
}

static void fmt_hex16(char out[7], uint16_t v) {
    static const char hex[] = "0123456789ABCDEF";
    out[0] = '0'; out[1] = 'X';
    for (int i = 0; i < 4; i++) {
        out[2 + i] = hex[(v >> (12 - i * 4)) & 0xFu];
    }
    out[6] = '\0';
}

static int str_eq(const char *a, const char *b) {
    while (*a && *b) {
        if (*a++ != *b++) return 0;
    }
    return *a == *b;
}

static void bk4829_rx_146520(void) {
    bk4829_write0(0x37u, 0x9F1Fu);  // LDO/DSP/XTAL/BG on
    bk4829_write0(0x38u, 0x9260u);  // 146.520 MHz low
    bk4829_write0(0x39u, 0x00DFu);  // 146.520 MHz high
    bk4829_write0(0x78u, 0x5848u);  // SQ open=88 (-116 dBm), close=72 (-124 dBm)
    bk4829_write0(0x70u, 0x0000u);  // TONE1 off
    bk4829_write0(0x36u, 0x003Fu);  // PA bias 0
    bk4829_write0(0x30u, 0x0200u);  // everything off but the audio output: bit 15 going 0 -> 1 calibrates the VCO
    bk4829_write0(0x30u, 0xBFF1u);  // RX enable
    bk4829_write0(0x5Du, 0x0300u);  // data packets of 4 bytes
    bk4829_write0(0x58u, 0x0001u);  // modem on, plain FSK
    bk4829_write0(0x59u, 0x1000u);  // listen for a packet
}

static void bk4829_tx_146520(void) {
    bk4829_write0(0x37u, 0x9F1Fu);  // LDO/DSP/XTAL/BG on
    bk4829_write0(0x38u, 0x9260u);  // 146.520 MHz low
    bk4829_write0(0x39u, 0x00DFu);  // 146.520 MHz high
    bk4829_write0(0x36u, 0xAA3Fu);  // PA bias 170 -> TX HIGH
    bk4829_write0(0x71u, 0x4694u);  // 1750 Hz TONE1
    bk4829_write0(0x70u, 0x8050u);  // TONE1 enable
    bk4829_write0(0x30u, 0x0200u);  // receiver off, and the 0 -> 1 edge of bit 15 calibrates the VCO
    bk4829_write0(0x30u, 0xC3FAu);  // TX enable: PLL, PA gain, TX DSP (0xC1FE for the microphone instead of tones)
}

static void handle_cmd(const char *cmd) {
    if (str_eq(cmd, "help")) {
        uart4_puts("CMDS: help id vbat temp rx tx rssi fsktx fskrx\r\n");
    } else if (str_eq(cmd, "id")) {
        uart4_puts("BK4829 VHF ID: ");
        uart4_put_hex16(bk4829_read0(0x00u));
        uart4_puts("\r\n");
    } else if (str_eq(cmd, "vbat")) {
        uart4_puts("VBAT: ");
        uart4_put_u32(adc1_read_vbat_mv());
        uart4_puts(" mV\r\n");
    } else if (str_eq(cmd, "temp")) {
        uint32_t raw = adc1_read_ch(16u);
        int32_t c = 25 + ((1774 - (int32_t)raw) * 33000) / 172032;
        uart4_puts("TEMP: ");
        uart4_put_hex16((uint16_t)raw);
        uart4_puts(" (");
        if (c < 0) {
            uart4_putc('-');
            c = -c;
        }
        uart4_put_u32((uint32_t)c);
        uart4_puts(" C)\r\n");
    } else if (str_eq(cmd, "rx")) {
        bk4829_rx_146520();
        gpio_clr(GPIOC_BASE, 13);
        gpio_set(GPIOC_BASE, 14);
        uart4_puts("MODE: RX 146.520\r\n");
    } else if (str_eq(cmd, "tx")) {
        bk4829_tx_146520();
        gpio_set(GPIOC_BASE, 13);
        gpio_clr(GPIOC_BASE, 14);
        uart4_puts("MODE: TX 146.520\r\n");
    } else if (str_eq(cmd, "fsktx")) {
        bk4829_tx_146520();
        bk4829_write0(0x70u, 0x00E0u);  // the modem's tone generator and its gain
        bk4829_write0(0x72u, 0x3065u);  // 1200 baud (Hz x 10.32444)
        bk4829_write0(0x5Du, 0x0300u);  // 4 bytes
        bk4829_write0(0x58u, 0x0001u);  // modem on, plain FSK
        bk4829_write0(0x59u, 0x8800u);  // clear FSK TX FIFO + TX enable
        bk4829_write0(0x59u, 0x0800u);
        bk4829_write0(0x5Fu, 0xCAFEu);
        bk4829_write0(0x5Fu, 0xBABEu);
        gpio_set(GPIOC_BASE, 13);
        gpio_clr(GPIOC_BASE, 14);
        uart4_puts("FSK TX: CAFEBABE\r\n");
    } else if (str_eq(cmd, "fskrx")) {
        uint16_t r0b = bk4829_read0(0x0Bu);
        uint16_t w0 = bk4829_read0(0x5Fu);
        uint16_t w1 = bk4829_read0(0x5Fu);
        uart4_puts("FSK RX: 0B=");
        uart4_put_hex16(r0b);
        uart4_puts(" W0=");
        uart4_put_hex16(w0);
        uart4_puts(" W1=");
        uart4_put_hex16(w1);
        uart4_puts("\r\n");
    } else if (str_eq(cmd, "rssi")) {
        uint32_t r67 = bk4829_read0(0x67u) & 0x01FFu;
        uint32_t sq = (bk4829_read0(0x0Cu) >> 1) & 1u;
        uart4_puts("RSSI: ");
        uart4_put_u32(r67);
        uart4_puts(" SQ: ");
        uart4_put_u32(sq);
        uart4_puts("\r\n");
    } else {
        uart4_puts("ERR\r\n");
    }
}

int main(void) {
    // 1. Power latch (PA11 PWR_HOLD = 1) so a real radio stays powered after releasing the switch.
    gpio_set(GPIOA_BASE, 11);
    gpio_mode(GPIOA_BASE, 11, 0x3u);

    // 2. Backlight (PC6 ON) and front-panel LEDs (PC13 red TX off, PC14 green RX on).
    gpio_set(GPIOC_BASE, 6);
    gpio_mode(GPIOC_BASE, 6, 0x3u);
    gpio_clr(GPIOC_BASE, 13);
    gpio_mode(GPIOC_BASE, 13, 0x3u);
    gpio_set(GPIOC_BASE, 14);
    gpio_mode(GPIOC_BASE, 14, 0x3u);

    // 3. PTT button (PE3, active-low with pull-up).
    gpio_set(GPIOE_BASE, 3);
    gpio_mode(GPIOE_BASE, 3, 0x8u);

    // 4. UART4 banner
    uart4_init();
    uart4_puts("Hello RT-950 Pro! (0BSD starter)\r\n");

    // 5. Probe BK4829 #0 chip ID (expect 0x4829)
    uint16_t id = bk4829_read0(0x00u);
    uart4_puts("BK4829 VHF ID: ");
    uart4_put_hex16(id);
    uart4_puts("\r\n");

    // 5b. Read live battery voltage from ADC1 channel 1 (PA1)
    uint32_t vbat_mv = adc1_read_vbat_mv();
    uart4_puts("VBAT: ");
    uart4_put_u32(vbat_mv);
    uart4_puts(" mV\r\n");

    // 6. Initialize display and render status screen
    lcd_init();
    lcd_fill_rect(0, 0, LCD_W, LCD_H, COL_BG);
    lcd_fill_rect(0, 0, LCD_W, 48, COL_BAR);
    lcd_text(22, 17, "HELLO RT-950 PRO", COL_WHITE, COL_BAR, 2);

    lcd_text(20, 68, "0BSD STARTER FW", COL_CYAN, COL_BG, 2);
    lcd_text(20, 100, "BK4829 ID:", COL_MUTED, COL_BG, 2);
    char id_str[7];
    fmt_hex16(id_str, id);
    lcd_text(146, 100, id_str, COL_WHITE, COL_BG, 2);
    lcd_text(20, 128, "VBAT:", COL_MUTED, COL_BG, 2);
    char vbat_str[11];
    fmt_u32(vbat_str, vbat_mv);
    lcd_text(86, 128, vbat_str, COL_WHITE, COL_BG, 2);
    lcd_text(146, 128, "MV", COL_MUTED, COL_BG, 2);
    lcd_text(20, 156, "PA11 LATCH: ON", COL_MUTED, COL_BG, 2);
    lcd_text(20, 182, "HOLD PTT FOR TX", COL_MUTED, COL_BG, 2);

    int last_tx = -1;
    char cmd_buf[32];
    int cmd_len = 0;
    for (;;) {
        int tx = (gpio_get(GPIOE_BASE, 3) == 0u) ? 1 : 0;
        if (tx != last_tx) {
            if (tx) {
                gpio_set(GPIOC_BASE, 13);
                gpio_clr(GPIOC_BASE, 14);
                bk4829_tx_146520();
                uart4_puts("PTT DOWN\r\n");
            } else {
                gpio_clr(GPIOC_BASE, 13);
                gpio_set(GPIOC_BASE, 14);
                if (last_tx == 1) {
                    bk4829_write0(0x70u, 0x0000u);  // TONE1 off
                    bk4829_write0(0x30u, 0xBFF1u);  // RX mode
                    bk4829_write0(0x36u, 0x003Fu);  // PA bias 0
                }
                if (last_tx >= 0) uart4_puts("PTT UP\r\n");
            }
            draw_status(tx);
            last_tx = tx;
        }
        while ((UART4_STS & 0x20u) != 0u) {
            char ch = (char)(UART4_DT & 0xFFu);
            if (ch == '\r' || ch == '\n') {
                if (cmd_len > 0) {
                    cmd_buf[cmd_len] = '\0';
                    handle_cmd(cmd_buf);
                    cmd_len = 0;
                }
            } else if (cmd_len < (int)sizeof(cmd_buf) - 1) {
                cmd_buf[cmd_len++] = ch;
            }
        }
        delay_nop(2000);
    }
}

void Fault_Handler(void) {
    CRM_APB2EN |= 1u << 4;
    gpio_set(GPIOC_BASE, 13);
    gpio_mode(GPIOC_BASE, 13, 0x3u);
    for (;;) {}
}

void Reset_Handler(void) {
    uint32_t *src = &_sidata;
    uint32_t *dst = &_sdata;
    while (dst < &_edata) *dst++ = *src++;
    dst = &_sbss;
    while (dst < &_ebss) *dst++ = 0u;

    // Enable IOMUX + GPIOA..E + ADC1 (APB2) and UART4 (APB1).
    CRM_APB2EN |= 0x0000007Du | (1u << 9);
    CRM_APB1EN |= (1u << 19);

    // PB3, PB4 (the knob) and PA15 belong to JTAG after a reset: free them, keep SWD (IOMUX_REMAP SWJTAG = 010).
    REG32(0x40010004u) = 2u << 24;

    main();
    for (;;) {}
}

__attribute__((section(".vectors"), used))
const void *const vector_table[16] = {
    &_estack,       // Initial SP
    Reset_Handler,  // Reset
    Fault_Handler,  // NMI
    Fault_Handler,  // HardFault
    Fault_Handler,  // MemManage
    Fault_Handler,  // BusFault
    Fault_Handler,  // UsageFault
    0, 0, 0, 0,
    Fault_Handler,  // SVCall
    Fault_Handler,  // DebugMon
    0,
    Fault_Handler,  // PendSV
    Fault_Handler,  // SysTick
};

__attribute__((section(".model_tag"), used))
const char model_tag[12] = "RT-950      ";

__attribute__((section(".boot_tag"), used))
const char boot_tag[12] = "RT-950      ";
