// SPDX-License-Identifier: 0BSD
// AT32F403A flash memory controller (FLASH at 0x40022000, RM_AT32F403A_407 ch. 5). Our own model.
// Bank 1 (0x08000000-0x0807FFFF) through UNLOCK/STS/CTRL/ADDR, bank 2 (0x08080000-0x080FFFFF) through
// UNLOCK2/STS2/CTRL2/ADDR2; user system data (option bytes, 0x1FFFF800, 48 bytes) through USD_UNLOCK + USDERS/USDPRGM.
// Erases (sector 2 KB, bank, user system data) fill 0xFF at once and set ODF. Programming is a plain write to the
// flash/USD memory (MappedMemory), which this model does not gate: firmware only writes there while programming.
// USD register: bit 0 USDERR (a byte whose inverse doesn't match, unless both 0xFF), bit 1 FAP (read protection
// on unless the FAP byte is 0xA5), as loaded at reset. The PocketFox firmware (src/platform/eopb0.c) needs all this
// to switch the SRAM to 224 KB (EOPB0 at 0x1FFFF810).
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class At32Flash : IDoubleWordPeripheral
    {
        public At32Flash(IMachine machine)
        {
            this.machine = machine;
            Reset();
        }

        public long Size => 0x400;

        public void Reset()
        {
            psr = 0x30;
            for(int b = 0; b < 2; b++) { ctrl[b] = OPLK; sts[b] = 0; addr[b] = 0; keyStep[b] = 0; }
            usdKeyStep = 0;
            usdLoaded = false;
        }

        public uint ReadDoubleWord(long offset)
        {
            switch(offset)
            {
            case 0x00: return psr;
            case 0x0C: return sts[0];
            case 0x10: return ctrl[0];
            case 0x14: return addr[0];
            case 0x1C: return Usd();
            case 0x20: return 0xFFFFFFFF;          // EPPS: no erase/program protection
            case 0x4C: return sts[1];
            case 0x50: return ctrl[1];
            case 0x54: return addr[1];
            default: return 0;                     // SLIB_STSx = 0: security library off
            }
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            switch(offset)
            {
            case 0x00: psr = value; break;
            case 0x04: Unlock(0, value); break;
            case 0x44: Unlock(1, value); break;
            case 0x08:
                if(usdKeyStep == 0 && value == Key1) { usdKeyStep = 1; }
                else if(usdKeyStep == 1 && value == Key2) { usdKeyStep = 0; if((ctrl[0] & OPLK) == 0) { ctrl[0] |= USDULKS; } }
                else { usdKeyStep = 0; }
                break;
            case 0x0C: sts[0] &= ~(value & 0x34); break;   // PRGMERR, EPPERR, ODF: write 1 to clear
            case 0x4C: sts[1] &= ~(value & 0x34); break;
            case 0x10: Control(0, value); break;
            case 0x50: Control(1, value); break;
            case 0x14: addr[0] = value; break;
            case 0x54: addr[1] = value; break;
            }
        }

        private void Unlock(int b, uint value)
        {
            if(keyStep[b] == 0 && value == Key1) { keyStep[b] = 1; return; }
            if(keyStep[b] == 1 && value == Key2) { ctrl[b] &= ~OPLK; }
            keyStep[b] = 0;
        }

        private void Control(int b, uint value)
        {
            if((ctrl[b] & OPLK) != 0) { return; }          // locked: only the keys open it
            var keep = ctrl[b] & USDULKS;
            if(b == 0 && (value & USDULKS) == 0) { keep = 0; }   // writing 0 to USDULKS locks the user system data
            ctrl[b] = (value & ~(ERSTR | USDULKS)) | keep;
            if((value & ERSTR) != 0)
            {
                if((value & SECERS) != 0) { Fill(addr[b] & ~0x7FFu, 0x800); }
                else if((value & BANKERS) != 0) { Fill(b == 0 ? 0x08000000u : 0x08080000u, 0x80000); }
                else if(b == 0 && (value & USDERS) != 0 && (ctrl[0] & USDULKS) != 0) { Fill(UsdBase, 0x30); }
                sts[b] |= ODF;
            }
        }

        // A chip fresh from the programmer: every byte the image doesn't cover reads 0xFF, not 0 (run.py calls this
        // before it loads the image).
        public void Blank()
        {
            Fill(0x08000000u, 0x100000);
            Erases = 0;
        }

        private void Fill(uint start, int len)
        {
            var ff = new byte[len];
            for(int i = 0; i < len; i++) { ff[i] = 0xFF; }
            machine.SystemBus.WriteBytes(ff, start);
            Erases++;
        }

        public int Erases { get; private set; }

        // The USD register as the hardware loads it at reset: computed on the first read after a reset.
        private uint Usd()
        {
            if(!usdLoaded)
            {
                var bytes = machine.SystemBus.ReadBytes(UsdBase, 0x30);
                bool err = false;
                for(int i = 0; i < 0x30; i += 2)
                {
                    if(bytes[i] == 0xFF && bytes[i + 1] == 0xFF) { continue; }
                    if((byte)~bytes[i] != bytes[i + 1]) { err = true; }
                }
                usd = (err ? 1u : 0u) | (bytes[0] != 0xA5 ? 2u : 0u);
                usdLoaded = true;
            }
            return usd;
        }

        private const uint Key1 = 0x45670123, Key2 = 0xCDEF89AB;
        private const uint SECERS = 1 << 1, BANKERS = 1 << 2, USDERS = 1 << 5, ERSTR = 1 << 6, OPLK = 1 << 7, USDULKS = 1 << 9;
        private const uint ODF = 1 << 5;
        private const uint UsdBase = 0x1FFFF800;

        private readonly IMachine machine;
        private uint psr, usd;
        private bool usdLoaded;
        private readonly uint[] ctrl = new uint[2], sts = new uint[2], addr = new uint[2];
        private readonly int[] keyStep = new int[2];
        private int usdKeyStep;
    }
}
