// SPDX-License-Identifier: 0BSD
// Winbond W25Q128 SPI NOR flash. Our own model, written from the W25Q128JV datasheet command table.
// Replaces Renode's GenericSpiFlash, which decodes 0x35 (W25Q "Read Status Register-2") as a Micron command.
// Chip select: GPIO input 0 (low = selected). Every CS edge ends the current command.
// Data lives in a MappedMemory (underlyingMemory) so run.py can LoadBinary spi.img into it.
//
// Monitor: spi2.spiFlash Stats    -> counts of commands seen
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Memory;
using Antmicro.Renode.Peripherals.SPI;

namespace Antmicro.Renode.Peripherals.SPI
{
    public class W25qFlash : ISPIPeripheral, IGPIOReceiver
    {
        public W25qFlash(IMachine machine, MappedMemory underlyingMemory, byte manufacturerId = 0xEF, byte memoryType = 0x40, byte capacityCode = 0x18)
        {
            this.machine = machine;
            mem = underlyingMemory;
            size = underlyingMemory.Size;
            jedec = new[] { manufacturerId, memoryType, capacityCode };
            Reset();
        }

        public void Reset()
        {
            sr1 = 0; sr2 = 0x02; sr3 = 0x60;   // QE set as shipped on most W25Q128JV-IQ parts
            End();
        }

        public void OnGPIO(int number, bool value)
        {
            if(number == 0 && value != csHigh) { csHigh = value; End(); }
        }

        public void FinishTransmission() { /* STM32SPI calls this when SPE is cleared; CS edges end commands */ }

        public byte Transmit(byte data)
        {
            int i = pos++;
            if(i == 0)
            {
                cmd = data; addr = 0;
                stats[cmd] = stats.TryGetValue(cmd, out var n) ? n + 1 : 1;
                switch(cmd)
                {
                    case 0x06: sr1 |= WEL; break;
                    case 0x04: sr1 &= unchecked((byte)~WEL); break;
                    case 0x50: break;                       // volatile SR write enable
                    case 0xC7: case 0x60: if(Wel()) { EraseOps++; Fill(0, size); } break;
                    case 0xB9: case 0x66: case 0x99: break; // power down, reset enable, reset
                }
                return 0xFF;
            }
            switch(cmd)
            {
                case 0x05: return sr1;
                case 0x35: return sr2;
                case 0x15: return sr3;
                case 0x9F: return i <= 3 ? jedec[i - 1] : (byte)0xFF;
                case 0x90: return i < 4 ? (byte)0xFF : (i % 2 == 0 ? jedec[0] : (byte)(jedec[2] - 1)); // 0xEF 0x17
                case 0xAB: return i < 4 ? (byte)0xFF : (byte)(jedec[2] - 1);
                case 0x4B: return i < 5 ? (byte)0xFF : (byte)(0x52 + i);                       // unique id
                case 0x5A: return Addr(i, data) ? (byte)0xFF : (i == 4 ? (byte)0xFF : Sfdp(addr++)); // SFDP (minimal)
                case 0x01: if(i == 1) { sr1 = (byte)((sr1 & 0x03) | (data & 0xFC)); } else if(i == 2) { sr2 = data; } return 0xFF;
                case 0x31: if(i == 1) { sr2 = data; } return 0xFF;
                case 0x11: if(i == 1) { sr3 = data; } return 0xFF;
                case 0x03:
                    if(Addr(i, data)) { return 0xFF; }
                    return Read();
                case 0x0B:
                    if(Addr(i, data) || i == 4) { return 0xFF; }  // byte 4 = dummy
                    return Read();
                case 0x02:
                    if(Addr(i, data)) { return 0xFF; }
                    if(Wel())
                    {
                        long a = (addr & ~0xFFL) | ((addr + pageOffset) & 0xFF);
                        pageOffset++;
                        ProgramBytes++;
                        mem.WriteByte(a % size, (byte)(mem.ReadByte(a % size) & data));
                    }
                    return 0xFF;
                case 0x20: if(i == 3) { addr = (addr << 8) | data; if(Wel()) { EraseOps++; Fill(addr & ~0xFFFL, 0x1000); } } else { addr = (addr << 8) | data; } return 0xFF;
                case 0x52: if(i == 3) { addr = (addr << 8) | data; if(Wel()) { EraseOps++; Fill(addr & ~0x7FFFL, 0x8000); } } else { addr = (addr << 8) | data; } return 0xFF;
                case 0xD8: if(i == 3) { addr = (addr << 8) | data; if(Wel()) { EraseOps++; Fill(addr & ~0xFFFFL, 0x10000); } } else { addr = (addr << 8) | data; } return 0xFF;
                default:
                    if(i == 1) { this.Log(LogLevel.Warning, "W25Q: unhandled command 0x{0:X2}", cmd); }
                    return 0xFF;
            }
        }

        /// Fast path for run.py's hook on the firmware's buffer read: clock `len` bytes out of the current command
        /// (exactly as `len` Transmit(0) calls would) and store them at `dst` in guest memory.
        public void BulkRead(ulong dst, int len)
        {
            if(len <= 0) { return; }
            var buf = new byte[len];
            for(int i = 0; i < len; i++) { buf[i] = Transmit(0); }
            machine.SystemBus.WriteBytes(buf, dst);
            BulkReads++; BulkBytes += len;
        }

        public long BulkReads { get; private set; }
        public long BulkBytes { get; private set; }
        public long ProgramBytes { get; private set; }
        public long EraseOps { get; private set; }

        public string Summary()
        {
            return string.Format("size={0} programBytes={1} erases={2} bulkReads={3} bulkBytes={4}",
                size, ProgramBytes, EraseOps, BulkReads, BulkBytes);
        }

        public string Dump(string path)
        {
            var dir = Path.GetDirectoryName(path);
            if(!string.IsNullOrEmpty(dir)) { Directory.CreateDirectory(dir); }
            using(var fs = Antmicro.Renode.Peripherals.Miscellaneous.HostFile.Create(path))
            {
                const int chunk = 65536;
                for(long off = 0; off < size; off += chunk)
                {
                    int n = (int)Math.Min(chunk, size - off);
                    var buf = mem.ReadBytes(off, n);
                    fs.Write(buf, 0, buf.Length);
                }
            }
            return string.Format("dumped {0} bytes -> {1}", size, path);
        }

        // Opt-in read-range logging (0x03/0x0B): one summary line per CS transaction.
        public bool TraceReads { get; set; }
        public long TraceMin { get; set; } = 0;
        public long TraceMax { get; set; } = -1; // < 0 means unbounded

        public string Stats()
        {
            return string.Join(" ", stats.OrderBy(k => k.Key).Select(k => string.Format("{0:X2}:{1}", k.Key, k.Value)));
        }

        // collects 3 address bytes (positions 1..3); returns true while still in the address phase
        private bool Addr(int i, byte data)
        {
            if(i <= 3) { addr = (addr << 8) | data; return true; }
            return false;
        }

        private byte Read()
        {
            long a = addr % size;
            if(readLen == 0) { readStart = a; }
            readLen++;
            var b = mem.ReadByte(a);
            addr++;
            return b;
        }

        private bool Wel() { return (sr1 & WEL) != 0; }

        private void Fill(long start, long len)
        {
            for(long a = start; a < start + len && a < size; a++) { mem.WriteByte(a, 0xFF); }
        }

        private byte Sfdp(long a) { return a < 4 ? (byte)"SFDP"[(int)a] : (byte)0xFF; }

        private void End()
        {
            if(TraceReads && readLen > 0)
            {
                long readEnd = readStart + readLen - 1;
                if(readEnd >= TraceMin && (TraceMax < 0 || readStart <= TraceMax))
                {
                    this.Log(LogLevel.Info, "W25Q: read 0x{0:X6} +{1}", readStart, readLen);
                }
            }
            bool wasWrite = pos > 0 && (cmd == 0x02 || cmd == 0x20 || cmd == 0x52 || cmd == 0xD8 || cmd == 0xC7 || cmd == 0x60 || cmd == 0x01 || cmd == 0x31 || cmd == 0x11);
            if(wasWrite) { sr1 &= unchecked((byte)~WEL); }   // write/erase done instantly; WEL clears, BUSY never set
            pos = 0; pageOffset = 0; readStart = 0; readLen = 0;
        }

        private const byte WEL = 0x02;
        private readonly IMachine machine;
        private readonly MappedMemory mem;
        private readonly long size;
        private readonly byte[] jedec;
        private readonly Dictionary<byte, int> stats = new Dictionary<byte, int>();
        private byte sr1, sr2, sr3, cmd;
        private long addr, readStart, readLen;
        private int pos, pageOffset;
        private bool csHigh = true;
    }

    /// Port for the firmware fast paths (emu/run.py): 0 = where to, 4 = how many bytes of the flash's running command
    public class Rt950FlashPort : IDoubleWordPeripheral
    {
        public Rt950FlashPort(IMachine machine, W25qFlash flash) { this.flash = flash; }
        public long Size => 0x10;
        public void Reset() { address = 0; }
        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value)
        {
            if(offset == 0) { address = value; }
            else if(offset == 4) { flash.BulkRead(address, (int)value); }
        }

        private uint address;
        private readonly W25qFlash flash;
    }
}
