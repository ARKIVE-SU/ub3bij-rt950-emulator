// SPDX-License-Identifier: 0BSD
// RT-950 Pro key matrix. Our own model; key table from FerriteFW/ferrite crates/ferrite-core/src/keys.rs
// (stock V0.27 code table 0x0802F706).
// Rows: PC0..PC3 driven low one at a time (GPIO inputs 0..3). Columns: PD7, PD6, PD5, PD4 with pull-ups
// (GPIO outputs Col0..Col3, low = pressed). A "ground row" key pulls its column low with no row driven.
// Direct keys (PE5, PA12) and PTTs (PE3, PE2, PE6) are plain pins: use `board Press "E3" 300`.
//
// Monitor API:
//   keypad Press "MENU" 150     press for 150 ms of virtual time
//   keypad Hold "5" true|false
//   keypad Keys                 list key names
using System;
using System.Collections.Generic;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Time;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Rt950Keypad : IDoubleWordPeripheral, IGPIOReceiver
    {
        public Rt950Keypad(IMachine machine)
        {
            this.machine = machine;
            Col0 = new GPIO(); Col1 = new GPIO(); Col2 = new GPIO(); Col3 = new GPIO();
            cols = new[] { Col0, Col1, Col2, Col3 };
            // name -> (row, col); row -1 = ground row
            var ground = new[] { 10, 14, 18, 13 };
            var rows = new[,] { { 6, 3, 9, 2 }, { 12, 16, 20, 21 }, { 11, 15, 19, 17 }, { 7, 8, 4, 5 } };
            var names = new Dictionary<int, string>
            {
                {6, "MENU"}, {7, "UP"}, {8, "DOWN"}, {4, "LEFT"}, {5, "RIGHT"}, {3, "SLOT"}, {9, "EXIT"},
                {2, "VM"}, {13, "STAR"}, {21, "HASH"}, {17, "0"}, {10, "1"}, {11, "2"}, {12, "3"}, {14, "4"},
                {15, "5"}, {16, "6"}, {18, "7"}, {19, "8"}, {20, "9"},
            };
            for(int c = 0; c < 4; c++) { pos[names[ground[c]]] = Tuple.Create(-1, c); }
            for(int r = 0; r < 4; r++) { for(int c = 0; c < 4; c++) { pos[names[rows[r, c]]] = Tuple.Create(r, c); } }
            Reset();
        }

        public GPIO Col0 { get; private set; }
        public GPIO Col1 { get; private set; }
        public GPIO Col2 { get; private set; }
        public GPIO Col3 { get; private set; }
        public long Size => 0x10;

        public void Reset()
        {
            // rowLow stays: the ports tell about changes only, and these are their lines
            releaseAt.Clear();
            UpdateClock();
            Update();
        }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public void OnGPIO(int number, bool value)
        {
            if(number >= 0 && number < 4) { rowLow[number] = !value; Update(); }
        }

        public void Hold(string name, bool pressed)
        {
            name = name.ToUpper();
            if(!pos.ContainsKey(name)) { throw new Antmicro.Renode.Exceptions.RecoverableException("unknown key " + name + "; known: " + Keys()); }
            if(pressed) { held.Add(name); } else { held.Remove(name); releaseAt.Remove(name); UpdateClock(); }
            Update();
        }

        public void Press(string name, int milliseconds)
        {
            Hold(name, true);
            releaseAt[name.ToUpper()] = NowMs() + milliseconds;
            UpdateClock();
        }

        public string Keys() { return string.Join(" ", pos.Keys); }

        private double NowMs() { return machine.ElapsedVirtualTime.TimeElapsed.TotalMilliseconds; }

        private void UpdateClock()
        {
            bool need = releaseAt.Count > 0;
            if(need == tickEnabled) { return; }
            tickEnabled = need;
            if(need) { machine.ClockSource.AddClockEntry(new ClockEntry(1, 1000, Tick, this, "rt950_keypad")); }
            else { machine.ClockSource.TryRemoveClockEntry(Tick); }
        }

        private void Tick()
        {
            double now = NowMs();
            var done = new List<string>();
            foreach(var kv in releaseAt) { if(kv.Value <= now) { done.Add(kv.Key); } }
            foreach(var k in done) { releaseAt.Remove(k); held.Remove(k); }
            UpdateClock();
            Update();
        }

        private void Update()
        {
            var low = new bool[4];
            foreach(var k in held)
            {
                var p = pos[k];
                if(p.Item1 < 0 || rowLow[p.Item1]) { low[p.Item2] = true; }
            }
            for(int c = 0; c < 4; c++) { cols[c].Set(!low[c]); }
        }

        private readonly IMachine machine;
        private readonly GPIO[] cols;
        private readonly bool[] rowLow = new bool[4];
        private readonly HashSet<string> held = new HashSet<string>();
        private readonly Dictionary<string, double> releaseAt = new Dictionary<string, double>();
        private readonly Dictionary<string, Tuple<int, int>> pos = new Dictionary<string, Tuple<int, int>>();
        private bool tickEnabled;
    }
}
