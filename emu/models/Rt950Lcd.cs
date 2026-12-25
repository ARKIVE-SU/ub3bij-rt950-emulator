// SPDX-License-Identifier: 0BSD
// RT-950 Pro display: an ST7789V-type TFT controller on an 8-bit 8080 parallel bus, RGB565.
// Our own model, written from the ST7789V datasheet (command set: CASET 0x2A, RASET 0x2B, RAMWR 0x2C,
// RAMWRC 0x3C, MADCTL 0x36). Wiring (Ferrite firmware/src/board.rs): data PD8-PD15, WR# PD0, CS# PD1, D/C# PD3.
//
// GPIO inputs: 0..7 = data bits D0..D7, 8 = WR# (a byte is latched on its rising edge while CS# is low),
//              9 = CS#, 10 = D/C# (low = command byte, high = parameter / pixel data).
// Pixels: two data bytes each (high byte first) into a window set by CASET/RASET; the write position moves along a
// row, then to the next row, and wraps to the window's first corner. RAMWR starts at the window's corner, RAMWRC
// continues where the last write stopped. The image is kept as the glass shows it. The glass sits in the
// radio upside down, so MADCTL 0xC0 (MX and MY set, sent by every known firmware) is the upright picture; other values
// turn or mirror it (MV, MX, MY) or swap red and blue (bit 3).
// Hardware scroll (VSCRDEF 0x33, VSCRSADD 0x37): a band of lines shown from another line of the memory on. Both count
// the panel's own lines, which this radio shows from the bottom up.
//
// Monitor commands:
//   lcd Screenshot @file.ppm         the visible width x height as a binary PPM (run.py turns it into PNG)
//   lcd Info                         window, write position, MADCTL, pixel count
//   lcd WatchRect x0 y0 x1 y1 @f.txt  log every pixel written inside the rectangle (time, colour, PC, LR):
//                                    finds the firmware code that draws something
//   lcd WatchStop                    flush buffered WatchRect log and stop watching
// Fast paths (called by run.py hooks instead of the firmware's own byte-by-byte loops; same result):
//   DataBytes(address, length)       send that many data bytes from memory
//   DataPixels16(address, count)     send count little-endian RGB565 pixels (Hiram/RAD950 loop)
//   Repeat(colour, count)            send one RGB565 colour count times
using System;
using System.IO;
using System.Text;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.CPU;
using Antmicro.Renode.Peripherals.GPIOPort;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Rt950Lcd : IDoubleWordPeripheral, IPinGroup
    {
        public Rt950Lcd(IMachine machine, int width = 320, int height = 320)
        {
            this.machine = machine;
            Width = width; Height = height;
            memory = new ushort[Side * Side];
            Reset();
        }

        public long Size => 0x20;
        public int Width { get; }
        public int Height { get; }
        public long PixelWrites { get; private set; }
        public long FastBytes { get; private set; }

        public void Reset()
        {
            FlushWatch();
            command = -1; argIndex = 0; highByte = -1; madctl = 0;
            scrollTop = 0; scrollLines = GlassHeight; scrollStart = 0;
            colStart = 0; colEnd = Side - 1; rowStart = 0; rowEnd = Side - 1;
            col = 0; row = 0;
        }

        public uint ReadDoubleWord(long offset) { return offset == 0 ? (uint)PixelWrites : 0; }
        /// Ports for the firmware fast paths (emu/run.py): 4 = one byte strobed in as it is, 8 = one data byte,
        /// 0x0C = how often the colour in 0x10 is repeated, 0x10 = address and 0x14 = length of a block of data bytes, or 0x18 = length of a block of 16-bit pixels, also in bytes
        public void WriteDoubleWord(long offset, uint value)
        {
            switch(offset)
            {
            case 4:
                if(!csHigh) { Latch((byte)value); }
                FastBytes++;
                break;
            case 8:
                var mode = dataMode;
                dataMode = true;
                Latch((byte)value);
                dataMode = mode;
                FastBytes++;
                break;
            case 0x0C: Repeat((int)blockAddress, value); break;
            case 0x10: blockAddress = value; break;
            case 0x14: DataBytes(blockAddress, (int)value); break;
            case 0x18: DataPixels16(blockAddress, (int)value / 2); break;
            }
        }

        public void OnGPIO(int number, bool value)
        {
            if(number >= 0 && number < 8)
            {
                data = value ? (byte)(data | (1 << number)) : (byte)(data & ~(1 << number));
                return;
            }
            switch(number)
            {
            case 8:
                if(value && !wrHigh && !csHigh) { Latch(data); }
                wrHigh = value;
                break;
            case 9: csHigh = value; break;
            case 10: dataMode = value; break;
            }
        }

        /// All of the above at once (At32GpioPort): bits 0-7 data, 8 WR, 9 CS#, 10 D/C. WR sits on the port's lowest pin,
        /// so a write that also changes the others still takes their old levels.
        public void OnPins(uint levels)
        {
            var wr = (levels & 0x100) != 0;
            if(wr && !wrHigh && !csHigh) { Latch(data); }
            wrHigh = wr;
            csHigh = (levels & 0x200) != 0;
            dataMode = (levels & 0x400) != 0;
            data = (byte)levels;
        }

        public void DataBytes(ulong address, int length)
        {
            var bytes = machine.SystemBus.ReadBytes(address, length);
            var mode = dataMode;
            dataMode = true;
            foreach(var b in bytes) { Latch(b); }
            dataMode = mode;
            FastBytes += length;
        }

        public void DataPixels16(ulong address, int count)
        {
            if(count <= 0) { return; }
            var bytes = machine.SystemBus.ReadBytes(address, count * 2);
            var mode = dataMode;
            dataMode = true;
            for(int i = 0; i + 1 < bytes.Length; i += 2) { Latch(bytes[i + 1]); Latch(bytes[i]); }
            dataMode = mode;
            FastBytes += bytes.Length;
        }

        public void Repeat(int colour, long count)
        {
            var mode = dataMode;
            dataMode = true;
            for(long i = 0; i < count; i++) { Latch((byte)(colour >> 8)); Latch((byte)colour); }
            dataMode = mode;
            FastBytes += 2 * count;
        }

        public void Screenshot(string path)
        {
            FlushWatch();
            using(var f = Antmicro.Renode.Peripherals.Miscellaneous.HostFile.Create(path))
            {
                var header = Encoding.ASCII.GetBytes(string.Format("P6\n{0} {1}\n255\n", Width, Height));
                f.Write(header, 0, header.Length);
                var line = new byte[Width * 3];
                for(int y = 0; y < Height; y++)
                {
                    int shown = Shown(y);
                    for(int x = 0; x < Width; x++)
                    {
                        var c = Lit ? memory[shown * Side + x] : (ushort)0;
                        if(Lit && inverted == xinv) { c = (ushort)~c; }       // this glass shows true colours with inversion on
                        line[3 * x] = (byte)((c >> 11) * 255 / 31);
                        line[3 * x + 1] = (byte)(((c >> 5) & 0x3F) * 255 / 63);
                        line[3 * x + 2] = (byte)((c & 0x1F) * 255 / 31);
                    }
                    f.Write(line, 0, line.Length);
                }
            }
        }

        // The memory row that the glass shows on row y (from the top as the radio is held)
        private int Shown(int y)
        {
            int line = GlassHeight - 1 - y;
            if(line < scrollTop || line >= scrollTop + scrollLines || scrollLines <= 0 || y >= GlassHeight) { return y; }
            int from = scrollStart >= scrollTop && scrollStart < scrollTop + scrollLines ? scrollStart - scrollTop : 0;
            return GlassHeight - 1 - (scrollTop + (line - scrollTop + from) % scrollLines);
        }

        public string Info()
        {
            FlushWatch();
            return string.Format("window x {0}-{1} y {2}-{3} cursor {4},{5} madctl 0x{6:X2} pixels {7}",
                colStart, colEnd, rowStart, rowEnd, col, row, madctl, PixelWrites);
        }

        public void WatchRect(int x0, int y0, int x1, int y1, string path)
        {
            FlushWatch();
            watch = new[] { x0, y0, x1, y1 };
            watchPath = path;
        }

        public void WatchStop()
        {
            FlushWatch();
            watchPath = null;
        }

        private uint blockAddress;
        /// <summary>Display commands the firmware has sent so far, for tools/metrics.py coverage.</summary>
        public string Used()
        {
            var s = "";
            for(int i = 0; i < 256; i++) { if(commands[i]) { s += i.ToString("X2") + " "; } }
            return "commands: " + s;
        }
        private readonly bool[] commands = new bool[256];

        private void FlushWatch()
        {
            if(watchPath != null && watchBuf.Length > 0)
            {
                File.AppendAllText(watchPath, watchBuf.ToString());
                watchBuf.Clear();
                watchBufCount = 0;
            }
        }

        // One byte from the bus: a command (D/C# low) or its data.
        private void Latch(byte b)
        {
            if(!dataMode)
            {
                command = b; argIndex = 0; highByte = -1; commands[b] = true;
                switch(b)
                {
                case 0x00: break;                                               // NOP
                case 0x01:                                                      // software reset
                    madctl = 0; asleep = true; on = false; inverted = false; bits18 = true;
                    porch[0] = porch[1] = 0x0C; gate = 0x35; vcom = 0x20; xinv = false; ownVoltages = true; vrh = 0x0B; vdv = 0x20; rtna = 0x0F; supply = 0x81;
                    colStart = 0; colEnd = Width - 1; rowStart = 0; rowEnd = Height - 1;
                    scrollTop = 0; scrollLines = GlassHeight; scrollStart = 0;
                    break;
                case 0x10: asleep = true; break;
                case 0x11: asleep = false; break;
                case 0x13: break;                                               // normal mode: partial mode isn't modelled
                case 0x20: inverted = false; break;
                case 0x21: inverted = true; break;
                case 0x28: on = false; break;
                case 0x29: on = true; break;
                case 0x2C: col = colStart; row = rowStart; break;
                }
                return;
            }
            switch(command)
            {
            case 0x2A: Address(ref colStart, ref colEnd, b); break;
            case 0x2B: Address(ref rowStart, ref rowEnd, b); break;
            case 0x33:                                                          // fixed lines, scrolling lines, fixed lines
                if(argIndex < 2) { scrollTop = argIndex == 0 ? (b << 8) | (scrollTop & 0xFF) : (scrollTop & 0xFF00) | b; }
                else if(argIndex < 4) { scrollLines = argIndex == 2 ? (b << 8) | (scrollLines & 0xFF) : (scrollLines & 0xFF00) | b; }
                break;
            case 0x36: madctl = b; break;
            case 0x37: if(argIndex < 2) { scrollStart = argIndex == 0 ? (b << 8) | (scrollStart & 0xFF) : (scrollStart & 0xFF00) | b; } break;
            case 0x3A: bits18 = (b & 7) == 6; break;
            // How the panel is driven (ST7789V datasheet): for Panel(), and XINV turns the colours like command 0x21
            case 0xB2: if(argIndex < 2) { porch[argIndex] = b & 0x7F; } break;
            case 0xB7: gate = b; break;
            case 0xBB: vcom = b & 0x3F; break;
            case 0xC0: xinv = (b & 0x10) != 0; break;
            case 0xC2: ownVoltages = (b & 1) != 0; break;
            case 0xC3: vrh = b & 0x3F; break;
            case 0xC4: vdv = b & 0x3F; break;
            case 0xC6: rtna = b & 0x1F; break;
            case 0xD0: if(argIndex == 1) { supply = b; } break;
            case 0x2C:
            case 0x3C:
                if(bits18)                                                      // three bytes a pixel, top six bits of each
                {
                    if(highByte < 0) { highByte = (b >> 3) << 8; middle = false; }
                    else if(!middle) { highByte |= b >> 2; middle = true; }
                    else { Store((ushort)(((highByte >> 8) << 11) | ((highByte & 0x3F) << 5) | (b >> 3))); highByte = -1; }
                    break;
                }
                if(highByte < 0) { highByte = b; }
                else { Store((ushort)((highByte << 8) | b)); highByte = -1; }
                break;
            }
            argIndex++;
        }

        // CASET / RASET: start high, start low, end high, end low.
        private void Address(ref int start, ref int end, byte b)
        {
            switch(argIndex)
            {
            case 0: start = (b << 8) | (start & 0xFF); break;
            case 1: start = (start & 0xFF00) | b; break;
            case 2: end = (b << 8) | (end & 0xFF); break;
            case 3: end = (end & 0xFF00) | b; break;
            }
        }

        private void Store(ushort colour)
        {
            if(watchPath != null && col >= watch[0] && col <= watch[2] && row >= watch[1] && row <= watch[3]) { Log(colour); }
            int x = col, y = row;
            if((madctl & 0xE8) != 0xC0)
            {
                if((madctl & 0x20) != 0) { x = row; y = col; }
                if((madctl & 0x40) == 0) { x = GlassWidth - 1 - x; }
                if((madctl & 0x80) == 0) { y = GlassHeight - 1 - y; }
                if((madctl & 0x08) != 0) { colour = (ushort)((colour << 11) | (colour & 0x07E0) | (colour >> 11)); }
            }
            if(x >= 0 && x < Side && y >= 0 && y < Side) { memory[y * Side + x] = colour; }
            PixelWrites++;
            if(++col > colEnd)
            {
                col = colStart;
                if(++row > rowEnd) { row = rowStart; }
            }
        }

        private void Log(ushort colour)
        {
            ulong pc = 0, lr = 0;
            foreach(var cpu in machine.SystemBus.GetCPUs())
            {
                pc = cpu.PC.RawValue;
                var regs = cpu as ICPUWithRegisters;
                if(regs != null) { lr = regs.GetRegister(14).RawValue; }
                break;
            }
            watchBuf.AppendFormat("{0} {1},{2} colour 0x{3:X4} pc 0x{4:X8} lr 0x{5:X8}\n",
                machine.ElapsedVirtualTime.TimeElapsed, col, row, colour, pc, lr);
            if(++watchBufCount >= 256) { FlushWatch(); }
        }

        private const int GlassWidth = 240, GlassHeight = 320;
        private const int Side = 512;   // controller memory kept square and large enough for any window
        private readonly IMachine machine;
        private readonly ushort[] memory;
        private byte data;
        // Lines start low, like the GPIO pins after reset: the port reports only changes, and some firmwares keep
        // CS# low for good (Hiram, PocketFox), so a "high" start would never see them select the display.
        private bool wrHigh, csHigh, dataMode;
        private int command, argIndex, highByte, madctl;
        private int scrollTop, scrollLines, scrollStart;
        // As the panel wakes up; a restart of the MCU leaves them alone (it has its own power)
        private bool asleep = true, on, inverted, bits18 = true, middle;
        public bool Lit => on && !asleep;
        private readonly int[] porch = { 0x0C, 0x0C };
        private int gate = 0x35, vcom = 0x20, vrh = 0x0B, vdv = 0x20, rtna = 0x0F, supply = 0x81;
        private bool xinv, ownVoltages = true;
        /// <summary>Pictures a second: 10 MHz over the lines (320 and both porches) and the clocks of one line.</summary>
        public double FrameHz => 1e7 / ((Height + porch[0] + porch[1]) * (250.0 + 16 * rtna));
        public string Panel()
        {
            double common = 0.1 + 0.025 * vcom, swing = 3.55 + 0.05 * (ownVoltages ? vrh : 0x0B), lift = 0.025 * ((ownVoltages ? vdv : 0x20) - 0x20);
            double high = swing + common + lift, low = -swing + common - lift, avdd = 6.4 + 0.2 * (supply >> 6), avcl = -4.4 - 0.2 * ((supply >> 4) & 3);
            return (asleep ? "asleep" : "awake") + (on ? " on" : " off") + (inverted != xinv ? " true-colours" : " negative-colours") + (bits18 ? " 18-bit" : " 16-bit") + ((madctl & 0xE8) == 0xC0 ? "" : string.Format(" TURNED-0x{0:X2}", madctl))
                + string.Format(System.Globalization.CultureInfo.InvariantCulture, ", {0:F0} Hz, gate {1:F1}/{2:F1} V, dots {3:F2}/{4:F2} V{5}", FrameHz,
                    new[] { 12.2, 12.54, 12.89, 13.26, 13.65, 14.06, 14.5, 14.97 }[(gate >> 4) & 7], new[] { -7.16, -7.67, -8.23, -8.87, -9.6, -10.43, -11.38, -12.5 }[gate & 7],
                    high, low, high > avdd || low < avcl ? " BEYOND-SUPPLY" : "");
        }
        private int colStart, colEnd, rowStart, rowEnd, col, row;
        private int[] watch = new int[4];
        private string watchPath;
        private readonly StringBuilder watchBuf = new StringBuilder();
        private int watchBufCount;
    }
}
