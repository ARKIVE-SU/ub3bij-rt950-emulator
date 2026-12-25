#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Pre-flight firmware safety checker for Radtel RT-950 Pro (.btf / .ffw / .bin).

    # CLI mode:
    python tools/preflight.py firmware.btf --ptt --html report.html --json report.json

    # Drag-and-drop web UI:
    python tools/preflight.py --serve --port 8951
    then open http://127.0.0.1:8951

PASS means "no problem seen in the emulator", not a promise about a real radio.
Checks whether an image will pass the stock bootloader (0x3E0 + 0x7E0 tags,
vector table), latch power (PA11), draw to the ST7789V LCD, handle PTT safely
(BK4829 PA bias & LDO/XTAL), and avoid unhandled peripheral accesses.
"""
import argparse
import base64
import hashlib
import html
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EMU = os.path.join(ROOT, "emu")
if HERE not in sys.path:
    sys.path.insert(0, HERE)
if EMU not in sys.path:
    sys.path.insert(0, EMU)

import fwunpack  # noqa: E402
import make_calibration  # noqa: E402
import run  # noqa: E402

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
RUN_LOCK = threading.Lock()


NAMES = {   # check -> what it means, in Russian and English
    "static_header": ("Похоже на прошивку для этой рации", "Looks like a firmware for this radio"),
    "boot_state": ("Запускается", "Starts"),
    "bootloader": ("Заводской загрузчик", "Stock bootloader"),
    "bootloader_handoff": ("Заводской загрузчик её принимает", "The stock bootloader takes it"),
    "fault_state": ("Работает без сбоя процессора", "No processor fault"),
    "power_latch": ("Держит питание включённым", "Keeps the power on"),
    "display_activity": ("Рисует на экране", "Draws on the screen"),
    "bk0_idle": ("Радиочип 1 сам не передаёт", "Radio chip 1 does not transmit by itself"),
    "bk1_idle": ("Радиочип 2 сам не передаёт", "Radio chip 2 does not transmit by itself"),
    "indicators": ("Светодиоды и подсветка", "LEDs and backlight"),
    "ptt_tx": ("Передаёт по кнопке PTT", "Transmits on PTT"),
    "ptt_release": ("Возвращается на приём", "Goes back to receiving"),
    "unhandled_io": ("Обращается только к тому, что есть в чипе", "Uses only what the chip has"),
}


def compute_verdict(fails: int, warns: int) -> str:
    if fails > 0:
        return "FAIL"
    if warns > 0:
        return "WARN"
    return "PASS"


def _make_synthetic_spi(size_bytes: int = 2 * 1024 * 1024) -> bytearray:
    spi = bytearray(b"\xFF" * size_bytes)
    spi[make_calibration.CAL:make_calibration.CAL + 0x1000] = make_calibration.sector()
    return spi


def _add_letters(spi: bytearray) -> None:
    """Stand-ins for the factory fonts"""
    import make_stock_fonts
    try:
        make_stock_fonts.add_fonts(spi, make_stock_fonts.find_ttf())
    except SystemExit:
        pass                                                 # no font on this computer: white squares instead of letters


def extract_firmware(raw_bytes: bytes, filename: str, work_dir: str, spi_override: str = "", pack: bytes = b"") -> dict:
    """Unpack .ffw / .btf / raw .bin into work_dir and return metadata paths."""
    os.makedirs(work_dir, exist_ok=True)
    low = (filename or "firmware.bin").lower()
    spi_bytes = None
    key_hex = ""

    if raw_bytes[:2] == b"PK" and fwunpack.is_cec_zip(raw_bytes):
        import cec_apps
        fmt = "zip"
        mcu, key = fwunpack.btf_to_image(fwunpack.one_btf(raw_bytes))
        key_hex = key.hex()
        spi_bytes = _make_synthetic_spi(4 * 1024 * 1024)
        _add_letters(spi_bytes)
        cec_apps.add_file(spi_bytes, filename, raw_bytes)
    elif raw_bytes[:2] == b"PK" or low.endswith(".ffw"):
        fmt = "ffw"
        _, btf, parts = fwunpack.read_ffw(raw_bytes)
        spi_bytes = bytearray(b"\xFF" * (16 * 1024 * 1024))
        for _, addr, blob in parts:
            spi_bytes[addr:addr + len(blob)] = blob
        mcu, key = fwunpack.btf_to_image(btf)
        key_hex = key.hex()
        if all(b == 0xFF for b in spi_bytes[make_calibration.CAL:make_calibration.CAL + 0x300]):
            spi_bytes[make_calibration.CAL:make_calibration.CAL + 0x1000] = make_calibration.sector()
    elif low.endswith(".btf"):
        fmt = "btf"
        mcu, key = fwunpack.btf_to_image(raw_bytes)
        key_hex = key.hex()
    else:
        fmt = "bin"
        mcu = raw_bytes

    if pack:
        mcu = fwunpack.add_pack(mcu, pack)

    mcu_path = os.path.join(work_dir, "mcu.bin")
    with open(mcu_path, "wb") as f:
        f.write(mcu)

    if spi_override and os.path.isfile(spi_override):
        spi_path = os.path.abspath(spi_override)
    else:
        if spi_bytes is None:
            spi_bytes = _make_synthetic_spi()
            if b"rf.jeyp.net" in mcu:                        # BARA
                import backup_flash
                spi_bytes = backup_flash.first_channels(bytes(spi_bytes))
            elif b"Ferrite" not in mcu:                      # stock and what is made from it read their letters from there
                _add_letters(spi_bytes)
        spi_path = os.path.join(work_dir, "spi.img")
        with open(spi_path, "wb") as f:
            f.write(spi_bytes)

    return {
        "mcu_path": mcu_path,
        "spi_path": spi_path,
        "format": fmt,
        "filename": os.path.basename(filename or "firmware.bin"),
        "mcu_size": len(mcu),
        "sha256": hashlib.sha256(mcu).hexdigest(),
        "key_hex": key_hex,
    }


def check_firmware(raw_bytes: bytes, filename: str, seconds: float = 3.0, ptt: bool = True,
                   flash: str = "w25q128", spi_override: str = "", static_only: bool = False,
                   boot: bool = False, pack: bytes = b"") -> dict:
    with tempfile.TemporaryDirectory(prefix="rt950-preflight-") as tmp:
        meta = extract_firmware(raw_bytes, filename, tmp, spi_override=spi_override, pack=pack)
        shot_b64 = ptt_b64 = ""

        if static_only:
            mcu = open(meta["mcu_path"], "rb").read()
            desc = fwunpack.describe(mcu)
            checks = []
            if desc["problems"]:
                checks.append({"level": "FAIL", "check": "static_header", "detail": "; ".join(desc["problems"])})
            else:
                checks.append({
                    "level": "OK",
                    "check": "static_header",
                    "detail": "SP=%s reset=%s tag=%r boot_tag=%r (%d B)" % (
                        desc["initial_sp"], desc["reset"], desc["model_tag"], desc["boot_tag"], desc["size"]),
                })
            fails = sum(1 for c in checks if c["level"] == "FAIL")
            warns = sum(1 for c in checks if c["level"] == "WARN")
        else:
            import hw_lint  # noqa: E402
            shot_path = os.path.join(tmp, "screen.png")
            name = "preflight-%s-%d" % (meta["sha256"][:8], os.getpid())
            res = hw_lint.lint(
                meta["mcu_path"],
                spi=meta["spi_path"],
                flash=flash,
                seconds=seconds,
                name=name,
                ptt=ptt,
                screenshot_out=shot_path,
                boot=boot,
            )
            shutil.rmtree(os.path.join(EMU, "out", name), ignore_errors=True)
            checks = res["checks"]
            fails = res["fails"]
            warns = res["warns"]
            shot_b64, ptt_b64 = png_b64(shot_path), png_b64(hw_lint.ptt_shot(shot_path))

    verdict = compute_verdict(fails, warns)
    return {
        "verdict": verdict,
        "filename": meta["filename"],
        "format": meta["format"],
        "mcu_size": meta["mcu_size"],
        "sha256": meta["sha256"],
        "key_hex": meta["key_hex"],
        "seconds": seconds,
        "ptt": ptt,
        "boot": boot,
        "flash": flash,
        "fails": fails,
        "warns": warns,
        "checks": checks,
        "screenshot_b64": shot_b64,
        "screenshot_ptt_b64": ptt_b64,
    }


def png_b64(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def render_html(report: dict) -> str:
    verdict = report["verdict"]
    color = {"PASS": "#2ea043", "WARN": "#d29922", "FAIL": "#f85149"}.get(verdict, "#8b949e")
    label_en = {"PASS": "NO PROBLEMS FOUND IN THE EMULATOR (PASS)", "WARN": "WARNINGS FOUND (WARN)", "FAIL": "DO NOT FLASH (FAIL)"}[verdict]
    label_ru = {"PASS": "В ЭМУЛЯТОРЕ ПРОБЛЕМ НЕ НАЙДЕНО (PASS)", "WARN": "ЕСТЬ ПРЕДУПРЕЖДЕНИЯ (WARN)", "FAIL": "НЕ ПРОШИВАТЬ (FAIL)"}[verdict]

    rows = []
    for c in report["checks"]:
        lvl = c["level"]
        cls = {"OK": "ok", "WARN": "warn", "FAIL": "fail", "NOTE": "note1"}.get(lvl, "ok")
        rows.append(
            "<tr><td><span class='badge %s'>%s</span></td><td><span class='n' data-ru='%s' data-en='%s'>%s</span><br><code>%s</code></td><td>%s</td></tr>"
            % ((cls, html.escape(lvl)) + tuple(html.escape(n, True) for n in NAMES.get(c["check"], (c["check"],) * 2))
               + (html.escape(NAMES.get(c["check"], (c["check"],))[0]), html.escape(c["check"]), html.escape(c["detail"])))
        )
    table_rows = "\n".join(rows)

    shot_html = ""
    for key, ru, en in (("screenshot_b64", "После запуска", "After the start"),
                        ("screenshot_ptt_b64", "Пока нажата PTT", "With PTT held")):
        if report.get(key):
            shot_html += ("<div class='shot'><p class='n' data-ru='%s' data-en='%s'>%s</p>"
                          "<img alt='%s' src='data:image/png;base64,%s'></div>" % (ru, en, ru, en, report[key]))
    shot_html = "<div>%s</div>" % shot_html if shot_html else ""

    return """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>RT-950 Pro Preflight — %(fname)s</title>
<style>
body{margin:0;background:#12151a;color:#e6edf3;font:14px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:24px}
.wrap{max-width:860px;margin:0 auto}
.banner{border-radius:12px;padding:16px 20px;border:2px solid %(color)s;background:#191d24;margin-bottom:18px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.banner h1{margin:0;font-size:20px;color:%(color)s}
.grid{display:grid;grid-template-columns:1fr auto;gap:20px;align-items:start}
@media(max-width:720px){.grid{grid-template-columns:1fr}}
.card{background:#191d24;border:1px solid #2b313a;border-radius:12px;padding:16px}
table{width:100%%;border-collapse:collapse;font-size:13px}
th,td{padding:8px 10px;border-bottom:1px solid #262c35;text-align:left;vertical-align:top}
.badge{display:inline-block;min-width:44px;text-align:center;padding:2px 7px;border-radius:10px;font-size:11px;font-weight:700}
.ok{background:#12261a;color:#3fb950;border:1px solid #2ea043}
.warn{background:#2a210d;color:#e3b341;border:1px solid #d29922}
.fail{background:#2d1415;color:#f85149;border:1px solid #f85149}
.note1{background:#14233a;color:#79b8ff;border:1px solid #388bfd}
.shot img{display:block;width:240px;height:320px;image-rendering:pixelated;border:3px solid #0b0d10;border-radius:8px;background:#000}
code{background:#21262d;padding:1px 5px;border-radius:4px;font-size:12px}
.meta{font-size:12px;color:#9aa3b2;margin-top:8px;word-break:break-all}
.note{margin-top:16px;font-size:12px;color:#8b949e}
button{background:#262c36;color:#e6edf3;border:1px solid #38404d;border-radius:8px;padding:5px 12px;cursor:pointer}
</style></head><body><div class="wrap">
<div class="banner"><div>
<h1 id="vt">%(label_ru)s</h1>
<div class="meta"><b>%(fname)s</b> &middot; %(fmt)s &middot; %(size)d B &middot; FAIL: %(fails)d &middot; WARN: %(warns)d &middot; flash: %(flash)s &middot; PTT: %(ptt)s</div>
</div><button onclick="tLang()" id="lb">EN</button></div>
<div class="grid"><div class="card">
<table id="tbl"><thead><tr><th id="hS">Статус</th><th id="hC">Проверка</th><th id="hD">Подробности</th></tr></thead>
<tbody>%(rows)s</tbody></table>
<div class="meta">SHA-256 (mcu.bin): <code>%(sha)s</code></div>
</div>%(shot)s</div>
<p class="note" id="disc">Проверка выполнена в эмуляторе UB3BIJ RT-950 Pro (поведенческая модель). Мощность ВЧ, КСВ, гармоники и нагрев на реальной рации не проверяются — всегда тестируйте передачу на эквивалент нагрузки.</p>
</div><script>
let ru=true;if(!navigator.language.startsWith('ru'))setTimeout(tLang);
function tLang(){ru=!ru;
 document.getElementById('vt').textContent=ru?%(jru)s:%(jen)s;
 document.getElementById('lb').textContent=ru?'EN':'RU';
 document.querySelectorAll('.n').forEach(e=>e.textContent=ru?e.dataset.ru:e.dataset.en);
 document.getElementById('hS').textContent=ru?'Статус':'Status';
 document.getElementById('hC').textContent=ru?'Проверка':'Check';
 document.getElementById('hD').textContent=ru?'Подробности':'Details';
 document.getElementById('disc').textContent=ru?'Проверка выполнена в эмуляторе UB3BIJ RT-950 Pro (поведенческая модель). Мощность ВЧ, КСВ, гармоники и нагрев на реальной рации не проверяются — всегда тестируйте передачу на эквивалент нагрузки.':'Checked in the UB3BIJ RT-950 Pro emulator (behavioral model). Real RF Watts, SWR, harmonics, and thermals are not tested — always validate TX on real hardware with a dummy load.';
}
</script></body></html>
""" % {
        "fname": html.escape(report["filename"]),
        "color": color,
        "label_ru": html.escape(label_ru),
        "fmt": html.escape(report["format"].upper()),
        "size": report["mcu_size"],
        "fails": report["fails"],
        "warns": report["warns"],
        "flash": html.escape(report["flash"]),
        "ptt": "ON" if report["ptt"] else "OFF",
        "rows": table_rows,
        "sha": html.escape(report["sha256"]),
        "shot": shot_html,
        "jru": json.dumps(label_ru),
        "jen": json.dumps(label_en),
    }


WEB_PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>RT-950 Pro Preflight Check</title>
<style>
body{margin:0;background:#12151a;color:#e6edf3;font:14px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:24px}
.wrap{max-width:860px;margin:0 auto}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px}
h1{margin:0;font-size:21px}
.drop{border:2px dashed #3b4454;border-radius:14px;padding:30px;text-align:center;background:#181c23;cursor:pointer;transition:.15s}
.drop.over{border-color:#58a6ff;background:#162233}
.opts{display:flex;flex-wrap:wrap;gap:14px;align-items:center;margin:14px 0}
button{background:#238636;color:#fff;border:0;border-radius:8px;padding:9px 18px;font-size:14px;font-weight:600;cursor:pointer}
button.sec{background:#282e38;color:#e6edf3;border:1px solid #3c4452}
button:disabled{opacity:.5;cursor:not-allowed}
select,input[type=number]{background:#181c23;color:#e6edf3;border:1px solid #38404d;border-radius:6px;padding:5px 8px}
.res{margin-top:18px;display:none}
.banner{border-radius:12px;padding:14px 18px;border:2px solid #38404d;background:#191d24;margin-bottom:14px}
.grid{display:grid;grid-template-columns:1fr auto;gap:18px;align-items:start}
@media(max-width:720px){.grid{grid-template-columns:1fr}}
.card{background:#191d24;border:1px solid #2b313a;border-radius:12px;padding:14px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:7px 9px;border-bottom:1px solid #262c35;text-align:left;vertical-align:top}
.badge{display:inline-block;min-width:44px;text-align:center;padding:2px 7px;border-radius:10px;font-size:11px;font-weight:700}
.ok{background:#12261a;color:#3fb950;border:1px solid #2ea043}
.warn{background:#2a210d;color:#e3b341;border:1px solid #d29922}
.fail{background:#2d1415;color:#f85149;border:1px solid #f85149}
.note1{background:#14233a;color:#79b8ff;border:1px solid #388bfd}
.shot img{display:block;width:240px;height:320px;image-rendering:pixelated;border:3px solid #0b0d10;border-radius:8px;background:#000}
.msg{margin-top:10px;color:#9aa3b2;font-size:13px}
code{background:#21262d;padding:1px 4px;border-radius:4px;font-size:12px}
</style></head><body><div class="wrap">
<div class="top">
  <h1 id="tH">Предполётная проверка прошивки RT-950 Pro</h1>
  <button class="sec" onclick="toggleLang()" id="langBtn">EN</button>
</div>
<div class="drop" id="drop" onclick="document.getElementById('fi').click()">
  <div id="dTxt">Перетащите файл <b>.btf</b>, <b>.ffw</b> или <b>.bin</b> сюда (или нажмите для выбора)</div>
  <div class="msg" id="fName"></div>
  <input id="fi" type="file" accept=".btf,.ffw,.bin,.zip" style="display:none">
</div>
<div class="opts">
  <label><input type="checkbox" id="ptt" checked> <span id="lPtt">Проверить PTT (BK4829 PA)</span></label>
  <label id="bootWrap" style="display:none"><input type="checkbox" id="boot"> <span id="lBoot">Через загрузчик (--boot)</span></label>
  <label><span id="lSec">Загрузка (с)</span>: <input id="sec" type="number" min="0.5" max="15" step="0.5" value="3.0" style="width:64px"></label>
  <label>Flash: <select id="flash"><option value="w25q128">W25Q128 (16 MB)</option><option value="zbit4m">Zbit (4 MB)</option></select></label>
  <button id="go" disabled onclick="runCheck()">Проверить прошивку</button>
</div>
<div class="msg" id="status"></div>
<div class="res" id="res">
  <div class="banner" id="banner"><h2 style="margin:0" id="vTitle"></h2><div class="msg" id="vMeta"></div></div>
  <div class="grid">
    <div class="card">
      <table><thead><tr><th>Status</th><th>Check</th><th>Details</th></tr></thead><tbody id="tbody"></tbody></table>
      <div class="opts" style="margin-bottom:0">
        <button class="sec" onclick="dlHtml()" id="bHtml">Скачать HTML-отчёт</button>
        <button class="sec" onclick="dlJson()" id="bJson">Скачать JSON</button>
      </div>
    </div>
    <div class="shot" id="shotBox"></div>
  </div>
</div>
</div><script>
let file=null,last=null,lang='ru';
const T={
 ru:{h:'Предполётная проверка прошивки RT-950 Pro',d:'Перетащите файл <b>.btf</b>, <b>.ffw</b> или <b>.bin</b> сюда (или нажмите для выбора)',
     ptt:'Проверить PTT (BK4829 PA)',boot:'Через загрузчик (--boot)',sec:'Загрузка (с)',go:'Проверить прошивку',run:'Проверка в эмуляторе (обычно 30–60 с)...',
     bh:'Скачать HTML-отчёт',bj:'Скачать JSON',lb:'EN',
     PASS:'В ЭМУЛЯТОРЕ ПРОБЛЕМ НЕ НАЙДЕНО (PASS)',WARN:'ЕСТЬ ПРЕДУПРЕЖДЕНИЯ (WARN)',FAIL:'НЕ ПРОШИВАТЬ (FAIL)'},
 en:{h:'RT-950 Pro Pre-Flight Firmware Check',d:'Drop a <b>.btf</b>, <b>.ffw</b>, or <b>.bin</b> file here (or click to choose)',
     ptt:'Test PTT (BK4829 PA)',boot:'Verify stock bootloader (--boot)',sec:'Boot (s)',go:'Check firmware',run:'Running in emulator (typically 30–60 s)...',
     bh:'Download HTML report',bj:'Download JSON',lb:'RU',
     PASS:'NO PROBLEMS FOUND IN THE EMULATOR (PASS)',WARN:'WARNINGS FOUND (WARN)',FAIL:'DO NOT FLASH (FAIL)'}
};
function toggleLang(){lang=lang==='ru'?'en':'ru';const t=T[lang];
 document.getElementById('tH').textContent=t.h;document.getElementById('dTxt').innerHTML=t.d;
 document.getElementById('lPtt').textContent=t.ptt;document.getElementById('lBoot').textContent=t.boot;document.getElementById('lSec').textContent=t.sec;
 document.getElementById('go').textContent=t.go;document.getElementById('bHtml').textContent=t.bh;
 document.getElementById('bJson').textContent=t.bj;document.getElementById('langBtn').textContent=t.lb;
 if(last)render(last);}
function pick(f){if(!f)return;file=f;document.getElementById('fName').textContent=f.name+' ('+f.size+' B)';document.getElementById('go').disabled=false;}
const drop=document.getElementById('drop'),fi=document.getElementById('fi');
fi.onchange=()=>pick(fi.files[0]);
drop.ondragover=e=>{e.preventDefault();drop.classList.add('over')};
drop.ondragleave=()=>drop.classList.remove('over');
drop.ondrop=e=>{e.preventDefault();drop.classList.remove('over');pick(e.dataTransfer.files[0])};
async function runCheck(){if(!file)return;const t=T[lang];
 document.getElementById('go').disabled=true;document.getElementById('status').textContent=t.run;
 const ptt=document.getElementById('ptt').checked?1:0;
 const boot=document.getElementById('boot').checked?1:0;
 const sec=encodeURIComponent(document.getElementById('sec').value||'3.0');
 const fl=encodeURIComponent(document.getElementById('flash').value);
 try{
  const url='/api/check?name='+encodeURIComponent(file.name)+'&seconds='+sec+'&ptt='+ptt+'&boot='+boot+'&flash='+fl;
  const r=await fetch(url,{method:'POST',body:await file.arrayBuffer()});
  const j=await r.json();
  if(!r.ok){document.getElementById('status').textContent='Error: '+(j.error||r.status);return}
  last=j;render(j);document.getElementById('status').textContent='';
 }catch(e){document.getElementById('status').textContent='Error: '+e}
 finally{document.getElementById('go').disabled=false;}}
function render(j){const t=T[lang];
 const col={PASS:'#2ea043',WARN:'#d29922',FAIL:'#f85149'}[j.verdict]||'#8b949e';
 document.getElementById('res').style.display='block';
 document.getElementById('banner').style.borderColor=col;
 const vt=document.getElementById('vTitle');vt.textContent=t[j.verdict]||j.verdict;vt.style.color=col;
 document.getElementById('vMeta').textContent=j.filename+' · '+j.format.toUpperCase()+' · '+j.mcu_size+' B · FAIL: '+j.fails+' · WARN: '+j.warns+' · SHA-256: '+j.sha256.slice(0,16)+'…';
 const tb=document.getElementById('tbody');tb.innerHTML='';
 for(const c of j.checks){const tr=document.createElement('tr');
  const cls=c.level==='OK'?'ok':(c.level==='WARN'?'warn':(c.level==='NOTE'?'note1':'fail'));
  tr.innerHTML='<td><span class="badge '+cls+'">'+c.level+'</span></td><td><code>'+esc(c.check)+'</code></td><td>'+esc(c.detail)+'</td>';
  tb.appendChild(tr);}
 const sb=document.getElementById('shotBox');
 sb.innerHTML=[j.screenshot_b64,j.screenshot_ptt_b64].filter(Boolean).map(b=>'<img src="data:image/png;base64,'+b+'">').join('<br>');}
function esc(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')}
function dl(name,content,mime){const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([content],{type:mime}));a.download=name;a.click();}
function dlHtml(){if(last)dl(last.filename+'.preflight.html',last.report_html,'text/html;charset=utf-8');}
function dlJson(){if(last){const c=Object.assign({},last);delete c.report_html;dl(last.filename+'.preflight.json',JSON.stringify(c,null,2),'application/json');}}
fetch('/health').then(r=>r.json()).then(h=>{if(h.has_bootloader)document.getElementById('bootWrap').style.display='inline';}).catch(()=>{});
</script></body></html>
"""


def serve(host: str, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code: int, ctype: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/":
                self._send(200, "text/html; charset=utf-8", WEB_PAGE.encode("utf-8"))
            elif p == "/health":
                payload = json.dumps({"status": "ok", "has_bootloader": os.path.isfile(run.BOOTLOADER)}).encode("utf-8")
                self._send(200, "application/json", payload)
            else:
                self._send(404, "text/plain", b"not found")

        def do_POST(self):
            u = urlparse(self.path)
            if u.path != "/api/check":
                self._send(404, "application/json", b'{"error":"not found"}')
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send(400, "application/json", b'{"error":"bad Content-Length"}')
                return
            if length <= 0:
                self._send(400, "application/json", b'{"error":"empty upload"}')
                return
            if length > MAX_UPLOAD_BYTES:
                self._send(413, "application/json", b'{"error":"file too large (max 20 MB)"}')
                return
            q = parse_qs(u.query)
            fname = os.path.basename(q.get("name", ["firmware.btf"])[0]) or "firmware.btf"
            flash = q.get("flash", ["w25q128"])[0]
            if flash not in ("w25q128", "zbit4m"):
                self._send(400, "application/json", b'{"error":"bad flash profile"}')
                return
            try:
                seconds = float(q.get("seconds", ["3.0"])[0])
                seconds = max(0.5, min(15.0, seconds))
            except ValueError:
                self._send(400, "application/json", b'{"error":"bad seconds"}')
                return
            ptt = q.get("ptt", ["1"])[0].lower() in ("1", "true", "yes")
            boot = q.get("boot", ["0"])[0].lower() in ("1", "true", "yes")
            raw = self.rfile.read(length)
            try:
                with RUN_LOCK:
                    rep = check_firmware(raw, fname, seconds=seconds, ptt=ptt, flash=flash, boot=boot)
                rep["report_html"] = render_html(rep)
                self._send(200, "application/json", json.dumps(rep).encode("utf-8"))
            except Exception as exc:
                self._send(400, "application/json", json.dumps({"error": str(exc)}).encode("utf-8"))

    srv = ThreadingHTTPServer((host, port), Handler)
    print("RT-950 Pro Pre-Flight Checker running at http://%s:%d  (Ctrl+C to stop)" % (host, port), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("firmware", nargs="?", help="path to .btf, .ffw, or raw mcu.bin")
    ap.add_argument("--spi", default="", help="optional SPI flash image override")
    ap.add_argument("--flash", choices=["w25q128", "zbit4m"], default="w25q128")
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--ptt", action="store_true", help="also test PTT TX/PA registers and release")
    ap.add_argument("--boot", action="store_true", help="boot through the real stock bootloader (work/bootloader.bin or RT950_BOOTLOADER)")
    ap.add_argument("--static-only", action="store_true", help="only run static header checks (no Renode)")
    ap.add_argument("--html", default="", help="write standalone HTML report to this path")
    ap.add_argument("--label", default="", help="name to show in the report instead of the file's")
    ap.add_argument("--json", default="", help="write JSON report to this path")
    ap.add_argument("--serve", action="store_true", help="start drag-and-drop web UI")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8951)
    a = ap.parse_args()

    if a.serve:
        serve(a.host, a.port)
        return
    if not a.firmware:
        ap.error("provide a firmware file or pass --serve")

    raw = open(a.firmware, "rb").read()
    beside = fwunpack.pack_beside(a.firmware)                # BARA's second file
    pack = open(beside, "rb").read() if beside else b""
    rep = check_firmware(
        raw,
        os.path.basename(a.firmware), pack=pack,
        seconds=a.seconds,
        ptt=a.ptt,
        flash=a.flash,
        spi_override=a.spi,
        static_only=a.static_only,
        boot=a.boot,
    )
    if a.label:
        rep["filename"] = a.label
    for c in rep["checks"]:
        print("[%-4s] %-16s %s" % (c["level"], c["check"], c["detail"]))
    print("PREFLIGHT %s: %d FAIL, %d WARN (%s, %d B)" % (
        rep["verdict"], rep["fails"], rep["warns"], rep["format"].upper(), rep["mcu_size"]))

    if a.html:
        os.makedirs(os.path.dirname(os.path.abspath(a.html)), exist_ok=True)
        open(a.html, "w", encoding="utf-8", newline="\n").write(render_html(rep))
        print("HTML report -> %s" % a.html)
    if a.json:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)), exist_ok=True)
        open(a.json, "w", encoding="utf-8").write(json.dumps(rep, indent=2) + "\n")
        print("JSON report -> %s" % a.json)

    sys.exit(1 if rep["verdict"] == "FAIL" else 0)


if __name__ == "__main__":
    main()
