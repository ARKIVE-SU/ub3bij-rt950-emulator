// SPDX-License-Identifier: 0BSD
// A short way from the processor to the chip's peripherals. Our own model.
// Renode checks every access for watchpoints, locked ranges, tags, permissions and looks the peripheral up: about 1.3 us,
// ten times the work of the model itself, and display, radio chips and keys are all moved pin by pin through such accesses.
// Attach gives the processor core (tlib) our own functions for them. They keep what they found per 16 bytes of
// address space and call the peripheral at once. The result is the same; whatever is out of the ordinary (an address not
// seen yet, a watchpoint, logging of accesses, a switched off peripheral, the system control space, memory) takes
// Renode's own way as before.
// Built on the inside of Renode 1.17.1. If another version looks different, Attach says so and nothing changes.
// Monitor: fastBus Attach / fastBus Enabled false / fastBus Status
using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.CPU;
using Antmicro.Renode.Utilities;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class Rt950Bus : IDoubleWordPeripheral
    {
        public Rt950Bus(IMachine machine) { this.machine = machine; }

        public long Size => 0x10;
        public bool Enabled { get; set; } = true;
        public void Reset() { }
        public uint ReadDoubleWord(long offset) { return 0; }
        public void WriteDoubleWord(long offset, uint value) { }

        public string Attach()
        {
            if(cpu != null) { return "already attached"; }
            try { return TryAttach(); }
            catch(Exception e)
            {
                this.Log(LogLevel.Warning, "this Renode is built differently, the short way stays off: {0}", e.Message);
                return "not attached: " + e.Message;
            }
        }

        public string Status()
        {
            return string.Format("{0}: {1} pieces of address space known, {2} accesses the long way",
                cpu == null ? "not attached" : Enabled ? "on" : "off", places.Count(p => p.Known), slow);
        }

        private string TryAttach()
        {
            const BindingFlags Inside = BindingFlags.Instance | BindingFlags.NonPublic;
            var core = machine.SystemBus.GetCPUs().OfType<TranslationCPU>().First();
            bus = machine.SystemBus;
            var binder = Need(typeof(TranslationCPU).GetField("binder", Inside), "binder").GetValue(core);
            var library = (IntPtr)Need(binder.GetType().GetField("libraryAddress", Inside), "libraryAddress").GetValue(binder);
            var file = (string)Need(binder.GetType().GetField("libraryFileName", Inside), "libraryFileName").GetValue(binder);
            var store = (object[])Need(binder.GetType().GetField("delegateStore", Inside), "delegateStore").GetValue(binder);
            find = Need(bus.GetType().GetMethods(Inside | BindingFlags.Public).FirstOrDefault(m => m.Name == "TryFindPeripheralAccessMethods"),
                "TryFindPeripheralAccessMethods");
            onRead = (System.Collections.ICollection)Need(bus.GetType().GetField("hooksOnRead", Inside), "hooksOnRead").GetValue(bus);
            onWrite = (System.Collections.ICollection)Need(bus.GetType().GetField("hooksOnWrite", Inside), "hooksOnWrite").GetValue(bus);
            locked = (ISet<IPeripheral>)Need(bus.GetType().GetField("lockedPeripherals", Inside), "lockedPeripherals").GetValue(bus);

            var names = SharedLibraries.GetAllSymbols(file).Where(s => s.Contains("renode_external_attach")).ToArray();
            var plans = new List<Action>();
            slowReadByte = Plan<Read>(names, store, library, "ReadByteFromBus", new Read(ReadByte), plans);
            slowReadWord = Plan<Read>(names, store, library, "ReadWordFromBus", new Read(ReadWord), plans);
            slowRead = Plan<Read>(names, store, library, "ReadDoubleWordFromBus", new Read(ReadDouble), plans);
            slowWriteByte = Plan<Write>(names, store, library, "WriteByteToBus", new Write(WriteByte), plans);
            slowWriteWord = Plan<Write>(names, store, library, "WriteWordToBus", new Write(WriteWord), plans);
            slowWrite = Plan<Write>(names, store, library, "WriteDoubleWordToBus", new Write(WriteDouble), plans);
            foreach(var plan in plans) { plan(); }                  // all or nothing
            cpu = core;
            return "attached";
        }

        // The function Renode gave the core for `name`; our own one takes its place when all are found.
        private T Plan<T>(string[] names, object[] store, IntPtr library, string name, T ours, List<Action> plans) where T : class
        {
            var symbol = Need(names.SingleOrDefault(s => s.EndsWith("__" + name) || s.EndsWith("$" + name)), "symbol of " + name);
            var theirs = Need(store.OfType<Delegate>().SingleOrDefault(d => d.Method.Name == name + "Wrapper"), "wrapper of " + name);
            var attach = Marshal.GetDelegateForFunctionPointer<Attacher>(SharedLibraries.GetSymbolAddress(library, symbol));
            keep.Add(ours);
            keep.Add(theirs);
            plans.Add(() => attach(Marshal.GetFunctionPointerForDelegate((Delegate)(object)ours)));
            return (T)(object)Delegate.CreateDelegate(typeof(T), theirs, "Invoke");
        }

        private static T Need<T>(T thing, string what) where T : class
        {
            if(thing == null) { throw new MissingMemberException(what + " not found"); }
            return thing;
        }

        private ulong ReadByte(ulong address, ulong state)
        {
            var p = Look(address, onRead);
            if(p == null || !ReferenceEquals(p.Methods.ReadByte, p.ReadByte)) { slow++; return slowReadByte(address, state); }
            try { lock(p.Methods.Lock) { using(bus.SetLocalContext(cpu, state)) { return p.ReadByte((long)(address - p.Start)); } } }
            catch(Exception e) { return Failed(address, e); }
        }

        private ulong ReadWord(ulong address, ulong state)
        {
            var p = Look(address, onRead);
            if(p == null || !ReferenceEquals(p.Methods.ReadWord, p.ReadWord)) { slow++; return slowReadWord(address, state); }
            try { lock(p.Methods.Lock) { using(bus.SetLocalContext(cpu, state)) { return p.ReadWord((long)(address - p.Start)); } } }
            catch(Exception e) { return Failed(address, e); }
        }

        private ulong ReadDouble(ulong address, ulong state)
        {
            var p = Look(address, onRead);
            if(p == null || !ReferenceEquals(p.Methods.ReadDoubleWord, p.Read)) { slow++; return slowRead(address, state); }
            try { lock(p.Methods.Lock) { using(bus.SetLocalContext(cpu, state)) { return p.Read((long)(address - p.Start)); } } }
            catch(Exception e) { return Failed(address, e); }
        }

        private void WriteByte(ulong address, ulong value, ulong state)
        {
            var p = Look(address, onWrite);
            if(p == null || !ReferenceEquals(p.Methods.WriteByte, p.WriteByte)) { slow++; slowWriteByte(address, value, state); return; }
            try { lock(p.Methods.Lock) { using(bus.SetLocalContext(cpu, state)) { p.WriteByte((long)(address - p.Start), (byte)value); } } }
            catch(Exception e) { Failed(address, e); }
        }

        private void WriteWord(ulong address, ulong value, ulong state)
        {
            var p = Look(address, onWrite);
            if(p == null || !ReferenceEquals(p.Methods.WriteWord, p.WriteWord)) { slow++; slowWriteWord(address, value, state); return; }
            try { lock(p.Methods.Lock) { using(bus.SetLocalContext(cpu, state)) { p.WriteWord((long)(address - p.Start), (ushort)value); } } }
            catch(Exception e) { Failed(address, e); }
        }

        private void WriteDouble(ulong address, ulong value, ulong state)
        {
            var p = Look(address, onWrite);
            if(p == null || !ReferenceEquals(p.Methods.WriteDoubleWord, p.Write)) { slow++; slowWrite(address, value, state); return; }
            try { lock(p.Methods.Lock) { using(bus.SetLocalContext(cpu, state)) { p.Write((long)(address - p.Start), (uint)value); } } }
            catch(Exception e) { Failed(address, e); }
        }

        private ulong Failed(ulong address, Exception e)
        {
            this.Log(LogLevel.Error, "access to 0x{0:X8}: {1}", address, e);
            return 0;
        }

        // What is known about this address, or null: go the long way.
        private Place Look(ulong address, System.Collections.ICollection watchpoints)
        {
            if(!Enabled || watchpoints.Count != 0) { return null; }
            var piece = address >> 4;
            var p = places[(piece ^ piece >> 12) & (ulong)(places.Length - 1)];
            if(p.Piece != piece) { return Learn(p, piece); }
            return p.Known && (locked.Count == 0 || !locked.Contains(p.Peripheral)) ? p : null;
        }

        private Place Learn(Place p, ulong piece)
        {
            p.Piece = piece;
            p.Known = false;
            var address = piece << 4;
            // the peripherals and our own ports; not flash (its programming changes code), memory and the core's own registers
            if(!(address >= 0x40000000 && address < 0x40022000 || address >= 0x5FFF0000 && address < 0x60000000
                 || address >= 0xE0001000 && address < 0xE0002000)) { return null; }
            var first = Find(address);
            var last = Find(address + 15);
            if(first == null || last == null || first.Item1 != last.Item1 || first.Item2 != last.Item2) { return null; }
            p.Methods = first.Item1;
            p.Start = first.Item2;
            p.Peripheral = p.Methods.Peripheral;
            if(p.Peripheral is IAbsoluteAddressAware) { return null; }
            p.ReadByte = p.Methods.ReadByte; p.ReadWord = p.Methods.ReadWord; p.Read = p.Methods.ReadDoubleWord;
            p.WriteByte = p.Methods.WriteByte; p.WriteWord = p.Methods.WriteWord; p.Write = p.Methods.WriteDoubleWord;
            p.Known = true;
            return locked.Contains(p.Peripheral) ? null : p;
        }

        private Tuple<PeripheralAccessMethods, ulong> Find(ulong address)
        {
            // bool TryFindPeripheralAccessMethods(address, context, out methods, out startAddress, out offset, cpuState)
            var a = new object[] { address, cpu, null, 0ul, 0ul, null };
            if(!(bool)find.Invoke(bus, a) || a[2] == null) { return null; }
            return Tuple.Create((PeripheralAccessMethods)a[2], (ulong)a[3] - (ulong)a[4]);
        }

        private class Place
        {
            public ulong Piece = ulong.MaxValue, Start;
            public bool Known;
            public IBusPeripheral Peripheral;
            public PeripheralAccessMethods Methods;
            public BusAccess.ByteReadMethod ReadByte;
            public BusAccess.WordReadMethod ReadWord;
            public BusAccess.DoubleWordReadMethod Read;
            public BusAccess.ByteWriteMethod WriteByte;
            public BusAccess.WordWriteMethod WriteWord;
            public BusAccess.DoubleWordWriteMethod Write;
        }

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate ulong Read(ulong address, ulong state);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void Write(ulong address, ulong value, ulong state);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void Attacher(IntPtr function);

        private readonly IMachine machine;
        private readonly List<object> keep = new List<object>();      // the core calls these: they must not be collected
        private readonly Place[] places = Enumerable.Range(0, 1024).Select(_ => new Place()).ToArray();
        private Read slowReadByte, slowReadWord, slowRead;
        private Write slowWriteByte, slowWriteWord, slowWrite;
        private IBusController bus;
        private TranslationCPU cpu;
        private MethodInfo find;
        private System.Collections.ICollection onRead, onWrite;
        private ISet<IPeripheral> locked;
        private long slow;
    }
}
