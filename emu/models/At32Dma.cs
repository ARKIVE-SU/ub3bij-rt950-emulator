// SPDX-License-Identifier: 0BSD
// AT32F403A DMA1/DMA2 (STM32F1 layout, RM_AT32F403A_407 ch. 9, fixed request mapping). Our own model.
// Why: Renode's STM32G0DMA took the peripheral requests (ADC1 -> channel 1, TMR6 -> DMA2 channel 3) but moved no
// data in this layout, so audio capture/playback never reached the firmware.
// Registers: STS 0x00 (per channel n, bits 4(n-1)+0..3: GL, FDT, HDT, DTERR), CLR 0x04 (write 1 to clear),
// channel n at 0x08 + 20(n-1): CTRL (CHEN b0, FDTIEN b1, HDTIEN b2, DTERRIEN b3, DTD b4 = memory to peripheral,
// LM b5 circular, PINCM b6, MINCM b7, PWIDTH b9:8, MWIDTH b11:10, CHPL b13:12, M2M b14), DTCNT +4, PADDR +8, MADDR +0xC.
// GPIO input n (1-based channel) = a peripheral request: one item per rising edge. Memory-to-memory runs at once.
// Peripheral side accesses are 32-bit at the aligned address (our register models are doubleword-only).
// Outputs 0..channels-1 = each channel's interrupt.
using System;
using System.Collections.Generic;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.DMA
{
    public class At32Dma : IDoubleWordPeripheral, IGPIOReceiver, INumberedGPIOOutput
    {
        public At32Dma(IMachine machine, int numberOfChannels = 7)
        {
            this.machine = machine;
            n = numberOfChannels;
            ch = new Chan[n];
            var c = new Dictionary<int, IGPIO>();
            for(int i = 0; i < n; i++) { ch[i] = new Chan(); c[i] = new GPIO(); }
            Connections = c;
            Reset();
        }

        public IReadOnlyDictionary<int, IGPIO> Connections { get; }
        public long Size => 0x400;
        public long Transfers { get; private set; }

        public void Reset()
        {
            sts = 0;
            foreach(var c in ch) { c.Ctrl = c.Cnt = c.Paddr = c.Maddr = 0; c.Left = 0; c.Pos = 0; }
            for(int i = 0; i < n; i++) { Connections[i].Unset(); }
        }

        /// <summary>The block has its clock (At32Crm.cs). Without one it takes no writes and reads 0.</summary>
        public bool Clocked
        {
            get { return clocked; }
            set { if(value == clocked) { return; } clocked = value;  }
        }
        /// <summary>Writes lost because the clock was off.</summary>
        public int LostWrites { get; private set; }
        private bool clocked = true;

        public uint ReadDoubleWord(long offset)
        {
            if(!clocked) { return 0; }
            if(offset == 0x00) { return sts; }
            int i; long r;
            if(!Reg(offset, out i, out r)) { return 0; }
            var c = ch[i];
            switch(r)
            {
            case 0x0: return c.Ctrl;
            case 0x4: return (c.Ctrl & 1) != 0 ? c.Left : c.Cnt;
            case 0x8: return c.Paddr;
            default: return c.Maddr;
            }
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if(!clocked) { LostWrites++; return; }
            if(offset == 0x04)
            {
                for(int k = 0; k < n; k++) { if((value & (1u << (4 * k))) != 0) { value |= 0xFu << (4 * k); } }   // GL clears all four
                sts &= ~value; Irqs(); return;
            }
            int i; long r;
            if(!Reg(offset, out i, out r)) { return; }
            var c = ch[i];
            switch(r)
            {
            case 0x0:
            {
                var was = (c.Ctrl & 1) != 0;
                c.Ctrl = value & 0x7FFF;
                if(!was && (value & 1) != 0)
                {
                    c.Left = c.Cnt & 0xFFFF; c.Pos = 0;
                    if((value & (1u << 14)) != 0) { while((c.Ctrl & 1) != 0 && c.Left > 0) { Item(i); } }
                }
                Irqs();
                break;
            }
            case 0x4: if((c.Ctrl & 1) == 0) { c.Cnt = value & 0xFFFF; } break;
            case 0x8: if((c.Ctrl & 1) == 0) { c.Paddr = value; } break;
            default: if((c.Ctrl & 1) == 0) { c.Maddr = value; } break;
            }
        }

        public void OnGPIO(int number, bool value)
        {
            int i = number - 1;
            if(!clocked || !value || i < 0 || i >= n) { return; }
            var c = ch[i];
            if((c.Ctrl & 1) == 0 || (c.Ctrl & (1u << 14)) != 0 || c.Left == 0) { return; }
            Item(i);
        }

        public string Status()
        {
            var s = string.Format("sts 0x{0:X8}, transfers {1}", sts, Transfers);
            for(int i = 0; i < n; i++)
            {
                var c = ch[i];
                if(c.Ctrl != 0) { s += string.Format("; ch{0} ctrl 0x{1:X4} cnt {2} left {3} p 0x{4:X8} m 0x{5:X8}", i + 1, c.Ctrl, c.Cnt, c.Left, c.Paddr, c.Maddr); }
            }
            return s;
        }

        private bool Reg(long offset, out int i, out long r)
        {
            i = (int)((offset - 0x08) / 20); r = (offset - 0x08) % 20;
            return offset >= 0x08 && i < n && r <= 0xC;
        }

        // One item: peripheral <-> memory per DTD, widths per PWIDTH/MWIDTH, addresses advanced per PINCM/MINCM.
        private void Item(int i)
        {
            var c = ch[i];
            int pw = 1 << (int)((c.Ctrl >> 8) & 3), mw = 1 << (int)((c.Ctrl >> 10) & 3);
            var pa = c.Paddr + (((c.Ctrl >> 6) & 1) != 0 ? c.Pos * (uint)pw : 0);
            var ma = c.Maddr + (((c.Ctrl >> 7) & 1) != 0 ? c.Pos * (uint)mw : 0);
            bool m2m = (c.Ctrl & (1u << 14)) != 0;
            if((c.Ctrl & (1u << 4)) != 0) { Write(pa, pw, Read(ma, mw, true), !m2m); }   // memory -> peripheral
            else { Write(ma, mw, Read(pa, pw, !m2m), false); }                          // peripheral -> memory
            c.Pos++; c.Left--; Transfers++;
            int sh = 4 * i;
            if(c.Left == c.Cnt / 2) { sts |= (4u | 1u) << sh; }
            if(c.Left == 0)
            {
                sts |= (2u | 1u) << sh;
                if((c.Ctrl & (1u << 5)) != 0) { c.Left = c.Cnt; c.Pos = 0; }
            }
            Irqs();
        }

        private uint Read(uint a, int w, bool periph)
        {
            var bus = machine.SystemBus;
            if(periph) { var v = bus.ReadDoubleWord(a & ~3u); return (v >> (int)(8 * (a & 3))) & Mask(w); }
            switch(w) { case 1: return bus.ReadByte(a); case 2: return bus.ReadWord(a); default: return bus.ReadDoubleWord(a); }
        }

        private void Write(uint a, int w, uint v, bool periph)
        {
            var bus = machine.SystemBus;
            v &= Mask(w);
            if(periph) { bus.WriteDoubleWord(a & ~3u, v); return; }
            switch(w) { case 1: bus.WriteByte(a, (byte)v); break; case 2: bus.WriteWord(a, (ushort)v); break; default: bus.WriteDoubleWord(a, v); break; }
        }

        private static uint Mask(int w) { return w == 4 ? 0xFFFFFFFF : (1u << (8 * w)) - 1; }

        private void Irqs()
        {
            for(int i = 0; i < n; i++)
            {
                var f = (sts >> (4 * i)) & 0xE;
                var en = ch[i].Ctrl & 0xE;
                Connections[i].Set((f & en) != 0);
                if((sts >> (4 * i) & 0xE) != 0) { sts |= 1u << (4 * i); } else { sts &= ~(1u << (4 * i)); }
            }
        }

        private class Chan { public uint Ctrl, Cnt, Paddr, Maddr, Left, Pos; }
        private readonly IMachine machine;
        private readonly int n;
        private readonly Chan[] ch;
        private uint sts;
    }
}
