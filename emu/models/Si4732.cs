// SPDX-License-Identifier: 0BSD
// SI4732 AM/FM/SW/SSB receiver on a bit-banged I2C bus: SCL PB6, SDA PB7, reset PA6 (low = reset), address 0x11
// [Ferrite firmware/src/board.rs]. Our own model: commands and reply layouts from Silicon Labs AN332
// (Si47xx Programming Guide, in the archive: Hertzz58 docs/pdf/Si47xx_ProgrammingGuide.pdf); reply values like
// Ferrite's mock (drivers/si4732/tests/receiver.rs, PolyForm NC, facts).
// GPIO inputs: 0 = SDA line, 1 = SCL, 2 = RST#. Output Sda -> gpioPortB@7 (low = slave pulls the line down).
// The chip is always ready (CTS); tunes and seeks complete at once (STC). RDS FIFO empty.
// SSB patch (AN332): POWER_UP with ARG1 bit 5 (PATCH) leaves the chip waiting for patch records, 8 bytes each:
// 0x15 starts a block, 0x16 continues it, CTS after each. The model counts records and bytes; the patch content
// is not run. After the first other command the chip counts as patched; GET_REV RESP4/5 then report a patch ID
// (here: the 16-bit sum of the patch bytes, our choice). A record outside patch mode answers with ERR (bit 6).
// Monitor: si Status / si AudioStatus / si Trace true / si Rssi 40 / si Snr 20 / si PartNumber 0x3F
//   si Rds "UB3BIJ" / si RdsText "RT-950 Pro Emulator" / si RdsClear
//   si Station 10150 55 28 "MAYAK" "Radio Mayak" / si StationAudio 10150 55 28 "MAYAK" "RT" "file.wav" / si Stations / si StationsClear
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
            sda = true; scl = true; phase = Phase.Idle; func = -1; reply = new byte[] { 0x80 };
        }

        public GPIO Sda { get; } = new GPIO();
        public long Size => 0x10;
        public bool Trace { get; set; }
        public int Rssi { get; set; } = 25;
        public int Snr { get; set; } = 10;
        public byte PartNumber { get; set; } = 32;
        public ushort RdsPi { get; set; } = 0x5254;
        public string RdsPs { get; private set; } = "";
        public string RdsRt { get; private set; } = "";
        public int Commands { get; private set; }
        public int PatchRecords { get; private set; }
        public int PatchBytes { get; private set; }
        public bool Patched { get; private set; }
        public int Volume => Prop(0x4000, 63) & 0x3F;
        public bool Muted => (Prop(0x4001, 0) & 0x03) == 0x03;
        public int SsbBfoHz => (short)Prop(0x0100, 0);

        // The MCU restarting changes nothing here: this part keeps its power, its settings and what it sees on its lines.
        // (Its RST# line falls when the MCU's pins float; that is what resets it.)
        public void Reset() { }

        /// <summary>Commands and properties the firmware has used so far, for tools/metrics.py coverage.</summary>
        public string Used() { return "commands: " + string.Join(" ", usedCommands) + " | properties: " + string.Join(" ", usedProps); }
        private readonly SortedSet<string> usedCommands = new SortedSet<string>(), usedProps = new SortedSet<string>();

        private void ClearPatch() { patchMode = false; Patched = false; PatchRecords = 0; PatchBytes = 0; patchSum = 0; }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public void Rds(string stationName)
        {
            if(string.IsNullOrEmpty(stationName)) { RdsPs = ""; }
            else { var s = stationName.Length > 8 ? stationName.Substring(0, 8) : stationName.PadRight(8); RdsPs = s; }
            RebuildRds();
        }

        public void RdsText(string text)
        {
            if(string.IsNullOrEmpty(text)) { RdsRt = ""; }
            else
            {
                var s = text.Length > 64 ? text.Substring(0, 64) : text;
                var rem = s.Length % 4;
                if(rem != 0) { s = s.PadRight(s.Length + (4 - rem)); }
                RdsRt = s;
            }
            RebuildRds();
        }

        public void RdsClear()
        {
            RdsPs = "";
            RdsRt = "";
            stationDrivenRds = false;
            rdsQueue.Clear();
            rdsLast = null;
        }

        public void Station(int freqVal, int rssi = 50, int snr = 25, string ps = "", string rt = "")
        {
            stations[freqVal] = new StationInfo { Freq = freqVal, Rssi = rssi, Snr = snr, Ps = ps ?? "", Rt = rt ?? "", Wav = "" };
            if(freq == freqVal) { ApplyStationRds(); UpdateStationAudio(); }
        }

        public void StationAudio(int freqVal, int rssi, int snr, string ps, string rt, string wavPath)
        {
            stations[freqVal] = new StationInfo { Freq = freqVal, Rssi = rssi, Snr = snr, Ps = ps ?? "", Rt = rt ?? "", Wav = wavPath ?? "" };
            if(freq == freqVal) { ApplyStationRds(); UpdateStationAudio(); }
        }

        public void StationsClear()
        {
            stations.Clear();
            StopStationAudio();
            if(stationDrivenRds) { RdsClear(); }
        }

        public string AudioStatus()
        {
            var mode = func == 0 ? "FM" : func == 1 ? (Patched && props.ContainsKey(0x0101) ? "SSB" : "AM") : func < 0 ? "-" : func.ToString();
            int cr, cs; bool valid;
            CurrentSignal(out cr, out cs, out valid);
            var s = string.Format(System.Globalization.CultureInfo.InvariantCulture,
                "vol={0} mute={1} mode={2} freq={3} valid={4} rssi={5} snr={6}",
                Volume, Muted ? 1 : 0, mode, freq, valid ? 1 : 0, cr, cs);
            if(mode == "SSB")
            {
                int bwIdx = Prop(0x0101, 0) & 0xF;
                string bwName;
                switch(bwIdx)
                {
                case 0: bwName = "1.2kHz"; break;
                case 1: bwName = "2.2kHz"; break;
                case 2: bwName = "3.0kHz"; break;
                case 3: bwName = "4.0kHz"; break;
                case 4: bwName = "0.5kHz"; break;
                case 5: bwName = "1.0kHz"; break;
                default: bwName = bwIdx.ToString(); break;
                }
                s += string.Format(System.Globalization.CultureInfo.InvariantCulture, " bfo={0} bw={1}", SsbBfoHz, bwName);
            }
            else if(mode == "AM") { s += string.Format(" bw={0}Hz", Bandwidth()); }
            if(valid && SoftMuteDb() > 0) { s += string.Format(" softmute=-{0}dB", SoftMuteDb()); }
            if(agcOff) { s += " agc=off,index=" + agcIndex; }
            return s;
        }

        // What the chip does to a station's sound, by its settings (AN332): the AM channel filter or the SSB audio bandwidth, and the
        // soft mute, which turns a weak station down by slope x (threshold - SNR) dB, at most its maximum. Volume is left at full.
        private double Path(double x, double rate)
        {
            if(chain == null || chain.Rate != rate)
            {
                chain = new AudioChain(rate);
                var bw = Bandwidth();
                if(bw > 0) { chain.LowPass(bw); }
                chain.GainDb(-SoftMuteDb());
            }
            return chain.Run(x) * chain.Gain;
        }
        private bool Ssb => func == 1 && Patched && props.ContainsKey(0x0101);
        private double Bandwidth()
        {
            if(func != 1) { return 0; }
            if(Ssb) { var b = Prop(0x0101, 0) & 0xF; return b < 6 ? new[] { 1200.0, 2200, 3000, 4000, 500, 1000 }[b] : 0; }
            var a = Prop(0x3102, 3) & 0xF;
            return a < 7 ? new[] { 6000.0, 4000, 3000, 2000, 1000, 1800, 2500 }[a] : 0;
        }
        public double SoftMuteDb()
        {
            int r, snr; bool valid;
            CurrentSignal(out r, out snr, out valid);
            var fm = func == 0;
            int slope = fm ? Prop(0x1301, 2) : Prop(0x3301, 1), most = fm ? Prop(0x1302, 16) : Prop(0x3302, 8), from = fm ? Prop(0x1303, 4) : Prop(0x3303, 8);
            return Math.Max(0, Math.Min(most & 0x3F, (slope & 0x3F) * ((from & 0x3F) - snr)));
        }
        private AudioChain chain;

        private void UpdateStationAudio()
        {
            StationInfo st;
            if(powered && !inReset && !Muted && Volume > 0 && stations.TryGetValue(freq, out st) && !string.IsNullOrEmpty(st.Wav))
            {
                if(activeStationWav != st.Wav) { StartStationAudio(st.Wav); }
            }
            else if(activeStationWav != null)
            {
                StopStationAudio();
            }
        }

        private void StartStationAudio(string path)
        {
            IPeripheral per;
            if(!machine.TryGetByName("sysbus.adc1", out per) || per == null) { return; }
            var mi = per.GetType().GetMethod("Stream", new[] { typeof(string), typeof(bool) });
            if(mi != null)
            {
                activeStationWav = path;                 // also when it fails: not tried again and again
                try
                {
                    mi.Invoke(per, new object[] { path, false });
                    chain = null;
                    per.GetType().GetProperty("AirPath")?.SetValue(per, new Func<double, double, double>(Path), null);
                }
                catch(Exception e) { this.Log(LogLevel.Error, "no station audio: {0}", (e.InnerException ?? e).Message); return; }
                if(Trace) { this.Log(LogLevel.Info, "SI4732 station audio -> adc1: {0}", path); }
            }
        }

        private void StopStationAudio()
        {
            if(activeStationWav == null) { return; }
            activeStationWav = null;
            IPeripheral per;
            if(!machine.TryGetByName("sysbus.adc1", out per) || per == null) { return; }
            var mi = per.GetType().GetMethod("StreamStop", Type.EmptyTypes);
            mi?.Invoke(per, null);
        }

        public string Stations()
        {
            if(stations.Count == 0) { return "none"; }
            var parts = new List<string>();
            foreach(var kv in stations)
            {
                var st = kv.Value;
                parts.Add(string.Format("{0} rssi={1} snr={2}{3}", st.Freq, st.Rssi, st.Snr,
                    !string.IsNullOrEmpty(st.Ps) ? " ps=\"" + st.Ps + "\"" : ""));
            }
            return string.Join("; ", parts);
        }

        private bool agcOff;
        private byte agcIndex;
        private int Prop(int key, int fallback)
        {
            ushort v;
            return props.TryGetValue(key, out v) ? v : fallback;
        }

        private void CurrentSignal(out int curRssi, out int curSnr, out bool valid)
        {
            if(stations.Count == 0) { curRssi = Rssi; curSnr = Snr; valid = true; return; }
            StationInfo st;
            if(stations.TryGetValue(freq, out st)) { curRssi = st.Rssi; curSnr = st.Snr; valid = true; }
            else { curRssi = 5; curSnr = 0; valid = false; }
        }

        private void ApplyStationRds()
        {
            if(stations.Count == 0) { return; }
            StationInfo st;
            if(stations.TryGetValue(freq, out st) && (!string.IsNullOrEmpty(st.Ps) || !string.IsNullOrEmpty(st.Rt)))
            {
                RdsPs = string.IsNullOrEmpty(st.Ps) ? "" : (st.Ps.Length > 8 ? st.Ps.Substring(0, 8) : st.Ps.PadRight(8));
                if(string.IsNullOrEmpty(st.Rt)) { RdsRt = ""; }
                else
                {
                    var rt = st.Rt.Length > 64 ? st.Rt.Substring(0, 64) : st.Rt;
                    var rem = rt.Length % 4;
                    if(rem != 0) { rt = rt.PadRight(rt.Length + (4 - rem)); }
                    RdsRt = rt;
                }
                stationDrivenRds = true;
                RebuildRds();
            }
            else if(stationDrivenRds)
            {
                RdsClear();
            }
        }

        private void RebuildRds()
        {
            rdsQueue.Clear();
            if(!string.IsNullOrEmpty(RdsPs))
            {
                for(int seg = 0; seg < 4; seg++)
                {
                    var c0 = (byte)(RdsPs[seg * 2] & 0x7F);
                    var c1 = (byte)(RdsPs[seg * 2 + 1] & 0x7F);
                    rdsQueue.Enqueue(new ushort[] { RdsPi, (ushort)(0x0000 | seg), 0xE0CD, (ushort)((c0 << 8) | c1) });
                }
            }
            if(!string.IsNullOrEmpty(RdsRt))
            {
                var segs = RdsRt.Length / 4;
                for(int seg = 0; seg < segs; seg++)
                {
                    var c0 = (byte)(RdsRt[seg * 4] & 0x7F);
                    var c1 = (byte)(RdsRt[seg * 4 + 1] & 0x7F);
                    var c2 = (byte)(RdsRt[seg * 4 + 2] & 0x7F);
                    var c3 = (byte)(RdsRt[seg * 4 + 3] & 0x7F);
                    rdsQueue.Enqueue(new ushort[] { RdsPi, (ushort)(0x2000 | seg), (ushort)((c0 << 8) | c1), (ushort)((c2 << 8) | c3) });
                }
            }
        }

        public string Status()
        {
            var mode = func == 0 ? "FM" : func == 1 ? (Patched && props.ContainsKey(0x0101) ? "SSB" : "AM") : func < 0 ? "-" : func.ToString();
            return string.Format("reset {0}, powered {1}, mode {2}, freq {3}, props {4}, commands {5}, patch {6}{7}",
                inReset, powered, mode, freq, props.Count, Commands,
                patchMode || Patched ? string.Format("{0} ({1} records, {2} bytes, id 0x{3:X4})", Patched ? "loaded" : "loading", PatchRecords, PatchBytes, patchSum) : "none",
                !string.IsNullOrEmpty(RdsPs) || !string.IsNullOrEmpty(RdsRt) ? string.Format(", rds \"{0}\"", RdsPs.TrimEnd()) : "");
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
                if(!value && !inReset) { inReset = true; powered = false; func = -1; phase = Phase.Idle; StopStationAudio(); ClearPatch(); Drive(true); }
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
            if(c[0] == 0x15 || c[0] == 0x16) { PatchRecord(c); return; }
            if(patchMode && PatchRecords > 0) { patchMode = false; Patched = true;
                if(Trace) { this.Log(LogLevel.Info, "SI4732 patch loaded: {0} records, {1} bytes, id 0x{2:X4}", PatchRecords, PatchBytes, patchSum); } }
            usedCommands.Add(c[0].ToString("X2"));
            if(c[0] == 0x12 && c.Length >= 4) { usedProps.Add(((Arg(c, 2) << 8) | Arg(c, 3)).ToString("X4")); }
            switch(c[0])
            {
            case 0x01: // POWER_UP
                powered = true; func = Arg(c, 1) & 0x0F; stc = false; props.Clear(); chain = null; agcOff = false; agcIndex = 0;
                ClearPatch(); patchMode = (Arg(c, 1) & 0x20) != 0;
                reply = new byte[] { s };
                break;
            case 0x10: // GET_REV: part (default 32 = Si4732; some units report 0x3F), fw 6.0, patch ID, comp 3.0, chip rev C
            {
                var id = Patched ? patchSum : 0;
                reply = new byte[] { s, PartNumber, (byte)'6', (byte)'0', (byte)(id >> 8), (byte)id, (byte)'3', (byte)'0', (byte)'C' };
                break;
            }
            case 0x11: // POWER_DOWN
                powered = false; func = -1;
                StopStationAudio();
                reply = new byte[] { s };
                break;
            case 0x12: // SET_PROPERTY 0, grp, idx, hi, lo
                if(c.Length >= 6) { props[(Arg(c, 2) << 8) | Arg(c, 3)] = (ushort)((Arg(c, 4) << 8) | Arg(c, 5)); chain = null; UpdateStationAudio(); }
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
                freq = (Arg(c, 2) << 8) | Arg(c, 3); stc = true; bltf = false;
                ApplyStationRds();
                UpdateStationAudio();
                reply = new byte[] { s };
                break;
            case 0x21: // FM_SEEK_START
            case 0x41: // AM_SEEK_START
            {
                bool seekUp = (Arg(c, 1) & 0x08) != 0;
                bool wrap = (Arg(c, 1) & 0x04) != 0;
                int bot = c[0] == 0x21 ? Prop(0x1401, 8750) : Prop(0x3401, 520);
                int top = c[0] == 0x21 ? Prop(0x1402, 10800) : Prop(0x3402, 30000);
                bltf = false;
                if(stations.Count > 0)
                {
                    var band = new List<int>();
                    foreach(var k in stations.Keys) { if(k >= bot && k <= top) { band.Add(k); } }
                    int next = -1;
                    if(seekUp)
                    {
                        foreach(var k in band) { if(k > freq) { next = k; break; } }
                        if(next < 0 && wrap && band.Count > 0) { next = band[0]; bltf = true; }
                        else if(next < 0) { next = top; bltf = true; }
                    }
                    else
                    {
                        for(int i = band.Count - 1; i >= 0; i--) { if(band[i] < freq) { next = band[i]; break; } }
                        if(next < 0 && wrap && band.Count > 0) { next = band[band.Count - 1]; bltf = true; }
                        else if(next < 0) { next = bot; bltf = true; }
                    }
                    freq = next;
                    ApplyStationRds();
                    UpdateStationAudio();
                }
                stc = true;
                reply = new byte[] { s };
                break;
            }
            case 0x22: // FM_TUNE_STATUS
            case 0x42: // AM_TUNE_STATUS
            {
                if((Arg(c, 1) & 0x01) != 0) { stc = false; }       // INTACK
                int cr, cs; bool valid;
                CurrentSignal(out cr, out cs, out valid);
                var r1 = (byte)((valid ? 0x01 : 0x00) | (bltf ? 0x80 : 0x00));
                reply = new byte[] { s, r1, (byte)(freq >> 8), (byte)freq, (byte)cr, (byte)cs, 0, 0 };
                break;
            }
            case 0x28: // FM_AGC_OVERRIDE: disable, index
            case 0x48: // AM_AGC_OVERRIDE
                agcOff = (Arg(c, 1) & 1) != 0; agcIndex = agcOff ? (byte)Arg(c, 2) : (byte)0;
                reply = new byte[] { s };
                break;
            case 0x27: // FM_AGC_STATUS: disabled?, index of the gain in use (0 = the most)
            case 0x47: // AM_AGC_STATUS
                reply = new byte[] { s, (byte)(agcOff ? 1 : 0), agcIndex };
                break;
            case 0x23: // FM_RSQ_STATUS
            case 0x43: // AM_RSQ_STATUS
            {
                int cr, cs; bool valid;
                CurrentSignal(out cr, out cs, out valid);
                reply = new byte[] { s, 0, (byte)(valid ? 0x01 : 0x00), 0, (byte)cr, (byte)cs, 0, 0 };
                break;
            }
            case 0x24: // FM_RDS_STATUS (AN332): empty FIFO unless RDS PS/RT is configured
            {
                var arg1 = Arg(c, 1);
                var statusOnly = (arg1 & 0x04) != 0;
                var mtFifo = (arg1 & 0x02) != 0;
                if(mtFifo) { rdsQueue.Clear(); }
                if(string.IsNullOrEmpty(RdsPs) && string.IsNullOrEmpty(RdsRt))
                {
                    reply = new byte[13]; reply[0] = s;
                    break;
                }
                if(rdsQueue.Count == 0) { RebuildRds(); }
                ushort[] g;
                if(statusOnly)
                {
                    g = rdsLast ?? (rdsQueue.Count > 0 ? rdsQueue.Peek() : new ushort[4]);
                }
                else
                {
                    g = rdsQueue.Count > 0 ? rdsQueue.Dequeue() : new ushort[4];
                    rdsLast = g;
                    if(rdsQueue.Count == 0) { RebuildRds(); }
                }
                var used = (byte)Math.Min(25, rdsQueue.Count + 1);
                var r0 = (byte)(0x80 | (stc ? 0x01 : 0x00) | 0x04); // CTS | RDSINT
                reply = new byte[] {
                    r0, 0x05, 0x01, used,
                    (byte)(g[0] >> 8), (byte)g[0],
                    (byte)(g[1] >> 8), (byte)g[1],
                    (byte)(g[2] >> 8), (byte)g[2],
                    (byte)(g[3] >> 8), (byte)g[3],
                    0x00
                };
                break;
            }
            default:
                reply = new byte[16]; reply[0] = s;
                break;
            }
            if(Trace) { this.Log(LogLevel.Info, "SI4732 cmd {0} -> {1}", BitConverter.ToString(c), BitConverter.ToString(reply)); }
        }

        // 0x15 PATCH_ARGS / 0x16 PATCH_DATA: one 8-byte record of the patch download
        private void PatchRecord(byte[] c)
        {
            if(!patchMode || c.Length != 8)
            {
                reply = new byte[] { 0xC0 };   // CTS | ERR
                this.Log(LogLevel.Warning, "SI4732 patch record 0x{0:X2} ({1} bytes) outside patch mode", c[0], c.Length);
                return;
            }
            if(PatchRecords == 0 && c[0] != 0x15) { this.Log(LogLevel.Warning, "SI4732 patch starts with 0x{0:X2}, not 0x15", c[0]); }
            PatchRecords++; PatchBytes += c.Length;
            foreach(var b in c) { patchSum = (ushort)(patchSum + b); }
            reply = new byte[] { 0x80 };
            if(Trace && PatchRecords <= 2) { this.Log(LogLevel.Info, "SI4732 patch record {0}: {1}", PatchRecords, BitConverter.ToString(c)); }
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
        private struct StationInfo { public int Freq; public int Rssi; public int Snr; public string Ps; public string Rt; public string Wav; }
        private readonly SortedDictionary<int, StationInfo> stations = new SortedDictionary<int, StationInfo>();
        private readonly Queue<ushort[]> rdsQueue = new Queue<ushort[]>();
        private ushort[] rdsLast;
        private bool stationDrivenRds, bltf;
        private string activeStationWav;
        private IGPIOReceiver port;
        private Phase phase;
        private bool sda, scl, slaveLow, addrPhase, reading, masterAck, powered, stc, patchMode, inReset = true;
        private ushort patchSum;
        private int bits, shift, sent, readIdx, func, freq;
        private byte cur;
        private byte[] reply;
    }
}
