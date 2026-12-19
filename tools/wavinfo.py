#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Clean-room WAV audio analyzer for emulator recordings (pure Python stdlib).

    python tools/wavinfo.py emu/out/hiram/play_1.wav [--json]

Reports duration, peak/RMS dBFS, dominant frequency (Hann-windowed Goertzel),
active tone bursts, and decoded DTMF digits.
"""
import argparse
import json
import math
import struct
import wave

DTMF_ROWS = [697.0, 770.0, 852.0, 941.0]
DTMF_COLS = [1209.0, 1336.0, 1477.0, 1633.0]
DTMF_GRID = [
    ["1", "2", "3", "A"],
    ["4", "5", "6", "B"],
    ["7", "8", "9", "C"],
    ["*", "0", "#", "D"],
]


def read_mono_pcm(path: str):
    with wave.open(path, "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        rate = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)
    if sw != 2:
        raise ValueError("only 16-bit PCM WAV supported (got %d-bit)" % (sw * 8))
    total = len(raw) // 2
    vals = struct.unpack("<%dh" % total, raw[:total * 2])
    if ch > 1:
        vals = vals[::ch]
    samples = [v / 32768.0 for v in vals]
    return rate, ch, samples


def _db(x: float) -> float:
    return -120.0 if x <= 1e-6 else round(20.0 * math.log10(x), 2)


def goertzel_power(samples: list, rate: int, freq_hz: float) -> float:
    n = len(samples)
    if n < 2:
        return 0.0
    omega = 2.0 * math.pi * freq_hz / float(rate)
    coeff = 2.0 * math.cos(omega)
    s1 = 0.0
    s2 = 0.0
    denom = float(n - 1)
    for i, x in enumerate(samples):
        w = 0.5 - 0.5 * math.cos(2.0 * math.pi * i / denom)
        s0 = x * w + coeff * s1 - s2
        s2 = s1
        s1 = s0
    p = s1 * s1 + s2 * s2 - coeff * s1 * s2
    return p / (n * n)


def estimate_freq(samples: list, rate: int, f_min: float = 50.0, f_max: float = 3500.0) -> float:
    if len(samples) < 64:
        return 0.0
    # Use up to 4096 samples around the strongest window for speed and accuracy.
    win = min(len(samples), 4096)
    if len(samples) > win:
        step = max(1, win // 2)
        best_e, best_off = -1.0, 0
        for off in range(0, len(samples) - win + 1, step):
            seg = samples[off:off + win]
            e = sum(x * x for x in seg)
            if e > best_e:
                best_e, best_off = e, off
        seg = samples[best_off:best_off + win]
    else:
        seg = samples
    # Coarse search
    upper = min(f_max, rate * 0.45)
    best_f, best_p = 0.0, -1.0
    f = f_min
    while f <= upper:
        p = goertzel_power(seg, rate, f)
        if p > best_p:
            best_p, best_f = p, f
        f += 25.0
    # Fine search +/- 25 Hz in 1 Hz steps
    lo = max(f_min, best_f - 25.0)
    hi = min(upper, best_f + 25.0)
    f = lo
    while f <= hi:
        p = goertzel_power(seg, rate, f)
        if p > best_p:
            best_p, best_f = p, f
        f += 1.0
    return round(best_f, 1)


def detect_bursts(samples: list, rate: int, frame_ms: int = 20, thresh_db: float = -35.0) -> list:
    flen = max(1, int(round(rate * frame_ms / 1000.0)))
    thresh = 10.0 ** (thresh_db / 20.0)
    bursts = []
    start = None
    for off in range(0, len(samples), flen):
        seg = samples[off:off + flen]
        if not seg:
            break
        rms = math.sqrt(sum(x * x for x in seg) / len(seg))
        active = rms >= thresh
        if active and start is None:
            start = off
        elif not active and start is not None:
            bseg = samples[start:off]
            brms = math.sqrt(sum(x * x for x in bseg) / len(bseg))
            bursts.append({
                "start_s": round(start / float(rate), 3),
                "end_s": round(off / float(rate), 3),
                "dur_s": round((off - start) / float(rate), 3),
                "rms_db": _db(brms),
                "freq_hz": estimate_freq(bseg, rate),
            })
            start = None
    if start is not None:
        bseg = samples[start:]
        brms = math.sqrt(sum(x * x for x in bseg) / len(bseg))
        bursts.append({
            "start_s": round(start / float(rate), 3),
            "end_s": round(len(samples) / float(rate), 3),
            "dur_s": round((len(samples) - start) / float(rate), 3),
            "rms_db": _db(brms),
            "freq_hz": estimate_freq(bseg, rate),
        })
    return bursts


def decode_dtmf(samples: list, rate: int, frame_ms: int = 30) -> str:
    flen = max(16, int(round(rate * frame_ms / 1000.0)))
    step = max(8, flen // 2)
    digits = []
    prev = None
    for off in range(0, len(samples) - flen + 1, step):
        seg = samples[off:off + flen]
        rms = math.sqrt(sum(x * x for x in seg) / len(seg))
        if rms < 0.02:
            prev = None
            continue
        rp = [goertzel_power(seg, rate, f) for f in DTMF_ROWS]
        cp = [goertzel_power(seg, rate, f) for f in DTMF_COLS]
        ri = max(range(4), key=lambda i: rp[i])
        ci = max(range(4), key=lambda i: cp[i])
        r_best, c_best = rp[ri], cp[ci]
        r_other = max(rp[i] for i in range(4) if i != ri)
        c_other = max(cp[i] for i in range(4) if i != ci)
        ratio = r_best / c_best if c_best > 0 else 0.0
        valid = (
            r_best > 1e-4 and c_best > 1e-4
            and r_best > 6.0 * r_other
            and c_best > 6.0 * c_other
            and 0.125 <= ratio <= 8.0
        )
        cur = DTMF_GRID[ri][ci] if valid else None
        if cur is not None and cur != prev:
            digits.append(cur)
        prev = cur
    return "".join(digits)


def analyze_wav(path: str) -> dict:
    rate, ch, samples = read_mono_pcm(path)
    if not samples:
        return {
            "path": path, "rate": rate, "channels": ch, "samples": 0, "duration_s": 0.0,
            "peak_db": -120.0, "rms_db": -120.0, "dominant_hz": 0.0, "dtmf": "", "bursts": [],
        }
    peak = max(abs(x) for x in samples)
    rms = math.sqrt(sum(x * x for x in samples) / len(samples))
    bursts = detect_bursts(samples, rate)
    dom = estimate_freq(samples, rate) if peak > 0.01 else 0.0
    return {
        "path": path,
        "rate": rate,
        "channels": ch,
        "samples": len(samples),
        "duration_s": round(len(samples) / float(rate), 3),
        "peak_db": _db(peak),
        "rms_db": _db(rms),
        "dominant_hz": dom,
        "dtmf": decode_dtmf(samples, rate),
        "bursts": bursts,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wav", help="16-bit PCM WAV file to analyze")
    ap.add_argument("--json", action="store_true", help="print result as JSON")
    a = ap.parse_args()
    info = analyze_wav(a.wav)
    if a.json:
        print(json.dumps(info, indent=2))
        return
    print("File: %s" % info["path"])
    print("Rate: %d Hz, ch=%d, %d samples (%.3f s)" % (info["rate"], info["channels"], info["samples"], info["duration_s"]))
    print("Level: peak %.2f dBFS, rms %.2f dBFS, dominant %.1f Hz" % (info["peak_db"], info["rms_db"], info["dominant_hz"]))
    if info["dtmf"]:
        print("DTMF: %s" % info["dtmf"])
    print("Bursts: %d" % len(info["bursts"]))
    for b in info["bursts"]:
        print("  %.3f-%.3f s (%.3f s): %.1f Hz, %.1f dBFS" % (b["start_s"], b["end_s"], b["dur_s"], b["freq_hz"], b["rms_db"]))


if __name__ == "__main__":
    main()
