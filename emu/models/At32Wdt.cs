// SPDX-License-Identifier: 0BSD
// AT32F403A watchdog (WDT at 0x40003000) and pin routing (IOMUX at 0x40010000), RM_AT32F403A_407 ch. 13 and 7.
// WDT: CMD 0x00 (0xCCCC starts, 0xAAAA feeds, 0x5555 opens DIV and RLD), DIV 0x04, RLD 0x08, STS 0x0C; it counts the
//      40 kHz LICK. A firmware that stops feeding it is restarted, and CRM CTRLSTS bit 29 tells it why, as on the radio.
//      Monitor: wdt Status / wdt Bites false (then it only reports)
// IOMUX: the EXINT routing is Renode's; the remap registers are kept and read back. The one remap that decides whether
//      this radio works is SWJTAG: PB4 (the knob) and PB3, PA15 belong to JTAG until a firmware frees them.
//      Monitor: afio JtagFreed
using System;
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.GPIOPort;
using Antmicro.Renode.Peripherals.Timers;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class At32Wdt : IDoubleWordPeripheral
    {
        public At32Wdt(IMachine machine)
        {
            this.machine = machine;
            timer = new LimitTimer(machine.ClockSource, LickHz, this, "watchdog", limit: 0xFFF, enabled: false, eventEnabled: true);
            timer.LimitReached += Tick;
            Reset();
        }

        public long Size => 0x400;
        public bool Bites { get; set; } = true;
        public int Bitten { get; private set; }

        public void Reset()
        {
            timer.Reset();
            running = false; open = false; div = 0; reload = 0xFFF; hungry = 0;
        }

        public uint ReadDoubleWord(long offset) { return offset == 4 ? div : offset == 8 ? reload : 0; }

        public void WriteDoubleWord(long offset, uint value)
        {
            switch(offset)
            {
            case 0:
                open = (value & 0xFFFF) == 0x5555;
                if((value & 0xFFFF) == 0xAAAA) { hungry = 0; }
                else if((value & 0xFFFF) == 0xCCCC && !running) { running = true; Start(); }
                break;
            case 4: if(open) { div = value & 7; if(running) { Start(); } } break;
            case 8: if(open) { reload = value & 0xFFF; if(running) { Start(); } } break;
            }
        }

        public string Status()
        {
            return running ? string.Format("on, restarts the chip {0} ms after the last feed; restarted it {1} times", Milliseconds, Bitten)
                           : string.Format("off; restarted the chip {0} times", Bitten);
        }

        private long Milliseconds => (long)(reload + 1) * Divider * 1000 / LickHz;
        private int Divider => 4 << (int)Math.Min(div, 6);

        // Some firmwares (Hiram) feed it in every turn of their main loop, so feeding must cost nothing: the time is cut
        // into 16 parts, and 16 of them in a row without a feed are one bite (up to 1/16 late; the real LICK is 30-60 kHz).
        private void Start()
        {
            hungry = 0;
            timer.Enabled = false;
            timer.Limit = Math.Max(1, (ulong)(reload + 1) * (ulong)Divider / Parts);
            timer.ResetValue();
            timer.Enabled = true;
        }

        private void Tick()
        {
            if(++hungry <= Parts) { return; }
            hungry = 0;
            timer.Enabled = false;
            Bitten++;
            this.Log(LogLevel.Warning, "not fed for {0} ms: {1}", Milliseconds, Bites ? "the chip restarts" : "the radio would restart here");
            if(!Bites) { return; }
            At32Crm.NextReset = 1u << 29;
            machine.RequestReset();
        }

        private const int LickHz = 40000;
        private const int Parts = 16;
        private readonly IMachine machine;
        private readonly LimitTimer timer;
        private bool running, open;
        private uint div, reload;
        private int hungry;
    }

    public class At32Iomux : STM32F1AFIO, IDoubleWordPeripheral
    {
        public At32Iomux(Machine machine, STM32F1GPIOPort[] gpioPorts) : base(machine, gpioPorts) { }

        /// <summary>PB3, PB4 and PA15 are ordinary pins: REMAP or REMAP7 has turned JTAG off (SWD may stay).</summary>
        public bool JtagFreed => JtagOff((remap[1] >> 24) & 7) || JtagOff((remap[12] >> 16) & 7);

        public override void Reset()
        {
            base.Reset();
            if(remap != null) { Array.Clear(remap, 0, remap.Length); }
        }

        uint IDoubleWordPeripheral.ReadDoubleWord(long offset)
        {
            return Ours(offset) ? remap[offset / 4] : base.ReadDoubleWord(offset);
        }

        void IDoubleWordPeripheral.WriteDoubleWord(long offset, uint value)
        {
            if(offset >= 0 && offset < 0x40) { remap[offset / 4] = value; }
            if(offset == 4) { base.WriteDoubleWord(offset, value & 0x00FFFFFF); }      // the timer routing is Renode's
            else if(!Ours(offset)) { base.WriteDoubleWord(offset, value); }
        }

        private static bool Ours(long offset) { return offset == 4 || (offset >= 0x1C && offset < 0x40); }
        private static bool JtagOff(uint mux) { return mux == 2 || mux == 4; }
        private readonly uint[] remap = new uint[16];
    }
}
