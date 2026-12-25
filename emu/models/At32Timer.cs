// SPDX-License-Identifier: 0BSD
// AT32F403A general-purpose timer (TMR2..5 layout, RM_AT32F403A_407 ch. 14; same as STM32F1 TIMx). Our own model.
// Why: Renode's STM32_Timer (1.17.1) loses a counter value written while the timer is stopped (it reads 0 after
// the enable), sets the overflow flag on a software update event even with OVFS (URS) set, and ignores the
// software compare events (CxG). Ferrite's time driver (hal/time_driver.rs freeze/thaw around a clock switch)
// relies on all three; with Renode's model its clock went backwards and Instant::elapsed panicked.
// Counting: a clock entry ticks once per prescaled count (120 MHz / (DIV+1)); counts up to PR, then wraps to 0
// and sets OVFIF; a compare match (CVAL == CxDT) sets CxIF. IRQ = any flag in ISTS that is enabled in IDEN.
// Faster than 100 kHz the entry ticks in steps (no firmware here needs that resolution).
// Plus mode (CTRL1 PMEN, TMR2 and TMR5): the counter, period and compare values are 32 bits wide; BARA keeps time so.
// Lazy mode: counting with no interrupt enabled (a PWM timer such as TMR8, the screen light at 31.7 kHz) has no
// clock entry at all; CVAL and the overflow flag are worked out from virtual time when read (compare flags are not). A timer that ticked at
// 31.7 kHz cost a third of the emulator's time. DMA requests: on overflow, by OVFDEN,
// or through the DAC (DacDma: TMR6's TRGO with CTRL2 MMS = update paces DAC1, which asks DMA2 channel 3 for data).
using System;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Time;

namespace Antmicro.Renode.Peripherals.Timers
{
    [AllowedTranslations(AllowedTranslation.WordToDoubleWord | AllowedTranslation.ByteToDoubleWord)]   // stock V0.27 uses STRH
    public class At32Timer : IDoubleWordPeripheral
    {
        public At32Timer(IMachine machine, long frequency = 120000000, bool wide = false)
        {
            this.wide = wide;
            this.machine = machine;
            this.frequency = frequency;
            IRQ = new GPIO();
            UpdateInterrupt = new GPIO();
            Reset();
        }

        public GPIO IRQ { get; private set; }
        public GPIO UpdateInterrupt { get; private set; }
        public long Size => 0x400;
        public ulong Overflows { get; private set; }

        public void Reset()
        {
            ctrl1 = ctrl2 = smc = iden = ists = cm1 = cm2 = cce = rpr = brk = dmactrl = 0;
            cnt = 0; div = divActive = 0; pr = prActive = 0xFFFF;
            fracTicks = 0;
            running = false;
            scheduledDelta = 0;
            Array.Clear(cdt, 0, 4);
            Program();
            Update();
        }

        /// <summary>The block has its clock (At32Crm.cs). Without one it takes no writes and reads 0.</summary>
        public bool Clocked
        {
            get { return clocked; }
            set { if(value == clocked) { return; } Fold(); clocked = value; Program(); }
        }
        /// <summary>Writes lost because the clock was off.</summary>
        public int LostWrites { get; private set; }
        private bool clocked = true;

        public uint ReadDoubleWord(long offset)
        {
            if(!clocked) { return 0; }
            switch(offset)
            {
            case 0x00: return ctrl1;
            case 0x04: return ctrl2;
            case 0x08: return smc;
            case 0x0C: return iden;
            case 0x10: if(lazy) { Fold(); } return ists;
            case 0x18: return cm1;
            case 0x1C: return cm2;
            case 0x20: return cce;
            case 0x24: return Count();
            case 0x28: return div;
            case 0x2C: return pr;
            case 0x30: return rpr;
            case 0x34: case 0x38: case 0x3C: case 0x40: return cdt[(offset - 0x34) / 4];
            case 0x44: return brk;
            case 0x48: return dmactrl;
            default: return 0;
            }
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if(!clocked) { LostWrites++; return; }
            // Fold moves cnt, so it must be followed by Program (which re-arms the event), or there must be no event (lazy).
            if(lazy || Counting(offset)) { Fold(); }
            switch(offset)
            {
            case 0x00:
                ctrl1 = value & (wide ? 0x7FFu : 0x3FFu);                      // PMEN (bit 10): TMR2 and TMR5 only
                Program();
                break;
            case 0x04: ctrl2 = value; Program(); break;
            case 0x08: smc = value; break;
            case 0x0C: iden = value & 0x5F5F; Program(); Update(); break;
            case 0x10: ists &= value; Update(); break;                         // write 0 to clear
            case 0x14:                                                         // SWEVT
                if((value & 1) != 0)                                           // OVFSWTR: reinit counter, load DIV/PR
                {
                    cnt = 0; divActive = div; prActive = pr;
                    if((ctrl1 & (1u << 2)) == 0) { ists |= 1; }                // OVFS set: no flag, no interrupt
                }
                Program();
                ists |= value & 0x1E;                                          // C1SWTR..C4SWTR
                Update();
                break;
            case 0x18: cm1 = value; break;
            case 0x1C: cm2 = value; break;
            case 0x20: cce = value; break;
            case 0x24: cnt = value & Mask; fracTicks = 0; Program(); break;
            case 0x28: div = value & 0xFFFF; if((ctrl1 & 1) == 0) { divActive = div; } Program(); break;
            case 0x2C:
                pr = value & Mask;
                if((ctrl1 & (1u << 7)) == 0) { prActive = pr; }                // PRBEN clear: no buffering
                Program();
                break;
            case 0x30: rpr = value; break;
            case 0x34: case 0x38: case 0x3C: case 0x40: cdt[(offset - 0x34) / 4] = value & Mask; Program(); break;
            case 0x44: brk = value; break;
            case 0x48: dmactrl = value; break;
            }
        }

        private static bool Counting(long o) { return o == 0x00 || o == 0x04 || o == 0x0C || o == 0x14 || (o >= 0x24 && o <= 0x2C) || (o >= 0x34 && o <= 0x40); }

        // Set by the DAC model while DAC1 runs from TMR6's trigger with DMA on.
        public bool DacDma
        {
            get { return dacDma; }
            set { if(value == dacDma) { return; } Fold(); dacDma = value; Program(); }
        }
        private bool dacDma;
        private bool DmaOnOverflow() { return UpdateInterrupt.IsConnected && ((iden & (1u << 8)) != 0 || (dacDma && (ctrl2 & 0x70) == 0x20)); }

        // Event-driven firing: called exactly at the next enabled overflow or compare match.
        private void OnEvent()
        {
            if(!running) { return; }
            ulong delta = scheduledDelta > 0 ? scheduledDelta : 1UL;
            ulong sum = cnt + delta;
            ulong mod = (ulong)prActive + 1UL;
            if(sum >= mod)
            {
                Overflows += sum / mod;
                cnt = (uint)(sum % mod);
                divActive = div;
                prActive = pr;
                ists |= 1;
                if(DmaOnOverflow())
                {
                    UpdateInterrupt.Set(true);
                    UpdateInterrupt.Set(false);
                }
            }
            else
            {
                cnt = (uint)sum;
            }
            for(int c = 0; c < 4; c++)
            {
                if(cnt == cdt[c]) { ists |= 2u << c; }
            }
            fracTicks = 0;
            baseTime = Now();
            Update();
            Program();
        }

        // (Re)arm a single ClockEntry for the nearest enabled overflow or compare event.
        private void Program()
        {
            machine.ClockSource.TryRemoveClockEntry(OnEvent);
            scheduledDelta = 0;
            running = clocked && (ctrl1 & 1) != 0;
            baseTime = Now();
            bool dmaOvf = DmaOnOverflow();
            uint irqMask = iden & 0x5F;
            lazy = running && irqMask == 0 && !dmaOvf;
            if(!running || (irqMask == 0 && !dmaOvf)) { return; }

            ulong nextDelta = ulong.MaxValue;
            if((irqMask & 1) != 0 || dmaOvf)
            {
                ulong dOvf = (cnt <= prActive) ? ((ulong)(prActive - cnt) + 1UL) : 1UL;
                if(dOvf < nextDelta) { nextDelta = dOvf; }
            }
            for(int c = 0; c < 4; c++)
            {
                if((irqMask & (2u << c)) != 0 && cdt[c] <= prActive)
                {
                    ulong dc = (cdt[c] > cnt) ? (ulong)(cdt[c] - cnt) : ((ulong)(prActive - cnt) + 1UL + cdt[c]);
                    if(dc == 0) { dc = (ulong)prActive + 1UL; }
                    if(dc < nextDelta) { nextDelta = dc; }
                }
            }
            if(nextDelta == ulong.MaxValue || nextDelta == 0) { return; }
            scheduledDelta = nextDelta;
            ulong full = nextDelta * ((ulong)divActive + 1UL), done = (ulong)(fracTicks * (divActive + 1.0));   // part of a count already elapsed
            ulong clkPeriod = full > done ? full - done : 1UL;
            machine.ClockSource.AddClockEntry(new ClockEntry(clkPeriod, (ulong)frequency, OnEvent, this, "at32_tmr", true));
        }

        public bool Lazy => lazy;
        // Timer clock (set by At32Crm when the firmware changes SCLK or the APB dividers).
        public long Frequency
        {
            get { return frequency; }
            set { if(value == frequency || value <= 0) { return; } Fold(); frequency = value; Program(); }
        }
        private double Now() { return machine.ElapsedVirtualTime.TimeElapsed.TotalSeconds; }
        private uint Count()
        {
            if(!running) { return cnt; }
            double elapsed = (Now() - baseTime) * frequency / ((double)divActive + 1.0) + fracTicks;
            ulong whole = elapsed > 0 ? (ulong)Math.Floor(elapsed) : 0UL;
            return (uint)((cnt + whole) % ((ulong)prActive + 1UL));
        }
        // Bring elapsed virtual-time counts into cnt before a register changes.
        private void Fold()
        {
            if(!running) { return; }
            double now = Now();
            double elapsed = (now - baseTime) * frequency / ((double)divActive + 1.0) + fracTicks;
            ulong whole = elapsed > 0 ? (ulong)Math.Floor(elapsed) : 0UL;
            fracTicks = elapsed > 0 ? Math.Max(0.0, elapsed - whole) : 0.0;
            baseTime = now;
            if(whole == 0) { return; }
            ulong mod = (ulong)prActive + 1UL;
            ulong sum = cnt + whole;
            if(sum >= mod)
            {
                Overflows += sum / mod;
                ists |= 1;
                cnt = (uint)(sum % mod);
            }
            else
            {
                cnt = (uint)sum;
            }
        }

        /// <summary>Plus mode: CVAL, PR and CxDT are 32 bits wide (SVD, TMR2/TMR5 CTRL1 PMEN).</summary>
        private uint Mask => (ctrl1 & (1u << 10)) != 0 ? 0xFFFFFFFFu : 0xFFFFu;
        private readonly bool wide;
        private void Update() { IRQ.Set((ists & iden & 0x5F) != 0); }

        private readonly IMachine machine;
        private long frequency;
        private uint ctrl1, ctrl2, smc, iden, ists, cm1, cm2, cce, rpr, brk, dmactrl;
        private uint cnt, div, divActive, pr, prActive;
        private readonly uint[] cdt = new uint[4];
        private bool lazy, running;
        private double baseTime, fracTicks;
        private ulong scheduledDelta;
    }
}
