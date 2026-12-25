// SPDX-License-Identifier: 0BSD
// The sound path inside the BK4829, for Bk4829.cs: what its filter and gain registers do to the audio, sample by sample.
// Our own code. Which stage a register switches, and its steps in dB, are from Beken's BK4829 register table (V1.0, 2023).
// The table names the filters (HPF300, LPF3K) but not their shape, so the shapes are plain ones: Butterworth, second order
// for the high-pass, fourth for the low-pass, 20 Hz for the DC filter; emphasis is the usual 6 dB per octave, 0 dB at 1 kHz.
using System;
using System.Collections.Generic;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class AudioChain
    {
        public AudioChain(double rate) { fs = rate; }
        public double Rate => fs;
        public double Gain { get; set; } = 1.0;
        public double Limit { get; set; }                                  // soft limiter: 0 = none, else its threshold
        public double Hardness { get; set; }                               // 0 = no effect .. 1 = a hard limit
        public double GainDb(double db) { return Gain *= Math.Pow(10, db / 20); }

        // Second-order sections by the bilinear transform. A corner above the sampled band is left out: nothing is there.
        public void HighPass(double fc) { Section(fc, 0.7071, (c, al) => new[] { (1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + al, -2 * c, 1 - al }); }
        public void LowPass(double fc) { LowPass(fc, 0.5412); LowPass(fc, 1.3066); }
        private void LowPass(double fc, double q) { Section(fc, q, (c, al) => new[] { (1 - c) / 2, 1 - c, (1 - c) / 2, 1 + al, -2 * c, 1 - al }); }
        // The response at 300 Hz or 3000 Hz raised or lowered, the rest left alone.
        public void Bell(double fc, double db)
        {
            if(db == 0) { return; }
            var a = Math.Pow(10, db / 40);
            Section(fc, 0.7071, (c, al) => new[] { 1 + al * a, -2 * c, 1 - al * a, 1 + al / a, -2 * c, 1 - al / a });
        }
        // 6 dB per octave from 200 Hz up (flat again above 6 kHz), 0 dB at 1 kHz; the reverse with up = false.
        public void Emphasis(bool up)
        {
            double k = 2 * fs, z = 2 * Math.PI * 200, p = 2 * Math.PI * Math.Min(6000, 0.45 * fs), w = 2 * Math.PI * 1000;
            var at1k = Math.Sqrt((1 + w * w / z / z) / (1 + w * w / p / p));
            double b0 = 1 + k / z, b1 = 1 - k / z, a0 = 1 + k / p, a1 = 1 - k / p;
            if(up) { sections.Add(new[] { b0 / a0 / at1k, b1 / a0 / at1k, 0, a1 / a0, 0, 0, 0 }); }
            else { sections.Add(new[] { a0 / b0 * at1k, a1 / b0 * at1k, 0, b1 / b0, 0, 0, 0 }); }
        }
        public void SoftLimit() { sections.Add(null); }

        public double Run(double x)
        {
            foreach(var s in sections)
            {
                if(s == null) { x = Limited(x * Gain); continue; }
                var y = s[0] * x + s[5];                                   // transposed direct form 2
                s[5] = s[1] * x - s[3] * y + s[6];
                s[6] = s[2] * x - s[4] * y;
                x = y;
            }
            return x;
        }
        public long LimitedSamples { get; private set; }

        private double Limited(double x)
        {
            var a = Math.Abs(x);
            if(Limit > 0 && a > Limit) { a = Limit + (a - Limit) * (1 - Hardness); LimitedSamples++; }
            return Math.Sign(x) * Math.Min(1.0, a);
        }

        private void Section(double fc, double q, Func<double, double, double[]> make)
        {
            if(fc >= 0.45 * fs) { return; }
            var w = 2 * Math.PI * fc / fs;
            var r = make(Math.Cos(w), Math.Sin(w) / (2 * q));              // b0 b1 b2 a0 a1 a2
            sections.Add(new[] { r[0] / r[3], r[1] / r[3], r[2] / r[3], r[4] / r[3], r[5] / r[3], 0, 0 });
        }

        private readonly double fs;
        private readonly List<double[]> sections = new List<double[]>();  // b0 b1 b2 a1 a2 and two samples of memory

        // Response words with a known meaning in dB. 3000 Hz: Beken's demo code. 300 Hz: that code's pairs, and the pairs of the
        // UV-K5 firmwares, which count from the power-on pair (0x9009, 0x31A9); this chip starts from it, and so do we.
        public static double Db3000(int word)
        {
            switch(word)
            {
            case 0xCC35: return 4; case 0xD42D: return 3; case 0xDF22: return 2; case 0xE61C: return 1; case 0xFA02: return -1;
            default: return 0;
            }
        }
        public static double Db300(int a, int b)
        {
            switch((a << 16) | b)
            {
            case unchecked((int)0x8D8F3359): return 4;
            case unchecked((int)0x8ED83232): return 3;
            case unchecked((int)0x8F4631E7): return 2;
            case unchecked((int)0x8F9031F3): return 1;
            case unchecked((int)0x91C13040): return -1;
            default: return 0;
            }
        }
    }

    public static class WavFile
    {
        public static short[] Read(string path, out int rate)
        {
            using(var br = new System.IO.BinaryReader(HostFile.Open(path)))
            {
                br.ReadBytes(12);
                int ch = 1, bits = 16; rate = 48000; short[] data = null;
                while(br.BaseStream.Position + 8 <= br.BaseStream.Length)
                {
                    var id = new string(br.ReadChars(4)); var len = br.ReadInt32();
                    if(id == "fmt ") { br.ReadInt16(); ch = br.ReadInt16(); rate = br.ReadInt32(); br.ReadBytes(6); bits = br.ReadInt16(); br.ReadBytes(len - 16); }
                    else if(id == "data")
                    {
                        if(bits != 16) { throw new Antmicro.Renode.Exceptions.RecoverableException("16-bit PCM WAV only"); }
                        long left = br.BaseStream.Length - br.BaseStream.Position;           // a cut file, or a length left open
                        if(len < 0 || len > left) { len = (int)left; }
                        int n = len / 2 / Math.Max(1, ch); data = new short[n];
                        for(int i = 0; i < n; i++) { data[i] = br.ReadInt16(); for(int k = 1; k < ch; k++) { br.ReadInt16(); } }
                        break;
                    }
                    else { br.ReadBytes(len + (len & 1)); }
                }
                if(data == null) { throw new Antmicro.Renode.Exceptions.RecoverableException("no data chunk"); }
                return data;
            }
        }

        public static void Write(string path, short[] data, int rate)
        {
            using(var w = new System.IO.BinaryWriter(HostFile.Create(path)))
            {
                Func<string, byte[]> tag = System.Text.Encoding.ASCII.GetBytes;
                w.Write(tag("RIFF")); w.Write(36 + data.Length * 2); w.Write(tag("WAVEfmt ")); w.Write(16);
                w.Write((short)1); w.Write((short)1); w.Write(rate); w.Write(rate * 2); w.Write((short)2); w.Write((short)16);
                w.Write(tag("data")); w.Write(data.Length * 2);
                foreach(var s in data) { w.Write(s); }
            }
        }
    }
}
