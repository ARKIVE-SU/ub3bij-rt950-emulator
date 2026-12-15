// SPDX-License-Identifier: 0BSD
// Cortex-M DWT unit (0xE0001000). Our own model.
// CYCCNT (offset 0x04) moves forward by Step on every read. Firmwares time short delays by polling CYCCNT
// (bit-banged buses, display timing); Renode's CPU does not count cycles there, so without this the delays would
// never end. Jumping ahead on each read ends them after a few polls. (Credit for the idea: theint3rn's D890UV-EMU.)
// Other offsets (CTRL, LAR, ...) are plain storage. Monitor: dwt Step 4096 / dwt Reads
using System.Collections.Generic;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Dwt : IDoubleWordPeripheral
    {
        public Dwt(IMachine machine) { Reset(); }

        public long Size => 0x1000;
        public uint Step { get; set; } = 4096;
        public long Reads { get; private set; }

        public void Reset() { cyc = 0; regs.Clear(); Reads = 0; }

        public uint ReadDoubleWord(long offset)
        {
            if(offset == 0x04) { Reads++; cyc += Step; return cyc; }
            uint v; regs.TryGetValue(offset, out v); return v;
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if(offset == 0x04) { cyc = value; } else { regs[offset] = value; }
        }

        private uint cyc;
        private readonly Dictionary<long, uint> regs = new Dictionary<long, uint>();
    }
}
