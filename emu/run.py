#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Run an RT-950 Pro firmware image in Renode, headless, for a while; report where it got to.

    python emu/run.py work/ferrite-0.9.14/mcu.bin --seconds 3
    python emu/run.py work/RT_950Pro_V0.27_260203/mcu.bin --seconds 3 --boot

Output: emu/out/<name>/ run.resc, renode.log (unhandled peripheral accesses), state.txt.
--boot also loads the stock bootloader at 0x08000000 and starts there (as the real radio does).
Our own code; the approach (a generated Renode script, a headless run, a screenshot) follows theint3rn's D168UV-EMU.
"""
import argparse
import binascii
import hashlib
import re
import os
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
VERSION = "0.2.17"          # of the emulator: shown in the panel and in problem reports; tools/make_bundle.py names it too
RENODE = os.environ.get("RENODE", os.path.join(ROOT, "tools-bin", "renode_1.17.1-portable",
                                                 "renode.exe" if os.name == "nt" else "renode"))
if not os.path.isfile(RENODE):
    RENODE = shutil.which("renode") or RENODE
# --boot: the stock bootloader (not included; dump it from your radio). Default place: work/bootloader.bin.
BOOTLOADER = os.environ.get("RT950_BOOTLOADER", os.path.join(ROOT, "work", "bootloader.bin"))
APP_BASE = 0x08003000
ICONS_BASE = 0x08080000      # 24 tiles of 58 x 58 RGB565 (tools/make_menu_tiles.py draws a set)
MODELS_CS = ["At32GpioPort.cs", "Rt950Lcd.cs", "Rt950Board.cs", "Rt950Keypad.cs", "Rt950Gps.cs", "Rt950Bt.cs", "W25qFlash.cs", "BkAudio.cs", "Bk4829.cs", "Si4732.cs", "Dwt.cs", "At32Adc.cs", "At32Crm.cs", "At32Timer.cs", "At32Flash.cs", "At32Dac.cs", "At32Dma.cs", "Rt950Idle.cs", "At32Wdt.cs", "Rt950Bus.cs", "At32Spi.cs"]
# AT32F403AVGT7 identity: IDCODE (RM 27.4.1), flash 1024 KB, a made-up UID, option bytes
SYSINFO = ["sysbus WriteDoubleWord 0xE0042000 0x70050344",
           "sysbus WriteWord 0x1FFFF7E0 0x0400",
           "sysbus WriteDoubleWord 0x1FFFF7E8 0x52543935", "sysbus WriteDoubleWord 0x1FFFF7EC 0x30454D55",
           "sysbus WriteDoubleWord 0x1FFFF7F0 0x00000001",
           # user system data as on a real radio (PocketFox agent-docs/ram-224k.md): FAP FF/FF (read protection on,
           # factory), every other byte FF/00 (EOPB0 = 96 KB SRAM)
           "sysbus WriteWord 0x1FFFF800 0xFFFF"] + ["sysbus WriteWord 0x%08X 0x00FF" % a for a in range(0x1FFFF802, 0x1FFFF830, 2)]
UARTS = ["usart1", "usart2", "usart3", "usart4", "usart5"]


_ports_given = 0


def own_port():
    """A free TCP port, never the same twice and rarely another process's: a port from the system is only free until
    somebody else asks, and two emulators on one port end each other."""
    global _ports_given
    for _ in range(400):
        port = 20000 + (os.getpid() // 4 * 7 + _ports_given * 101) % 20000
        _ports_given += 1
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                pass
    raise RuntimeError("no free port")


def fwd(p):
    return os.path.abspath(p).replace("\\", "/")


def at(p):
    """A path as an argument in Renode's monitor: @path with its spaces escaped"""
    return "@" + fwd(p).replace(" ", "\\ ")


def at_root(line):
    """The same for a ready monitor line that names a file inside this folder"""
    return line.replace("@" + fwd(ROOT), at(ROOT))


# Fast paths: firmware functions whose work a few words of our own code hand to the models at once, found by their code bytes
# so they work for any build. Same results, far fewer MMIO exits (idea credit: theint3rn's D890UV-EMU).
#   Ferrite <bus::Flash as Spi>::read(buf, len): len x spi2_xfer(0) -> W25qFlash.BulkRead
FERRITE_FLASH_READ = bytes.fromhex("b0b502af0c46054634b10020")   # push {r4,r5,r7,lr}; add r7; mov r4,r1; mov r5,r0; cbz; movs r0,#0
HIRAM_LCD_LOOP = bytes.fromhex("022b80f0458052004ff47f4c0124002a00f09380")   # Hiram/RAD950 16-bit LE pixel copy loop



# Loops a firmware spins in when it has nothing to do (offset of the loop's top from the pattern's start). Rt950Idle.cs
# sleeps there, but only when a whole turn changed nothing.
IDLE_LOOPS = [
    ("stock main loop", re.compile(rb"\x1c\xb5.\x4c\x00\x20\x60\x70\xe0\x70\x20\x70\x20\x75.{34}.\x4d", re.S), 0x32),
    # prvIdleTask: bl; ldr r3,[r6]; cmp r3,#1; bls; str.w r5,[r4,#0xd04]; dsb; isb
    ("FreeRTOS idle task", re.compile(rb"....\x33\x68\x01\x2b\xfa\xd9\xc4\xf8\x04\x5d\xbf\xf3\x4f\x8f\xbf\xf3\x6f\x8f", re.S), 0),
]


def branch(at, to):
    """B.W (T4) at `at` to `to`, as the little-endian word that goes into memory"""
    o = to - at - 4
    sign = o >> 24 & 1
    return (0xF000 | sign << 10 | o >> 12 & 0x3FF
            | (0x9000 | (1 ^ (o >> 23 & 1) ^ sign) << 13 | (1 ^ (o >> 22 & 1) ^ sign) << 11 | o >> 1 & 0x7FF) << 16)


def bl_target(data, i):
    """Offset in the image that the BL at offset i leads to"""
    hi, lo = int.from_bytes(data[i:i + 2], "little"), int.from_bytes(data[i + 2:i + 4], "little")
    s = hi >> 10 & 1
    o = (s << 24 | (1 ^ (lo >> 13 & 1) ^ s) << 23 | (1 ^ (lo >> 11 & 1) ^ s) << 22 | (hi & 0x3FF) << 12 | (lo & 0x7FF) << 1)
    return i + 4 + o - (s << 25)


def main_loop(data):
    """Offset of a call in a super-loop: a row of 15 or more calls, one straight after another (CEC Dock has 17). A wrong
    guess costs nothing: Rt950Idle.cs sleeps only when the way from the call back to the same call changed nothing."""
    best = (0, 0)
    for m in re.finditer(rb"(?=(?:[\x00-\xff][\xf0-\xf7][\x00-\xff][\xd0-\xdf\xf0-\xff]){15})", data):
        i, n = m.start(), 0
        if i & 1:
            continue
        while (i + 4 * n + 4 <= len(data) and data[i + 4 * n + 1] & 0xF8 == 0xF0 and data[i + 4 * n + 3] & 0xD0 == 0xD0
               and 0 <= bl_target(data, i + 4 * n) < len(data)):
            n += 1
        best = max(best, (n, -i))
    return -best[1] if best[0] >= 15 else None


def fast_paths(image):
    data = open(image, "rb").read()
    out = []
    for name, pat, off in IDLE_LOOPS:
        ms = list(pat.finditer(data))
        if len(ms) == 1:
            addr = APP_BASE + ms[0].start() + off
            out.append("idle Watch 0x%08X" % addr)
            print("fast path: %s at 0x%08X" % (name, addr))
    if not out:
        i = main_loop(data)
        if i is not None:
            out.append("idle Watch 0x%08X" % (APP_BASE + i))
            print("fast path: main loop at 0x%08X" % (APP_BASE + i))

    def divert(at, stub, words, name):
        """Lead the code at `at` into a stub: its words go to `stub`, a B.W over the code's first instruction(s)"""
        out.extend("sysbus WriteDoubleWord 0x%08X 0x%08X" % (stub + 4 * i, w) for i, w in enumerate(words))
        out.append("sysbus WriteDoubleWord 0x%08X 0x%08X" % (at, branch(at, stub)))
        print("fast path: %s at 0x%08X" % (name, at))

    # PocketFox lcd_write8(byte): WR low, 8 data pins, WR high, each read back, plus nops -> one write to the LCD model
    ms = list(re.finditer(rb".\x4b\x01\x22\x5a\x61\xd9\x68\xc1\x43\x00\x02\x40\xea\x01\x60\x18\x61\xd9\x68\x00\xbf", data, re.S))
    if len(ms) == 1:                                  # ldr r3, =port; str r0, [r3]; bx lr
        divert(APP_BASE + ms[0].start(), 0x08F00800, (0x60184B01, 0xBF004770, 0x5FFF0204), "PocketFox LCD byte")
    # examples/hello-rt950 and what grows out of it: lcd_bus_write(byte) as GCC makes it, three stores
    ms = list(re.finditer(rb".\x4b\x4f\xf6\x01\x72\xc3\xf8\x14\x24\x00\x02\x01\x22\xc3\xf8\x10\x04\xc3\xf8\x10\x24\x70\x47", data, re.S))
    if len(ms) == 1:                                  # ldr r3, =port; str r0, [r3]; bx lr
        divert(APP_BASE + ms[0].start(), 0x08F00980, (0x60184B01, 0xBF004770, 0x5FFF0204), "hello-rt950 LCD byte")
    # CEC Dock: r1 pixels of one colour (r4 = high byte, r0 = low byte, both << 8), each strobe followed by a counted wait
    ms = list(re.finditer(rb"\x11\xb9\xf0\xbc.{4}\xdc\x60\xda\x68\x2a\x68\x01\x3a\xfd\xd1\x1e\x61", data, re.S))
    if len(ms) == 1:          # r0 = r4 & 0xFF00 | r0 >> 8; to the port with r1; pop {r4-r7}; on to what follows the loop
        at = APP_BASE + ms[0].start()
        divert(at, 0x08F009A0, (0xF4040A00, 0x4320447F, 0x60584B02, 0xBCF06019, 0xF004F8DF, 0x5FFF020C, at + 4 | 1), "CEC Dock LCD fill")
    # and its picture output: r1 pixels from r0, two strobes each; the loop's test is at its top
    ms = list(re.finditer(rb"\xa1\x42\x02\xd1\xf0\xbc.{4}\x30\xf8\x14\x20\x22\xf0\xff\x05\x45\xf0\xfc\x05\xdd\x60", data, re.S))
    if len(ms) == 1:          # ldr r3, =port; str r0, [r3]; lsls r1, #1; str r1, [r3, #8]; on to the pop after the test
        at = APP_BASE + ms[0].start()
        divert(at, 0x08F00A20, (0x60184B02, 0x60990049, 0xF004F8DF, 0x5FFF0210, at + 4 | 1), "CEC Dock LCD pixels")
    # its flash reading: r4 = where to, sl = where that ends, r7 = how many; a byte at a time with two status polls each
    ms = list(re.finditer(rb"\xa5\x20.{4}\x04\xf8\x01\x0b\x54\x45\xf8\xd1", data, re.S))
    if len(ms) == 1:          # ldr r0, =port; str r4, [r0]; str r7, [r0, #4]; mov r4, sl; ldr pc, =end
        divert(APP_BASE + ms[0].start(), 0x08F00A40, (0x60044803, 0x46546047, 0xF000F8DF, APP_BASE + ms[0].end() | 1, 0x5FFF0300),
               "CEC Dock flash read")
    # delay(ms) that spins on the SysTick counter (it has made sure SysTick runs): sleep between the ticks instead
    ms = list(re.finditer(rb"\x0b\x68\x1b\x1a\x93\x42\xfb\xd3\x08\xbd", data))
    if len(ms) == 1:          # again: r3 = [r1] - r0; if r3 >= r2 return; wfi; b again
        divert(APP_BASE + ms[0].start(), 0x08F009C0, (0x1A1B680B, 0xD2014293, 0xE7F9BF30, 0xBF00BD08), "delay in milliseconds")
    # NicAI950: the same function as an unoptimised build makes it, with two calls that only wait
    ms = list(re.finditer(rb"\x80\xb5\x82\xb0\x8d\xf8\x07\x00\x41\xf2\x0c\x41\xc4\xf2\x01\x01\x08\x68\x20\xf4\x7f\x40\x9d\xf8\x07\x20"
                          rb"\x40\xea\x02\x20\x08\x60\x41\xf2\x14\x41\xc4\xf2\x01\x01\x01\x20\x00\x90\x08\x60.{4}\x00\x98\x41\xf2\x10\x41"
                          rb"\xc4\xf2\x01\x01\x08\x60.{4}\x02\xb0\x80\xbd", data, re.S))
    if len(ms) == 1:                                  # ldr r1, =port; str r0, [r1]; bx lr
        divert(APP_BASE + ms[0].start(), 0x08F008A0, (0x60084901, 0xBF004770, 0x5FFF0204), "NicAI950 LCD byte")
    ms = list(re.finditer(rb"\x80\xb5\x82\xb0\xad\xf8\x06\x00\x9d\xf8\x07\x00.{4}\x9d\xf8\x06\x00.{4}\x02\xb0\x80\xbd", data, re.S))
    if len(ms) == 1:                                  # its pixel(colour): two bytes at once
        divert(APP_BASE + ms[0].start(), 0x08F009E0, (0x2101B280, 0x60584B01, 0x47706019, 0x5FFF020C), "NicAI950 LCD pixel")
    ms = list(re.finditer(rb"\x00\x98\x48\xb1\xff\xe7\xbd\xf8\x06\x00.{4}\xff\xe7\x00\x98\x01\x38\x00\x90\xf3\xe7", data, re.S))
    if len(ms) == 1:                                  # its rectangle: [sp, #6] = colour, [sp] = how many
        divert(APP_BASE + ms[0].start(), 0x08F00A00, (0x0006F8BD, 0x4B029900, 0x60196058, 0xF004F8DF, 0x5FFF020C, APP_BASE + ms[0].end() | 1), "NicAI950 LCD fill")
    # Stock (V0.27, V0.29, RadMod): the same for its three byte movers.
    # 1. block of data bytes, r5 = buffer, r6 = length, r4 = index: the loop's body from its top to after its end
    ms = list(re.finditer(rb"\x01\x21\x38\x46.{4}(?:\x00\xbf){5}\x29\x5d\x40\x46\x61\xf3\x1f\x20\x01\x46\x38\x46.{48}"
                          rb"\x02\x21\x38\x46", data, re.S))
    if len(ms) == 1:                                  # ldr r0, =port; str r5, [r0]; str r6, [r0, #4]; mov r4, r6; ldr pc, =end
        top, end = APP_BASE + ms[0].start(), APP_BASE + ms[0].end() - 4
        divert(top, 0x08F00820, (0x60054803, 0x46346046, 0xF000F8DF, end | 1, 0x5FFF0210), "stock LCD block")
    # 2. one data byte (the command byte's function is its twin: there D/C is pulled low, by the same helper as CS)
    twins = [m.start() for m in re.finditer(rb"\x70\xb5\x04\x46\x15\x4d\x02\x21\x28\x46(.{4})\x08\x21\x28\x46(.{4})\x01\x21\x28\x46", data, re.S)
             if bl_target(data, m.start(2)) == bl_target(data, m.start(1)) + 4]
    if len(twins) == 1:                               # ldr r1, =port; str r0, [r1]; bx lr
        divert(APP_BASE + twins[0], 0x08F00840, (0x60084901, 0xBF004770, 0x5FFF0208), "stock LCD byte")
    # 3. exchange of a byte with the SPI flash: no status polls (the model answers at once)
    ms = list(re.finditer(rb"\x2d\xe9\xf0\x41\x00\x24\x14\x4f\x01\x46\x38\x46.{4}\x40\xf6\xb8\x35\x06\xe0", data, re.S))
    if len(ms) == 1:                                  # ldr r1, =SPI2; strh r0, [r1, #12]; ldrh r0, [r1, #12]; uxtb; bx lr
        divert(APP_BASE + ms[0].start(), 0x08F00860, (0x81884902, 0xB2C08988, 0xBF004770, 0x40003800), "stock SPI byte")
    # Ferrite 0.9.14 and its relatives: 16-bit pixels from r1, r2 bytes of them; the loop's test sits 6 bytes before its body
    # (0.9.18 and older set the two constants before the loop, later builds inside it)
    ms = [m for m in re.finditer(rb"\x00\x2a.{4}((?:\x01\x23\x4f\xf4\x7f.)?(?:\x83\x60\x02\x3a|\x02\x3a\x83\x60).\x68\x31\xf8\x02.)",
                                 data, re.S)]
    if len(ms) == 1:         # ldr r4, =port; str r1, [r4]; str r2, [r4, #8]; add r1, r2; movs r2, #0; ldr pc, =test
        divert(APP_BASE + ms[0].start(1), 0x08F00880, (0x60214C04, 0x441160A2, 0xBF002200, 0xF000F8DF,
                                                       APP_BASE + ms[0].start() | 1, 0x5FFF0210), "Ferrite LCD pixels")
    i = data.find(FERRITE_FLASH_READ)
    if i >= 0 and data[i + 16:i + 20] == bytes.fromhex("05f8010b"):   # strb r0, [r5], #1 after the bl
        # push {r2}; ldr r2, =port; str r0, [r2]; str r1, [r2, #4]; pop {r2}; bx lr
        divert(APP_BASE + i, 0x08F008C0, (0x4A02B404, 0x60516010, 0x4770BC04, 0x5FFF0300), "Ferrite flash read")
    # Stock's block read from the flash: r5 = where to, r6 = how many, a byte at a time; replaced up to the loop's end
    ms = list(re.finditer(rb"\x00\x24\x05\xe0.{4}\x05\xf8\x01\x0b\x64\x1c\xa4\xb2\xb4\x42\xf7\xd3", data, re.S))
    if len(ms) == 1:                                  # ldr r0, =port; str r5, [r0]; str r6, [r0, #4]; ldr pc, =end
        divert(APP_BASE + ms[0].start(), 0x08F008E0, (0x60054802, 0xF8DF6046, 0xBF00F008, 0x5FFF0300, APP_BASE + ms[0].end() | 1),
               "stock flash read")
    # Ferrite <bus::Lcd as st7789::Bus8080>::data(ptr, len) and ::repeat(colour, count): every byte is 3 GPIO writes
    # plus nop padding; the stub strobes the whole call into the LCD model and keeps LCD_BYTES counting.
    #   push {r4-r6,lr} | push {r4-r7,lr}; add r7,sp,#12; str r11,[sp,#-4]!
    #   ldr r2,=X (16- or 32-bit); movs r4,#2; ldr r5,=..; ldr r3,[r2,#N]
    #   data: add r3,r1 | repeat: add.w r3,r3,r1,lsl#1;  then str r3,[r2,#N]   (X+N = LCD_BYTES)
    # Older builds (Hiram, 0.9.14) count only in repeat, so only repeat is found there.
    head = rb"(\x70\xb5|\xf0\xb5\x03\xaf\x4d\xf8\x04\xbd)(.\x4a|\xdf\xf8..)\x02\x24.\x4d(.[\x68-\x6f])"
    pats = [("data", re.compile(head + rb"\x0b\x44", re.S)), ("repeat", re.compile(head + rb"\x03\xeb\x41\x03", re.S))]
    for name, pat in pats:
        ms = [m for m in pat.finditer(data) if m.group(3)[0] & 0x3F == 0x13]   # ldr r3,[r2,#imm5*4]
        if len(ms) != 1:
            continue
        m = ms[0]
        addr = APP_BASE + m.start()
        ldr = APP_BASE + m.start(2)
        g = m.group(2)
        imm = (int.from_bytes(g[2:4], "little") & 0xFFF) if len(g) == 4 else g[0] * 4
        lit = ((ldr + 4) & ~3) + imm
        off = ((m.group(3)[1] & 7) << 2 | m.group(3)[0] >> 6) * 4
        counter = int.from_bytes(data[lit - APP_BASE:lit - APP_BASE + 4], "little") + off
        # push {r2, r3}; the call's two numbers go to the port; LCD_BYTES grows; pop {r2, r3}; bx lr
        if name == "data":
            stub, words = 0x08F00900, (0x4A04B40C, 0x60516010, 0x68134A03, 0x6013440B, 0x4770BC0C, 0x5FFF0210, counter)
        else:
            stub, words = 0x08F00930, (0x4A05B40C, 0x60116050, 0x68134A04, 0x0341EB03, 0xBC0C6013, 0xBF004770, 0x5FFF020C, counter)
        divert(addr, stub, words, "Ferrite LCD " + name)
    # Hiram / RAD950 pixel strobe loop: r1 = pixel ptr, r2 = count (uint16_t LE); jumps over both branches to addr + 0x13A.
    j = data.find(HIRAM_LCD_LOOP)
    if j >= 0:
        addr = APP_BASE + j
        # push {r2, r3}; ldr r3, =port; str r1, [r3]; lsls r2, r2, #1; str r2, [r3, #8]; pop {r2, r3}; ldr pc, =done
        divert(addr, 0x08F00960, (0x4B03B40C, 0x00526019, 0xBC0C609A, 0xF004F8DF, 0x5FFF0210, addr + 0x13A | 1), "Hiram/RAD950 LCD pixels")
    return out


# .NET settings: Renode starts about 2 s sooner and boots a firmware 20% faster (tools/metrics.py)
ENV = dict(os.environ, DOTNET_gcServer="0", DOTNET_gcConcurrent="0", DOTNET_TieredPGO="0", DOTNET_TC_CallCountingDelayMs="0")


REFUSED = b"There was an error executing command"


def own_temp():
    """The environment for one Renode, with a temporary folder of its own. Renode looks through the shared one for
    folders dead runs have left (renode-PID) and ends at once, "access denied", when such a number belongs to a
    system process by now."""
    import shutil
    import tempfile
    import time
    base = os.path.join(tempfile.gettempdir(), "rt950-emu")
    os.makedirs(base, exist_ok=True)
    for old in os.listdir(base):
        d = os.path.join(base, old)
        try:
            if time.time() - os.path.getmtime(d) > 7 * 86400:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass
    d = tempfile.mkdtemp(prefix="run-", dir=base)
    return dict(ENV, TMP=d, TEMP=d, TMPDIR=d)


def long_session():
    """For a radio that stays on (web panel, MCP): 0.7 s more to start, then up to 30% faster."""
    ENV["DOTNET_TieredPGO"] = "1"


def renode_config(out):
    """Each Renode its own config and command history (history-path): parallel runs and the web panel's Renode
    fought over the shared %APPDATA%/renode/history file and one of them died.
    compiler-cache-enabled stays False: Renode 1.17.1 on Windows fails to reload its cached dynamic assembly GUID."""
    cfg = os.path.join(out, "renode.config")
    open(cfg, "w", encoding="utf-8").write("[general]\nterminal = Termsharp\ncompiler-cache-enabled = False\nhistory-path = %s\n"
                         "[monitor]\nnumber-format = Hexadecimal\n" % os.path.join(out, "history"))
    return ["--config", fwd(cfg)]


def combine_models(out):
    """Concatenate all C# models into one AllModels.cs so Renode invokes Roslyn once instead of 16 times."""
    usings = set()
    bodies = []
    for m in MODELS_CS:
        with open(os.path.join(HERE, "models", m), encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s.startswith("using ") and s.endswith(";"):
                    usings.add(s)
                else:
                    bodies.append(line)
        bodies.append("\n")
    dst = os.path.join(out, "AllModels.cs")
    with open(dst, "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(usings)) + "\n\n" + "".join(bodies))
    return dst


LOADER = """# Written by emu/run.py. Compiles the models once; later starts load the finished file (about 2.5 s less).
import os
import clr
import System
clr.AddReference("Infrastructure")
from Antmicro.Renode.Utilities import AdHocCompiler, TypeManager

source, ready = u"%s", u"%s"


def load(path):
    try:
        return System.IO.File.Exists(path) and TypeManager.Instance.ScanFile(path, False)
    except Exception:
        return False


if not load(ready):
    made = AdHocCompiler().Compile(System.Array[System.String]([source]))
    if not TypeManager.Instance.ScanFile(made, False):
        raise Exception("the models did not load")
    try:                                    # under a name of its own first: runs may start side by side
        part = ready + System.Guid.NewGuid().ToString()
        System.IO.File.Copy(made, part)
        System.IO.File.Move(part, ready)
    except Exception:
        pass
"""


def model_loader(out):
    """A small Renode script that brings in the models, compiled at most once per version of them and of Renode."""
    source = combine_models(out)
    h = hashlib.sha256(open(source, "rb").read())
    try:
        st = os.stat(RENODE)
        h.update(("%s %d %d" % (os.path.abspath(RENODE), st.st_size, st.st_mtime)).encode())
    except OSError:
        h.update(RENODE.encode())
    cache = os.path.join(HERE, "out", "models")
    os.makedirs(cache, exist_ok=True)
    ready = os.path.join(cache, h.hexdigest()[:16] + ".dll")
    for fn in os.listdir(cache):                                    # those of older versions
        p = os.path.join(cache, fn)
        try:
            if p != ready and time.time() - os.path.getmtime(p) > 7 * 86400:
                os.remove(p)
        except OSError:
            pass
    dst = os.path.join(out, "models.py")
    with open(dst, "w", encoding="ascii") as f:
        f.write(LOADER % tuple(fwd(p).encode("unicode_escape").decode() for p in (source, ready)))
    return dst


def make_platform(out, flash_profile="w25q128"):
    src = open(os.path.join(HERE, "rt950.repl"), encoding="utf-8").read()
    src = src.replace('"MODELS/', '"%s/' % fwd(os.path.join(HERE, "models")))
    if flash_profile == "zbit4m":
        src = src.replace(
            "spiFlashMem: Memory.MappedMemory @ sysbus 0x70000000\n    size: 0x1000000",
            "spiFlashMem: Memory.MappedMemory @ sysbus 0x70000000\n    size: 0x400000",
            1,
        )
        src = src.replace("manufacturerId: 0xEF", "manufacturerId: 0x5E", 1)
        src = src.replace("capacityCode: 0x18", "capacityCode: 0x16", 1)
    dst = os.path.join(out, "platform.repl")
    open(dst, "w", encoding="utf-8").write(src)
    return dst


def ppm_to_png(ppm, png, scale=2):
    """A screenshot (PPM, controller memory order) as a PNG, each pixel scale x scale."""
    try:
        from PIL import Image
    except ImportError:
        import webui                                         # its own slower writer
        with open(ppm, "rb") as f, open(png, "wb") as g:
            g.write(webui.ppm_to_png(f.read(), scale=scale))
        return
    img = Image.open(ppm)
    img.resize((img.width * scale, img.height * scale), Image.NEAREST).save(png)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", help="plain application image (tools/fwunpack.py mcu.bin)")
    ap.add_argument("--seconds", type=float, default=2.0, help="virtual seconds to run")
    ap.add_argument("--boot", action="store_true", help="start from the stock bootloader at 0x08000000")
    ap.add_argument("--name")
    ap.add_argument("--extra", action="append", default=[], help="monitor command before start")
    ap.add_argument("--spi", help="SPI flash image (default: spi.img next to the image)")
    ap.add_argument("--flash", choices=["w25q128", "zbit4m"], default="w25q128",
                    help="SPI flash chip profile: w25q128 (16 MB, EF 40 18) or zbit4m (4 MB, 5E 40 16)")
    ap.add_argument("--then", action="append", default=[],
                    help='after the main run: "SECONDS|COMMAND" (COMMAND "shot" = screenshot), e.g. "0|keypad Press \\"MENU\\" 150"')
    ap.add_argument("--serve", type=int, default=0, help="interactive: start Renode with its monitor on this TCP port")
    ap.add_argument("--uart4-port", type=int, default=0, help="expose UART4 (CPS/CHIRP/KISS/console) as a TCP socket server on this port")
    ap.add_argument("--bt-port", type=int, default=0, help="expose USART1 (Bluetooth transparent UART) as a TCP socket server on this port")
    ap.add_argument("--exact", action="store_true", help="no firmware fast paths; slower")
    ap.add_argument("--fast", action="store_true", help="scale CPU PerformanceInMips to 0.25x (3-4x faster; real timers kept)")
    ap.add_argument("--trace", action="store_true", help="log every peripheral access (big)")
    ap.add_argument("--profile", type=int, nargs="?", const=40, default=0,
                    help="sample cpu PC N times across --seconds and print a top-10 hotspot histogram (default N=40)")
    a = ap.parse_args(argv)

    name = a.name or os.path.basename(os.path.dirname(os.path.abspath(a.image)))
    out = os.path.join(HERE, "out", name)
    os.makedirs(out, exist_ok=True)
    log = fwd(os.path.join(out, "renode.log"))
    state = fwd(os.path.join(out, "state.txt"))
    for wait in (0.2, 1, 3, None):          # the last one may be closing just now
        try:
            os.remove(log)
        except FileNotFoundError:
            break
        except OSError:
            if wait:
                time.sleep(wait)
    else:                        # Renode would stop half-way through its script and run a radio without a firmware
        sys.exit("An emulator named %r is still running (it holds %s). Close it or give this one another --name." % (name, log))

    lines = ["include %s" % at(model_loader(out))]
    lines += ['mach create "rt950"',
             "machine LoadPlatformDescription %s" % at(make_platform(out, a.flash)),
             "logFile %s True" % at(log),
             "logLevel 1",
             "sysbus LogAllPeripheralsAccess %s" % ("true" if a.trace else "false"),
             'emulation SetGlobalQuantum "0.001"',  # one CPU has nobody to keep in step with; the default 0.0001 costs a third
             "emulation SetAdvanceImmediately true",   # a sleeping CPU does not wait for the wall clock
             "flashCtrl Blank",                     # erased flash reads 0xFF
             "sysbus LoadBinary %s 0x%08X" % (at(a.image), APP_BASE)]
    # stock's main-menu tiles: in the MCU's flash past the image, written at the factory, in no .BTF
    icons = os.path.join(os.path.dirname(os.path.abspath(a.image)), "icons.bin")
    if os.path.exists(icons) and APP_BASE + os.path.getsize(a.image) <= ICONS_BASE:
        lines.append("sysbus LoadBinary %s 0x%08X" % (at(icons), ICONS_BASE))
    spi = a.spi or os.path.join(os.path.dirname(os.path.abspath(a.image)), "spi.img")
    if os.path.exists(spi):
        lines.append("sysbus LoadBinary %s 0x70000000" % at(spi))
    # Stock keeps the radio's band permission at 0x00E020, written at the factory. Without it stock takes 18-64 MHz only,
    # so a flash image that has none gets the full-range one here (in memory; the file stays as it is).
    if b"About Machine" in open(a.image, "rb").read():
        have = b""
        if os.path.exists(spi):
            with open(spi, "rb") as f:
                f.seek(0xE000)
                have = f.read(0x1000)
        if not have.strip(b"\xff"):
            rec = bytes(8) + b"\x01\x56" + bytes(4)
            model = os.path.join(out, "model.bin")
            with open(model, "wb") as f:
                f.write(rec + binascii.crc_hqx(rec, 0).to_bytes(2, "little"))
            lines.append("sysbus LoadBinary %s 0x7000E020" % at(model))
    if a.boot:
        lines += ["sysbus LoadBinary %s 0x08000000" % at(BOOTLOADER),
                  "sysbus LoadBinary %s 0x00000000" % at(BOOTLOADER),
                  "cpu VectorTableOffset 0x08000000"]
    else:
        lines += ["cpu VectorTableOffset 0x%08X" % APP_BASE]
    lines += SYSINFO
    # a software reset (SYSRESETREQ: PocketFox after its RAM setup, Ferrite's restart) starts again from the vector
    # table, as the chip does; memory, flash and option bytes keep what was written
    lines += ["macro reset", '"""', "    cpu VectorTableOffset 0x%08X" % (0x08000000 if a.boot else APP_BASE), '"""']
    if not a.exact:
        lines += fast_paths(a.image) + ["fastBus Attach"]
    lines += ["sysbus.%s CreateFileBackend %s true" % (u, at(os.path.join(out, u + ".txt"))) for u in UARTS]
    if a.uart4_port:
        lines += ['emulation CreateServerSocketTerminal %d "uart4_tcp" false' % a.uart4_port,
                  "connector Connect sysbus.usart4 uart4_tcp"]
        print("TCP bridge: UART4 (CPS/console/KISS) on 127.0.0.1:%d" % a.uart4_port)
    if a.bt_port:
        lines += ['emulation CreateServerSocketTerminal %d "bt_tcp" false' % a.bt_port,
                  "connector Connect sysbus.usart1 bt_tcp"]
        print("TCP bridge: USART1 (Bluetooth) on 127.0.0.1:%d" % a.bt_port)
    lines.append('dac OutDir "%s"' % fwd(out))   # each DAC playback / tone -> out/play_<n>.wav
    if a.fast:
        lines.append("crm MipsScale 0.25")
    lines += a.extra
    if a.serve:
        # interactive: no run, no quit; the monitor listens on TCP a.serve (driven by emu/webui.py / emu/monitor.py)
        resc = os.path.join(out, "run.resc")
        open(resc, "w", encoding="utf-8").write("\n".join(map(at_root, lines)) + "\n")
        logf = open(os.path.join(out, "renode-serve.txt"), "w", encoding="utf-8")
        p = subprocess.Popen([RENODE, "--disable-gui", "--plain"] + renode_config(out) + ["-P", str(a.serve), "-e", "i %s" % at(resc)],
                             env=own_temp(), stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT)
        print("Renode pid %d, monitor on 127.0.0.1:%d, out %s" % (p.pid, a.serve, out))
        return p
    if a.profile and a.profile > 0:
        n = a.profile
        dt = a.seconds / float(n)
        for _ in range(n):
            lines.append('emulation RunFor "%g"' % dt)
            lines.append("cpu PC")
    else:
        lines += ['emulation RunFor "%s"' % a.seconds]
    shots = 0
    for t in a.then:
        secs, cmd = t.split("|", 1)
        if float(secs) > 0:
            lines.append('emulation RunFor "%s"' % secs)
        if cmd.strip() == "shot":
            shots += 1
            lines.append("lcd Screenshot %s" % at(os.path.join(out, "shot%d.ppm" % shots)))
        elif cmd.strip():
            lines.append(cmd)
    lines += [
              "cpu PC", "cpu GetRegisterUnsafe 13", "cpu IsHalted",
              "cpu ExecutedInstructions",
              "lcd Info",
              "lcd Screenshot %s" % at(os.path.join(out, "lcd.ppm")),
              "dac Status", "dac Stop",
              "quit"]
    resc = os.path.join(out, "run.resc")
    open(resc, "w", encoding="utf-8").write("\n".join(map(at_root, lines)) + "\n")
    # The console needs an input that stays open: at the end of one it spins, taking a core and about 8 MB of memory a second
    rd, wr = os.pipe()
    state = state.replace("/", os.sep)
    try:
        with open(state, "wb") as f:
            p = subprocess.Popen([RENODE, "--console", "--disable-gui", "--plain"] + renode_config(out) + ["-e", "i %s" % at(resc)],
                                 env=own_temp(), stdin=rd, stdout=f, stderr=subprocess.STDOUT)
        text, until = "", time.time() + max(600, a.seconds * 300)
        try:
            while p.poll() is None:
                time.sleep(0.05)
                with open(state, "rb") as f:                 # after a wrong command the console would wait for the next one for ever
                    f.seek(max(0, os.path.getsize(state) - 2000))
                    if REFUSED in f.read():
                        time.sleep(0.3)
                        break
                if time.time() > until:
                    raise SystemExit("the emulator did not finish in time: %s" % state)
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()
    finally:
        os.close(rd)
        os.close(wr)
    with open(state, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if a.profile and a.profile > 0:
        from collections import Counter
        pcs = [m.group(1).lower() for m in re.finditer(r"^(?:\([^)]+\)\s+)?(0x0?8[0-9a-fA-F]{6})\s*$", text, re.M)][:a.profile]
        # Drop the final cpu PC duplicate if it exceeds sample count slightly
        counts = Counter(pcs).most_common(10)
        total = sum(Counter(pcs).values()) or 1
        prof_lines = ["PC profile (%d samples across %.3fs):" % (total, a.seconds)]
        for rank, (pc, hits) in enumerate(counts, 1):
            prof_lines.append("  %2d. %s  %3d hits  (%5.1f%%)" % (rank, pc, hits, 100.0 * hits / total))
        prof_txt = "\n".join(prof_lines) + "\n"
        open(os.path.join(out, "profile.txt"), "w", encoding="utf-8").write(prof_txt)
        print(prof_txt.rstrip())
    tail = [l for l in text.splitlines() if l.strip() and not l.startswith("(")][-12:]
    print("\n".join(tail))
    for n in ["lcd"] + ["shot%d" % i for i in range(1, shots + 1)]:
        ppm = os.path.join(out, n + ".ppm")
        if os.path.exists(ppm):
            ppm_to_png(ppm, os.path.join(out, n + ".png"))
    for u in UARTS:
        f = os.path.join(out, u + ".txt")
        if os.path.exists(f) and os.path.getsize(f):
            print("%s: %r" % (u, open(f, "rb").read()[:300]))
    print("-> %s" % out)
    if REFUSED.decode() in text:                             # everything after it was skipped
        sys.exit("the emulator stopped at a wrong command: %s" % " ".join(text.split(REFUSED.decode())[1].split("(rt950)")[0].split()))


if __name__ == "__main__":
    main()
