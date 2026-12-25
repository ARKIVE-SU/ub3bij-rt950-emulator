// SPDX-License-Identifier: 0BSD
// AT32F403A clock and reset manager (CRM at 0x40021000, RM_AT32F403A_407 ch. 4). Our own model.
// Clocks are ready as soon as they are enabled; SCLKSTS follows SCLKSEL at once.
// The clock tree is worked out from CFG / MISC1 / MISC3 the way the reference manual describes it (and
// ArteryTek's crm_clocks_freq_get does): HICK 8 MHz (48 MHz with HICKDIV + HICK_TO_SCLK), HEXT (HextHz), PLL from
// HICK/2 or HEXT (/2../5 with PLLHEXTDIV + MISC3 HEXTDIV), multiplier PLLMULT_L + 16 x PLLMULT_H + 1 (or L + 2),
// AHB, APB1, APB2 dividers. Every change is passed on, so a firmware that runs the core at 240 MHz (PocketFox)
// gets its SysTick and timers at the right speed:
//   nvic (SysTick)  = AHB clock; cpu PerformanceInMips = SCLK in MHz (Renode's default is a fixed 100)
//   APB1 timers     = timer2-7, timer12-14; APB2 timers = timer1, timer8-11: APB clock, x2 when the APB divider > 1
//   adc1, dac       = TimerClockHz = APB1 timer clock (they pace themselves from a timer), adc1 Timer1ClockHz = APB2's
// Registers: CTRL 0x00 (HICKEN b0 -> STBL b1, HEXTEN b16 -> b17, PLLEN b24 -> b25), CFG 0x04, BPDC 0x20 (LEXTEN b0 -> b1),
// CTRLSTS 0x24 (LICKEN b0 -> b1), MISC1 0x30, MISC3 0x54; others are plain storage.
// Test knob: write 1 to 0x3FC = HEXT never becomes stable.
using System;
using System.Collections.Generic;
using System.Reflection;
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class At32Crm : IDoubleWordPeripheral
    {
        public At32Crm(IMachine machine)
        {
            this.machine = machine;
            Reset();
        }

        public long Size => 0x400;
        /// <summary>CTRLSTS flag that says why the chip is about to restart (At32Wdt.cs sets bit 29).</summary>
        public static uint NextReset;
        public long HextHz { get; set; } = 8000000;
        public double MipsScale
        {
            get { return mipsScale; }
            set { mipsScale = Math.Max(0.05, Math.Min(2.0, value)); applied = -1; Apply(); }
        }
        public long SclkHz { get; private set; }
        public long AhbHz { get; private set; }
        public long Apb1Hz { get; private set; }
        public long Apb2Hz { get; private set; }

        public void Reset()
        {
            regs.Clear();
            regs[0x00] = 0x00000083;
            regs[0x24] = 0x0C000000 | NextReset;
            NextReset = 0;
            applied = -1;
            foreach(var n in off) { Set(n, "Clocked", true); }
            off.Clear();
        }

        // Block enables (AHBEN 0x14, APB2EN 0x18, APB1EN 0x1C) and resets (APB2RST 0x0C, APB1RST 0x10).
        // A block whose enable was never written counts as clocked: on the radio the bootloader, which the emulator
        // skips, may have switched it on. Only a firmware that switches a clock off itself loses the block.
        private static readonly Dictionary<long, string[]> Blocks = new Dictionary<long, string[]>
        {
            { 0x14, new[] { "0 dma1", "1 dma2" } },
            { 0x18, new[] { "9 adc1", "10 adc2", "12 spi1", "13 timer8", "14 usart1", "15 adc3" } },
            { 0x1C, new[] { "0 timer2", "1 timer3", "2 timer4", "3 timer5", "4 timer6", "5 timer7", "14 spi2", "17 usart2", "18 usart3", "19 usart4", "20 usart5", "29 dac" } },
        };

        private void Gate(long offset, uint was, uint now)
        {
            bool reset = offset < 0x14;
            foreach(var b in Blocks[offset == 0x0C ? 0x18 : offset == 0x10 ? 0x1C : offset])
            {
                var p = b.Split(' ');
                uint bit = 1u << int.Parse(p[0]);
                if(((was ^ now) & bit) == 0) { continue; }
                if(reset)
                {
                    IPeripheral block;
                    if((now & bit) != 0 && machine.TryGetByName("sysbus." + p[1], out block)) { block.Reset(); Resets++; }
                }
                else if(p[1][0] != 'u')                                     // Renode's own UART cannot be switched off
                {
                    Set(p[1], "Clocked", (now & bit) != 0);
                    if((now & bit) != 0) { off.Remove(p[1]); } else { off.Add(p[1]); }
                }
            }
        }
        private readonly HashSet<string> off = new HashSet<string>();
        public int Resets { get; private set; }

        /// <summary>Blocks the firmware has switched off, and writes lost because a block had no clock.</summary>
        public string Gated()
        {
            var lost = "";
            foreach(var n in new[] { "dma1", "dma2", "adc1", "adc2", "adc3", "timer2", "timer3", "timer4", "timer5", "timer6", "timer7", "timer8", "dac", "spi1", "spi2" })
            {
                IPeripheral p;
                if(!machine.TryGetByName("sysbus." + n, out p)) { continue; }
                var pi = p.GetType().GetProperty("LostWrites");
                var k = pi == null ? 0 : (int)pi.GetValue(p);
                if(k > 0) { lost += string.Format(" {0}:{1}", n, k); }
            }
            return string.Format("off: {0}; lost writes:{1}; block resets {2}", off.Count == 0 ? "none" : string.Join(" ", off), lost == "" ? " none" : lost, Resets);
        }

        public uint ReadDoubleWord(long offset)
        {
            uint v;
            regs.TryGetValue(offset, out v);
            switch(offset)
            {
            case 0x00:
                foreach(var b in new[] { 0, 16, 24 }) { v = (v & (1u << b)) != 0 ? v | (1u << (b + 1)) : v & ~(1u << (b + 1)); }
                if(Get(0x3FC) != 0) { v &= ~(1u << 17); }
                return v;
            case 0x04: return (v & ~0xCu) | ((v & 3) << 2);
            case 0x20:
            case 0x24: return (v & 1) != 0 ? v | 2 : v;
            default: return v;
            }
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if(offset == 0x24)                             // the reset flags are read-only; bit 24 clears them
            {
                value = (value & 0x00FFFFFF) | ((value & (1u << 24)) != 0 ? 0 : Get(0x24) & 0xFF000000);
            }
            var was = Get(offset);
            regs[offset] = value;
            if(offset == 0x0C || offset == 0x10 || (offset >= 0x14 && offset <= 0x1C)) { Gate(offset, was, value); return; }
            if(offset == 0x00 || offset == 0x04 || offset == 0x30 || offset == 0x54) { Apply(); }
        }

        public string Clocks()
        {
            Compute();
            return string.Format("sclk {0} ahb {1} apb1 {2} apb2 {3} Hz", SclkHz, AhbHz, Apb1Hz, Apb2Hz);
        }

        private uint Get(long o) { uint v; regs.TryGetValue(o, out v); return v; }

        private void Compute()
        {
            uint cfg = Get(0x04), misc1 = Get(0x30), misc3 = Get(0x54);
            const long hick = 8000000;
            long sclk;
            switch(cfg & 3)
            {
            case 1: sclk = HextHz; break;
            case 2:
            {
                long l = (cfg >> 18) & 0xF, h = (cfg >> 29) & 3;
                long mult = (h != 0 || l == 15) ? l + 16 * h + 1 : l + 2;
                long src;
                if(((cfg >> 16) & 1) == 0) { src = hick / 2; }
                else if(((cfg >> 17) & 1) != 0) { src = HextHz / (((misc3 >> 12) & 3) + 2); }
                else { src = HextHz; }
                sclk = src * mult;
                break;
            }
            default: sclk = ((misc3 >> 9) & 1) != 0 && ((misc1 >> 25) & 1) != 0 ? hick * 6 : hick; break;
            }
            int[] ahbTab = { 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4, 6, 7, 8, 9 }, apbTab = { 0, 0, 0, 0, 1, 2, 3, 4 };
            SclkHz = sclk;
            AhbHz = sclk >> ahbTab[(cfg >> 4) & 0xF];
            apb1Shift = apbTab[(cfg >> 8) & 7]; apb2Shift = apbTab[(cfg >> 11) & 7];
            Apb1Hz = AhbHz >> apb1Shift; Apb2Hz = AhbHz >> apb2Shift;
        }

        private void Apply()
        {
            Compute();
            var key = SclkHz * 31 + AhbHz * 7 + Apb1Hz * 3 + Apb2Hz;
            if(key == applied) { return; }
            applied = key;
            long t1 = apb1Shift > 0 ? 2 * Apb1Hz : Apb1Hz, t2 = apb2Shift > 0 ? 2 * Apb2Hz : Apb2Hz;
            Set("nvic", "Frequency", AhbHz);
            Set("cpu", "PerformanceInMips", (uint)Math.Max(1, Math.Round((SclkHz / 1000000.0) * mipsScale)));   // scaled MIPS for --fast
            foreach(var n in new[] { 2, 3, 4, 5, 6, 7, 12, 13, 14 }) { Set("timer" + n, "Frequency", t1); }
            foreach(var n in new[] { 1, 8, 9, 10, 11 }) { Set("timer" + n, "Frequency", t2); }
            SetUart("usart1", Apb2Hz);
            foreach(var n in new[] { 2, 3, 4, 5 }) { SetUart("usart" + n, Apb1Hz); }
            Set("adc1", "TimerClockHz", (double)t1);
            Set("adc1", "Timer1ClockHz", (double)t2);
            Set("dac", "TimerClockHz", (double)t1);
            this.Log(LogLevel.Info, "clocks: sclk {0} ahb {1} apb1 {2} apb2 {3}", SclkHz, AhbHz, Apb1Hz, Apb2Hz);
        }

        // Peripherals of different kinds (Renode's NVIC and STM32_Timer, our models) all carry a writable property.
        private void Set(string name, string prop, object value)
        {
            IPeripheral p;
            if(!machine.TryGetByName("sysbus." + name, out p)) { return; }
            var pi = p.GetType().GetProperty(prop);
            if(pi == null || !pi.CanWrite)
            {
                if(warned.Add(name)) { this.Log(LogLevel.Warning, "{0} has no settable {1}", name, prop); }
                return;
            }
            try { pi.SetValue(p, Convert.ChangeType(value, pi.PropertyType)); }
            catch(Exception e) { if(warned.Add(name)) { this.Log(LogLevel.Warning, "{0}.{1}: {2}", name, prop, e.Message); } }
        }

        // Renode's STM32_UART paces received bytes by its baud rate, but takes its input clock (8 MHz unless told
        // otherwise) only at construction. With the real 60/120 MHz the bytes came 7.5-15 times too slowly: stock never
        // saw the pause after a GPS burst and parsed nothing.
        private void SetUart(string name, long hz)
        {
            IPeripheral p;
            if(!machine.TryGetByName("sysbus." + name, out p)) { return; }
            const BindingFlags any = BindingFlags.Instance | BindingFlags.NonPublic;
            var field = p.GetType().GetField("frequency", any);
            var update = p.GetType().GetMethod("UpdateBaudrate", any, null, Type.EmptyTypes, null);
            if(field == null || update == null)
            {
                if(warned.Add(name)) { this.Log(LogLevel.Warning, "{0}: can't set the input clock, received bytes may be paced wrongly", name); }
                return;
            }
            field.SetValue(p, Convert.ChangeType(hz, field.FieldType));
            update.Invoke(p, null);
        }

        private readonly IMachine machine;
        private readonly Dictionary<long, uint> regs = new Dictionary<long, uint>();
        private readonly HashSet<string> warned = new HashSet<string>();
        private int apb1Shift, apb2Shift;
        private double mipsScale = 1.0;
        private long applied;
    }
}
