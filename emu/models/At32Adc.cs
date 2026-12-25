// SPDX-License-Identifier: 0BSD
// AT32F403A ADC1/2/3 (STM32F1 register layout, RM_AT32F403A_407 ch. 18). Our own model.
// Calibration (ADCALINIT bit3, ADCAL bit2) and conversions finish at once; software triggers
// (OCSWTRG bit22, PCSWTRG bit21) set the end-of-conversion flags. Data registers return Value.
// Per-channel values: the preempted group's channel is PSQ4 (0x38 bits 19:15, single conversion), the ordinary
// group's first is OSQ3 (0x34 bits 4:0). Defaults: ch1 = PA1 battery 7.8 V (Ferrite txcal.rs: mV = (raw>>4)*48.2),
// ch16 = temperature sensor ~25 C, ch17 = internal reference 1.2 V. Others: Value.
// Monitor: adc1 Channel 1 0xA20 / adc1 BatteryMv 8100 / adc1 Value 0x800 / adc1 TempC 25 / adc1 TempStatus
// Dynamic battery (opt-in, off by default): adc1 BatteryAuto true / adc1 BatteryBaseMv 7800 / adc1 BatterySagMv 600
//   / adc1 BatteryDrainMvPerSec 10 / adc1 BatteryCharge true / adc1 ChargeRateMvPerSec 50 / adc1 BatteryMaxMv 8400
//   / adc1 BatteryStatus
// Audio in (receive audio, the BK4829s' EARO on PA2 = channel 2; PocketFox may use channel 3): adc1 Stream @file.wav
//   [loop]. Firmwares capture with the ordinary group triggered by a timer (Ferrite, PocketFox: TMR4 channel 4; CEC Dock:
//   TMR2 channel 2) and DMA1 channel 1 reading ODT. Once a millisecond this model works out how many
//   conversions the timer asked for (its DIV/PR registers) and pulses DmaRequest that many times; each DMA read of ODT
//   gets the next sample of the WAV (16-bit PCM, any rate, mono or first channel; low-passed and resampled to
//   the ADC's rate, see Audio()), 2048 +- 2047.
//   Without a stream the audio channels read mid-scale (silence). adc1 StreamStop / adc1 StreamStatus.
//   Live tone synth (no WAV needed): adc1 Tone 1000 [0.6] / adc1 Tone2 697 1209 [0.5] / adc1 ToneStop.
using System;
using System.Collections.Generic;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Time;

namespace Antmicro.Renode.Peripherals.Analog
{
    public class At32Adc : IDoubleWordPeripheral
    {
        public At32Adc(IMachine machine)
        {
            this.machine = machine;
            DmaRequest = new GPIO();
            chans[0] = 0x20;                       // PA0, the microphone's envelope (VOX): silence
            chans[1] = 0xA20; chans[16] = 0x6EE; chans[17] = 0x5D1;
            Reset();
        }
        public GPIO DmaRequest { get; private set; }
        public double TimerClockHz { get; set; } = 120000000;      // TMR2 to TMR5
        public double Timer1ClockHz { get; set; } = 120000000;     // TMR1 and TMR8
        public double Gain { get; set; } = 1.0;
        public long Conversions { get; private set; }

        public long Size => 0x400;
        public uint Value { get; set; } = 0x800;   // mid-scale until board models feed real numbers
        public bool BatteryAuto
        {
            get { return batteryAuto; }
            set { batteryAuto = value; UpdateClock(); }
        }
        public double BatteryBaseMv { get; set; } = 7800.0;
        public double BatterySagMv { get; set; } = 600.0;
        public double BatteryDrainMvPerSec { get; set; } = 0.0;
        public bool BatteryCharge { get; set; } = false;
        public double ChargeRateMvPerSec { get; set; } = 0.0;
        public double BatteryMaxMv { get; set; } = 8400.0;
        public double BatteryCurrentMv { get; private set; } = 7800.0;
        public double TempCurrentC { get; private set; } = 25.0;

        public void Reset()
        {
            // The board stays as it is when the MCU restarts: channel voltages, battery, temperature.
            regs.Clear(); step = 0;
            toneHz1 = 0; toneHz2 = 0; toneAmp = 0; phase1 = 0; phase2 = 0;
            batTick = 0;
            UpdateClock();
        }

        private void UpdateClock()
        {
            var c2 = Get(0x08);
            bool need = batteryAuto || (clocked && (c2 & 1) != 0 && (c2 & (1u << 8)) != 0 && (c2 & (1u << 20)) != 0 && TriggerTimer[(c2 >> 17) & 7] != 0);
            if(need == tickEnabled) { return; }
            tickEnabled = need;
            if(need) { machine.ClockSource.AddClockEntry(new ClockEntry(1, 1000, Tick, this, "at32_adc")); }
            else { machine.ClockSource.TryRemoveClockEntry(Tick); }
        }

        public void Channel(int ch, int value) { chans[ch & 31] = (uint)value & 0xFFF; }
        public void BatteryMv(int mv)
        {
            int clamped = Math.Max(0, mv);
            BatteryBaseMv = clamped;
            BatteryCurrentMv = clamped;
            lastSagMv = 0.0;
            int raw8 = Math.Min(0xFF, (int)Math.Round(clamped * 10.0 / 482.0));
            chans[1] = (uint)(raw8 << 4);
        }
        public void TempC(double celsius)
        {
            double c = Math.Max(-40.0, Math.Min(125.0, celsius));
            TempCurrentC = c;
            int raw = Math.Max(0, Math.Min(0xFFF, (int)Math.Round(0x6EE + (c - 25.0) * (-4.2) * 4096.0 / 3300.0)));
            chans[16] = (uint)raw;
        }
        public string TempStatus()
        {
            return string.Format(System.Globalization.CultureInfo.InvariantCulture,
                "{0:F1} C (raw 0x{1:X3})", TempCurrentC, chans[16]);
        }
        public string BatteryStatus()
        {
            return string.Format(System.Globalization.CultureInfo.InvariantCulture,
                "{0:F0} mV (base {1:F0} mV, sag {2:F0} mV, auto={3}, chg={4}, raw 0x{5:X3})",
                BatteryCurrentMv, BatteryBaseMv, lastSagMv, BatteryAuto ? "on" : "off", BatteryCharge ? "on" : "off", chans[1]);
        }

        private uint Conv(int ch)
        {
            if(ch == 2 || ch == 3) { return Audio(); }
            uint v; return chans.TryGetValue(ch, out v) ? v : Value;
        }

        // ---- audio stream ----
        public void Stream(string path) { Stream(path, false); }
        public void Stream(string path, bool loop)
        {
            pcm = Antmicro.Renode.Peripherals.Miscellaneous.WavFile.Read(path, out srcRate);
            pos = 0; streamLoop = loop; streamName = path; filt = null; filtFor = 0; AirPath = null;
            toneHz1 = 0; toneHz2 = 0;
        }
        /// <summary>What the radio chip does to the sound on its way here: (sample -1..1, samples a second) -> sample. Set by Bk4829.</summary>
        public Func<double, double, double> AirPath { get; set; }
        public void StreamStop() { pcm = null; }
        public void Tone(double hz) { Tone(hz, 0.6); }
        public void Tone(double hz, double amp)
        {
            pcm = null; filt = null; filtFor = 0;
            toneHz1 = Math.Max(0, hz); toneHz2 = 0;
            toneAmp = Math.Max(0, Math.Min(1.0, amp));
            phase1 = 0; phase2 = 0;
        }
        public void Tone2(double hz1, double hz2) { Tone2(hz1, hz2, 0.6); }
        public void Tone2(double hz1, double hz2, double amp)
        {
            pcm = null; filt = null; filtFor = 0;
            toneHz1 = Math.Max(0, hz1); toneHz2 = Math.Max(0, hz2);
            toneAmp = Math.Max(0, Math.Min(1.0, amp));
            phase1 = 0; phase2 = 0;
        }
        public void ToneStop() { toneHz1 = 0; toneHz2 = 0; }
        public string StreamStatus()
        {
            if(pcm != null)
            {
                return string.Format("{0}: {1} of {2} samples at {3} Hz, adc rate {4:F0} Hz, conversions {5}",
                    streamName, (long)pos, pcm.Length, srcRate, adcRate, Conversions);
            }
            if(toneHz1 > 0 && toneHz2 > 0)
            {
                return string.Format(System.Globalization.CultureInfo.InvariantCulture,
                    "tone {0:F1} + {1:F1} Hz (amp {2:F2}), adc rate {3:F0} Hz, conversions {4}",
                    toneHz1, toneHz2, toneAmp, adcRate, Conversions);
            }
            if(toneHz1 > 0)
            {
                return string.Format(System.Globalization.CultureInfo.InvariantCulture,
                    "tone {0:F1} Hz (amp {1:F2}), adc rate {2:F0} Hz, conversions {3}",
                    toneHz1, toneAmp, adcRate, Conversions);
            }
            return string.Format("no stream; conversions {0}", Conversions);
        }

        // The stream at the ADC's rate: when the ADC samples slower than the file, the file is first low-passed
        // (windowed sinc, 0.45 x the ADC rate; the radio's audio path filters too), so nothing above the ADC's
        // Nyquist folds back in. Then linear interpolation between file samples.
        private uint Audio()
        {
            if(pcm == null || pcm.Length == 0)
            {
                if(toneHz1 > 0 || toneHz2 > 0)
                {
                    var tr = adcRate > 0 ? adcRate : 48000.0;
                    double s = 0; int cnt = 0;
                    if(toneHz1 > 0)
                    {
                        s += Math.Sin(phase1);
                        phase1 += 2.0 * Math.PI * toneHz1 / tr;
                        if(phase1 >= 2.0 * Math.PI) { phase1 -= 2.0 * Math.PI; }
                        cnt++;
                    }
                    if(toneHz2 > 0)
                    {
                        s += Math.Sin(phase2);
                        phase2 += 2.0 * Math.PI * toneHz2 / tr;
                        if(phase2 >= 2.0 * Math.PI) { phase2 -= 2.0 * Math.PI; }
                        cnt++;
                    }
                    if(cnt > 1) { s /= cnt; }
                    var tv = 2048 + (int)Math.Round(s * toneAmp * 2047.0 * Gain);
                    return (uint)Math.Max(0, Math.Min(4095, tv));
                }
                return 2048;
            }
            var rate = adcRate > 0 ? adcRate : 48000;
            if(rate < srcRate * 0.99 && Math.Abs(filtFor - rate) > 1) { Filter(rate); }
            else if(rate >= srcRate * 0.99 && filt != null) { filt = null; filtFor = 0; }
            var i = (long)pos;
            if(i >= pcm.Length) { if(streamLoop) { pos = 0; i = 0; } else { pcm = null; filt = null; filtFor = 0; return 2048; } }
            var f = pos - i;
            var j = i + 1 < pcm.Length ? i + 1 : i;
            double a = filt != null ? filt[i] : pcm[i], b = filt != null ? filt[j] : pcm[j];
            var x = a + (b - a) * f;
            if(AirPath != null) { x = AirPath(x / 32768.0, rate) * 32768.0; }
            var v = 2048 + (int)Math.Round(x / 16.0 * Gain);
            pos += srcRate / rate;
            return (uint)Math.Max(0, Math.Min(4095, v));
        }

        private void Filter(double rate)
        {
            const int half = 48;
            var fc = 0.45 * rate / srcRate;      // cycles per file sample
            var h = new double[2 * half + 1];
            double sum = 0;
            for(int k = -half; k <= half; k++)
            {
                var sinc = k == 0 ? 2 * fc : Math.Sin(2 * Math.PI * fc * k) / (Math.PI * k);
                var w = 0.42 + 0.5 * Math.Cos(Math.PI * k / half) + 0.08 * Math.Cos(2 * Math.PI * k / half);   // Blackman
                h[k + half] = sinc * w; sum += h[k + half];
            }
            var y = new double[pcm.Length];
            for(int n = 0; n < pcm.Length; n++)
            {
                double acc2 = 0;
                int k0 = Math.Max(-half, n - pcm.Length + 1), k1 = Math.Min(half, n);
                for(int k = k0; k <= k1; k++) { acc2 += h[k + half] * pcm[n - k]; }
                y[n] = acc2 / sum;
            }
            filt = y; filtFor = rate;
        }
        private double[] filt;
        private double filtFor;

        private void UpdateBattery()
        {
            bool txActive = false;
            int bias = 0;
            if(bk0Ref == null) { machine.TryGetByName("sysbus.bk0", out bk0Ref); }
            if(bk1Ref == null) { machine.TryGetByName("sysbus.bk1", out bk1Ref); }
            foreach(var chip in new[] { bk0Ref, bk1Ref })
            {
                if(chip == null) { continue; }
                var txProp = chip.GetType().GetProperty("Transmitting");
                if(txProp == null || !(bool)txProp.GetValue(chip, null)) { continue; }
                txActive = true;
                var peek = chip.GetType().GetMethod("Peek", new[] { typeof(int) });
                if(peek != null)
                {
                    int r36 = Convert.ToInt32(peek.Invoke(chip, new object[] { 0x36 }));
                    int b = (r36 >> 8) & 0xFF;
                    if(b > bias) { bias = b; }
                }
            }
            double load = txActive ? (bias > 0 ? (0.4 + 0.6 * (bias / 255.0)) : 0.25) : 0.0;
            lastSagMv = BatterySagMv * load;
            BatteryCurrentMv = Math.Max(4500.0, BatteryBaseMv - lastSagMv);
            int raw8 = Math.Max(0, Math.Min(0xFF, (int)Math.Round(BatteryCurrentMv * 10.0 / 482.0)));
            chans[1] = (uint)(raw8 << 4);
        }

        // What starts an ordinary conversion in ADC1 and ADC2, by OCTESEL (CTRL2 b19:17): the timer and its channel, 0 = TRGOUT.
        // 6 is a pin (EXINT11), 7 software.
        private static readonly uint[] TriggerTimer = { 0x40012C00, 0x40012C00, 0x40012C00, 0x40000000, 0x40000400, 0x40000800, 0, 0 };
        private static readonly int[] TriggerChannel = { 1, 2, 3, 2, 0, 4, 0, 0 };

        // Conversions a second that the chosen timer asks for; 0 when it is off or its event never comes.
        private double TriggerHz(uint source)
        {
            ulong b = TriggerTimer[source];
            if(b == 0) { return 0; }
            var bus = machine.SystemBus;
            uint c1 = bus.ReadDoubleWord(b);
            if((c1 & 1) == 0) { return 0; }
            int ch = TriggerChannel[source];
            if(ch == 0)
            {
                uint what = (bus.ReadDoubleWord(b + 4) >> 4) & 7;                     // CTRL2 PTOS: 2 overflow, 4 to 7 a channel
                if(what < 2) { return 0; }
                ch = what >= 4 ? (int)what - 3 : 0;
            }
            else if((bus.ReadDoubleWord(b + 0x20) & (1u << (4 * (ch - 1)))) == 0) { return 0; }     // CCTRL CxEN
            if(ch != 0)                                                               // the channel's output must toggle: CMx CxOCTRL
            {
                uint mode = (bus.ReadDoubleWord(b + (ch > 2 ? 0x1Cu : 0x18u)) >> (ch % 2 == 0 ? 12 : 4)) & 7;
                if(mode == 0 || mode == 4 || mode == 5) { return 0; }
            }
            double div = bus.ReadDoubleWord(b + 0x28) & 0xFFFF;
            uint pr = bus.ReadDoubleWord(b + 0x2C);
            if((c1 & (1u << 10)) == 0) { pr &= 0xFFFF; }                              // PMEN: 32 bits wide
            return pr == 0 ? 0 : (b == 0x40012C00 ? Timer1ClockHz : TimerClockHz) / ((div + 1.0) * (pr + 1.0));
        }

        // Ordinary group on a timer with DMA: CTRL2 (0x08) ADON b0, OCDMAEN b8, OCTEN b20.
        private void Tick()
        {
            if(BatteryAuto)
            {
                if(BatteryCharge && ChargeRateMvPerSec > 0)
                {
                    BatteryBaseMv = Math.Min(BatteryMaxMv, BatteryBaseMv + ChargeRateMvPerSec / 1000.0);
                }
                else if(BatteryDrainMvPerSec > 0)
                {
                    BatteryBaseMv = Math.Max(5000.0, BatteryBaseMv - BatteryDrainMvPerSec / 1000.0);
                }
                if(++batTick >= 50)
                {
                    batTick = 0;
                    UpdateBattery();
                }
            }
            var c2 = Get(0x08);
            if(!clocked || (c2 & 1) == 0 || (c2 & (1u << 8)) == 0 || (c2 & (1u << 20)) == 0) { return; }
            var hz = TriggerHz((c2 >> 17) & 7);
            if(hz <= 0) { return; }
            adcRate = hz;
            acc += adcRate / 1000;
            var n = (int)acc; acc -= n;
            for(int i = 0; i < n; i++) { DmaRequest.Set(true); DmaRequest.Set(false); Conversions++; }
        }

        private readonly IMachine machine;
        private short[] pcm;
        private double pos, acc, adcRate;
        private double toneHz1, toneHz2, toneAmp, phase1, phase2;
        private double lastSagMv;
        private int batTick;
        private bool batteryAuto, tickEnabled;
        private IPeripheral bk0Ref, bk1Ref;
        private int srcRate;
        private bool streamLoop;
        private string streamName;

        /// <summary>The block has its clock (At32Crm.cs). Without one it takes no writes and reads 0.</summary>
        public bool Clocked
        {
            get { return clocked; }
            set { if(value == clocked) { return; } clocked = value; UpdateClock(); }
        }
        /// <summary>Writes lost because the clock was off.</summary>
        public int LostWrites { get; private set; }
        private bool clocked = true;

        public uint ReadDoubleWord(long offset)
        {
            if(!clocked) { return 0; }
            if(offset == 0x4C) { Set(0x00, Get(0x00) & ~(1u << 1)); return Conv(Next()); }   // ODT: clears OCCE
            if(offset >= 0x3C && offset <= 0x48) { return Conv((int)((Get(0x38) >> 15) & 0x1F)); }                     // PDT1..4
            return Get(offset);
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if(!clocked) { LostWrites++; return; }
            switch(offset)
            {
            case 0x00: Set(0x00, Get(0x00) & value); break;                            // STS: write 0 to clear
            case 0x08:
            {
                var sts = Get(0x00);
                if((value & (1u << 22)) != 0) { sts |= (1u << 1) | (1u << 4); }
                if((value & (1u << 21)) != 0) { sts |= (1u << 2) | (1u << 3) | (1u << 1); }
                Set(0x00, sts);
                Set(0x08, value & ~((1u << 2) | (1u << 3) | (1u << 21) | (1u << 22)));
                UpdateClock();
                break;
            }
            default: Set(offset, value); break;
            }
        }

        // The channel of this conversion: the first of the ordinary sequence, or with SQEN (CTRL1 bit 8) each of its
        // OCLEN + 1 (OSQ1 <23:20>) in turn: OSQ3 0x34 holds 1-6, OSQ2 0x30 holds 7-12, OSQ1 0x2C holds 13-16.
        private int Next()
        {
            if((Get(0x04) & (1u << 8)) == 0) { step = 0; return (int)(Get(0x34) & 0x1F); }
            int k = step;
            step = k >= (int)((Get(0x2C) >> 20) & 0xF) ? 0 : k + 1;
            return (int)((Get(0x34 - 4 * (k / 6)) >> (5 * (k % 6))) & 0x1F);
        }
        private int step;

        private uint Get(long o) { uint v; regs.TryGetValue(o, out v); return v; }
        private void Set(long o, uint v) { regs[o] = v; }
        private readonly Dictionary<long, uint> regs = new Dictionary<long, uint>();
        private readonly Dictionary<int, uint> chans = new Dictionary<int, uint>();
    }
}
