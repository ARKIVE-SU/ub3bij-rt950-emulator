// SPDX-License-Identifier: 0BSD
// BK4829 RF transceiver on the RT-950 Pro, two chips on one bit-banged 3-wire bus:
// SCK PE10, SDA PE11 (bidirectional), CS# PE8 (chip 0, VHF) / PE15 (chip 1, UHF)  [Ferrite board.rs, JKI757 pinout.md].
// Frame: CS# low, 8 address bits (bit 7 = read), 16 data bits, MSB first, latched on SCK rising.
// Read: the chip drives data bit 15 right after the 8th rising edge and the next bit after each falling edge
// (Ferrite drivers/bk4829/src/wire.rs, "BeforeFall" alignment).
// GPIO inputs: 0 = CS#, 1 = SCK, 2 = SDA (MCU -> chip). Output Sda -> gpioPortE@11.
// REG_00 reads 0x4829 (chip ID); all other registers are a plain 128 x 16-bit file for now.
//
// Our own model. BK4829 framing and register meanings: facts from the Ferrite driver (drivers/bk4829).
// Monitor: bk0 Peek 0x30 / bk0 Poke 0x02 0x0123 / bk0 Trace true / bk0 Stats
// The air (shared by both chips): bk0 Signal 146520000 -80  (a carrier, Hz and dBm) / bk0 Clear / bk0 Air
// What the receiver reads (register meanings from Ferrite drivers/bk4829/src/lib.rs, facts):
//   REG_67 RSSI, half dB: dBm = value / 2 - 160. The strongest carrier within 12.5 kHz of the tuned frequency
//     (REG_39:REG_38, 10 Hz steps), less 30 dB from 6.25 kHz off; else the noise floor, -128 dBm.
//   REG_65 noise (dB, bits 6:0) falls as the carrier rises; REG_63 glitches 0 on a carrier, 40 on noise.
//   REG_0C bit 1 squelch open: a carrier at or above REG_78's open threshold (bits 15:8, same scale as REG_67).
using System;
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Bk4829 : IDoubleWordPeripheral, IGPIOReceiver
    {
        public Bk4829(IMachine machine, string sdaPort = "gpioPortE", int sdaPin = 11, long sdaBsrr = 0)
        {
            this.machine = machine;
            this.sdaPort = sdaPort;
            this.sdaPin = sdaPin;
            this.sdaBsrr = sdaBsrr;
            regs = new ushort[128];
            Reset();
            lock(chips) { chips.Add(this); }
        }

        public GPIO Sda { get; } = new GPIO();
        public long Size => 0x10;
        public bool Trace { get; set; }
        public long Writes { get; private set; }
        public long Reads { get; private set; }

        public void Reset()
        {
            cs = true; sck = false; sda = false; phase = Phase.Done; count = 0; word = 0;
            Array.Clear(regs, 0, regs.Length);
        }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public ushort Peek(int reg) { return ReadReg(reg & 0x7F); }
        public void Poke(int reg, ushort value) { regs[reg & 0x7F] = value; }
        public string Stats() { return string.Format("reads {0}, writes {1}", Reads, Writes); }

        // ---- the 3-wire bus, as a small state machine ----
        // Address phase: 8 bits in on SCK rising edges (bit 7 = read). Write: 16 more bits in, stored after the last.
        // Read: the chip puts register bit 15 on SDA at once, then bit 14..0 one per SCK falling edge.
        public void OnGPIO(int number, bool value)
        {
            if(number == 0)
            {
                if(!value && cs) { phase = Phase.Address; count = 0; word = 0; }   // CS# falling: a new frame
                cs = value;
                return;
            }
            if(number == 2) { sda = value; return; }
            if(number != 1) { return; }
            var rising = value && !sck;
            var falling = !value && sck;
            sck = value;
            if(cs) { return; }
            if(rising) { ClockIn(); }
            else if(falling && phase == Phase.ReadOut) { ClockOut(); }
        }

        private enum Phase { Address, WriteData, ReadOut, Done }

        private void ClockIn()
        {
            if(phase == Phase.Address)
            {
                word = (word << 1) | (sda ? 1u : 0u);
                if(++count < 8) { return; }
                reg = (int)(word & 0x7F);
                count = 0;
                if((word & 0x80) != 0)
                {
                    phase = Phase.ReadOut;
                    readValue = ReadReg(reg);
                    DriveSda((readValue & 0x8000) != 0);
                    Reads++;
                    if(Trace) { this.Log(LogLevel.Info, "BK read  0x{0:X2} = 0x{1:X4}", reg, readValue); }
                }
                else { phase = Phase.WriteData; word = 0; }
            }
            else if(phase == Phase.WriteData)
            {
                word = (word << 1) | (sda ? 1u : 0u);
                if(++count < 16) { return; }
                if(reg != 0) { regs[reg] = (ushort)word; }   // REG_00 is the read-only chip ID
                Writes++;
                phase = Phase.Done;
                if(Trace) { this.Log(LogLevel.Info, "BK write 0x{0:X2} = 0x{1:X4}", reg, word & 0xFFFF); }
            }
        }

        private void ClockOut()
        {
            count++;                                         // falling edge n (1..15) puts out bit 15 - n
            DriveSda(count <= 15 && ((readValue >> (15 - count)) & 1) != 0);
            if(count >= 16) { phase = Phase.Done; }
        }

        private ushort ReadReg(int r)
        {
            switch(r)
            {
            case 0x00: return 0x4829;
            case 0x67: return (ushort)Math.Max(0, Math.Min(0x1FF, (int)Math.Round((Level() + 160) * 2)));
            case 0x65: { var d = Level(); return (ushort)(d <= NoiseFloor ? 72 : Math.Max(3, 72 - (int)(d - NoiseFloor))); }
            case 0x63: return (ushort)(Level() > NoiseFloor + 6 ? 0 : 40);
            case 0x0C:
            {
                var raw = (int)Math.Round((Level() + 160) * 2);
                var open = Level() > NoiseFloor + 6 && raw >= (regs[0x78] >> 8);
                return (ushort)((regs[0x0C] & ~2) | (open ? 2 : 0));
            }
            default: return regs[r];
            }
        }

        // ---- transmit: REG_30 bit 1 (the transmit chain; receive is 0xBFF1, bit 1 clear) ----
        public bool Transmitting => (regs[0x30] & 2) != 0;
        // Both chips at once, for the web panel: "TX 146520000" or "RX".
        public string Radio()
        {
            lock(chips) { foreach(var c in chips) { if(c.Transmitting) { return "TX " + c.TunedHz; } } }
            return "RX";
        }
        private static readonly System.Collections.Generic.List<Bk4829> chips = new System.Collections.Generic.List<Bk4829>();

        // ---- the air ----
        private const double NoiseFloor = -128;
        private static readonly System.Collections.Generic.Dictionary<long, double> air = new System.Collections.Generic.Dictionary<long, double>();
        public long TunedHz => (((long)regs[0x39] << 16) | regs[0x38]) * 10;
        public void Signal(long hz, double dbm) { lock(air) { air[hz] = dbm; } }
        public void Remove(long hz) { lock(air) { air.Remove(hz); } }
        public void Clear() { lock(air) { air.Clear(); } }
        public string Air()
        {
            var sb = new System.Text.StringBuilder();
            lock(air) { foreach(var kv in air) { sb.AppendFormat("{0} Hz {1} dBm; ", kv.Key, kv.Value); } }
            sb.AppendFormat("tuned {0} Hz, level {1} dBm", TunedHz, Level());
            return sb.ToString();
        }
        public double Level()
        {
            var f = TunedHz;
            var best = NoiseFloor;
            lock(air)
            {
                foreach(var kv in air)
                {
                    var off = Math.Abs(kv.Key - f);
                    if(off > 12500) { continue; }
                    var d = kv.Value - (off > 6250 ? 30 : 0);
                    if(d > best) { best = d; }
                }
            }
            return best;
        }

        private void DriveSda(bool level)
        {
            if(port == null)
            {
                IPeripheral per;
                if(machine.TryGetByName("sysbus." + sdaPort, out per)) { port = per as IGPIOReceiver; }
            }
            Sda.Set(level);
            port?.OnGPIO(sdaPin, level);
            // Not needed with At32GpioPort (sdaBsrr = 0); D890UV-EMU's workaround for the stock STM32 port.
            if(sdaBsrr != 0) machine.SystemBus.WriteDoubleWord((ulong)sdaBsrr, level ? (1u << sdaPin) : (1u << (sdaPin + 16)));
        }

        private readonly IMachine machine;
        private readonly string sdaPort;
        private readonly int sdaPin;
        private readonly long sdaBsrr;
        private readonly ushort[] regs;
        private IGPIOReceiver port;
        private bool cs, sck, sda;
        private Phase phase;
        private int count, reg;
        private uint word;
        private ushort readValue;
    }
}
