"""
test_sampleedit.py - SAMPLE + PROG: WAV in/out, chopping, .PGM files, the page, and the bounce against the VIRTUAL MPC.

    python test_sampleedit.py          (needs numpy: pip install numpy)

Checks: 1. WAV: 16-bit round trip, 24-bit and float in, 48 kHz -> 44.1 kHz keeps the pitch
        2. chop: hits found within 2 ms of a made-up break; equal / beat grid; zero crossing; slices add up
        3. .PGM: 10756 bytes, the MPC's header, names on the right pads, the other pads + tables = the MPC's defaults,
           layer offsets = progedit.FIELDS (the RAM layout we POKE)
        4. page: a break -> 8 slices on A01-A08; First pad = bank B; cuts added / moved / removed with the mouse;
           Del joins slices; typing Z X in the name box doesn't play pads
        5. bounce (virtual MPC): Card → PC, the folder on the (demo) card, Card → MPC; the files read back right;
           a second bounce asks before replacing, and "no" leaves the card's files alone
"""
import os
import shutil
import struct
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
from PySide6.QtCore import QStandardPaths, Qt, QPointF, QPoint
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
import chop as K
import pgmfile as G
import progedit as PE
import wavio as W

app = QApplication(sys.argv)
tmp = tempfile.mkdtemp(prefix="dh_sample_")
RATE = 44100


def wait(cond, what, secs=10.0):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("timeout: " + what)


def make_break():
    """2 s, 8 noise hits on known spots (a pretend drum break), stereo."""
    rng = np.random.default_rng(1)
    x = np.zeros(RATE * 2, np.float32)
    hits = [0, 11025, 22050, 27562, 33075, 44100, 55125, 66150]
    for h in hits:
        env = np.exp(-np.arange(4000) / 600)
        x[h:h + 4000] += (rng.standard_normal(4000) * 0.6 * env).astype(np.float32)
    x += 0.001 * rng.standard_normal(len(x)).astype(np.float32)
    return np.stack([x, x * 0.9], 1), hits


# ---- 1. WAV
d = (np.sin(np.arange(4410) * 2 * np.pi * 440 / RATE) * 0.5).astype(np.float32)[:, None]
p = os.path.join(tmp, "a.wav")
W.write_wav(p, d)
back, r = W.read_wav(p)
assert r == RATE and back.shape == d.shape and np.abs(back - d).max() < 1 / 16000
raw = open(p, "rb").read()
assert raw[:4] == b"RIFF" and raw[8:16] == b"WAVEfmt " and struct.unpack_from("<HHIIHH", raw, 20) == (1, 1, RATE, RATE * 2, 2, 16)


def wav_of(tag, bits, pcm, ch=1, rate=RATE):
    fmt = struct.pack("<HHIIHH", tag, ch, rate, rate * ch * bits // 8, ch * bits // 8, bits)
    body = b"WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(pcm)) + pcm
    q = os.path.join(tmp, f"t{tag}_{bits}.wav")
    open(q, "wb").write(b"RIFF" + struct.pack("<I", len(body)) + body)
    return q


i24 = np.array([0, 4194304, -4194304, 8388607], np.int32)                       # 0, +0.5, -0.5, ~+1
pcm24 = b"".join(int(v & 0xFFFFFF).to_bytes(3, "little") for v in i24)
a24, _ = W.read_wav(wav_of(1, 24, pcm24))
assert np.allclose(a24[:, 0], [0, 0.5, -0.5, 1.0], atol=1e-6), a24
af, _ = W.read_wav(wav_of(3, 32, np.array([0.25, -0.75], "<f4").tobytes()))
assert np.allclose(af[:, 0], [0.25, -0.75])
s48 = (np.sin(np.arange(48000) * 2 * np.pi * 1000 / 48000) * 0.5).astype(np.float32)[:, None]
r44, notes = W.for_mpc(s48, 48000)
assert len(r44) == 44100 and notes == ["resampled 48000 → 44100 Hz"]
spec = np.abs(np.fft.rfft(r44[:, 0] * np.hanning(len(r44))))
assert abs(np.argmax(spec) * RATE / len(r44) - 1000) < 2                          # still 1 kHz
print("ok  1. WAV: 16-bit round trip, 24-bit + float in, 48k -> 44.1k keeps 1 kHz at 1 kHz")

# ---- 2. chop
brk, hits = make_break()
cuts = K.transients(brk, RATE, 50)
assert len(cuts) == 8 and all(min(abs(c - h) for h in hits) < 0.002 * RATE for c in cuts), cuts
assert all(c <= h for c, h in zip(cuts, hits)), "a cut must land before its hit, not in it"
assert K.equal(1000, 4) == [0, 250, 500, 750]
assert K.bpm_slices(RATE * 2, RATE, 120, 1) == [0, 22050, 44100, 66150]
assert K.bpm_guess(RATE * 2, RATE) == (120.0, 1)
assert K.bpm_guess(int(RATE * 20 / 3), RATE) == (144.0, 4), "6.67 s = 4 bars at 144, not 2 bars at 72"
# a snare under a ringing hat: the highs hardly jump, the body does (Impeach, 2026-12-28: the loudest hit got no cut)
rng = np.random.default_rng(5)
t = np.arange(RATE) / RATE
hat = np.diff(rng.standard_normal(RATE), prepend=0) * 0.12
snare_at = RATE // 2
masked = hat.copy()
masked[snare_at:snare_at + 6000] += np.sin(2 * np.pi * 330 * t[:6000]) * 1.6 * np.exp(-t[:6000] * 25)
masked = masked.astype(np.float32)[:, None]
found = K.transients(masked, RATE, 50)
assert len(found) == 2 and abs(found[1] - snare_at) < 0.012 * RATE, [f / RATE for f in found]
# notes: a ringing bass, F F C plucked, then G without a pluck; Hits has nothing to go on
TWO_PI = 2 * np.pi
plucks = [0, 0.5, 1.0]
tt = np.arange(RATE * 2) / RATE
freq = np.where(tt < 1.0, 87.3, np.where(tt < 1.5, 65.4, 98.0))        # F2, F2 again at 0.5, C2 at 1.0, G2 at 1.5
bass = 0.3 * np.sin(TWO_PI * np.cumsum(freq) / RATE) + 0.08 * np.sin(2 * TWO_PI * np.cumsum(freq) / RATE)
for at in plucks:
    k = int(at * RATE)
    bass[k:k + 900] += rng.standard_normal(900) * 0.02 * np.exp(-np.arange(900) / 250)
bass = (bass + rng.standard_normal(len(bass)) * 1e-4).astype(np.float32)[:, None]
nt = K.notes(bass, RATE, 50)
assert len(nt) == 4 and all(abs(a - b * RATE) < 0.03 * RATE for a, b in zip(nt, (0, 0.5, 1.0, 1.5))), \
    [n / RATE for n in nt]
assert len(K.notes(np.zeros((RATE, 1), np.float32), RATE)) == 1 and K.notes(bass[:500], RATE) == [0]     # silence, a blip
# 3 s = 1 bar at 80 or 2 at 160: the number of hits decides
assert K.bpm_fits(RATE * 3, RATE) == [(80.0, 1), (160.0, 2)]
assert K.bpm_guess(RATE * 3, RATE, 9) == (80.0, 1) and K.bpm_guess(RATE * 3, RATE, 22) == (160.0, 2)
assert K.bpm_guess(RATE * 3, RATE) == (160.0, 2) and K.bpm_guess(int(RATE * 20 / 3), RATE, 40) == (144.0, 4)
print("ok  2b. snare under a ringing hat found; Notes: plucks (same note twice) + a slide; 80 or 160 BPM by the hits")
# snap to hits: a "drummer" who plays 8ths at 120 BPM, each hit 5-25 ms late; grid cuts must move onto the hits
rng = np.random.default_rng(2)
late = np.zeros(RATE * 2, np.float32)
grid = K.bpm_slices(len(late), RATE, 120, 2)
played = [0] + [g + int(rng.uniform(0.005, 0.025) * RATE) for g in grid[1:]]
for h in played:
    late[h:h + 4000] += (rng.standard_normal(4000) * 0.6 * np.exp(-np.arange(4000) / 600))[:len(late) - h]
late = np.stack([late, late], 1)
snapped = K.snap_to_hits(late, RATE, grid)
# best of: 64 grid cuts -> 48; all even ones stay, the odd ones WITH a hit beat the empty ones
g64 = list(range(0, 64 * 1000, 1000))
quiet = np.zeros((64 * 1000 + 1000, 2), np.float32)
loud_odd = set(range(1, 64, 4))                      # 16 odd cuts with a hit, 16 without
for c in [c for i, c in enumerate(g64) if i % 2 == 0 or i in loud_odd]:
    quiet[c:c + 400] += 0.5
b48 = K.best_of(quiet, RATE, g64)
assert len(b48) == 48 and set(g64[::2]) <= set(b48) and {g64[i] for i in loud_odd} <= set(b48)
assert len(snapped) == len(played) and all(0 <= h - c <= 0.004 * RATE for c, h in zip(snapped, played)), \
    [(c - h) / RATE * 1000 for c, h in zip(snapped, played)]
z = K.zero_cross(brk, 30000)
m = K.mono(brk)
assert np.signbit(m[z - 1]) != np.signbit(m[z]) or np.signbit(m[z]) != np.signbit(m[z + 1]), "not at a crossing"
sl = K.render(brk, cuts, 3.0, RATE)
assert sum(len(s) for s in sl) == len(brk) and all(abs(s[-1]).max() == 0 for s in sl)
nrm = K.render(brk, cuts, 0, RATE, normalize=True)
assert all(abs(np.abs(s).max() - 0.966) < 1e-3 for s in nrm)
print(f"ok  2. chop: 8 hits found (max {max(min(abs(c - h) for h in hits) for c in cuts)} frames early), "
      f"equal / beat grid / snap to hits / zero crossing / slices add up")

# ---- 3. .PGM
pg = G.build({0: {"name": "BRK_01"}, 13: {"name": "BRK_02", "play": 1}})
assert len(pg) == 10756 and pg[:20] == struct.pack("<HH", 10756, 0) + b"MPC1000 PGM 1.00"
pads = G.read(pg)
assert pads[0] == ["BRK_01", "", "", ""] and pads[13] == ["BRK_02", "", "", ""] and pads[1] == ["", "", "", ""]
rec = pg[G.HEAD + 13 * G.PAD_SIZE:G.HEAD + 14 * G.PAD_SIZE]
parsed = PE.parse_pad(rec)                                          # read it the way the live PAD panel reads RAM
assert parsed["names"][0] == "BRK_02" and parsed["layers"][0]["level"] == 100 and parsed["layers"][0]["play"] == 1
assert parsed["layers"][0]["tune"] == 0 and parsed["pan"] == 50 and parsed["layers"][1]["level"] == 70
for q in range(48, 64):
    assert pg[G.HEAD + q * G.PAD_SIZE:G.HEAD + (q + 1) * G.PAD_SIZE] == G.DEFAULT_PAD
assert pg[G.TABLES:] == G.TAIL and pg[G.TABLES] == 0x25                # pad A01 -> note 37, as the MPC writes it
assert G.clean_name("my break.v2!") == "my break_v2"
print("ok  3. .PGM: 10756 bytes, MPC header, names on A01 / B02, defaults + tables, layout = progedit.FIELDS")

# ---- 4. the page in the real main window (virtual MPC)
import sampleedit as SE                                            # noqa: E402
from duncehat import MainWindow                                    # noqa: E402
from theme import STYLESHEET                                       # noqa: E402

SE.bounce_dir = lambda: os.path.join(tmp, "bounces")
SE.demo_card_dir = lambda: os.path.join(tmp, "card")
app.setStyleSheet(STYLESHEET)
win = MainWindow(demo=True)
win.resize(1500, 950)
win.show()
win.set_mode(4)
page = win.samplepage
assert win.stack.currentWidget() is page and win.switch.btns[4].text() == "SAMPLE + PROG"
wait(lambda: win.link.connected and win.link.usb_ops, "virtual MPC up with USB_OP")

bp = os.path.join(tmp, "Amen break.wav")
W.write_wav(bp, brk)
assert page.load(bp)
app.processEvents()
assert len(page.wave.starts) == 8, page.wave.starts
assert page.prog_name.text() == "Amen_break" and page.sample_names()[0] == "Amen_br_01"
assert page.pads.names == {i: f"Amen_br_{i + 1:02d}" for i in range(8)}
assert page.bounce_btn.isEnabled(), page.info.text()
page.first_bank.setCurrentIndex(1)
assert page.pad_of(0) == 12 and page.pads.bank == 1 and set(page.pads.names) == set(range(12, 20))
page.first_bank.setCurrentIndex(3)                                  # D: 8 slices still fit (D01-D08)
assert "left out" not in page.info.text()
page.first_bank.setCurrentIndex(0)

wv = page.wave
wv.fit()
app.processEvents()
x_of = lambda f: int(wv.x_at(f))                                   # noqa: E731
f_new = 16000
QTest.mouseDClick(wv, Qt.LeftButton, Qt.NoModifier, QPoint(x_of(f_new), 120))
app.processEvents()
assert len(wv.starts) == 9 and min(abs(s - f_new) for s in wv.starts) < 600, wv.starts
assert len(page.pads.names) == 9
i_new = min(range(len(wv.starts)), key=lambda i: abs(wv.starts[i] - f_new))
QTest.mouseClick(wv, Qt.RightButton, Qt.NoModifier, QPoint(x_of(wv.starts[i_new]), 120))
app.processEvents()
assert len(wv.starts) == 8 and page.pads.names[7] == "Amen_br_08"
old = wv.starts[3]
QTest.mousePress(wv, Qt.LeftButton, Qt.NoModifier, QPoint(x_of(old), 120))
QTest.mouseMove(wv, QPoint(x_of(old) + 20, 120))
QTest.mouseRelease(wv, Qt.LeftButton, Qt.NoModifier, QPoint(x_of(old) + 20, 120))
app.processEvents()
assert wv.starts[3] > old + 500, (old, wv.starts[3])
QTest.mouseClick(wv, Qt.LeftButton, Qt.NoModifier, QPoint(x_of(wv.starts[5]) + 15, 120))   # select slice 6
assert wv.sel == 5
page.delete_cut()
assert len(wv.starts) == 7 and wv.sel == 4
wv.wheelEvent(QWheelEvent(QPointF(300, 100), wv.mapToGlobal(QPointF(300, 100)), QPoint(), QPoint(0, 240),
                          Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False))
assert wv.v1 - wv.v0 < len(brk) * 0.7
page.do_chop()                                                     # back to the 8 hits
assert len(wv.starts) == 8
# auto chop: the BPM guess on load left the mode on Hits; a new slice count picks Equal and chops by itself
assert page.mode.checkedId() == 0
page.n_slices.setValue(4)
assert page.m_equal.isChecked()
wait(lambda: len(wv.starts) == 4, "auto chop into 4 equal slices")
page.bpm.setValue(150)
assert page.m_beat.isChecked()
wait(lambda: len(wv.starts) == 5, "auto chop on the 150 BPM grid")     # 2 s break at 150 BPM: 5 beats
page.m_hits.click()
wait(lambda: len(wv.starts) == 8, "auto chop back to the 8 hits")
# Notes mode on the page, the slider stays with it; "or 160" next to the BPM box
said = []
page.message.connect(said.append)
keep = page.data, page.src_name
real_hits, K.transients = K.transients, lambda *a: [0]                # (a real ringing bass: Hits finds nothing)
page.set_sample(np.concatenate([bass, bass[:RATE]]), "bassline")
assert len(wv.starts) == 1 and "Notes" in said[-1], (wv.starts, said)
K.transients = real_hits
page.m_notes.click()
wait(lambda: len(wv.starts) >= 5, "auto chop into notes")
page.sens.setValue(45)
app.processEvents()
assert page.m_notes.isChecked()
first = page.bpm.value()
assert page._bpm_fits == [(80.0, 1), (160.0, 2)] and not page.bpm_alt.isHidden(), (page._bpm_fits, first)
other = 240.0 - first
assert page.bpm_alt.text() == f"or {other:g}", page.bpm_alt.text()
page.bpm_alt.click()
assert page.bpm.value() == other and page.m_beat.isChecked() and page.bpm_alt.text() == f"or {first:g}"
page.bpm.setValue(123)
assert page.bpm_alt.isHidden()
page.m_hits.setChecked(True)
page.sens.setValue(50)
page.set_sample(*keep)
wait(lambda: len(wv.starts) == 8, "back to the break")
settled = time.time() + 0.4
while time.time() < settled:
    app.processEvents()
# stereo view: the test break is stereo, so the box is on; two lanes (L, R), one for a mono sample
assert page.stereo_cb.isEnabled() and len(wv.lanes()) == 1
page.stereo_cb.setChecked(True)
L = wv.lanes()
assert len(L) == 2 and np.array_equal(L[1], page.data[:, 1]) and not np.allclose(L[1], wv.mono)   # R, not the mix
wv.grab()                                                          # paints both lanes without an error
page.stereo_cb.setChecked(False)
page.prog_name.setFocus()
page.prog_name.selectAll()
QTest.keyClicks(page.prog_name, "ZXBRK")
app.processEvents()
assert page.prog_name.text() == "ZXBRK", page.prog_name.text()
page.prog_name.setText("BRK1")
page.prefix.setText("BRK1")
print("ok  4. page: 8 slices on A01-A08, bank B / D, add / remove / move cuts with the mouse, Del, zoom, "
      "typing in the name box, auto chop, stereo view")

# ---- 5. bounce on the virtual MPC
said = []
page.message.connect(said.append)
page.bounce()
wait(lambda: page._bstep is None, "bounce finished", 20)
folder = os.path.join(tmp, "card", "BRK1")
assert os.path.isdir(folder), said[-5:]
names = sorted(os.listdir(folder))
assert names == ["BRK1.PGM"] + [f"BRK1_{i:02d}.WAV" for i in range(1, 9)], names
assert sorted(os.listdir(os.path.join(tmp, "bounces", "BRK1"))) == names + ["_duncehat"], "local copy"
import json                                                         # noqa: E402
side = json.load(open(os.path.join(tmp, "bounces", "BRK1", "_duncehat", "cuts.json")))   # the break, for PROGRAMS
assert side["source"] == "Amen break" and [s_["name"] for s_ in side["slices"]] == [f"BRK1_{i:02d}" for i in range(1, 9)]
assert [s_["start"] for s_ in side["slices"]] == list(wv.starts) and side["slices"][2]["end"] == wv.starts[3]
assert len(W.read_wav(os.path.join(tmp, "bounces", "BRK1", "_duncehat", "source.wav"))[0]) == len(page.data)
assert "_duncehat" not in os.listdir(folder), "the sidecar went onto the card"
assert page._await == "BRK1"
pads = G.read(open(os.path.join(folder, "BRK1.PGM"), "rb").read())
assert [p_[0] for p_ in pads[:9]] == [f"BRK1_{i:02d}" for i in range(1, 9)] + [""]
a, r = W.read_wav(os.path.join(folder, "BRK1_03.WAV"))
assert r == RATE and a.shape[1] == 2 and len(a) == wv.starts[3] - wv.starts[2]
assert not win.usb.on and said and said[-1].startswith("Bounced BRK1: 8 samples"), said[-3:]
assert any("Bounce BRK1" in e.label for e in win.project.history.entries), "history line"
stamp = os.path.getmtime(os.path.join(folder, "BRK1_01.WAV"))
asked = []
page.ask_replace = lambda name: asked.append(name) or False
time.sleep(0.05)
page.bounce()
wait(lambda: page._bstep is None, "second bounce finished", 20)
assert said[-1].startswith("Bounce: nothing written"), said[-1]
assert asked == ["BRK1"] and os.path.getmtime(os.path.join(folder, "BRK1_01.WAV")) == stamp and not win.usb.on
page.ask_replace = lambda name: True
page.bounce()
wait(lambda: page._bstep is None, "third bounce finished", 20)
assert os.path.getmtime(os.path.join(folder, "BRK1_01.WAV")) != stamp and not win.usb.on
print("ok  5. bounce: Card → PC, folder BRK1 (8 WAVs + BRK1.PGM) on the card + local copy, Card → MPC; "
      "replace asked, 'no' keeps the card's files")

page.shutdown()
win.close()
shutil.rmtree(tmp, ignore_errors=True)
print("ALL OK")
