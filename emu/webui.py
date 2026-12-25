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
import argparse, json, os, queue, re, shutil, socket, struct, sys, threading, time, zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, HERE)
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
import run  # noqa: E402
import crash_report  # noqa: E402
import report  # noqa: E402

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
                time.sleep(0.1)
        self.buf = b""
        time.sleep(0.1)
        self.s.send(b"\n")
        self._until_prompt()
        # Renode prints one more prompt after the start-up script; left in the buffer it would make every later
        # do() return the previous command's answer. Drain until the line is quiet.
        self.s.settimeout(0.2)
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

    def do_many(self, lines):
        """Several commands as one line, their answers as a list: each line sent costs about 12 ms whatever is in it."""
        res = [[]]
        for x in self.do('; echo "~~"; '.join(lines)).split("\n"):
            if x.strip() == "~~":
                res.append([])
            else:
                res[-1].append(x)
        if len(res) != len(lines):               # a command failed and ended the line
            raise RuntimeError("monitor: " + " / ".join(x for r in res for x in r)[-300:])
        return ["\n".join(r).strip().strip('"') for r in res]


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
        self.history = []                    # the same since the start, always kept, for the problem report
        self.history_vtime = 0.0

    def start(self, vtime, name="recorded_scenario"):
        with self.lock:
            self.name = (name or "recorded_scenario").strip() or "recorded_scenario"
            self.steps = []
            self.active = True
            self.last_vtime = float(vtime)

    def record(self, vtime, step):
        with self.lock:
            if len(self.history) < 4000:
                dt = round(float(vtime) - self.history_vtime, 2)
                if dt >= 0.05:
                    self.history.append({"op": "run_for", "seconds": dt})
                    self.history_vtime = float(vtime)
                self.history.append(dict(step))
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


class Keeper:
    """The radio's flash on the disk: what the firmware saved is there the next time (--keep FILE)."""
    QUIET, LONGEST = 2.0, 30.0       # seconds: after the last write, or after the first one not saved yet

    def __init__(self, path):
        self.path = path
        self.first = os.path.join(os.path.dirname(path), "spi.first.img")   # as it was before the first change; empty: there was none
        self.saved = self.seen = (0, 0)
        self.since = self.last = 0.0

    def look(self, summary, now):
        """The flash model's counters -> is it time to save?"""
        m = re.search(r"programBytes=(\d+) erases=(\d+)", summary)
        if m and (int(m[1]), int(m[2])) != self.seen:
            if self.seen == self.saved:
                self.since = now
            self.seen, self.last = (int(m[1]), int(m[2])), now
        return self.seen != self.saved and (now - self.last >= self.QUIET or now - self.since >= self.LONGEST)

    def take(self, part):
        """A finished dump becomes the radio's flash"""
        if os.path.getsize(part) not in (4 << 20, 16 << 20):
            return
        if not os.path.exists(self.first):
            if os.path.exists(self.path):
                shutil.copyfile(self.path, self.first)
            else:
                open(self.first, "wb").close()
        os.replace(part, self.path)
        self.saved = self.seen


class Emu:
    def __init__(self, mon, out, slice_s, uart4_external=False, fast=False, keep=""):
        self.mon, self.out, self.slice = mon, out, slice_s
        self.keeper = Keeper(os.path.abspath(keep)) if keep else None
        self.q = queue.Queue()
        self.png = b""
        self.frame = 0
        self.picture = 0             # grows when the screen changes
        self.vtime = 0.0
        self.speed = 0.0
        self.radio = ""
        self.tuned = 0
        self.stopped = False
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

    def keep_flash(self, now=False):
        """Save the radio's flash when the firmware has changed it and is done with it (or right now)"""
        if self.keeper is None:
            return
        if now:
            self.spi_summary = self.mon.do("spi2.spiFlash Summary").strip().strip('"')
        due = self.keeper.look(self.spi_summary, time.time())
        if due or (now and self.keeper.seen != self.keeper.saved):
            part = os.path.join(self.out, "spi_keep.img")
            self.mon.do('spi2.spiFlash Dump "%s"' % part.replace("\\", "/"))
            try:
                self.keeper.take(part)
            except OSError as e:
                print("the radio's memory was not saved: %s" % e, flush=True)
                self.keeper.last = self.keeper.since = time.time()

    def ask(self, lines, seconds=5):
        """Answers of the monitor to several lines, or None when the emulator does not answer (it may be what is broken)."""
        if self.stopped:
            return None
        box, ev = {}, threading.Event()
        self.q.put(("ASK", (lines, box, ev)))
        return box.get("r") if ev.wait(timeout=seconds) else None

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
        elif name == "ASK":
            lines, box, ev = down
            try:
                box["r"] = [self.mon.do(x).strip().strip('"') for x in lines]
            finally:
                ev.set()
        elif name == "SPI_DUMP":
            path, ev = down
            try:
                self.mon.do('spi2.spiFlash Dump "%s"' % path.replace("\\", "/"))
            finally:
                ev.set()
        elif name == "KEEP":
            try:
                self.keep_flash(True)
            finally:
                down.set()
        elif name in MATRIX and down == "tap":    # a short press, 150 ms of virtual time (/key?d=2)
            self.mon.do('keypad Press "%s" 150' % name)
        elif name in MATRIX:
            self.mon.do('keypad Hold "%s" %s' % (name, "true" if down else "false"))
        elif name in PINS:
            self.mon.do('board Set "%s" %s' % (PINS[name], "false" if down else "true"))

    def loop(self):
        try:
            self.run_slices()
        except (Exception, SystemExit) as e:        # Renode is gone: the page must say so, not freeze
            print("the emulator stopped: %s" % e, flush=True)
        self.stopped = True

    def run_slices(self):
        due, seen = time.time(), None
        while True:
            while not self.q.empty():
                self.apply(*self.q.get())
            t0 = time.time()
            (_, _, self.radio, hz, self.power, self.indicators, self.txpower, self.speaker, self.battery) = self.mon.do_many([
                'emulation RunFor "%s"' % self.slice, "lcd Screenshot @%s" % self.ppm.replace(" ", "\\ "), "bk0 Radio", "bk0 TunedHz",
                "board Power", "board Indicators", "bk0 RadioPower", "bk0 SpeakerState", "adc1 BatteryStatus"])
            self.vtime += self.slice
            self.tuned = int(hz, 0) if re.fullmatch(r"\d+|0x[0-9A-Fa-f]+", hz) else 0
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
                self.keep_flash()
            try:
                with open(self.ppm, "rb") as f:
                    ppm = f.read()
                png = self.png if ppm == seen else ppm_to_png(ppm)
                seen = ppm
                with self.lock:
                    self.picture += png is not self.png
                    self.png, self.frame = png, self.frame + 1
            except Exception:
                pass
            took = time.time() - t0
            self.speed += (min(1.0, self.slice / max(took, 1e-3)) - self.speed) * 0.2
            due = max(due + self.slice, time.time() - 0.3)  # never faster than the radio itself; a short delay is caught up
            ahead = due - time.time()
            if ahead > 0:
                time.sleep(ahead)


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>RT-950 Pro emulator</title><style>
*{box-sizing:border-box}
body{background:#1b1d21;color:#ddd;font:14px system-ui,sans-serif;display:flex;flex-wrap:wrap;gap:20px 28px;margin:0;padding:14px 20px}
.radio{background:#2a2d33;border-radius:18px;padding:12px 18px 14px;box-shadow:0 6px 24px #0008;align-self:flex-start;position:sticky;top:14px;
--h:max(280px,min(640px,calc(100vh - 372px)));width:calc(max(300px,var(--h)*.75) + 36px)}
.leds{display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;font-size:12px;color:#9aa}
.ledgrp{display:flex;align-items:center;gap:12px}.ledrow{display:flex;align-items:center;gap:5px}
.led{width:11px;height:11px;border-radius:50%;background:#3a3d42;box-shadow:inset 0 1px 2px #0008;display:inline-block}
.led.r.on{background:#ff3b30;box-shadow:0 0 8px #ff3b30,0 0 14px #ff3b3088}
.led.g.on{background:#34c759;box-shadow:0 0 8px #34c759,0 0 14px #34c75988}
#lcd{display:block;height:var(--h);width:calc(var(--h)*.75);margin:0 auto;border:3px solid #111;border-radius:6px;background:#000;transition:opacity .2s}
.keys{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-top:10px}
button,.btn{background:#3a3e46;color:#eee;border:0;border-radius:8px;padding:8px 10px;font:inherit;cursor:pointer;user-select:none;-webkit-user-select:none;text-decoration:none;display:inline-block}
button:hover,.btn:hover{background:#474c56}
button:active,button.on{background:#6a8cff;color:#fff}
button:focus-visible,.btn:focus-visible,summary:focus-visible,input:focus-visible,textarea:focus-visible{outline:2px solid #6a8cff;outline-offset:1px}
.radio button{padding:8px 4px;font-size:15px;touch-action:none;-webkit-touch-callout:none}
button.rec-on{background:#c33;color:#fff;font-weight:bold}
.side,.knob{display:flex;gap:6px;margin-top:8px}.side button{flex:1;background:#4a3a3a}.side button.on{background:#c33}
.knob button{flex:1;background:#35404a}
.info{flex:1 1 320px;max-width:470px;min-width:0;line-height:1.5}
.top{display:flex;justify-content:space-between;align-items:center;gap:8px}
h3{margin:0}h4{margin:18px 0 4px}p{margin:6px 0}
.row{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:6px 0}
.sm{font-size:12px;color:#9aa}.small{padding:4px 10px;font-size:12px}
textarea,input:not([type=checkbox]){background:#111418;color:#eee;border:1px solid #4a4f58;border-radius:6px;padding:6px 8px;font:inherit;max-width:100%}
#rb{padding:4px 8px;border-radius:6px;background:#2a3a2a;display:inline-block}#rb.tx{background:#c33;color:#fff;font-weight:bold}
code{background:#333;padding:1px 4px;border-radius:3px}
#note,#faultBox{display:none;margin:8px 0;padding:8px 10px;border-radius:6px;background:#5a1f1f;border:1px solid #ff453a;color:#ffd8d6}
#note.ok{background:#1f3a28;border-color:#34c759;color:#d6ffe0}
#faultBox a{color:#fff;font-weight:bold;margin-left:6px}
#drop{border:2px dashed #4a4f58;border-radius:8px;padding:10px;display:block;cursor:pointer;text-align:center}#drop.over,#drop:hover{border-color:#6a8cff}
#u4log{max-height:140px;overflow:auto;background:#111;color:#9ee6a0;padding:8px;border-radius:6px;font:12px/1.35 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-all;margin:6px 0;min-height:32px}
details{margin-top:10px;background:#24272c;border-radius:8px;padding:6px 10px}summary{cursor:pointer;font-weight:bold}
@media(max-width:760px){body{padding:8px;gap:10px}.radio{position:static;width:100%;padding:10px;--h:min(calc(133vw - 60px),max(280px,calc(100vh - 350px)))}.info{padding:0 6px;max-width:none}}
</style></head><body><div class="radio">
<div class="leds"><div class="ledgrp"><span class="ledrow"><span class="led r" id="ledR"></span><span data-i18n="ledTx">TX</span></span><span class="ledrow"><span class="led g" id="ledG"></span><span data-i18n="ledRx">RX</span></span></div><span id="blPct">BL --%</span></div>
<img id="lcd" alt="LCD" draggable="false">
<div class="keys" id="keys"></div><div class="side" id="side"></div>
<div class="knob"><button id="knobL" onclick="knob(-1)">↺ -1</button><button id="knobR" onclick="knob(1)">↻ +1</button></div></div>
<div class="info"><div class="top"><h3 data-i18n="title">RT-950 Pro emulator</h3><span><a id="home" class="btn small" style="display:none" data-i18n="home">Another firmware</a> <button id="langBtn" class="small" onclick="toggleLang()">RU</button></span></div>
<div id="note" role="status"></div><div id="faultBox"></div>
<div class="row"><span id="rb">receiving</span><span id="txp" style="font-size:12px;color:#ffb86c"></span></div><div id="st" class="sm">starting…</div>
<div class="row"><a href="/lcd.png?download=1" download="rt950_lcd.png" class="btn small" data-i18n="dlPng">Save the screen</a>
<label class="sm"><input type="checkbox" id="fastChk" onchange="setFast(this.checked)"> <span data-i18n="fastLbl">Fast (4×)</span></label>
<button class="small" id="repBtn" onclick="repShow()" aria-expanded="false" data-i18n="repBtn">Report a problem</button></div>
<div id="rep" style="display:none"><label for="repText" data-i18n="repAsk">What went wrong, and what did you expect?</label>
<textarea id="repText" rows="3" style="width:100%"></textarea>
<div class="row"><button onclick="repSave()" data-i18n="repSave">Save the report</button><a id="repGo" class="btn" target="_blank" rel="noopener" style="display:none" data-i18n="repGo">Write to the author on GitHub</a></div>
<div class="sm" id="repInfo" data-i18n="repInfo"></div></div>
<p id="hint" class="sm"></p>
<h4 data-i18n="airH">On the air</h4><div data-i18n="airD">A signal for the radio to hear:</div>
<div class="row"><input id="hz" value="146.520" size="9"> <span data-i18n="mhz">MHz</span> <input id="dbm" value="-70" size="4"> <span data-i18n="dbm">dBm</span></div>
<div class="row"><input id="tone" value="" size="5" placeholder="88.5"> <span data-i18n="ctcss">Hz CTCSS</span> <input id="dcs" value="" size="6" placeholder="023N"> <span data-i18n="dcsLbl">DCS</span></div>
<div class="row"><button onclick="sig(1)" data-i18n="txBtn">Transmit</button><button onclick="sig(0)" data-i18n="clrBtn">Clear the air</button></div>
<h4 data-i18n="wavH">Sound into the receiver</h4>
<label id="drop"><input type="file" id="wavf" accept="audio/*" style="display:none"><span data-i18n="wavD">Drop a sound file here or click: WAV, MP3, OGG (FT8, APRS, tones, speech)</span></label>
<div class="row"><span id="wavn" class="sm"></span><button id="wavStop" class="small" style="display:none" onclick="wavStop()" data-i18n="wavOff">Stop</button></div>
<h4 data-i18n="aoutH">Sound from the radio</h4>
<audio id="aplay" controls style="width:100%;height:32px"></audio>
<div class="sm"><label><input type="checkbox" id="autoPlay"> <span data-i18n="autoPlay">Play new sounds by themselves</span></label> <span id="acnt"></span></div>
<div class="sm"><label><input type="checkbox" id="vspk" onchange="toggleSpk()"> <span data-i18n="vspkLbl">Virtual speaker (tones and squelch noise)</span></label> <span id="spkst"></span></div>
<details><summary>GPS</summary>
<div class="row"><input id="glat" value="55.7558" size="8"> <span data-i18n="lat">lat</span> <input id="glon" value="37.6173" size="8"> <span data-i18n="lon">lon</span> <input id="galt" value="150" size="4"> <span data-i18n="m">m</span></div>
<div class="row"><button onclick="gps(1)" data-i18n="gpsOn">Set position</button><button onclick="gps(0)" data-i18n="gpsOff">GPS off</button></div></details>
<details><summary data-i18n="batH">Battery and temperature</summary>
<div id="batst" class="sm"></div>
<div class="row"><span data-i18n="batMvLbl">Voltage, mV</span> <input id="batmv" value="7800" size="5"><label><input type="checkbox" id="batauto"> <span data-i18n="batAutoLbl">sags on TX</span></label></div>
<div class="row"><span data-i18n="batSagLbl">Sag, mV</span> <input id="batsag" value="600" size="4"> <span data-i18n="batDrainLbl">Drain, mV/s</span> <input id="batdrain" value="0" size="4"></div>
<div class="row"><label><input type="checkbox" id="batchg"> <span data-i18n="batChgLbl">Charging</span></label> <span data-i18n="batCrateLbl">rate, mV/s</span> <input id="batcrate" value="0" size="4"> <span data-i18n="batMaxLbl">up to, mV</span> <input id="batmax" value="8400" size="5"></div>
<div class="row"><button onclick="setBat()" data-i18n="batApply">Apply</button></div>
<div class="row"><span data-i18n="tempLbl">Temperature</span> <input id="tempc" value="25" size="4"> °C <button onclick="setTemp()" data-i18n="batApply">Apply</button> <span id="tempst" class="sm"></span></div></details>
<details><summary data-i18n="dtmfRdsH">DTMF, RDS, microphone</summary>
<div class="row">DTMF <input id="dtmf" value="123#" size="10"> <button onclick="sendDtmf()" data-i18n="dtmfBtn">Send</button></div>
<div class="row"><span data-i18n="micLbl">Microphone level (VOX), 0-2047</span> <input id="vox" value="0" size="5"> <button onclick="setVox()" data-i18n="batApply">Apply</button></div>
<div class="row">RDS <input id="rdsps" value="UB3BIJ" size="9" maxlength="8"> <input id="rdsrt" value="RT-950 Pro" size="18"></div>
<div class="row"><button onclick="setRds(1)" data-i18n="rdsOn">Set RDS</button><button onclick="setRds(0)" data-i18n="rdsOff">Clear RDS</button></div></details>
<details><summary data-i18n="devH">For firmware developers</summary>
<div class="row"><button type="button" id="recBtn" class="small" onclick="toggleRec()">● Rec</button><a id="recDl" class="btn small" href="/record.json?download=1" download="rt950_scenario.json" style="display:none">JSON</a>
<a href="/spi-dump" download="spi_live.img" class="btn small" data-i18n="dlSpi">Save the SPI flash</a></div>
<div id="pw" class="sm"></div><div id="spiInfo" class="sm"></div>
<div style="margin-top:8px" data-i18n="u4H">Serial console (UART4)</div><pre id="u4log"></pre>
<div class="row"><input id="u4in" size="22" placeholder="help"> <button onclick="sendU4()" data-i18n="u4Send">Send</button><button onclick="clearU4()" data-i18n="u4Clr">Clear</button></div></details></div>
<script>
const L=[["MENU","MENU"],["UP","▲"],["DOWN","▼"],["EXIT","EXIT"],["LEFT","◀"],["RIGHT","▶"],["SLOT","A/B/C"],["VM","V/M"],
["1","1"],["2","2"],["3","3"],["STAR","*"],["4","4"],["5","5"],["6","6"],["0","0"],["7","7"],["8","8"],["9","9"],["HASH","#"]];
const S=[["SIDE1","SIDE 1"],["PTT","PTT"],["SIDE2","SIDE 2"]];
const $=id=>document.getElementById(id),val=id=>encodeURIComponent($(id).value.trim().replace(',','.')),num=(id,d)=>{const x=parseFloat($(id).value.replace(',','.'));return isNaN(x)?d:x};
let noteT=0;function note(text,ok){const n=$('note');n.textContent=text;n.className=ok?'ok':'';n.style.display=text?'block':'none';clearTimeout(noteT);if(text)noteT=setTimeout(()=>note(''),ok?3000:7000)}
async function send(url,body){try{const r=await fetch(url,{method:'POST',body});if(r.ok)return true;note(I18N[LANG].bad)}catch(e){}return false}
let hzMine=false;$('hz').addEventListener('input',()=>{hzMine=true});
async function sig(on){const hz=Math.round(num('hz',0)*1e6);if(on&&!(hz>0)){note(I18N[LANG].bad);return}
 const dcs=$('dcs').value.trim();
 const ok=on&&dcs?await send('/dcs?hz='+hz+'&dbm='+val('dbm')+'&code='+encodeURIComponent(dcs)):await send('/signal?hz='+(on?hz:0)+'&dbm='+num('dbm',-70)+'&tone='+num('tone',0));
 if(ok)note(on?I18N[LANG].airOn(hz/1e6):I18N[LANG].airOff,1)}
function setVox(){send('/vox?amp='+Math.round(num('vox',0)))}
function gps(on){send(on?'/gps?lat='+val('glat')+'&lon='+val('glon')+'&alt='+val('galt')+'&force=1':'/gps?off=1')}
function knob(steps){send('/knob?steps='+steps)}
function sendU4(){const el=$('u4in');const txt=el.value;if(!txt)return;send('/uart4?text='+encodeURIComponent(txt));el.value=''}
function clearU4(){send('/uart4?clear=1');$('u4log').textContent='';lastU4=''}
function sendDtmf(){send('/dtmf?digits='+encodeURIComponent($('dtmf').value))}
function setBat(){send('/battery?auto='+($('batauto').checked?1:0)+'&sag='+Math.round(num('batsag',0))+'&drain='+num('batdrain',0)+'&chg='+($('batchg').checked?1:0)
 +'&crate='+num('batcrate',0)+'&max='+Math.round(num('batmax',8400))+'&mv='+Math.round(num('batmv',7800)))}
function setTemp(){send('/temp?c='+num('tempc',25))}
function setFast(on){send('/fast?on='+(on?1:0))}
function repShow(){const b=$('rep'),on=b.style.display==='none';b.style.display=on?'':'none';$('repBtn').setAttribute('aria-expanded',on);if(on)$('repText').focus()}
// the file is only saved; what goes to GitHub is a text the user sees there and sends himself
async function repSave(){const t=I18N[LANG],text=$('repText').value.trim();if(!text){note(t.repEmpty);$('repText').focus();return}
 try{const r=await fetch('/report',{method:'POST',body:text});if(!r.ok)throw 0;const a=document.createElement('a');a.href=URL.createObjectURL(await r.blob());
  a.download='rt950-report.zip';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),60000);
  const line=decodeURIComponent(r.headers.get('X-Report-Line')||'');
  $('repGo').href='https://github.com/ARKIVE-SU/ub3bij-rt950-emulator/issues/new?title='+encodeURIComponent(text.split('\n')[0].slice(0,80))+'&body='+encodeURIComponent(text+'\n\n'+line+'\n\n'+t.repAttach);
  $('repGo').style.display='';note(t.repDone,1)}catch(e){note(t.repBad)}}
let isRec=false;
function toggleRec(){send('/record?action='+(isRec?'stop':'start'))}
function setRds(on){send(on?'/rds?ps='+encodeURIComponent($('rdsps').value)+'&rt='+encodeURIComponent($('rdsrt').value):'/rds?clear=1')}
// any sound the browser can decode becomes a 16-bit mono WAV here, so the radio needs no path and no format
async function wavFile(f){if(!f)return;const t=I18N[LANG];$('wavn').textContent=t.wavBusy;
 try{const b=await new OfflineAudioContext(1,1,48000).decodeAudioData(await f.arrayBuffer());const n=Math.min(b.length,48000*600),ch=b.numberOfChannels;
  const v=new DataView(new ArrayBuffer(44+n*2)),str=(o,x)=>{for(let i=0;i<4;i++)v.setUint8(o+i,x.charCodeAt(i))},d=[];for(let c=0;c<ch;c++)d.push(b.getChannelData(c));
  str(0,'RIFF');v.setUint32(4,36+n*2,true);str(8,'WAVE');str(12,'fmt ');v.setUint32(16,16,true);v.setUint16(20,1,true);v.setUint16(22,1,true);
  v.setUint32(24,48000,true);v.setUint32(28,96000,true);v.setUint16(32,2,true);v.setUint16(34,16,true);str(36,'data');v.setUint32(40,n*2,true);
  for(let i=0;i<n;i++){let x=0;for(let c=0;c<ch;c++)x+=d[c][i];v.setInt16(44+i*2,Math.max(-1,Math.min(1,x/ch))*32767,true)}
  if(await send('/audio-in',v.buffer)){$('wavn').textContent=f.name+', '+(n/48000).toFixed(1)+' '+t.s;$('wavStop').style.display='';return}
  $('wavn').textContent=''}catch(e){$('wavn').textContent='';note(t.wavBad)}}
function wavStop(){send('/audio?stop=1');$('wavn').textContent='';$('wavStop').style.display='none'}
$('wavf').onchange=e=>{wavFile(e.target.files[0]);e.target.value=''};
const dz=$('drop');dz.ondragover=e=>{e.preventDefault();dz.classList.add('over')};dz.ondragleave=()=>dz.classList.remove('over');
dz.ondrop=e=>{e.preventDefault();dz.classList.remove('over');wavFile(e.dataTransfer.files[0])};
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
 const kv={};str.split(/\s+/).forEach(p=>{const i=p.indexOf('=');if(i>0)kv[p.slice(0,i)]=parseFloat(p.slice(i+1))});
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
document.querySelectorAll('input,textarea').forEach(i=>i.onkeydown=e=>{e.stopPropagation();if(i.id==='u4in'&&e.key==='Enter')sendU4()});
// a quick click is a tap (150 ms of virtual time); held past 400 ms it is held until released (long press)
const T={};function post(k,d){send('/key?k='+k+'&d='+d)}
function key(k,d){$('k_'+k)?.classList.toggle('on',!!d);if(k=='PTT'||k=='SIDE1'||k=='SIDE2'){post(k,d?1:0);return}
 if(d){T[k]=setTimeout(()=>{T[k]='held';post(k,1)},400)}
 else{if(T[k]==='held')post(k,0);else{clearTimeout(T[k]);post(k,2)}delete T[k]}}
function mk(box,list){for(const [k,t] of list){const b=document.createElement('button');b.textContent=t;b.id='k_'+k;
 const up=()=>{if(b.classList.contains('on'))key(k,0)};
 b.onpointerdown=e=>{if(e.button)return;b.setPointerCapture(e.pointerId);key(k,1)};b.onpointerup=b.onpointercancel=b.onlostpointercapture=up;b.oncontextmenu=e=>e.preventDefault();
 $(box).appendChild(b)}}
mk('keys',L);mk('side',S);
// by the place of the key, not its letter: V and [ work with a Russian layout too
const KB={Enter:'MENU',NumpadEnter:'MENU',Escape:'EXIT',Backspace:'EXIT',ArrowUp:'UP',ArrowDown:'DOWN',ArrowLeft:'LEFT',ArrowRight:'RIGHT',
KeyV:'VM',KeyS:'SLOT',NumpadMultiply:'STAR',Space:'PTT',F1:'SIDE1',F2:'SIDE2'};for(let i=0;i<10;i++)KB['Digit'+i]=KB['Numpad'+i]=''+i;
function which(e){if(e.key==='*')return'STAR';if(e.key==='#')return'HASH';if(e.shiftKey&&e.code==='Digit3')return'HASH';if(e.shiftKey&&e.code==='Digit8')return'STAR';return KB[e.code]}
const held={};document.onkeydown=e=>{if(e.ctrlKey||e.altKey||e.metaKey)return;
 if(e.target.closest&&e.target.closest('summary,a,audio,.info button')&&(e.code==='Space'||e.code==='Enter'))return;
 if(e.code==='BracketLeft'||e.code==='BracketRight'){e.preventDefault();knob(e.code==='BracketLeft'?-1:1);return}
 const k=which(e);if(!k)return;e.preventDefault();if(held[e.code]||e.repeat)return;held[e.code]=k;key(k,1)};
document.onkeyup=e=>{const k=held[e.code];if(!k)return;e.preventDefault();delete held[e.code];key(k,0)};
window.onblur=()=>{for(const c in held){key(held[c],0);delete held[c]}};
// after a mouse click the keyboard belongs to the radio again
document.addEventListener('click',e=>{const a=document.activeElement;if(e.detail&&a&&a.matches('button,a,summary,input[type=checkbox]'))a.blur()});
const I18N={
 en:{title:"RT-950 Pro emulator",home:"Another firmware",hint:"Press the buttons with the mouse or a finger, hold for a long press. Keyboard: <code>0-9 * #</code>, <code>Enter</code> MENU, <code>Esc</code> EXIT, arrows, <code>[</code> <code>]</code> knob, <code>V</code> V/M, <code>S</code> A/B/C, <code>Space</code> PTT, <code>F1</code> <code>F2</code> side keys.",
  airH:"On the air",airD:"A signal for the radio to hear:",mhz:"MHz",dbm:"dBm",ctcss:"Hz CTCSS",dcsLbl:"DCS",txBtn:"Transmit",clrBtn:"Clear the air",airOn:f=>"On the air: "+f+" MHz",airOff:"The air is empty",
  gpsOn:"Set position",gpsOff:"GPS off",lat:"lat",lon:"lon",m:"m",
  wavH:"Sound into the receiver",wavD:"Drop a sound file here or click: WAV, MP3, OGG (FT8, APRS, tones, speech)",wavOff:"Stop",wavBusy:"reading the file…",wavBad:"The browser cannot read this file as sound.",s:"s",
  aoutH:"Sound from the radio",autoPlay:"Play new sounds by themselves",vspkLbl:"Virtual speaker (tones and squelch noise)",
  u4H:"Serial console (UART4)",u4Send:"Send",u4Clr:"Clear",devH:"For firmware developers",
  dtmfRdsH:"DTMF, RDS, microphone",dtmfBtn:"Send",micLbl:"Microphone level (VOX), 0-2047",rdsOn:"Set RDS",rdsOff:"Clear RDS",
  batH:"Battery and temperature",batMvLbl:"Voltage, mV",batAutoLbl:"sags on TX",batSagLbl:"Sag, mV",batDrainLbl:"Drain, mV/s",batChgLbl:"Charging",batCrateLbl:"rate, mV/s",batMaxLbl:"up to, mV",batApply:"Apply",
  tempLbl:"Temperature",recStart:"● Record a scenario",recStop:"■ Stop",faultPrefix:"CPU FAULT: ",
  ledTx:"TX",ledRx:"RX",blLbl:"Backlight",dlPng:"Save the screen",dlSpi:"Save the SPI flash",fastLbl:"Fast (4×)",
  repBtn:"Report a problem",repAsk:"What went wrong, and what did you expect?",repSave:"Save the report",repGo:"Write to the author on GitHub",repEmpty:"Write a few words first: what went wrong?",
  repInfo:"Saves one file: your words, the screen, the buttons pressed, the versions and the emulator's warnings. No firmware and no radio memory inside. Nothing is sent by itself: attach the file to your message.",
  repDone:"Saved: rt950-report.zip",repBad:"The report could not be saved.",repAttach:"(Please attach the saved rt950-report.zip here.)",
  bad:"Not accepted: check the values.",dead:"The emulator has stopped. Start it again.",boot:"switching on…",
  rx:"receiving",tx:"TRANSMITTING ",st:(v,sp)=>"radio time "+v.toFixed(1)+" s, speed "+(sp*100).toFixed(0)+"%"},
 ru:{title:"Эмулятор RT-950 Pro",home:"Другая прошивка",hint:"Нажимайте кнопки мышью или пальцем, для долгого нажатия удерживайте. С клавиатуры: <code>0-9 * #</code>, <code>Enter</code> MENU, <code>Esc</code> EXIT, стрелки, <code>[</code> <code>]</code> ручка, <code>V</code> V/M, <code>S</code> A/B/C, <code>Пробел</code> PTT, <code>F1</code> <code>F2</code> боковые. Раскладка любая.",
  airH:"Эфир",airD:"Сигнал, который услышит рация:",mhz:"МГц",dbm:"дБм",ctcss:"Гц CTCSS",dcsLbl:"DCS",txBtn:"Подать сигнал",clrBtn:"Очистить эфир",airOn:f=>"В эфире: "+f+" МГц",airOff:"Эфир пуст",
  gpsOn:"Задать место",gpsOff:"Выключить GPS",lat:"широта",lon:"долгота",m:"м",
  wavH:"Звук в приёмник",wavD:"Перетащите звуковой файл или нажмите: WAV, MP3, OGG (FT8, APRS, тоны, речь)",wavOff:"Стоп",wavBusy:"читаю файл…",wavBad:"Браузер не смог прочитать этот файл как звук.",s:"с",
  aoutH:"Звук из рации",autoPlay:"Сразу проигрывать новые звуки",vspkLbl:"Виртуальный динамик (тоны и шум)",
  u4H:"Консоль рации (UART4)",u4Send:"Отправить",u4Clr:"Очистить",devH:"Для авторов прошивок",
  dtmfRdsH:"DTMF, RDS, микрофон",dtmfBtn:"Отправить",micLbl:"Уровень микрофона (VOX), 0-2047",rdsOn:"Задать RDS",rdsOff:"Убрать RDS",
  batH:"Аккумулятор и температура",batMvLbl:"Напряжение, мВ",batAutoLbl:"проседает на передаче",batSagLbl:"Просадка, мВ",batDrainLbl:"Разряд, мВ/с",batChgLbl:"Зарядка",batCrateLbl:"скорость, мВ/с",batMaxLbl:"до, мВ",batApply:"Применить",
  tempLbl:"Температура",recStart:"● Записать сценарий",recStop:"■ Стоп",faultPrefix:"СБОЙ ПРОЦЕССОРА: ",
  ledTx:"TX",ledRx:"RX",blLbl:"Подсветка",dlPng:"Сохранить экран",dlSpi:"Сохранить память SPI",fastLbl:"Ускорение (4×)",
  repBtn:"Сообщить о проблеме",repAsk:"Что пошло не так и что вы ожидали увидеть?",repSave:"Сохранить отчёт",repGo:"Написать автору на GitHub",repEmpty:"Сначала напишите пару слов: что пошло не так?",
  repInfo:"Сохранится один файл: ваши слова, снимок экрана, нажатые кнопки, версии и предупреждения эмулятора. Прошивки и памяти рации в нём нет. Сам он никуда не отправляется: приложите его к сообщению.",
  repDone:"Сохранено: rt950-report.zip",repBad:"Не удалось сохранить отчёт.",repAttach:"(Приложите сюда сохранённый файл rt950-report.zip.)",
  bad:"Не принято: проверьте значения.",dead:"Эмулятор остановился. Запустите его снова.",boot:"включается…",
  rx:"приём",tx:"ПЕРЕДАЧА ",st:(v,sp)=>"время рации "+v.toFixed(1)+" с, скорость "+(sp*100).toFixed(0)+"%"}
};
const _qp=new URLSearchParams(location.search).get('lang');
let LANG=(_qp==='ru'||_qp==='en')?_qp:(localStorage.getItem('lang')||((navigator.language||'').toLowerCase().startsWith('ru')?'ru':'en'));
function applyLang(){const t=I18N[LANG];document.documentElement.lang=LANG;
 document.querySelectorAll('[data-i18n]').forEach(el=>{const k=el.getAttribute('data-i18n');if(t[k])el.textContent=t[k]});
 $('hint').innerHTML=t.hint;$('langBtn').textContent=LANG==='ru'?'EN':'RU'}
function toggleLang(){LANG=LANG==='ru'?'en':'ru';localStorage.setItem('lang',LANG);applyLang()}
applyLang();
let last=-1,lastU4='',lastAudio='',fastInit=false,lost=0;async function tick(){const t=I18N[LANG];try{const s=await (await fetch('/state')).json();
 if(s.stopped)throw 0;if(lost>3)note('');lost=0;
 if(!fastInit){$('fastChk').checked=!!s.fast;if(s.home){$('home').href=s.home;$('home').style.display=''}fastInit=true}
 $('st').textContent=s.vtime<0.3?t.boot:t.st(s.vtime,s.speed);
 if(s.tuned>0&&!hzMine&&document.activeElement!==$('hz')&&!(s.radio||'').startsWith('TX'))$('hz').value=(s.tuned/1e6).toFixed(4);
 const tx=(s.radio||'').startsWith('TX'),rb=$('rb');
 rb.textContent=tx?t.tx+(parseInt(s.radio.slice(3))/1e6).toFixed(4)+' '+t.mhz:t.rx;rb.className=tx?'tx':'';
 $('txp').textContent=(s.txpower&&s.txpower!=='OFF')?s.txpower:'';
 if(s.power)$('pw').textContent=s.power;
 if(s.battery)$('batst').textContent=s.battery;
 if(s.temp)$('tempst').textContent=s.temp;
 if(s.spi)$('spiInfo').textContent='SPI: '+s.spi;
 const fb=$('faultBox');
 if(s.fault&&s.fault.in_fault){const fl=(s.fault.hfsr_flags||[]).concat(s.fault.cfsr_flags||[]).join(', ');
  fb.textContent=t.faultPrefix+s.fault.exception+(fl?' ['+fl+']':'')+' PC='+(s.fault.faulting_pc||s.fault.pc);
  const a=document.createElement('a');a.href='/crash';a.target='_blank';a.textContent='JSON';fb.appendChild(a);fb.style.display='block'}
 else{fb.style.display='none'}
 isRec=!!s.recording;$('recBtn').textContent=isRec?t.recStop:t.recStart;$('recBtn').classList.toggle('rec-on',isRec);
 const rc=s.recorded_steps||0;$('recDl').style.display=rc>0?'':'none';$('recDl').textContent='JSON ('+rc+')';
 updateSpk(s.speaker||'');
 if(s.indicators){const m=/RED=(\d) GREEN=(\d) BL=(\d+) KEYBL=(\d+)/.exec(s.indicators);
  if(m){$('ledR').classList.toggle('on',m[1]==='1');$('ledG').classList.toggle('on',m[2]==='1');
   const bl=parseInt(m[3],10);$('blPct').textContent=t.blLbl+' '+bl+'%';$('lcd').style.opacity=(bl===0)?'0.55':'1'}}
 if(Array.isArray(s.audio_out)&&s.audio_out.length>0){const newest=s.audio_out[s.audio_out.length-1];
  if(newest!==lastAudio){lastAudio=newest;$('acnt').textContent='('+s.audio_out.length+')';
   const ap=$('aplay');ap.src='/audio-out/'+newest;if($('autoPlay').checked)ap.play().catch(()=>{})}}
 if(typeof s.uart4==='string'&&s.uart4!==lastU4){lastU4=s.uart4;const log=$('u4log');log.textContent=s.uart4;log.scrollTop=log.scrollHeight}
 if(s.picture!=last&&s.picture>0){last=s.picture;$('lcd').src='/lcd.png?'+s.picture}}catch(e){if(++lost>3){note(t.dead);$('st').textContent=''}}setTimeout(tick,lost>3?2000:300)}tick();
</script></body></html>"""


def foreign(headers):
    """A page of another site must not press this radio's keys: its requests carry its own Origin."""
    origin = headers.get("Origin")
    return bool(origin) and origin.split("://", 1)[-1] != headers.get("Host", "")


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
    ap.add_argument("--keep", default="", metavar="FILE", help="save the radio's SPI flash there when the firmware changes it")
    ap.add_argument("--home", default="", help=argparse.SUPPRESS)       # the start page, for a link back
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
    out = os.path.join(HERE, "out", a.name)
    for fn in os.listdir(out) if os.path.isdir(out) else ():         # sounds of the last run are not this one's
        if re.fullmatch(r"play_\d+\.wav", fn):
            try:
                os.remove(os.path.join(out, fn))
            except OSError:
                pass
    run.long_session()
    proc = run.main(argv)
    mon = Monitor(a.monitor)
    emu = Emu(mon, out, a.slice, uart4_external=bool(a.uart4_port), fast=a.fast, keep=a.keep)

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
                           json.dumps({"vtime": emu.vtime, "speed": emu.speed, "frame": emu.frame, "picture": emu.picture,
                                       "radio": emu.radio, "tuned": emu.tuned, "stopped": emu.stopped, "home": a.home,
                                       "power": emu.power, "indicators": emu.indicators,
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
            from urllib.parse import parse_qs, quote, urlparse
            u = urlparse(self.path)
            if foreign(self.headers):
                self._send(403, "text/plain", b"another site")
                return
            if u.path == "/audio-in":
                n = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(n) if 44 < n <= 64 << 20 else b""
                if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
                    self._send(400, "text/plain", b"not a WAV file")
                    return
                path = os.path.join(out, "ui_audio.wav")
                with open(path, "wb") as f:
                    f.write(data)
                emu.key("CMD", 'adc1 Stream "%s"' % path.replace("\\", "/"))
                self._send(200, "text/plain", b"ok")
                return
            if u.path == "/report":
                n = int(self.headers.get("Content-Length") or 0)
                words = self.rfile.read(n).decode("utf-8", errors="replace") if 0 < n <= 20000 else ""
                if not words.strip():
                    self._send(400, "text/plain", b"no words")
                    return
                asked = emu.ask(["lcd Info", "fastBus Status", "crm Clocks", "idle Status"]) or ["(the emulator does not answer)", "", "", ""]
                facts = [("radio time", "%.1f s" % emu.vtime), ("speed", "%d%%" % round(emu.speed * 100)), ("stopped", "yes" if emu.stopped else ""),
                         ("radio", emu.radio), ("tuned", "%d Hz" % emu.tuned if emu.tuned else ""), ("power", emu.power), ("lights", emu.indicators),
                         ("transmitter", emu.txpower), ("speaker", emu.speaker), ("battery", emu.battery), ("temperature", emu.temp),
                         ("flash", emu.spi_summary)] + list(zip(("display", "bus", "clocks", "idle"), asked))
                spi = a.spi or os.path.join(os.path.dirname(os.path.abspath(a.image)), "spi.img")
                with emu.lock:
                    screen = emu.png
                with emu.recorder.lock:
                    steps = list(emu.recorder.history)
                body = report.make(words, a.image, spi, screen, steps, facts, emu.fault, os.path.join(out, "renode.log"), self.headers.get("User-Agent", ""))
                line = "Emulator %s, firmware %s" % (run.VERSION, report.firmware_line(a.image))
                self._send(200, "application/zip", body, extra_headers={"X-Report-Line": quote(line),
                           "Content-Disposition": 'attachment; filename="rt950-report.zip"'})
                return
            if u.path == "/keep":                            # the start page, before it stops this radio
                done = threading.Event()
                if not emu.stopped:
                    emu.key("KEEP", done)
                    done.wait(5)
                self._send(200, "text/plain", b"ok")
                return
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
                    emu.key("CMD", 'adc1 Stream "%s"' % path)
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
