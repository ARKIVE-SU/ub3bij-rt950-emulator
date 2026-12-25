# SPDX-License-Identifier: 0BSD
"""The start page's "Apps" part: the App Store of the CEC Dock firmware, installed into the emulated radio.

Used by emu/start.py; the work on the flash image is tools/cec_apps.py. The list, the apps and the firmware come from
their author's GitHub when this page is opened or a button is pressed, and stay on this computer.
"""
import hashlib
import json
import os
import re
import sys
import threading
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import cec_apps  # noqa: E402

WORK = os.path.join(ROOT, "work")
FONTS = os.path.join(WORK, "cec-fonts.img")
RELEASES = "https://api.github.com/repos/phdlee/RT950-AppStore/releases?per_page=10"
lock = threading.Lock()
known = []                                                   # the store's list, asked for once a session
data_files = []                                              # and its files for disk0
icons = {}


def is_cec(fw):
    with open(os.path.join(WORK, fw, "mcu.bin"), "rb") as f:
        return cec_apps.is_cec(f.read())


def flash_of(fw):
    with open(os.path.join(WORK, fw, "spi.img"), "rb") as f:
        return bytearray(f.read())


def keep(fw, flash):
    path = os.path.join(WORK, fw, "spi.img")
    with open(path + ".new", "wb") as f:
        f.write(flash)
    os.replace(path + ".new", path)


def fonts(fw, again=False):
    """The letters apps write with -> are they there now?"""
    flash = flash_of(fw)
    if cec_apps.has_fonts(flash):
        return True
    try:
        if not os.path.exists(FONTS):
            if fonts.failed and not again:
                return False
            data = cec_apps.fonts_image(15)
            with open(FONTS, "wb") as f:
                f.write(data)
        with open(FONTS, "rb") as f:
            cec_apps.add_fonts(flash, f.read())
    except (OSError, ValueError, EOFError):
        fonts.failed = True
        return False
    keep(fw, flash)
    return True


fonts.failed = False


def install(fw, name, data):
    """A .cpk, .cecpatch or .zip into the radio's flash -> what was installed"""
    with lock:
        flash = flash_of(fw)
        try:
            done = cec_apps.add_file(flash, name, data)
        except zipfile.BadZipFile:
            raise ValueError("%s is damaged: download it again" % name)
        keep(fw, flash)
    return [re.sub(r" \(\w+\) at 0x\w+$", "", d) for d in done]


def release():
    """CEC Dock's newest release from its author's page: (file name, bytes)"""
    for rel in json.loads(cec_apps.fetch(RELEASES)):
        for a in rel["assets"]:
            if re.fullmatch(r"CECRT950Pro[\w.\-]*\.zip", a["name"]):
                data = cec_apps.fetch(a["browser_download_url"])
                want = (a.get("digest") or "").partition("sha256:")[2]
                if want and hashlib.sha256(data).hexdigest() != want:
                    raise ValueError("%s does not match GitHub's SHA-256 sum" % a["name"])
                return a["name"], data
    raise ValueError("no CEC Dock release found")


def icon(slug):
    """An app's picture (PNG), or None"""
    if slug not in icons:
        path = next((a["icon"] for a in known if a["slug"] == slug), "")
        if not re.fullmatch(r"apps/[\w.\-]+/[\w.\-]+/icon\.png", path) or ".." in path:
            return None
        try:
            data = cec_apps.fetch(cec_apps.STORE + path, 20)
        except OSError:
            return None
        icons[slug] = data if data[:4] == b"\x89PNG" else None
    return icons[slug]


def ask_store():
    if not known:
        found, shared = cec_apps.catalog(), cec_apps.shared()
        known[:], data_files[:] = found, shared


def listing(fw):
    """Everything the page shows"""
    on_disk = {}
    out = {"fw": fw, "installed": [], "files": [], "disk": 0, "free": 0, "fonts": True, "skin": True, "apps": [], "error": ""}
    if fw:
        out["fonts"] = fonts(fw)
        flash = flash_of(fw)
        packs = [p for _, p in cec_apps.installed(flash)]
        out["installed"] = [{"name": p["name"], "version": p["version"]} for p in packs]
        out["skin"] = any(p["kind"] == "skin" for p in packs)
        out["free"] = sum(n for _, n in cec_apps.gaps(flash)) >> 10
        on_disk = {name: hashlib.sha256(cec_apps.read_file(flash, name)).hexdigest() for name in cec_apps.files(flash)}
        out["files"] = sorted(on_disk)
        out["disk"] = cec_apps.disk_free(flash) >> 10
    try:
        ask_store()
        out["apps"] = [{k: a.get(k) for k in ("slug", "name", "version", "author", "desc", "about", "categories", "size")} for a in known]
        out["apps"] += [{"slug": e["slug"], "name": e["title"], "version": e["target"], "author": e["by"], "desc": e["summary"], "about": e["desc"],
                         "categories": ["data"], "size": e["size"], "data": True, "have": on_disk.get(e["target"]) == e["sha256"]} for e in data_files]
    except (OSError, ValueError, KeyError) as e:
        out["error"] = str(e)
    return out


def handle(path, q, data, firmwares, add_firmware):
    """POST /apps/... -> the answer for the page"""
    if path == "/apps/dock":
        name, z = release()
        return {"fw": add_firmware(name, z)}
    fw = q.get("fw", "")
    if fw not in firmwares or not is_cec(fw):
        raise ValueError("no CEC Dock firmware here yet")
    if path == "/apps/fonts":
        if not fonts(fw, True):
            raise ValueError("the fonts could not be downloaded")
        return {}
    if path == "/apps/get":
        ask_store()
        if q.get("data"):
            entry = next((e for e in data_files if e["slug"] == q.get("slug")), None)
            if entry is None:
                raise ValueError("the store has no such file")
            with lock:
                flash = flash_of(fw)
                done = cec_apps.add_shared(flash, entry)
                keep(fw, flash)
            return {"done": done}
        return {"done": install(fw, q.get("slug", ""), cec_apps.from_store(q.get("slug", ""), known))}
    if path == "/apps/remove":
        with lock:
            flash = flash_of(fw)
            if not (cec_apps.remove_file if q.get("file") else cec_apps.remove)(flash, q.get("name", "")):
                raise ValueError("not installed")
            keep(fw, flash)
        return {}
    raise ValueError("not found")


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>RT-950 Pro emulator: apps</title><style>
body{background:#1b1d21;color:#ddd;font:16px/1.5 system-ui,sans-serif;max-width:900px;margin:32px auto;padding:0 20px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:26px 0 8px}p{color:#9aa;margin:6px 0}a{color:#6cc4d8}
button,input,select{font:inherit;color:#fff;background:#2f343b;border:0;border-radius:8px;padding:7px 13px}
button{cursor:pointer}button.main{background:#187f93}button:disabled{opacity:.5;cursor:default}
button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid #6cc4d8}
#bar{display:flex;gap:10px;flex-wrap:wrap;margin:10px 0}#bar input{flex:1;min-width:180px}
#msg{min-height:26px;font-weight:600;margin:10px 0}#msg.err{color:#ff7b6b}
.app{display:grid;grid-template-columns:52px 1fr auto;gap:14px;align-items:center;padding:10px 0;border-top:1px solid #30353c}
.app img{width:52px;height:52px;border-radius:12px;background:#24282e}.app b{color:#fff}.app small{color:#9aa}
.file{display:grid;place-items:center;width:52px;height:52px;border-radius:12px;background:#24282e;color:#9cc;font-weight:600}
.app div p{margin:0;color:#bbc}.chip{display:inline-flex;gap:6px;align-items:center;background:#24282e;border-radius:8px;padding:4px 6px 4px 12px;margin:0 8px 8px 0}
.chip button{padding:2px 8px;background:#3a4048}
</style></head><body>
<p><a href="/" data-t="back"></a></p><h1 data-t="h"></h1><p data-t="sub"></p>
<div id="msg" role="status"></div>
<div id="none" hidden><p data-t="need"></p><button id="dock" class="main" data-t="dock"></button></div>
<div id="have" hidden><button id="go" class="main" data-t="go"></button>
<p id="noskin" hidden><span data-t="noskin"></span> <button id="skin" class="main" data-t="skin"></button></p>
<p id="nofont" hidden><span data-t="nofont"></span> <button id="font" data-t="again"></button></p>
<h2 data-t="inst"></h2><div id="inst"></div><p id="free"></p><div id="files"></div></div>
<h2 data-t="store"></h2><div id="bar"><input id="q" type="search"><select id="cat"></select></div><div id="list"></div>
<script>
const T={ru:{back:"← К прошивкам",h:"Приложения для CEC Dock",sub:"Магазин приложений прошивки CEC Dock. Здесь их можно попробовать без рации. Приложения и прошивку сделали их авторы, они скачиваются со страницы автора на GitHub.",
need:"Сначала нужна сама прошивка CEC Dock. Её можно взять у автора одной кнопкой или перетащить его файл .zip на стартовую страницу.",dock:"Скачать CEC Dock и поставить",
go:"Включить рацию",nofont:"Шрифты для приложений не скачались: вместо букв будет пусто.",again:"Скачать ещё раз",noskin:"Без оформления (Basic Skin) у рации почти пустой экран и нет меню.",skin:"Поставить Basic Skin",inst:"Установлено",store:"Магазин",
free:(n,d)=>"Свободно "+n+" КБ для приложений и "+d+" КБ для файлов. Новое появится в меню рации после включения.",q:"Поиск",all:"Все разделы",add:"Поставить",upd:"Обновить",del:"Убрать ",has:"Стоит",load:"Загружаю список…",
wait:n=>"Ставлю: "+n+"…",done:n=>"Готово: "+n,fail:"Список магазина не загрузился: ",dl:"Скачиваю прошивку и ставлю…",st:"Включаю рацию, обычно 15–30 секунд…",kb:"КБ",
c:{data:"файлы данных: станции, списки",radio:"радио",digital:"цифровые виды",aprs:"APRS",satellite:"спутники",gps:"GPS",tools:"инструменты",utility:"полезное",game:"игры",emulator:"эмуляторы",skin:"оформление",input:"клавиатуры",audio:"звук",logging:"журналы",emergency:"аварийная связь",learning:"учёба",system:"система"}},
en:{back:"← Firmwares",h:"Apps for CEC Dock",sub:"The App Store of the CEC Dock firmware, to try without a radio. The apps and the firmware are their authors' work and are downloaded from the author's page on GitHub.",
need:"The CEC Dock firmware itself comes first. Get it from its author with one button, or drop its .zip on the start page.",dock:"Download and install CEC Dock",
go:"Switch the radio on",nofont:"The fonts for apps could not be downloaded: there will be no text in them.",again:"Try again",noskin:"Without a skin (Basic Skin) the radio has an almost empty screen and no menu.",skin:"Install Basic Skin",inst:"Installed",store:"Store",
free:(n,d)=>n+" KB free for apps, "+d+" KB for files. New apps are in the radio's menu after it is switched on.",q:"Search",all:"All categories",add:"Install",upd:"Update",del:"Remove ",has:"Installed",load:"Loading the list…",
wait:n=>"Installing "+n+"…",done:n=>"Done: "+n,fail:"The store's list could not be loaded: ",dl:"Downloading and installing the firmware…",st:"Starting the radio, usually 15-30 seconds…",kb:"KB",c:{data:"data files: stations, lists"}}};
const t=T[navigator.language.startsWith("ru")?"ru":"en"],$=i=>document.getElementById(i);document.documentElement.lang=t===T.ru?"ru":"en";
document.querySelectorAll("[data-t]").forEach(e=>e.textContent=t[e.dataset.t]);$("q").placeholder=t.q;$("q").setAttribute("aria-label",t.q);$("cat").setAttribute("aria-label",t.all);
let S={apps:[],installed:[]},busy=false;
const msg=(s,e)=>{$("msg").textContent=s;$("msg").className=e?"err":""};
const el=(n,o={},...k)=>{const e=Object.assign(document.createElement(n),o);e.append(...k);return e};
async function post(u){const r=await fetch(u,{method:"POST",headers:{"X-RT950":"1"}});const j=await r.json();if(!r.ok)throw Error(j.error);return j}
async function act(text,f){if(busy)return;busy=true;draw();msg(text);try{const m=await f();await load();msg(typeof m=="string"?m:"")}catch(e){msg(e.message,1)}finally{busy=false;draw()}}
const fw=()=>"fw="+encodeURIComponent(S.fw);
const get=(slug,name,data)=>act(t.wait(name),async()=>{const j=await post("/apps/get?"+fw()+(data?"&data=1":"")+"&slug="+encodeURIComponent(slug));return t.done(j.done.join(", "))});
async function load(){const r=await fetch("/apps/list",{headers:{"X-RT950":"1"}});S=await r.json();if(S.error)msg(t.fail+S.error,1);
 const c=$("cat"),was=c.value;c.replaceChildren(el("option",{value:"",textContent:t.all}));
 for(const n of [...new Set(S.apps.flatMap(a=>a.categories||[]))].sort())c.append(el("option",{value:n,textContent:t.c[n]||n}));c.value=was;draw()}
function draw(){$("none").hidden=!("fw" in S)||!!S.fw;$("noskin").hidden=S.skin!==false;$("have").hidden=!S.fw;$("nofont").hidden=S.fonts!==false;document.querySelectorAll("#dock,#go,#font,#skin").forEach(b=>b.disabled=busy);
 $("free").textContent=t.free(S.free||0,S.disk||0);
 const chip=(name,text,file)=>{const b=el("button",{textContent:"×",title:t.del+name,disabled:busy,onclick:()=>act("",()=>post("/apps/remove?"+fw()+file+"&name="+encodeURIComponent(name)))});b.setAttribute("aria-label",t.del+name);
  return el("span",{className:"chip"},text,b)};
 $("inst").replaceChildren(...S.installed.map(p=>chip(p.name,p.name+" "+p.version,"")));$("files").replaceChildren(...(S.files||[]).map(n=>chip(n,n,"&file=1")));
 const q=$("q").value.toLowerCase(),c=$("cat").value,have=Object.fromEntries(S.installed.map(p=>[p.name,p.version]));
 $("list").replaceChildren(...S.apps.filter(a=>(!c||(a.categories||[]).includes(c))&&(a.name+" "+a.desc+" "+a.author+" "+a.slug).toLowerCase().includes(q)).map(a=>{
  const same=a.data?a.have:have[a.name]===a.version,b=el("button",{textContent:same?t.has:a.name in have?t.upd:t.add,disabled:busy||same||!S.fw,onclick:()=>get(a.slug,a.name,a.data)});
  b.setAttribute("aria-label",b.textContent+" "+a.name);
  return el("div",{className:"app",title:a.about||""},a.data?el("span",{className:"file",textContent:a.version.split(".").pop()}):el("img",{loading:"lazy",alt:"",src:"/apps/icon?slug="+encodeURIComponent(a.slug)}),el("div",{},el("b",{textContent:a.name})," ",el("small",{textContent:a.version+" · "+a.author+" · "+Math.ceil(a.size/1024)+" "+t.kb}),el("p",{textContent:a.desc})),b)}))}
$("q").oninput=$("cat").onchange=draw;
$("dock").onclick=()=>act(t.dl,async()=>{await post("/apps/dock")});$("font").onclick=()=>act("",()=>post("/apps/fonts?"+fw()).then(()=>""));
$("skin").onclick=()=>get("basic-skin","Basic Skin");
$("go").onclick=async()=>{busy=true;draw();msg(t.st);try{await post("/run?"+fw());(async function wait(){const s=await(await fetch("/status")).json();
 if(s.state=="ready"){location.href="http://127.0.0.1:"+s.port+"/";return}if(s.state=="failed"){msg(s.error,1);busy=false;draw();return}setTimeout(wait,700)})()}catch(e){msg(e.message,1);busy=false;draw()}};
msg(t.load);load().then(()=>S.error||msg("")).catch(e=>msg(e.message,1));
</script></body></html>"""
