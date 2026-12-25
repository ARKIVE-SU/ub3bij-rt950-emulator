// SPDX-License-Identifier: 0BSD
// RT-950 Pro GPS receiver (NMEA-0183 over USART3: PB10 TX / PB11 RX, 9600 8N1; power PA8 active-low GPS_PWR_N).
// Our own clean-room model based on standard NMEA-0183 sentence formats ($GPGGA, $GPRMC, $GPVTG, $GPZDA) and the RT-950 Pro
// pin/baud facts. Disabled by default so existing regression runs stay identical unless enabled via monitor commands.
//
// GPIO input: 0 = GPS_PWR_N (PA8, low = module powered).
// Monitor commands:
//   gps Fix 55.7558 37.6173 150       set coordinates (deg, deg, m), mark fix valid, enable periodic output
//   gps NoFix                         mark fix invalid and enable periodic output
//   gps SetTime 2026 12 19 12 0 0     set the UTC clock used in GGA/RMC/ZDA
//   gps SendNow                       emit one $GPGGA/$GPRMC/$GPVTG/$GPZDA burst immediately
//   gps Status                        report power, enabled state, fix, coordinates, UTC time, sent count
//   gps ForcePower true               emit even if GPS_PWR_N (PA8) is held high
using System;
using System.Globalization;
using System.Text;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.UART;
using Antmicro.Renode.Time;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Rt950Gps : IDoubleWordPeripheral, IGPIOReceiver
    {
        public Rt950Gps(IMachine machine, string uartName = "sysbus.usart3")
        {
            this.machine = machine;
            this.uartName = uartName;
            utc = new DateTime(2026, 12, 19, 12, 0, 0, DateTimeKind.Utc);
            machine.ClockSource.AddClockEntry(new ClockEntry(1, 1, Tick, this, "rt950_gps"));
        }

        public long Size => 0x10;
        public bool Enabled { get; set; }
        public bool ForcePower { get; set; }
        public bool HasFix { get; set; } = true;
        public double Latitude { get; set; } = 55.7558;
        public double Longitude { get; set; } = 37.6173;
        public double Altitude { get; set; } = 150.0;
        public double SpeedKnots { get; set; }
        public double CourseDeg { get; set; }
        public int Satellites { get; set; } = 8;
        public long SentencesSent { get; private set; }

        // The MCU restarting changes nothing here: this part keeps its power, its settings and what it sees on its lines.
        public void Reset() { }

        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public void OnGPIO(int number, bool value)
        {
            if(number == 0) { powered = !value; } // PA8 = GPS_PWR_N (active-low)
        }

        public void Fix(double lat, double lon, double alt = 150.0)
        {
            Latitude = lat;
            Longitude = lon;
            Altitude = alt;
            HasFix = true;
            Enabled = true;
        }

        public void NoFix()
        {
            HasFix = false;
            Enabled = true;
        }

        public void SetTime(int year, int month, int day, int hour, int minute, int second)
        {
            utc = new DateTime(year, month, day, hour, minute, second, DateTimeKind.Utc);
        }

        public void SendNow()
        {
            SendBurst();
        }

        public string Status()
        {
            return string.Format(CultureInfo.InvariantCulture,
                "powered {0}, force {1}, enabled {2}, fix {3}, lat {4:F5}, lon {5:F5}, alt {6:F1}, utc {7:yyyy-MM-ddTHH:mm:ssZ}, sentences {8}",
                powered, ForcePower, Enabled, HasFix, Latitude, Longitude, Altitude, utc, SentencesSent);
        }

        private void Tick()
        {
            utc = utc.AddSeconds(1);
            if(Enabled && (powered || ForcePower)) { SendBurst(); }
        }

        private void SendBurst()
        {
            if(uart == null)
            {
                IPeripheral p;
                if(machine.TryGetByName(uartName, out p)) { uart = p as IUART; }
            }
            if(uart == null) { return; }

            var inv = CultureInfo.InvariantCulture;
            // stock reads GGA by fixed positions, laid out as hhmmss.sss,ddmm.mmmmm,N,dddmm.mmmmm,E,q,nn
            var timeStr = utc.ToString("HHmmss.000", inv);
            string gga;
            string vtg;
            string rmc;
            if(HasFix)
            {
                var latNs = Latitude >= 0 ? "N" : "S";
                var lonEw = Longitude >= 0 ? "E" : "W";
                var latStr = FormatDegMin(Math.Abs(Latitude), 2);
                var lonStr = FormatDegMin(Math.Abs(Longitude), 3);
                var sats = Math.Max(0, Math.Min(99, Satellites));
                gga = string.Format(inv, "GPGGA,{0},{1},{2},{3},{4},1,{5:D2},1.0,{6:F1},M,0.0,M,,",
                    timeStr, latStr, latNs, lonStr, lonEw, sats, Altitude);
                var kmh = SpeedKnots * 1.852;
                vtg = string.Format(inv, "GPVTG,{0:F1},T,,M,{1:F1},N,{2:F1},K,A", CourseDeg, SpeedKnots, kmh);
                rmc = string.Format(inv, "GPRMC,{0},A,{1},{2},{3},{4},{5:F1},{6:F1},{7:ddMMyy},,,A",
                    timeStr, latStr, latNs, lonStr, lonEw, SpeedKnots, CourseDeg, utc);
            }
            else
            {
                gga = string.Format(inv, "GPGGA,{0},,,,,0,00,99.9,,,,,,", timeStr);
                vtg = "GPVTG,,T,,M,,N,,K,N";
                rmc = string.Format(inv, "GPRMC,{0},V,,,,,,,{1:ddMMyy},,,N", timeStr, utc);
            }
            var zda = string.Format(inv, "GPZDA,{0},{1:D2},{2:D2},{3:D4},00,00",
                timeStr, utc.Day, utc.Month, utc.Year);

            WriteSentence(gga);
            WriteSentence(rmc);                                             // stock skips it; some firmware takes the date from it alone
            WriteSentence(vtg);
            WriteSentence(zda);
        }

        private static string FormatDegMin(double absDeg, int degDigits)
        {
            var deg = (int)Math.Floor(absDeg);
            var min = (absDeg - deg) * 60.0;
            var fmt = degDigits == 2 ? "{0:D2}{1:00.00000}" : "{0:D3}{1:00.00000}";
            return string.Format(CultureInfo.InvariantCulture, fmt, deg, min);
        }

        private void WriteSentence(string body)
        {
            byte cs = 0;
            for(int i = 0; i < body.Length; i++) { cs ^= (byte)body[i]; }
            var line = string.Format(CultureInfo.InvariantCulture, "${0}*{1:X2}\r\n", body, cs);
            foreach(var b in Encoding.ASCII.GetBytes(line)) { uart.WriteChar(b); }
            SentencesSent++;
        }

        private readonly IMachine machine;
        private readonly string uartName;
        private IUART uart;
        private bool powered;
        private DateTime utc;
    }
}
