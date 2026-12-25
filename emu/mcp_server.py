#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""MCP server: a live RT-950 Pro emulator as tools for AI agents.

    pip install mcp
    python emu/mcp_server.py            # speaks MCP over stdio

Register it with your agent, e.g. Claude Code:

    claude mcp add rt950 -- python /path/to/repo/emu/mcp_server.py

One emulator session at a time. The agent calls boot(image) once, then alternates actions (press, ptt, signal,
audio_in, uart_write) with run(seconds) and looks at screenshot(), radio(), uart_read(). Virtual time only moves in
run(), so everything is repeatable. Underneath it is the same Renode monitor the web panel uses (run.py --serve).
"""
import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import run  # noqa: E402
from webui import Monitor, ppm_to_png, MATRIX, PINS  # noqa: E402

# Loaded before the server starts to read stdin: on Windows numpy's DLLs hang when they load beside a waiting read.
for _lib in ("numpy", "PIL.Image"):
    try:
        __import__(_lib)
    except ImportError:
        pass

try:
    from mcp.server.fastmcp import FastMCP, Image
except ImportError:
    sys.exit("This needs the MCP Python SDK: pip install mcp")

mcp = FastMCP("rt950-emulator", instructions=(
    "Radtel RT-950 Pro emulator (Renode). Call boot(image) first. Virtual time advances only in run(seconds). "
    "Typical loop: action -> run(0.5..2) -> screenshot(). The radio part is behavioural (levels, squelch, "
    "transmit on/off and frequency): it verifies firmware logic, not RF performance."))


run.long_session()


class Session:
    def __init__(self):
        self.proc = None
        self.mon = None
        self.out = None
        self.vtime = 0.0
        self.shots = 0
        self.uart_pos = {}
        self.uart_buf = {}
        self.uart_sock = {}

    def attach_uarts(self):
        """Each UART also goes to a TCP terminal: the usartN.txt files are locked by Renode on Windows, and the
        socket lets us type into the port as well."""
        for n in range(1, 6):
            port = run.own_port()
            self.mon.do('emulation CreateServerSocketTerminal %d "mcp_uart%d" false' % (port, n))
            self.mon.do("connector Connect sysbus.usart%d mcp_uart%d" % (n, n))
            sock = socket.create_connection(("127.0.0.1", port), timeout=10)
            sock.settimeout(None)
            self.uart_sock[n], self.uart_buf[n] = sock, bytearray()
            threading.Thread(target=self.reader, args=(n, sock), daemon=True).start()

    def reader(self, n, sock):
        while True:
            try:
                d = sock.recv(4096)
            except OSError:
                return
            if not d:
                return
            self.uart_buf[n] += d

    def need(self):
        if self.mon is None:
            raise RuntimeError("no emulator running: call boot(image) first")
        return self.mon

    def stop(self):
        for sock in self.uart_sock.values():
            try:
                sock.close()
            except OSError:
                pass
        self.uart_sock, self.uart_buf = {}, {}
        if self.mon is not None:
            try:
                self.mon.s.send(b"quit\n")
            except OSError:
                pass
            self.mon = None
        if self.proc is not None:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None


S = Session()


def state_line():
    m = S.need()
    radio = m.do("bk0 Radio").strip().strip('"')
    pc = m.do("cpu PC").strip()
    return "virtual time %.3f s, %s, PC %s" % (S.vtime, radio, pc)


@mcp.tool()
def boot(image: str, spi: str = "", name: str = "mcp", exact: bool = False, flash: str = "w25q128") -> str:
    """Start the emulator with a firmware image: path to mcu.bin (an application linked at 0x08003000, e.g. made by
    tools/fwunpack.py from a .btf). spi: optional SPI flash image (default spi.img next to the image). flash: w25q128
    (16 MB, default) or zbit4m (4 MB, JEDEC 5E 40 16). Stops any running session. Call run_for(seconds) next."""
    S.stop()
    port = run.own_port()
    argv = [image, "--name", name, "--serve", str(port), "--flash", flash] + (["--spi", spi] if spi else []) + (["--exact"] if exact else [])
    with contextlib.redirect_stdout(sys.stderr):   # stdout carries the MCP protocol
        S.proc = run.main(argv)
    S.out = os.path.join(HERE, "out", name)
    S.mon = Monitor(port)
    S.vtime, S.shots, S.uart_pos = 0.0, 0, {}
    S.attach_uarts()
    return "booted %s; outputs in %s" % (image, S.out)


@mcp.tool()
def run_for(seconds: float) -> str:
    """Advance virtual time by this many seconds (the firmware runs). Real time is roughly 5-20x longer."""
    S.need().do('emulation RunFor "%s"' % seconds)
    S.vtime += seconds
    return state_line()


@mcp.tool()
def screenshot() -> Image:
    """The radio's display now (240x320, shown 2x), as a PNG. Also saved as shotN.png in the output folder."""
    S.shots += 1
    ppm = os.path.join(S.out, "mcp_shot.ppm").replace("\\", "/")
    S.need().do("lcd Screenshot @%s" % ppm)
    png = ppm_to_png(open(ppm, "rb").read())
    with open(os.path.join(S.out, "shot%d.png" % S.shots), "wb") as f:
        f.write(png)
    return Image(data=png, format="png")


@mcp.tool()
def press(key: str, ms: int = 150) -> str:
    """Press a front-panel key for ms milliseconds of virtual time (it is released during the next run_for).
    Keys: MENU EXIT UP DOWN LEFT RIGHT VM SLOT STAR HASH 0-9. Hold > ~1000 ms for a long press."""
    key = key.upper()
    if key not in MATRIX:
        raise ValueError("unknown key %r; keys: %s" % (key, " ".join(MATRIX)))
    S.need().do('keypad Press "%s" %d' % (key, ms))
    return "pressed %s for %d ms (run_for to let the firmware see it)" % (key, ms)


@mcp.tool()
def hold(key: str, down: bool) -> str:
    """Hold a front-panel key down (down=true) or release it (down=false). Also PTT, SIDE1, SIDE2."""
    key = key.upper()
    if key in PINS:
        S.need().do('board Set "%s" %s' % (PINS[key], "false" if down else "true"))
    elif key in MATRIX:
        S.need().do('keypad Hold "%s" %s' % (key, "true" if down else "false"))
    else:
        raise ValueError("unknown key %r" % key)
    return "%s %s" % (key, "down" if down else "up")


@mcp.tool()
def ptt(down: bool) -> str:
    """Press (true) or release (false) PTT. After run_for, radio() tells whether the firmware transmits and where."""
    return hold("PTT", down)


@mcp.tool()
def knob(steps: int = 1) -> str:
    """Turn the top EC11 rotary encoder (PB4/PB5). Positive steps = clockwise/up, negative = counter-clockwise/down."""
    steps = max(-50, min(50, int(steps)))
    if steps == 0:
        return "no movement (steps=0)"
    S.need().do("board Knob %d" % steps)
    return "queued %d rotary encoder detent(s) (run_for to let the firmware poll it)" % steps


@mcp.tool()
def radio() -> str:
    """Radio state: TX <Hz> while either BK4829 transmits, else RX; tuned frequency and heard level of each chip."""
    m = S.need()
    lines = [m.do("bk0 Radio").strip().strip('"')]
    for chip in ("bk0", "bk1"):
        hz = m.do("%s TunedHz" % chip).strip()
        hz = int(hz, 16) if hz.startswith("0x") else hz
        lines.append("%s tuned %s Hz, hears %s dBm" % (chip, hz, m.do("%s Level" % chip).strip()))
    return "\n".join(lines)


@mcp.tool()
def signal(mhz: float, dbm: float = -73.0, ctcss_hz: float = 0.0) -> str:
    """Put a carrier on the air at mhz with level dbm (-73 = S9, -121 = S1), optionally with a CTCSS tone (Hz).
    Both receivers hear it when tuned within 12.5 kHz. The firmware reacts after run_for."""
    S.need().do("bk0 SignalTone %d %s %s" % (round(mhz * 1e6), dbm, ctcss_hz))
    return S.mon.do("bk0 Air").strip()


@mcp.tool()
def signal_audio(mhz: float, wav: str, dbm: float = -73.0, ctcss_hz: float = 0.0) -> str:
    """Put a carrier with an attached 16-bit PCM WAV file on the air. The receiver automatically streams it into
    ADC1 when squelch opens (and CTCSS matches if ctcss_hz > 0 and enabled on the receiver)."""
    p = os.path.abspath(wav).replace("\\", "/")
    S.need().do('bk0 SignalAudio %d %s %s "%s"' % (round(mhz * 1e6), dbm, ctcss_hz, p))
    return S.mon.do("bk0 Air").strip()


@mcp.tool()
def rds_set(ps: str = "", rt: str = "", pi: int = 0x5254) -> str:
    """Configure SI4732 RDS Group 0A (8-char PS station name) and Group 2A (RadioText). Empty ps and rt clears RDS."""
    m = S.need()
    if not ps and not rt:
        m.do("si RdsClear")
    else:
        m.do("si RdsPi 0x%X" % (pi & 0xFFFF))
        if ps:
            m.do('si Rds "%s"' % ps.replace('"', ""))
        if rt:
            m.do('si RdsText "%s"' % rt.replace('"', ""))
    return m.do("si Status").strip().strip('"')


@mcp.tool()
def si_station(freq: int, rssi: int = 50, snr: int = 25, ps: str = "", rt: str = "") -> str:
    """Register a virtual SI4732 broadcast station (FM: 10 kHz units e.g. 10150; AM/SW: kHz e.g. 7100) for seek & RDS."""
    m = S.need()
    m.do('si Station %d %d %d "%s" "%s"' % (
        int(freq), int(rssi), int(snr), ps.replace('"', ""), rt.replace('"', "")
    ))
    return m.do("si Stations").strip().strip('"')


@mcp.tool()
def si_stations_clear() -> str:
    """Clear all virtual SI4732 broadcast stations (reverts to constant Rssi/Snr)."""
    S.need().do("si StationsClear")
    return "stations cleared"


@mcp.tool()
def si_audio_status() -> str:
    """Read SI4732 volume/mute (0x4000/0x4001), mode, signal, and SSB BFO/bandwidth (0x0100/0x0101), and the sound path."""
    return S.need().do("si AudioStatus").strip().strip('"')


@mcp.tool()
def bk_interference(enable: bool = True, chip: str = "bk0") -> str:
    """Enable/disable opt-in BK4829 co-channel capture-effect interference and report REG_43 RX bandwidth."""
    if chip not in ("bk0", "bk1"):
        raise ValueError("chip must be bk0 or bk1")
    m = S.need()
    m.do("%s Interference %s" % (chip, "true" if enable else "false"))
    return "%s interference=%s, %s" % (chip, enable, m.do("%s RxBandwidth" % chip).strip().strip('"'))


@mcp.tool()
def spi_dump(filename: str = "spi_dump.img") -> str:
    """Dump the live SPI flash contents into the emulator output directory and report write/erase counters."""
    m = S.need()
    safe_name = os.path.basename(filename)
    if not safe_name:
        raise ValueError("invalid filename")
    out_path = os.path.join(S.out, safe_name)
    dumped = m.do('spi2.spiFlash Dump "%s"' % out_path.replace("\\", "/")).strip().strip('"')
    summary = m.do("spi2.spiFlash Summary").strip().strip('"')
    return "%s\n%s" % (dumped, summary)


@mcp.tool()
def spi_trace_reads(enable: bool = True, min_addr: int = 0, max_addr: int = -1) -> str:
    """Enable/disable W25qFlash read-range tracing (0x03/0x0B) into renode.log, optionally bounded to [min_addr, max_addr]."""
    m = S.need()
    m.do("spi2.spiFlash TraceReads %s" % ("true" if enable else "false"))
    m.do("spi2.spiFlash TraceMin %d" % int(min_addr))
    m.do("spi2.spiFlash TraceMax %d" % int(max_addr))
    return "spi_trace_reads=%s range=[0x%X, %s]" % (
        enable, int(min_addr), ("0x%X" % int(max_addr)) if int(max_addr) >= 0 else "end"
    )


@mcp.tool()
def crash_report(elf: str = "") -> str:
    """Inspect Cortex-M4 SCB fault registers (ICSR/CFSR/HFSR/MMFAR/BFAR), unwind stacked frame, and optionally symbolize with an ELF."""
    tools_dir = os.path.join(ROOT, "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import crash_report as _cr  # noqa: E402
    return json.dumps(_cr.inspect_monitor(S.need(), elf=elf), indent=2)


@mcp.tool()
def lcd_watch(x0: int = 0, y0: int = 0, x1: int = 239, y1: int = 319, enable: bool = True, elf: str = "", top: int = 15) -> str:
    """Start or stop tracing which firmware PC/LR drew pixels in an LCD rectangle. When enable=False, stops tracing and returns aggregated JSON (+ symbols if elf is given)."""
    m = S.need()
    path = os.path.join(S.out, "mcp_watch.txt")
    if enable:
        if os.path.exists(path):
            os.remove(path)
        m.do('lcd WatchRect %d %d %d %d @%s' % (int(x0), int(y0), int(x1), int(y1), path.replace("\\", "/")))
        return "lcd_watch enabled for (%d,%d)..(%d,%d) -> %s" % (int(x0), int(y0), int(x1), int(y1), path)
    m.do("lcd WatchStop")
    tools_dir = os.path.join(ROOT, "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import who_drew as _wd  # noqa: E402
    return json.dumps(_wd.analyze_watch_file(path, elf=elf, top=top), indent=2)


@mcp.tool()
def clear_air() -> str:
    """Remove every carrier from the air."""
    S.need().do("bk0 Clear")
    return "air is empty"


@mcp.tool()
def audio_in(wav: str, loop: bool = False) -> str:
    """Play a 16-bit PCM WAV (any rate) into the receiver's audio input (ADC1 ch 2/3): FT8, tones, APRS. It is
    consumed as the firmware samples it during run_for."""
    S.need().do('adc1 Stream @%s %s' % (os.path.abspath(wav).replace("\\", "/"), "true" if loop else "false"))
    return S.mon.do("adc1 StreamStatus").strip()


@mcp.tool()
def audio_stop() -> str:
    """Stop the receive audio stream."""
    S.need().do("adc1 StreamStop")
    return "stopped"


@mcp.tool()
def adc_tone(hz1: float, hz2: float = 0.0, amp: float = 0.6) -> str:
    """Synthesize a live single or dual sine wave into ADC1 (receive audio) without needing a WAV file."""
    m = S.need()
    if hz2 > 0:
        m.do("adc1 Tone2 %s %s %s" % (hz1, hz2, amp))
    else:
        m.do("adc1 Tone %s %s" % (hz1, amp))
    return m.do("adc1 StreamStatus").strip().strip('"')


@mcp.tool()
def adc_tone_stop() -> str:
    """Stop the live ADC1 tone synthesizer."""
    S.need().do("adc1 ToneStop")
    return "tone stopped"


@mcp.tool()
def accessory(plugged: bool) -> str:
    """Plug (true) or unplug (false) the external speaker-mic on PC15 (ACC_DET, active-low)."""
    m = S.need()
    m.do("board Accessory %s" % ("true" if plugged else "false"))
    return m.do("board AudioRoute").strip().strip('"')


@mcp.tool()
def audio_route() -> str:
    """Read accessory detect and audio routing pins: ACC_DET(PC15), PE1, PB8, PC12."""
    return S.need().do("board AudioRoute").strip().strip('"')


@mcp.tool()
def indicators() -> str:
    """Read front-panel LEDs and PWM backlight duty: RED(PC13), GREEN(PC14), BL%(TMR8/PC6), KEYBL%(TMR2/PB3)."""
    return S.need().do("board Indicators").strip().strip('"')


@mcp.tool()
def audio_out() -> str:
    """List the transmit-audio / beep recordings (play_<n>.wav, 48 kHz) the firmware produced so far."""
    S.need()
    files = sorted(f for f in os.listdir(S.out) if f.startswith("play_") and f.endswith(".wav"))
    return "\n".join(os.path.join(S.out, f) for f in files) or "none yet"


@mcp.tool()
def uart_read(port: int = 4, only_new: bool = True) -> str:
    """Text the firmware wrote to UART port 1..5 (4 = programming cable / PocketFox console). only_new: just what
    arrived since the last uart_read of this port."""
    S.need()
    time.sleep(0.1)   # let the reader thread catch up with what the last run_for produced
    data = bytes(S.uart_buf.get(port, b""))
    start = S.uart_pos.get(port, 0) if only_new else 0
    S.uart_pos[port] = len(data)
    return data[start:].decode("utf-8", errors="replace")


@mcp.tool()
def uart_write(text: str, port: int = 4, newline: bool = True) -> str:
    """Type text into UART port 1..5 (e.g. PocketFox console commands on port 4). Delivered during run_for."""
    m = S.need()
    for c in text + ("\r" if newline else ""):
        m.do("sysbus.usart%d WriteChar %d" % (port, ord(c)))
    return "sent %d bytes to usart%d" % (len(text) + newline, port)


@mcp.tool()
def registers(chip: str, regs: list[int]) -> str:
    """Read registers of a modelled chip: chip = bk0 / bk1 (BK4829, 7-bit register numbers, e.g. [0x30, 0x38,
    0x39, 0x67])."""
    m = S.need()
    if chip not in ("bk0", "bk1"):
        raise ValueError("chip must be bk0 or bk1")
    return "\n".join("%s REG_%02X = %s" % (chip, r, m.do("%s Peek 0x%X" % (chip, r)).strip()) for r in regs)


@mcp.tool()
def battery(mv: int) -> str:
    """Set the battery voltage the firmware measures, in millivolts (e.g. 7400)."""
    S.need().do("adc1 BatteryMv %d" % mv)
    return "battery %d mV" % mv


@mcp.tool()
def battery_dynamic(
    enable: bool = True,
    base_mv: int = 7800,
    sag_mv: int = 600,
    drain_mv_per_sec: float = 0.0,
    charge: bool = False,
    charge_mv_per_sec: float = 0.0,
    max_mv: int = 8400,
) -> str:
    """Configure dynamic battery voltage sag under TX, gradual drain, and optional charging on ADC1."""
    m = S.need()
    m.do("adc1 BatteryMv %d" % int(base_mv))
    m.do("adc1 BatterySagMv %d" % int(sag_mv))
    m.do("adc1 BatteryDrainMvPerSec %s" % float(drain_mv_per_sec))
    m.do("adc1 BatteryCharge %s" % ("true" if charge else "false"))
    m.do("adc1 ChargeRateMvPerSec %s" % float(charge_mv_per_sec))
    m.do("adc1 BatteryMaxMv %s" % float(max_mv))
    m.do("adc1 BatteryAuto %s" % ("true" if enable else "false"))
    return m.do("adc1 BatteryStatus").strip().strip('"')


@mcp.tool()
def adc_temp(celsius: float) -> str:
    """Set the AT32F403A internal ADC1 ch16 temperature sensor value (degrees Celsius, -40..125)."""
    m = S.need()
    m.do("adc1 TempC %s" % float(celsius))
    return m.do("adc1 TempStatus").strip().strip('"')


@mcp.tool()
def tx_power() -> str:
    """Read estimated PA transmit power tier, REG_36 PA bias/gains, and DAC2 drive level."""
    m = S.need()
    rp = m.do("bk0 RadioPower").strip().strip('"')
    p0 = m.do("bk0 TxPower").strip().strip('"')
    p1 = m.do("bk1 TxPower").strip().strip('"')
    d2 = m.do("dac Dor2").strip()
    return "%s | bk0: %s | bk1: %s | dac2: %s" % (rp, p0, p1, d2)


@mcp.tool()
def speaker_state() -> str:
    """Read virtual speaker state (PE1 amp, PC15 ACC_DET, squelch, RSSI, BK4829 TONE1/2, AF sel, vol) and audio route."""
    m = S.need()
    sp = m.do("bk0 SpeakerState").strip().strip('"')
    ar = m.do("board AudioRoute").strip().strip('"')
    return "%s | %s" % (sp, ar)


@mcp.tool()
def power_enforce(enable: bool = True) -> str:
    """Enable/disable realistic PA11 power-latch enforcement (halts CPU if PE0=1 and PA11=0 for 20 ms)."""
    m = S.need()
    m.do("board PowerEnforce %s" % ("true" if enable else "false"))
    return m.do("board Power").strip().strip('"')


@mcp.tool()
def power_switch(on: bool) -> str:
    """Set the PE0 power switch state (on=true pulls PE0 low; on=false releases PE0 high)."""
    m = S.need()
    m.do("board PowerSwitch %s" % ("true" if on else "false"))
    return m.do("board Power").strip().strip('"')


@mcp.tool()
def gps_fix(lat: float, lon: float, alt: float = 150.0, force_power: bool = False) -> str:
    """Enable NMEA-0183 GPS output on USART3 ($GPGGA/$GPVTG/$GPZDA) at the given coordinates (degrees, metres).
    Set force_power=true to send sentences even while GPS_PWR_N (PA8) is held high."""
    m = S.need()
    m.do("gps Fix %s %s %s" % (lat, lon, alt))
    if force_power:
        m.do("gps ForcePower true")
    m.do("gps SendNow")
    return m.do("gps Status").strip()


@mcp.tool()
def power_status() -> str:
    """Read board power/control GPIO levels: PWR_HOLD (PA11), BT_PWR (PB9), GPS_PWR_N (PA8), SW (PE0)."""
    return S.need().do("board Power").strip().strip('"')


@mcp.tool()
def bt_status() -> str:
    """Report Bluetooth module (USART1, PB9) power state and injected byte count."""
    return S.need().do("bt Status").strip().strip('"')


@mcp.tool()
def bt_inject(text: str = "", hex_bytes: str = "", force_power: bool = False) -> str:
    """Inject bytes into the Bluetooth module's UART (USART1 RX). Provide text or hex_bytes (e.g. '06 52')."""
    m = S.need()
    if force_power:
        m.do("bt ForcePower true")
    if text:
        m.do('bt Inject "%s"' % text.replace('"', '\\"'))
    if hex_bytes:
        m.do('bt InjectHex "%s"' % hex_bytes)
    return m.do("bt Status").strip().strip('"')


@mcp.tool()
def send_dtmf(digits: str, chip: str = "bk0") -> str:
    """Send DTMF digits (0-9, A-D, *, #) to the receiver: REG_0B<11:8>, REG_02<11>. Heard only with the decoder on (REG_24 bit 5)."""
    if chip not in ("bk0", "bk1"):
        raise ValueError("chip must be bk0 or bk1")
    m = S.need()
    said = m.do('%s SendDtmf "%s"' % (chip, digits.replace('"', ""))).strip().strip('"')
    return "%s: %s; REG_0B=%s REG_02=%s" % (chip, said, m.do("%s Peek 0x0B" % chip).strip(), m.do("%s Peek 0x02" % chip).strip())


@mcp.tool()
def send_fsk(hex_bytes: str, chip: str = "bk0") -> str:
    """Queue big-endian 16-bit words into the BK4829 FSK RX FIFO (REG_5F), set sync/CRC in REG_0B, and raise RX IRQs.
    Only a firmware that has the FSK receiver on (REG_58 bit 0, REG_59 bit 12) hears them; at most REG_5D bytes."""
    if chip not in ("bk0", "bk1"):
        raise ValueError("chip must be bk0 or bk1")
    m = S.need()
    said = m.do('%s SendFsk "%s"' % (chip, hex_bytes.replace('"', ""))).strip().strip('"')
    return "%s; %s REG_0B=%s REG_02=%s" % (said, chip, m.do("%s Peek 0x0B" % chip).strip(), m.do("%s Peek 0x02" % chip).strip())


@mcp.tool()
def fsk_tx_read(chip: str = "bk0") -> str:
    """Read words captured from firmware writes to BK4829 REG_5F (FSK TX FIFO) as uppercase hex."""
    if chip not in ("bk0", "bk1"):
        raise ValueError("chip must be bk0 or bk1")
    return S.need().do("%s FskTxHex" % chip).strip().strip('"')


@mcp.tool()
def signal_dcs(mhz: float, dcs: str, dbm: float = -73.0) -> str:
    """Put a carrier with a CDCSS/DCS code (e.g. '023N', '023I', or '0x16B813') on the air."""
    S.need().do('bk0 SignalDcs %d %s "%s"' % (round(mhz * 1e6), dbm, dcs.replace('"', "")))
    return S.mon.do("bk0 Air").strip()


@mcp.tool()
def mic_level(amplitude: int, chip: str = "bk0") -> str:
    """Set the microphone's level for VOX: PA0 of the MCU (stock, Ferrite) and the BK4829's REG_64 (REG_31<2>)."""
    if chip not in ("bk0", "bk1"):
        raise ValueError("chip must be bk0 or bk1")
    m = S.need()
    m.do("%s MicLevel %d" % (chip, int(amplitude)))
    m.do("adc1 Channel 0 %d" % max(32, min(4095, int(amplitude))))
    return "%s REG_64=%s REG_0C=%s REG_02=%s" % (
        chip, m.do("%s Peek 0x64" % chip).strip(), m.do("%s Peek 0x0C" % chip).strip(), m.do("%s Peek 0x02" % chip).strip()
    )


@mcp.tool()
def analyze_audio(wav: str) -> str:
    """Analyze a 16-bit PCM WAV (duration, peak/RMS dBFS, dominant Hz, bursts, decoded DTMF) as JSON."""
    import json
    tools_dir = os.path.join(os.path.dirname(HERE), "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import wavinfo  # noqa: E402
    return json.dumps(wavinfo.analyze_wav(os.path.abspath(wav)), indent=2)


@mcp.tool()
def monitor(command: str) -> str:
    """Escape hatch: any Renode monitor command (see docs/user-guide.md, 'Monitor command reference'),
    e.g. 'sysbus ReadDoubleWord 0x20000000' or 'cpu GetRegister 14'."""
    return S.need().do(command)


@mcp.tool()
def shutdown() -> str:
    """Stop the emulator."""
    S.stop()
    return "stopped"


if __name__ == "__main__":
    try:
        mcp.run()
    finally:
        S.stop()
