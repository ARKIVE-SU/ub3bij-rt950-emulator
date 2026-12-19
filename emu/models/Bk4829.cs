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
// BK4819 V3 register list (Beken, 2020-12-18; the BK4829 is the same family; facts, not copied text).
// Monitor: bk0 Peek 0x30 / bk0 Poke 0x02 0x0123 / bk0 Trace true / bk0 Stats
// The air (shared by both chips): bk0 Signal 146520000 -80  (a carrier, Hz and dBm)
//   bk0 SignalTone 146520000 -80 88.5  (the same with a CTCSS tone, Hz) / bk0 Clear / bk0 Air
//   bk0 SignalAudio 146520000 -73 0 "path.wav"  (starts adc1 Stream when squelch & CTCSS open, stops on close)
// What the receiver reads:
//   REG_67 RSSI <8:0>, half dB: dBm = value / 2 - 160. The strongest carrier within 12.5 kHz of the tuned frequency
//     (REG_39:REG_38, 10 Hz steps), less 30 dB from 6.25 kHz off; else the noise floor, -128 dBm.
//   REG_65 ex-noise <6:0> (dB) falls as the carrier rises; REG_63 glitch <7:0>: 0 on a carrier, 40 on noise.
//   Squelch (REG_0C<1>, 1 = link) with hysteresis. Opens when RSSI >= REG_78<15:8>, noise <= REG_4F<6:0> and
//     glitch <= REG_4E<7:0>; closes when RSSI < REG_78<7:0>, noise > REG_4F<14:8> or glitch > the larger glitch
//     threshold (REG_4D<7:0> / REG_4E<7:0>).
//   Interrupts: an event sets its REG_02 flag when its REG_3F enable is set; REG_0C<0> = any flag pending; writing
//     REG_02 clears them. Events: squelch found <3> / lost <2>, CTCSS found <7> / lost <6>.
//   CTCSS: REG_07 (mode <15:13> = 0) holds CTC1 = Hz * 20.64888 (26 MHz crystal, REG_3C<7:6>); kept separately so a
//     later CTC2 (0x21CD, mode 1) write does not clobber it. REG_0C<10> when REG_51<12> = 1 (CTCSS mode) and the open
//     carrier's tone is within 1% of CTC1. REG_68 CTCSS scan: <15> busy, <12:0> the tone's word.
//   Frequency scan: with REG_32<0> set, REG_0D<15> busy 0 and REG_0D<10:0>:REG_0E the strongest carrier (10 Hz).
//   DTMF / FSK FIFO: bk0 SendDtmf "123#" / bk0 DtmfClear (REG_0B<11:8>, REG_02<11>);
//     bk0 SendFsk "DEADBEEF" / bk0 FskTxHex / bk0 PopFskTxHex / bk0 FskClear (REG_5F RX/TX FIFO, REG_59<15:14> clear, REG_0B<6,4>, REG_02<1,12..15>).
//   CDCSS (DCS) & VOX: bk0 SignalDcs 146520000 -73 "023N" (REG_08, REG_69/6A, REG_0C<15:14>, REG_02<9:8>);
//     bk0 MicLevel 200 (REG_64, REG_31<2>, REG_46/REG_79, REG_0C<2>, REG_02<5:4>).
//   Tone generator & telemetry: Tone1Hz/Tone2Hz (REG_70..72), TxPower / RadioPower (REG_36 + DAC2),
//     SpeakerState (PE1 amp, PC15 ACC_DET, squelch, tones, AF sel, volume; read-only),
//     RxBandwidth (REG_43 narrow 12.5 kHz vs wide 25 kHz), opt-in Interference (capture effect), REG_6F AF level.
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
        public bool Interference { get; set; } = false;
        public long Writes { get; private set; }
        public long Reads { get; private set; }
        public string RxBandwidth() { return (((regs[0x43] >> 12) & 7) < 2) ? "NARROW 12.5 kHz" : "WIDE 25 kHz"; }

        public void Reset()
        {
            cs = true; sck = false; sda = false; phase = Phase.Done; count = 0; word = 0;
            PowerOn();
        }

        // Power-on register values from the BK4819 V3 register list (fields assembled into whole registers).
        private static readonly ushort[,] Defaults = {
            {0x10, 0x0038}, {0x11, 0x025A}, {0x12, 0x037B}, {0x13, 0x03DE}, {0x14, 0x0000}, {0x19, 0x8000},
            {0x1A, 0x5800}, {0x1F, 0x0008}, {0x24, 0x001E}, {0x28, 0x6B38}, {0x29, 0xAB40}, {0x2E, 0x0200},
            {0x33, 0xFF00}, {0x36, 0x003F}, {0x37, 0x1F00}, {0x38, 0x3A98}, {0x39, 0x0271}, {0x3B, 0x5880},
            {0x3C, 0x4F80}, {0x3D, 0x2AAB}, {0x3E, 0x8E6A}, {0x40, 0x14D0}, {0x43, 0x4040}, {0x44, 0x9009},
            {0x45, 0x31A9}, {0x46, 0x0050}, {0x47, 0x2100}, {0x48, 0x03CF}, {0x4D, 0x0020}, {0x4E, 0x2E08},
            {0x4F, 0x2F2E}, {0x52, 0x028F}, {0x54, 0x9009}, {0x55, 0x31A9}, {0x5A, 0x85CF}, {0x5B, 0xAB45},
            {0x5C, 0x0040}, {0x5D, 0x0F00}, {0x5E, 0x0204}, {0x71, 0x8517}, {0x72, 0x2854}, {0x74, 0xF50B},
            {0x75, 0xF50B}, {0x78, 0x4846}, {0x79, 0x4040}, {0x7A, 0x8000}, {0x7D, 0x0010}, {0x7E, 0x302E},
        };

        private void PowerOn()
        {
            Array.Clear(regs, 0, regs.Length);
            for(var i = 0; i < Defaults.GetLength(0); i++) { regs[Defaults[i, 0]] = Defaults[i, 1]; }
            squelchOpen = false; toneFound = false; ctc1 = 0; StopAirAudio();
            Interference = false;
            cdcssHi = 0; cdcssLo = 0; dcsPosFound = false; dcsNegFound = false; micLevel = 0; voxActive = false;
            dtmfQueue.Clear(); lastDtmfCode = 0;
            fskRxFifo.Clear(); fskTxFifo.Clear(); fskSyncPos = false; fskCrcOk = false;
        }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public ushort Peek(int reg) { return ReadReg(reg & 0x7F); }
        public void Poke(int reg, ushort value)
        {
            var r = reg & 0x7F;
            regs[r] = value;
            if(r == 0x07 && (value & 0xE000) == 0) { ctc1 = (ushort)(value & 0x1FFF); }
            else if(r == 0x08)
            {
                if((value & 0x8000) != 0) { cdcssHi = (ushort)(value & 0x0FFF); }
                else { cdcssLo = (ushort)(value & 0x0FFF); }
            }
        }
        public string Stats() { return string.Format("reads {0}, writes {1}", Reads, Writes); }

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
                    Reads++;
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
                    regs[0x02] = 0;                                         // writing REG_02 clears the interrupts
                    if(dtmfQueue.Count > 0) { lastDtmfCode = dtmfQueue.Dequeue(); Raise(11); }
                }
                else
                {
                    regs[reg] = (ushort)word;
                    if(reg == 0x07 && (word & 0xE000) == 0) { ctc1 = (ushort)(word & 0x1FFF); }
                    else if(reg == 0x08)
                    {
                        if((word & 0x8000) != 0) { cdcssHi = (ushort)(word & 0x0FFF); }
                        else { cdcssLo = (ushort)(word & 0x0FFF); }
                    }
                    else if(reg == 0x59)
                    {
                        if((word & 0x8000) != 0) { fskTxFifo.Clear(); }
                        if((word & 0x4000) != 0) { fskRxFifo.Clear(); fskSyncPos = false; fskCrcOk = false; }
                        if((word & 0x0800) != 0 && fskTxFifo.Count > 0) { Raise(15); }
                    }
                    else if(reg == 0x5F)
                    {
                        fskTxFifo.Add((ushort)word);
                        if((regs[0x59] & 0x0800) != 0) { Raise(14); Raise(15); }
                    }
                }
                Writes++;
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
            case 0x67: return (ushort)Math.Max(0, Math.Min(0x1FF, (int)Math.Round((Level() + 160) * 2)));
            case 0x65: return (ushort)Noise();
            case 0x64: return micLevel;
            case 0x63: return (ushort)Glitch();
            case 0x6F:
            {
                if(Tone1Hz > 0 || Tone2Hz > 0) { return 0x0050; }
                if(squelchOpen) { return (ushort)Math.Max(20, Math.Min(90, (int)Math.Round((Level() + 140) * 1.1))); }
                return 0;
            }
            case 0x02: Update(); return regs[0x02];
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
                return (ushort)(t > 0 ? ((int)Math.Round(t * ToneFactor()) & 0x1FFF) : 0x8000);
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
        private bool fskSyncPos, fskCrcOk;

        // ---- DTMF & FSK injection / inspection ----
        public void SendDtmf(string digits)
        {
            if(string.IsNullOrEmpty(digits)) { return; }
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
                dtmfQueue.Enqueue(code);
                added = true;
            }
            if(added && dtmfQueue.Count > 0)
            {
                lastDtmfCode = dtmfQueue.Dequeue();
                Raise(11);
            }
        }

        public void DtmfClear()
        {
            dtmfQueue.Clear();
            lastDtmfCode = 0;
            regs[0x02] &= unchecked((ushort)~(1 << 11));
        }

        public void SendFsk(string hex)
        {
            if(string.IsNullOrEmpty(hex)) { return; }
            var clean = new System.Text.StringBuilder(hex.Length);
            foreach(var ch in hex)
            {
                if(ch == ' ' || ch == '\t' || ch == ':' || ch == '-') { continue; }
                clean.Append(ch);
            }
            if(clean.Length < 2) { return; }
            var byteCount = (clean.Length + 1) / 2;
            var bytes = new byte[byteCount + (byteCount & 1)];
            for(var i = 0; i < byteCount; i++)
            {
                var hi = clean[i * 2];
                var lo = (i * 2 + 1 < clean.Length) ? clean[i * 2 + 1] : '0';
                bytes[i] = Convert.ToByte(new string(new[] { hi, lo }), 16);
            }
            for(var i = 0; i < bytes.Length; i += 2)
            {
                fskRxFifo.Enqueue((ushort)((bytes[i] << 8) | bytes[i + 1]));
            }
            fskSyncPos = true;
            fskCrcOk = true;
            Raise(1);
            Raise(12);
            Raise(13);
        }

        public string FskTxHex()
        {
            if(fskTxFifo.Count == 0) { return ""; }
            var sb = new System.Text.StringBuilder(fskTxFifo.Count * 4);
            foreach(var w in fskTxFifo) { sb.AppendFormat("{0:X4}", w); }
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

        private int Rssi() { return (int)Math.Round((Level() + 160) * 2); }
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
            if(open != squelchOpen) { squelchOpen = open; Raise(open ? 3 : 2); }

            var ctcssRequired = ctc1 != 0 && (regs[0x51] & 0x1000) != 0;
            var found = false;
            if(open && ctcssRequired)
            {
                var want = ctc1 / ToneFactor();
                var t = Tone();
                found = want > 0 && t > 0 && Math.Abs(t - want) <= want * 0.01;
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
                bool vox = !voxActive ? (micLevel > 0 && micLevel >= vOpen) : (micLevel > 0 && micLevel >= vClose);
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
                mi.Invoke(per, new object[] { path, false });
                activeAirWav = path;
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

        private void Raise(int bit)
        {
            if((regs[0x3F] & (1 << bit)) != 0) { regs[0x02] |= (ushort)(1 << bit); }
            if(Trace)
            {
                string name;
                switch(bit)
                {
                case 1: name = "FSK RX sync"; break;
                case 2: name = "squelch lost"; break;
                case 3: name = "squelch found"; break;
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

        // ---- transmit: REG_30 bit 1 (the transmit chain; receive is 0xBFF1, bit 1 clear) ----
        public bool Transmitting => (regs[0x30] & 2) != 0;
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
            if(bias == 0)
            {
                return string.Format("WARN_BIAS0 bias=0 g1={0} g2={1} dac2={2}", g1, g2, dac2);
            }
            string tier;
            if(dac2 > 0) { tier = dac2 < 1500 ? "LOW" : (dac2 < 2700 ? "MID" : "HIGH"); }
            else { tier = bias < 90 ? "LOW" : (bias < 170 ? "MID" : "HIGH"); }
            return string.Format("TX {0} bias={1} g1={2} g2={3} dac2={4}", tier, bias, g1, g2, dac2);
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
                        return string.Format(System.Globalization.CultureInfo.InvariantCulture, "TX {0} {1:F1}", c.TunedHz, c.TxToneHz);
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
            if(!ParseDcs(dcs, out w, out neg)) { throw new ArgumentException("bad DCS code: " + dcs); }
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
            var f = TunedHz;
            var best = NoiseFloor;
            secondBest = NoiseFloor;
            tone = 0;
            wav = null;
            dcsWord = 0;
            dcsNeg = false;
            bool narrow = ((regs[0x43] >> 12) & 7) < 2;
            long maxOff = narrow ? 7500 : 12500;
            long attenOff = narrow ? 3500 : 6250;
            double attenDb = narrow ? 25.0 : 30.0;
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
