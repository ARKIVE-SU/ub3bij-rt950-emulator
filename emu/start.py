#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Start page: drop a firmware file into the browser and see the radio.

    python emu/start.py [--port 8950] [--no-browser]

Takes .BTF, .FFW or a plain mcu.bin, and, if you have one, a dump of your radio's SPI flash (.img / .bin, 4 or 16 MB).
Files stay on this computer, in work/. Without a dump, stock gets our stand-in fonts and menu tiles.
CEC Dock comes as a .zip with its skin; its App Store is the page /apps, and a .cpk of your own can be dropped here.
"""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import apps_page
import channels_page
import fwunpack                                              # tools/, on the path since channels_page

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WORK = os.path.join(ROOT, "work")
DEMO = os.path.join(ROOT, "examples", "hello-rt950", "hello.btf")
MAX_UPLOAD = 20 << 20
APP_MAX = 0x100000 - 0x3000
COPY = "radio-copy"
FIRST = "spi.first.img"                                      # emu/webui.py puts it beside spi.img when a radio first saves something


def free_port(first):
    for p in range(first, first + 200):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                pass
    raise RuntimeError("no free port")


def tool(*args):
    r = subprocess.run([sys.executable] + list(args), cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=dict(os.environ, PYTHONUTF8="1"))
    if r.returncode:
        if "No module named 'PIL'" in r.stderr:
            raise RuntimeError("Pillow is needed for this firmware. Debian, Ubuntu: sudo apt install python3-pil. "
                               "Others: pip install pillow")
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1])


def add_firmware(name, data):
    """Unpack an uploaded firmware into work/<name>/; returns the folder's name."""
    stem, ext = os.path.splitext(os.path.basename(name.replace("\\", "/")))
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "firmware"
    ext = ext.lower()
    d = os.path.join(WORK, stem)
    if ext == ".zip":
        return add_zip(stem, data)
    if ext in (".cpk", ".cecpatch"):
        return add_app(name, data)
    if ext in (".btf", ".ffw"):
        os.makedirs(d, exist_ok=True)
        src = os.path.join(d, "upload" + ext)
        if same(src, data) and os.path.isfile(os.path.join(d, "mcu.bin")):
            prepare(d)                                       # the same file again: the radio keeps its settings
            return stem
        with open(src, "wb") as f:
            f.write(data)
        # a .BTF carries no SPI data: a flash dump added earlier stays
        had = ext == ".btf" and os.path.exists(os.path.join(d, "spi.img"))
        if had:
            os.replace(os.path.join(d, "spi.img"), os.path.join(d, "spi.keep"))
        try:
            tool("tools/fwunpack.py", src, "-o", d)
            if not had:
                new_flash(d)
        finally:
            if had:
                os.replace(os.path.join(d, "spi.keep"), os.path.join(d, "spi.img"))
    elif fwunpack.is_pack(data):
        return add_pack(data)
    elif ext == ".bin":
        sp, pc = int.from_bytes(data[:4], "little"), int.from_bytes(data[4:8], "little")
        if not (0x20000000 < sp <= 0x20038000 and 0x08003000 <= pc < 0x08100000 and len(data) <= APP_MAX):
            raise RuntimeError("this .bin is not an RT-950 Pro application image")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "mcu.bin"), "wb") as f:
            f.write(data)
    else:
        raise RuntimeError("expected a .BTF, .FFW, .bin or CEC Dock's .zip")
    prepare(d)
    return stem


def same(path, data):
    if not os.path.isfile(path) or os.path.getsize(path) != len(data):
        return False
    with open(path, "rb") as f:
        return f.read() == data


def new_flash(d):
    """spi.img is another one now: what the radio saved before belongs to the old one"""
    first = os.path.join(d, FIRST)
    if os.path.exists(first):
        os.remove(first)


def forget(fw):
    """The radio's flash as it was before the firmware first changed it (emu/webui.py keeps that copy)"""
    d = folder(fw)
    first, spi = os.path.join(d, FIRST), os.path.join(d, "spi.img")
    if not os.path.exists(first):
        raise RuntimeError("this radio has not saved anything yet")
    if os.path.getsize(first):
        os.replace(first, spi)
    else:                                                    # there was no flash image at all
        os.remove(first)
        if os.path.exists(spi):
            os.remove(spi)


def add_zip(stem, data):
    """CEC Dock's release: the firmware, its skin, an app or two and the SSB patch. Or just apps, zipped."""
    try:
        firmware, apps, patches = apps_page.cec_apps.from_zip(data)
    except zipfile.BadZipFile:
        raise RuntimeError("this .zip is damaged or cut short: download it again")
    if len(firmware) > 1:
        raise RuntimeError("several firmwares in this .zip: unpack it and drop the one you want")
    if firmware:
        (name, btf), = firmware.items()
        src = os.path.join(WORK, stem, "upload.zip")
        if same(src, data) and os.path.isfile(os.path.join(WORK, stem, "mcu.bin")):
            prepare(os.path.join(WORK, stem))
            return stem
        fw = add_firmware(stem + os.path.splitext(name)[1], btf)
        with open(src, "wb") as f:
            f.write(data)
        if apps or patches:
            if not apps_page.is_cec(fw):
                raise RuntimeError("apps for CEC Dock with a firmware that is not CEC Dock")
            apps_page.install(fw, stem, data)
        return fw
    if apps or patches:
        return add_app(stem, data)
    raise RuntimeError("no firmware (.BTF) and no apps (.cpk) in this .zip")


def cec_firmware():
    """The CEC Dock loaded last, or "" """
    return next((fw for fw in firmwares() if apps_page.is_cec(fw)), "")


def add_app(name, data):
    fw = cec_firmware()
    if not fw:
        raise RuntimeError("apps need the CEC Dock firmware: drop its .zip first, or open the Apps page")
    prepare(os.path.join(WORK, fw))
    apps_page.install(fw, name, data)
    return fw


def add_pack(pack):
    """BARA's second file (.ext.bin) goes to the loaded firmware it was made for; returns that firmware's folder."""
    why = "load the BARA .btf first, then its .ext.bin (or drop both at once)"
    for fw in firmwares():
        path = os.path.join(WORK, fw, "mcu.bin")
        with open(path, "rb") as f:
            image = f.read()
        if b"rf.jeyp.net" not in image:
            continue
        try:
            whole = fwunpack.add_pack(image, pack)
        except ValueError as e:
            why = str(e)
            continue
        with open(path, "wb") as f:
            f.write(whole)
        return fw
    raise RuntimeError(why)


def own_calibration(spi):
    """The calibration of the radio last read by Bluetooth goes into the image, unless it has another radio's already."""
    import make_calibration                                  # tools/, on the path since channels_page
    d = os.path.join(WORK, "radio-backups")
    cals = []
    for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if name.endswith(".cal") and os.path.getsize(os.path.join(d, name)) == 0x2000:
            with open(os.path.join(d, name), "rb") as f:
                cals.append(f.read())
    if not cals:
        return
    with open(spi, "r+b") as f:
        f.seek(0xE000)
        now = f.read(0x2000)
        ours = [b"\xff" * 0x1000, make_calibration.sector()] + [c[0x1000:] for c in cals]
        if len(now) == 0x2000 and now != cals[-1] and now[0x1000:] in ours:
            f.seek(0xE000)
            f.write(cals[-1])


def prepare(d):
    """What a firmware expects in the radio's flash and does not bring along: our own stand-ins, never over existing data."""
    with open(os.path.join(d, "mcu.bin"), "rb") as f:
        image = f.read()
    spi = os.path.join(d, "spi.img")
    if (b"Ferrite" in image or b"About Machine" in image) and os.path.exists(spi):
        own_calibration(spi)
    if b"Ferrite" in image and os.path.exists(spi):      # and its relatives: the factory calibration
        with open(spi, "rb") as f:
            f.seek(0x00F000)
            blank = not f.read(0x1000).strip(b"\xff")
        if blank:
            tool("tools/make_calibration.py", spi, spi)
    bara = b"rf.jeyp.net" in image
    import backup_flash                                      # tools/, on the path since channels_page
    cec = apps_page.cec_apps.is_cec(image)
    if b"About Machine" not in image and not bara and not cec:
        return
    if not os.path.exists(spi):
        with open(spi, "wb") as f:
            f.write(b"\xff" * (16 << 20))
    if bara:                                                 # has fonts of its own
        with open(spi, "r+b") as f:
            flash = f.read()
            f.seek(0)
            f.write(backup_flash.first_channels(flash))
        return
    with open(spi, "rb") as f:
        f.seek(0x1CCF00)
        blank = not f.read(988).strip(b"\xff")
    if blank:
        tool("tools/make_stock_fonts.py", spi, spi)
    if cec:
        apps_page.fonts(os.path.basename(d))                 # from its author's page, once
        return
    if not os.path.exists(os.path.join(d, "icons.bin")):
        tool("tools/make_menu_tiles.py", d)


def add_spi(fw, data):
    if len(data) not in (4 << 20, 16 << 20):
        raise RuntimeError("an SPI dump is exactly 4 MB or 16 MB")
    with open(os.path.join(folder(fw), "spi.img"), "wb") as f:
        f.write(data)
    new_flash(folder(fw))
    prepare(folder(fw))


def show_backup(backup):
    """A radio's backup with the last stock firmware dropped here -> work/radio-copy/, ready to run."""
    import backup_flash                                      # tools/, on the path since channels_page
    for fw in firmwares():
        src = os.path.join(WORK, fw)
        if fw == COPY:
            continue
        with open(os.path.join(src, "mcu.bin"), "rb") as f:
            if b"About Machine" in f.read():
                break
    else:
        raise RuntimeError("no stock firmware yet")
    d = os.path.join(WORK, COPY)
    os.makedirs(d, exist_ok=True)
    flash = b"\xff" * (16 << 20)
    if os.path.exists(os.path.join(src, "spi.img")):
        with open(os.path.join(src, "spi.img"), "rb") as f:
            flash = f.read()
    flash = backup_flash.put(flash, backup)
    if os.path.exists(os.path.join(src, "icons.bin")):
        shutil.copyfile(os.path.join(src, "icons.bin"), os.path.join(d, "icons.bin"))
    shutil.copyfile(os.path.join(src, "mcu.bin"), os.path.join(d, "mcu.bin"))
    with open(os.path.join(d, "spi.img"), "wb") as f:
        f.write(flash)
    new_flash(d)
    prepare(d)
    return COPY


def folder(fw):
    d = os.path.join(WORK, fw)
    if fw in ("", ".", "..") or os.path.basename(fw) != fw or not os.path.isfile(os.path.join(d, "mcu.bin")):
        raise RuntimeError("no such firmware")
    return d


def firmwares():
    if not os.path.isdir(WORK):
        return []
    ds = [d for d in os.listdir(WORK) if os.path.isfile(os.path.join(WORK, d, "mcu.bin"))]
    return sorted(ds, key=lambda d: -os.path.getmtime(os.path.join(WORK, d, "mcu.bin")))


def given_firmware(path):
    """A firmware file named on the command line (dropped on start.bat) -> its folder in work/."""
    d = os.path.dirname(os.path.abspath(path))
    if os.path.basename(path) == "mcu.bin" and os.path.normcase(os.path.dirname(d)) == os.path.normcase(os.path.abspath(WORK)):
        return os.path.basename(d)                           # unpacked here before
    with open(path, "rb") as f:
        fw = add_firmware(path, f.read())
    pack = fwunpack.pack_beside(path)
    if pack:
        with open(pack, "rb") as f:
            add_pack(f.read())
    return fw


HOME = ""       # this page's address, for the link back from the panel


class Radio:
    """The running web panel (emu/webui.py), one at a time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.port = 0
        self.fw = ""

    def start(self, fw):
        with self.lock:
            self.stop()
            d = folder(fw)
            prepare(d)
            self.port = free_port(8960)
            cmd = [sys.executable, os.path.join("emu", "webui.py"), os.path.join(d, "mcu.bin"), "--name", "start",
                   "--port", str(self.port), "--monitor", str(free_port(13500)), "--home", HOME]
            spi = os.path.join(d, "spi.img")
            cmd += ["--keep", spi]
            if os.path.exists(spi) and os.path.getsize(spi) == 4 << 20:
                cmd += ["--flash", "zbit4m"]
            os.makedirs(os.path.join(HERE, "out"), exist_ok=True)
            with open(os.path.join(HERE, "out", "start-webui.txt"), "wb") as log:
                self.proc = subprocess.Popen(cmd, cwd=ROOT, env=dict(os.environ, PYTHONUTF8="1"), stdin=subprocess.DEVNULL, stdout=log,
                                             stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
            self.fw = fw

    def stop(self):
        if self.proc is None:
            return
        if self.proc.poll() is None:
            try:                      # what the firmware saved in the last seconds
                urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/keep" % self.port, b""), timeout=6).close()
            except OSError:
                pass
            if os.name == "nt":       # the panel and the Renode it started
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
            else:
                import signal
                os.killpg(self.proc.pid, signal.SIGTERM)
            self.proc.wait(10)
        self.proc = None

    def status(self):
        if self.proc is None:
            return {"state": "none"}
        if self.proc.poll() is not None:
            with open(os.path.join(HERE, "out", "start-webui.txt"), encoding="utf-8", errors="replace") as f:
                tail = f.read().strip().splitlines()[-1:]
            return {"state": "failed", "error": tail[0] if tail else "the emulator stopped"}
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/state" % self.port, timeout=1) as r:
                ready = json.load(r)["frame"] > 0
        except (OSError, ValueError, KeyError):
            ready = False
        return {"state": "ready" if ready else "starting", "port": self.port, "fw": self.fw}


class Check:
    """tools/preflight.py on one firmware, in the background; the report is a page."""

    def __init__(self):
        self.proc, self.fw = None, ""
        self.html = os.path.join(HERE, "out", "start-check.html")
        self.log = os.path.join(HERE, "out", "start-check.txt")

    def start(self, fw):
        if self.proc is not None and self.proc.poll() is None:
            return
        d = folder(fw)
        prepare(d)
        ups = [os.path.join(d, "upload" + e) for e in (".btf", ".ffw") if os.path.exists(os.path.join(d, "upload" + e))]
        with open(os.path.join(d, "mcu.bin"), "rb") as f:
            packed = b"BEXT" in f.read()                     # the .btf alone would be checked without its second file
        cmd = [sys.executable, os.path.join("tools", "preflight.py"), ups[0] if len(ups) == 1 and not packed else os.path.join(d, "mcu.bin"),
               "--ptt", "--html", self.html, "--label", fw]
        spi = os.path.join(d, FIRST if os.path.exists(os.path.join(d, FIRST)) else "spi.img")     # before anybody's settings
        if os.path.exists(spi) and os.path.getsize(spi):
            cmd += ["--spi", spi] + (["--flash", "zbit4m"] if os.path.getsize(spi) == 4 << 20 else [])
        os.makedirs(os.path.dirname(self.html), exist_ok=True)
        if os.path.exists(self.html):
            os.remove(self.html)
        self.fw = fw
        with open(self.log, "wb") as log:
            self.proc = subprocess.Popen(cmd, cwd=ROOT, env=dict(os.environ, PYTHONUTF8="1"), stdin=subprocess.DEVNULL,
                                         stdout=log, stderr=subprocess.STDOUT)

    def status(self):
        if self.proc is None:
            return {"state": "none"}
        if self.proc.poll() is None:
            return {"state": "running", "fw": self.fw}
        with open(self.log, encoding="utf-8", errors="replace") as f:
            text = f.read()
        m = re.search(r"PREFLIGHT (PASS|WARN|FAIL)", text)
        if not m or not os.path.exists(self.html):
            return {"state": "failed", "fw": self.fw, "error": (text.strip().splitlines() or ["the check stopped"])[-1]}
        return {"state": "done", "fw": self.fw, "verdict": m.group(1), "no_tx": "[NOTE] ptt_tx" in text}


PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>RT-950 Pro emulator</title><style>
body{background:#1b1d21;color:#ddd;font:16px/1.5 system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 20px}
h1{font-size:26px;margin:0 0 4px}p{color:#9aa}a{color:#6cc4d8}
#drop{display:block;border:2px dashed #4a5058;border-radius:14px;padding:44px 20px;text-align:center;cursor:pointer;margin:22px 0}
#drop.over,#drop:hover{border-color:#18a0b8;background:#20262b}#drop b{font-size:19px}
button{font:inherit;color:#fff;background:#187f93;border:0;border-radius:8px;padding:8px 14px;cursor:pointer;margin:0 8px 8px 0}
button.fw{background:#2f343b;margin:0;border-radius:8px 0 0 8px;overflow-wrap:anywhere}.one{display:inline-flex;margin:0 10px 10px 0;max-width:100%}.chk{background:#24282e;color:#9cc;margin:0;border-radius:0 8px 8px 0;border-left:1px solid #444b54}.chk:disabled{opacity:.5}button:focus-visible,#drop:focus-within{outline:2px solid #6cc4d8}
#msg{min-height:28px;margin:14px 0;font-weight:600}#msg.err{color:#ff7b6b}
</style></head><body>
<h1 data-t="h"></h1><p data-t="sub"></p>
<label id="drop"><b data-t="drop"></b><br><span data-t="kinds"></span><input id="f" type="file" multiple accept=".btf,.ffw,.bin,.img,.zip,.cpk" style="position:absolute;opacity:0;width:1px"></label>
<div id="msg" role="status"></div>
<div><button id="demo" data-t="demo" hidden></button></div>
<div id="had" hidden><p data-t="had"></p><div id="list"></div></div>
<p data-t="where"></p><p><a href="/apps" data-t="apps"></a></p><p><a href="/channels" data-t="chan"></a></p>
<script>
const T={ru:{h:"Эмулятор RT-950 Pro",sub:"Перетащите файл прошивки, и рация включится здесь, в браузере.",
drop:"Перетащите прошивку сюда или нажмите",kinds:"подходят .BTF, .FFW, mcu.bin; BARA 2.2 и новее: сразу оба файла, .btf и .ext.bin; CEC Dock: .zip целиком",demo:"Прошивки нет, показать пример",
had:"Уже загруженные (нажмите, чтобы включить):",chk:"проверить",rst:"сброс",rstt:"Забыть настройки рации: ",sure:"точно?",rstd:n=>n+": настройки забыты, рация как новая",chkt:"Проверить перед прошивкой: ",cw:n=>"Проверяю "+n+" в эмуляторе: запуск, экран, питание, передача. Обычно до минуты…",PASS:"проблем в эмуляторе не найдено",WARN:"есть предупреждения",FAIL:"найдены проблемы, прошивать не стоит",rep:"Открыть отчёт",notx:"Передачу проверить не удалось: почему, может показать второй снимок в отчёте.",nb:"Живую рацию такая проверка не заменяет.",where:"Прошивки мы не раздаём: заводскую берите на сайте Radtel, остальные у их авторов. Файлы остаются на этом компьютере. Есть копия SPI-памяти рации (4 или 16 МБ)? Перетащите её после прошивки: появятся настоящие шрифты.",
chan:"Каналы рации таблицей",apps:"Приложения для CEC Dock: больше ста, можно попробовать без рации",up:"Распаковываю…",st:"Включаю рацию, обычно 15–30 секунд…",spi:"Сначала загрузите прошивку, потом копию памяти."},
en:{h:"RT-950 Pro emulator",sub:"Drop a firmware file and the radio starts right here in the browser.",
drop:"Drop a firmware here, or click",kinds:".BTF, .FFW or mcu.bin; BARA 2.2 and newer: both files at once, .btf and .ext.bin; CEC Dock: the whole .zip",demo:"No firmware: show the example",
had:"Loaded before (click to start):",chk:"check",rst:"reset",rstt:"Forget the radio's settings: ",sure:"sure?",rstd:n=>n+": the settings are gone, the radio is as new",chkt:"Check before flashing: ",cw:n=>"Checking "+n+" in the emulator: start, screen, power, transmitting. Usually under a minute…",PASS:"no problems found in the emulator",WARN:"there are warnings",FAIL:"problems found, better not flash it",rep:"Open the report",notx:"Transmitting could not be checked: the second screenshot in the report may show why.",nb:"This does not replace a real radio.",where:"We do not hand out firmware: get stock from Radtel's site and the others from their authors. Files stay on this computer. Got a dump of your radio's SPI flash (4 or 16 MB)? Drop it after the firmware for the real fonts.",
chan:"The radio's channels as a table",apps:"Apps for CEC Dock: more than a hundred to try without a radio",up:"Unpacking…",st:"Starting the radio, usually 15-30 seconds…",spi:"Load a firmware first, then the flash dump."}};
const t=T[navigator.language.startsWith("ru")?"ru":"en"];document.documentElement.lang=t===T.ru?"ru":"en";
document.querySelectorAll("[data-t]").forEach(e=>e.textContent=t[e.dataset.t]);
const msg=(s,e)=>{const m=document.getElementById("msg");m.textContent=s;m.className=e?"err":""};
let cur="";if(location.hash=="#starting"){history.replaceState(0,"","/");msg(t.st);setTimeout(()=>wait())}
async function post(u,b){const r=await fetch(u,{method:"POST",headers:{"X-RT950":"1"},body:b});const j=await r.json();if(!r.ok)throw Error(j.error);return j}
async function run(fw){cur=fw;msg(t.st);await post("/run?fw="+encodeURIComponent(fw));wait()}
async function wait(){const s=await(await fetch("/status")).json();
 if(s.state=="ready"){location.href="http://127.0.0.1:"+s.port+"/";return}
 if(s.state=="failed"){msg(s.error,1);return}setTimeout(wait,700)}
async function look(n){const C=document.querySelectorAll(".chk");C.forEach(b=>b.disabled=true);try{msg(t.cw(n));await post("/check?fw="+encodeURIComponent(n));let s;
 do{await new Promise(r=>setTimeout(r,700));s=await(await fetch("/check")).json()}while(s.state=="running");
 if(s.state!="done")throw Error(s.error||s.state);msg(s.fw+": "+t[s.verdict]+". "+(s.no_tx?t.notx+" ":"")+t.nb+" ",s.verdict=="FAIL");
 const a=document.createElement("a");a.href="/report";a.target="_blank";a.textContent=t.rep;document.getElementById("msg").append(a)}finally{C.forEach(b=>b.disabled=false)}}
async function all(l){l=[...l].sort((a,b)=>/\\.ext\\.bin$/i.test(a.name)-/\\.ext\\.bin$/i.test(b.name));
 try{while(l.length>1){msg(t.up);const f=l.shift();cur=(await post("/firmware?name="+encodeURIComponent(f.name),f)).fw}}catch(e){msg(e.message,1);return}l[0]&&take(l[0])}
async function take(f){try{
 if(/\\.img$/i.test(f.name)||(/\\.bin$/i.test(f.name)&&f.size>=4<<20)){const l=(await(await fetch("/list")).json()).fw;const fw=cur||l[0];
  if(!fw){msg(t.spi,1);return}msg(t.up);await post("/spi?fw="+encodeURIComponent(fw),f);await run(fw);return}
 msg(t.up);const j=await post("/firmware?name="+encodeURIComponent(f.name),f);await run(j.fw)}catch(e){msg(e.message,1)}}
const d=document.getElementById("drop"),i=document.getElementById("f");
i.onchange=()=>all(i.files);
addEventListener("dragover",e=>{e.preventDefault();d.classList.add("over")});addEventListener("dragleave",()=>d.classList.remove("over"));
addEventListener("drop",e=>{e.preventDefault();d.classList.remove("over");all(e.dataTransfer.files)});
document.getElementById("demo").onclick=async()=>{try{msg(t.up);await run((await post("/demo")).fw)}catch(e){msg(e.message,1)}};
fetch("/list").then(r=>r.json()).then(j=>{const l=j.fw;document.getElementById("demo").hidden=!j.demo;document.getElementById("had").hidden=!l.length;
 for(const n of l){const b=document.createElement("button");b.className="fw";b.textContent=n;b.onclick=()=>run(n).catch(e=>msg(e.message,1));
  const c=document.createElement("button");c.className="chk";c.textContent=t.chk;c.title=t.chkt+n;c.setAttribute("aria-label",t.chkt+n);c.onclick=()=>look(n).catch(e=>msg(e.message,1));
  const s=document.createElement("span");s.className="one";s.append(b,c);
  if(j.kept.includes(n)){const x=document.createElement("button");x.className="chk";x.textContent=t.rst;x.title=t.rstt+n;x.setAttribute("aria-label",t.rstt+n);
   x.onclick=()=>{if(x.textContent==t.rst){x.textContent=t.sure;setTimeout(()=>x.textContent=t.rst,4000);return}
    post("/forget?fw="+encodeURIComponent(n)).then(()=>{x.remove();msg(t.rstd(n))}).catch(e=>msg(e.message,1))};s.append(x)}
  document.getElementById("list").append(s)}});
</script></body></html>"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("firmware", nargs="?", default="", help="a .BTF, .FFW or mcu.bin to start at once")
    ap.add_argument("--port", type=int, default=8950)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    global HOME
    port = free_port(a.port)
    HOME = "http://127.0.0.1:%d/" % port
    radio = Radio()
    reader = channels_page.Reader(ROOT)
    check = Check()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *x):
            pass

        def _send(self, code, body, ctype="application/json"):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            p = self.path.split("?")[0]
            if p == "/":
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif p == "/channels":
                self._send(200, channels_page.PAGE.encode(), "text/html; charset=utf-8")
            elif p == "/channels/ble" and self.headers.get("X-RT950") == "1":    # the radio's data: only for our own page
                self._send(200, reader.status())
            elif p == "/apps":
                self._send(200, apps_page.PAGE.encode(), "text/html; charset=utf-8")
            elif p == "/apps/icon":
                png = apps_page.icon(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("slug", [""])[0])
                self._send(200, png, "image/png") if png else self._send(404, {"error": "not found"})
            elif p == "/apps/list" and self.headers.get("X-RT950") == "1":
                self._send(200, apps_page.listing(cec_firmware()))
            elif p == "/check":
                self._send(200, check.status())
            elif p == "/report" and os.path.exists(check.html):
                with open(check.html, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            elif p == "/list":
                have = firmwares()
                self._send(200, {"fw": have, "demo": os.path.exists(DEMO),
                                 "kept": [fw for fw in have if os.path.exists(os.path.join(WORK, fw, FIRST))]})
            elif p == "/status":
                self._send(200, radio.status())
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            n = int(self.headers.get("Content-Length") or 0)
            if self.headers.get("X-RT950") != "1" or n > MAX_UPLOAD:      # only our own page, only sane sizes
                self.close_connection = True
                self._send(400, {"error": "refused (file over 20 MB?)"})
                return
            data = self.rfile.read(n)
            try:
                if u.path in ("/firmware", "/demo", "/forget") or u.path.startswith("/apps/"):
                    with radio.lock:                         # a running radio would write its own flash over the new one
                        radio.stop()
                if u.path == "/firmware":
                    self._send(200, {"fw": add_firmware(q.get("name", ""), data)})
                elif u.path == "/spi":
                    radio.stop()
                    add_spi(q.get("fw", ""), data)
                    self._send(200, {})
                elif u.path == "/demo":
                    with open(DEMO, "rb") as f:
                        self._send(200, {"fw": add_firmware("hello-rt950.btf", f.read())})
                elif u.path == "/check":
                    check.start(q.get("fw", ""))
                    self._send(200, {})
                elif u.path == "/channels/ble-start":
                    reader.start()
                    self._send(200, {})
                elif u.path == "/channels/show":
                    backup, _ = channels_page.edited(data)
                    radio.stop()
                    radio.start(show_backup(backup))
                    self._send(200, {})
                elif u.path.startswith("/channels/"):
                    self._send(200, channels_page.handle(u.path, data))
                elif u.path.startswith("/apps/"):
                    self._send(200, apps_page.handle(u.path, q, data, firmwares(), add_firmware))
                elif u.path == "/forget":
                    forget(q.get("fw", ""))
                    self._send(200, {})
                elif u.path == "/run":
                    radio.start(q.get("fw", ""))
                    self._send(200, {})
                else:
                    self._send(404, {"error": "not found"})
            except (OSError, RuntimeError, ValueError) as e:
                self._send(400, {"error": str(e)})

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    url = "http://127.0.0.1:%d/" % port
    page = url
    if a.firmware:
        try:
            radio.start(given_firmware(a.firmware))
            page = url + "#starting"
        except (OSError, RuntimeError, ValueError) as e:
            print("%s: %s" % (a.firmware, e), flush=True)
    print("RT-950 Pro emulator: %s   (close this window to stop)" % url, flush=True)
    if not a.no_browser:
        threading.Timer(0.5, webbrowser.open, (page,)).start()
    if os.name != "nt":                                      # a closed terminal must not leave the emulator running
        import signal
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, lambda *x: sys.exit(0))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        radio.stop()


if __name__ == "__main__":
    main()
