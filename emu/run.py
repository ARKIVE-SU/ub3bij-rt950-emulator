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
import re
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RENODE = os.environ.get("RENODE", os.path.join(ROOT, "tools-bin", "renode_1.17.1-portable", "renode.exe"))
# --boot: the stock bootloader (not included; dump it from your radio). Default place: work/bootloader.bin.
BOOTLOADER = os.environ.get("RT950_BOOTLOADER", os.path.join(ROOT, "work", "bootloader.bin"))
APP_BASE = 0x08003000
ICONS_BASE = 0x08080000      # 24 tiles of 58 x 58 RGB565 (tools/make_menu_tiles.py draws a set)
MODELS_CS = ["At32GpioPort.cs", "Rt950Lcd.cs", "Rt950Board.cs", "Rt950Keypad.cs", "Rt950Gps.cs", "Rt950Bt.cs", "W25qFlash.cs", "Bk4829.cs", "Si4732.cs", "Dwt.cs", "At32Adc.cs", "At32Crm.cs", "At32Timer.cs", "At32Flash.cs", "At32Dac.cs", "At32Dma.cs"]
# AT32F403AVGT7 identity: IDCODE (RM 27.4.1), flash 1024 KB, a made-up UID, option bytes
SYSINFO = ["sysbus WriteDoubleWord 0xE0042000 0x70050344",
           "sysbus WriteWord 0x1FFFF7E0 0x0400",
           "sysbus WriteDoubleWord 0x1FFFF7E8 0x52543935", "sysbus WriteDoubleWord 0x1FFFF7EC 0x30454D55",
           "sysbus WriteDoubleWord 0x1FFFF7F0 0x00000001",
           # user system data as on a real radio (PocketFox agent-docs/ram-224k.md): FAP FF/FF (read protection on,
           # factory), every other byte FF/00 (EOPB0 = 96 KB SRAM)
           "sysbus WriteWord 0x1FFFF800 0xFFFF"] + ["sysbus WriteWord 0x%08X 0x00FF" % a for a in range(0x1FFFF802, 0x1FFFF830, 2)]
UARTS = ["usart1", "usart2", "usart3", "usart4", "usart5"]


def fwd(p):
    return os.path.abspath(p).replace("\\", "/")


# Fast paths: firmware functions replaced by a hook that does the same work in the models, found by their code bytes
# so they work for any build. Same results, far fewer MMIO exits (idea credit: theint3rn's D890UV-EMU).
#   Ferrite <bus::Flash as Spi>::read(buf, len): len x spi2_xfer(0) -> W25qFlash.BulkRead
FERRITE_FLASH_READ = bytes.fromhex("b0b502af0c46054634b10020")   # push {r4,r5,r7,lr}; add r7; mov r4,r1; mov r5,r0; cbz; movs r0,#0
HIRAM_LCD_LOOP = bytes.fromhex("022b80f0458052004ff47f4c0124002a00f09380")   # Hiram/RAD950 16-bit LE pixel copy loop
HOOK_HEAD = ("from Antmicro.Renode.Core import EmulationManager; "
             "m = list(EmulationManager.Instance.CurrentEmulation.Machines)[0]; ")


def fast_paths(image):
    data = open(image, "rb").read()
    out = []
    i = data.find(FERRITE_FLASH_READ)
    if i >= 0 and data[i + 16:i + 20] == bytes.fromhex("05f8010b"):   # strb r0, [r5], #1 after the bl
        addr = APP_BASE + i
        out.append("cpu AddHook 0x%08X \"%sm['sysbus.spi2.spiFlash'].BulkRead(self.GetRegister(0).RawValue, "
                   "int(self.GetRegister(1).RawValue)); self.PC = self.GetRegister(14)\"" % (addr, HOOK_HEAD))
        print("fast path: Ferrite flash read at 0x%08X" % addr)
    # Ferrite <bus::Lcd as st7789::Bus8080>::data(ptr, len) and ::repeat(colour, count): every byte is 3 GPIO writes
    # plus nop padding; the hook strobes the whole call into the LCD model and keeps LCD_BYTES counting.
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
        r0, r1 = "self.GetRegister(0).RawValue", "int(self.GetRegister(1).RawValue)"
        call, n = (("DataBytes(%s, %s)" % (r0, r1), r1) if name == "data"
                   else ("Repeat(int(%s), %s)" % (r0, r1), "2*" + r1))
        out.append("cpu AddHook 0x%08X \"%sm['sysbus.lcd'].%s; b = m.SystemBus; "
                   "b.WriteDoubleWord(0x%08X, (b.ReadDoubleWord(0x%08X) + %s) & 0xFFFFFFFF); self.PC = self.GetRegister(14)\""
                   % (addr, HOOK_HEAD, call, counter, counter, n))
        print("fast path: Ferrite LCD %s at 0x%08X (LCD_BYTES 0x%08X)" % (name, addr, counter))
    # Hiram / RAD950 pixel strobe loop: r1 = pixel ptr, r2 = count (uint16_t LE); jumps over both branches to addr + 0x13A.
    j = data.find(HIRAM_LCD_LOOP)
    if j >= 0:
        addr = APP_BASE + j
        done = addr + 0x13A
        out.append("cpu AddHook 0x%08X \"%sm['sysbus.lcd'].DataPixels16(self.GetRegister(1).RawValue, "
                   "int(self.GetRegister(2).RawValue)); "
                   "from Antmicro.Renode.Peripherals.CPU import RegisterValue; "
                   "self.PC = RegisterValue.Create(0x%08X, 32)\"" % (addr, HOOK_HEAD, done))
        print("fast path: Hiram/RAD950 LCD pixels at 0x%08X -> 0x%08X" % (addr, done))
    return out


def renode_config(out):
    """Each Renode its own config and command history (history-path): parallel runs and the web panel's Renode
    fought over the shared %APPDATA%/renode/history file and one of them died.
    compiler-cache-enabled stays False: Renode 1.17.1 on Windows fails to reload its cached dynamic assembly GUID."""
    cfg = os.path.join(out, "renode.config")
    open(cfg, "w").write("[general]\nterminal = Termsharp\ncompiler-cache-enabled = False\nhistory-path = %s\n"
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
    from PIL import Image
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
    ap.add_argument("--exact", action="store_true", help="no firmware fast paths (hooks); slower")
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

    lines = ["include @%s" % fwd(combine_models(out))]
    lines += ['mach create "rt950"',
             "machine LoadPlatformDescription @%s" % fwd(make_platform(out, a.flash)),
             "logFile @%s True" % log,
             "logLevel 1",
             "sysbus LogAllPeripheralsAccess %s" % ("true" if a.trace else "false"),
             "flashCtrl Blank",                     # erased flash reads 0xFF
             "sysbus LoadBinary @%s 0x%08X" % (fwd(a.image), APP_BASE)]
    # stock's main-menu tiles: in the MCU's flash past the image, written at the factory, in no .BTF
    icons = os.path.join(os.path.dirname(os.path.abspath(a.image)), "icons.bin")
    if os.path.exists(icons) and APP_BASE + os.path.getsize(a.image) <= ICONS_BASE:
        lines.append("sysbus LoadBinary @%s 0x%08X" % (fwd(icons), ICONS_BASE))
    spi = a.spi or os.path.join(os.path.dirname(os.path.abspath(a.image)), "spi.img")
    if os.path.exists(spi):
        lines.append("sysbus LoadBinary @%s 0x70000000" % fwd(spi))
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
            lines.append("sysbus LoadBinary @%s 0x7000E020" % fwd(model))
    if a.boot:
        lines += ["sysbus LoadBinary @%s 0x08000000" % fwd(BOOTLOADER),
                  "sysbus LoadBinary @%s 0x00000000" % fwd(BOOTLOADER),
                  "cpu VectorTableOffset 0x08000000"]
    else:
        lines += ["cpu VectorTableOffset 0x%08X" % APP_BASE]
    lines += SYSINFO
    # a software reset (SYSRESETREQ: PocketFox after its RAM setup, Ferrite's restart) starts again from the vector
    # table, as the chip does; memory, flash and option bytes keep what was written
    lines += ["macro reset", '"""', "    cpu VectorTableOffset 0x%08X" % (0x08000000 if a.boot else APP_BASE), '"""']
    if not a.exact:
        lines += fast_paths(a.image)
    lines += ["sysbus.%s CreateFileBackend @%s true" % (u, fwd(os.path.join(out, u + ".txt"))) for u in UARTS]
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
        open(resc, "w").write("\n".join(lines) + "\n")
        logf = open(os.path.join(out, "renode-serve.txt"), "w")
        p = subprocess.Popen([RENODE, "--disable-gui", "--plain"] + renode_config(out) + ["-P", str(a.serve), "-e", "i @%s" % fwd(resc)],
                             stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT)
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
            lines.append("lcd Screenshot @%s" % fwd(os.path.join(out, "shot%d.ppm" % shots)))
        elif cmd.strip():
            lines.append(cmd)
    lines += [
              "cpu PC", "cpu GetRegisterUnsafe 13", "cpu IsHalted",
              "cpu ExecutedInstructions",
              "lcd Info",
              "lcd Screenshot @%s" % fwd(os.path.join(out, "lcd.ppm")),
              "dac Status", "dac Stop",
              "quit"]
    resc = os.path.join(out, "run.resc")
    open(resc, "w").write("\n".join(lines) + "\n")
    if os.path.exists(log.replace("/", os.sep)):
        os.remove(log.replace("/", os.sep))
    r = subprocess.run([RENODE, "--console", "--disable-gui", "--plain"] + renode_config(out) + [fwd(resc)],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=max(600, a.seconds * 300))
    text = r.stdout + r.stderr
    open(state.replace("/", os.sep), "w", encoding="utf-8").write(text)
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


if __name__ == "__main__":
    main()
