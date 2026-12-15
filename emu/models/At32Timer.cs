// SPDX-License-Identifier: 0BSD
// AT32F403A general-purpose timer (TMR2..5 layout, RM_AT32F403A_407 ch. 14; same as STM32F1 TIMx). Our own model.
// Why: Renode's STM32_Timer (1.17.1) loses a counter value written while the timer is stopped (it reads 0 after
// the enable), sets the overflow flag on a software update event even with OVFS (URS) set, and ignores the
// software compare events (CxG). Ferrite's time driver (hal/time_driver.rs freeze/thaw around a clock switch)
// relies on all three; with Renode's model its clock went backwards and Instant::elapsed panicked.
// Counting: a clock entry ticks once per prescaled count (120 MHz / (DIV+1)); counts up to PR, then wraps to 0
// and sets OVFIF; a compare match (CVAL == CxDT) sets CxIF. IRQ = any flag in ISTS that is enabled in IDEN.
// Faster than 100 kHz the entry ticks in steps (no firmware here needs that resolution).
// Lazy mode: counting with no interrupt enabled (a PWM timer such as TMR8, the screen light at 31.7 kHz) has no
// clock entry at all; CVAL is worked out from virtual time when read, and no flags are set. A timer that ticked at
// 31.7 kHz cost a third of the emulator's time. DMA requests (OVFDEN) are not modelled.
using System;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Time;

namespace Antmicro.Renode.Peripherals.Timers
{
    public class At32Timer : IDoubleWordPeripheral
    {
        public At32Timer(IMachine machine, long frequency = 120000000)
        {
            this.machine = machine;
            this.frequency = frequency;
            IRQ = new GPIO();
            Reset();
        }

        public GPIO IRQ { get; private set; }
        public long Size => 0x400;
        public ulong Overflows { get; private set; }

        public void Reset()
        {
            ctrl1 = ctrl2 = smc = iden = ists = cm1 = cm2 = cce = rpr = brk = dmactrl = 0;
            cnt = 0; div = divActive = 0; pr = prActive = 0xFFFF;
            Array.Clear(cdt, 0, 4);
            Program();
            Update();
        }

        public uint ReadDoubleWord(long offset)
        {
            switch(offset)
            {
            case 0x00: return ctrl1;
            case 0x04: return ctrl2;
            case 0x08: return smc;
            case 0x0C: return iden;
            case 0x10: return ists;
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
            Fold();
            switch(offset)
            {
            case 0x00:
                ctrl1 = value & 0x3FF;
                Program();
                break;
            case 0x04: ctrl2 = value; break;
            case 0x08: smc = value; break;
            case 0x0C: iden = value & 0x5F5F; Program(); Update(); break;
            case 0x10: ists &= value; Update(); break;                         // write 0 to clear
            case 0x14:                                                         // SWEVT
                if((value & 1) != 0)                                           // OVFSWTR: reinit counter, load DIV/PR
                {
                    cnt = 0; divActive = div; prActive = pr;
                    if((ctrl1 & (1u << 2)) == 0) { ists |= 1; }                // OVFS set: no flag, no interrupt
                    Program();
                }
                ists |= value & 0x1E;                                          // C1SWTR..C4SWTR
                Update();
                break;
            case 0x18: cm1 = value; break;
            case 0x1C: cm2 = value; break;
            case 0x20: cce = value; break;
            case 0x24: cnt = value & 0xFFFF; break;
            case 0x28: div = value & 0xFFFF; break;
            case 0x2C:
                pr = value & 0xFFFF;
                if((ctrl1 & (1u << 7)) == 0) { prActive = pr; }                // PRBEN clear: no buffering
                break;
            case 0x30: rpr = value; break;
            case 0x34: case 0x38: case 0x3C: case 0x40: cdt[(offset - 0x34) / 4] = value & 0xFFFF; break;
            case 0x44: brk = value; break;
            case 0x48: dmactrl = value; break;
            }
        }

        private void Tick()
        {
            for(uint n = 0; n < step; n++)
            {
                if(cnt >= prActive)
                {
                    cnt = 0;
                    divActive = div; prActive = pr;
                    ists |= 1; Overflows++;
                    if(stepPeriod != PeriodFor(divActive)) { Program(); }
                }
                else
                {
                    cnt++;
                }
                for(int c = 0; c < 4; c++)
                {
                    if(cnt == cdt[c]) { ists |= 2u << c; }
                }
            }
            Update();
        }

        private ulong PeriodFor(uint d) { return (ulong)d + 1; }

        // (Re)arm the clock entry for the current prescaler and enable bit.
        private void Program()
        {
            var period = PeriodFor(divActive);
            step = 1;
            while(period * (ulong)step < (ulong)(frequency / 100000)) { step++; }
            stepPeriod = period;
            var enabled = (ctrl1 & 1) != 0;
            var ticking = enabled && (iden & 0x5F) != 0;
            lazy = enabled && !ticking;
            lazyBase = Now();
            if(ticking == entryOn && period * (ulong)step == entryPeriod && entryAdded) { return; }
            machine.ClockSource.TryRemoveClockEntry(Tick);
            machine.ClockSource.AddClockEntry(new ClockEntry(period * (ulong)step, (ulong)frequency, Tick, this, "at32_tmr", ticking));
            entryOn = ticking; entryPeriod = period * (ulong)step; entryAdded = true;
        }

        public bool Lazy => lazy;
        // Timer clock (set by At32Crm when the firmware changes SCLK or the APB dividers).
        public long Frequency
        {
            get { return frequency; }
            set { if(value == frequency || value <= 0) { return; } Fold(); frequency = value; entryAdded = false; if((ctrl1 & 1) != 0) { Program(); } }
        }
        private double Now() { return machine.ElapsedVirtualTime.TimeElapsed.TotalSeconds; }
        private uint Count()
        {
            if(!lazy) { return cnt; }
            var ticks = (ulong)((Now() - lazyBase) * frequency / ((double)divActive + 1));
            return (uint)((cnt + ticks) % ((ulong)prActive + 1));
        }
        // Bring a lazy counter's value into cnt before a register changes.
        private void Fold()
        {
            if(!lazy) { return; }
            cnt = Count();
            lazyBase = Now();
        }

        private void Update() { IRQ.Set((ists & iden & 0x5F) != 0); }

        private readonly IMachine machine;
        private long frequency;
        private uint ctrl1, ctrl2, smc, iden, ists, cm1, cm2, cce, rpr, brk, dmactrl;
        private uint cnt, div, divActive, pr, prActive;
        private readonly uint[] cdt = new uint[4];
        private uint step = 1;
        private ulong stepPeriod;
        private bool lazy, entryOn, entryAdded;
        private double lazyBase;
        private ulong entryPeriod;
    }
}
