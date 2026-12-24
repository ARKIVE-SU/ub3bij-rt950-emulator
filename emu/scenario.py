#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Declarative JSON scenario runner for automated RT-950 Pro firmware testing.

    python emu/scenario.py tests/scenarios/pocketfox_console.json --image work/pocketfox-rt950pro-0.9.5/mcu.bin
    python emu/scenario.py tests/scenarios/hiram_knob_and_audio.json --validate-only
"""
import argparse
import io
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
TOOLS = os.path.join(ROOT, "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import run  # noqa: E402
from webui import MATRIX, PINS, Monitor, ppm_to_png  # noqa: E402
import wavinfo  # noqa: E402

REQUIRED_FIELDS = {
    "run_for": ["seconds"],
    "press": ["key"],
    "hold": ["key", "down"],
    "knob": ["steps"],
    "signal": ["mhz"],
    "signal_dcs": ["mhz", "dcs"],
    "clear_air": [],
    "mic_level": ["amplitude"],
    "gps_fix": ["lat", "lon"],
    "battery_dynamic": ["enable"],
    "adc_temp": ["celsius"],
    "power_enforce": ["enable"],
    "power_switch": ["on"],
    "si_station": ["freq"],
    "ft8_stream": ["message"],
    "aprs_stream": ["src", "info"],
    "spi_dump": ["out"],
    "uart_write": ["text"],
    "monitor": ["cmd"],
    "screenshot": ["out"],
    "repeat": ["count", "steps"],
    "assert_radio": [],
    "assert_tx_power": [],
    "assert_battery": [],
    "assert_temp": [],
    "assert_speaker": ["contains"],
    "assert_halted": ["equals"],
    "assert_tuned_hz": [],
    "assert_reg": ["reg", "equals"],
    "assert_power": ["contains"],
    "assert_uart_contains": ["text"],
    "assert_audio": ["file"],
    "assert_screen_matches": ["ref"],
}


def validate_steps(steps, prefix="") -> list:
    errs = []
    if not isinstance(steps, list) or not steps:
        return [prefix + "steps must be a non-empty list"]
    for i, st in enumerate(steps):
        loc = "%s[%d]" % (prefix, i)
        if not isinstance(st, dict):
            errs.append("%s: step must be an object" % loc)
            continue
        op = st.get("op")
        if op not in REQUIRED_FIELDS:
            errs.append("%s: unknown op %r" % (loc, op))
            continue
        for req in REQUIRED_FIELDS[op]:
            if req not in st:
                errs.append("%s (%s): missing required field %r" % (loc, op, req))
        if op == "repeat":
            errs.extend(validate_steps(st.get("steps"), loc + ".steps"))
    return errs


def validate_scenario(doc: dict) -> list:
    errs = []
    if not isinstance(doc, dict):
        return ["scenario root must be a JSON object"]
    if not isinstance(doc.get("name"), str) or not doc["name"].strip():
        errs.append("missing non-empty 'name' string")
    errs.extend(validate_steps(doc.get("steps"), "steps"))
    return errs


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _parse_int(s: str) -> int:
    s = s.strip().strip('"')
    return int(s, 16) if s.lower().startswith("0x") else int(s)


class Runner:
    def __init__(self, mon: Monitor, out_dir: str):
        self.mon = mon
        self.out_dir = out_dir
        self.uart_buf = {}
        self.uart_sock = {}
        self.uart_lock = threading.Lock()
        self.assertions = 0
        self.failures = []
        self.screen_diffs = 0

    def attach_uart(self, port: int) -> None:
        if port in self.uart_sock:
            return
        tp = _free_port()
        self.mon.do('emulation CreateServerSocketTerminal %d "scen_uart%d" false' % (tp, port))
        self.mon.do("connector Connect sysbus.usart%d scen_uart%d" % (port, port))
        sock = socket.create_connection(("127.0.0.1", tp), timeout=10)
        sock.settimeout(None)
        self.uart_sock[port] = sock
        self.uart_buf[port] = bytearray()
        threading.Thread(target=self._reader, args=(port, sock), daemon=True).start()

    def _reader(self, port: int, sock: socket.socket) -> None:
        while True:
            try:
                d = sock.recv(4096)
            except OSError:
                return
            if not d:
                return
            with self.uart_lock:
                self.uart_buf[port].extend(d)

    def uart_text(self, port: int) -> str:
        time.sleep(0.1)
        with self.uart_lock:
            return bytes(self.uart_buf.get(port, b"")).decode("utf-8", errors="replace")

    def close(self) -> None:
        for s in self.uart_sock.values():
            try:
                s.close()
            except OSError:
                pass
        self.uart_sock.clear()

    def _check(self, ok: bool, msg: str) -> None:
        self.assertions += 1
        if ok:
            print("[PASS] %s" % msg)
        else:
            print("[FAIL] %s" % msg)
            self.failures.append(msg)

    def run_steps(self, steps: list) -> None:
        for st in steps:
            op = st["op"]
            if op == "repeat":
                for _ in range(int(st["count"])):
                    self.run_steps(st["steps"])
            elif op == "run_for":
                self.mon.do('emulation RunFor "%s"' % st["seconds"])
            elif op == "press":
                key = st["key"].upper()
                if key not in MATRIX:
                    raise ValueError("unknown matrix key %r" % key)
                self.mon.do('keypad Press "%s" %d' % (key, int(st.get("ms", 150))))
            elif op == "hold":
                key = st["key"].upper()
                down = bool(st["down"])
                if key in PINS:
                    self.mon.do('board Set "%s" %s' % (PINS[key], "false" if down else "true"))
                elif key in MATRIX:
                    self.mon.do('keypad Hold "%s" %s' % (key, "true" if down else "false"))
                else:
                    raise ValueError("unknown key %r" % key)
            elif op == "knob":
                self.mon.do("board Knob %d" % int(st["steps"]))
            elif op == "ft8_stream":
                wav = os.path.join(self.out_dir, "scen_ft8.wav")
                cmd = [
                    sys.executable,
                    os.path.join(HERE, "ft8gen.py"),
                    str(st["message"]),
                    wav,
                    "--hz", str(st.get("hz", 1000)),
                    "--rate", str(st.get("rate", 12000)),
                    "--snr", str(st.get("snr", 10)),
                    "--slots", str(st.get("slots", 2)),
                ]
                subprocess.run(cmd, check=True)
                wav_fwd = wav.replace("\\", "/")
                if st.get("loop"):
                    self.mon.do("adc1 Stream @%s true" % wav_fwd)
                else:
                    self.mon.do("adc1 Stream @%s" % wav_fwd)
            elif op == "aprs_stream":
                wav = os.path.join(self.out_dir, "scen_aprs.wav")
                cmd = [
                    sys.executable,
                    os.path.join(TOOLS, "aprsgen.py"),
                    wav,
                    "--src", str(st["src"]),
                    "--dst", str(st.get("dst", "APZ950-0")),
                    "--path", str(st.get("path", "WIDE1-1")),
                    "--info", str(st["info"]),
                    "--rate", str(st.get("rate", 12000)),
                ]
                subprocess.run(cmd, check=True)
                wav_fwd = wav.replace("\\", "/")
                if "mhz" in st:
                    hz = round(float(st["mhz"]) * 1e6)
                    dbm = float(st.get("dbm", -73))
                    tone = float(st.get("tone_hz", 0))
                    self.mon.do('bk0 SignalAudio %d %g %g "%s"' % (hz, dbm, tone, wav_fwd))
                else:
                    self.mon.do("adc1 Stream @%s%s" % (wav_fwd, " true" if st.get("loop") else ""))
            elif op == "spi_dump":
                out_p = st["out"]
                if not os.path.isabs(out_p):
                    out_p = os.path.join(self.out_dir, out_p)
                self.mon.do('spi2.spiFlash Dump "%s"' % out_p.replace("\\", "/"))
            elif op == "signal":
                hz = round(float(st["mhz"]) * 1e6)
                self.mon.do("bk0 SignalTone %d %s %s" % (hz, float(st.get("dbm", -73.0)), float(st.get("ctcss_hz", 0.0))))
            elif op == "signal_dcs":
                hz = round(float(st["mhz"]) * 1e6)
                self.mon.do('bk0 SignalDcs %d %s "%s"' % (hz, float(st.get("dbm", -73.0)), st["dcs"]))
            elif op == "clear_air":
                self.mon.do("bk0 Clear")
            elif op == "mic_level":
                chip = st.get("chip", "bk0")
                self.mon.do("%s MicLevel %d" % (chip, int(st["amplitude"])))
                self.mon.do("adc1 Channel 0 %d" % max(32, min(4095, int(st["amplitude"]))))
            elif op == "gps_fix":
                self.mon.do("gps Fix %s %s %s" % (float(st["lat"]), float(st["lon"]), float(st.get("alt", 150.0))))
                if st.get("force_power", True):
                    self.mon.do("gps ForcePower true")
                self.mon.do("gps SendNow")
            elif op == "battery_dynamic":
                if "base_mv" in st:
                    self.mon.do("adc1 BatteryMv %d" % int(st["base_mv"]))
                if "sag_mv" in st:
                    self.mon.do("adc1 BatterySagMv %d" % int(st["sag_mv"]))
                if "drain_mv_per_sec" in st:
                    self.mon.do("adc1 BatteryDrainMvPerSec %s" % float(st["drain_mv_per_sec"]))
                if "charge" in st:
                    self.mon.do("adc1 BatteryCharge %s" % ("true" if st["charge"] else "false"))
                if "charge_mv_per_sec" in st:
                    self.mon.do("adc1 ChargeRateMvPerSec %s" % float(st["charge_mv_per_sec"]))
                if "max_mv" in st:
                    self.mon.do("adc1 BatteryMaxMv %s" % float(st["max_mv"]))
                self.mon.do("adc1 BatteryAuto %s" % ("true" if st["enable"] else "false"))
            elif op == "adc_temp":
                self.mon.do("adc1 TempC %s" % float(st["celsius"]))
            elif op == "power_enforce":
                self.mon.do("board PowerEnforce %s" % ("true" if st["enable"] else "false"))
            elif op == "power_switch":
                self.mon.do("board PowerSwitch %s" % ("true" if st["on"] else "false"))
            elif op == "si_station":
                ps = str(st.get("ps", "")).replace('"', "")
                rt = str(st.get("rt", "")).replace('"', "")
                self.mon.do('si Station %d %d %d "%s" "%s"' % (
                    int(st["freq"]), int(st.get("rssi", 50)), int(st.get("snr", 25)), ps, rt))
            elif op == "uart_write":
                port = int(st.get("port", 4))
                self.attach_uart(port)
                text = st["text"] + ("\r" if st.get("newline", True) else "")
                for ch in text:
                    self.mon.do("sysbus.usart%d WriteChar %d" % (port, ord(ch)))
            elif op == "monitor":
                self.mon.do(st["cmd"])
            elif op == "screenshot":
                out_png = st["out"]
                if not os.path.isabs(out_png):
                    out_png = os.path.join(self.out_dir, out_png)
                ppm = os.path.join(self.out_dir, "scen_tmp.ppm").replace("\\", "/")
                self.mon.do("lcd Screenshot @%s" % ppm)
                os.makedirs(os.path.dirname(out_png), exist_ok=True)
                with open(out_png, "wb") as f:
                    f.write(ppm_to_png(open(ppm, "rb").read()))
            elif op == "assert_radio":
                val = self.mon.do("bk0 Radio").strip().strip('"')
                if "equals" in st:
                    self._check(val == st["equals"], "radio == %r (got %r)" % (st["equals"], val))
                elif "startswith" in st:
                    self._check(val.startswith(st["startswith"]), "radio startswith %r (got %r)" % (st["startswith"], val))
                else:
                    self._check(bool(val), "radio non-empty (got %r)" % val)
            elif op == "assert_tx_power":
                val = self.mon.do("bk0 RadioPower").strip().strip('"')
                ok = True
                if "equals" in st and val != st["equals"]:
                    ok = False
                if "contains" in st and st["contains"] not in val:
                    ok = False
                if "startswith" in st and not val.startswith(st["startswith"]):
                    ok = False
                self._check(ok, "tx_power %r" % val)
            elif op == "assert_battery":
                val = self.mon.do("adc1 BatteryStatus").strip().strip('"')
                mv = int(val.split()[0]) if val.split() and val.split()[0].isdigit() else -1
                ok = True
                if "contains" in st and st["contains"] not in val:
                    ok = False
                if "min_mv" in st and mv < int(st["min_mv"]):
                    ok = False
                if "max_mv" in st and mv > int(st["max_mv"]):
                    ok = False
                self._check(ok, "battery %r (mv=%d)" % (val, mv))
            elif op == "assert_temp":
                val = self.mon.do("adc1 TempStatus").strip().strip('"')
                try:
                    temp_c = float(val.split()[0])
                except (IndexError, ValueError):
                    temp_c = float("nan")
                ok = True
                if "contains" in st and st["contains"] not in val:
                    ok = False
                if "min_c" in st and not (temp_c >= float(st["min_c"])):
                    ok = False
                if "max_c" in st and not (temp_c <= float(st["max_c"])):
                    ok = False
                self._check(ok, "temp %r (c=%.1f)" % (val, temp_c))
            elif op == "assert_speaker":
                val = self.mon.do("bk0 SpeakerState").strip().strip('"')
                want = st["contains"]
                self._check(want in val, "speaker contains %r (got %r)" % (want, val))
            elif op == "assert_halted":
                val = "true" in self.mon.do("cpu IsHalted").strip().lower()
                exp = bool(st["equals"])
                self._check(val == exp, "cpu IsHalted == %s (got %s)" % (exp, val))
            elif op == "assert_tuned_hz":
                chip = st.get("chip", "bk0")
                hz = _parse_int(self.mon.do("%s TunedHz" % chip))
                if "equals" in st:
                    exp = int(st["equals"])
                    self._check(hz == exp, "%s TunedHz == %d (got %d)" % (chip, exp, hz))
                if "min" in st:
                    lo = int(st["min"])
                    self._check(hz >= lo, "%s TunedHz >= %d (got %d)" % (chip, lo, hz))
                if "max" in st:
                    hi = int(st["max"])
                    self._check(hz <= hi, "%s TunedHz <= %d (got %d)" % (chip, hi, hz))
            elif op == "assert_reg":
                chip = st.get("chip", "bk0")
                reg = int(str(st["reg"]), 0)
                val = _parse_int(self.mon.do("%s Peek 0x%X" % (chip, reg)))
                mask = int(str(st["mask"]), 0) if "mask" in st else 0xFFFF
                exp = int(str(st["equals"]), 0)
                self._check((val & mask) == exp, "%s REG_%02X & 0x%04X == 0x%04X (got 0x%04X)" % (chip, reg, mask, exp, val))
            elif op == "assert_power":
                pw = self.mon.do("board Power").strip().strip('"')
                want = st["contains"]
                self._check(want in pw, "power contains %r (got %r)" % (want, pw))
            elif op == "assert_uart_contains":
                port = int(st.get("port", 4))
                self.attach_uart(port)
                txt = self.uart_text(port)
                want = st["text"]
                self._check(want in txt, "usart%d contains %r (%d chars)" % (port, want, len(txt)))
            elif op == "assert_screen_matches":
                from PIL import Image
                import screen_diff  # noqa: E402
                ref_path = st["ref"]
                if not os.path.isabs(ref_path) and not os.path.isfile(ref_path):
                    alt = os.path.join(ROOT, ref_path)
                    if os.path.isfile(alt):
                        ref_path = alt
                if not os.path.isfile(ref_path):
                    self._check(False, "reference screenshot missing: %s" % st["ref"])
                    continue
                ppm = os.path.join(self.out_dir, "assert_screen.ppm")
                self.mon.do("lcd Screenshot @%s" % ppm.replace("\\", "/"))
                cur_png = ppm_to_png(open(ppm, "rb").read())
                cur_img = Image.open(io.BytesIO(cur_png))
                ref_img = Image.open(ref_path)
                res = screen_diff.compare_images(ref_img, cur_img)
                max_pct = float(st.get("max_diff_pct", 0.0))
                ok = res["size_match"] and res["changed_pct"] <= max_pct
                if ok:
                    self._check(True, "screen matches %s (diff %.4f%% <= %.4f%%)" % (
                        os.path.basename(ref_path), res["changed_pct"], max_pct))
                else:
                    self.screen_diffs += 1
                    diff_out = st.get("diff_out") or os.path.join(self.out_dir, "screen_diff_%d.png" % self.screen_diffs)
                    if not os.path.isabs(diff_out):
                        diff_out = os.path.join(self.out_dir, diff_out)
                    screen_diff.render_diff(ref_img, cur_img, diff_out)
                    self._check(False, "screen matches %s (diff %.4f%% <= %.4f%%, %d px, diff -> %s)" % (
                        os.path.basename(ref_path), res["changed_pct"], max_pct, res["changed_pixels"], diff_out))
            elif op == "assert_audio":
                fp = os.path.join(self.out_dir, st["file"])
                if not os.path.isfile(fp):
                    self._check(False, "audio file missing: %s" % st["file"])
                    continue
                info = wavinfo.analyze_wav(fp)
                ok = True
                notes = ["dur=%.3fs" % info["duration_s"], "dom=%.1fHz" % info["dominant_hz"]]
                if "min_dur_s" in st and info["duration_s"] < float(st["min_dur_s"]):
                    ok = False
                    notes.append("min_dur_s=%.3f" % float(st["min_dur_s"]))
                if "max_dur_s" in st and info["duration_s"] > float(st["max_dur_s"]):
                    ok = False
                    notes.append("max_dur_s=%.3f" % float(st["max_dur_s"]))
                if "freq_hz" in st:
                    tol = float(st.get("freq_tol_hz", 50.0))
                    if abs(info["dominant_hz"] - float(st["freq_hz"])) > tol:
                        ok = False
                        notes.append("expected %.1f+/-%.1fHz" % (float(st["freq_hz"]), tol))
                if "dtmf" in st and info["dtmf"] != st["dtmf"]:
                    ok = False
                    notes.append("dtmf=%r expected %r" % (info["dtmf"], st["dtmf"]))
                self._check(ok, "audio %s (%s)" % (st["file"], ", ".join(notes)))


def _needs_uart_ports(steps: list) -> set:
    ports = set()
    for st in steps:
        op = st.get("op")
        if op in ("uart_write", "assert_uart_contains"):
            ports.add(int(st.get("port", 4)))
        elif op == "repeat":
            ports.update(_needs_uart_ports(st.get("steps", [])))
    return ports


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenario", help="path to scenario JSON file")
    ap.add_argument("--image", default="", help="firmware mcu.bin path")
    ap.add_argument("--spi", default="", help="optional SPI flash image")
    ap.add_argument("--flash", choices=["w25q128", "zbit4m"], default="w25q128")
    ap.add_argument("--name", default="", help="output folder name under emu/out/")
    ap.add_argument("--validate-only", action="store_true", help="validate JSON schema and exit")
    a = ap.parse_args()

    doc = json.load(open(a.scenario, "r", encoding="utf-8"))
    errs = validate_scenario(doc)
    if errs:
        for e in errs:
            print("SCHEMA ERROR:", e)
        sys.exit(1)
    if a.validate_only:
        print("SCHEMA OK: %s (%d top-level steps)" % (doc["name"], len(doc["steps"])))
        return

    if not a.image:
        sys.exit("--image is required unless --validate-only is given")

    name = a.name or ("scen-" + os.path.splitext(os.path.basename(a.scenario))[0])
    out_dir = os.path.join(HERE, "out", name)
    mport = _free_port()
    argv = [a.image, "--name", name, "--serve", str(mport), "--flash", a.flash]
    if a.spi:
        argv += ["--spi", a.spi]
    proc = run.main(argv)
    runner = None
    try:
        mon = Monitor(mport)
        runner = Runner(mon, out_dir)
        # Attach any UARTs used by the scenario BEFORE virtual time advances so boot output is captured.
        for p in sorted(_needs_uart_ports(doc["steps"])):
            runner.attach_uart(p)
        runner.run_steps(doc["steps"])
        try:
            mon.do("quit")
        except Exception:
            pass
    finally:
        if runner:
            runner.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    if runner and runner.failures:
        print("SCENARIO FAIL: %s (%d/%d failed)" % (doc["name"], len(runner.failures), runner.assertions))
        sys.exit(1)
    print("SCENARIO PASS: %s (%d assertions)" % (doc["name"], runner.assertions if runner else 0))


if __name__ == "__main__":
    main()
