// SPDX-License-Identifier: 0BSD
// Idle detector: lets firmwares that never sleep (stock's main loop, FreeRTOS's idle task) run faster. Our own model.
// Watch <address> takes the BL at the top of such a loop and leads it through a stub (idleStub region) that first reads
// this model. When a whole turn of the loop left the SRAM and the CPU's registers exactly as they were, every further
// turn would do the same, so the read answers 1 and the stub waits (WFI) for the next interrupt.
// The one difference: an input the loop reads by itself is seen at the next interrupt (SysTick: 1 ms) at the latest.
// (A CPU hook instead of the stub would leave the BL alone, but each hit makes Renode translate the code again.)
// Monitor: idle Watch 0x08019796 / idle Enabled false / idle Status
using System;
using System.Linq;
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.CPU;
using Antmicro.Renode.Peripherals.Memory;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Rt950Idle : IDoubleWordPeripheral
    {
        public Rt950Idle(IMachine machine, MappedMemory sram)
        {
            this.machine = machine;
            this.sram = sram;
            before = new byte[sram.Size];
            now = new byte[sram.Size];
        }

        public long Size => 0x10;
        public bool Enabled { get; set; } = true;

        public void Watch(ulong address)
        {
            cpu = machine.SystemBus.GetCPUs().OfType<CortexM>().First();
            var bus = machine.SystemBus;
            uint hi = bus.ReadWord(address), lo = bus.ReadWord(address + 2);
            if((hi & 0xF800) != 0xF000 || (lo & 0xD000) != 0xD000)
            {
                this.Log(LogLevel.Warning, "no BL at 0x{0:X8}: not watched", address);
                return;
            }
            // BL (T1): S:I1:I2:imm10:imm11:0, I = NOT(J EOR S)
            uint sign = (hi >> 10) & 1, i1 = 1 ^ ((lo >> 13) & 1) ^ sign, i2 = 1 ^ ((lo >> 11) & 1) ^ sign;
            var offset = (int)((sign << 24 | i1 << 23 | i2 << 22 | (hi & 0x3FF) << 12 | (lo & 0x7FF) << 1) << 7) >> 7;
            var target = (uint)((long)address + 4 + offset);
            var stub = StubBase + 32 * stubs++;
            var code = new ushort[] { 0xB403,      // push {r0, r1}
                                      0x4804,      // ldr r0, [pc, #16]   this model
                                      0x6801,      // ldr r1, [r0]
                                      0xB101,      // cbz r1, +0
                                      0xBF30,      // wfi
                                      0xBC03,      // pop {r0, r1}
                                      0xF8DF, 0xF008,   // ldr.w pc, [pc, #8]   the BL's own target; LR is still the loop's
                                      0xBF00, 0xBF00 };
            for(var i = 0; i < code.Length; i++) { bus.WriteWord(stub + 2 * (ulong)i, code[i]); }
            bus.WriteDoubleWord(stub + 20, ModelAddress);
            bus.WriteDoubleWord(stub + 24, target | 1);
            var to = (uint)((long)stub - (long)address - 4);
            sign = (to >> 24) & 1;
            hi = 0xF000 | sign << 10 | (to >> 12) & 0x3FF;
            lo = 0xD000 | (1 ^ ((to >> 23) & 1) ^ sign) << 13 | (1 ^ ((to >> 22) & 1) ^ sign) << 11 | (to >> 1) & 0x7FF;
            bus.WriteWord(address, (ushort)hi);
            bus.WriteWord(address + 2, (ushort)lo);
        }

        public string Status()
        {
            return string.Format("{0}: {1} loop turns seen, {2} sleeps, {3} turns that changed something",
                Enabled ? "on" : "off", turns, sleeps, busy);
        }

        public void Reset() { have = false; skip = 0; backoff = 1; }

        public uint ReadDoubleWord(long offset) { return offset == 0 && Turn() ? 1u : 0u; }
        public void WriteDoubleWord(long offset, uint value) { }

        private bool Turn()
        {
            turns++;
            if(!Enabled) { return false; }
            // without a running SysTick interrupt nothing may come to end the sleep
            if((machine.SystemBus.ReadDoubleWord(0xE000E010) & 3) != 3) { return false; }
            if(skip > 0) { skip--; return false; }
            for(var i = 0; i < regsNow.Length; i++) { regsNow[i] = cpu.GetRegister(i < 13 ? i : 13).RawValue; }
            sram.ReadBytes(0, now.Length, now, 0);
            if(have && regsNow.AsSpan().SequenceEqual(regsBefore) && now.AsSpan().SequenceEqual(before))
            {
                sleeps++;
                have = false;
                backoff = 1;
                return true;
            }
            if(have)
            {
                // busy: look again, but less and less often, so that the looking itself costs little
                busy++;
                have = false;
                skip = backoff;
                backoff = Math.Min(backoff * 2, 64);
                return false;
            }
            var t = before; before = now; now = t;
            var r = regsBefore; regsBefore = regsNow; regsNow = r;
            have = true;
            return false;
        }

        private const ulong StubBase = 0x08F00000;        // in reach of a BL from the flash
        private const uint ModelAddress = 0x5FFF0F00;
        private readonly IMachine machine;
        private readonly MappedMemory sram;
        private CortexM cpu;
        private byte[] before, now;
        private ulong[] regsBefore = new ulong[14], regsNow = new ulong[14];
        private bool have;
        private int skip, backoff = 1;
        private uint stubs;
        private long turns, sleeps, busy;
    }
}
