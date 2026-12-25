#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Link two emulated RT-950 Pro radios into a single shared virtual ether.

    python emu/link_radios.py --a work/hiram-tx/mcu.bin --b work/hiram-tx/mcu.bin \\
        --seconds 8 --slice 0.2 \\
        --then-a '5|keypad Press "HASH" 150' --then-a '6|board Set "E3" false' \\
        --then-b '5|keypad Press "HASH" 150'

When either radio transmits (BK4829 REG_30 bit 1 set), the carrier (frequency, level --dbm, and TX CTCSS tone) is
placed into the other radio's air, and removed when TX stops. Unless --no-audio is passed, new WAV recordings produced
by the transmitting radio's DAC (play_<n>.wav) are automatically streamed into the receiver's ADC1 input.
"""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run  # noqa: E402
from webui import Monitor  # noqa: E402


def parse_then(items):
    out = []
    for item in items:
        t_s, cmd = item.split("|", 1)
        out.append((float(t_s), cmd.strip()))
    out.sort(key=lambda x: x[0])
    return out


def parse_radio_full(resp):
    """Parse 'TX 146520000 88.5' or 'RX'."""
    s = resp.strip().strip('"')
    if s.startswith("TX"):
        parts = s.split()
        if len(parts) >= 2:
            hz = int(parts[1])
            tone = float(parts[2]) if len(parts) >= 3 else 0.0
            return True, hz, tone
    return False, 0, 0.0


def list_wavs(out_dir):
    if not os.path.isdir(out_dir):
        return set()
    return {
        f for f in os.listdir(out_dir)
        if f.startswith("play_") and f.endswith(".wav")
        and os.path.getsize(os.path.join(out_dir, f)) > 44
    }


def expand_uart_lines(items):
    """Expand 'SECONDS|LINE' entries into (t, 'sysbus.usart4 WriteChar N') monitor commands."""
    out = []
    for item in items:
        t_s, line = item.split("|", 1)
        t = float(t_s)
        for ch in line + "\r":
            out.append((t, "sysbus.usart4 WriteChar %d" % ord(ch)))
    return out


def parse_level_dbm(resp):
    try:
        return float(resp.strip().strip('"'))
    except ValueError:
        return -128.0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--a", required=True, help="Radio A mcu.bin")
    ap.add_argument("--b", required=True, help="Radio B mcu.bin")
    ap.add_argument("--spi-a", help="SPI image for Radio A")
    ap.add_argument("--spi-b", help="SPI image for Radio B")
    ap.add_argument("--flash-a", choices=["w25q128", "zbit4m"], default="w25q128")
    ap.add_argument("--flash-b", choices=["w25q128", "zbit4m"], default="w25q128")
    ap.add_argument("--name-a", default="link-a")
    ap.add_argument("--name-b", default="link-b")
    ap.add_argument("--seconds", type=float, default=6.0, help="total virtual seconds to run")
    ap.add_argument("--slice", type=float, default=0.2, help="virtual seconds per lockstep tick")
    ap.add_argument("--dbm", type=float, default=-73.0, help="carrier level heard by the receiving radio (dBm)")
    ap.add_argument("--fast", action="store_true", help="enable --fast (0.25x MIPS, real timers) on both radios")
    ap.add_argument("--no-audio", action="store_true", help="do not forward DAC WAV recordings to receiver ADC1")
    ap.add_argument("--no-fsk", action="store_true", help="do not forward BK4829 FSK TX FIFO packets to receiver FSK RX FIFO")
    ap.add_argument("--then-a", action="append", default=[], help='scheduled command for A: "SECONDS|CMD"')
    ap.add_argument("--then-b", action="append", default=[], help='scheduled command for B: "SECONDS|CMD"')
    ap.add_argument("--uart-a", action="append", default=[], help='scheduled UART4 line for A: "SECONDS|LINE"')
    ap.add_argument("--uart-b", action="append", default=[], help='scheduled UART4 line for B: "SECONDS|LINE"')
    ap.add_argument("--json", default="", help="write structured JSON link report to this path")
    ap.add_argument("--assert-link", action="store_true", help="exit 1 if no TX carrier was heard (> -120 dBm)")
    a = ap.parse_args()

    port_a, port_b = run.own_port(), run.own_port()
    fast_flag = ["--fast"] if a.fast else []
    argv_a = [a.a, "--name", a.name_a, "--serve", str(port_a), "--flash", a.flash_a] + fast_flag + (["--spi", a.spi_a] if a.spi_a else [])
    argv_b = [a.b, "--name", a.name_b, "--serve", str(port_b), "--flash", a.flash_b] + fast_flag + (["--spi", a.spi_b] if a.spi_b else [])

    proc_a = run.main(argv_a)
    proc_b = run.main(argv_b)
    out_a = os.path.join(HERE, "out", a.name_a)
    out_b = os.path.join(HERE, "out", a.name_b)
    mon_a, mon_b = None, None
    link_failed = False
    try:
        mon_a = Monitor(port_a)
        mon_b = Monitor(port_b)
        sched_a = sorted(parse_then(a.then_a) + expand_uart_lines(a.uart_a), key=lambda x: x[0])
        sched_b = sorted(parse_then(a.then_b) + expand_uart_lines(a.uart_b), key=lambda x: x[0])
        idx_a = idx_b = 0

        tx_state = {"A": (False, 0, 0.0), "B": (False, 0, 0.0)}
        seen_wavs = {"A": set(), "B": set()}
        vtime = 0.0
        link_events = []
        audio_forwarded = []
        fsk_forwarded = []
        peak_rx_dbm = -128.0

        with ThreadPoolExecutor(2) as pool:
            while vtime + 1e-9 < a.seconds:
                step = min(a.slice, a.seconds - vtime)
                while idx_a < len(sched_a) and sched_a[idx_a][0] <= vtime + 1e-9:
                    cmd_a = sched_a[idx_a][1]
                    if not cmd_a.startswith("sysbus.usart4 WriteChar"):
                        print("[t=%.2fs] A cmd: %s" % (vtime, cmd_a))
                    mon_a.do(cmd_a)
                    idx_a += 1
                while idx_b < len(sched_b) and sched_b[idx_b][0] <= vtime + 1e-9:
                    cmd_b = sched_b[idx_b][1]
                    if not cmd_b.startswith("sysbus.usart4 WriteChar"):
                        print("[t=%.2fs] B cmd: %s" % (vtime, cmd_b))
                    mon_b.do(cmd_b)
                    idx_b += 1

                # Advance both radios in parallel lockstep.
                fa = pool.submit(mon_a.do, 'emulation RunFor "%s"' % step)
                fb = pool.submit(mon_b.do, 'emulation RunFor "%s"' % step)
                fa.result()
                fb.result()
                vtime += step

                for src_lbl, dst_lbl, src_mon, dst_mon, src_out in (
                    ("A", "B", mon_a, mon_b, out_a),
                    ("B", "A", mon_b, mon_a, out_b),
                ):
                    cur = parse_radio_full(src_mon.do("bk0 RadioFull"))
                    prev = tx_state[src_lbl]
                    if cur != prev and cur[0]:
                        if prev[0] and cur[1] != prev[1]:
                            dst_mon.do("bk0 Remove %d" % prev[1])
                            print("[t=%.2fs] %s RX -> %s remove %d Hz" % (vtime, src_lbl, dst_lbl, prev[1]))
                        dst_mon.do("bk0 SignalTone %d %s %s" % (cur[1], a.dbm, cur[2]))
                        rx_dbm = parse_level_dbm(dst_mon.do("bk0 Level"))
                        if rx_dbm > peak_rx_dbm:
                            peak_rx_dbm = rx_dbm
                        link_events.append({
                            "t": round(vtime, 3),
                            "src": src_lbl,
                            "dst": dst_lbl,
                            "hz": cur[1],
                            "tx_dbm": a.dbm,
                            "ctcss_hz": cur[2],
                            "rx_dbm": rx_dbm,
                        })
                        print("[t=%.2fs] %s TX -> %s: %d Hz, %.1f dBm, CTCSS %.1f Hz (rx=%.1f dBm)" % (
                            vtime, src_lbl, dst_lbl, cur[1], a.dbm, cur[2], rx_dbm))
                    elif cur[0]:
                        rx_dbm = parse_level_dbm(dst_mon.do("bk0 Level"))
                        if rx_dbm > peak_rx_dbm:
                            peak_rx_dbm = rx_dbm

                    if not a.no_fsk and (cur[0] or prev[0]):
                        for src_chip in ("bk0", "bk1"):
                            hex_pkt = src_mon.do("%s PopFskTxHex" % src_chip).strip().strip('"')
                            frame = src_mon.do("%s FskAir" % src_chip).strip().strip('"') if hex_pkt else ""
                            if not hex_pkt:
                                continue
                            lvl0 = parse_level_dbm(dst_mon.do("bk0 Level"))
                            lvl1 = parse_level_dbm(dst_mon.do("bk1 Level"))
                            if lvl0 > -120.0:
                                dst_chip, lvl = "bk0", lvl0
                            elif lvl1 > -120.0:
                                dst_chip, lvl = "bk1", lvl1
                            else:
                                dst_chip, lvl = None, -128.0
                            if dst_chip:
                                said = dst_mon.do('%s SendFsk "%s" "%s"' % (dst_chip, hex_pkt, frame)).strip().strip('"')
                                fsk_forwarded.append({
                                    "t": round(vtime, 3),
                                    "src": src_lbl,
                                    "dst": dst_lbl,
                                    "src_chip": src_chip,
                                    "dst_chip": dst_chip,
                                    "hex": hex_pkt,
                                    "rx_dbm": lvl,
                                    "result": said,
                                })
                                print("[t=%.2fs] %s FSK -> %s (%s): %s (rx=%.1f dBm), %s" % (
                                    vtime, src_lbl, dst_lbl, dst_chip, hex_pkt, lvl, said))

                    if cur != prev and prev[0] and not cur[0]:
                        dst_mon.do("bk0 Remove %d" % prev[1])
                        print("[t=%.2fs] %s RX -> %s remove %d Hz" % (vtime, src_lbl, dst_lbl, prev[1]))

                    tx_state[src_lbl] = cur

                    if not a.no_audio and prev[0] and not cur[0]:
                        now_wavs = list_wavs(src_out)
                        for fn in sorted(now_wavs - seen_wavs[src_lbl]):
                            wp = os.path.join(src_out, fn)
                            try:
                                with open(wp, "rb") as _fh:
                                    hdr = _fh.read(12)
                                if len(hdr) < 12 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
                                    continue
                            except OSError:
                                continue
                            seen_wavs[src_lbl].add(fn)
                            dst_mon.do("adc1 Stream @%s" % wp.replace("\\", "/"))
                            audio_forwarded.append({"t": round(vtime, 3), "src": src_lbl, "dst": dst_lbl, "file": fn})
                            print("[t=%.2fs] %s audio -> %s: %s" % (vtime, src_lbl, dst_lbl, fn))

        for lbl, mon, out_dir in (("A", mon_a, out_a), ("B", mon_b, out_b)):
            ppm = os.path.join(out_dir, "lcd.ppm")
            mon.do("lcd Screenshot @%s" % ppm.replace("\\", "/"))
            if os.path.exists(ppm):
                run.ppm_to_png(ppm, os.path.join(out_dir, "lcd.png"))
            print("%s final: %s | air: %s" % (lbl, mon.do("bk0 RadioFull").strip(), mon.do("bk0 Air").strip()))
        print("Link events (TX carriers forwarded): %d" % len(link_events))
        print("FSK packets forwarded: %d" % len(fsk_forwarded))
        print("Peak RX level heard: %.1f dBm" % peak_rx_dbm)
        if a.json:
            os.makedirs(os.path.dirname(os.path.abspath(a.json)), exist_ok=True)
            report = {
                "seconds": a.seconds,
                "slice": a.slice,
                "fast": a.fast,
                "events": link_events,
                "audio_forwarded": audio_forwarded,
                "fsk_forwarded": fsk_forwarded,
                "peak_rx_dbm": peak_rx_dbm,
            }
            open(a.json, "w", encoding="utf-8").write(json.dumps(report, indent=2) + "\n")
            print("Wrote JSON -> %s" % a.json)
        if a.assert_link and (not link_events or peak_rx_dbm <= -120.0):
            print("LINK ASSERT FAIL: events=%d peak_rx_dbm=%.1f" % (len(link_events), peak_rx_dbm))
            link_failed = True
    finally:
        for mon in (mon_a, mon_b):
            if mon is not None:
                try:
                    mon.s.send(b"quit\n")
                except OSError:
                    pass
        for proc in (proc_a, proc_b):
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
    if link_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
