// SPDX-License-Identifier: 0BSD
// AT32F403A DAC (0x40007400, STM32F1 layout, RM_AT32F403A_407 ch. 20). Our own model, with audio capture to WAV.
// On the RT-950 Pro DAC1 (PA4) feeds the BK4829s' microphone input (PC12 high routes it): the MCU's transmit
// audio (Ferrite hal/audio.rs play_start: DAC1 triggered by TMR6 at 48 kHz, DMA2 channel 3 into DHR12R1).
// DAC2 (PA5) is the PA drive level (Ferrite hal/pa.rs), a static value.
// Registers: CTRL 0x00 (EN1 b0, TEN1 b2, D1DMAEN b12; channel 2 = +16), SWTRG 0x04, DHR12R1 0x08, DHR12L1 0x0C,
// DHR8R1 0x10, DHR12R2 0x14, DHR12L2 0x18, DHR8R2 0x1C, DHR12RD 0x20, DHR12LD 0x24, DHR8RD 0x28, DOR1 0x2C, DOR2 0x30.
// Output follows the data register at once (the trigger only paces the DMA here; Renode's timer + DMA do that).
// Triangle generator (WAVE1 bits 7:6 = 10, MAMP1 bits 11:8; Ferrite hal/tone.rs beeps): each TMR6 update adds
// one step up to 2^(MAMP+1)-1 and back down, on top of DHR. The steps are made here once a millisecond at
// TMR6's rate, worked out from its registers (DIV +0x28, PR +0x2C, enable CTRL1 bit 0).
// Capture: every channel 1 sample while channel 1 is enabled goes to a 16-bit mono WAV at SampleRate.
//   Automatic: with OutDir set, each playback (EN1 with D1DMAEN turned on) is play_<n>.wav, closed when it stops.
//   Manual: dac Capture @file.wav / dac Stop / dac Status.
using System;
using System.IO;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Time;

namespace Antmicro.Renode.Peripherals.Analog
{
    public class At32Dac : IDoubleWordPeripheral
    {
        public At32Dac(IMachine machine)
        {
            this.machine = machine;
            Reset();
        }
        public double TimerClockHz { get; set; } = 120000000;
        public long Tmr6Base { get; set; } = 0x40001000;

        public long Size => 0x400;
        public int SampleRate { get; set; } = 48000;
        public string OutDir { get; set; }
        public uint Dor1 => dor[0];
        public uint Dor2 => dor[1];
        public long Samples { get; private set; }

        public void Reset() { if(writer != null && auto) { Close(); } ctrl = 0; dor[0] = dor[1] = 0; triIdleMs = 0; UpdateClock(); }

        private void UpdateClock()
        {
            // DAC1 enabled, triggered by TMR6 (TSEL1 = 0) and fed by DMA: TMR6 then asks for a sample at each overflow
            IPeripheral t6;
            if(machine.TryGetByName("sysbus.timer6", out t6) && t6 != null)
            {
                var p = t6.GetType().GetProperty("DacDma");
                if(p != null) { p.SetValue(t6, (ctrl & 0x103D) == 0x1005, null); }
            }
            bool need = (ctrl & 1) != 0 && Wave() == 2 && (ctrl & 4) != 0 && ((ctrl >> 3) & 7) == 0;
            if(need == tickEnabled) { return; }
            tickEnabled = need;
            if(need) { machine.ClockSource.AddClockEntry(new ClockEntry(1, 1000, Tick, this, "at32_dac")); }
            else { machine.ClockSource.TryRemoveClockEntry(Tick); }
        }

        /// <summary>The block has its clock (At32Crm.cs). Without one it takes no writes and reads 0.</summary>
        public bool Clocked
        {
            get { return clocked; }
            set { if(value == clocked) { return; } clocked = value;  }
        }
        /// <summary>Writes lost because the clock was off.</summary>
        public int LostWrites { get; private set; }
        private bool clocked = true;

        public uint ReadDoubleWord(long offset)
        {
            if(!clocked) { return 0; }
            switch(offset)
            {
            case 0x00: return ctrl;
            case 0x2C: return dor[0];
            case 0x30: return dor[1];
            default: return 0;
            }
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if(!clocked) { LostWrites++; return; }
            switch(offset)
            {
            case 0x00:
            {
                var was = Playing();
                ctrl = value;
                var now = Playing();
                if(now && !was && (ctrl & (1u << 12)) != 0 && OutDir != null && writer == null) { Open(Path.Combine(OutDir, string.Format("play_{0}.wav", ++plays)), true); }
                if(!now && was && auto) { Close(); }
                UpdateClock();
                break;
            }
            case 0x08: dhr1 = value & 0xFFF; if(Wave() == 0) { Data(0, dhr1); } break;
            case 0x0C: Data(0, (value >> 4) & 0xFFF); break;
            case 0x10: Data(0, (value & 0xFF) << 4); break;
            case 0x14: Data(1, value & 0xFFF); break;
            case 0x18: Data(1, (value >> 4) & 0xFFF); break;
            case 0x1C: Data(1, (value & 0xFF) << 4); break;
            case 0x20: Data(0, value & 0xFFF); Data(1, (value >> 16) & 0xFFF); break;
            case 0x24: Data(0, (value >> 4) & 0xFFF); Data(1, (value >> 20) & 0xFFF); break;
            case 0x28: Data(0, (value & 0xFF) << 4); Data(1, ((value >> 8) & 0xFF) << 4); break;
            }
        }

        public void Capture(string path) { Close(); Open(path, false); }
        public void Stop() { Close(); }
        public string Status()
        {
            return string.Format("ctrl 0x{0:X8} dor1 0x{1:X3} dor2 0x{2:X3}, capture {3} ({4} samples), playbacks {5}",
                ctrl, dor[0], dor[1], path ?? "off", count, plays);
        }

        private bool Playing() { return (ctrl & 1) != 0 && ((ctrl & (1u << 12)) != 0 || Wave() == 2); }
        private bool tickEnabled;
        private uint Wave() { return (ctrl >> 6) & 3; }

        // Triangle mode: SampleRate output samples a millisecond, each the triangle at that moment (its steps run
        // at TMR6's rate, often hundreds of kHz); a stopped TMR6 holds the level.
        private void Tick()
        {
            if((ctrl & 1) == 0 || Wave() != 2 || (ctrl & 4) == 0 || ((ctrl >> 3) & 7) != 0) { return; }   // TSEL1 0 = TMR6
            var b = (ulong)Tmr6Base;
            double rate = 0;
            if((machine.SystemBus.ReadDoubleWord(b) & 1) != 0)
            {
                var div = machine.SystemBus.ReadDoubleWord(b + 0x28) & 0xFFFF;
                var pr = machine.SystemBus.ReadDoubleWord(b + 0x2C) & 0xFFFF;
                rate = TimerClockHz / ((div + 1.0) * (pr + 1.0));
            }
            int top = (1 << (int)(((ctrl >> 8) & 0xF) + 1)) - 1;
            acc += SampleRate / 1000.0;
            var n = (int)acc; acc -= n;
            if(rate <= 0)
            {
                if(writer != null && auto && (ctrl & (1u << 12)) == 0)
                {
                    if(++triIdleMs >= 200) { Close(); triIdleMs = 0; }
                    else
                    {
                        var tri = phase < top ? phase : 2.0 * top - phase;
                        var sample = (uint)Math.Min(0xFFF, dhr1 + (int)tri);
                        for(int i = 0; i < n; i++) { Data(0, sample); }
                    }
                }
                return;
            }
            triIdleMs = 0;
            if(writer == null && OutDir != null) { Open(Path.Combine(OutDir, string.Format("play_{0}.wav", ++plays)), true); }
            for(int i = 0; i < n; i++)
            {
                phase = (phase + rate / SampleRate) % (2.0 * top);
                var tri = phase < top ? phase : 2.0 * top - phase;
                Data(0, (uint)Math.Min(0xFFF, dhr1 + (int)tri));
            }
        }
        private double acc;
        private double phase;
        private uint dhr1;
        private int triIdleMs;

        private void Data(int c, uint v)
        {
            dor[c] = v;
            if(c == 0 && writer != null && (ctrl & 1) != 0)
            {
                writer.Write((short)(((int)v - 2048) * 16));
                count++; Samples++;
            }
        }

        private void Open(string p, bool automatic)
        {
            path = p; auto = automatic; count = 0; triIdleMs = 0;
            writer = new BinaryWriter(Antmicro.Renode.Peripherals.Miscellaneous.HostFile.Create(p));
            writer.Write(new byte[44]);   // header written at Close, when the length is known
        }

        private void Close()
        {
            if(writer == null) { return; }
            var w = writer;
            w.Seek(0, SeekOrigin.Begin);
            int bytes = (int)(count * 2);
            w.Write(new[] { (byte)'R', (byte)'I', (byte)'F', (byte)'F' }); w.Write(36 + bytes);
            w.Write(new[] { (byte)'W', (byte)'A', (byte)'V', (byte)'E', (byte)'f', (byte)'m', (byte)'t', (byte)' ' });
            w.Write(16); w.Write((short)1); w.Write((short)1); w.Write(SampleRate); w.Write(SampleRate * 2);
            w.Write((short)2); w.Write((short)16);
            w.Write(new[] { (byte)'d', (byte)'a', (byte)'t', (byte)'a' }); w.Write(bytes);
            w.Close();
            writer = null; path = null;
        }

        private readonly IMachine machine;
        private uint ctrl;
        private readonly uint[] dor = new uint[2];
        private BinaryWriter writer;
        private string path;
        private bool auto;
        private long count;
        private int plays;
    }
}
