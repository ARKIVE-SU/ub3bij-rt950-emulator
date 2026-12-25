// SPDX-License-Identifier: 0BSD
// AT32F403A / STM32F1-style GPIO port: Renode's STM32F1GPIOPort (kept for AFIO/EXTI) with three fixes the RT-950
// firmwares need. Our own code, written against the RM AT32F403A GPIO chapter.
//  1. The output data register is kept for every pin. Firmware sets a level with BSRR/BRR *before* making the pin an
//     output (Ferrite does for every CS line); the base port drops those writes ("input pin"), so the pin then came
//     up low. Here the level is applied when the pin becomes an output.
//  2. Input with pull-up/pull-down (CNF = 10): an undriven pin reads the pull level (ODR bit), and released lines
//     are reported to connected models (open-drain buses: bit-banged I2C to the SI4732).
//  3. IDR is computed: push-pull output = ODR; open-drain output = ODR AND the external level; input = external
//     level when a model drives it, else the pull level.
// External models drive pins with OnGPIO(pin, level) as before.
using System;
using System.Collections.Generic;
using System.Linq;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.GPIOPort
{
    /// A model on several pins of one port that takes them all at once: bit n of `levels` = its input n. Inputs that change
    /// together count as changing in the order of the port's pins.
    public interface IPinGroup : IGPIOReceiver
    {
        void OnPins(uint levels);
    }

    [AllowedTranslations(AllowedTranslation.WordToDoubleWord)]
    public class At32GpioPort : STM32F1GPIOPort, IDoubleWordPeripheral
    {
        public At32GpioPort(IMachine machine, List<List<int>> invertedAFPins = null) : base(machine, invertedAFPins)
        {
        }

        public override void Reset()
        {
            base.Reset();
            odr = 0; crl = 0x44444444; crh = 0x44444444;
            Modes();
            if(extDriven == null) { return; }              // called by the base constructor
            // A reset of the MCU doesn't change what the board drives into its pins, and models report changes only.
            for(int i = 0; i < 16; i++) { if(extDriven[i]) { base.OnGPIO(i, extLevel[i]); } }
            if(group != null) { Tell(); }
        }

        public new uint ReadDoubleWord(long offset)
        {
            if(offset == 0x08) { return Idr(); }
            if(offset == 0x0C) { return odr; }
            return base.ReadDoubleWord(offset);
        }

        public new void WriteDoubleWord(long offset, uint value)
        {
            if(lines == null) { FindGroup(); }
            uint mask = 0;
            uint baseVal = value;
            bool skipBase = false;
            switch(offset)
            {
            case 0x00: crl = value; Modes(); mask = 0x00FF; break;
            case 0x04: crh = value; Modes(); mask = 0xFF00; break;
            case 0x0C:
            {
                mask = (uint)(odr ^ (ushort)value);
                odr = (ushort)value;
                if((mask & ~plain) == 0) { Drive(mask); return; }
                uint om = outputs;
                uint keep = 0;
                for(int i = 0; i < 16; i++)
                {
                    if(((om >> i) & 1) == 0 && State[i]) { keep |= 1u << i; }
                }
                baseVal = keep | (value & om);
                break;
            }
            case 0x10:
            {
                mask = (value | (value >> 16)) & 0xFFFF;
                odr = (ushort)((odr | (value & 0xFFFF)) & ~(value >> 16));
                if((mask & ~plain) == 0) { Drive(mask); return; }
                uint om = outputs;
                baseVal = (value & om) | (value & (om << 16));
                skipBase = baseVal == 0;
                break;
            }
            case 0x14:
            {
                mask = value & 0xFFFF;
                odr = (ushort)(odr & ~(value & 0xFFFF));
                if((mask & ~plain) == 0) { Drive(mask); return; }
                baseVal = value & outputs;
                skipBase = baseVal == 0;
                break;
            }
            }
            // The base port logs warnings when BSRR/BRR/ODR touch input pins; mask them out here and let Sync fix them up.
            if(!skipBase) { base.WriteDoubleWord(offset, baseVal); }
            if(mask != 0) { Sync(mask); }
            if(group != null) { Tell(); }
        }

        public override void OnGPIO(int number, bool value)
        {
            if(number < 0 || number >= 16) { return; }
            extDriven[number] = true;
            extLevel[number] = value;
            if(Mode(number) == 0) { base.OnGPIO(number, value); }
        }

        /// Pin modes and levels, for the monitor: gpioPortE Pins
        public string Pins()
        {
            var s = "";
            for(int i = 0; i < 16; i++)
            {
                s += string.Format("{0}{1}:{2}{3} ", i, Mode(i) == 0 ? "i" : "o", Cnf(i), ((Idr() >> i) & 1) != 0 ? "H" : "L");
            }
            return s;
        }

        // Which pins are what, worked out once per change of CRL/CRH: a bit-banged bus writes the port millions of times.
        private void Modes()
        {
            outputs = plain = pushPull = 0;
            for(int i = 0; i < 16; i++)
            {
                if(Mode(i) == 0) { continue; }
                outputs |= 1u << i;
                if(Cnf(i) <= 1) { plain |= 1u << i; }
                if(Cnf(i) == 0) { pushPull |= 1u << i; }
            }
            grouped = wired & plain;
        }

        // The short way for general purpose outputs: the pins take the levels of the ODR.
        private void Drive(uint mask)
        {
            var toGroup = (mask & grouped) != 0;
            for(int i = 0; mask != 0; i++, mask >>= 1)
            {
                if((mask & 1) == 0) { continue; }
                bool o = ((odr >> i) & 1) != 0;
                if(State[i] == o && (((grouped >> i) & 1) != 0 || lines[i].IsSet == o)) { continue; }
                State[i] = o;
                if(((grouped >> i) & 1) == 0) { lines[i].Set(o); }
            }
            if(toGroup) { group.OnPins(low[odr & 0xFF] | high[odr >> 8]); }
        }

        // The display hangs on eleven pins of one port. Told of each one by itself, a byte cost it up to nine calls.
        private void FindGroup()
        {
            lines = Enumerable.Range(0, 16).Select(i => Connections[i]).ToArray();
            for(int i = 0; i < 16; i++)
            {
                // each pin also leads to the AFIO, which picks pins for interrupts; one the display is on is never picked
                var ends = lines[i].Endpoints.Where(e => e.Receiver.GetType().Name != "GPIORedirector").ToArray();
                var one = ends.Length == 1 ? ends[0].Receiver as IPinGroup : null;
                if(one == null || group != null && group != one) { continue; }
                group = one;
                wired |= 1u << i;
                for(int v = 0; v < 256; v++)
                {
                    if(((v >> (i & 7)) & 1) != 0) { (i < 8 ? low : high)[v] |= 1u << ends[0].Number; }
                }
            }
        }

        // The long way round (a change of pin modes and the like): what the group's pins show now.
        private void Tell()
        {
            uint v = 0;
            for(int i = 0; i < 16; i++) { if(((wired >> i) & 1) != 0 && State[i]) { v |= 1u << i; } }
            group.OnPins(low[v & 0xFF] | high[v >> 8]);
        }

        private uint Cfg(int pin) { return ((pin < 8 ? crl : crh) >> ((pin & 7) * 4)) & 0xF; }
        private uint Mode(int pin) { return Cfg(pin) & 3; }
        private uint Cnf(int pin) { return Cfg(pin) >> 2; }

        private uint Idr()
        {
            uint v = odr & pushPull;
            for(int i = 0; i < 16; i++)
            {
                if(((pushPull >> i) & 1) != 0) { continue; }
                bool o = ((odr >> i) & 1) != 0, level;
                if(Mode(i) != 0)
                {
                    var cnf = Cnf(i);
                    if(cnf == 1) { level = o && (!extDriven[i] || extLevel[i]); } // GP open-drain
                    else { level = State[i]; }                                     // alternate function
                }
                else if(extDriven[i]) { level = extLevel[i]; }
                else if(Cnf(i) == 2) { level = o; }                                // pull-up / pull-down
                else { level = State[i]; }
                if(level) { v |= 1u << i; }
            }
            return v;
        }

        // Make outputs follow the kept ODR and tell connected models about released pulled-up inputs.
        private void Sync(uint mask)
        {
            for(int i = 0; i < 16; i++)
            {
                if(((mask >> i) & 1) == 0) { continue; }
                bool o = ((odr >> i) & 1) != 0;
                var mode = Mode(i);
                var cnf = Cnf(i);
                if(mode != 0 && cnf <= 1)
                {
                    if(State[i] != o || Connections[i].IsSet != o) { State[i] = o; Connections[i].Set(o); }
                }
                else if(mode == 0 && cnf == 2 && !extDriven[i])
                {
                    if(State[i] != o || Connections[i].IsSet != o) { State[i] = o; Connections[i].Set(o); }
                }
                else if(mode == 0 && cnf == 2 && extDriven[i])
                {
                    // released by the MCU: the line is whatever the model holds (pull-up when it lets go)
                    bool l = extLevel[i];
                    if(Connections[i].IsSet != l) { State[i] = l; Connections[i].Set(l); }
                }
            }
        }

        private IGPIO[] lines;
        private IPinGroup group;
        private uint wired, grouped;               // the group's pins; those of them that are general purpose outputs now
        private readonly uint[] low = new uint[256], high = new uint[256];     // levels of pins 0-7 and 8-15 -> the group's inputs
        private ushort odr;
        private uint outputs, plain, pushPull;     // pins that are outputs; those of them not lent to a peripheral; those that drive both ways
        private uint crl = 0x44444444, crh = 0x44444444;
        private readonly bool[] extDriven = new bool[16];
        private readonly bool[] extLevel = new bool[16];
    }
}
