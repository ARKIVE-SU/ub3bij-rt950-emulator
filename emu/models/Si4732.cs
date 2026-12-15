// SPDX-License-Identifier: 0BSD
// SI4732 AM/FM/SW/SSB receiver on a bit-banged I2C bus: SCL PB6, SDA PB7, reset PA6 (low = reset), address 0x11
// [Ferrite firmware/src/board.rs]. Our own model: commands and reply layouts from Silicon Labs AN332
// (Si47xx Programming Guide, in the archive: Hertzz58 docs/pdf/Si47xx_ProgrammingGuide.pdf); reply values like
// Ferrite's mock (drivers/si4732/tests/receiver.rs, PolyForm NC, facts).
// GPIO inputs: 0 = SDA line, 1 = SCL, 2 = RST#. Output Sda -> gpioPortB@7 (low = slave pulls the line down).
// The chip is always ready (CTS); tunes and seeks complete at once (STC). RDS FIFO empty.
// Monitor: si Status / si Trace true / si Rssi 40 / si Snr 20
using System;
using System.Collections.Generic;
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Si4732 : IDoubleWordPeripheral, IGPIOReceiver
    {
        public Si4732(IMachine machine, string sdaPort = "gpioPortB", int sdaPin = 7, int address = 0x11)
        {
            this.machine = machine;
            this.sdaPort = sdaPort;
            this.sdaPin = sdaPin;
            this.address = address;
            Reset();
        }

        public GPIO Sda { get; } = new GPIO();
        public long Size => 0x10;
        public bool Trace { get; set; }
        public int Rssi { get; set; } = 25;
        public int Snr { get; set; } = 10;
        public int Commands { get; private set; }

        public void Reset()
        {
            sda = true; scl = true; phase = Phase.Idle; slaveLow = false;
            powered = false; func = -1; freq = 0; stc = false; reply = new byte[] { 0x80 };
        }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public string Status()
        {
            return string.Format("reset {0}, powered {1}, mode {2}, freq {3}, props {4}, commands {5}",
                inReset, powered, func == 0 ? "FM" : func == 1 ? "AM" : func < 0 ? "-" : func.ToString(), freq, props.Count, Commands);
        }

        public void OnGPIO(int number, bool value)
        {
            switch(number)
            {
            case 0:
                if(scl && sda && !value) { Start(); }
                else if(scl && !sda && value) { Stop(); }
                sda = value;
                break;
            case 1:
            {
                var was = scl;
                scl = value;   // first: our own SDA changes on the falling edge must not look like START/STOP
                if(!was && value) { Rising(); }
                else if(was && !value) { Falling(); }
                break;
            }
            case 2:
                if(Trace) { this.Log(LogLevel.Info, "SI4732 RST# {0}", value); }
                if(!value && !inReset) { inReset = true; powered = false; func = -1; phase = Phase.Idle; Drive(true); }
                else if(value) { inReset = false; }
                break;
            }
        }

        private enum Phase { Idle, Recv, SlaveAck, Send, MasterAck }

        private void Start()
        {
            if(phase == Phase.Recv || phase == Phase.SlaveAck) { Finish(); }
            phase = inReset ? Phase.Idle : Phase.Recv;
            bits = 0; shift = 0; addrPhase = true; rx.Clear();
            Drive(true);
        }

        private void Stop()
        {
            Finish();
            phase = Phase.Idle;
            Drive(true);
        }

        private void Rising()
        {
            switch(phase)
            {
            case Phase.Recv:
                shift = (shift << 1) | (sda ? 1 : 0);
                bits++;
                break;
            case Phase.Send:
                sent++;
                break;
            case Phase.MasterAck:
                masterAck = !sda;
                break;
            }
        }

        private void Falling()
        {
            switch(phase)
            {
            case Phase.Recv:
                if(bits < 8) { return; }
                var b = (byte)shift; bits = 0; shift = 0;
                if(addrPhase)
                {
                    addrPhase = false;
                    if(Trace) { this.Log(LogLevel.Info, "SI4732 addr byte 0x{0:X2} reset={1}", b, inReset); }
                    if((b >> 1) != address) { phase = Phase.Idle; return; }
                    reading = (b & 1) != 0;
                    readIdx = 0;
                }
                else { rx.Add(b); }
                phase = Phase.SlaveAck;
                Drive(false);
                break;
            case Phase.SlaveAck:
                if(reading) { LoadAndDrive(); }
                else { Drive(true); phase = Phase.Recv; }
                break;
            case Phase.Send:
                if(sent < 8) { Drive(((cur >> (7 - sent)) & 1) != 0); }
                else { Drive(true); phase = Phase.MasterAck; }
                break;
            case Phase.MasterAck:
                if(masterAck) { LoadAndDrive(); }
                else { Drive(true); phase = Phase.Idle; }
                break;
            }
        }

        private void LoadAndDrive()
        {
            cur = readIdx < reply.Length ? reply[readIdx] : (byte)0;
            if(readIdx == 0) { cur = StatusByte(); }
            if(Trace) { this.Log(LogLevel.Info, "SI4732 read byte {0} = 0x{1:X2}", readIdx, cur); }
            readIdx++;
            sent = 0;
            phase = Phase.Send;
            Drive(((cur >> 7) & 1) != 0);
        }

        private byte StatusByte() { return (byte)(0x80 | (stc ? 0x01 : 0x00)); }   // CTS, STCINT

        // a write transaction ended: run the command it carried
        private void Finish()
        {
            if(addrPhase || reading || rx.Count == 0) { rx.Clear(); return; }
            var c = rx.ToArray();
            rx.Clear();
            Commands++;
            Execute(c);
        }

        private void Execute(byte[] c)
        {
            byte s = 0x80;
            switch(c[0])
            {
            case 0x01: // POWER_UP
                powered = true; func = Arg(c, 1) & 0x0F; stc = false; props.Clear();
                reply = new byte[] { s };
                break;
            case 0x10: // GET_REV: part 32 (Si4732), fw 6.0, patch 0, comp 3.0, chip rev C (as Ferrite's mock)
                reply = new byte[] { s, 32, (byte)'6', (byte)'0', 0x00, 0x00, (byte)'3', (byte)'0', (byte)'C' };
                break;
            case 0x11: // POWER_DOWN
                powered = false; func = -1;
                reply = new byte[] { s };
                break;
            case 0x12: // SET_PROPERTY 0, grp, idx, hi, lo
                if(c.Length >= 6) { props[(Arg(c, 2) << 8) | Arg(c, 3)] = (ushort)((Arg(c, 4) << 8) | Arg(c, 5)); }
                reply = new byte[] { s };
                break;
            case 0x13: // GET_PROPERTY
            {
                ushort v; props.TryGetValue((Arg(c, 2) << 8) | Arg(c, 3), out v);
                reply = new byte[] { s, 0, (byte)(v >> 8), (byte)v };
                break;
            }
            case 0x14: // GET_INT_STATUS
                reply = new byte[] { s };
                break;
            case 0x20: // FM_TUNE_FREQ 0, hi, lo (10 kHz)
            case 0x40: // AM_TUNE_FREQ / SSB_TUNE_FREQ: flags, hi, lo (kHz)
                freq = (Arg(c, 2) << 8) | Arg(c, 3); stc = true;
                reply = new byte[] { s };
                break;
            case 0x21: // FM_SEEK_START
            case 0x41: // AM_SEEK_START
                stc = true;
                reply = new byte[] { s };
                break;
            case 0x22: // FM_TUNE_STATUS
            case 0x42: // AM_TUNE_STATUS
                if((Arg(c, 1) & 0x01) != 0) { stc = false; }       // INTACK
                reply = new byte[] { s, 0x01, (byte)(freq >> 8), (byte)freq, (byte)Rssi, (byte)Snr, 0, 0 };
                break;
            case 0x23: // FM_RSQ_STATUS
            case 0x43: // AM_RSQ_STATUS
                reply = new byte[] { s, 0, 0x01, 0, (byte)Rssi, (byte)Snr, 0, 0 };
                break;
            case 0x24: // FM_RDS_STATUS: FIFO empty
                reply = new byte[13]; reply[0] = s;
                break;
            default:
                reply = new byte[16]; reply[0] = s;
                break;
            }
            if(Trace) { this.Log(LogLevel.Info, "SI4732 cmd {0} -> {1}", BitConverter.ToString(c), BitConverter.ToString(reply)); }
        }

        private static int Arg(byte[] c, int i) { return i < c.Length ? c[i] : 0; }

        private void Drive(bool level)
        {
            if(level == !slaveLow && port != null) { return; }
            slaveLow = !level;
            if(port == null)
            {
                IPeripheral per;
                if(machine.TryGetByName("sysbus." + sdaPort, out per)) { port = per as IGPIOReceiver; }
            }
            Sda.Set(level);
            port?.OnGPIO(sdaPin, level);
        }

        private readonly IMachine machine;
        private readonly string sdaPort;
        private readonly int sdaPin, address;
        private readonly List<byte> rx = new List<byte>();
        private readonly Dictionary<int, ushort> props = new Dictionary<int, ushort>();
        private IGPIOReceiver port;
        private Phase phase;
        private bool sda, scl, slaveLow, addrPhase, reading, masterAck, powered, stc, inReset = true;
        private int bits, shift, sent, readIdx, func, freq;
        private byte cur;
        private byte[] reply;
    }
}
