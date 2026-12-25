// SPDX-License-Identifier: 0BSD
// BK4829 RF transceiver on the RT-950 Pro, two chips on one bit-banged 3-wire bus:
// SCK PE10, SDA PE11 (bidirectional), CS# PE8 (chip 0, VHF) / PE15 (chip 1, UHF)  [Ferrite board.rs, JKI757 pinout.md].
// Frame: CS# low, 8 address bits (bit 7 = read), 16 data bits, MSB first, latched on SCK rising.
// Read: the chip drives data bit 15 on the first SCK falling edge after the 8th address bit, and bits 14..0 on each
// following falling edge ("AfterFall" alignment: OEM V0.29 BK4829_ReadRegister_Chip1/2, real hardware, and BK4819
// datasheet Fig. 7; Ferrite and PocketFox auto-detect it).
// GPIO inputs: 0 = CS#, 1 = SCK, 2 = SDA (MCU -> chip). Output Sda -> gpioPortE@11.
// REG_00 reads 0x4829 (chip ID); writing REG_00 with bit 15 set is a soft reset to the power-on values.
//
// Our own model. BK4829 framing: facts from the Ferrite driver (drivers/bk4829). Register meanings: the
// BK4819 V3 register list (Beken, 2020-12-18), corrected for the BK4829 from the public knowledge base
// dusansimic/bk4819-bk4829 (reset values, REG_02, REG_37, REG_43, REG_5F, REG_68; facts, not copied text).
// Monitor: bk0 Peek 0x30 / bk0 Poke 0x02 0x0123 / bk0 Trace true / bk0 Stats
// The air (shared by both chips): bk0 Signal 146520000 -80  (a carrier, Hz and dBm)
//   bk0 SignalTone 146520000 -80 88.5  (the same with a CTCSS tone, Hz) / bk0 Clear / bk0 Air
//   bk0 SignalAudio 146520000 -73 0 "path.wav"  (starts adc1 Stream when squelch & CTCSS open, stops on close)
// What the receiver reads:
//   REG_67 RSSI <8:0>, half dB: dBm = value / 2 - 160. The strongest carrier within 12.5 kHz of the tuned frequency
//     (REG_39:REG_38, 10 Hz steps), less 30 dB outside the REG_43 filter; else the noise floor, -128 dBm.
//     The chip hears nothing unless REG_30 has the RX link <13:10> and RX DSP <0> on and REG_37<15> (DSP) is set.
//   REG_65 ex-noise <6:0> (dB) falls as the carrier rises; REG_63 glitch <7:0>: 0 on a carrier, 40 on noise.
//   Squelch (REG_0C<1>, 1 = link) with hysteresis. Opens when RSSI >= REG_78<15:8>, noise <= REG_4F<6:0> and
//     glitch <= REG_4E<7:0>; closes when RSSI < REG_78<7:0>, noise > REG_4F<14:8> or glitch > the larger glitch
//     threshold (REG_4D<7:0> / REG_4E<7:0>).
//   Interrupts: an event sets its REG_02 flag when its REG_3F enable is set; REG_0C<0> = any flag pending. Firmware
//     writes 0 to REG_02 and then reads the flags from it (stock, Ferrite, UV-K5): the write latches them for one read.
//     Events: <2> "squelch lost" = the squelch opens, <3> "squelch found" = it closes (UV-K1/K5 firmware agrees;
//     not yet measured on an RT-950), CTCSS found <7> / lost <6>.
//   CTCSS: REG_07 (mode <15:13> = 0) holds CTC1 = Hz * 20.64888 (26 MHz crystal, REG_3C<7:6>); kept separately so a
//     later CTC2 (0x21CD, mode 1) write does not clobber it. REG_0C<10> when REG_51<12> = 1 (CTCSS mode) and the open
//     carrier's tone is within 1% of CTC1. REG_68 CTCSS scan: <15> busy, <12:0> the tone's word, at 20.38 per Hz (CtcssScanScale; Ferrite
//     measured it on an RT-950 Pro, the documents say 20.64888).
//   Frequency scan: with REG_32<0> set, REG_0D<15> busy 0 and REG_0D<10:0>:REG_0E the strongest carrier (10 Hz).
//   DTMF / FSK FIFO: bk0 SendDtmf "123#" / bk0 DtmfClear (REG_0B<11:8>, REG_02<11>);
//     bk0 SendFsk "DEADBEEF" / bk0 FskTxHex / bk0 PopFskTxHex / bk0 FskClear (REG_5F RX/TX FIFO, REG_59<15:14> clear, REG_0B<6,4>, REG_02<1,12..15>). The first byte
//     on the air is the LOW half of a REG_5F word (measured for receive; assumed the same for transmit).
//   CDCSS (DCS) & VOX: bk0 SignalDcs 146520000 -73 "023N" (REG_08, REG_69/6A, REG_0C<15:14>, REG_02<9:8>);
//     bk0 MicLevel 200 (REG_64, REG_31<2>, REG_46/REG_79, REG_0C<2>, REG_02<5:4>).
//   Tone generator & telemetry: Tone1Hz/Tone2Hz (REG_70..72), TxPower / RadioPower (REG_36 + DAC2),
//     SpeakerState (PE1 amp, PC15 ACC_DET, squelch, tones, AF sel, volume; read-only),
//     RxBandwidth (REG_43 narrow 12.5 kHz vs wide 25 kHz), opt-in Interference (capture effect), REG_6F AF level.
using System;
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Time;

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
            cs = true;
            PowerOn();
            lock(chips) { chips.Add(this); }
        }

        public GPIO Sda { get; } = new GPIO();
        public long Size => 0x10;
        public bool Trace { get; set; }
        public bool Interference { get; set; } = false;
        public long Writes { get; private set; }
        public long Reads { get; private set; }
        public double CtcssScanScale { get; set; } = 20.38;
        // REG_43<5:4> bandwidth mode: 00 = 12.5 kHz, 01 = 6.25 kHz, 10 = 25/20 kHz.
        public string RxBandwidth()
        {
            var m = (regs[0x43] >> 4) & 3;
            return m >= 2 ? "WIDE 25 kHz" : (m == 1 ? "NARROW 6.25 kHz" : "NARROW 12.5 kHz");
        }
        // Receive filter half width, Hz: REG_43<14:12> = 2.0 to 5.5 kHz in 0.5 kHz steps, doubled by bit 5.
        private long FilterHz() { return (2000 + 500 * ((regs[0x43] >> 12) & 7)) * ((regs[0x43] & 0x20) != 0 ? 2 : 1); }
        // Where the receiver and transmitter really are: the synthesiser counts in crystal periods, and REG_3B/REG_3C<15:8> (5 Hz
        // steps) tell the chip its crystal. CrystalHz is the real one; a firmware corrects for it by writing the same number.
        public double CrystalHz { get; set; } = 26000000;
        public long OnAirHz
        {
            get
            {
                double told = (((long)(regs[0x3C] >> 8) << 16) | regs[0x3B]) * 5.0;
                return told <= 0 || told == CrystalHz ? TunedHz : (long)Math.Round(TunedHz * (CrystalHz / told));
            }
        }
        // Receive gain below the maximum, dB, of one AGC table word: LNA short <9:8>, LNA <7:5>, mixer <4:3>, PGA <2:0>.
        private static double GainOf(int w)
        {
            return new[] { -19.0, -16, -11, 0 }[(w >> 8) & 3] + new[] { -24.0, -19, -14, -9, -6, -4, -2, 0 }[(w >> 5) & 7]
                + new[] { -8.0, -6, -3, 0 }[(w >> 3) & 3] + new[] { -33.0, -27, -21, -15, -9, -6, -3, 0 }[w & 7];
        }
        // With the AGC on, RSSI is the level at the antenna. With it fixed (REG_7E<15>) at an index (<14:12>, 3 = the most gain,
        // then 2, 1, 0, -1) the reading moves with the gain: seen on the UV-K5; assumed the same here, not measured.
        private double FixedGainShift()
        {
            if((regs[0x7E] & 0x8000) == 0) { return 0; }
            int w;
            switch((regs[0x7E] >> 12) & 7)
            {
            case 3: w = regs[0x13]; break;
            case 2: w = regs[0x12]; break;
            case 1: w = regs[0x11]; break;
            case 0: w = regs[0x10]; break;
            default: w = regs[0x14]; break;
            }
            return GainOf(w) - GainOf(regs[0x13]);
        }
        public string RxGain()
        {
            return (regs[0x7E] & 0x8000) == 0 ? "auto" : string.Format(System.Globalization.CultureInfo.InvariantCulture,
                "fixed, index {0}, {1:F0} dB from the most", (((regs[0x7E] >> 12) & 7) ^ 4) - 4, FixedGainShift());
        }
        public bool Receiving => (regs[0x37] & 0x8000) != 0 && (regs[0x30] & 1) != 0 && (regs[0x30] & 0x3C00) != 0;

        // The MCU restarting changes nothing here: this part keeps its power, its settings and what it sees on its lines.
        public void Reset() { }

        // Power-on register values of the BK4829 (facts from Beken's BK4829 register table, as collected in
        // dusansimic/bk4819-bk4829; the BK4819's differ in about 50 registers).
        private static readonly ushort[,] Defaults = {
            {0x05, 0x7819}, {0x10, 0x0038}, {0x11, 0x025A}, {0x12, 0x037B}, {0x13, 0x03DE}, {0x15, 0x8005},
            {0x16, 0x8080}, {0x17, 0x7839}, {0x18, 0x4525}, {0x19, 0x9041}, {0x1A, 0x5850}, {0x1B, 0x2200},
            {0x1D, 0x2AAB}, {0x1E, 0x4C51}, {0x1F, 0x5454}, {0x21, 0x06D8}, {0x22, 0x4D08}, {0x23, 0x8410},
            {0x24, 0x8C5E}, {0x25, 0xC1BA}, {0x28, 0x0A00}, {0x29, 0xA600}, {0x2A, 0x5109}, {0x2C, 0x3462},
            {0x2D, 0x4B18}, {0x2E, 0x9608}, {0x2F, 0x98D8}, {0x32, 0x0244}, {0x33, 0xFF00}, {0x36, 0x003F},
            {0x37, 0x1F00}, {0x38, 0x3A98}, {0x39, 0x0271}, {0x3A, 0x049A}, {0x3B, 0x5880}, {0x3C, 0x4F88},
            {0x3E, 0x8E6A}, {0x40, 0x34D0}, {0x41, 0x81C3}, {0x42, 0x6B5A}, {0x43, 0x4048}, {0x44, 0x9009},
            {0x45, 0x31A9}, {0x46, 0xA050}, {0x47, 0x6140}, {0x48, 0x338F}, {0x49, 0x2830}, {0x4A, 0x5448},
            {0x4B, 0x710D}, {0x4C, 0xA520}, {0x4D, 0xA020}, {0x4E, 0x6F08}, {0x4F, 0x2F2E}, {0x52, 0x028F},
            {0x53, 0x1130}, {0x54, 0x9009}, {0x55, 0x31A9}, {0x56, 0x1021}, {0x5A, 0x85CF}, {0x5B, 0xAB45},
            {0x5C, 0x56F9}, {0x5D, 0x0F00}, {0x5E, 0x3044}, {0x71, 0x8517}, {0x72, 0x2854}, {0x73, 0x4682},
            {0x74, 0xF50B}, {0x75, 0xF50B}, {0x76, 0xE380}, {0x77, 0xA8FF}, {0x78, 0x4846}, {0x79, 0x4040},
            {0x7A, 0x889A}, {0x7B, 0xAE34}, {0x7C, 0x8000}, {0x7D, 0xE51C}, {0x7E, 0x302E},
        };

        private void PowerOn()
        {
            Array.Clear(regs, 0, regs.Length);
            for(var i = 0; i < Defaults.GetLength(0); i++) { regs[Defaults[i, 0]] = Defaults[i, 1]; }
            squelchOpen = false; toneFound = false; ctc1 = 0; StopAirAudio(); phase = Phase.Done;
            Interference = false; latched = 0; seen = 0; dtmfRun++;
            cdcssHi = 0; cdcssLo = 0; dcsPosFound = false; dcsNegFound = false; micLevel = 0; voxActive = false;
            dtmfQueue.Clear(); lastDtmfCode = 0; for(var i = 0; i < 16; i++) { dtmfCoef[i] = -1; }
            fskRxFifo.Clear(); fskTxFifo.Clear(); fskSyncPos = false; fskCrcOk = false;
        }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public ushort Peek(int reg)
        {
            if((reg & 0x7F) == 0x02) { Update(); return (ushort)(regs[0x02] | latched); }   // look without taking the flags
            return ReadReg(reg & 0x7F);
        }
        public void Poke(int reg, ushort value)
        {
            var r = reg & 0x7F;
            regs[r] = value; rxChain = null;
            if(r == 0x07 && (value & 0xE000) == 0) { ctc1 = (ushort)(value & 0x1FFF); }
            else if(r == 0x08)
            {
                if((value & 0x8000) != 0) { cdcssHi = (ushort)(value & 0x0FFF); }
                else { cdcssLo = (ushort)(value & 0x0FFF); }
            }
        }
        public string Stats() { return string.Format("reads {0}, writes {1}", Reads, Writes); }
        /// <summary>Registers the firmware has read and written so far, for tools/metrics.py coverage.</summary>
        public string Used()
        {
            var r = ""; var w = "";
            for(int i = 0; i < 128; i++) { if(wasRead[i]) { r += i.ToString("X2") + " "; } if(wasWritten[i]) { w += i.ToString("X2") + " "; } }
            return "read: " + r + "| written: " + w;
        }
        private readonly bool[] wasRead = new bool[128], wasWritten = new bool[128];

        // ---- the 3-wire bus, as a small state machine ----
        // Address phase: 8 bits in on SCK rising edges (bit 7 = read). Write: 16 more bits in, stored after the last.
        // Read: the chip puts bit 15 on the first SCK falling edge after the address, then bit 14..0 on each next falling edge.
        public void OnGPIO(int number, bool value)
        {
            if(number == 0)
            {
                if(!value && cs) { phase = Phase.Address; count = 0; word = 0; }   // CS# falling: a new frame
                else if(value) { phase = Phase.Done; }                             // CS# rising: end frame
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
                    Reads++; wasRead[reg] = true;
                    if(Trace) { this.Log(LogLevel.Info, "BK read  0x{0:X2} = 0x{1:X4}", reg, readValue); }
                }
                else { phase = Phase.WriteData; word = 0; }
            }
            else if(phase == Phase.WriteData)
            {
                word = (word << 1) | (sda ? 1u : 0u);
                if(++count < 16) { return; }
                if(reg == 0) { if((word & 0x8000) != 0) { PowerOn(); } }   // REG_00: ID on read, soft reset bit 15
                else if(reg == 0x02)
                {
                    latched = (ushort)(regs[0x02] & ~seen);                 // clears the request; the next read gets the flags
                    regs[0x02] = 0; seen = 0;
                }
                else
                {
                    regs[reg] = (ushort)word; rxChain = null;
                    if(reg == 0x07 && (word & 0xE000) == 0) { ctc1 = (ushort)(word & 0x1FFF); }
                    else if(reg == 0x08)
                    {
                        if((word & 0x8000) != 0) { cdcssHi = (ushort)(word & 0x0FFF); }
                        else { cdcssLo = (ushort)(word & 0x0FFF); }
                    }
                    else if(reg == 0x09) { dtmfCoef[(word >> 12) & 15] = (int)(word & 0xFF); }
                    else if(reg == 0x59)
                    {
                        if((word & 0x8000) != 0) { fskTxFifo.Clear(); fskTxOn = false; }
                        if((word & 0x4000) != 0) { fskRxFifo.Clear(); fskSyncPos = false; fskCrcOk = false; }
                        if((word & 0x0800) != 0 && fskTxFifo.Count > 0) { Raise(15); }
                    }
                    else if(reg == 0x5F)
                    {
                        fskTxFifo.Add((ushort)word);
                        if((regs[0x59] & 0x0800) != 0) { Raise(14); Raise(15); }
                    }
                }
                if((reg == 0x58 || reg == 0x59 || reg == 0x5F) && (regs[0x58] & 1) != 0 && (regs[0x59] & 0x0800) != 0 && fskTxFifo.Count > 0) { fskTxOn = true; fskFrame = FskFrame(); }
                Writes++; wasWritten[reg] = true;
                phase = Phase.Done;
                if(Trace) { this.Log(LogLevel.Info, "BK write 0x{0:X2} = 0x{1:X4}", reg, word & 0xFFFF); }
            }
        }

        private void ClockOut()
        {
            DriveSda(((readValue >> (15 - count)) & 1) != 0);
            if(++count >= 16) { phase = Phase.Done; }
        }

        private ushort ReadReg(int r)
        {
            switch(r)
            {
            case 0x00: return 0x4829;
            case 0x67: return (ushort)Math.Max(0, Math.Min(0x1FF, Rssi()));
            case 0x65: return (ushort)Noise();
            case 0x64: return MicHeard;
            case 0x63: return (ushort)Glitch();
            case 0x6F:
            {
                if(Tone1Hz > 0 || Tone2Hz > 0) { return 0x0050; }
                if(squelchOpen) { return (ushort)Math.Max(20, Math.Min(90, (int)Math.Round((Level() + 140) * 1.1))); }
                return 0;
            }
            case 0x02:
            {
                Update();
                var f = (ushort)(regs[0x02] | latched);
                seen |= regs[0x02]; latched = 0;                            // read first, clear after: not reported twice
                return f;
            }
            case 0x0B:
                return (ushort)(((lastDtmfCode & 0xF) << 8) | (fskSyncPos ? (1 << 6) : 0) | (fskCrcOk ? (1 << 4) : 0));
            case 0x5F:
            {
                if(fskRxFifo.Count == 0) { return 0; }
                var v = fskRxFifo.Dequeue();
                if(fskRxFifo.Count == 0) { fskSyncPos = false; }
                return v;
            }
            case 0x0C:
            {
                Update();
                var v = 0;
                if(regs[0x02] != 0) { v |= 1; }
                if(squelchOpen) { v |= 2; }
                if(voxActive) { v |= 1 << 2; }
                if(toneFound) { v |= 1 << 10; }
                if(dcsPosFound) { v |= 1 << 14; }
                if(dcsNegFound) { v |= 1 << 15; }
                return (ushort)v;
            }
            case 0x68:
            {
                var t = Tone();
                return (ushort)(t > 0 ? ((int)Math.Round(t * CtcssScanScale) & 0x1FFF) : 0x8000);
            }
            case 0x69: case 0x6A:
            {
                double unusedT; string unusedW; uint dw; bool dneg;
                ReceiveCarrier(out unusedT, out unusedW, out dw, out dneg);
                if(dw == 0) { return (ushort)(r == 0x69 ? 0x8000 : 0); }
                var onAir = dneg ? (~dw & 0x7FFFFFu) : dw;
                return (ushort)(r == 0x69 ? ((onAir >> 12) & 0x0FFF) : (onAir & 0x0FFF));
            }
            case 0x0D: case 0x0E:
            {
                if((regs[0x32] & 1) == 0) { return regs[r]; }
                var hz = Strongest();
                if(hz < 0) { return (ushort)(r == 0x0D ? 0x8000 : 0); }
                var w = hz / 10;
                return (ushort)(r == 0x0D ? ((w >> 16) & 0x7FF) : (w & 0xFFFF));
            }
            default: return regs[r];
            }
        }

        // ---- receiver state: squelch with hysteresis, CTCSS, CDCSS, VOX, interrupts ----
        private bool squelchOpen, toneFound;
        private ushort latched, seen;     // REG_02 flags held for the read after a clear; flags already read
        private int dtmfRun;
        private ushort ctc1;
        private ushort cdcssHi, cdcssLo;
        private bool dcsPosFound, dcsNegFound;
        private ushort micLevel;
        private bool voxActive;
        private string activeAirWav;
        private readonly System.Collections.Generic.Queue<byte> dtmfQueue = new System.Collections.Generic.Queue<byte>();
        private byte lastDtmfCode;
        private readonly System.Collections.Generic.Queue<ushort> fskRxFifo = new System.Collections.Generic.Queue<ushort>();
        private readonly System.Collections.Generic.List<ushort> fskTxFifo = new System.Collections.Generic.List<ushort>();
        private bool fskSyncPos, fskCrcOk, fskTxOn;

        // ---- DTMF & FSK injection / inspection ----
        // The decoder is on with REG_24<5>, for DTMF rather than SelCall with <4>. REG_09 gives it the tones: symbol <15:12>, 0 to 7
        // = 697, 770, 852, 941, 1209, 1336, 1477, 1633 Hz, as 128 * cos(2 pi f / 8400) (this fits the usual table within a step;
        // 8 to 15 are their second harmonics, not used here). A symbol never written counts as right: its power-on value is unknown.
        private static readonly double[] DtmfHz = { 697, 770, 852, 941, 1209, 1336, 1477, 1633 };
        private readonly int[] dtmfCoef = new int[16];
        private bool DtmfToneSet(int symbol)
        {
            var c = dtmfCoef[symbol];
            if(c < 0) { return true; }
            var hz = Math.Acos(Math.Max(-1, Math.Min(1, (sbyte)c / 128.0))) * 8400 / (2 * Math.PI);
            return Math.Abs(hz - DtmfHz[symbol]) <= DtmfHz[symbol] * 0.025;
        }
        private bool DtmfHears(char ch)
        {
            var at = "123A456B789C*0#D".IndexOf(char.ToUpperInvariant(ch));
            return at < 0 || (DtmfToneSet(at / 4) && DtmfToneSet(4 + at % 4));
        }

        public string SendDtmf(string digits)
        {
            if(string.IsNullOrEmpty(digits)) { return "nothing to send"; }
            if((regs[0x24] & 0x30) != 0x30)
            {
                return string.Format("not heard: the firmware has the DTMF decoder off (REG_24=0x{0:X4}, bits 5 and 4)", regs[0x24]);
            }
            var lost = "";
            var added = false;
            foreach(var ch in digits)
            {
                byte code;
                if(ch >= '0' && ch <= '9') { code = (byte)(ch - '0'); }
                else if(ch >= 'A' && ch <= 'D') { code = (byte)(10 + (ch - 'A')); }
                else if(ch >= 'a' && ch <= 'd') { code = (byte)(10 + (ch - 'a')); }
                else if(ch == '*') { code = 0xE; }
                else if(ch == '#') { code = 0xF; }
                else { continue; }
                if(!DtmfHears(ch)) { lost += ch; continue; }
                dtmfQueue.Enqueue(code);
                added = true;
            }
            if(added) { NextDtmf(++dtmfRun); }
            return (added ? "sent" : "nothing heard") + (lost != "" ? "; not heard: " + lost + " (wrong tone coefficients in REG_09)" : "");
        }

        // One digit now, the next ones every 100 ms (a usual DTMF rate).
        private void NextDtmf(int run)
        {
            if(run != dtmfRun || dtmfQueue.Count == 0) { return; }
            lastDtmfCode = dtmfQueue.Dequeue();
            Raise(11);
            if(dtmfQueue.Count > 0) { machine.ScheduleAction(TimeInterval.FromMilliseconds(100), _ => NextDtmf(run)); }
        }

        public void DtmfClear()
        {
            dtmfQueue.Clear(); dtmfRun++;
            lastDtmfCode = 0;
            regs[0x02] &= unchecked((ushort)~(1 << 11));
        }

        // The modem hears a packet only when the firmware has switched it on (REG_58<0>) and to receive (REG_59<12>), and
        // it stops after the length in REG_5D: <15:8> and <7:5> above it, plus one byte.
        public bool FskReceives => (regs[0x58] & 1) != 0 && (regs[0x59] & 0x1000) != 0;
        public int FskLength => (((regs[0x5D] >> 5) & 7) << 8 | (regs[0x5D] >> 8)) + 1;

        // What goes round the data: modem kind (REG_58<15:13>), sync bytes (REG_5A, REG_5B; two, or four with REG_59<3>), CRC (REG_5C<6>).
        private string FskFrame()
        {
            return string.Format("{0} {1} {2}", (regs[0x58] >> 13) == 1 || (regs[0x58] >> 13) == 3 ? "FFSK" : "FSK", FskSync(), (regs[0x5C] & 0x40) != 0 ? "crc" : "nocrc");
        }
        private string FskSync() { return regs[0x5A].ToString("X4") + ((regs[0x59] & 8) != 0 ? regs[0x5B].ToString("X4") : ""); }
        /// <summary>The frame of the last packet sent, e.g. "FSK 85CFAB45 crc", to hand to the other radio's SendFsk.</summary>
        public string FskAir() { return fskFrame; }
        private string fskFrame = "";

        /// <summary>A packet from another radio: heard only if its modem kind and sync bytes are the ones this firmware waits for.</summary>
        public string SendFsk(string hex, string frame)
        {
            var f = (frame ?? "").Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
            if(f.Length < 3 || !FskReceives) { return SendFsk(hex); }
            var kind = ((regs[0x58] >> 10) & 7) == 0 ? "FSK" : "FFSK";
            if(f[0] != kind) { return string.Format("not heard: sent as {0}, the receiver waits for {1} (REG_58<12:10>)", f[0], kind); }
            if(!f[1].StartsWith(FskSync())) { return string.Format("not heard: sync bytes {0} sent, the receiver waits for {1} (REG_5A, REG_5B)", f[1], FskSync()); }
            var said = SendFsk(hex);
            if(said.StartsWith("received") && (regs[0x5C] & 0x40) != 0 && f[2] != "crc") { fskCrcOk = false; said += ", CRC wrong: the sender adds none"; }
            return said;
        }

        public string SendFsk(string hex)
        {
            if(string.IsNullOrEmpty(hex)) { return "nothing to send"; }
            var clean = new System.Text.StringBuilder(hex.Length);
            foreach(var ch in hex)
            {
                if(ch == ' ' || ch == '\t' || ch == ':' || ch == '-') { continue; }
                clean.Append(ch);
            }
            if(clean.Length < 2) { return "nothing to send"; }
            if(!System.Text.RegularExpressions.Regex.IsMatch(clean.ToString(), "^[0-9A-Fa-f]+$"))
            {
                throw new Antmicro.Renode.Exceptions.RecoverableException("not hex: " + hex);
            }
            if(!FskReceives)
            {
                return string.Format("not heard: the firmware has the FSK receiver off (REG_58=0x{0:X4}, REG_59=0x{1:X4})", regs[0x58], regs[0x59]);
            }
            var byteCount = Math.Min((clean.Length + 1) / 2, FskLength);
            var bytes = new byte[byteCount + (byteCount & 1)];
            for(var i = 0; i < byteCount; i++)
            {
                var hi = clean[i * 2];
                var lo = (i * 2 + 1 < clean.Length) ? clean[i * 2 + 1] : '0';
                bytes[i] = Convert.ToByte(new string(new[] { hi, lo }), 16);
            }
            for(var i = 0; i < bytes.Length; i += 2)
            {
                fskRxFifo.Enqueue((ushort)(bytes[i] | (bytes[i + 1] << 8)));
            }
            fskSyncPos = true;
            fskCrcOk = true;
            Raise(1);
            Raise(12);
            Raise(13);
            return string.Format("received {0} bytes", byteCount);
        }

        public string FskTxHex()
        {
            if(fskTxFifo.Count == 0 || !fskTxOn) { return ""; }      // loaded, but the modem was never switched on
            var sb = new System.Text.StringBuilder(fskTxFifo.Count * 4);
            foreach(var w in fskTxFifo) { sb.AppendFormat("{0:X2}{1:X2}", w & 0xFF, w >> 8); }
            return sb.ToString();
        }

        public string PopFskTxHex()
        {
            var hex = FskTxHex();
            fskTxFifo.Clear();
            return hex;
        }

        public void FskClear()
        {
            fskRxFifo.Clear();
            fskTxFifo.Clear();
            fskSyncPos = false;
            fskCrcOk = false;
        }

        private int Rssi() { return (int)Math.Round((Level() + FixedGainShift() + 160) * 2); }
        private int Noise()
        {
            double unusedT, second; string unusedW; uint unusedD; bool unusedN;
            var best = ReceiveCarrierEx(out unusedT, out unusedW, out unusedD, out unusedN, out second);
            int n = best <= NoiseFloor ? 72 : Math.Max(3, 72 - (int)(best - NoiseFloor));
            if(Interference && best > NoiseFloor && second > NoiseFloor)
            {
                double margin = Math.Max(0.0, best - second);
                if(margin < 15.0) { n = Math.Min(127, n + (int)Math.Round((15.0 - margin) * 2.5)); }
            }
            return n;
        }
        private int Glitch()
        {
            double unusedT, second; string unusedW; uint unusedD; bool unusedN;
            var best = ReceiveCarrierEx(out unusedT, out unusedW, out unusedD, out unusedN, out second);
            int g = best > NoiseFloor + 6 ? 0 : 40;
            if(Interference && best > NoiseFloor && second > NoiseFloor)
            {
                double margin = Math.Max(0.0, best - second);
                if(margin < 6.0) { g = Math.Min(255, g + (int)Math.Round((6.0 - margin) * 8.0)); }
            }
            return g;
        }
        private double ToneFactor() { var m = (regs[0x3C] >> 6) & 3; return (m == 1 || m == 3) ? 20.97152 : 20.64888; }

        private void Update()
        {
            int rssi = Rssi(), noise = Noise(), glitch = Glitch();
            var gOpen = regs[0x4E] & 0xFF;
            var gClose = Math.Max(regs[0x4D] & 0xFF, gOpen);
            bool open;
            if(!squelchOpen) { open = rssi >= (regs[0x78] >> 8) && noise <= (regs[0x4F] & 0x7F) && glitch <= gOpen; }
            else { open = !(rssi < (regs[0x78] & 0xFF) || noise > ((regs[0x4F] >> 8) & 0x7F) || glitch > gClose); }
            if(open != squelchOpen) { squelchOpen = open; Raise(open ? 2 : 3); }

            var ctcssRequired = ctc1 != 0 && (regs[0x51] & 0x1000) != 0;
            var found = false;
            if(open && ctcssRequired)
            {
                var want = ctc1 / ToneFactor();
                var t = Tone();
                // REG_52: how far off the tone may be, to be found <11:6> and to be kept <5:0>, in 0.1 Hz or (<12>) 0.1 %
                var steps = toneFound ? regs[0x52] & 0x3F : (regs[0x52] >> 6) & 0x3F;
                var window = steps * ((regs[0x52] & 0x1000) != 0 ? want * 0.001 : 0.1);
                found = want > 0 && t > 0 && Math.Abs(t - want) <= window + 0.05;                   // half a step of rounding
            }
            if(found != toneFound) { toneFound = found; Raise(found ? 7 : 6); }

            // Gate carrier-attached WAV audio into adc1 on squelch (and matching CTCSS when enabled).
            double unusedTone; string wav; uint dcsWord; bool dcsNeg;
            ReceiveCarrier(out unusedTone, out wav, out dcsWord, out dcsNeg);

            // CDCSS (DCS) detection when REG_51<12> = 0 and REG_08 holds a 23-bit Golay codeword.
            uint programmed = (((uint)cdcssHi << 12) | cdcssLo) & 0x7FFFFFu;
            bool dcsMode = programmed != 0 && (regs[0x51] & 0x1000) == 0;
            bool pos = false, neg = false;
            if(squelchOpen && dcsMode && dcsWord != 0)
            {
                uint invProg = (~programmed) & 0x7FFFFFu;
                if(!dcsNeg && dcsWord == programmed) { pos = true; }
                else if(dcsNeg && dcsWord == programmed) { neg = true; }
                else if(!dcsNeg && dcsWord == invProg) { neg = true; }
                else if(dcsNeg && dcsWord == invProg) { pos = true; }
            }
            bool wasDcs = dcsPosFound || dcsNegFound;
            bool nowDcs = pos || neg;
            dcsPosFound = pos;
            dcsNegFound = neg;
            if(nowDcs != wasDcs) { Raise(nowDcs ? 9 : 8); }

            // VOX detection (REG_31<2> enable, REG_46<10:0> open, REG_79<10:0> close).
            if((regs[0x31] & 4) != 0)
            {
                int vOpen = regs[0x46] & 0x7FF;
                int vClose = regs[0x79] & 0x7FF;
                bool vox = !voxActive ? (MicHeard > 0 && MicHeard >= vOpen) : (MicHeard > 0 && MicHeard >= vClose);
                if(vox != voxActive) { voxActive = vox; Raise(vox ? 5 : 4); }
            }
            else if(voxActive)
            {
                voxActive = false;
                Raise(4);
            }

            if(squelchOpen && !string.IsNullOrEmpty(wav) && (!ctcssRequired || toneFound))
            {
                if(activeAirWav != wav) { StartAirAudio(wav); }
            }
            else if(activeAirWav != null)
            {
                StopAirAudio();
            }
        }

        private void StartAirAudio(string path)
        {
            IPeripheral per;
            if(!machine.TryGetByName("sysbus.adc1", out per) || per == null) { return; }
            var mi = per.GetType().GetMethod("Stream", new[] { typeof(string), typeof(bool) });
            if(mi != null)
            {
                activeAirWav = path;                 // also when it fails: not tried again and again
                try
                {
                    mi.Invoke(per, new object[] { path, false });
                    rxChain = null;
                    per.GetType().GetProperty("AirPath")?.SetValue(per, new Func<double, double, double>(RxPath), null);
                }
                catch(Exception e) { this.Log(LogLevel.Error, "no air audio: {0}", (e.InnerException ?? e).Message); return; }
                if(Trace) { this.Log(LogLevel.Info, "BK air audio -> adc1: {0}", path); }
            }
        }

        private void StopAirAudio()
        {
            if(activeAirWav == null) { return; }
            activeAirWav = null;
            IPeripheral per;
            if(!machine.TryGetByName("sysbus.adc1", out per) || per == null) { return; }
            var mi = per.GetType().GetMethod("StreamStop", Type.EmptyTypes);
            mi?.Invoke(per, null);
        }

        // ---- sound: what the filter and gain registers do to it (BkAudio.cs) ----
        // The voice amplitude the chip measures follows the microphone sensitivity, REG_7D<5:0> in 0.5 dB steps; a level given with
        // MicLevel is the one read at 0x12, the setting of the stock firmware.
        private ushort MicHeard => (ushort)Math.Min(0xFFFF, Math.Round(micLevel * Math.Pow(10, ((regs[0x7D] & 0x3F) - 0x12) * 0.5 / 20)));

        // Received sound on its way to the EARO pin (PA2, an ADC input). Full scale in = full scale out with the stock settings.
        private double RxPath(double x, double rate)
        {
            if(rxChain == null || rxChain.Rate != rate) { rxChain = RxChain(rate); }
            return rxChain.Gain == 0 ? 0 : rxChain.Run(x + rxOffset) * rxChain.Gain;
        }
        private AudioChain RxChain(double rate)
        {
            var c = new AudioChain(rate);
            var select = (regs[0x47] >> 8) & 0xF;                           // AF output: 1 = sound; 0, tones and test outputs carry none
            if((regs[0x30] & 0x200) == 0 || select == 0 || select == 2 || select == 3 || select == 6 || select == 8) { c.Gain = 0; return c; }
            // A carrier off the tuned frequency gives a steady voltage: the AFC (REG_73<4> = 0) tunes it out, the DC filter
            // (REG_28<11:9>, 0 = bypass) stops it. 5 kHz off = full scale.
            rxOffset = (regs[0x73] & 0x10) == 0 ? 0 : Math.Max(-1, Math.Min(1, OffsetHz() / 5000.0));
            if(select != 1) { return c; }                                   // the undocumented outputs: straight from the discriminator
            if((regs[0x28] & 0x0E00) != 0) { c.HighPass(20); }
            if((regs[0x2B] & 0x100) != 0) { c.Emphasis(true); }            // no de-emphasis: what the sender raised stays raised
            else { c.GainDb(((regs[0x2F] >> 8) & 0x3F) - 24); }
            if((regs[0x2B] & 0x400) == 0) { c.HighPass(300); }
            if((regs[0x2B] & 0x200) == 0) { c.LowPass(3000); }
            c.Bell(300, AudioChain.Db300(regs[0x54], regs[0x55]));
            c.Bell(3000, AudioChain.Db3000(regs[0x75]));
            c.GainDb((regs[0x43] & 4) != 0 ? 6 : 0);
            var g2 = (regs[0x48] >> 4) & 0x3F;                              // Gain2, 0.5 dB steps, 0 = mute; DAC gain <3:0>, about 2 dB
            if(g2 == 0) { c.Gain = 0; }
            c.GainDb((g2 - 0x2B) * 0.5 + ((regs[0x48] & 0xF) - 15) * 2);
            if((regs[0x47] & 0x2000) != (0x6042 & 0x2000)) { c.Gain = -c.Gain; }
            return c;
        }
        private double OffsetHz()
        {
            long f = OnAirHz, best = long.MaxValue;
            lock(air) { foreach(var hz in air.Keys) { if(Math.Abs(hz - f) < Math.Abs(best)) { best = hz - f; } } }
            return Math.Abs(best) <= 2 * FilterHz() ? best : 0;
        }
        /// <summary>One line on the receive sound path, as set now: gain at 300, 1000 and 3000 Hz.</summary>
        public string RxAudio() { return Response(RxChain(48000)); }
        private static string Response(AudioChain c)
        {
            if(c.Gain == 0) { return "silent"; }
            var s = "";
            foreach(var hz in new[] { 300, 1000, 3000 })
            {
                double peak = 0;
                for(int i = 0; i < 9600; i++) { var y = c.Run(0.01 * Math.Sin(2 * Math.PI * hz * i / 48000)); if(i > 4800) { peak = Math.Max(peak, Math.Abs(y * c.Gain)); } }
                s += string.Format(System.Globalization.CultureInfo.InvariantCulture, "{0} Hz {1:+0.0;-0.0;0.0} dB{2}", hz, 20 * Math.Log10(peak / 0.01), hz < 3000 ? ", " : "");
            }
            return s;
        }

        /// <summary>
        /// How a voice goes on the air with the firmware's settings: micWav through the transmit path into onAirWav, as a receiver
        /// with ordinary de-emphasis hears it. Full scale = the deviation of REG_40 = 0x4D0 (power-on). Only while transmitting.
        /// </summary>
        public string TxAudio(string micWav, string onAirWav)
        {
            if(!Transmitting) { throw new Antmicro.Renode.Exceptions.RecoverableException("not transmitting: press PTT first"); }
            int rate;
            var mic = WavFile.Read(micWav, out rate);
            var c = new AudioChain(rate);
            var muted = (regs[0x40] & 0x1000) == 0 || (regs[0x50] & 0x8000) != 0 || (regs[0x30] & 4) == 0;
            c.GainDb(((regs[0x7D] & 0x3F) - 0x12) * 0.5);                  // microphone sensitivity; 0x12 = stock
            if((regs[0x29] & 0x0E00) != 0) { c.HighPass(20); }             // DC filter
            var bypass = (regs[0x47] & 1) != 0;
            if(!bypass)
            {
                if((regs[0x2B] & 4) == 0) { c.HighPass(300); }
                if((regs[0x2B] & 2) == 0) { c.LowPass(3000); }
                c.Bell(300, AudioChain.Db300(regs[0x44], regs[0x45]));
                c.Bell(3000, AudioChain.Db3000(regs[0x74]));
                if((regs[0x2B] & 1) == 0) { c.Emphasis(true); c.GainDb((regs[0x2C] & 0x3F) - 34); }   // 34 = the power-on setting
            }
            c.Hardness = ((regs[0x2F] >> 5) & 7) / 7.0;                    // soft limiter: factor, and threshold 0.5 to 0.99
            c.Limit = c.Hardness > 0 ? 0.5 + 0.49 * (regs[0x2F] & 0x1F) / 31 : 0;
            c.SoftLimit();
            if(!bypass) { c.LowPass(new[] { 3000.0, 2500, 2750, 3500, 5500, 5000, 4500, 4000 }[(regs[0x43] >> 6) & 7]); }
            var deviation = (regs[0x40] & 0xFFF) / (double)0x4D0;
            var ear = new AudioChain(rate);
            ear.Emphasis(false);
            var heard = new short[mic.Length]; double peak = 0;
            for(int i = 0; i < mic.Length && !muted; i++)
            {
                var y = c.Run(mic[i] / 32768.0) * deviation;
                peak = Math.Max(peak, Math.Abs(y));
                heard[i] = (short)Math.Max(-32768, Math.Min(32767, Math.Round(ear.Run(y) * 32768)));
            }
            WavFile.Write(onAirWav, heard, rate);
            return muted ? "silent: the transmit sound is muted, its microphone input is off, or the deviation is off"
                : string.Format(System.Globalization.CultureInfo.InvariantCulture, "peak deviation {0:F0} % of the power-on setting's, limiter at work {1:F0} % of the time",
                    peak * 100, 100.0 * c.LimitedSamples / Math.Max(1, mic.Length));
        }
        private AudioChain rxChain;
        private double rxOffset;

        private void Raise(int bit)
        {
            if((regs[0x3F] & (1 << bit)) != 0) { regs[0x02] |= (ushort)(1 << bit); }
            if(Trace)
            {
                string name;
                switch(bit)
                {
                case 1: name = "FSK RX sync"; break;
                case 2: name = "squelch opened (REG_02 squelch lost)"; break;
                case 3: name = "squelch closed (REG_02 squelch found)"; break;
                case 4: name = "VOX lost"; break;
                case 5: name = "VOX found"; break;
                case 6: name = "CTCSS lost"; break;
                case 7: name = "CTCSS found"; break;
                case 8: name = "CDCSS lost"; break;
                case 9: name = "CDCSS found"; break;
                case 11: name = "DTMF/5Tone found"; break;
                case 12: name = "FSK FIFO almost full"; break;
                case 13: name = "FSK RX finished"; break;
                case 14: name = "FSK FIFO almost empty"; break;
                case 15: name = "FSK TX finished"; break;
                default: name = "bit " + bit; break;
                }
                this.Log(LogLevel.Info, "BK event {0}", name);
            }
        }

        // ---- transmit: REG_30 TX DSP <1> with the PLL/VCO <7:4> on, and the DSP powered (REG_37<15>) ----
        public bool Transmitting => (regs[0x37] & 0x8000) != 0 && (regs[0x30] & 2) != 0 && (regs[0x30] & 0xF0) != 0;
        // The DCS word sent: REG_51<15> on, <12> 0. On the BK4829 bit 13 = 1 sends the word as written, 0 its complement.
        public string TxDcs()
        {
            uint w = (((uint)cdcssHi << 12) | cdcssLo) & 0x7FFFFFu;
            if((regs[0x51] & 0x9000) != 0x8000 || w == 0) { return "off"; }
            return string.Format("0x{0:X6}", (regs[0x51] & 0x2000) != 0 ? w : (~w & 0x7FFFFFu));
        }
        // Configured transmit CTCSS tone (Hz, 0 if disabled).
        public double TxToneHz => ((regs[0x51] & 0x9000) == 0x9000 && ctc1 != 0) ? Math.Round(ctc1 / ToneFactor(), 1) : 0.0;
        // Internal tone generator frequencies (REG_70<15> / <7> enable, REG_71 / REG_72 word = Hz * 10.32444 at 26 MHz).
        public double Tone1Hz => ((regs[0x70] & 0x8000) != 0) ? Math.Round(regs[0x71] / (ToneFactor() * 0.5), 1) : 0.0;
        public double Tone2Hz => ((regs[0x70] & 0x0080) != 0) ? Math.Round(regs[0x72] / (ToneFactor() * 0.5), 1) : 0.0;
        public bool SquelchOpen => squelchOpen;

        private uint ReadDac2()
        {
            IPeripheral per;
            if(!machine.TryGetByName("sysbus.dac", out per) || per == null) { return 0u; }
            var prop = per.GetType().GetProperty("Dor2");
            if(prop == null) { return 0u; }
            return Convert.ToUInt32(prop.GetValue(per, null));
        }

        private int ReadGpioPin(string portName, int pin)
        {
            IPeripheral per;
            if(!machine.TryGetByName("sysbus." + portName, out per) || per == null) { return -1; }
            var dwp = per as IDoubleWordPeripheral;
            if(dwp == null) { return -1; }
            return (int)((dwp.ReadDoubleWord(0x08) >> pin) & 1);
        }

        public string TxPower()
        {
            if(!Transmitting) { return "OFF"; }
            int bias = (regs[0x36] >> 8) & 0xFF;
            int g1 = (regs[0x36] >> 3) & 7;
            int g2 = regs[0x36] & 7;
            uint dac2 = ReadDac2();
            if(bias == 0 && dac2 == 0)          // stock leaves REG_36 bias at 0 and drives the amplifier from DAC2
            {
                return string.Format("WARN_BIAS0 bias=0 g1={0} g2={1} dac2={2}", g1, g2, dac2);
            }
            string tier;
            if(dac2 > 0) { tier = dac2 < 1500 ? "LOW" : (dac2 < 2700 ? "MID" : "HIGH"); }
            else { tier = bias < 90 ? "LOW" : (bias < 170 ? "MID" : "HIGH"); }
            var voice = (regs[0x40] & 0x1000) == 0 ? " NO-DEVIATION" : (regs[0x50] & 0x8000) != 0 ? " MUTED" : "";
            if((regs[0x30] & 8) == 0) { voice += " PA-GAIN-OFF"; }          // REG_30<3>: nothing drives the power amplifier
            return string.Format("TX {0} bias={1} g1={2} g2={3} dac2={4}{5}", tier, bias, g1, g2, dac2, voice);
        }

        public string RadioPower()
        {
            lock(chips) { foreach(var c in chips) { if(c.Transmitting) { return c.TxPower(); } } }
            return "OFF";
        }

        // Read-only virtual speaker telemetry across both chips (does not call Update() or alter IRQ flags).
        public string SpeakerState()
        {
            int amp = ReadGpioPin("gpioPortE", 1);
            int acc = ReadGpioPin("gpioPortC", 15);
            bool anyTx = false, anySq = false;
            double bestRssi = NoiseFloor;
            double t1 = 0.0, t2 = 0.0;
            Bk4829 active = this;
            bool haveActive = false;
            lock(chips)
            {
                foreach(var c in chips)
                {
                    if(c.Transmitting) { anyTx = true; }
                    if(c.squelchOpen)
                    {
                        anySq = true;
                        double lvl = c.Level();
                        if(lvl > bestRssi) { bestRssi = lvl; }
                    }
                    double ct1 = c.Tone1Hz;
                    double ct2 = c.Tone2Hz;
                    if(t1 == 0.0 && ct1 > 0.0) { t1 = ct1; }
                    if(t2 == 0.0 && ct2 > 0.0) { t2 = ct2; }
                    if(!haveActive && (ct1 > 0.0 || ct2 > 0.0 || c.squelchOpen))
                    {
                        active = c;
                        haveActive = true;
                    }
                }
            }
            int afSel = (active.regs[0x47] >> 8) & 0xF;
            int vol = active.regs[0x48] & 0xF;
            return string.Format(System.Globalization.CultureInfo.InvariantCulture,
                "AMP={0} ACC={1} SQ={2} RSSI={3:F0} T1={4:F1} T2={5:F1} AF={6} VOL={7} TX={8}",
                amp == 1 ? 1 : 0, acc == 0 ? 1 : 0, anySq ? 1 : 0, bestRssi, t1, t2, afSel, vol, anyTx ? 1 : 0);
        }
        // Both chips at once, for the web panel: "TX 146520000" or "RX".
        public string Radio()
        {
            lock(chips) { foreach(var c in chips) { if(c.Transmitting) { return "TX " + c.TunedHz; } } }
            return "RX";
        }
        // Both chips with CTCSS tone, for linked radios: "TX 146520000 88.5" or "RX".
        public string RadioFull()
        {
            lock(chips)
            {
                foreach(var c in chips)
                {
                    if(c.Transmitting)
                    {
                        return string.Format(System.Globalization.CultureInfo.InvariantCulture, "TX {0} {1:F1}", c.OnAirHz, c.TxToneHz);
                    }
                }
            }
            return "RX";
        }
        private static readonly System.Collections.Generic.List<Bk4829> chips = new System.Collections.Generic.List<Bk4829>();

        // ---- the air ----
        private const double NoiseFloor = -128;
        // A carrier on the air: level (dBm), optional CTCSS tone (Hz, 0 = none), optional receive WAV path, optional DCS.
        private struct Carrier { public double Dbm; public double Tone; public string Wav; public uint DcsWord; public bool DcsNeg; }
        private static readonly System.Collections.Generic.Dictionary<long, Carrier> air = new System.Collections.Generic.Dictionary<long, Carrier>();
        public long TunedHz => (((long)regs[0x39] << 16) | regs[0x38]) * 10;
        public void Signal(long hz, double dbm) { SignalTone(hz, dbm, 0); }
        public void SignalTone(long hz, double dbm, double toneHz) { lock(air) { air[hz] = new Carrier { Dbm = dbm, Tone = toneHz, Wav = null }; } }
        public void SignalAudio(long hz, double dbm, double toneHz, string wavPath) { lock(air) { air[hz] = new Carrier { Dbm = dbm, Tone = toneHz, Wav = wavPath }; } }
        public void SignalDcs(long hz, double dbm, string dcs)
        {
            uint w; bool neg;
            if(!ParseDcs(dcs, out w, out neg)) { throw new Antmicro.Renode.Exceptions.RecoverableException("bad DCS code: " + dcs); }
            lock(air) { air[hz] = new Carrier { Dbm = dbm, Tone = 0, Wav = null, DcsWord = w, DcsNeg = neg }; }
            Update();
        }
        public void MicLevel(int amplitude)
        {
            micLevel = (ushort)Math.Max(0, Math.Min(0xFFFF, amplitude));
            Update();
        }
        private static uint EncodeDcs23(int octalCode)
        {
            uint data = 0x800u | ((uint)octalCode & 0x1FFu);
            uint r = data << 11;
            for(int i = 22; i >= 11; i--)
            {
                if(((r >> i) & 1u) != 0) { r ^= 0xC75u << (i - 11); }
            }
            return (data | (r << 12)) & 0x7FFFFFu;
        }
        private static bool ParseDcs(string spec, out uint word, out bool neg)
        {
            word = 0; neg = false;
            if(string.IsNullOrWhiteSpace(spec)) { return false; }
            var s = spec.Trim().ToUpperInvariant();
            if(s.StartsWith("D") && s.Length > 1) { s = s.Substring(1); }
            if(s.EndsWith("I") || s.EndsWith("R")) { neg = true; s = s.Substring(0, s.Length - 1); }
            else if(s.EndsWith("N")) { neg = false; s = s.Substring(0, s.Length - 1); }
            if(!System.Text.RegularExpressions.Regex.IsMatch(s, "^(0X[0-9A-F]{1,8}|[0-7]{1,3})$")) { return false; }
            if(s.StartsWith("0X"))
            {
                word = Convert.ToUInt32(s.Substring(2), 16) & 0x7FFFFFu;
                return word != 0;
            }
            int octal = Convert.ToInt32(s, 8);
            word = EncodeDcs23(octal);
            return word != 0;
        }
        public void Remove(long hz) { lock(air) { air.Remove(hz); } Update(); }
        public void Clear() { lock(air) { air.Clear(); } StopAirAudio(); }
        public string Air()
        {
            var sb = new System.Text.StringBuilder();
            lock(air)
            {
                foreach(var kv in air)
                {
                    sb.AppendFormat("{0} Hz {1} dBm{2}{3}{4}; ", kv.Key, kv.Value.Dbm,
                        kv.Value.Tone > 0 ? " tone " + kv.Value.Tone + " Hz" : "",
                        kv.Value.DcsWord != 0 ? string.Format(" dcs 0x{0:X6}{1}", kv.Value.DcsWord, kv.Value.DcsNeg ? "I" : "N") : "",
                        !string.IsNullOrEmpty(kv.Value.Wav) ? " wav " + System.IO.Path.GetFileName(kv.Value.Wav) : "");
                }
            }
            sb.AppendFormat("tuned {0} Hz, level {1} dBm, squelch {2}", TunedHz, Level(), squelchOpen ? "open" : "closed");
            return sb.ToString();
        }
        public double Level() { double tone; return Receive(out tone); }

        // The tone of the carrier the receiver hears (0 if none or no carrier).
        private double Tone() { double tone; Receive(out tone); return tone; }

        private double Receive(out double tone)
        {
            string wav;
            return Receive(out tone, out wav);
        }

        private double Receive(out double tone, out string wav)
        {
            uint dw; bool dn;
            return ReceiveCarrier(out tone, out wav, out dw, out dn);
        }

        private double ReceiveCarrier(out double tone, out string wav, out uint dcsWord, out bool dcsNeg)
        {
            double unusedSecond;
            return ReceiveCarrierEx(out tone, out wav, out dcsWord, out dcsNeg, out unusedSecond);
        }

        private double ReceiveCarrierEx(out double tone, out string wav, out uint dcsWord, out bool dcsNeg, out double secondBest)
        {
            var f = OnAirHz;
            var best = NoiseFloor;
            secondBest = NoiseFloor;
            tone = 0;
            wav = null;
            dcsWord = 0;
            dcsNeg = false;
            if(!Receiving) { return best; }
            long attenOff = FilterHz();
            long maxOff = 2 * attenOff;
            const double attenDb = 30.0;
            lock(air)
            {
                foreach(var kv in air)
                {
                    var off = Math.Abs(kv.Key - f);
                    if(off > maxOff) { continue; }
                    var d = kv.Value.Dbm - (off > attenOff ? attenDb : 0.0);
                    if(d > best)
                    {
                        secondBest = best;
                        best = d;
                        tone = kv.Value.Tone;
                        wav = kv.Value.Wav;
                        dcsWord = kv.Value.DcsWord;
                        dcsNeg = kv.Value.DcsNeg;
                    }
                    else if(d > secondBest)
                    {
                        secondBest = d;
                    }
                }
            }
            return best;
        }

        // The strongest carrier anywhere on the air, for the frequency scan (-1 if the air is empty).
        private long Strongest()
        {
            long hz = -1;
            var best = double.MinValue;
            lock(air) { foreach(var kv in air) { if(kv.Value.Dbm > best) { best = kv.Value.Dbm; hz = kv.Key; } } }
            return hz;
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
