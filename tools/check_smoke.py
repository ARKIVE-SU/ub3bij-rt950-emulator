#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Clean-room smoke test suite (no Renode or firmware files required).

    python tools/check_smoke.py

Verifies:
  1. Python syntax across emu/*.py and tools/*.py.
  2. Clean-room generators: make_calibration.py, make_stock_fonts.py (when a TTF is available), ft8gen.py.
  3. CPS session XOR round-trip across all 256 byte values.
  4. Bootloader CRC-16/XMODEM & frame round-trip.
  5. APRS 1200-baud AFSK AX.25 / HDLC bit-stuffing & WAV generation.
  6. Clean-room SPDX license header audit across emu/ and tools/.
  7. Audio tone/DTMF generation (tonegen.py) and analysis (wavinfo.py) round-trip.
  8. Clean-room portable bundle builder (make_bundle.py) contents & exclusion check.
  9. Declarative scenario JSON validation (emu/scenario.py --validate-only).
 10. KISS TNC framing and AX.25 UI codec round-trip (tools/kiss_probe.py).
 11. BTF firmware packer round-trip (tools/fwpack.py <-> tools/fwunpack.py).
 12. Pre-flight firmware checker static mode & HTML report (tools/preflight.py).
 13. Renode setup helper & firmware CI template (tools/setup_renode.py, tools/ci_firmware_template.yml).
 14. BK4829 trace exporter & diff tool (tools/trace_diff.py).
 15. Animated demo GIF builder (tools/make_demo_gif.py).
"""
import glob
import os
import py_compile
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CANDIDATE_TTFS = [
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def main():
    # 1. Syntax check
    py_files = sorted(
        glob.glob(os.path.join(ROOT, "emu", "*.py"))
        + glob.glob(os.path.join(ROOT, "tools", "*.py"))
        + glob.glob(os.path.join(ROOT, "examples", "*", "*.py"))
        + [os.path.join(ROOT, "rt950.py")]
    )
    assert py_files, "no Python files found"
    for fp in py_files:
        py_compile.compile(fp, doraise=True)
    print("OK  py_compile (%d files)" % len(py_files))

    # 2. Clean-room generators
    with tempfile.TemporaryDirectory() as tmp:
        blank = os.path.join(tmp, "blank.img")
        cal = os.path.join(tmp, "cal.img")
        fonts = os.path.join(tmp, "fonts.img")
        wav = os.path.join(tmp, "ft8.wav")

        # 2 MB blank SPI image (0xFF erased)
        with open(blank, "wb") as f:
            f.write(b"\xFF" * (2 * 1024 * 1024))

        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_calibration.py"), blank, cal], check=True, capture_output=True)
        cal_data = open(cal, "rb").read()
        assert len(cal_data) == 2 * 1024 * 1024 and cal_data[0x00F200] == 0x81, "unexpected calibration output"
        print("OK  make_calibration.py (2 MB, 0x00F200 gauge verified)")

        ttf = next((p for p in CANDIDATE_TTFS if os.path.exists(p)), None)
        if ttf:
            subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_stock_fonts.py"), cal, fonts, "--ttf", ttf], check=True, capture_output=True)
            font_data = open(fonts, "rb").read()
            assert any(b != 0xFF for b in font_data[0x1CCF00:0x1CCF00 + 988]), "blank 0x1CCF00 glyph"
            assert any(b != 0xFF for b in font_data[0x1D0264:0x1D0264 + 988]), "blank 0x1D0264 glyph"
            assert any(b != 0xFF for b in font_data[0x1D35C8:0x1D35C8 + 192]), "blank 0x1D35C8 glyph"
            # Check ASCII 'A' (0x41 - 0x20 = 33) across all three 1-bpp tables
            assert any(b not in (0x00, 0xFF) for b in font_data[0x15C000 + 33 * 39:0x15C000 + 34 * 39]), "blank 0x15C000 'A'"
            assert any(b not in (0x00, 0xFF) for b in font_data[0x1986C0 + 33 * 16:0x1986C0 + 34 * 16]), "blank 0x1986C0 'A'"
            assert any(b not in (0x00, 0xFF) for b in font_data[0x1C3C40 + 33 * 12:0x1C3C40 + 34 * 12]), "blank 0x1C3C40 'A'"
            print("OK  make_stock_fonts.py (all 7 tables verified, using %s)" % os.path.basename(ttf))
        else:
            print("SKIP make_stock_fonts.py (no candidate TTF found)")

        subprocess.run([sys.executable, os.path.join(ROOT, "emu", "ft8gen.py"), "CQ UB3BIJ KO85", wav, "--slots", "1"], check=True, capture_output=True)
        with open(wav, "rb") as f:
            hdr = f.read(12)
        assert len(hdr) == 12 and hdr[:4] == b"RIFF" and hdr[8:12] == b"WAVE", "bad WAV header"
        print("OK  ft8gen.py (%d B, valid RIFF/WAVE)" % os.path.getsize(wav))

    # 3. CPS XOR round-trip
    sys.path.insert(0, HERE)
    import cps_probe  # noqa: E402
    sample = bytes(range(256))
    for key in (b"BHT ", b"CO 7", b"A ES", b"\x12\x34\x56\x78"):
        enc = cps_probe.xor_block(sample, key)
        dec = cps_probe.xor_block(enc, key)
        assert dec == sample, "CPS XOR round-trip failed for key %r" % (key,)
    print("OK  cps_probe.xor_block round-trip (4 keys x 256 bytes)")

    # 4. Bootloader CRC-16/XMODEM & frame round-trip
    import flash_btf  # noqa: E402
    assert flash_btf.crc16_ccitt(b"123456789") == 0x31C3, "CRC16 mismatch"
    fr = flash_btf.build_frame(0x42, 0, b"")
    assert fr == bytes.fromhex("AA420000000055EB55"), "probe frame mismatch: %s" % fr.hex()
    cmd, st = flash_btf.parse_reply(bytes.fromhex("AA4200060000E74B55"))
    assert (cmd, st) == (0x42, 0x06), "reply parse mismatch: %s" % ((cmd, st),)
    print("OK  flash_btf CRC16 and framing vectors verified")

    # 5. APRS AX.25 / HDLC round-trip & WAV generation
    import aprsgen  # noqa: E402
    frame = aprsgen.encode_ax25_ui("UB3BIJ-7", "!5545.00N/03737.00E>Test")
    assert aprsgen.fcs_check(frame), "APRS FCS check failed"
    decoded = aprsgen.hdlc_decode(aprsgen.hdlc_encode(frame, pre_flags=4, post_flags=2))
    assert decoded == [frame], "APRS HDLC round-trip mismatch"
    # Stress bit-stuffing with consecutive 1-bits (0xFF bytes).
    stress_frame = aprsgen.encode_ax25_ui("UB3BIJ-7", "A") + b"\xFF\xFF\xFF"
    stress_decoded = aprsgen.hdlc_decode(aprsgen.hdlc_encode(stress_frame, pre_flags=3, post_flags=2))
    assert stress_decoded == [stress_frame], "APRS HDLC bit-stuffing stress round-trip failed"
    with tempfile.TemporaryDirectory() as tmp:
        aprs_wav = os.path.join(tmp, "aprs.wav")
        subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "aprsgen.py"), aprs_wav,
             "--src", "UB3BIJ-7", "--info", "!5545.00N/03737.00E>Test"],
            check=True, capture_output=True,
        )
        with open(aprs_wav, "rb") as f:
            hdr = f.read(12)
        assert len(hdr) == 12 and hdr[:4] == b"RIFF" and hdr[8:12] == b"WAVE", "bad APRS WAV header"
        assert os.path.getsize(aprs_wav) > 1000, "APRS WAV unexpectedly small"
    print("OK  aprsgen.py AX.25 FCS, HDLC bit-stuff round-trip, and WAV verified")

    # 6. SPDX license header audit
    import audit_clean  # noqa: E402
    issues = audit_clean.audit(ROOT, strict=False)
    assert not issues, "SPDX audit failed: %s" % issues
    print("OK  audit_clean.py (SPDX headers verified across emu/ and tools/)")

    # 7. Tone / DTMF generation and analysis round-trip
    import tonegen  # noqa: E402
    import wavinfo  # noqa: E402
    with tempfile.TemporaryDirectory() as tmp:
        t_wav = os.path.join(tmp, "tone1750.wav")
        d_wav = os.path.join(tmp, "dtmf.wav")
        tonegen.write_wav(t_wav, [0] * 1200 + tonegen.synth_tones([1750.0], 0.4, rate=12000) + [0] * 1200, rate=12000)
        ti = wavinfo.analyze_wav(t_wav)
        assert abs(ti["dominant_hz"] - 1750.0) <= 5.0 and len(ti["bursts"]) == 1, "tone analysis mismatch: %r" % (ti,)
        tonegen.write_wav(d_wav, [0] * 600 + tonegen.synth_dtmf("123*0#A", rate=12000) + [0] * 600, rate=12000)
        di = wavinfo.analyze_wav(d_wav)
        assert di["dtmf"] == "123*0#A", "DTMF decode mismatch: %r" % (di,)
    print("OK  tonegen.py + wavinfo.py round-trip (1750 Hz burst + DTMF '123*0#A')")

    # 8. Portable bundle builder check
    import make_bundle  # noqa: E402
    import zipfile
    with tempfile.TemporaryDirectory() as tmp:
        zpath = os.path.join(tmp, "bundle.zip")
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_bundle.py"), "--out", zpath], check=True, capture_output=True)
        with zipfile.ZipFile(zpath, "r") as zf:
            names = set(zf.namelist())
            for n in names:
                assert not n.endswith((".sh", ".bat")) or zf.getinfo(n).file_size > 100, "%s is empty" % n
        for req in ("emu/run.py", "emu/webui.py", "start.bat", "start.sh", "start-webui.bat", "start-webui.sh", "start-preflight.bat", "start-preflight.sh", "Dockerfile"):
            assert req in names, "bundle missing %s" % req
        bad = [n for n in names if n.lower().endswith((".bin", ".btf", ".ffw", ".img", ".tar.gz"))]
        assert not bad, "bundle contains forbidden binaries: %s" % bad
    print("OK  make_bundle.py (%d clean files, 0 binaries)" % len(names))

    # 9. Scenario JSON validation
    scen_files = sorted(glob.glob(os.path.join(ROOT, "tests", "scenarios", "*.json")))
    assert scen_files, "no scenario JSON files found"
    for sf in scen_files:
        subprocess.run([sys.executable, os.path.join(ROOT, "emu", "scenario.py"), sf, "--validate-only"],
                       check=True, capture_output=True)
    print("OK  scenario.py schema validation (%d scenarios)" % len(scen_files))

    # 10. KISS TNC framing and AX.25 UI codec round-trip
    import kiss_probe  # noqa: E402
    all_bytes = bytes(range(256))
    stream = kiss_probe.kiss_encode(all_bytes, cmd=0x00) + kiss_probe.kiss_encode(b"hi", cmd=0x01)
    dec_frames = kiss_probe.kiss_decode_stream(stream)
    assert dec_frames == [(0x00, all_bytes), (0x01, b"hi")], "KISS round-trip mismatch"
    ax = kiss_probe.encode_ax25_ui_nofcs("UB3BIJ-7", "!5545.00N/03737.00E>KISS test", dst="APZ950", path="WIDE1-1,WIDE2-1")
    ax_dec = kiss_probe.decode_ax25_ui_nofcs(ax)
    assert ax_dec and ax_dec["tnc2"] == "UB3BIJ-7>APZ950,WIDE1-1,WIDE2-1:!5545.00N/03737.00E>KISS test", (
        "AX.25 decode mismatch: %r" % (ax_dec,))
    print("OK  kiss_probe.py KISS escaping (256 bytes, multi-frame) & AX.25 UI round-trip")

    # 11. BTF packer round-trip
    import struct
    import fwpack  # noqa: E402
    import fwunpack  # noqa: E402
    synth = bytearray(4096)
    struct.pack_into("<II", synth, 0, 0x20018000, 0x08003801)
    for off in range(0x800, 4096):
        synth[off] = off & 0xFF
    synth_bytes = bytes(synth)
    expected = (
        synth_bytes[:0x3E0] + b"RT-950      "
        + synth_bytes[0x3EC:0x7E0] + b"RT-950      "
        + synth_bytes[0x7EC:]
    )
    for key in (b"\x00" * 16, bytes(range(16)), bytes.fromhex("A55A01FE123456789ABCDEF000FF55AA")):
        btf = fwpack.image_to_btf(synth_bytes, key=key, stamp_tag=True)
        unpacked, got_key = fwunpack.btf_to_image(btf)
        assert got_key == key and unpacked == expected, "BTF round-trip failed for key %s" % key.hex()
        assert fwunpack.describe(unpacked)["problems"] == [], "BTF header check failed"
    print("OK  fwpack.py <-> fwunpack.py round-trip (3 keys x 4096 bytes)")

    # BARA's second file: in its place, and refused when damaged or made for another firmware
    import struct
    import zlib
    fw, body = bytes(range(1, 251)) * 40, b"second file " * 100
    head = struct.pack("<4sHBBIIIII", b"BEXT", 1, 0, 0, 0x080A8800, len(body), zlib.crc32(body), zlib.crc32(fw + b"\xff" * 8), 0xFFFFFFFF)
    pack = (head + struct.pack("<I", zlib.crc32(head))).ljust(0x800, b"\xff") + body
    whole = fwunpack.add_pack(fw + b"\xff" * 24, pack)
    assert whole[0x080A8800 - 0x08003000:] == body and whole.startswith(fw), "the second file is not in its place"
    assert fwunpack.add_pack(whole, pack) == whole, "adding it twice changes the image"
    for f, p in ((fw + b"x", pack), (fw, pack[:-4]), (fw, pack[:8] + b"\0" + pack[9:])):
        try:
            fwunpack.add_pack(f, p)
        except ValueError:
            continue
        raise AssertionError("a wrong second file was taken")
    print("OK  BARA's second file (.ext.bin): placed, 3 wrong ones refused")

    # 12. Pre-flight checker (static mode + HTML report)
    import preflight  # noqa: E402
    good_btf = fwpack.image_to_btf(synth_bytes, stamp_tag=True)
    rep_ok = preflight.check_firmware(good_btf, "good.btf", static_only=True)
    assert rep_ok["verdict"] == "PASS" and rep_ok["fails"] == 0, "expected PASS, got %r" % (rep_ok,)
    html_ok = preflight.render_html(rep_ok)
    assert "PASS" in html_ok and rep_ok["sha256"] in html_ok, "invalid preflight HTML"

    bad_btf = fwpack.image_to_btf(synth_bytes, stamp_tag=False)
    rep_bad = preflight.check_firmware(bad_btf, "bad.btf", static_only=True)
    assert rep_bad["verdict"] == "FAIL" and rep_bad["fails"] >= 1, "expected FAIL, got %r" % (rep_bad,)
    print("OK  preflight.py static PASS/FAIL & standalone HTML report verified")

    # 13. Renode setup helper & firmware CI template
    import setup_renode  # noqa: E402
    for plat in ("windows", "linux", "linux-arm64"):
        u = setup_renode.release_url(plat)
        assert u.startswith("https://github.com/renode/renode/releases/download/v1.17.1/"), "bad URL: %s" % u
    ci_tpl = os.path.join(ROOT, "tools", "ci_firmware_template.yml")
    assert os.path.isfile(ci_tpl), "missing tools/ci_firmware_template.yml"
    ci_txt = open(ci_tpl, "r", encoding="utf-8").read()
    assert "setup_renode.py" in ci_txt and "preflight.py" in ci_txt, "incomplete CI template"
    print("OK  setup_renode.py URLs & ci_firmware_template.yml verified")

    # 14. BK4829 trace exporter & diff tool
    import json
    import trace_diff  # noqa: E402
    with tempfile.TemporaryDirectory() as tmp:
        rlog = os.path.join(tmp, "renode.log")
        csvp = os.path.join(tmp, "trace.csv")
        jsnp = os.path.join(tmp, "trace_mut.json")
        open(rlog, "w", encoding="utf-8").write(
            "[00:00:01.0] [INFO] bk0: BK write 0x37 = 0x9D1F\n"
            "[00:00:01.1] [INFO] bk0: BK read  0x00 = 0x4829\n"
            "[00:00:01.2] [INFO] bk1: BK write 0x30 = 0xBFF1\n"
        )
        ev_a = trace_diff.load_trace(rlog, writes_only=True)
        assert len(ev_a) == 2, "unexpected event count: %r" % (ev_a,)
        trace_diff.export_csv(ev_a, csvp)
        ev_b = trace_diff.load_trace(csvp, writes_only=True)
        assert trace_diff.compare_traces(ev_a, ev_b)["identical"], "CSV round-trip mismatch"
        mut = [
            {"chip": "bk0", "op": "write", "reg": "0x37", "value": "0x9F1F"},
            {"chip": "bk1", "op": "write", "reg": "0x30", "value": "0xBFF1"},
        ]
        open(jsnp, "w", encoding="utf-8").write(json.dumps(mut))
        ev_m = trace_diff.load_trace(jsnp, writes_only=True)
        df = trace_diff.compare_traces(ev_a, ev_m)
        assert not df["identical"] and len(df["register_diffs"]) == 1, "expected 1 reg diff: %r" % (df,)
        ev_ai = trace_diff.load_trace(rlog, writes_only=True, ignore_regs={0x37})
        ev_mi = trace_diff.load_trace(jsnp, writes_only=True, ignore_regs={0x37})
        assert trace_diff.compare_traces(ev_ai, ev_mi)["identical"], "ignore_regs failed"
    print("OK  trace_diff.py Renode/CSV/JSON round-trip, diff & ignore-regs verified")

    # 15. Animated demo GIF builder
    from PIL import Image
    import make_demo_gif  # noqa: E402
    with tempfile.TemporaryDirectory() as tmp:
        gifp = os.path.join(tmp, "demo.gif")
        f1 = Image.new("RGB", (64, 64), (10, 20, 40))
        f2 = Image.new("RGB", (64, 64), (40, 120, 60))
        make_demo_gif.build_gif([f1, f2], gifp, duration_ms=500, labels=["A", "B"])
        with open(gifp, "rb") as f:
            ghdr = f.read(6)
        assert ghdr in (b"GIF89a", b"GIF87a") and os.path.getsize(gifp) > 50, "bad GIF output"
    print("OK  make_demo_gif.py (valid GIF89a, 2 captioned frames)")

    # 16. caltrace TraceReads parsing & hw_lint missing-bootloader guard
    import caltrace  # noqa: E402
    import hw_lint  # noqa: E402
    import run as emu_run  # noqa: E402
    with tempfile.TemporaryDirectory() as tmp:
        clog = os.path.join(tmp, "renode.log")
        open(clog, "w", encoding="utf-8").write(
            "[00:00:01.0000] [INFO] spi2.spiFlash: W25Q: read 0x00F230 +16\n"
            "[00:00:01.0010] [INFO] bk0: BK write 0x37 = 0x9F1F\n"
        )
        c_writes, c_addrs, c_ranges = caltrace.parse_renode_log(clog, 0xF000, 0x300)
        assert len(c_writes) == 1 and c_writes[0] == ("bk0", 0x37, 0x9F1F), c_writes
        assert len(c_addrs) == 16 and c_ranges == [(0xF230, 16)], (len(c_addrs), c_ranges)

        dummy_bin = os.path.join(tmp, "mcu.bin")
        open(dummy_bin, "wb").write(b"\x00" * 0x810)
        old_bl = emu_run.BOOTLOADER
        try:
            emu_run.BOOTLOADER = os.path.join(tmp, "does_not_exist.bin")
            res = hw_lint.lint(dummy_bin, boot=True, name="smoke-nobl")
            assert res["fails"] >= 1, res
            assert any(c["level"] == "FAIL" and c["check"] == "bootloader" for c in res["checks"]), res
        finally:
            emu_run.BOOTLOADER = old_bl
    print("OK  caltrace.py TraceReads parser & hw_lint.py missing-bootloader guard verified")

    # 17. SPI flash inspector/diff & aprs_stream schema validation
    import make_calibration as _mkcal  # noqa: E402
    import scenario as _scen  # noqa: E402
    import spi_inspect  # noqa: E402
    base_spi = bytearray(b"\xFF" * (2 * 1024 * 1024))
    cal_sec = _mkcal.sector()
    base_spi[_mkcal.CAL:_mkcal.CAL + 0x1000] = cal_sec
    runs = spi_inspect.scan_runs(bytes(base_spi))
    assert len(runs) == 1 and runs[0]["start"] == 0x00F000, runs
    assert "Calibration / battery gauge" in runs[0]["labels"], runs[0]
    mod_spi = bytearray(base_spi)
    mod_spi[0x00F204] ^= 0x55
    mod_spi[0x00F205] ^= 0xAA
    sdiff = spi_inspect.diff_images(bytes(base_spi), bytes(mod_spi))
    assert not sdiff["identical"] and sdiff["changed_bytes"] == 2, sdiff
    assert sdiff["changed_sectors"] == [0x00F000] and len(sdiff["hunks"]) == 1 and sdiff["hunks"][0]["offset"] == 0x00F204, sdiff
    hd = spi_inspect.format_hexdump(bytes(base_spi), 0x00F200, 32)
    assert "0000F200:" in hd and "0000F210:" in hd, hd
    aprs_errs = _scen.validate_scenario({
        "name": "aprs and spi_dump schema test",
        "steps": [
            {"op": "aprs_stream", "src": "UB3BIJ-7", "info": "!5545.00N/03737.00E>Test"},
            {"op": "spi_dump", "out": "after.img"},
        ],
    })
    assert not aprs_errs, aprs_errs
    print("OK  spi_inspect.py map/diff/hexdump & aprs_stream/spi_dump schema verified")

    # The channel table: every kind of tone, shift and mode survives CSV -> record -> CSV, and bad input is refused
    import channels  # noqa: E402
    table = [{"Location": n, "Name": "CH%d" % n, "Frequency": "145.6", "Duplex": d, "Offset": o, "Tone": t, "rToneFreq": "88.5",
              "cToneFreq": "123.0", "DtcsCode": "023", "DtcsPolarity": "NR", "RxDtcsCode": "754", "CrossMode": x, "Mode": m,
              "Skip": k, "Power": p}
             for n, (d, o, t, x, m, k, p) in enumerate([
                 ("", "", "", "", "FM", "", "High"), ("-", "0.6", "Tone", "", "NFM", "S", "Low"),
                 ("split", "438.1", "TSQL", "", "AM", "", "Medium"), ("off", "", "DTCS", "", "FM", "", "High"),
                 ("+", "1.6", "Cross", "Tone->DTCS", "FM", "", "High"), ("", "", "Cross", "DTCS->", "NFM", "", "High"),
                 ("", "", "Cross", "->Tone", "NFM", "", "High")], 1)]
    for row in table:
        rec = channels.to_record(row, channels.EMPTY)
        again = channels.to_row(row["Location"], rec)
        assert channels.to_record(again, channels.EMPTY) == rec, row
        assert all(again[c] == row[c] for c in ("Duplex", "Tone", "Mode", "Skip", "Power", "Name")), (row, again)
    assert channels.offset(280) == 0x22E0 and channels.offset(285) == 0x2300 and channels.offset(960) == 0x7760
    for bad in ({"Mode": "DMR"}, {"Frequency": "1456"}, {"Tone": "DTCS", "DtcsCode": "024"}):
        try:
            channels.to_record(dict(table[0], **bad), channels.EMPTY)
        except ValueError:
            continue
        raise AssertionError("channels.py took %r" % bad)
    print("OK  channels.py: CSV <-> stock channel records")

    # Writing channels to a pretend radio that erases like stock (first block of a sector erases it, the rest only
    # clears bits), with the link dropped at different blocks: the result is right and the neighbours stay
    import asyncio
    import contextlib
    import io
    import ble_backup  # noqa: E402

    class PretendRadio:
        def __init__(self, flash, cut):
            self.flash, self.cut, self.buf, self.writes = flash, cut, bytearray(), 0

        async def open(self, timeout):
            pass

        async def send(self, x):
            if x[:1] == b"R":
                at = x[1] << 8 | x[2]
                self.buf[:] = x[:4] + ble_backup.unmask(self.flash[at:at + 128])

        async def take(self, n, timeout):
            return bytes(self.buf[:n])

        async def ack(self, x, timeout):
            self.writes += 1
            if self.writes == self.cut:
                raise OSError("link dropped")
            at, data = x[1] << 8 | x[2], ble_backup.unmask(x[4:])
            if at % 4096 == 0:
                self.flash[at:at + 4096] = b"\xff" * 4096
            self.flash[at:at + 128] = bytes(p & q for p, q in zip(self.flash[at:at + 128], data))

    old_file = bytearray(b"\xff" * channels.SIZE)
    for n in (1, 2, 200, 280, 285, 960):
        old_file[channels.offset(n):channels.offset(n) + 32] = channels.to_record(table[n % 7], channels.EMPTY)
    new_file = bytearray(old_file)
    new_file[channels.offset(280):channels.offset(280) + 32] = channels.to_record(table[3], channels.EMPTY)
    new_file[channels.offset(960):channels.offset(960) + 32] = channels.EMPTY
    for cut in (0, 1, 2, 9, 33, 64):
        flash = bytearray(old_file[:0x2300] + b"\x44" * 128 + old_file[0x2300:0x7B80] + b"\x77" * 0x400)
        want = bytes(new_file[:0x2300] + b"\x44" * 128 + new_file[0x2300:0x7B80] + b"\x77" * 0x400)
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            plan = os.path.join(td, "new.bin.plan")
            for c in (cut, 0):
                try:
                    asyncio.run(channels.put(PretendRadio(flash, c), bytes(old_file), bytes(new_file), plan))
                    break
                except OSError:
                    assert os.path.exists(plan)
            assert bytes(flash) == want and not os.path.exists(plan), cut
    # The start page's table: open -> save gives the same file, also through a CSV as Russian Excel writes it
    import base64
    import json
    sys.path.insert(0, os.path.join(ROOT, "emu"))
    import channels_page  # noqa: E402
    shown = channels_page.handle("/channels/open", bytes(old_file))["rows"]
    excel = channels.csv_text(shown).replace(",", ";").replace(".", ",").encode("cp1251")
    for rows in (shown, channels_page.handle("/channels/csv-in", excel)["rows"]):
        body = json.dumps({"rows": rows, "backup": base64.b64encode(old_file).decode()}).encode()
        assert base64.b64decode(channels_page.handle("/channels/save", body)["file"]) == old_file
    head = "Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq\n"
    rows = channels.parse_csv((head + "0,A,145.6,-,-0.6,,,\n1,B,145.6,,-0.6,,,\n2,C,145.6,off,145.0,,,\n3,D,145.6,off,0,,,\n").encode())
    recs = [channels.to_record(r, channels.EMPTY) for r in rows]
    assert [r["Location"] for r in rows] == ["1", "2", "3", "4"]
    assert ["%.1f" % channels.get_freq(r[4:8]) for r in recs] == ["145.0", "145.0", "145.0", "145.6"]
    for r in recs:
        assert channels.to_record(channels.to_row(1, r), channels.EMPTY) == r
    print("OK  channels_page.py: open, CSV and save")
    import backup_flash
    import binascii
    image = backup_flash.put(b"\xff" * (4 << 20), bytes(old_file))
    assert channels.get_freq(image[channels.offset(1):][:4]) == channels.get_freq(old_file[channels.offset(1):][:4])
    full = bytes(i % 251 for i in range(channels.SIZE))
    image = backup_flash.put(b"\xff" * (4 << 20), full)
    assert image[0x2380:0x7C00] == full[0x2300:0x7B80] and image[0xA000:0xD300] == full[0x7C80:0xAF80]
    assert image[0x8000] == 0xFE and image[0x80D2:0x80D4] == binascii.crc_hqx(full[0x7B80:0x7BE0], 0).to_bytes(2, "little")
    print("OK  backup_flash.py: a backup in the emulator's flash")
    # A radio's calibration replaces the made-up one, never another radio's
    import make_calibration
    import start
    work = start.WORK
    with tempfile.TemporaryDirectory() as t:
        start.WORK, spi, cal = t, os.path.join(t, "spi.img"), bytes(range(1, 129)) * 64
        os.makedirs(os.path.join(t, "fw1"))
        assert start.given_firmware(os.path.join(t, "fw1", "mcu.bin")) == "fw1"      # unpacked before: as it is
        os.mkdir(os.path.join(t, "radio-backups"))
        with open(os.path.join(t, "radio-backups", "r.bin.cal"), "wb") as f:
            f.write(cal)
        for before, after in ((make_calibration.sector(), cal[:0x1000]), (b"\xff" * 0x1000, cal[:0x1000]), (b"\x07" * 0x1000, b"\x07" * 0x1000)):
            with open(spi, "wb") as f:
                f.write(b"\xff" * 0xF000 + before)
            start.own_calibration(spi)
            with open(spi, "rb") as f:
                assert f.read()[0xF000:] == after
    start.WORK = work
    print("OK  start.py: the radio's own calibration")
    import hw_lint
    assert hw_lint.ptt_shot("a/screen.png") == "a/screen_ptt.png"
    log = """[1] [WARNING] sysbus: [cpu: 0x80F7412] WriteDoubleWord to non existing peripheral at 0x40013434, value 0x540.
[1] [WARNING] sysbus: [cpu: 0x80F7412] ReadDoubleWord from non existing peripheral at 0x70A00000.
[1] [WARNING] afio: Unhandled write to offset 0x4. Unhandled bits: [25] when writing value 0x2"""
    assert hw_lint.unhandled_accesses(log) == (["0x70A00000"], ["0x40013434", "afio+0x4"])
    print("OK  hw_lint.py: a missing address is told from one the emulator leaves out")
    print("OK  channels.py: writing survives a dropped link and leaves the neighbours alone")

    # 18. Visual LCD screenshot diff tool
    import screen_diff  # noqa: E402
    img1 = Image.new("RGB", (64, 64), (16, 24, 32))
    img2 = img1.copy()
    eq = screen_diff.compare_images(img1, img2)
    assert eq["identical"] and eq["changed_pixels"] == 0 and eq["bbox"] is None, eq
    for yy in range(12, 16):
        for xx in range(10, 14):
            img2.putpixel((xx, yy), (255, 255, 255))
    with tempfile.TemporaryDirectory() as tmp:
        out_png = os.path.join(tmp, "diff.png")
        dres = screen_diff.render_diff(img1, img2, out_png)
        assert not dres["identical"] and dres["changed_pixels"] == 16, dres
        assert dres["bbox"] == [10, 12, 14, 16], dres
        assert "lcd WatchRect 10 12 13 15" in dres["watch_rect"], dres
        assert os.path.isfile(out_png), "missing diff.png"
        assert Image.open(out_png).size == (64 * 3 + 16, 64 + 24), Image.open(out_png).size
    print("OK  screen_diff.py pixel count, bbox, WatchRect & 3-panel PNG verified")

    # 19. fwunpack.py --inspect --json & assert_screen_matches schema
    import fwpack as _fwpack  # noqa: E402
    assert not _scen.validate_scenario({
        "name": "screen match schema",
        "steps": [{"op": "assert_screen_matches", "ref": "tests/reference/stock.png", "max_diff_pct": 0.0}],
    })
    with tempfile.TemporaryDirectory() as tmp:
        raw_ok = bytearray(4096)
        struct.pack_into("<II", raw_ok, 0, 0x20018000, 0x08003801)
        raw_ok[0x3E0:0x3EC] = b"RT-950      "
        raw_ok[0x7E0:0x7EC] = b"RT-950      "
        btf_p = os.path.join(tmp, "ok.btf")
        open(btf_p, "wb").write(_fwpack.image_to_btf(bytes(raw_ok), bytes(range(16))))
        p_ok = subprocess.run([sys.executable, os.path.join(HERE, "fwunpack.py"), btf_p, "--inspect", "--json"],
                              capture_output=True, text=True)
        assert p_ok.returncode == 0, p_ok.stdout + p_ok.stderr
        info_ok = json.loads(p_ok.stdout)
        assert info_ok["format"] == "btf" and info_ok["image"]["problems"] == [], info_ok

        raw_bad = bytearray(raw_ok)
        raw_bad[0x7E0:0x7EC] = b"\xFF" * 12
        bin_p = os.path.join(tmp, "bad.bin")
        open(bin_p, "wb").write(raw_bad)
        p_bad = subprocess.run([sys.executable, os.path.join(HERE, "fwunpack.py"), bin_p, "--inspect", "--json"],
                               capture_output=True, text=True)
        assert p_bad.returncode == 1, p_bad.stdout + p_bad.stderr
        info_bad = json.loads(p_bad.stdout)
        assert info_bad["format"] == "bin" and any("0x7E0" in x for x in info_bad["image"]["problems"]), info_bad
    print("OK  fwunpack.py --inspect --json & assert_screen_matches schema verified")

    # 20. Unified CLI launcher (rt950.py)
    cli = os.path.join(ROOT, "rt950.py")
    p_h = subprocess.run([sys.executable, cli, "--help"], capture_output=True, text=True)
    assert p_h.returncode == 0 and "webui" in p_h.stdout and "inspect" in p_h.stdout and "diff" in p_h.stdout, p_h.stdout
    p_s = subprocess.run([sys.executable, cli, "setup", "--url-only"], capture_output=True, text=True)
    assert p_s.returncode == 0 and "renode" in p_s.stdout.lower(), p_s.stdout + p_s.stderr
    p_u = subprocess.run([sys.executable, cli, "nonexistent_cmd"], capture_output=True, text=True)
    assert p_u.returncode == 2, (p_u.returncode, p_u.stdout, p_u.stderr)
    print("OK  rt950.py unified CLI (--help, setup --url-only, unknown rc=2) verified")

    # 21. Cortex-M4 crash / HardFault decoder
    import crash_report  # noqa: E402
    assert crash_report.decode_icsr(3)["exception"] == "HardFault" and crash_report.decode_icsr(3)["in_fault"]
    assert crash_report.decode_icsr(0)["exception"] == "Thread" and not crash_report.decode_icsr(0)["in_fault"]
    cflags = crash_report.decode_cfsr((1 << 16) | (1 << 9) | (1 << 15))
    assert cflags == ["PRECISERR", "BFARVALID", "UNDEFINSTR"], cflags
    assert crash_report.decode_hfsr(1 << 30) == ["FORCED"]
    assert "crash" in p_h.stdout, p_h.stdout
    print("OK  crash_report.py ICSR/CFSR/HFSR decoders & rt950.py crash verified")

    # 22. link_radios helpers
    import link_radios  # noqa: E402
    assert link_radios.parse_radio_full("TX 146520000 88.5") == (True, 146520000, 88.5)
    assert link_radios.parse_radio_full("RX") == (False, 0, 0.0)
    assert link_radios.parse_level_dbm("-73.5") == -73.5
    u = link_radios.expand_uart_lines(["0.5|rx"])
    assert len(u) == 3 and u[0][0] == 0.5 and u[-1][1].endswith("13"), u
    print("OK  link_radios.py parsers & UART line expander verified")

    # 23. Stage 34: FSK relay flag, ADC1 temperature & battery charge schema
    p_lr = subprocess.run([sys.executable, os.path.join(ROOT, "emu", "link_radios.py"), "--help"],
                          capture_output=True, text=True)
    assert p_lr.returncode == 0 and "--no-fsk" in p_lr.stdout, p_lr.stdout + p_lr.stderr
    s34_errs = _scen.validate_scenario({
        "name": "adc temp and charge schema test",
        "steps": [
            {"op": "adc_temp", "celsius": 65.0},
            {"op": "assert_temp", "min_c": 64.9, "max_c": 65.1, "contains": "0x61D"},
            {"op": "battery_dynamic", "enable": True, "base_mv": 7000, "charge": True,
             "charge_mv_per_sec": 500, "max_mv": 8400},
            {"op": "assert_battery", "min_mv": 7000, "max_mv": 8400, "contains": "chg=on"},
        ],
    })
    assert not s34_errs, s34_errs
    print("OK  link_radios.py --no-fsk & ADC1 temp/charge scenario schema verified")

    # 24. Stage 35: Web UI ScenarioRecorder export & validation
    import webui as _webui  # noqa: E402
    rec = _webui.ScenarioRecorder()
    rec.start(1.0, "smoke_rec")
    rec.record(1.25, {"op": "press", "key": "MENU", "ms": 150})
    rec.record(1.5, {"op": "hold", "key": "PTT", "down": True})
    rec.record(1.8, {"op": "signal", "mhz": 146.52, "dbm": -73.0, "ctcss_hz": 0.0})
    rec.record(2.0, {"op": "adc_temp", "celsius": 55.0})
    rec.record(2.2, {"op": "battery_dynamic", "enable": True, "base_mv": 7200, "charge": True, "charge_mv_per_sec": 300})
    rec.record(2.6, {"op": "hold", "key": "PTT", "down": False})
    rec.stop(2.9)
    rec_doc = rec.to_dict()
    assert rec.status() == {"recording": False, "steps": len(rec_doc["steps"])}, rec.status()
    assert not _scen.validate_scenario(rec_doc), _scen.validate_scenario(rec_doc)
    assert any(s["op"] == "run_for" for s in rec_doc["steps"]), rec_doc
    print("OK  webui.ScenarioRecorder delta run_for & schema validation verified")

    # 25. Stage 36: who_drew pixel/rect tracer parser & aggregation
    import who_drew  # noqa: E402
    assert who_drew.parse_rect("20,210,219,263", "") == (20, 210, 219, 263)
    assert who_drew.parse_rect("", "100,230") == (100, 230, 100, 230)
    wl = who_drew.parse_watch_line("00:00:00.1234000 100,230 colour 0x03E0 pc 0x08003456 lr 0x08003789")
    assert wl and wl["x"] == 100 and wl["y"] == 230 and wl["colour"] == "0x03E0" and wl["pc"] == 0x08003456, wl
    with tempfile.TemporaryDirectory() as tmp:
        wf = os.path.join(tmp, "watch.txt")
        open(wf, "w", encoding="utf-8").write(
            "00:00:00.1000000 20,210 colour 0x03E0 pc 0x08003456 lr 0x08003789\n"
            "00:00:00.1001000 21,210 colour 0x03E0 pc 0x08003456 lr 0x08003789\n"
            "00:00:00.2000000 74,224 colour 0xFFFF pc 0x08003500 lr 0x08003789\n"
        )
        wrep = who_drew.analyze_watch_file(wf, top=5)
        assert wrep["total_hits"] == 3 and wrep["unique_callsites"] == 2, wrep
        assert wrep["callsites"][0]["hits"] == 2 and wrep["callsites"][0]["bbox"] == [20, 210, 21, 210], wrep
    assert "who-drew" in p_h.stdout, p_h.stdout
    print("OK  who_drew.py rect/pixel parsers, aggregation & rt950.py who-drew verified")

    # Names used but defined nowhere fail only when that line runs: two MCP tools were broken so
    import builtins
    import symtable

    def lost_names(path):
        with open(path, encoding="utf-8") as fh:
            top = symtable.symtable(fh.read(), path, "exec")
        known = {x.get_name() for x in top.get_symbols() if x.is_assigned() or x.is_imported() or x.is_namespace()}
        known |= set(dir(builtins)) | {"__file__", "__name__", "__doc__"}
        lost, todo = set(), [top]
        while todo:
            t = todo.pop()
            todo += t.get_children()
            known |= {x.get_name() for x in t.get_symbols() if x.is_declared_global() and x.is_assigned()}
            lost |= {x.get_name() for x in t.get_symbols() if x.is_global() and x.is_referenced()}
        return lost - known

    for sub in ("", "emu", "tools", "examples/hello-rt950"):
        folder = os.path.join(ROOT, sub)
        for name in sorted(os.listdir(folder)):
            if name.endswith(".py"):
                lost = lost_names(os.path.join(folder, name))
                assert not lost, "%s/%s uses undefined names: %s" % (sub, name, sorted(lost))
    print("OK  no program uses a name that is defined nowhere")

    # Measuring tool, several monitor commands in one line, the main-loop finder
    import metrics
    import run
    import webui
    knows = metrics.acted_on()
    assert {"00", "30", "38", "67"} <= knows["BK4829"] and "1D" not in knows["BK4829"], sorted(knows["BK4829"])
    assert {"11", "21", "29", "2C", "3A"} <= knows["display"] and "E0" not in knows["display"]
    assert "wdt" not in metrics.plain_memory()

    class Line(webui.Monitor):
        def __init__(self, answer):
            self.answer = answer

        def do(self, line):
            self.line = line
            return self.answer

    m = Line("1\n~~\n\n~~\n\"RX\"\n")
    assert m.do_many(["a", "b", "c"]) == ["1", "", "RX"] and m.line.count(";") == 4
    try:
        Line("1\n~~\nNo such command").do_many(["a", "b", "c"])
        raise SystemExit("do_many hid a failed command")
    except RuntimeError:
        pass
    assert run.main_loop(b"\x00\xbf" * 400) is None
    # fifteen calls in a row, a few bytes into the image, all to the function after them
    calls = b"\x00\xbf" * 3 + b"".join(struct.pack("<HH", 0xF000, 0xF800 | (15 - i) * 2) for i in range(15)) + b"\x70\x47" * 40
    assert run.main_loop(calls) == 6, run.main_loop(calls)
    print("OK  metrics.py, Monitor.do_many and the main-loop finder")

    # The problem report: says what is needed, gives away nothing of this computer; new versions: the right files
    import io
    import json
    import zipfile
    import new_versions
    import report
    with tempfile.TemporaryDirectory() as tmp:
        fw = os.path.join(tmp, "some-firmware")
        os.makedirs(fw)
        for name, data in (("mcu.bin", b"\1\2\3"), ("spi.img", b"SECRETMEMORY")):
            with open(os.path.join(fw, name), "wb") as fh:
                fh.write(data)
        home = os.path.expanduser("~")
        with open(os.path.join(fw, "renode.log"), "w", encoding="utf-8") as fh:
            fh.write("[1] [INFO] x\n" + "".join("[%d] [WARNING] cpu: lost 0x%X in %s\n" % (i, i, os.path.join(home, "f.bin")) for i in range(5)))
        zipped = report.make("no sound in " + home, os.path.join(fw, "mcu.bin"), os.path.join(fw, "spi.img"), b"PNG",
                             [{"op": "gps_fix", "lat": 55.7558, "lon": 37.6173, "alt": 1.0}], [("radio", "RX")], None, os.path.join(fw, "renode.log"))
        with zipfile.ZipFile(io.BytesIO(zipped)) as z:
            assert sorted(z.namelist()) == ["log.txt", "report.txt", "screen.png", "steps.json"], z.namelist()
            text = {n: z.read(n).decode("utf-8") for n in z.namelist()}
        whole = "".join(text.values())
        assert home not in whole and home.replace("\\", "/") not in whole and "SECRET" not in whole and "55.7" not in whole, whole
        assert "some-firmware, 3 bytes" in text["report.txt"] and run.VERSION in text["report.txt"] and "(5 times)" in text["log.txt"], whole
        assert json.loads(text["steps.json"])["steps"][0]["lat"] == 56.0
    rels = {"r/r": [{"tag_name": "v2", "published_at": "2026-02-02T", "assets": [{"name": "app.exe", "browser_download_url": "-"}]},
                    {"tag_name": "v1", "published_at": "2026-01-01T", "assets": [{"name": n, "browser_download_url": n} for n in ("fw-1.btf", "SHA256SUMS")]}]}
    assert new_versions.newest("r/r", r"fw-\d\.btf", rels) == ("v1", "2026-01-01", {"fw-1.btf": "fw-1.btf"}, "SHA256SUMS")
    print("OK  report.py keeps private things out; new_versions.py picks the release with a firmware")

    # CEC Dock packages: the room they take, what the firmware sees, repeats, removal, other people's data in the area
    import zlib
    import cec_apps

    def cpk(name, size, settings=0, data_kb=0, kind=0):
        d = bytearray(b"\x55" * size)
        struct.pack_into("<4sHHII", d, 0, b"CPK1", 1, 1, size, 0)
        d[16:120] = name.encode().ljust(16, b"\0") + b"1.0".ljust(8, b"\0") + bytes(80)
        struct.pack_into("<HHHH", d, 120, kind, 1, settings, data_kb)
        struct.pack_into("<I", d, 12, zlib.crc32(d))
        return bytes(d)

    flash = bytearray(b"\xff" * (4 << 20))
    flash[0x0D9000:0x0D9100] = b"other" * 51 + b"!"          # left by another firmware: would hide the area
    at, p = cec_apps.add(flash, cpk("Skin", 0x11001, settings=8, data_kb=1, kind=1))
    assert p["room"] == 0x14000 and p["kind"] == "skin", p
    for n in range(12):
        cec_apps.add(flash, cpk("App %d" % n, 0x5000 + n * 0x1000))
    names = [q["name"] for _, q in cec_apps.installed(flash)]
    assert sorted(names) == sorted(["Skin"] + ["App %d" % n for n in range(12)]), names
    spans = sorted((x, x + q["room"]) for x, q in cec_apps.installed(flash))
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), spans
    assert all(any(s <= x and y <= s + n for s, n in cec_apps.AREAS) for x, y in spans), spans
    free = sum(n for _, n in cec_apps.gaps(flash))
    assert free + sum(b - a for a, b in spans) == sum(n for _, n in cec_apps.AREAS)
    cec_apps.add(flash, cpk("App 3", 0x5000 + 3 * 0x1000))   # again: takes the place of itself
    assert len(cec_apps.installed(flash)) == 13 and sum(n for _, n in cec_apps.gaps(flash)) == free
    assert cec_apps.remove(flash, "app 3") == 1 and cec_apps.remove(flash, "app 3") == 0
    was = bytes(flash)
    for wrong in (b"CPK1" + bytes(300), cpk("X", 0x3000)[:-1], cpk("X", 0x3000)[:-1] + b"\0", b"PK", cpk("Big", 0x20000, data_kb=1000)):
        try:
            cec_apps.add(flash, wrong)
            raise SystemExit("a wrong package was installed")
        except ValueError:
            assert bytes(flash) == was, "a refused package changed the image"
    # disk0, its file area: sectors as the firmware writes them, replacing, removing, no room
    text = bytes(range(256)) * 40                            # 10240 bytes: three sectors
    cec_apps.put_file(flash, "fmlist.db", text)
    head = bytes(flash[0x39B000:0x39B040])
    assert head[:16] == bytes.fromhex("46540100 0000ffff 00280000 0d000000".replace(" ", "")) and head[0x16:0x22] == b"\1\0fmlist.db\0", head.hex()
    assert flash[0x39C000:0x39C008] == bytes.fromhex("465401000100ffff") and flash[0x39D000:0x39D006] == bytes.fromhex("465401000200")
    cec_apps.put_file(flash, "books/a.ebk", b"x" * 4032)
    assert cec_apps.read_file(flash, "fmlist.db") == text and cec_apps.read_file(flash, "books/a.ebk") == b"x" * 4032
    room = cec_apps.disk_free(flash)
    cec_apps.put_file(flash, "fmlist.db", text[:100])
    f = cec_apps.files(flash)
    assert cec_apps.read_file(flash, "fmlist.db") == text[:100] and f["fmlist.db"]["type"] == 13 and f["books/a.ebk"]["type"] == 2 and len(f) == 2
    assert cec_apps.disk_free(flash) == room + 2 * 4032
    was = bytes(flash)
    for n, d in (("much.bin", bytes(room + 3 * 4032)), ("", b"1"), ("a" * 28, b"1"), ("../x", b"1"), ("empty", b""), ("кот", b"1")):
        try:
            cec_apps.put_file(flash, n, d)
            raise SystemExit("disk0 took %r" % n)
        except ValueError:
            assert bytes(flash) == was
    cec_apps.put_file(flash, "much.bin", bytes(cec_apps.disk_free(flash)))       # to the last byte
    assert cec_apps.disk_free(flash) == 0 and len(cec_apps.files(flash)) == 3
    assert cec_apps.remove_file(flash, "much.bin") and not cec_apps.remove_file(flash, "much.bin")
    assert [q["name"] for _, q in cec_apps.installed(flash)] == [q["name"] for _, q in cec_apps.installed(was)]
    print("OK  cec_apps.py: places packages and disk0 files as CEC Dock looks for them, refuses damaged ones")

    # the panel's --keep: saves when the firmware is done writing, 30 s at the latest, and keeps the flash as it first was
    from webui import Keeper
    with tempfile.TemporaryDirectory() as d:
        def dump(fill):
            part = os.path.join(d, "part")
            with open(part, "wb") as f:
                f.write(fill * (4 << 20))
            return part

        def there(name):
            with open(os.path.join(d, name), "rb") as f:
                return f.read(1)
        spi = os.path.join(d, "spi.img")
        k = Keeper(spi)
        assert not k.look("programBytes=0 erases=0", 0) and not k.look("programBytes=5 erases=1", 10) and not k.look("programBytes=5 erases=1", 11)
        assert k.look("programBytes=5 erases=1", 12.1)
        k.take(dump(b"1"))
        assert there("spi.img") == b"1" and os.path.getsize(k.first) == 0 and not k.look("programBytes=5 erases=1", 60)
        assert not any(k.look("programBytes=%d erases=1" % (6 + t), 100 + t) for t in range(30)) and k.look("programBytes=99 erases=1", 130)
        os.remove(k.first)
        k.take(dump(b"2"))
        assert there("spi.img") == b"2" and there("spi.first.img") == b"1"
        with open(os.path.join(d, "part"), "wb") as f:
            f.write(b"3" * 1000)                             # a dump cut short never replaces the radio's memory
        k.take(os.path.join(d, "part"))
        assert there("spi.img") == b"2"

    # both layouts of a Ferrite .ffw, and what must not pass
    import hashlib
    import io
    import json
    import zipfile
    import fwunpack

    def ffw(manifest, **files):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("manifest.json", json.dumps(manifest))
            for n, data in files.items():
                z.writestr(n, data)
        return b.getvalue()
    old = {"files": [{"file": "a", "target": "mcu", "addr": 0}, {"file": "b", "target": "spi", "addr": 4096, "sha256": hashlib.sha256(b"font").hexdigest()}]}
    new = {"format": "ferrite-update-2", "models": [{"model": "rt880", "mcu": "c"}, {"model": "rt950", "mcu": "a", "parts": [{"file": "b", "addr": 4096}]}]}
    for m in (old, new):
        _, btf, parts = fwunpack.read_ffw(ffw(m, a=b"btf", b=b"font", c=b"no"))
        assert (btf, parts) == (b"btf", [("b", 4096, b"font")])
    for m, b in ((old, b"fonT"), ({"models": [{"model": "rt880", "mcu": "a"}]}, b""), ({"files": []}, b"")):
        try:
            fwunpack.read_ffw(ffw(m, a=b"btf", b=b))
            raise SystemExit("a wrong .ffw was accepted")
        except ValueError:
            pass
    print("OK  the panel keeps the radio's memory; Ferrite .ffw files in both layouts")

    print("ALL SMOKE CHECKS PASSED")


if __name__ == "__main__":
    main()
