# SPDX-License-Identifier: MIT
# FT8 test signal generator: a standard message ("CQ SQ5FOX KO02", "R1ABC K1XYZ -10") -> 16-bit mono WAV.
#   python emu/ft8gen.py "CQ SQ5FOX KO02" out.wav [--hz 1000] [--rate 12000] [--start 0.5] [--snr 10] [--slots 2]
# The tones are continuous-phase 8-FSK, 6.25 Hz apart, 0.16 s each, 79 symbols (12.64 s) from --start into each
# 15 s slot. --snr adds white noise (dB in 2500 Hz, as WSJT-X reports it). Use --rate 6400 for PocketFox's own
# sampling rate, or any rate: the emulator's ADC model filters and resamples.
#
# This file is a port of parts of ft8_lib (https://github.com/kgoba/ft8_lib, commit 9fec6ca): ft8/message.c
# (pack28, packgrid, encode_std), ft8/crc.c, ft8/encode.c, and the LDPC tables of ft8/constants.c. It is therefore
# under ft8_lib's MIT license, not the 0BSD license of the rest of this repository:
#
#   MIT License
#   Copyright (c) 2018 Karlis Goba
#   Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
#   documentation files (the "Software"), to deal in the Software without restriction, including without limitation
#   the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
#   to permit persons to whom the Software is furnished to do so, subject to the following conditions:
#   The above copyright notice and this permission notice shall be included in all copies or substantial portions of
#   the Software.
#   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
#   THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
#   AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
#   CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
#   IN THE SOFTWARE.
import argparse, os, re, struct, sys
import numpy as np

COSTAS = [3, 1, 4, 0, 6, 5, 2]
GRAY = [0, 1, 3, 2, 5, 6, 4, 7]
NTOKENS, MAX22, MAXGRID4 = 2063592, 4194304, 32400


# kFTX_LDPC_generator: 83 rows of the (174,91) code's parity generator, 91 bits each (12 bytes, MSB first)
GENERATOR = """
8329ce11bf31eaf509f27fc0
761c264e25c2593354931320
dc265902fb277c6410a1bdc0
1b3f417858cd2dd33ec7f620
09fda4fee04195fd034783a0
077cccc11b8873ed5c3d48a0
29b62afe3ca036f4fe1a9da0
6054faf5f35d96d3b0c8c3e0
e20798e4310eed27884ae900
775c9c08e80e26ddae563180
b0b811028c2bf997213487c0
18a0c9231fc60adf5c5ea320
76471e8302a0721e01b12b80
ffbccb80ca8341fafb47b2e0
66a72a158f9325a2bf671700
c4243689fe85b1c51363a180
0dff739414d1a1b34b1c2700
15b48830636c8b99894972e0
29a89c0d3de81d665489b0e0
4f126f37fa51cbe61bd6b940
99c47239d0d97d3c84e09400
1919b75119765621bb4f1e80
09db12d731faee0b86df6b80
488fc33df43fbdeea4eafb40
827423ee40b675f756eb5fe0
abe197c484cb74757144a9a0
2b500e4bc0ec5a6d2bdbdd00
c474aa53d702187616693600
8eba1a13db3390bd6718cec0
753844673a27782cc42012e0
06ff83a145c37035a5c12680
3b37417858cc2dd33ec3f620
9a4a5a28ee17ca9c324842c0
bc29f465309c977e89610a40
2663ae6ddf8b5ce2bb294880
46f231efe457034c18144180
3fb2ce85abe9b0c72e06fbe0
de87481f282c153971a0a2e0
fcd7ccf23c69fa99bba14120
f0261447e9490ca8e474cec0
4410115818196f95cdd70120
088fc31df4bfbde2a4eafb40
b8fef1b6307729fb0a078c00
5afea7acccb77bbc9d99a900
49a7016ac653f65ecdc90760
1944d085be4e7da8d6cc7d00
251f62adc4032f0ee7140020
56471f8702a0721e00b12b80
2b8e4923f2dd51e2d537fa00
6b550a40a66f4755de95c260
a18ad28d4e27fe92a4f6c840
10c2e586388cb82a3d807580
ef34a41817ee02133db2eb00
7e9c0c54325a9c15836e0000
3693e572d1fde4cdf079e860
bfb2cec5abe1b0c72e07fbe0
7ee18230c583cccc57d4b080
a066cb2fedafc9f526641260
bb23725abc47cc5f4cc4cd20
ded9dba3bee40c59b5609b40
d9a7016ac653e6decdc90360
9ad46aed5f707f280ab5fc40
e5921c77822587316d7d3c20
4f14da8242a8b86dca733520
8b8b507ad467d4441df770e0
22831c9cf1169467ad04b680
213b838fe2ae54c38ee71800
5d926b6dd71f085181a4e120
66ab79d4b29ee6e69509e560
958148682d748a38dd68baa0
b8ce020cf069c32a723ab140
f4331d6d461607e957527460
6da23ba424b9596133cf9c80
a636bcbc7b30c5fbeae67fe0
5cb0d86a07df654a9089a200
f11f106848780fc9ecdd80a0
1fbb5364fb8d2c9d730d5ba0
fcb86bc70a50c9d02a5d0340
a534433029eac15f322e34c0
c989d9c7c3d3b8c55d751300
7bb38b2f0186d46643ae9620
2644ebadeb44b9467d1f42c0
608cc857594bfbb55d696000
"""
# kFTX_LDPC_Nm: the 83 parity checks, 1-based codeword bit indices (0 = unused); used to check our own output
PARITY_CHECKS = """
4 31 59 91 92 96 153
5 32 60 93 115 146 0
6 24 61 94 122 151 0
7 33 62 95 96 143 0
8 25 63 83 93 96 148
6 32 64 97 126 138 0
5 34 65 78 98 107 154
9 35 66 99 139 146 0
10 36 67 100 107 126 0
11 37 67 87 101 139 158
12 38 68 102 105 155 0
13 39 69 103 149 162 0
8 40 70 82 104 114 145
14 41 71 88 102 123 156
15 42 59 106 123 159 0
1 33 72 106 107 157 0
16 43 73 108 141 160 0
17 37 74 81 109 131 154
11 44 75 110 121 166 0
45 55 64 111 130 161 173
8 46 71 112 119 166 0
18 36 76 89 113 114 143
19 38 77 104 116 163 0
20 47 70 92 138 165 0
2 48 74 113 128 160 0
21 45 78 83 117 121 151
22 47 58 118 127 164 0
16 39 62 112 134 158 0
23 43 79 120 131 145 0
19 35 59 73 110 125 161
20 36 63 94 136 161 0
14 31 79 98 132 164 0
3 44 80 124 127 169 0
19 46 81 117 135 167 0
7 49 58 90 100 105 168
12 50 61 118 119 144 0
13 51 64 114 118 157 0
24 52 76 129 148 149 0
25 53 69 90 101 130 156
20 46 65 80 120 140 170
21 54 77 100 140 171 0
35 82 133 142 171 174 0
14 30 83 113 125 170 0
4 29 68 120 134 173 0
1 4 52 57 86 136 152
26 51 56 91 122 137 168
52 84 110 115 145 168 0
7 50 81 99 132 173 0
23 55 67 95 172 174 0
26 41 77 109 141 148 0
2 27 41 61 62 115 133
27 40 56 124 125 126 0
18 49 55 124 141 167 0
6 33 85 108 116 156 0
28 48 70 85 105 129 158
9 54 63 131 147 155 0
22 53 68 109 121 174 0
3 13 48 78 95 123 0
31 69 133 150 155 169 0
12 43 66 89 97 135 159
5 39 75 102 136 167 0
2 54 86 101 135 164 0
15 56 87 108 119 171 0
10 44 82 91 111 144 149
23 34 71 94 127 153 0
11 49 88 92 142 157 0
29 34 87 97 147 162 0
30 50 60 86 137 142 162
10 53 66 84 112 128 165
22 57 85 93 140 159 0
28 32 72 103 132 166 0
28 29 84 88 117 143 150
1 26 45 80 128 147 0
17 27 89 103 116 153 0
51 57 98 163 165 172 0
21 37 73 138 152 169 0
16 47 76 130 137 154 0
3 24 30 72 104 139 0
9 40 90 106 134 151 0
15 58 60 74 111 150 163
18 42 79 144 146 152 0
25 38 65 99 122 160 0
17 42 75 129 170 172 0
"""


def table(name):
    if name == "kFTX_LDPC_generator":
        return [list(bytes.fromhex(l)) for l in GENERATOR.split()]
    return [[int(x) for x in l.split()] for l in PARITY_CHECKS.strip().splitlines()]


def nchar(c, t):   # t: "an_sp" " 0-9A-Z", "an" "0-9A-Z", "num" "0-9", "let_sp" " A-Z"
    s = {"an_sp": " 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ", "an": "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ",
         "num": "0123456789", "let_sp": " ABCDEFGHIJKLMNOPQRSTUVWXYZ"}[t]
    return s.index(c) if c in s else -1


def pack28(call):
    if call == "DE": return 0, 0
    if call == "QRZ": return 1, 0
    if call == "CQ": return 2, 0
    ip, base = 0, call
    if call.endswith("/P") or call.endswith("/R"): ip, base = 1, call[:-2]
    c6 = None
    if len(base) > 2 and base[2].isdigit() and len(base) <= 6: c6 = base.ljust(6)
    elif len(base) > 1 and base[1].isdigit() and len(base) <= 5: c6 = (" " + base).ljust(6)
    if c6 is None: raise ValueError("only standard callsigns: " + call)
    idx = [nchar(c6[0], "an_sp"), nchar(c6[1], "an"), nchar(c6[2], "num")] + [nchar(c, "let_sp") for c in c6[3:]]
    if min(idx) < 0: raise ValueError("bad callsign: " + call)
    n = idx[0]
    for v, m in zip(idx[1:], [36, 10, 27, 27, 27]): n = n * m + v
    return NTOKENS + MAX22 + n, ip


def packgrid(g):
    if not g: return MAXGRID4 + 1
    special = {"RRR": 2, "RR73": 3, "73": 4}
    if g in special: return MAXGRID4 + special[g]
    if re.fullmatch(r"[A-R]{2}\d\d", g):
        return ((ord(g[0]) - 65) * 18 + ord(g[1]) - 65) * 100 + int(g[2:])
    if g[0] == "R": return (MAXGRID4 + 35 + int(g[1:])) | 0x8000
    return MAXGRID4 + 35 + int(g)


def payload(text):
    f = text.upper().split()
    if len(f) < 2 or len(f) > 3: raise ValueError("message: TO DE [GRID|REPORT|RRR|RR73|73]")
    (a, ipa), (b, ipb) = pack28(f[0]), pack28(f[1])
    g = packgrid(f[2] if len(f) > 2 else "")
    i3 = 2 if (f[0].endswith("/P") or f[1].endswith("/P")) else 1
    bits = (((a << 1) | ipa) << 48) | (((b << 1) | ipb) << 19) | (g << 3) | i3     # 29 + 29 + 16 + 3 = 77 bits
    return bits


def crc14(bits82):
    r = 0
    for i in range(81, -1, -1):
        top = (r >> 13) & 1
        r = ((r << 1) & 0x3FFF) | 0
        if top ^ ((bits82 >> i) & 1): r ^= 0x2757
    return r


def tones(text):
    p77 = payload(text)
    # ftx_compute_crc over 82 bits (77 + 5 zeros), MSB first, "remainder" form (polynomial division, no reflection)
    crc = crc14(p77 << 5)
    a91 = (p77 << 14) | crc
    msg = [(a91 >> (90 - i)) & 1 for i in range(91)]
    gen = table("kFTX_LDPC_generator")
    parity = []
    for row in gen:
        rb = [(row[i // 8] >> (7 - i % 8)) & 1 for i in range(91)]
        parity.append(sum(m & r for m, r in zip(msg, rb)) & 1)
    cw = msg + parity
    # parity checks (1-origin indices, 0 = unused) must all hold
    for row in table("kFTX_LDPC_Nm"):
        if sum(cw[i - 1] for i in row if i) & 1: raise RuntimeError("LDPC check failed")
    out, k = [], 0
    for s in range(79):
        if s < 7 or 36 <= s < 43 or s >= 72: out.append(COSTAS[s % 36 if s < 72 else s - 72]); continue
        out.append(GRAY[cw[k] * 4 + cw[k + 1] * 2 + cw[k + 2]]); k += 3
    return out


def crc14_check():
    # Same algorithm as ft8_lib ftx_compute_crc (byte-wise feed) on a known pattern, done bit-by-bit both ways.
    data = bytes(range(1, 11)) + b"\0\0"
    r = 0
    for i in range(82):
        if i % 8 == 0: r ^= data[i // 8] << 6
        r = ((r << 1) ^ 0x2757) if r & 0x2000 else (r << 1)
    ref = r & 0x3FFF
    bits = int.from_bytes(data, "big") >> (96 - 82)
    assert crc14(bits) == ref, (crc14(bits), ref)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("message"); ap.add_argument("out")
    ap.add_argument("--hz", type=float, default=1000.0)
    ap.add_argument("--rate", type=int, default=12000)
    ap.add_argument("--start", type=float, default=0.5)
    ap.add_argument("--snr", type=float, default=None)
    ap.add_argument("--slots", type=int, default=1)
    ap.add_argument("--amp", type=float, default=0.5)
    a = ap.parse_args()
    crc14_check()
    t = tones(a.message)
    print("tones", "".join(map(str, t)))
    sps = int(round(a.rate * 0.16))
    freq = np.repeat(a.hz + 6.25 * np.array(t, float), sps)
    sig = a.amp * np.sin(2 * np.pi * np.cumsum(freq) / a.rate)
    ramp = int(a.rate * 0.005)
    sig[:ramp] *= np.linspace(0, 1, ramp); sig[-ramp:] *= np.linspace(1, 0, ramp)
    slot = np.zeros(int(a.rate * 15))
    s0 = int(a.start * a.rate)
    slot[s0:s0 + len(sig)] = sig
    x = np.tile(slot, a.slots)
    if a.snr is not None:
        # SNR in 2500 Hz: noise power over the full band = signal power / 10^(snr/10) * (rate/2) / 2500
        ps = (a.amp ** 2) / 2
        pn = ps / 10 ** (a.snr / 10) * (a.rate / 2) / 2500
        x = x + np.random.default_rng(1).normal(0, np.sqrt(pn), len(x))
    pcm = np.clip(x * 32767, -32768, 32767).astype("<i2")
    with open(a.out, "wb") as f:
        n = len(pcm) * 2
        f.write(b"RIFF" + struct.pack("<I", 36 + n) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, a.rate, a.rate * 2, 2, 16))
        f.write(b"data" + struct.pack("<I", n) + pcm.tobytes())
    print("wrote", a.out, "%.1f s" % (len(pcm) / a.rate))


if __name__ == "__main__":
    main()
