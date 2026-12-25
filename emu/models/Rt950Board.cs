// SPDX-License-Identifier: 0BSD
// RT-950 Pro board input levels: the keys and detect lines that are not part of the key matrix.
// Our own model. Pin facts: Ferrite firmware/src/board.rs and JKI757's RT-950 pinout notes.
//
// Every listed pin is driven into its GPIO port's input once a millisecond of virtual time, so a firmware that resets
// its ports or reconfigures a pin still reads the level the board would give it. Keys and detects on this radio are
// active-low with pull-ups: "1" = idle / not pressed, "0" = pressed / asserted.
//
// Platform parameter:   levels: "E5=1,A12=1,E3=1,E0=0"   (port letter + pin number = 0 or 1)
// Monitor commands:
//   board Set "E3" false         hold PE3 low (PTT pressed) until changed
//   board Press "E5" 150         hold PE5 low for 150 ms of virtual time, then back to its idle level
//   board Levels                 list every driven pin and its level
//   board Power                  read PWR_HOLD(PA11), BT_PWR(PB9), GPS_PWR_N(PA8), SW(PE0)
//   board Knob 1                 turn EC11 rotary encoder (PB4=A, PB5=B) 1 detent CW (-1 CCW)
//   board KnobClear              clear queued rotary encoder transitions
//   board Accessory true         plug/unplug speaker-mic detect on PC15 (active-low)
//   board AudioRoute             read ACC_DET(PC15), PE1, PB8, PC12
//   board Indicators             read RED(PC13), GREEN(PC14), BL% (TMR8/PC6), KEYBL% (TMR2/PB3)
//   board PowerEnforce true      halt CPU if SW(PE0)=1 and PWR_HOLD(PA11)=0 for 20 ms
//   board PowerSwitch false      release PE0 power switch (active-low: false -> PE0=1)
using System;
using System.Collections.Generic;
using System.Linq;
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.CPU;
using Antmicro.Renode.Time;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Rt950Board : IDoubleWordPeripheral
    {
        public Rt950Board(IMachine machine, string levels = "")
        {
            this.machine = machine;
            foreach(var item in levels.Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries))
            {
                var kv = item.Split('=');
                idle[Name(kv[0])] = kv.Length < 2 || kv[1].Trim() != "0";
            }
            Reset();
            machine.ClockSource.AddClockEntry(new ClockEntry(1, 1000, Tick, this, "rt950_board"));
        }

        public long Size => 0x10;
        public bool PowerEnforce { get; set; } = false;
        public bool PoweredOff { get; private set; } = false;

        public void Reset()
        {
            level.Clear();
            foreach(var kv in idle) { level[kv.Key] = kv.Value; }
            until.Clear();
            knobQueue.Clear();
            knobWaitMs = 0;
            knobA = level.ContainsKey("B4") ? level["B4"] : true;
            knobB = level.ContainsKey("B5") ? level["B5"] : true;
            PoweredOff = false;
            powerDropMs = 0;
            DriveAll();
        }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public void Set(string pin, bool high)
        {
            var p = Name(pin);
            level[p] = high;
            until.Remove(p);
            Drive(p, high);
        }

        public void Press(string pin, int milliseconds)
        {
            var p = Name(pin);
            level[p] = false;
            until[p] = now + Math.Max(1, milliseconds);
            Drive(p, false);
        }

        public string Levels()
        {
            return string.Join(" ", level.OrderBy(kv => kv.Key).Select(kv => kv.Key + "=" + (kv.Value ? "1" : "0")));
        }

        public void PowerSwitch(bool on)
        {
            Set("E0", !on);
        }

        public string Power()
        {
            var s = string.Format("PWR_HOLD(PA11)={0} BT_PWR(PB9)={1} GPS_PWR_N(PA8)={2} SW(PE0)={3}",
                ReadPin("A", 11), ReadPin("B", 9), ReadPin("A", 8), ReadPin("E", 0));
            return PoweredOff ? (s + " POWER_OFF") : s;
        }

        public void Accessory(bool plugged)
        {
            Set("C15", !plugged);
        }

        public string AudioRoute()
        {
            return string.Format("ACC_DET(PC15)={0} PE1={1} PB8={2} PC12={3}",
                ReadPin("C", 15), ReadPin("E", 1), ReadPin("B", 8), ReadPin("C", 12));
        }

        public string Indicators()
        {
            int red = ReadPin("C", 13);
            int green = ReadPin("C", 14);
            int bl = ReadPwmDutyPct(0x40013400UL, 0x34UL, "C", 6);
            int kbl = ReadPwmDutyPct(0x40000000UL, 0x38UL, "B", 3);
            return string.Format("RED={0} GREEN={1} BL={2} KEYBL={3}", red, green, bl, kbl);
        }

        private int ReadPwmDutyPct(ulong timerBase, ulong ccOffset, string gpioPort, int gpioPin)
        {
            uint ctrl1 = machine.SystemBus.ReadDoubleWord(timerBase);
            uint pr = machine.SystemBus.ReadDoubleWord(timerBase + 0x2C) & 0xFFFF;
            uint cc = machine.SystemBus.ReadDoubleWord(timerBase + ccOffset) & 0xFFFF;
            // The pin follows the timer when the channel is an enabled output (CCTRL), and on TMR1/TMR8 when the main
            // output is on as well (BRK OEN); CMx OCTRL says how: PWM A 6, PWM B 7, forced low 4, forced high 5.
            int ch = (int)(ccOffset - 0x34) / 4;
            uint cce = machine.SystemBus.ReadDoubleWord(timerBase + 0x20) >> (4 * ch);
            uint cm = machine.SystemBus.ReadDoubleWord(timerBase + (ch < 2 ? 0x18UL : 0x1CUL)) >> (8 * (ch & 1));
            bool main = timerBase != 0x40013400UL || (machine.SystemBus.ReadDoubleWord(timerBase + 0x44) & 0x8000) != 0;
            if((ctrl1 & 1) != 0 && pr > 0 && (cce & 1) != 0 && (cm & 3) == 0)
            {
                if(!main) { return 0; }
                double on = Math.Min(1.0, cc / (pr + 1.0));
                switch((cm >> 4) & 7)
                {
                case 6: break;
                case 7: on = 1.0 - on; break;
                case 5: on = 1.0; break;
                default: on = 0.0; break;
                }
                if((cce & 2) != 0) { on = 1.0 - on; }                      // CxP: active low
                return (int)Math.Round(100.0 * on);
            }
            return ReadPin(gpioPort, gpioPin) > 0 ? 100 : 0;
        }

        // Half-cycle Gray-code quadrature matching the RT-950 Pro EC11 encoder (PB4=A, PB5=B, 2 transitions/detent).
        public void Knob(int steps)
        {
            if(steps == 0) { return; }
            bool cw = steps > 0;
            int count = Math.Abs(steps);
            for(int i = 0; i < count; i++)
            {
                if(cw)
                {
                    knobA = !knobA;
                    knobQueue.Enqueue(new KnobStep { A = knobA, B = knobB, HoldMs = 6 });
                    knobB = !knobB;
                    knobQueue.Enqueue(new KnobStep { A = knobA, B = knobB, HoldMs = 12 });
                }
                else
                {
                    knobB = !knobB;
                    knobQueue.Enqueue(new KnobStep { A = knobA, B = knobB, HoldMs = 6 });
                    knobA = !knobA;
                    knobQueue.Enqueue(new KnobStep { A = knobA, B = knobB, HoldMs = 12 });
                }
            }
        }

        public void KnobClear()
        {
            knobQueue.Clear();
            knobWaitMs = 0;
            knobA = level.ContainsKey("B4") ? level["B4"] : true;
            knobB = level.ContainsKey("B5") ? level["B5"] : true;
        }

        private int ReadPin(string portLetter, int pin)
        {
            IPeripheral p;
            if(!machine.TryGetByName("sysbus.gpioPort" + portLetter, out p)) { return -1; }
            var dwp = p as IDoubleWordPeripheral;
            if(dwp == null) { return -1; }
            return (int)((dwp.ReadDoubleWord(0x08) >> pin) & 1);
        }

        private void Tick()
        {
            now++;
            foreach(var p in until.Where(kv => kv.Value <= now).Select(kv => kv.Key).ToList())
            {
                until.Remove(p);
                bool rest;
                level[p] = idle.TryGetValue(p, out rest) ? rest : true;
            }
            if(knobWaitMs > 0) { knobWaitMs--; }
            if(knobWaitMs == 0 && knobQueue.Count > 0)
            {
                var st = knobQueue.Dequeue();
                level["B4"] = st.A;
                level["B5"] = st.B;
                knobWaitMs = st.HoldMs;
            }
            DriveAll();
            if(PowerEnforce && !PoweredOff)
            {
                if(ReadPin("E", 0) == 1 && ReadPin("A", 11) == 0)
                {
                    if(++powerDropMs >= 20)
                    {
                        PoweredOff = true;
                        this.Log(LogLevel.Warning, "RT-950 power lost (SW PE0=1 and PWR_HOLD PA11=0); halting CPU");
                        IPeripheral cp;
                        if(machine.TryGetByName("sysbus.cpu", out cp))
                        {
                            var cpu = cp as ICPU;
                            if(cpu != null) { cpu.IsHalted = true; }
                        }
                    }
                }
                else
                {
                    powerDropMs = 0;
                }
            }
        }

        private void DriveAll()
        {
            foreach(var kv in level) { Drive(kv.Key, kv.Value); }
        }

        // "pe3", "E3", "PE3" -> "E3"
        private static string Name(string pin)
        {
            var s = pin.Trim().ToUpperInvariant();
            if(s.Length > 2 && s[0] == 'P' && char.IsLetter(s[1])) { s = s.Substring(1); }
            if(s.Length < 2 || s[0] < 'A' || s[0] > 'G') { throw new Antmicro.Renode.Exceptions.RecoverableException("pin like E3 or PA12: " + pin); }
            int.Parse(s.Substring(1));
            return s;
        }

        private void Drive(string pin, bool high)
        {
            IGPIOReceiver port;
            var portName = "gpioPort" + pin[0];
            if(!ports.TryGetValue(portName, out port))
            {
                // Not cached until found: at construction the GPIO ports may not be registered yet.
                IPeripheral p;
                port = machine.TryGetByName("sysbus." + portName, out p) ? p as IGPIOReceiver : null;
                if(port != null) { ports[portName] = port; }
            }
            port?.OnGPIO(int.Parse(pin.Substring(1)), high);
        }

        private readonly IMachine machine;
        private readonly Dictionary<string, bool> idle = new Dictionary<string, bool>();
        private readonly Dictionary<string, bool> level = new Dictionary<string, bool>();
        private readonly Dictionary<string, long> until = new Dictionary<string, long>();
        private readonly Dictionary<string, IGPIOReceiver> ports = new Dictionary<string, IGPIOReceiver>();
        private struct KnobStep { public bool A; public bool B; public int HoldMs; }
        private readonly Queue<KnobStep> knobQueue = new Queue<KnobStep>();
        private int knobWaitMs;
        private bool knobA = true, knobB = true;
        private int powerDropMs;
        private long now;
    }

    /// Files on the PC. A wrong path must be an error message in the monitor, not the end of the emulator.
    public static class HostFile
    {
        public static System.IO.FileStream Open(string path) { return Try(path, () => System.IO.File.OpenRead(path)); }
        public static System.IO.FileStream Create(string path) { return Try(path, () => System.IO.File.Create(path)); }

        private static System.IO.FileStream Try(string path, System.Func<System.IO.FileStream> open)
        {
            try { return open(); }
            catch(System.Exception e) { throw new Antmicro.Renode.Exceptions.RecoverableException("can't open " + path + ": " + e.Message); }
        }
    }
}
