// SPDX-License-Identifier: 0BSD
// AT32F403A SPI, master mode (RM_AT32F403A_407 ch. 13; same layout as STM32F1 SPIx). Our own model.
// Why: firmwares poll the status register before and after every byte of the external flash, and Renode's STM32SPI
// needs 0.6 us to answer it; here it is a few additions. A frame is exchanged at once when it is written to DT.
// Acts: SPIEN and MSTEN (without both nothing goes out), 16-bit frames (FBN), least significant bit first (LTF),
// receive overflow (ROERR) and its clearing (read DT, then STS), the three interrupts, bus clock of the block (CRM).
// Kept only: clock divider and polarity, chip select by hardware, CRC, I2S.
using System;
using Antmicro.Renode.Core;
using Antmicro.Renode.Core.Structure;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.SPI
{
    public class At32Spi : NullRegistrationPointPeripheralContainer<ISPIPeripheral>, IDoubleWordPeripheral, IWordPeripheral, IBytePeripheral, IKnownSize
    {
        public At32Spi(IMachine machine) : base(machine)
        {
            IRQ = new GPIO();
            Reset();
        }

        public GPIO IRQ { get; }
        public long Size => 0x400;
        /// <summary>The block has its clock (At32Crm.cs). Without one it takes no writes and reads 0.</summary>
        public bool Clocked { get; set; } = true;
        /// <summary>Writes lost because the clock was off.</summary>
        public int LostWrites { get; private set; }
        /// <summary>Frames written while the block was off or not a master: they never left the chip.</summary>
        public int LostFrames { get; private set; }

        public override void Reset()
        {
            Array.Clear(regs, 0, regs.Length);
            regs[0x10 / 4] = 7;                    // CRC polynomial
            regs[0x20 / 4] = 2;                    // I2S prescaler
            received = 0;
            full = overflow = readAfterOverflow = false;
            IRQ.Set(false);
        }

        public uint ReadDoubleWord(long offset)
        {
            if(!Clocked) { return 0; }
            switch(offset)
            {
            case 0x08:
                var status = TransmitEmpty | (full ? ReceiveFull : 0) | (overflow ? ReceiveOverflow : 0);
                if(readAfterOverflow) { overflow = readAfterOverflow = false; Update(); }
                return status;
            case 0x0C:
                full = false;
                readAfterOverflow = overflow;
                Update();
                return received;
            }
            return offset < Size && offset / 4 < regs.Length ? regs[offset / 4] : 0;
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if(!Clocked) { LostWrites++; return; }
            switch(offset)
            {
            case 0x08: return;                     // flags of blocks that are not modelled (CRC, mode error)
            case 0x0C: Exchange(value & 0xFFFF); return;
            }
            if(offset / 4 < regs.Length) { regs[offset / 4] = value & 0xFFFF; }
            if(offset == 0x04) { Update(); }
        }

        // Halfword and byte accesses are ordinary in SPI drivers; for DT they are not a read followed by a write.
        public ushort ReadWord(long offset) { return (ushort)((offset & 2) != 0 ? 0 : ReadDoubleWord(offset)); }
        public void WriteWord(long offset, ushort value) { if((offset & 2) == 0) { WriteDoubleWord(offset, value); } }
        public byte ReadByte(long offset)
        {
            if((offset & ~3) == 0x0C && (offset & 3) != 0) { return 0; }
            return (offset & 2) != 0 ? (byte)0 : (byte)(ReadDoubleWord(offset & ~3) >> (int)(8 * (offset & 1)));
        }
        public void WriteByte(long offset, byte value)
        {
            if((offset & 3) == 0) { WriteDoubleWord(offset, offset == 0x0C ? value : regs[offset / 4] & 0xFF00 | value); }
            else if((offset & 3) == 1 && offset != 0x0D) { WriteDoubleWord(offset & ~3, regs[offset / 4] & 0x00FF | (uint)value << 8); }
        }

        private void Exchange(uint value)
        {
            if((regs[0] & (Enable | Master)) != (Enable | Master))
            {
                if(LostFrames++ == 0) { this.Log(LogLevel.Warning, "DT written while the SPI is off or not a master: nothing was sent"); }
                return;
            }
            uint answer;
            if((regs[0] & Frame16) == 0) { answer = Byte((byte)value); }
            else if((regs[0] & LsbFirst) != 0) { answer = Byte((byte)value); answer |= (uint)Byte((byte)(value >> 8)) << 8; }
            else { answer = (uint)Byte((byte)(value >> 8)) << 8; answer |= Byte((byte)value); }
            if(full) { overflow = true; }          // the frame that has not been read stays
            else { received = answer; full = true; }
            Update();
        }

        private byte Byte(byte b)
        {
            var peripheral = RegisteredPeripheral;
            if(peripheral == null) { return 0xFF; }
            return (regs[0] & LsbFirst) != 0 ? Turn(peripheral.Transmit(Turn(b))) : peripheral.Transmit(b);
        }

        private static byte Turn(byte b)
        {
            var r = 0;
            for(int i = 0; i < 8; i++) { r = r << 1 | b >> i & 1; }
            return (byte)r;
        }

        private void Update()
        {
            var want = regs[1];
            if(want == 0 && !IRQ.IsSet) { return; }
            IRQ.Set((want & 0x80) != 0 || (want & 0x40) != 0 && full || (want & 0x20) != 0 && overflow);
        }

        private const uint Master = 1 << 2, Enable = 1 << 6, LsbFirst = 1 << 7, Frame16 = 1 << 11;
        private const uint ReceiveFull = 1, TransmitEmpty = 2, ReceiveOverflow = 1 << 6;
        private readonly uint[] regs = new uint[9];
        private uint received;
        private bool full, overflow, readAfterOverflow;
    }
}
