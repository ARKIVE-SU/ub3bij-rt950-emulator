#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Clean-room audio tone, sub-audio, and DTMF WAV generator (pure Python stdlib).

    python tools/tonegen.py out.wav --freq 1750 --dur 0.5
    python tools/tonegen.py out.wav --freq 1000,88.5 --dur 1.0 --lead-ms 100 --tail-ms 100
    python tools/tonegen.py out.wav --dtmf "123*0#A" --on-ms 80 --off-ms 60

Produces a 16-bit mono PCM RIFF/WAVE file ready for bk0 SignalAudio or adc1 Stream.
"""
import argparse
import math
import struct
import wave

DTMF_FREQS = {
    "1": (697.0, 1209.0), "2": (697.0, 1336.0), "3": (697.0, 1477.0), "A": (697.0, 1633.0),
    "4": (770.0, 1209.0), "5": (770.0, 1336.0), "6": (770.0, 1477.0), "B": (770.0, 1633.0),
    "7": (852.0, 1209.0), "8": (852.0, 1336.0), "9": (852.0, 1477.0), "C": (852.0, 1633.0),
    "*": (941.0, 1209.0), "0": (941.0, 1336.0), "#": (941.0, 1477.0), "D": (941.0, 1633.0),
}


def synth_tones(freqs: list, dur_s: float, rate: int = 12000, amp: float = 0.6) -> list:
    if not freqs or dur_s <= 0:
        return []
    n = int(round(rate * dur_s))
    scale = (max(0.0, min(1.0, amp)) * 32767.0) / float(len(freqs))
    two_pi_over_r = 2.0 * math.pi / float(rate)
    out = []
    for i in range(n):
        v = 0.0
        for f in freqs:
            v += math.sin(two_pi_over_r * f * i)
        s = int(round(v * scale))
        out.append(max(-32768, min(32767, s)))
    return out


def synth_dtmf(digits: str, rate: int = 12000, on_ms: int = 80, off_ms: int = 60, amp: float = 0.6) -> list:
    out = []
    gap = [0] * int(round(rate * off_ms / 1000.0))
    for ch in digits.upper():
        pair = DTMF_FREQS.get(ch)
        if not pair:
            continue
        out.extend(synth_tones([pair[0], pair[1]], on_ms / 1000.0, rate=rate, amp=amp))
        out.extend(gap)
    return out


def write_wav(path: str, samples: list, rate: int = 12000) -> None:
    pcm = struct.pack("<%dh" % len(samples), *samples) if samples else b""
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output", help="output 16-bit mono WAV path")
    ap.add_argument("--freq", default="", help="frequency or comma-separated frequencies in Hz (e.g. 1750 or 1000,88.5)")
    ap.add_argument("--dur", type=float, default=0.5, help="tone duration in seconds (default 0.5)")
    ap.add_argument("--dtmf", default="", help="DTMF digit string (0-9, A-D, *, #)")
    ap.add_argument("--on-ms", type=int, default=80, help="DTMF tone duration in ms (default 80)")
    ap.add_argument("--off-ms", type=int, default=60, help="DTMF gap duration in ms (default 60)")
    ap.add_argument("--rate", type=int, default=12000, help="WAV sample rate in Hz (default 12000)")
    ap.add_argument("--amp", type=float, default=0.6, help="normalized peak amplitude 0..1 (default 0.6)")
    ap.add_argument("--lead-ms", type=int, default=100, help="leading silence in ms (default 100)")
    ap.add_argument("--tail-ms", type=int, default=100, help="trailing silence in ms (default 100)")
    a = ap.parse_args()

    if bool(a.freq) == bool(a.dtmf):
        raise SystemExit("specify exactly one of --freq or --dtmf")

    samples = [0] * int(round(a.rate * a.lead_ms / 1000.0))
    if a.dtmf:
        samples.extend(synth_dtmf(a.dtmf, rate=a.rate, on_ms=a.on_ms, off_ms=a.off_ms, amp=a.amp))
    else:
        freqs = [float(x) for x in a.freq.split(",") if x.strip()]
        samples.extend(synth_tones(freqs, a.dur, rate=a.rate, amp=a.amp))
    samples.extend([0] * int(round(a.rate * a.tail_ms / 1000.0)))

    write_wav(a.output, samples, rate=a.rate)
    print("Wrote %s (%d samples, %.3f s @ %d Hz)" % (a.output, len(samples), len(samples) / float(a.rate), a.rate))


if __name__ == "__main__":
    main()
