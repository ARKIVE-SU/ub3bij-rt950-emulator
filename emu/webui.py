#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Interactive front panel for the emulated RT-950 Pro, in a web browser.

    python emu/webui.py work/ferrite-0.9.14/mcu.bin --spi work/ferrite-0.9.14/spi-cal.img
    python emu/webui.py work/RT_950Pro_V0.27_260203/mcu.bin --spi work/RT_950Pro_V0.27_260203/spi-fonts.img
    then open http://127.0.0.1:8950

Renode runs with its monitor on TCP (run.py --serve). A worker thread runs the emulator in short slices of virtual
time; between slices it applies key presses/releases (mouse or PC keyboard) and takes an LCD screenshot.
Keys are held while the button is held, so long presses work.
PC keyboard: 0-9 * #, Enter = MENU, Esc/Backspace = EXIT, arrows = UP/DOWN/LEFT/RIGHT, V = V/M, S = SLOT (A/B/C),
Space = PTT, F1/F2 = side keys.
Our own code; the idea (Renode's monitor over TCP, run in slices, screenshot between them) credits theint3rn's D168UV-EMU.
"""
import argparse, json, os, queue, re, socket, struct, sys, threading, time, zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, HERE)
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
import run  # noqa: E402
import crash_report  # noqa: E402

PROMPT = re.compile(rb"\((?:rt950|monitor)\) ?$")
MATRIX = ["MENU", "UP", "DOWN", "LEFT", "RIGHT", "SLOT", "EXIT", "VM", "STAR", "HASH",
          "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"]
PINS = {"PTT": "E3", "SIDE1": "E5", "SIDE2": "A12"}   # active low (Ferrite board.rs)


class Monitor:
    """One persistent connection to Renode's monitor (it serves its first client well)."""

    def __init__(self, port):
        t0 = time.time()
        while True:
            try:
                self.s = socket.create_connection(("127.0.0.1", port), timeout=3600)
                break
            except OSError:
                if time.time() - t0 > 300:
                    raise
                time.sleep(1)
        self.buf = b""
        time.sleep(0.3)
        self.s.send(b"\n")
        self._until_prompt()
        # Renode prints one more prompt after the start-up script; left in the buffer it would make every later
        # do() return the previous command's answer. Drain until the line is quiet.
        self.s.settimeout(1.0)
        try:
            while self.s.recv(65536):
                pass
        except socket.timeout:
            pass
        # On a busy computer that prompt may come later still: go on only after the answer to a line of our own.
        self.buf, mark = b"", b"in-step-%d" % port
        self.s.settimeout(60)
        self.s.send(b'echo "' + mark + b'"\n')
        while not re.search(rb"[\r\n]" + mark, re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", self.buf)):
            d = self.s.recv(65536)
            if not d:
                raise SystemExit("monitor closed")
            self.buf += d
        self._until_prompt()
        self.s.settimeout(3600)
        self.buf = b""

    def _until_prompt(self):
        while True:
            clean = re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", self.buf).rstrip(b"\r\n ")
            if PROMPT.search(clean.split(b"\n")[-1][-40:] + b" "):
                out, self.buf = clean, b""
                return out.decode(errors="replace")
            d = self.s.recv(65536)
            if not d:
                raise SystemExit("monitor closed")
            while b"\xff" in d:   # refuse telnet negotiation
                i = d.index(b"\xff")
                if i + 2 < len(d) and d[i + 1] in (251, 252, 253, 254):
                    self.s.send(bytes([255, 254 if d[i + 1] in (251, 252) else 252, d[i + 2]]))
                    d = d[:i] + d[i + 3:]
                else:
                    d = d[:i] + d[i + 1:]
            self.buf += d

    def do(self, line):
        self.s.send(run.at_root(line).encode() + b"\n")
        out = self._until_prompt().replace("\r", "")
        return "\n".join(x for x in out.split("\n") if x.strip() and x.strip() != line.strip()
                         and not PROMPT.search((x + " ").encode()))


def ppm_to_png(data, w_crop=240, scale=2):
    parts = data.split(b"\n", 3)
    w, h = map(int, parts[1].split())
    px = parts[3]
    w2 = min(w, w_crop)   # the panel is 240 x 320; the controller's memory is wider
    try:
        import io
        from PIL import Image
        img = Image.frombytes("RGB", (w, h), px)
        if w2 < w:
            img = img.crop((0, 0, w2, h))
        if scale > 1:
            img = img.resize((w2 * scale, h * scale), Image.NEAREST)
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=1)
        return buf.getvalue()
    except Exception:
        pass
    rows = []
    for y in range(h):
        line = px[y * w * 3:y * w * 3 + w2 * 3]
        if scale > 1:
            line = b"".join(line[i:i + 3] * scale for i in range(0, len(line), 3))
        rows.extend([b"\0" + line] * scale)

    def chunk(t, b):
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w2 * scale, h * scale, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 1)) + chunk(b"IEND", b""))


class ScenarioRecorder:
    """Thread-safe recorder that exports interactive Web UI actions as emu/scenario.py JSON."""

    def __init__(self):
        self.lock = threading.Lock()
        self.active = False
        self.name = "recorded_scenario"
        self.steps = []
        self.last_vtime = 0.0

    def start(self, vtime, name="recorded_scenario"):
        with self.lock:
            self.name = (name or "recorded_scenario").strip() or "recorded_scenario"
            self.steps = []
            self.active = True
            self.last_vtime = float(vtime)

    def record(self, vtime, step):
        with self.lock:
            if not self.active:
                return
            now = float(vtime)
            dt = round(now - self.last_vtime, 2)
            if dt >= 0.05:
                self.steps.append({"op": "run_for", "seconds": dt})
                self.last_vtime = now
            self.steps.append(dict(step))

    def stop(self, vtime):
        with self.lock:
            if self.active:
                now = float(vtime)
                dt = round(now - self.last_vtime, 2)
                if dt >= 0.05:
                    self.steps.append({"op": "run_for", "seconds": dt})
                    self.last_vtime = now
                self.active = False

    def clear(self):
        with self.lock:
            self.steps = []
            self.active = False

    def to_dict(self):
        with self.lock:
            return {"name": self.name, "steps": list(self.steps)}

    def status(self):
        with self.lock:
            return {"recording": self.active, "steps": len(self.steps)}


class Emu:
    def __init__(self, mon, out, slice_s, uart4_external=False, fast=False):
        self.mon, self.out, self.slice = mon, out, slice_s
        self.q = queue.Queue()
        self.png = b""
        self.frame = 0
        self.vtime = 0.0
        self.speed = 0.0
        self.radio = ""
        self.power = ""
        self.indicators = ""
        self.txpower = "OFF"
        self.speaker = ""
        self.battery = ""
        self.temp = ""
        self.fault = None
        self.spi_summary = ""
        self.fast = bool(fast)
        self.recorder = ScenarioRecorder()
        self.lock = threading.Lock()
        self.uart4_external = uart4_external
        self.uart4_buf = bytearray()
        self.uart4_lock = threading.Lock()
        self.uart4_sock = None
        if not uart4_external:
            self._attach_uart4()
        self.ppm = os.path.join(out, "ui_lcd.ppm").replace("\\", "/")
        threading.Thread(target=self.loop, daemon=True).start()

    def _attach_uart4(self):
        try:
            uport = run.own_port()
            self.mon.do('emulation CreateServerSocketTerminal %d "webui_uart4" false' % uport)
            self.mon.do("connector Connect sysbus.usart4 webui_uart4")
            sock = socket.create_connection(("127.0.0.1", uport), timeout=10)
            sock.settimeout(None)
            self.uart4_sock = sock
            threading.Thread(target=self._uart4_reader, args=(sock,), daemon=True).start()
        except OSError:
            self.uart4_sock = None

    def _uart4_reader(self, sock):
        while True:
            try:
                d = sock.recv(4096)
            except OSError:
                return
            if not d:
                return
            with self.uart4_lock:
                self.uart4_buf.extend(d)
                if len(self.uart4_buf) > 32768:
                    del self.uart4_buf[:-32768]

    def get_uart4(self):
        if self.uart4_external:
            return "(UART4 bridged to external TCP port)"
        with self.uart4_lock:
            return bytes(self.uart4_buf).decode("utf-8", errors="replace")

    def clear_uart4(self):
        with self.uart4_lock:
            self.uart4_buf.clear()

    def list_audio_out(self):
        items = []
        try:
            entries = os.listdir(self.out)
        except OSError:
            return items
        for fn in entries:
            m = re.fullmatch(r"play_(\d+)\.wav", fn)
            if not m:
                continue
            fp = os.path.join(self.out, fn)
            try:
                if os.path.getsize(fp) < 44:
                    continue
                with open(fp, "rb") as f:
                    hdr = f.read(12)
                if len(hdr) == 12 and hdr[:4] == b"RIFF" and hdr[8:12] == b"WAVE":
                    items.append((int(m.group(1)), fn))
            except OSError:
                continue
        items.sort()
        return [fn for _, fn in items]

    def close(self):
        if self.uart4_sock is not None:
            try:
                self.uart4_sock.close()
            except OSError:
                pass
            self.uart4_sock = None

    def key(self, name, down):
        self.q.put((name, down))

    def dump_spi_bytes(self):
        path = os.path.join(self.out, "spi_live.img")
        ev = threading.Event()
        self.q.put(("SPI_DUMP", (path, ev)))
        if not ev.wait(timeout=15):
            raise TimeoutError("SPI dump timed out")
        return open(path, "rb").read()

    def inspect_crash(self):
        box = {}
        ev = threading.Event()
        self.q.put(("CRASH", (box, ev)))
        if not ev.wait(timeout=10):
            raise TimeoutError("crash inspection timed out")
        if "err" in box:
            raise box["err"]
        return box["rep"]

    def apply(self, name, down):
        if name == "CMD":                      # a monitor command queued by /signal
            self.mon.do(down)
        elif name == "CRASH":
            box, ev = down
            try:
                rep = crash_report.inspect_monitor(self.mon)
                rep["in_fault"] = rep["faulted"]
                rep["faulting_pc"] = rep.get("stacked", {}).get("pc")
                box["rep"] = rep
            except Exception as exc:
                box["err"] = exc
            finally:
                ev.set()
        elif name == "SPI_DUMP":
            path, ev = down
            try:
                self.mon.do('spi2.spiFlash Dump "%s"' % path.replace("\\", "/"))
            finally:
                ev.set()
        elif name in MATRIX and down == "tap":    # a short press, 150 ms of virtual time (/key?d=2)
            self.mon.do('keypad Press "%s" 150' % name)
        elif name in MATRIX:
            self.mon.do('keypad Hold "%s" %s' % (name, "true" if down else "false"))
        elif name in PINS:
            self.mon.do('board Set "%s" %s' % (PINS[name], "false" if down else "true"))

    def loop(self):
        while True:
            while not self.q.empty():
                self.apply(*self.q.get())
            t0 = time.time()
            self.mon.do('emulation RunFor "%s"' % self.slice)
            dt = time.time() - t0
            self.vtime += self.slice
            self.speed = min(1.0, self.slice / dt) if dt > 0 else 0
            self.mon.do("lcd Screenshot @%s" % self.ppm)
            self.radio = self.mon.do("bk0 Radio").strip().strip('"')
            self.power = self.mon.do("board Power").strip().strip('"')
            self.indicators = self.mon.do("board Indicators").strip().strip('"')
            self.txpower = self.mon.do("bk0 RadioPower").strip().strip('"')
            self.speaker = self.mon.do("bk0 SpeakerState").strip().strip('"')
            self.battery = self.mon.do("adc1 BatteryStatus").strip().strip('"')
            if self.frame % 5 == 0:
                self.temp = self.mon.do("adc1 TempStatus").strip().strip('"')
                try:
                    icsr_s = self.mon.do("sysbus ReadDoubleWord 0xE000ED04").strip().strip('"')
                    icsr = int(icsr_s, 16) if icsr_s.lower().startswith("0x") else int(icsr_s)
                    if (icsr & 0x1FF) in (3, 4, 5, 6):
                        rep = crash_report.inspect_monitor(self.mon)
                        self.fault = {
                            "in_fault": True,
                            "exception": rep["exception"],
                            "pc": rep["pc"],
                            "faulting_pc": rep.get("stacked", {}).get("pc"),
                            "cfsr_flags": rep.get("cfsr_flags", []),
                            "hfsr_flags": rep.get("hfsr_flags", []),
                            "summary": rep.get("summary", ""),
                        }
                    else:
                        self.fault = None
                except Exception:
                    pass
            if self.frame % 10 == 0:
                self.spi_summary = self.mon.do("spi2.spiFlash Summary").strip().strip('"')
            try:
                png = ppm_to_png(open(self.ppm, "rb").read())
                with self.lock:
                    self.png, self.frame = png, self.frame + 1
            except Exception:
                pass
            ahead = self.slice - (time.time() - t0)      # never faster than the radio itself
            if ahead > 0:
                time.sleep(ahead)


PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>RT-950 Pro emulator</title><style>
body{background:#1b1d21;color:#ddd;font:14px system-ui,sans-serif;display:flex;gap:28px;padding:20px}
.radio{background:#2a2d33;border-radius:18px;padding:18px;box-shadow:0 6px 24px #0008}
.leds{display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;font-size:12px;color:#9aa}
.ledgrp{display:flex;align-items:center;gap:12px}.ledrow{display:flex;align-items:center;gap:5px}
.led{width:11px;height:11px;border-radius:50%;background:#3a3d42;box-shadow:inset 0 1px 2px #0008;display:inline-block}
.led.r.on{background:#ff3b30;box-shadow:0 0 8px #ff3b30,0 0 14px #ff3b3088}
.led.g.on{background:#34c759;box-shadow:0 0 8px #34c759,0 0 14px #34c75988}
img{display:block;border:3px solid #111;border-radius:6px;image-rendering:pixelated;background:#000;transition:opacity .2s}
.keys{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:14px}
button{background:#3a3e46;color:#eee;border:0;border-radius:8px;padding:12px 6px;font-size:15px;cursor:pointer;user-select:none}
button:active,button.on{background:#6a8cff;color:#fff}
button.rec-on{background:#c33;color:#fff;font-weight:bold}
#faultBox{display:none;margin:6px 0;padding:8px 10px;border-radius:6px;background:#5a1f1f;border:1px solid #ff453a;color:#ffd8d6;font-size:12px}
#faultBox a{color:#fff;font-weight:bold;margin-left:6px}
.side{display:flex;gap:8px;margin-top:10px}.side button{flex:1;background:#4a3a3a}
.knob{display:flex;gap:8px;margin-top:8px}.knob button{flex:1;background:#35404a;padding:8px 6px}
.info{max-width:420px;line-height:1.5}#rb{margin-top:6px;padding:4px 8px;border-radius:6px;background:#2a3a2a;display:inline-block}#rb.tx{background:#c33;color:#fff;font-weight:bold}code{background:#333;padding:1px 4px;border-radius:3px}
#u4log{max-height:140px;overflow:auto;background:#111;color:#9ee6a0;padding:8px;border-radius:6px;font:12px/1.35 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-all;margin:6px 0}
details{margin-top:10px;background:#24272c;border-radius:8px;padding:6px 10px}summary{cursor:pointer;font-weight:bold}
</style></head><body><div class="radio">
<div class="leds"><div class="ledgrp"><span class="ledrow"><span class="led r" id="ledR"></span><span data-i18n="ledTx">TX</span></span><span class="ledrow"><span class="led g" id="ledG"></span><span data-i18n="ledRx">RX</span></span></div><span id="blPct">BL --%</span></div>
<img id="lcd" width="480" height="640">
<div class="keys" id="keys"></div><div class="side" id="side"></div>
<div class="knob"><button id="knobL" onclick="knob(-1)">↺ -1</button><button id="knobR" onclick="knob(1)">↻ +1</button></div></div>
<div class="info"><div style="display:flex;justify-content:space-between;align-items:center"><h3 style="margin:0" data-i18n="title">RT-950 Pro emulator</h3><button id="langBtn" onclick="toggleLang()" style="padding:4px 10px;font-size:12px">RU</button></div><div id="faultBox"></div><div id="st">starting…</div><div id="rb">receiving</div><span id="txp" style="margin-left:6px;font-size:12px;color:#ffb86c"></span><div id="pw" style="margin-top:4px;font-size:12px;color:#9aa"></div><div id="spiInfo" style="font-size:12px;color:#9aa"></div><div style="display:flex;gap:6px;margin-top:6px;align-items:center;flex-wrap:wrap"><a href="/lcd.png?download=1" download="rt950_lcd.png" style="text-decoration:none"><button type="button" style="padding:4px 10px;font-size:12px" data-i18n="dlPng">Save PNG</button></a><a href="/spi-dump" download="spi_live.img" style="text-decoration:none"><button type="button" style="padding:4px 10px;font-size:12px" data-i18n="dlSpi">Save SPI</button></a><button type="button" id="recBtn" onclick="toggleRec()" style="padding:4px 10px;font-size:12px">● Rec</button><a id="recDl" href="/record.json?download=1" download="rt950_scenario.json" style="display:none;text-decoration:none"><button type="button" id="recDlBtn" style="padding:4px 10px;font-size:12px">JSON</button></a><label style="font-size:12px;display:inline-flex;align-items:center;gap:4px;margin-left:6px"><input type="checkbox" id="fastChk" onchange="setFast(this.checked)"><span data-i18n="fastLbl">Fast (4×)</span></label></div><p id="hint">Hold a button with the mouse, or use the
PC keyboard: <code>0-9 * #</code>, <code>Enter</code> MENU, <code>Esc</code> EXIT, arrows, <code>[</code>/<code>]</code> knob, <code>V</code> V/M,
<code>S</code> A/B/C, <code>Space</code> PTT, <code>F1</code>/<code>F2</code> side keys.</p>
<h4 data-i18n="airH">On the air</h4><p><span data-i18n="airD">A carrier the receiver hears (both chips):</span><br>
<input id="hz" value="146.520" size="8"> <span data-i18n="mhz">MHz</span> <input id="dbm" value="-70" size="4"> <span data-i18n="dbm">dBm</span> <input id="tone" value="0" size="5"> <span data-i18n="ctcss">Hz CTCSS</span> <input id="dcs" value="" size="6" placeholder="023N"> <span data-i18n="dcsLbl">DCS</span><br>
<button onclick="sig(1)" data-i18n="txBtn">Transmit carrier</button> <button onclick="sig(0)" data-i18n="clrBtn">Clear the air</button></p>
<h4 data-i18n="gpsH">GPS (USART3 NMEA)</h4><p>
<input id="glat" value="55.7558" size="8"> lat <input id="glon" value="37.6173" size="8"> lon <input id="galt" value="150" size="4"> m<br>
<button onclick="gps(1)" data-i18n="gpsOn">Set GPS fix</button> <button onclick="gps(0)" data-i18n="gpsOff">GPS off</button></p>
<h4 data-i18n="wavH">Receive audio</h4><p><span data-i18n="wavD">A 16-bit WAV file played into the receiver's audio input (FT8, APRS, tones):</span><br>
<input id="wav" size="34" placeholder="/path/to/file.wav"><br>
<button onclick="wav(1)" data-i18n="wavOn">Play into radio</button> <button onclick="wav(0)" data-i18n="wavOff">Stop</button></p>
<h4 data-i18n="aoutH">Transmit / beep audio</h4>
<audio id="aplay" controls style="width:100%;height:32px"></audio>
<div style="font-size:12px;margin-top:2px"><label><input type="checkbox" id="autoPlay"> <span data-i18n="autoPlay">Auto-play new sounds</span></label> <span id="acnt" style="color:#9aa"></span></div>
<div style="font-size:12px;margin-top:4px"><label><input type="checkbox" id="vspk" onchange="toggleSpk()"> <span data-i18n="vspkLbl">Virtual speaker (BK4829 tones &amp; squelch)</span></label> <span id="spkst" style="color:#9aa"></span></div>
<h4 data-i18n="u4H">UART4 console</h4>
<pre id="u4log"></pre>
<input id="u4in" size="26" placeholder="help"> <button onclick="sendU4()" data-i18n="u4Send">Send</button> <button onclick="clearU4()" data-i18n="u4Clr">Clear</button>
<details><summary data-i18n="dtmfRdsH">DTMF / RDS / VOX</summary>
<p>DTMF: <input id="dtmf" value="123#" size="10"> <button onclick="sendDtmf()" data-i18n="dtmfBtn">Send DTMF</button></p>
<p>VOX Mic: <input id="vox" value="0" size="5"> <button onclick="setVox()" data-i18n="voxBtn">Set Mic</button></p>
<p>RDS PS: <input id="rdsps" value="UB3BIJ" size="9" maxlength="8"> RT: <input id="rdsrt" value="RT-950 Pro" size="18"><br>
<button onclick="setRds(1)" data-i18n="rdsOn">Set RDS</button> <button onclick="setRds(0)" data-i18n="rdsOff">Clear RDS</button></p>
</details>
<details><summary data-i18n="batH">Battery &amp; Power</summary>
<div id="batst" style="font-size:12px;color:#9ee6a0;margin:4px 0"></div>
<p><span data-i18n="batMvLbl">mV</span>: <input id="batmv" value="7800" size="5">
<label><input type="checkbox" id="batauto"> <span data-i18n="batAutoLbl">Auto TX sag</span></label><br>
<span data-i18n="batSagLbl">Sag mV</span>: <input id="batsag" value="600" size="4">
<span data-i18n="batDrainLbl">Drain mV/s</span>: <input id="batdrain" value="0" size="4"><br>
<label><input type="checkbox" id="batchg"> <span data-i18n="batChgLbl">Charge</span></label>
<span data-i18n="batCrateLbl">Rate mV/s</span>: <input id="batcrate" value="0" size="4">
<span data-i18n="batMaxLbl">Max mV</span>: <input id="batmax" value="8400" size="5">
<button onclick="setBat()" data-i18n="batApply">Apply</button></p>
<p><span data-i18n="tempLbl">Temp</span>: <input id="tempc" value="25" size="4"> °C
<button onclick="setTemp()" data-i18n="tempSet">Set °C</button>
<span id="tempst" style="font-size:12px;color:#9ee6a0;margin-left:6px"></span></p>
</details></div>
<script>
const L=[["MENU","MENU"],["UP","▲"],["DOWN","▼"],["EXIT","EXIT"],["LEFT","◀"],["RIGHT","▶"],["SLOT","A/B/C"],["VM","V/M"],
["1","1"],["2","2"],["3","3"],["STAR","*"],["4","4"],["5","5"],["6","6"],["0","0"],["7","7"],["8","8"],["9","9"],["HASH","#"]];
const S=[["SIDE1","SIDE 1"],["PTT","PTT"],["SIDE2","SIDE 2"]];
function sig(on){const hz=Math.round(parseFloat(document.getElementById('hz').value)*1e6);
 const dbm=document.getElementById('dbm').value;
 const dcs=(document.getElementById('dcs').value||'').trim();
 if(on&&dcs){fetch('/dcs?hz='+hz+'&dbm='+encodeURIComponent(dbm)+'&code='+encodeURIComponent(dcs),{method:'POST'});return}
 const tone=parseFloat(document.getElementById('tone').value)||0;
 fetch('/signal?hz='+(on?hz:0)+'&dbm='+encodeURIComponent(dbm)+'&tone='+encodeURIComponent(tone),{method:'POST'})}
function setVox(){const amp=parseInt(document.getElementById('vox').value,10)||0;
 fetch('/vox?amp='+encodeURIComponent(amp),{method:'POST'})}
function gps(on){if(!on){fetch('/gps?off=1',{method:'POST'});return}
 const lat=document.getElementById('glat').value,lon=document.getElementById('glon').value,alt=document.getElementById('galt').value;
 fetch('/gps?lat='+encodeURIComponent(lat)+'&lon='+encodeURIComponent(lon)+'&alt='+encodeURIComponent(alt)+'&force=1',{method:'POST'})}
function knob(steps){fetch('/knob?steps='+steps,{method:'POST'})}
function sendU4(){const el=document.getElementById('u4in');const txt=el.value;if(!txt)return;
 fetch('/uart4?text='+encodeURIComponent(txt),{method:'POST'});el.value=''}
function clearU4(){fetch('/uart4?clear=1',{method:'POST'});document.getElementById('u4log').textContent='';lastU4=''}
function sendDtmf(){const d=document.getElementById('dtmf').value;fetch('/dtmf?digits='+encodeURIComponent(d),{method:'POST'})}
function setBat(){const mv=parseInt(document.getElementById('batmv').value,10);
 const auto=document.getElementById('batauto').checked?1:0;
 const sag=parseInt(document.getElementById('batsag').value,10)||0;
 const drain=parseFloat(document.getElementById('batdrain').value)||0;
 const chg=document.getElementById('batchg').checked?1:0;
 const crate=parseFloat(document.getElementById('batcrate').value)||0;
 const maxmv=parseInt(document.getElementById('batmax').value,10)||8400;
 let q='auto='+auto+'&sag='+encodeURIComponent(sag)+'&drain='+encodeURIComponent(drain)+'&chg='+chg+'&crate='+encodeURIComponent(crate)+'&max='+encodeURIComponent(maxmv);
 if(!isNaN(mv))q+='&mv='+encodeURIComponent(mv);
 fetch('/battery?'+q,{method:'POST'})}
function setTemp(){const c=parseFloat(document.getElementById('tempc').value);if(isNaN(c))return;
 fetch('/temp?c='+encodeURIComponent(c),{method:'POST'})}
let isRec=false;
function toggleRec(){fetch('/record?action='+(isRec?'stop':'start'),{method:'POST'})}
let spkCtx=null,osc1=null,osc2=null,g1=null,g2=null,nGain=null;
function ensureSpk(){if(spkCtx)return;const AC=window.AudioContext||window.webkitAudioContext;if(!AC)return;
 spkCtx=new AC();
 osc1=spkCtx.createOscillator();osc1.type='sine';g1=spkCtx.createGain();g1.gain.value=0;osc1.connect(g1).connect(spkCtx.destination);osc1.start();
 osc2=spkCtx.createOscillator();osc2.type='sine';g2=spkCtx.createGain();g2.gain.value=0;osc2.connect(g2).connect(spkCtx.destination);osc2.start();
 const len=spkCtx.sampleRate*2;const buf=spkCtx.createBuffer(1,len,spkCtx.sampleRate);const d=buf.getChannelData(0);
 for(let i=0;i<len;i++)d[i]=Math.random()*2-1;
 const ns=spkCtx.createBufferSource();ns.buffer=buf;ns.loop=true;
 const hp=spkCtx.createBiquadFilter();hp.type='highpass';hp.frequency.value=300;
 const lp=spkCtx.createBiquadFilter();lp.type='lowpass';lp.frequency.value=2800;
 nGain=spkCtx.createGain();nGain.gain.value=0;ns.connect(hp).connect(lp).connect(nGain).connect(spkCtx.destination);ns.start()}
function toggleSpk(){const on=document.getElementById('vspk').checked;if(on){ensureSpk();if(spkCtx&&spkCtx.state==='suspended')spkCtx.resume().catch(()=>{})}
 else if(spkCtx){const now=spkCtx.currentTime;g1.gain.setTargetAtTime(0,now,0.02);g2.gain.setTargetAtTime(0,now,0.02);nGain.gain.setTargetAtTime(0,now,0.02)}}
function updateSpk(str){const el=document.getElementById('spkst');if(!str){el.textContent='';return}
 const kv={};str.split(/\\s+/).forEach(p=>{const i=p.indexOf('=');if(i>0)kv[p.slice(0,i)]=parseFloat(p.slice(i+1))});
 const amp=kv.AMP===1,sq=kv.SQ===1,rssi=isNaN(kv.RSSI)?-128:kv.RSSI,t1=kv.T1||0,t2=kv.T2||0,af=kv.AF||0,vol=kv.VOL||0,tx=kv.TX===1;
 const parts=[amp?'AMP ON':'AMP OFF'];
 if(t1>0||t2>0){parts.push('TONE '+(t1>0?t1.toFixed(0):'')+(t1>0&&t2>0?'+':'')+(t2>0?t2.toFixed(0):'')+' Hz')}
 else if(sq){parts.push('SQ OPEN')}
 el.textContent=parts.join(' · ');
 if(!spkCtx||!document.getElementById('vspk').checked)return;
 const now=spkCtx.currentTime;
 if(!amp){g1.gain.setTargetAtTime(0,now,0.02);g2.gain.setTargetAtTime(0,now,0.02);nGain.gain.setTargetAtTime(0,now,0.02);return}
 const vs=Math.max(0.25,Math.min(1,vol/15));
 if(t1>0){osc1.frequency.setTargetAtTime(t1,now,0.01);g1.gain.setTargetAtTime(0.08*vs,now,0.015)}else{g1.gain.setTargetAtTime(0,now,0.015)}
 if(t2>0){osc2.frequency.setTargetAtTime(t2,now,0.01);g2.gain.setTargetAtTime(0.08*vs,now,0.015)}else{g2.gain.setTargetAtTime(0,now,0.015)}
 if(sq&&!tx&&af!==0&&vol>0&&t1===0&&t2===0){const weak=Math.max(0,Math.min(1,(-80-rssi)/40));nGain.gain.setTargetAtTime(0.015+0.03*weak,now,0.03)}
 else{nGain.gain.setTargetAtTime(0,now,0.02)}}
function setRds(on){if(!on){fetch('/rds?clear=1',{method:'POST'});return}
 const ps=document.getElementById('rdsps').value,rt=document.getElementById('rdsrt').value;
 fetch('/rds?ps='+encodeURIComponent(ps)+'&rt='+encodeURIComponent(rt),{method:'POST'})}
document.querySelectorAll('input').forEach(i=>i.onkeydown=e=>{e.stopPropagation();if(i.id==='u4in'&&e.key==='Enter')sendU4()});
// a quick click is a tap (150 ms of virtual time); held past 400 ms it is held until released (long press)
const T={};function post(k,d){fetch('/key?k='+k+'&d='+d,{method:'POST'})}
function wav(on){fetch('/audio?'+(on?'path='+encodeURIComponent(document.getElementById('wav').value):'stop=1'),{method:'POST'})}
function send(k,d){if(k=='PTT'||k=='SIDE1'||k=='SIDE2'){post(k,d?1:0);return}
 if(d){T[k]=setTimeout(()=>{T[k]='held';post(k,1)},400)}
 else{if(T[k]==='held')post(k,0);else{clearTimeout(T[k]);post(k,2)}delete T[k]}}
function mk(box,list){for(const [k,t] of list){const b=document.createElement('button');b.textContent=t;b.id='k_'+k;
 b.onmousedown=()=>{b.classList.add('on');send(k,1)};b.onmouseup=b.onmouseleave=()=>{if(b.classList.contains('on')){b.classList.remove('on');send(k,0)}};
 document.getElementById(box).appendChild(b)}}
mk('keys',L);mk('side',S);
const KB={'Enter':'MENU','Escape':'EXIT','Backspace':'EXIT','ArrowUp':'UP','ArrowDown':'DOWN','ArrowLeft':'LEFT','ArrowRight':'RIGHT',
'v':'VM','s':'SLOT','*':'STAR','#':'HASH',' ':'PTT','F1':'SIDE1','F2':'SIDE2'};for(let i=0;i<10;i++)KB[''+i]=''+i;
const held={};document.onkeydown=e=>{if(e.key==='['){e.preventDefault();knob(-1);return}if(e.key===']'){e.preventDefault();knob(1);return}
 const k=KB[e.key];if(!k)return;e.preventDefault();if(held[k])return;held[k]=1;
 document.getElementById('k_'+k)?.classList.add('on');send(k,1)};
document.onkeyup=e=>{const k=KB[e.key];if(!k)return;e.preventDefault();delete held[k];document.getElementById('k_'+k)?.classList.remove('on');send(k,0)};
const I18N={
 en:{title:"RT-950 Pro emulator",hint:"Hold a button with the mouse, or use the PC keyboard: <code>0-9 * #</code>, <code>Enter</code> MENU, <code>Esc</code> EXIT, arrows, <code>[</code>/<code>]</code> knob, <code>V</code> V/M, <code>S</code> A/B/C, <code>Space</code> PTT, <code>F1</code>/<code>F2</code> side keys.",
  airH:"On the air",airD:"A carrier the receiver hears (both chips):",mhz:"MHz",dbm:"dBm",ctcss:"Hz CTCSS",dcsLbl:"DCS",txBtn:"Transmit carrier",clrBtn:"Clear the air",
  gpsH:"GPS (USART3 NMEA)",gpsOn:"Set GPS fix",gpsOff:"GPS off",
  wavH:"Receive audio",wavD:"A 16-bit WAV file played into the receiver's audio input (FT8, APRS, tones):",wavOn:"Play into radio",wavOff:"Stop",
  aoutH:"Transmit / beep audio",autoPlay:"Auto-play new sounds",vspkLbl:"Virtual speaker (BK4829 tones & squelch)",
  u4H:"UART4 console",u4Send:"Send",u4Clr:"Clear",
  dtmfRdsH:"DTMF / RDS / VOX",dtmfBtn:"Send DTMF",voxBtn:"Set Mic",rdsOn:"Set RDS",rdsOff:"Clear RDS",
  batH:"Battery & Power",batMvLbl:"mV",batAutoLbl:"Auto TX sag",batSagLbl:"Sag mV",batDrainLbl:"Drain mV/s",batChgLbl:"Charge",batCrateLbl:"Rate mV/s",batMaxLbl:"Max mV",batApply:"Apply",
  tempLbl:"Temp",tempSet:"Set °C",recStart:"● Rec",recStop:"■ Stop",faultPrefix:"CPU FAULT: ",
  knobL:"↺ -1",knobR:"↻ +1",ledTx:"TX",ledRx:"RX",blLbl:"BL",dlPng:"Save PNG",dlSpi:"Save SPI",fastLbl:"Fast (4×)",
  rx:"receiving",tx:"TRANSMITTING ",st:(v,sp)=>"virtual time "+v.toFixed(1)+" s, speed "+(sp*100).toFixed(0)+"% of real time"},
 ru:{title:"Эмулятор RT-950 Pro",hint:"Удерживайте кнопку мышью или используйте клавиатуру: <code>0-9 * #</code>, <code>Enter</code> MENU, <code>Esc</code> EXIT, стрелки, <code>[</code>/<code>]</code> энкодер, <code>V</code> V/M, <code>S</code> A/B/C, <code>Пробел</code> PTT, <code>F1</code>/<code>F2</code> боковые.",
  airH:"Виртуальный эфир",airD:"Несущая, которую слышат оба радиочипа:",mhz:"МГц",dbm:"дБм",ctcss:"Гц CTCSS",dcsLbl:"DCS",txBtn:"Подать сигнал",clrBtn:"Очистить эфир",
  gpsH:"GPS (USART3 NMEA)",gpsOn:"Задать координаты",gpsOff:"Выкл GPS",
  wavH:"Звук на вход",wavD:"16-битный WAV в аудиовход приёмника (FT8, APRS, тоны):",wavOn:"Подать в рацию",wavOff:"Стоп",
  aoutH:"Звук передачи / писк",autoPlay:"Автовоспроизведение новых звуков",vspkLbl:"Вирт. динамик (тоны и шумодав BK4829)",
  u4H:"Консоль UART4",u4Send:"Отправить",u4Clr:"Очистить",
  dtmfRdsH:"DTMF / RDS / VOX",dtmfBtn:"Отпр. DTMF",voxBtn:"Задать Mic",rdsOn:"Задать RDS",rdsOff:"Сброс RDS",
  batH:"Аккумулятор и питание",batMvLbl:"мВ",batAutoLbl:"Просадка при TX",batSagLbl:"Просадка мВ",batDrainLbl:"Разряд мВ/с",batChgLbl:"Заряд",batCrateLbl:"Ток мВ/с",batMaxLbl:"Макс мВ",batApply:"Применить",
  tempLbl:"Темп.",tempSet:"Задать °C",recStart:"● Запись",recStop:"■ Стоп",faultPrefix:"СБОЙ CPU: ",
  knobL:"↺ -1",knobR:"↻ +1",ledTx:"TX",ledRx:"RX",blLbl:"Подсв.",dlPng:"Скачать PNG",dlSpi:"Скачать SPI",fastLbl:"Ускорение (4×)",
  rx:"приём",tx:"ПЕРЕДАЧА ",st:(v,sp)=>"вирт. время "+v.toFixed(1)+" с, скорость "+(sp*100).toFixed(0)+"% от реальной"}
};
const _qp=new URLSearchParams(location.search).get('lang');
let LANG=(_qp==='ru'||_qp==='en')?_qp:(localStorage.getItem('lang')||((navigator.language||'').toLowerCase().startsWith('ru')?'ru':'en'));
function applyLang(){const t=I18N[LANG];document.documentElement.lang=LANG;
 document.querySelectorAll('[data-i18n]').forEach(el=>{const k=el.getAttribute('data-i18n');if(t[k])el.textContent=t[k]});
 document.getElementById('knobL').textContent=t.knobL;document.getElementById('knobR').textContent=t.knobR;
 document.getElementById('hint').innerHTML=t.hint;document.getElementById('langBtn').textContent=LANG==='ru'?'EN':'RU'}
function toggleLang(){LANG=LANG==='ru'?'en':'ru';localStorage.setItem('lang',LANG);applyLang()}
applyLang();
let last=-1,lastU4='',lastAudio='',fastInit=false;function setFast(on){fetch('/fast?on='+(on?1:0),{method:'POST'})}async function tick(){try{const s=await (await fetch('/state')).json();const t=I18N[LANG];
 if(!fastInit&&typeof s.fast==='boolean'){document.getElementById('fastChk').checked=s.fast;fastInit=true}
 document.getElementById('st').textContent=t.st(s.vtime,s.speed);
 const tx=(s.radio||'').startsWith('TX');const rb=document.getElementById('rb');
 rb.textContent=tx?t.tx+(parseInt(s.radio.slice(3))/1e6).toFixed(4)+' '+t.mhz:t.rx;rb.className=tx?'tx':'';
 document.getElementById('txp').textContent=(s.txpower&&s.txpower!=='OFF')?s.txpower:'';
 if(s.power)document.getElementById('pw').textContent=s.power;
 if(s.battery)document.getElementById('batst').textContent=s.battery;
 if(s.temp)document.getElementById('tempst').textContent=s.temp;
 if(s.spi)document.getElementById('spiInfo').textContent='SPI: '+s.spi;
 const fb=document.getElementById('faultBox');
 if(s.fault&&s.fault.in_fault){const fl=(s.fault.hfsr_flags||[]).concat(s.fault.cfsr_flags||[]).join(', ');
  fb.textContent=t.faultPrefix+s.fault.exception+(fl?' ['+fl+']':'')+' PC='+(s.fault.faulting_pc||s.fault.pc);
  const a=document.createElement('a');a.href='/crash';a.target='_blank';a.textContent='JSON';fb.appendChild(a);fb.style.display='block'}
 else{fb.style.display='none'}
 isRec=!!s.recording;const rbBtn=document.getElementById('recBtn');
 rbBtn.textContent=isRec?t.recStop:t.recStart;rbBtn.classList.toggle('rec-on',isRec);
 const rdl=document.getElementById('recDl');const rc=s.recorded_steps||0;
 rdl.style.display=rc>0?'inline-block':'none';
 if(rc>0)document.getElementById('recDlBtn').textContent='JSON ('+rc+')';
 updateSpk(s.speaker||'');
 if(s.indicators){const m=/RED=(\\d) GREEN=(\\d) BL=(\\d+) KEYBL=(\\d+)/.exec(s.indicators);
  if(m){document.getElementById('ledR').classList.toggle('on',m[1]==='1');
   document.getElementById('ledG').classList.toggle('on',m[2]==='1');
   const bl=parseInt(m[3],10);document.getElementById('blPct').textContent=t.blLbl+' '+bl+'% / K '+m[4]+'%';
   document.getElementById('lcd').style.opacity=(bl===0)?'0.55':'1'}}
 if(Array.isArray(s.audio_out)&&s.audio_out.length>0){const newest=s.audio_out[s.audio_out.length-1];
  if(newest!==lastAudio){lastAudio=newest;document.getElementById('acnt').textContent='('+newest+', '+s.audio_out.length+')';
   const ap=document.getElementById('aplay');ap.src='/audio-out/'+newest;if(document.getElementById('autoPlay').checked)ap.play().catch(()=>{})}}
 if(typeof s.uart4==='string'&&s.uart4!==lastU4){lastU4=s.uart4;const log=document.getElementById('u4log');log.textContent=s.uart4;log.scrollTop=log.scrollHeight}
 if(s.frame!=last){last=s.frame;document.getElementById('lcd').src='/lcd.png?'+s.frame}}catch(e){}setTimeout(tick,300)}tick();
</script></body></html>"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--spi")
    ap.add_argument("--name", default="webui")
    ap.add_argument("--host", default="127.0.0.1", help="bind host (use 0.0.0.0 in Docker/LAN)")
    ap.add_argument("--port", type=int, default=8950, help="web page port")
    ap.add_argument("--monitor", type=int, default=1350, help="Renode monitor TCP port")
    ap.add_argument("--slice", type=float, default=0.1, help="virtual seconds per frame")
    ap.add_argument("--flash", choices=["w25q128", "zbit4m"], default="w25q128", help="SPI flash profile")
    ap.add_argument("--boot", action="store_true", help="start from the stock bootloader at 0x08000000")
    ap.add_argument("--fast", action="store_true", help="scale CPU PerformanceInMips to 0.25x (3-4x faster)")
    ap.add_argument("--uart4-port", type=int, default=0, help="expose UART4 (CPS/CHIRP/KISS) on TCP port")
    ap.add_argument("--bt-port", type=int, default=0, help="expose USART1 (Bluetooth) on TCP port")
    a = ap.parse_args()

    argv = [a.image, "--name", a.name, "--serve", str(a.monitor), "--flash", a.flash]
    if a.spi:
        argv += ["--spi", a.spi]
    if a.boot:
        argv += ["--boot"]
    if a.fast:
        argv += ["--fast"]
    if a.uart4_port:
        argv += ["--uart4-port", str(a.uart4_port)]
    if a.bt_port:
        argv += ["--bt-port", str(a.bt_port)]
    proc = run.main(argv)
    out = os.path.join(HERE, "out", a.name)
    mon = Monitor(a.monitor)
    emu = Emu(mon, out, a.slice, uart4_external=bool(a.uart4_port), fast=a.fast)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *x):
            pass

        def _send(self, code, ctype, body, extra_headers=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path_only = self.path.split("?", 1)[0]
            if path_only == "/":
                self._send(200, "text/html; charset=utf-8", PAGE.encode())
            elif path_only == "/lcd.png":
                hdrs = {"Content-Disposition": 'attachment; filename="rt950_lcd.png"'} if "download=1" in self.path else None
                with emu.lock:
                    self._send(200, "image/png", emu.png, extra_headers=hdrs)
            elif path_only == "/spi-dump":
                try:
                    data = emu.dump_spi_bytes()
                    self._send(200, "application/octet-stream", data,
                               extra_headers={"Content-Disposition": 'attachment; filename="spi_live.img"'})
                except Exception as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
            elif path_only == "/state":
                rec_st = emu.recorder.status()
                self._send(200, "application/json",
                           json.dumps({"vtime": emu.vtime, "speed": emu.speed, "frame": emu.frame,
                                       "radio": emu.radio, "power": emu.power, "indicators": emu.indicators,
                                       "txpower": emu.txpower, "speaker": emu.speaker, "battery": emu.battery,
                                       "temp": emu.temp, "fault": emu.fault,
                                       "recording": rec_st["recording"], "recorded_steps": rec_st["steps"],
                                       "spi": emu.spi_summary, "fast": emu.fast,
                                       "uart4": emu.get_uart4(), "audio_out": emu.list_audio_out()}).encode())
            elif path_only == "/crash":
                try:
                    rep = emu.inspect_crash()
                    self._send(200, "application/json", json.dumps(rep, indent=2).encode("utf-8"))
                except Exception as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
            elif path_only == "/record.json":
                hdrs = {"Content-Disposition": 'attachment; filename="rt950_scenario.json"'} if "download=1" in self.path else None
                body = (json.dumps(emu.recorder.to_dict(), indent=2) + "\n").encode("utf-8")
                self._send(200, "application/json", body, extra_headers=hdrs)
            elif path_only == "/audio-out":
                self._send(200, "application/json", json.dumps(emu.list_audio_out()).encode())
            elif path_only.startswith("/audio-out/"):
                name = path_only[len("/audio-out/"):]
                if not re.fullmatch(r"play_\d+\.wav", name):
                    self._send(400, "text/plain", b"bad name")
                    return
                fp = os.path.join(out, name)
                if not os.path.isfile(fp) or os.path.getsize(fp) < 44:
                    self._send(404, "text/plain", b"not found")
                    return
                with open(fp, "rb") as f:
                    data = f.read()
                if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
                    self._send(404, "text/plain", b"not ready")
                    return
                self._send(200, "audio/wav", data)
            elif path_only == "/uart4":
                self._send(200, "text/plain; charset=utf-8", emu.get_uart4().encode("utf-8"))
            else:
                self._send(404, "text/plain", b"not found")

        def do_POST(self):
            from urllib.parse import parse_qs, urlparse
            u = urlparse(self.path)
            if u.path == "/fast":
                q = parse_qs(u.query)
                on = q.get("on", ["0"])[0].strip().lower() in ("1", "true", "yes")
                emu.fast = on
                emu.key("CMD", "crm MipsScale %s" % ("0.25" if on else "1.0"))
                self._send(200, "application/json", json.dumps({"fast": emu.fast}).encode("utf-8"))
                return
            if u.path == "/record":
                q = parse_qs(u.query)
                action = q.get("action", [""])[0].strip().lower()
                if action == "start":
                    emu.recorder.start(emu.vtime, q.get("name", ["recorded_scenario"])[0])
                elif action == "stop":
                    emu.recorder.stop(emu.vtime)
                elif action == "clear":
                    emu.recorder.clear()
                else:
                    self._send(400, "text/plain", b"bad record action")
                    return
                self._send(200, "application/json", json.dumps(emu.recorder.status()).encode("utf-8"))
                return
            if u.path == "/temp":
                q = parse_qs(u.query)
                try:
                    c = float(q["c"][0])
                    if c < -40.0 or c > 125.0:
                        raise ValueError("temp out of range")
                except (KeyError, ValueError):
                    self._send(400, "text/plain", b"bad temp")
                    return
                emu.key("CMD", "adc1 TempC %s" % c)
                emu.recorder.record(emu.vtime, {"op": "adc_temp", "celsius": c})
                self._send(200, "text/plain", b"ok")
                return
            if u.path == "/battery":
                q = parse_qs(u.query)
                cmds = []
                rec = {"op": "battery_dynamic", "enable": True}
                try:
                    if "mv" in q and q["mv"][0] != "":
                        mv = int(q["mv"][0])
                        if mv < 4500 or mv > 10000:
                            raise ValueError("mv out of range")
                        cmds.append("adc1 BatteryMv %d" % mv)
                        rec["base_mv"] = mv
                    if "sag" in q and q["sag"][0] != "":
                        sag = int(q["sag"][0])
                        if sag < 0 or sag > 3000:
                            raise ValueError("sag out of range")
                        cmds.append("adc1 BatterySagMv %d" % sag)
                        rec["sag_mv"] = sag
                    if "drain" in q and q["drain"][0] != "":
                        drain = float(q["drain"][0])
                        if drain < 0 or drain > 500:
                            raise ValueError("drain out of range")
                        cmds.append("adc1 BatteryDrainMvPerSec %s" % drain)
                        rec["drain_mv_per_sec"] = drain
                    if "chg" in q:
                        cv = q["chg"][0].strip().lower()
                        if cv not in ("0", "1", "true", "false"):
                            raise ValueError("bad chg")
                        chg_on = cv in ("1", "true")
                        cmds.append("adc1 BatteryCharge %s" % ("true" if chg_on else "false"))
                        rec["charge"] = chg_on
                    if "crate" in q and q["crate"][0] != "":
                        crate = float(q["crate"][0])
                        if crate < 0 or crate > 500:
                            raise ValueError("crate out of range")
                        cmds.append("adc1 ChargeRateMvPerSec %s" % crate)
                        rec["charge_mv_per_sec"] = crate
                    if "max" in q and q["max"][0] != "":
                        maxmv = int(q["max"][0])
                        if maxmv < 5000 or maxmv > 9000:
                            raise ValueError("max out of range")
                        cmds.append("adc1 BatteryMaxMv %d" % maxmv)
                        rec["max_mv"] = maxmv
                    if "auto" in q:
                        av = q["auto"][0].strip().lower()
                        if av not in ("0", "1", "true", "false"):
                            raise ValueError("bad auto")
                        auto_on = av in ("1", "true")
                        cmds.append("adc1 BatteryAuto %s" % ("true" if auto_on else "false"))
                        rec["enable"] = auto_on
                except ValueError:
                    self._send(400, "text/plain", b"bad battery params")
                    return
                for c in cmds:
                    emu.key("CMD", c)
                emu.recorder.record(emu.vtime, rec)
                self._send(200, "text/plain", b"ok")
                return
            if u.path == "/dcs":
                q = parse_qs(u.query)
                try:
                    hz = int(q["hz"][0])
                    dbm = float(q.get("dbm", ["-73"])[0])
                    code = q["code"][0].strip()
                except (KeyError, ValueError):
                    self._send(400, "text/plain", b"bad dcs params")
                    return
                if hz <= 0 or not re.fullmatch(r"[0-9A-Fa-fxXDINR]+", code):
                    self._send(400, "text/plain", b"bad dcs params")
                    return
                emu.key("CMD", 'bk0 SignalDcs %d %s "%s"' % (hz, dbm, code))
                emu.recorder.record(emu.vtime, {"op": "signal_dcs", "mhz": round(hz / 1e6, 6), "dbm": dbm, "dcs": code})
                self._send(200, "text/plain", b"ok")
                return
            if u.path == "/vox":
                q = parse_qs(u.query)
                try:
                    amp = max(0, min(2047, int(q.get("amp", ["0"])[0])))
                except ValueError:
                    self._send(400, "text/plain", b"bad vox amp")
                    return
                emu.key("CMD", "bk0 MicLevel %d" % amp)
                emu.key("CMD", "adc1 Channel 0 %d" % max(32, amp))      # PA0: what stock and Ferrite listen to
                emu.recorder.record(emu.vtime, {"op": "mic_level", "amplitude": amp})
                self._send(200, "text/plain", b"ok")
                return
            if u.path == "/knob":
                q = parse_qs(u.query)
                try:
                    steps = int(q.get("steps", ["0"])[0])
                except ValueError:
                    self._send(400, "text/plain", b"bad steps")
                    return
                if steps == 0 or abs(steps) > 20:
                    self._send(400, "text/plain", b"steps must be -20..20 and non-zero")
                    return
                emu.key("CMD", "board Knob %d" % steps)
                emu.recorder.record(emu.vtime, {"op": "knob", "steps": steps})
                self._send(200, "text/plain", b"ok")
                return
            if u.path == "/uart4":
                q = parse_qs(u.query)
                if "clear" in q:
                    emu.clear_uart4()
                    self._send(200, "text/plain", b"ok")
                    return
                raw_text = q.get("text", [""])[0]
                nl = q.get("nl", ["1"])[0] != "0"
                emu.recorder.record(emu.vtime, {"op": "uart_write", "text": raw_text, "newline": nl})
                text = raw_text + ("\r" if nl else "")
                for ch in text:
                    emu.key("CMD", "sysbus.usart4 WriteChar %d" % ord(ch))
                self._send(200, "text/plain", b"ok")
                return
            if u.path == "/dtmf":
                q = parse_qs(u.query)
                digits = q.get("digits", [""])[0]
                if not digits or not re.fullmatch(r"[0-9A-Da-d*# \-]+", digits):
                    self._send(400, "text/plain", b"bad dtmf digits")
                    return
                emu.key("CMD", 'bk0 SendDtmf "%s"' % digits)
                self._send(200, "text/plain", b"ok")
                return
            if u.path == "/rds":
                q = parse_qs(u.query)
                if "clear" in q:
                    emu.key("CMD", "si RdsClear")
                    self._send(200, "text/plain", b"ok")
                    return
                ps = q.get("ps", [""])[0].replace('"', "").replace("\r", "").replace("\n", "")
                rt = q.get("rt", [""])[0].replace('"', "").replace("\r", "").replace("\n", "")
                if ps:
                    emu.key("CMD", 'si Rds "%s"' % ps[:8])
                if rt:
                    emu.key("CMD", 'si RdsText "%s"' % rt[:64])
                self._send(200, "text/plain", b"ok")
                return
            if self.path.startswith("/audio?"):
                q = parse_qs(u.query)
                path = q.get("path", [""])[0].replace("\\", "/")
                if path and os.path.isfile(path):
                    emu.key("CMD", "adc1 Stream @%s" % path)
                    self._send(200, "text/plain", b"ok")
                elif "stop" in q:
                    emu.key("CMD", "adc1 StreamStop")
                    self._send(200, "text/plain", b"ok")
                else:
                    self._send(400, "text/plain", b"no such file")
                return
            if self.path.startswith("/gps?"):
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                if "off" in q:
                    emu.key("CMD", "gps Enabled false")
                    self._send(200, "text/plain", b"ok")
                    return
                try:
                    lat = float(q["lat"][0])
                    lon = float(q["lon"][0])
                    alt = float(q.get("alt", ["150"])[0])
                except (KeyError, ValueError):
                    self._send(400, "text/plain", b"bad gps params")
                    return
                emu.key("CMD", "gps Fix %s %s %s" % (lat, lon, alt))
                if q.get("force", ["0"])[0] == "1":
                    emu.key("CMD", "gps ForcePower true")
                emu.key("CMD", "gps SendNow")
                emu.recorder.record(emu.vtime, {"op": "gps_fix", "lat": lat, "lon": lon, "alt": alt})
                self._send(200, "text/plain", b"ok")
                return
            m = re.match(r"/signal\?hz=(\d+)&dbm=(-?\d+(?:\.\d+)?)(?:&tone=(\d+(?:\.\d+)?))?$", self.path)
            if m:
                hz, dbm = int(m.group(1)), float(m.group(2))
                tone = float(m.group(3)) if m.group(3) else 0.0
                if hz:
                    cmd = "bk0 SignalTone %d %s %s" % (hz, dbm, tone) if tone > 0 else "bk0 Signal %d %s" % (hz, dbm)
                    emu.recorder.record(emu.vtime, {"op": "signal", "mhz": round(hz / 1e6, 6), "dbm": dbm, "ctcss_hz": tone})
                else:
                    cmd = "bk0 Clear"
                    emu.recorder.record(emu.vtime, {"op": "clear_air"})
                emu.key("CMD", cmd)
                self._send(200, "text/plain", b"ok")
                return
            m = re.match(r"/key\?k=(\w+)&d=([012])", self.path)
            if m and (m.group(1) in MATRIX or m.group(1) in PINS):
                key_name, d = m.group(1), m.group(2)
                emu.key(key_name, "tap" if d == "2" else d == "1")
                if d == "2":
                    emu.recorder.record(emu.vtime, {"op": "press", "key": key_name, "ms": 150})
                else:
                    emu.recorder.record(emu.vtime, {"op": "hold", "key": key_name, "down": d == "1"})
                self._send(200, "text/plain", b"ok")
            else:
                self._send(400, "text/plain", b"bad key")

    srv = ThreadingHTTPServer((a.host, a.port), H)
    print("open http://%s:%d  (Ctrl+C to stop)" % (a.host, a.port))
    if os.name != "nt":                                      # as in start.py
        import signal
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, lambda *x: sys.exit(0))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        emu.close()
        try:
            mon.do("quit")
        except (Exception, SystemExit):         # the monitor closes the line in answer
            pass
        proc.terminate()


if __name__ == "__main__":
    main()
