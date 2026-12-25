// SPDX-License-Identifier: 0BSD
// RT-950 Pro Bluetooth (BLE) module on USART1 (PA9 TX / PA10 RX, 115200 8N1; 9600 8N1 during KISS TX).
// Powered by PB9 (BT_PWR_EN, active-high). Our own clean-room model based on the transparent UART bridge behaviour.
//
// GPIO input: 0 = BT_PWR_EN (PB9, high = module powered).
// Monitor commands:
//   bt Inject "PROGRAMBT9000U"      send ASCII/UTF-8 bytes into USART1 RX (requires powered or ForcePower=true)
//   bt InjectHex "06 52 00 00 80"   send raw hex bytes into USART1 RX
//   bt ForcePower true              allow injection even while PB9 is low
//   bt Status                       report power state and injected byte count
using System;
using System.Globalization;
using System.Text;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.UART;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Rt950Bt : IDoubleWordPeripheral, IGPIOReceiver
    {
        public Rt950Bt(IMachine machine, string uartName = "sysbus.usart1")
        {
            this.machine = machine;
            this.uartName = uartName;
        }

        public long Size => 0x10;
        public bool Powered { get; private set; }
        public bool ForcePower { get; set; }
        public long BytesInjected { get; private set; }

        // The MCU restarting changes nothing here: this part keeps its power, its settings and what it sees on its lines.
        public void Reset() { }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public void OnGPIO(int number, bool value)
        {
            if(number == 0) { Powered = value; } // PB9 = BT_PWR_EN (active-high)
        }

        public void Inject(string text)
        {
            if(string.IsNullOrEmpty(text)) { return; }
            SendBytes(Encoding.UTF8.GetBytes(text));
        }

        public void InjectHex(string hex)
        {
            if(string.IsNullOrWhiteSpace(hex)) { return; }
            var clean = hex.Replace(" ", "").Replace(":", "").Replace("-", "");
            if((clean.Length & 1) != 0) { throw new Antmicro.Renode.Exceptions.RecoverableException("hex length must be even: " + hex); }
            foreach(var c in clean)
            {
                if(!Uri.IsHexDigit(c)) { throw new Antmicro.Renode.Exceptions.RecoverableException("not hex: " + hex); }
            }
            var buf = new byte[clean.Length / 2];
            for(int i = 0; i < buf.Length; i++)
            {
                buf[i] = byte.Parse(clean.Substring(i * 2, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture);
            }
            SendBytes(buf);
        }

        public string Status()
        {
            return string.Format(CultureInfo.InvariantCulture,
                "powered {0}, force {1}, injected {2} bytes",
                Powered, ForcePower, BytesInjected);
        }

        private void SendBytes(byte[] bytes)
        {
            if(!Powered && !ForcePower) { return; }
            if(uart == null)
            {
                IPeripheral p;
                if(machine.TryGetByName(uartName, out p)) { uart = p as IUART; }
            }
            if(uart == null) { return; }
            foreach(var b in bytes) { uart.WriteChar(b); }
            BytesInjected += bytes.Length;
        }

        private readonly IMachine machine;
        private readonly string uartName;
        private IUART uart;
    }
}
