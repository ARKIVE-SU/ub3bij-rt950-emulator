#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Clean-room 1200-baud Bell 202 AFSK AX.25 APRS packet WAV generator.

    python tools/aprsgen.py out.wav --src UB3BIJ-7 --dst APZ950-0 --path WIDE1-1 \\
        --info "!5545.00N/03737.00E>RT-950 Pro Emu" [--rate 12000] [--flags 40]

Produces a 16-bit mono PCM RIFF/WAVE file ready to feed into the emulator via:
    bk0 SignalAudio 144800000 -73 0 "out.wav"
or:
    adc1 Stream @out.wav false
"""
import argparse
import math
import struct
import wave


def encode_callsign(call_ssid: str, last: bool = False) -> bytes:
    parts = call_ssid.strip().upper().split("-", 1)
    call = parts[0]
    ssid = int(parts[1]) if len(parts) == 2 and parts[1] else 0
    if not (0 <= ssid <= 15):
        raise ValueError("SSID out of range (0..15): %r" % (call_ssid,))
    padded = call.ljust(6)[:6]
    out = bytearray((ord(c) << 1) & 0xFE for c in padded)
    out.append(0x60 | ((ssid & 0x0F) << 1) | (1 if last else 0))
    return bytes(out)


def crc16_x25(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0x8408
            else:
                crc >>= 1
    return crc ^ 0xFFFF


def fcs_check(frame_with_fcs: bytes) -> bool:
    if len(frame_with_fcs) < 4:
        return False
    crc = 0xFFFF
    for b in frame_with_fcs:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0x8408
            else:
                crc >>= 1
    return crc == 0xF0B8


def encode_ax25_ui(src: str, info: str, dst: str = "APZ950-0", path: str = "WIDE1-1") -> bytes:
    addrs = [dst, src]
    if path.strip():
        addrs.extend(p.strip() for p in path.split(",") if p.strip())
    frame = bytearray()
    for i, addr in enumerate(addrs):
        frame.extend(encode_callsign(addr, last=(i == len(addrs) - 1)))
    frame.append(0x03)  # UI frame control
    frame.append(0xF0)  # No layer 3 protocol
    frame.extend(info.encode("utf-8"))
    fcs = crc16_x25(bytes(frame))
    frame.extend(struct.pack("<H", fcs))
    return bytes(frame)


def _byte_to_bits_lsb(b: int) -> list:
    return [(b >> i) & 1 for i in range(8)]


def hdlc_encode(frame: bytes, pre_flags: int = 40, post_flags: int = 5) -> list:
    flag = _byte_to_bits_lsb(0x7E)
    bits = flag * pre_flags
    ones = 0
    for b in frame:
        for bit in _byte_to_bits_lsb(b):
            bits.append(bit)
            if bit:
                ones += 1
                if ones == 5:
                    bits.append(0)
                    ones = 0
            else:
                ones = 0
    bits.extend(flag * post_flags)
    return bits


def hdlc_decode(bits: list) -> list:
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    flag_starts = []
    i = 0
    n = len(bits)
    while i <= n - 8:
        if bits[i:i + 8] == flag:
            flag_starts.append(i)
            i += 8
        else:
            i += 1
    frames = []
    for a, b in zip(flag_starts, flag_starts[1:]):
        raw = bits[a + 8:b]
        if not raw:
            continue
        unstuffed = []
        ones = 0
        aborted = False
        for bit in raw:
            if ones == 5:
                if bit == 0:
                    ones = 0
                    continue
                aborted = True
                break
            bval = bit & 1
            unstuffed.append(bval)
            ones = ones + 1 if bval else 0
        if aborted or len(unstuffed) < 8 or (len(unstuffed) % 8) != 0:
            continue
        data = bytearray()
        for off in range(0, len(unstuffed), 8):
            val = 0
            for k in range(8):
                val |= unstuffed[off + k] << k
            data.append(val)
        frames.append(bytes(data))
    return frames


def nrzi_afsk_pcm(
    bits: list,
    rate: int = 12000,
    baud: int = 1200,
    mark_hz: float = 1200.0,
    space_hz: float = 2200.0,
    amplitude: float = 0.6,
    lead_ms: int = 150,
    tail_ms: int = 150,
) -> bytes:
    amp = int(max(0.0, min(1.0, amplitude)) * 32767)
    samples = [0] * int(rate * lead_ms / 1000.0)
    spb = rate / float(baud)
    phase = 0.0
    tone_mark = True
    sample_acc = 0.0
    two_pi = 2.0 * math.pi
    for bit in bits:
        if bit == 0:
            tone_mark = not tone_mark
        freq = mark_hz if tone_mark else space_hz
        dphi = two_pi * freq / rate
        sample_acc += spb
        n = int(sample_acc)
        sample_acc -= n
        for _ in range(n):
            samples.append(int(amp * math.sin(phase)))
            phase += dphi
            if phase >= two_pi:
                phase -= two_pi
    samples.extend([0] * int(rate * tail_ms / 1000.0))
    return struct.pack("<%dh" % len(samples), *samples)


def write_wav(path: str, pcm: bytes, rate: int = 12000) -> None:
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output", help="output 16-bit mono WAV path")
    ap.add_argument("--src", default="UB3BIJ-7", help="source callsign[-SSID]")
    ap.add_argument("--dst", default="APZ950-0", help="destination callsign[-SSID]")
    ap.add_argument("--path", default="WIDE1-1", help="comma-separated digipeater path (empty for none)")
    ap.add_argument("--info", default="!5545.00N/03737.00E>RT-950 Pro Emu", help="APRS info field text")
    ap.add_argument("--rate", type=int, default=12000, help="WAV sample rate in Hz (default 12000)")
    ap.add_argument("--flags", type=int, default=40, help="leading HDLC 0x7E flags (default 40)")
    ap.add_argument("--lead-ms", type=int, default=150, help="leading silence in ms (default 150)")
    ap.add_argument("--tail-ms", type=int, default=150, help="trailing silence in ms (default 150)")
    a = ap.parse_args()

    frame = encode_ax25_ui(a.src, a.info, dst=a.dst, path=a.path)
    if not fcs_check(frame):
        raise SystemExit("internal error: generated FCS check failed")
    bits = hdlc_encode(frame, pre_flags=a.flags)
    pcm = nrzi_afsk_pcm(bits, rate=a.rate, lead_ms=a.lead_ms, tail_ms=a.tail_ms)
    write_wav(a.output, pcm, rate=a.rate)
    print("Wrote %s (%d bytes, %d AX.25 frame bytes, %d Hz)" % (a.output, len(pcm) + 44, len(frame), a.rate))


if __name__ == "__main__":
    main()
