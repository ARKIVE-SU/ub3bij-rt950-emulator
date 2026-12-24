# SPDX-License-Identifier: 0BSD
"""The start page's table of channels: a view of tools/channels.py. Keeps nothing: files come from the browser and go back."""
import base64
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import channels


def as_shown(row):
    """A CSV row in the words the page's lists know (5W -> Medium). A wrong row stays as it is, to be put right there."""
    try:
        return channels.to_row(int(row["Location"]), channels.to_record(row, channels.EMPTY)) or row
    except (ValueError, TypeError, ArithmeticError):
        return row


class Reader:
    """tools/ble_backup.py in the background: the radio's settings over Bluetooth, read only, kept in work/radio-backups/."""

    def __init__(self, root):
        self.root, self.proc, self.log, self.out = root, None, "", ""

    def start(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        d = os.path.join(self.root, "work", "radio-backups")
        os.makedirs(d, exist_ok=True)
        self.out = os.path.join(d, time.strftime("radio-%Y-%m-%d-%H%M%S.bin"))
        self.log = os.path.join(d, "last-reading.txt")
        cmd = [sys.executable, "-u", os.path.join("tools", "ble_backup.py"), "--out", self.out]
        if os.environ.get("RT950_BT_TCP"):                      # for tests: the emulator's --bt-port instead of a radio
            cmd += ["--tcp", os.environ["RT950_BT_TCP"]]
        with open(self.log, "wb") as f:
            self.proc = subprocess.Popen(cmd, cwd=self.root, env=dict(os.environ, PYTHONUTF8="1"),
                                         stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)

    def status(self):
        if self.proc is None:
            return {"state": "none"}
        with open(self.log, encoding="utf-8", errors="replace") as f:
            lines = [x.strip() for x in re.split(r"[\r\n]+", f.read()) if x.strip()]
        last = lines[-1] if lines else ""
        if self.proc.poll() is None:
            return {"state": "running", "text": last}
        if self.proc.returncode:
            return {"state": "failed", "text": "\n".join(lines[-2:])}      # why the last connection failed, and the end
        with open(self.out, "rb") as f:
            data = f.read()
        return {"state": "done", "name": os.path.basename(self.out), "file": base64.b64encode(data).decode(),
                "rows": channels.rows_of(data)}


def request(data):
    try:
        q = json.loads(data)
        if not all(isinstance(r, dict) for r in q["rows"]):
            raise TypeError
        return q["rows"], base64.b64decode(q.get("backup") or "")
    except (TypeError, KeyError, AttributeError, ValueError):
        raise ValueError("bad request")


def edited(data):
    """The page's backup with the page's channels -> (bytes, counts)."""
    rows, backup = request(data)
    return channels.apply(backup, rows)


def handle(path, data):
    """One request of the page -> what to answer. Raises ValueError with a text for the person."""
    if path == "/channels/open":
        return {"rows": channels.rows_of(data)}
    if path == "/channels/csv-in":
        return {"rows": [as_shown(r) for r in channels.parse_csv(data)]}
    if path == "/channels/csv-out":
        return {"file": base64.b64encode(channels.csv_text(request(data)[0]).encode("utf-8-sig")).decode()}
    new, count = edited(data)
    return {"file": base64.b64encode(new).decode(), "count": count}


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>RT-950 Pro: channels</title><style>
body{background:#1b1d21;color:#ddd;font:15px/1.5 system-ui,sans-serif;max-width:1140px;color-scheme:dark;margin:32px auto;padding:0 20px}
h1{font-size:24px;margin:0 0 4px}p{color:#9aa;margin:6px 0}a{color:#6cc4d8}
button,label.b{display:inline-block;font:inherit;color:#fff;background:#187f93;border:0;border-radius:8px;padding:8px 14px;cursor:pointer;margin:12px 8px 8px 0}
.g{background:#2f343b!important}button:disabled{opacity:.45;cursor:default}label.b input{position:absolute;opacity:0;width:1px}
button:focus-visible,label.b:focus-within,input:focus,select:focus{outline:2px solid #6cc4d8}
[hidden]{display:none!important}.w{overflow-x:auto}table{border-collapse:collapse;width:100%}th{text-align:left;color:#9aa;font-weight:500;padding:6px 4px;white-space:nowrap}
td{padding:2px 4px;border-top:1px solid #2b2f35}td input,td select{font:inherit;color:#eee;background:#24282e;border:1px solid #3a4048;border-radius:6px;padding:4px 6px;box-sizing:border-box}
td input[type=checkbox]{width:18px;height:18px}.x{background:none;color:#c88;margin:0;padding:4px 8px}#msg{white-space:pre-wrap;min-height:1.5em}.err{color:#f0a090}
</style></head><body><p><a href="/" data-t="back"></a></p><h1 data-t="h"></h1><p data-t="sub"></p>
<button id="ble" data-t="ble"></button><label class="b g"><span data-t="open"></span><input id="bin" type="file" accept=".bin"></label>
<label class="b g"><span data-t="cin"></span><input id="cin" type="file" accept=".csv,.txt"></label>
<button class="g" id="cout" data-t="cout"></button><button id="save" data-t="save"></button><button class="g" id="show" data-t="show"></button>
<div id="msg" role="status"></div><div class="w"><table hidden><thead><tr id="head"></tr></thead><tbody id="rows"></tbody></table></div>
<button class="g" id="add" data-t="add" hidden></button>
<script>
const T={ru:{back:"← к эмулятору",h:"Каналы рации таблицей",sub:"Снимите или откройте копию рации (заводская прошивка), поправьте каналы и сохраните новую копию. Исходный файл не меняется, в рацию ничего не пишется, всё остаётся на этом компьютере.",
ble:"Снять копию по Bluetooth",how:"Включите Bluetooth в меню рации, закройте программу на телефоне и положите рацию рядом с компьютером. На время чтения рация покажет «Program…», не выключайте её. Обычно это несколько минут.",
look:"Ищу рацию…",r1:"Читаю рацию: ",r2:"Проверяю вторым чтением: ",again:"Связь оборвалась, подключаюсь снова…",kept:n=>"Копия снята и лежит в папке work/radio-backups: "+n+". В ней ваш позывной и каналы, не выкладывайте её.\nКалибровка этой рации теперь подставится и в эмулятор: заводской прошивке и Ferrite.",
none:"Рация не найдена. Включён ли в ней Bluetooth, и есть ли Bluetooth у компьютера?",nob:"Нет библиотеки Bluetooth. В архиве для Windows она есть; иначе: pip install bleak",fail:"Не получилось прочитать рацию: ",
open:"Открыть копию рации",cin:"Взять таблицу CSV",cout:"Сохранить CSV",save:"Сохранить новую копию",show:"Показать в эмуляторе",wait:"Включаю рацию с этими каналами и настройками, обычно 15–30 секунд…",shown:"Рация включена: ",nofw:"Сначала перетащите заводскую прошивку (файл с сайта Radtel) на стартовую страницу.",add:"Добавить канал",
cols:["№","Имя","Частота, МГц","Сдвиг","на, МГц","Тон","значение","Режим","Мощность","Скан",""],
dup:{"":"нет","+":"+","-":"−",split:"передача на","off":"приём"},tone:{"":"нет",Tone:"CTCSS пер.",TSQL:"CTCSS оба",DTCS:"DCS",Cross:"разные"},
mode:{FM:"FM",NFM:"FM узкая",AM:"AM"},pow:{High:"большая",Medium:"средняя",Low:"малая"},del:"Удалить канал",
got:n=>"Каналов: "+n,csv:n=>"Каналов в таблице: "+n+". Прежний список заменён.",done:c=>`Готово. Каналов: ${c.total}, новых ${c.added}, изменено ${c.changed}, удалено ${c.removed}.`,
name:"Имена не латиницей на живой рации не проверялись."},
en:{back:"← to the emulator",h:"The radio's channels as a table",sub:"Make or open a backup of the radio (stock firmware), edit the channels and save a new copy. The first file stays as it is, nothing is written to a radio, and everything stays on this computer.",
ble:"Read my radio by Bluetooth",how:"Turn Bluetooth on in the radio's menu, close the phone app and put the radio next to the computer. The radio shows “Program…” meanwhile; don't switch it off. It usually takes some minutes.",
look:"Looking for the radio…",r1:"Reading: ",r2:"Checking with a second reading: ",again:"The link dropped, connecting again…",kept:n=>"The backup is in the folder work/radio-backups: "+n+". It holds your callsign and channels: keep it private.\nThis radio's calibration will now be used in the emulator too, by stock and Ferrite.",
none:"No radio found. Is Bluetooth on in its menu, and does this computer have Bluetooth?",nob:"The Bluetooth library is missing. The Windows archive has it; otherwise: pip install bleak",fail:"Could not read the radio: ",
open:"Open a backup",cin:"Take a CSV",cout:"Save CSV",save:"Save a new copy",show:"Show in the emulator",wait:"Starting the radio with these channels and settings, usually 15-30 seconds…",shown:"The radio is on: ",nofw:"First drop the stock firmware (the file from Radtel's site) on the start page.",add:"Add a channel",
cols:["No.","Name","Frequency, MHz","Shift","by, MHz","Tone","value","Mode","Power","Scan",""],
dup:{"":"none","+":"+","-":"−",split:"transmit on","off":"receive only"},tone:{"":"none",Tone:"CTCSS sent",TSQL:"CTCSS both",DTCS:"DCS",Cross:"different"},
mode:{FM:"FM",NFM:"narrow FM",AM:"AM"},pow:{High:"high",Medium:"medium",Low:"low"},del:"Delete the channel",
got:n=>n+" channels",csv:n=>n+" channels in the table. The list before is replaced.",done:c=>`Done. ${c.total} channels: ${c.added} new, ${c.changed} changed, ${c.removed} removed.`,
name:"Names in letters other than English have not been checked on a real radio."}};
const t=T[navigator.language.startsWith("ru")?"ru":"en"],$=i=>document.getElementById(i);document.documentElement.lang=t===T.ru?"ru":"en";
document.querySelectorAll("[data-t]").forEach(e=>e.textContent=t[e.dataset.t]);
for(const c of t.cols){const h=document.createElement("th");h.textContent=c;$("head").append(h)}
let rows=[],backup=null,name="radio";
const msg=(s,e)=>{$("msg").textContent=s;$("msg").className=e?"err":""};
async function post(u,b){const r=await fetch(u,{method:"POST",headers:{"X-RT950":"1"},body:b});const j=await r.json();if(!r.ok)throw Error(j.error);return j}
const RU=[[/^row (\d+) \(channel (.*?)\): /,"строка $1 (канал $2): "],[/frequency (.*) MHz/,"частота $1 МГц не подходит, нужно от 1 до 999,99999"],[/tone (.*) Hz/,"тон $1 Гц не подходит"],[/DCS code (\d+).*/,"нет такого кода DCS: $1"],
[/Mode '(.*)': .*/,"режим $1: заводская прошивка знает только FM, узкую FM и AM"],[/not a number: (.*)/,"не число: $1"],[/invalid literal.*/,"номер канала должен быть числом"],[/this channel is there twice/,"такой номер уже есть"],[/the radio has channels 1 to (\d+)/,"номера каналов: от 1 до $1"],
[/channels 281 to 284 are.*/,"каналы 281–284 не поддерживаются, как и в программе производителя"],[/the radio has no letter (.*)/,"в рации нет таких букв: $1"],[/(\d+) bytes: a backup.*has (\d+)/,"Это не копия рации: в файле $1 байт, а должно быть $2."],[/no channels, or not a CHIRP CSV.*/,"В файле нет каналов, или это не таблица CHIRP: нужны столбцы Location и Frequency."]];
const say=m=>t!==T.ru?m:m.split("\n").map(l=>RU.reduce((x,[a,b])=>x.replace(a,b),l)).join("\n");
const safe=f=>async(...a)=>{try{await f(...a)}catch(e){msg(say(e.message),1)}};
const b64=b=>new Promise(ok=>{const r=new FileReader();r.onload=()=>ok(r.result.split(",")[1]);r.readAsDataURL(b)});
function down(file,n){const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([Uint8Array.from(atob(file),c=>c.charCodeAt(0))]));a.download=n;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),9e3)}
const field=r=>({Tone:"rToneFreq",TSQL:"cToneFreq",DTCS:"DtcsCode"})[r.Tone];
function draw(){const B=$("rows");B.textContent="";
 rows.forEach((r,n)=>{const tr=document.createElement("tr"),label=k=>t.cols[k]+", "+r.Location;
  const cell=e=>{const d=document.createElement("td");d.append(e);tr.append(d);return e};
  const inp=(k,f,w)=>{const e=document.createElement("input");e.value=f?r[f]:"";e.style.width=w;e.disabled=!f;e.setAttribute("aria-label",label(k));e.onchange=()=>{r[f]=e.value.trim()};return cell(e)};
  const sel=(k,f,o,again)=>{const e=document.createElement("select");for(const v in o)e.add(new Option(o[v],v,false,(r[f]||"")===v));if(r[f]&&!(r[f] in o))e.add(new Option(r[f],r[f],true,true));e.style.maxWidth="128px";e.setAttribute("aria-label",label(k));e.onchange=()=>{const was=r[f]||"";r[f]=e.value;if(f==="Duplex"&&(["split","off"].includes(was)||e.value==="split"))r.Offset="";else if(f==="Duplex"&&was==="-"&&e.value==="off"&&r.Offset)r.Offset="-"+r.Offset;if(again)draw()};return cell(e)};
  inp(0,"Location","58px");inp(1,"Name","130px");inp(2,"Frequency","104px");sel(3,"Duplex",t.dup,1);inp(4,["+","-","split"].includes(r.Duplex)?"Offset":"","84px");
  sel(5,"Tone",t.tone,1);inp(6,field(r),"70px");sel(7,"Mode",t.mode);sel(8,"Power",t.pow);
  const c=document.createElement("input");c.type="checkbox";c.checked=r.Skip!=="S";c.setAttribute("aria-label",label(9));c.onchange=()=>{r.Skip=c.checked?"":"S"};cell(c);
  const x=document.createElement("button");x.className="x";x.textContent="✕";x.title=t.del;x.setAttribute("aria-label",t.del+" "+r.Location);x.onclick=()=>{rows.splice(n,1);draw()};cell(x);B.append(tr)});
 document.querySelector("table").hidden=!rows.length;$("add").hidden=!backup&&!rows.length;$("save").disabled=$("show").disabled=!backup||!rows.length;$("cout").disabled=!rows.length}
$("bin").onchange=safe(async e=>{const f=e.target.files[0];e.target.value="";if(!f)return;const j=await post("/channels/open",f);backup=await b64(f);name=f.name.replace(/\.bin$/i,"");rows=j.rows;draw();msg(t.got(rows.length))});
async function watch(){const s=await(await fetch("/channels/ble",{headers:{"X-RT950":"1"}})).json(),b=$("ble");b.disabled=s.state==="running";
 if(s.state==="running"){const m=/(reading|checking): *(\d+)%/.exec(s.text);msg(t.how+"\n"+(m?(m[1]==="reading"?t.r1:t.r2)+m[2]+" %":/^connection/.test(s.text)&&!/no radio found/.test(s.text)?t.again:t.look));setTimeout(safe(watch),700)}
 else if(s.state==="failed")msg(/needs the bleak/.test(s.text)?t.nob:/no radio found|not available|not turned on/i.test(s.text)?t.none:t.fail+s.text,1);
 else if(s.state==="done"){backup=s.file;name=s.name.replace(/\.bin$/,"");rows=s.rows;draw();msg(t.kept(s.name)+"\n"+t.got(rows.length))}}
$("ble").onclick=safe(async()=>{await post("/channels/ble-start");await watch()});
$("cin").onchange=safe(async e=>{const f=e.target.files[0];e.target.value="";if(!f)return;rows=(await post("/channels/csv-in",f)).rows;draw();msg(t.csv(rows.length))});
$("cout").onclick=safe(async()=>down((await post("/channels/csv-out",JSON.stringify({rows}))).file,name+"-channels.csv"));
$("save").onclick=safe(async()=>{const j=await post("/channels/save",JSON.stringify({rows,backup}));down(j.file,name+"-new.bin");
 msg(t.done(j.count)+(rows.some(r=>/[^\x00-\x7f]/.test(r.Name||""))?"\n"+t.name:""))});
$("show").onclick=safe(async()=>{const w=window.open("about:blank");$("show").disabled=true;msg(t.wait);
 try{await post("/channels/show",JSON.stringify({rows,backup}));let s;
  do{await new Promise(r=>setTimeout(r,700));s=await(await fetch("/status")).json()}while(s.state==="starting");
  if(s.state!=="ready")throw Error(s.error||s.state);const u="http://127.0.0.1:"+s.port+"/",a=document.createElement("a");
  if(w)w.location=u;msg(t.shown);a.href=a.textContent=u;a.target="_blank";$("msg").append(a)}
 catch(e){if(w)w.close();throw e.message==="no stock firmware yet"?Error(t.nofw):e}finally{$("show").disabled=false}});
$("add").onclick=()=>{const used=new Set(rows.map(r=>+r.Location));let n=1;while(used.has(n)||(n>280&&n<285))n++;
 rows.push({Location:n,Name:"",Frequency:"",Duplex:"",Offset:"",Tone:"",rToneFreq:"88.5",cToneFreq:"88.5",DtcsCode:"023",DtcsPolarity:"NN",RxDtcsCode:"023",Mode:"FM",Skip:"",Power:"High"});draw();$("rows").lastChild.querySelectorAll("input")[1].focus()};
draw();
</script></body></html>"""
