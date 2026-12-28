"""
test_programs_page.py - SAMPLE + PROG's PROGRAMS view (programs.py), against the VIRTUAL MPC (no hardware, no window).

    python test_programs_page.py          (needs numpy)

Checks:
    1. big pads = the 12 pads of the bank in the MPC layout with full names, the 48-pad strip = used / empty;
       a strip click opens that bank with the pad chosen
    2. the MPC's sample list is walked: a pad shows its sample's length and start / end (SNARE_02 is trimmed on the
       virtual MPC), a pad without a sample says so
    3. pressing a pad of the MPC's own program plays it ON THE MPC (note on, note off on release), keys too;
       a browsed program doesn't send notes, it plays the app's copy on the PC (if there is one)
    4. waveform: none without a copy; a bounce copy = that sample; a copy with the break (_duncehat) = the whole
       break with the slice lit up, "Whole break" off = the slice alone
    5. the editor: opening a WAV shows it and the list's first row names the draft; after a bounce, once the MPC
       has that program, the list shows it by itself
    6. "Get WAVs from card": Card → PC, the WAVs of the samples in memory copied (sub folders too, same name twice
       = the one as long as in memory), Card → MPC; the pads show them, a length that differs from memory = ⚠;
       again = nothing copied twice
    7. trim: LIVE EDIT off / a browsed program = can't; Start box, dragging E on the waveform and "Whole" write the
       sample's start / end into the MPC (one history row per gesture); a moved block or the OS's lock = nothing
       written, says why
"""
import os
import shutil
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
import link as LK
import protocol as P
from theme import STYLESHEET

app = QApplication(sys.argv)
app.setStyleSheet(STYLESHEET)
made = []
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport
import programs as PR                                # noqa: E402
import sampleedit as SE                              # noqa: E402
import wavio as W                                    # noqa: E402
from duncehat import MainWindow                      # noqa: E402

tmp = tempfile.mkdtemp(prefix="dh_programs_")
SE.bounce_dir = lambda: os.path.join(tmp, "bounces")
SE.demo_card_dir = lambda: os.path.join(tmp, "card")
SE.card_copies_dir = lambda: os.path.join(tmp, "card copies")


def wait(cond, secs=10.0, what=""):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError(f"timeout: {what}")


def settle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


win = MainWindow(demo=True)
win.resize(1600, 980)
win.show()
L = win.link
wait(lambda: made and L.connected, 15, "virtual MPC up")
mpc = made[0]
other = mpc.add_program("Other_Kit", P.DEFAULT_NOTES)
import progedit as PE                                # noqa: E402
o = other * PE.PROG_SIZE + PE.HEAD
mpc.prog[o:o + 16] = b"SNARE_02".ljust(16, b"\0")   # Other_Kit A01 = the same sample as Demo_Kit A02
win.set_mode(4)
page = win.samplepage
view = page.programs
live = view.live
page._rescan_t.setInterval(200)
wait(lambda: page.bottom.currentIndex() == 1 and live.rec is not None and view.names[0], 15, "programs view up")

# ---- 1. big pads + strip
g = view.grid
assert g.bank == 0 and g.names[0] == "KICK_01" and g.names[11] == "STAB_F", g.names
assert "A01  (Z)" in g.btns[0].text() and "KICK_01" in g.btns[0].text()
assert "A10  (1)" in g.btns[9].text() and "VOX_HEY" in g.btns[9].text()
assert view.strip.used == [True] * 12 + [False] * 36
x = view.strip._cell(14).center().x()
view.strip.picked.emit(view.strip.pad_at(x))
assert g.bank == 1 and live.pad == 14 and view.strip.current == 14 and view.strip.bank == 1
wait(lambda: live.rec is not None and live.pad == 14, 10, "B03 read")
assert "no sample" in view.wave.note
# a click on another pad while the last step (the note) of a pad read is out: never the old pad's values under the
# new pad's name (HW 28 Dec: 'pad A05 read: … SUB_06 tune -700')
view.pick(5)
wait(lambda: live.rec is not None and live.pad == 5, 10, "A06 read")
orig_peek = L.peek
fired = []
def peek_spy(addr, n, tag):
    orig_peek(addr, n, tag)
    if tag == "seqsp:note" and not fired:
        fired.append(1)
        view.pick(4)                                 # A05, right while A06's note read is on its way
L.peek = peek_spy
view.pick(6)                                         # A07: its read ends in a note step -> the spy clicks A05
wait(lambda: fired and live.rec is not None and live.pad == 4 and live._step is None, 10, "A05 read")
L.peek = orig_peek
assert live.rec["names"][0] == "CLAP_X", live.rec["names"]
print("ok  1. big pads A01 = KICK_01 (Z) … A10 = VOX_HEY (1), strip 12 used / 36 empty, strip click = B03 chosen; "
      "a click during a read's last step shows the new pad's own values")

# ---- 2. start / end from the MPC's sample list
wait(lambda: view.smap.done, 15, "sample list walked")
assert len(view.smap.samples) == 12, view.smap.samples.keys()
sn = view.smap.get("snare_02")
assert sn and sn["start"] == 1200 and sn["end"] == sn["frames"] - 3001 and not sn["stereo"], sn
view.pick(1)
wait(lambda: live.rec is not None and live.pad == 1, 10, "A02 read")
assert f"start 1200 · end {sn['end']}" in view.info.text(), view.info.text()
view.pick(0)
wait(lambda: live.rec is not None and live.pad == 0, 10, "A01 read")
assert "start / end: the whole sample" in view.info.text(), view.info.text()
view.smap._retry.setInterval(100)                     # (3 s in the app)
mpc.smp_lock = 1                                     # the OS is moving blocks: the walk waits, tries again
assert view.smap.walk()
wait(lambda: not view.smap.busy and view.smap.waiting, 5, "walk put off while locked")
assert "busy with its samples (lock 1)" in view.smap.why, view.smap.why
assert "trying again" in view.info.text() or view.smap.done, view.info.text()
wait(lambda: view.smap.why == "" and not view.smap.busy, 5, "after 3 tries: walked anyway (reads can't hurt)")
assert len(view.smap.samples) == 12 and view.smap._tries == 3
mpc.smp_lock = 0
gone = view.smap.samples
view.smap.done, view.smap.samples, view.smap.attempted = False, {}, False   # like an app that opened the page
view.show_pad()                                                             # before the link was up
wait(lambda: view.smap.done, 5, "the never-started walk started by the info line")
assert len(view.smap.samples) == 12
# trimmed on the MPC (its TRIM page) while the pad is shown: the info line follows (HW 28 Dec: it didn't)
import struct                                        # noqa: E402
view._watch_t.setInterval(150)                       # (2 s in the app)
view.pick(0)
wait(lambda: live.rec is not None and live.pad == 0, 10, "A01 read")
addr, hdr = mpc.sample_header("KICK_01")
struct.pack_into("<I", hdr, 0x20, 700)               # Trim st: 700
wait(lambda: "start 700 · end 5999" in view.info.text(), 5, "the new start shown by itself")
struct.pack_into("<I", hdr, 0x24, 4000)
view.pick(1)
view.pick(0)                                         # a pick reads it at once too
wait(lambda: "start 700 · end 4000" in view.info.text(), 5, "the new end shown")
struct.pack_into("<II", hdr, 0x20, 0, 5999)
wait(lambda: "the whole sample" in view.info.text(), 5, "back to the whole sample")
hdr[4:20] = b"MOVED".ljust(16, b"\0")                # another sample at that address now: a full walk
walks = view.smap._gen
wait(lambda: view.smap._gen > walks and view.smap.done and not view.smap.busy, 5, "full walk after a moved block")
hdr[4:20] = b"KICK_01".ljust(16, b"\0")
view.smap.walk()
wait(lambda: not view.smap.busy and view.smap.get("KICK_01"), 5, "walk back")
print(f"ok  2. sample list: 12 samples, SNARE_02 start 1200 / end {sn['end']} shown, KICK_01 = the whole sample; "
      "lock = 'busy' + retries, then walked anyway; a walk that never started starts; a trim on the MPC shows "
      "by itself (start 700, end 4000, back); a moved block = a full walk")

# ---- 3. pads play on the MPC (own program) / on the PC (browsed program, from the copy)
notes, played = [], []
real = L.play_pad_note
L.play_pad_note = lambda pad, vel, on=True: notes.append((pad, vel, on))
view.play_audio = lambda data: played.append(len(data))
g.btns[4].pressed.emit()
g.btns[4].released.emit()
assert notes == [(4, 100, True), (4, 0, False)], notes
notes.clear()
page._key_pad(2)                                     # key C
assert notes == [(2, 100, True)] and live.pad == 2
wait(lambda: len(notes) == 2, 2, "key note off")
assert notes[1] == (2, 0, False)
print("ok  3a. MPC's program: pad press / release = note on / off to the MPC, key C = A03 + note off")

# ---- 4. waveform from the app's copy
assert "No copy of KICK_01" in view.wave.note or live.pad != 0
view.pick(1)
wait(lambda: live.rec is not None and live.pad == 1, 10, "A02 read")
assert view.wave.mono is None and "No copy of SNARE_02" in view.wave.note, view.wave.note
frames = sn["frames"]
smp = (np.sin(np.arange(frames) / 9.0) * 0.5).astype(np.float32)[:, None]
brk = np.concatenate([np.zeros((5000, 1), np.float32), smp, np.zeros((7000, 1), np.float32)])
folder = os.path.join(tmp, "bounces", "Demo_Kit")
SE.write_folder(os.path.join(tmp, "bounces"), "Demo_Kit",
                [("SNARE_02.WAV", W.wav_bytes(smp))])
view.show_pad()
assert view.wave.mono is not None and len(view.wave.mono) == frames and view.wave.region == (0, frames)
assert view.wave.mpc == (1200, sn["end"] + 1) and not view.whole_cb.isEnabled()
assert "copy: Demo_Kit" in view.info.text()
SE.write_folder(os.path.join(tmp, "bounces"), "Demo_Kit",
                PR.sidecar(brk, [("KICK_01", 0, 0, 5000), ("SNARE_02", 1, 5000, 5000 + frames)], "Some break"))
view.show_pad()
assert view.whole_cb.isEnabled() and len(view.wave.mono) == len(brk), len(view.wave.mono)
assert view.wave.region == (5000, 5000 + frames) and view.wave.mpc == (1200, sn["end"] + 1)
assert view.wave.cuts == [0] and "cut from Some break" in view.info.text()
view.whole_cb.setChecked(False)
assert len(view.wave.mono) == frames
view.whole_cb.setChecked(True)
print("ok  4. waveform: none without a copy, the copy (start / end on it), the whole break with the slice lit up")

# ---- 3b. a browsed program: no MPC notes, the PC plays the copy
click = lambda d: (page.prog_list.setCurrentItem(next(page.prog_list.item(r) for r in range(page.prog_list.count())
                                                      if page.prog_list.item(r).data(Qt.UserRole) == d)),
                   page.prog_list.itemClicked.emit(page.prog_list.currentItem()))
wait(lambda: any(page.prog_list.item(r).data(Qt.UserRole) == other for r in range(page.prog_list.count())), 15,
     "Other_Kit in the list")
click(other)
wait(lambda: live.prog == other and live.rec is not None and view.names[0] == "SNARE_02", 15, "Other_Kit read")
notes.clear()
g.btns[0].pressed.emit()
g.btns[0].released.emit()
assert notes == [] and played == [frames], (notes, played)
view.pick(1)
wait(lambda: live.rec is not None and live.pad == 1, 10, "Other_Kit A02 read")
g.btns[1].pressed.emit()
assert notes == [] and played == [frames], "a pad without a copy played something"
L.play_pad_note = real
click(0)
wait(lambda: live.prog == 0 and not live.browsing, 10, "back on Demo_Kit")
print("ok  3b. browsed Other_Kit: no notes to the MPC; A01 (SNARE_02, found in bounces/Demo_Kit) played on the PC")

# ---- 5. the editor + a bounce showing up
rate = W.MPC_RATE
hit = lambda n: np.concatenate([np.exp(-np.arange(4000) / 600.0) * np.sin(np.arange(4000) / 3.0),
                                np.zeros(n - 4000)])
wav = np.concatenate([hit(11025) for _ in range(4)]).astype(np.float32)[:, None]
p = os.path.join(tmp, "Loop one.wav")
W.write_wav(p, wav)
assert page.load(p)
assert page.bottom.currentIndex() == 0 and page.prog_list.currentItem().data(Qt.UserRole) == "new"
assert page.prog_list.item(0).text().startswith("✎  New: Loop_one"), page.prog_list.item(0).text()
page.prog_name.setText("LOOP1")
page.prefix.setText("LOOP1")
page.ask_replace = lambda name: True
page.bounce()
wait(lambda: page._bstep is None, 20, "bounce finished")
assert page._await == "LOOP1" and page.bottom.currentIndex() == 0
said = []
page.message.connect(said.append)
mpc.add_program("LOOP1", P.DEFAULT_NOTES)            # Rufus loads it on the MPC
wait(lambda: page.bottom.currentIndex() == 1 and live.prog_name == "LOOP1", 15, "the bounced program shown")
assert page._await is None and any("LOOP1 is in the MPC's memory now" in s for s in said), said
assert live.browsing                                 # (the MPC is still on Demo_Kit)
print("ok  5. WAV opened = editor, draft named in the list; after the bounce LOOP1 appears on the MPC = shown by itself")

# ---- 6. Get WAVs from card
card = os.path.join(tmp, "card")
tone = lambda n: (np.sin(np.arange(n) / 5.0) * 0.4).astype(np.float32)[:, None]
W.write_wav(os.path.join(card, "KICK_01.WAV"), tone(6000))                 # = memory (6000 frames)
os.makedirs(os.path.join(card, "Kits", "Funk"), exist_ok=True)
W.write_wav(os.path.join(card, "Kits", "Funk", "hat_cl.wav"), tone(1000))  # memory has 10200: changed on the MPC
os.makedirs(os.path.join(card, "Old"), exist_ok=True)
W.write_wav(os.path.join(card, "Old", "CLAP_X.WAV"), tone(500))            # same name twice: the 14400 one wins
W.write_wav(os.path.join(card, "Kits", "CLAP_X.WAV"), tone(14400))
said = []
page.message.connect(said.append)
assert PR.wav_info(os.path.join(card, "Kits", "CLAP_X.WAV")) == (14400, 1, 44100)
view.card_btn.click()
assert not view.card_btn.isEnabled()
wait(lambda: page._fstep is None, 20, "fetch finished")
assert not win.usb.on and view.card_btn.isEnabled(), said[-4:]
assert "[card → PC" in said[-1] and "card → MPC" in said[-1] and " MB" in said[-1], said[-1]
assert view.card_btn.text() == "✓ Got 3", view.card_btn.text()
got = os.path.join(tmp, "card copies")
assert sorted(os.listdir(got)) == ["CLAP_X.WAV", "HAT_CL.WAV", "KICK_01.WAV", "index.json"], os.listdir(got)
assert PR.wav_info(os.path.join(got, "CLAP_X.WAV"))[0] == 14400
last = [t for t in said if t.startswith("Got ")][-1]
assert last.startswith("Got 3 WAVs from the card") and "HAT_OP" in last and "1 name(s) in more than one" in last, last
click(0)
wait(lambda: live.prog == 0 and live.rec is not None, 10, "Demo_Kit")
view.pick(0)
wait(lambda: live.rec is not None and live.pad == 0, 10, "A01 read")
assert view.wave.mono is not None and len(view.wave.mono) == 6000 and "copy: from the card" in view.info.text()
assert "⚠" not in view.info.text(), view.info.text()
view.pick(2)
wait(lambda: live.rec is not None and live.pad == 2, 10, "A03 read")
assert "⚠ this file is 1000 frames, the MPC's memory 10200" in view.info.text(), view.info.text()
stamp = os.path.getmtime(os.path.join(got, "KICK_01.WAV"))
time.sleep(0.05)
enters = mpc.ls_mode
said.clear()
view.card_btn.click()                                # all here (or known not / not like this on the card): no trip
assert page._fstep is None and said and "nothing to get from the card" in said[-1], said[-1:]
assert view.card_btn.text() == "✓ All here" and view.card_state.text().startswith("✓ "), view.card_state.text()
assert not win.usb.on and not mpc.usb_on and os.path.getmtime(os.path.join(got, "KICK_01.WAV")) == stamp
page.fetch_card(force=True)                          # Shift+click: look on the card anyway
wait(lambda: page._fstep is None, 20, "forced fetch finished")
last = [t for t in said if t.startswith("Got ")][-1]
assert last.startswith("Got 0 WAVs from the card, 3 already here"), last
assert os.path.getmtime(os.path.join(got, "KICK_01.WAV")) == stamp and not win.usb.on
# the MPC still in USB mode from before (an app crash left it there) and the app doesn't know: "Get WAVs" uses the
# card where it is, it doesn't toggle it back first (HW 28 Dec)
mpc.usb_on, mpc.ls_mode, mpc.page = True, 3, "LOAD"            # (as the real MPC: LOAD page, Type USB)
win.usb.on, win.usb.drive = None, None
os.remove(os.path.join(got, "KICK_01.WAV"))
view.card_btn.click()
wait(lambda: page._fstep is None, 20, "fetch with the card already on the PC")
last = [t for t in said if t.startswith("Got ")][-1]
assert last.startswith("Got 1 WAV from the card") and "already here" not in last, last   # only the one missing
assert not win.usb.on and not mpc.usb_on and os.path.isfile(os.path.join(got, "KICK_01.WAV"))
print("ok  6. Get WAVs from card: 3 copied (sub folders, the right one of 2 CLAP_X), HAT_OP missing, card back; "
      "A01 from the card, A03 ⚠ 1000 vs 10200 frames; again = no card trip, Shift = 3 already here; "
      "card already on the PC = used there, only the missing one copied")

# ---- 7. trim
from PySide6.QtCore import QPoint                    # noqa: E402
from PySide6.QtTest import QTest                     # noqa: E402
said.clear()
view.pick(1)                                         # A02 = SNARE_02 (start 1200, its break in bounces/Demo_Kit)
wait(lambda: live.rec is not None and live.pad == 1 and view.wave.mono is not None, 10, "A02 read")
saddr, shdr = mpc.sample_header("SNARE_02")
hdr_se = lambda: struct.unpack_from("<II", shdr, 0x20)
assert hdr_se() == (1200, sn["end"])
assert not L.allow_writes and not view.start_sb.isEnabled() and not view.wave.editable
pokes = getattr(mpc, "sample_pokes", 0)
view._ask_trim(10, 100)
settle(0.3)
assert getattr(mpc, "sample_pokes", 0) == pokes and "LIVE EDIT is off" in said[-1], said[-1:]
win.live_btn.click()                                 # the real button: the master in the top bar (HW 28 Dec: grey)
assert L.allow_writes and view.start_sb.isEnabled() and view.wave.editable and view.start_sb.value() == 1200
win.live_btn.click()
assert not L.allow_writes and not view.start_sb.isEnabled()
win.seqpage._set_live(True)                          # switched on in SEQ + TRACK: the view notices by itself
wait(lambda: view.start_sb.isEnabled() and view.wave.editable, 3, "trim controls on after LIVE EDIT elsewhere")
assert view.start_sb.value() == 1200
view.start_sb.setValue(2000)                          # typed + Enter
wait(lambda: hdr_se() == (2000, sn["end"]) and not view.trim.busy, 5, "start 2000 written")
wait(lambda: "start 2000 · end" in view.info.text(), 5, "info line follows")
rows = lambda: [e.label for e in win.project.history.entries if e.label.startswith("Trim ")]
wait(lambda: rows() and rows()[-1] == "Trim SNARE_02: start 1200 → 2000", 5, "history row")
# drag E to the left on the waveform (whole-break view: the slice is region 5000..5000+frames)
wv = view.wave
a, b = wv.region
x0 = int(wv.x_at(a + wv.mpc[1]))
x1 = int(wv.x_at(a + 6000))
y = wv.height() // 2
n_rows = len(rows())
QTest.mousePress(wv, Qt.LeftButton, Qt.NoModifier, QPoint(x0, y))
assert wv.drag == "e"
for x in range(x0, x1 - 1, -8):
    QTest.mouseMove(wv, QPoint(x, y))
    app.processEvents()
QTest.mouseMove(wv, QPoint(x1, y))
QTest.mouseRelease(wv, Qt.LeftButton, Qt.NoModifier, QPoint(x1, y))
want = wv.mpc[1] - 1
wait(lambda: hdr_se() == (2000, want) and not view.trim.busy, 5, f"end {want} written after the drag")
assert abs(want - 6000) < (len(wv.mono) / wv.width()) * 2, want
wait(lambda: len(rows()) == n_rows + 1, 5, "one row for the drag")
assert rows()[-1] == f"Trim SNARE_02: end {sn['end']} → {want}", rows()[-1]
assert view.end_sb.value() == want
view.whole_btn.click()
wait(lambda: hdr_se() == (0, sn["frames"] - 1) and not view.trim.busy, 5, "whole")
# zoom: Ctrl+wheel at the mouse, kept through refreshes, S–E, Fit; a new pad = fit again
from PySide6.QtCore import QPointF                   # noqa: E402
from PySide6.QtGui import QWheelEvent                # noqa: E402
n_all = len(wv.mono)
assert (wv.v0, wv.v1) == (0, n_all)
mid = QPointF(wv.width() / 2, y)
for _ in range(3):
    app.sendEvent(wv, QWheelEvent(mid, wv.mapToGlobal(mid), QPoint(), QPoint(0, 120), Qt.NoButton,
                                  Qt.ControlModifier, Qt.NoScrollPhase, False))
span = wv.v1 - wv.v0
assert span < n_all * 0.6 and wv.v0 > 0, (wv.v0, wv.v1)
view.show_pad()                                       # a refresh (they come every 2 s)
assert wv.v1 - wv.v0 == span, "a refresh threw the zoom away"
v0 = wv.v0
app.sendEvent(wv, QWheelEvent(mid, wv.mapToGlobal(mid), QPoint(), QPoint(0, -120), Qt.NoButton,
                              Qt.NoModifier, Qt.NoScrollPhase, False))
assert wv.v0 > v0 and wv.v1 - wv.v0 == span, "plain wheel = scroll"
view.se_btn.click()
a = wv.region[0]
assert wv.v0 <= a + wv.mpc[0] and wv.v1 >= a + wv.mpc[1] and wv.v1 - wv.v0 < n_all, (wv.v0, wv.v1)
view.fit_btn.click()
assert (wv.v0, wv.v1) == (0, n_all)
view.se_btn.click()
view.pick(0)
wait(lambda: live.rec is not None and live.pad == 0, 10, "A01")
view.pick(1)
wait(lambda: live.rec is not None and live.pad == 1 and wv.mono is not None, 10, "A02")
assert (wv.v0, wv.v1) == (0, len(wv.mono)), "another pad keeps an old zoom"
# stereo view: a stereo copy (RIM_09 on A06) = L / R lanes; a mono one = the box greyed
rim = mpc.sample_header("RIM_09")[1]
rf = struct.unpack_from("<I", rim, 0x18)[0]
st = np.stack([np.sin(np.arange(rf) / 7.0), 0.3 * np.sin(np.arange(rf) / 3.0)], axis=1).astype(np.float32)
SE.write_folder(os.path.join(tmp, "bounces"), "Demo_Kit", [("RIM_09.WAV", W.wav_bytes(st))])
view.pick(5)
wait(lambda: live.rec is not None and live.pad == 5 and wv.mono is not None and len(wv.mono) == rf, 10, "A06 stereo")
assert view.stereo_cb.isEnabled() and len(wv.lanes()) == 1
view.stereo_cb.setChecked(True)
L2 = wv.lanes()
assert len(L2) == 2 and np.allclose(L2[1], W.read_wav(os.path.join(tmp, "bounces", "Demo_Kit", "RIM_09.WAV"))[0][:, 1])
view.stereo_cb.setChecked(False)
assert len(wv.lanes()) == 1
view.pick(1)
wait(lambda: live.rec is not None and live.pad == 1 and wv.mono is not None, 10, "A02 again")
assert not view.stereo_cb.isEnabled()
# the OS's lock / a moved block: nothing written
mpc.smp_lock = 1
pokes = mpc.sample_pokes
view.start_sb.setValue(500)
wait(lambda: not view.trim.busy and said and "busy with its samples" in said[-1], 5, "lock refused")
assert mpc.sample_pokes == pokes and hdr_se()[0] == 0
mpc.smp_lock = 0
shdr[4:20] = b"OTHER".ljust(16, b"\0")
view.start_sb.setValue(700)
wait(lambda: not view.trim.busy and said and "isn't where it was" in said[-1], 5, "moved block refused")
assert mpc.sample_pokes == pokes and hdr_se()[0] == 0
shdr[4:20] = b"SNARE_02".ljust(16, b"\0")
wait(lambda: not view.smap.busy, 5, "list read again")
view.smap.walk()
wait(lambda: not view.smap.busy and view.smap.get("SNARE_02"), 5, "walk")
# a browsed program: can't trim
click(other)
wait(lambda: live.prog == other and live.rec is not None, 10, "Other_Kit")
view.pick(0)
wait(lambda: live.rec is not None and live.pad == 0, 10, "Other_Kit A01 (SNARE_02)")
assert not view.start_sb.isEnabled() and not view.wave.editable and "read-only" in view.start_sb.toolTip()
win.seqpage._set_live(False)
click(0)
print(f"ok  7. trim: off / browsed = can't; Start 1200 → 2000 typed, E dragged to {want}, Whole = 0 / {sn['frames'] - 1}"
      f" in the MPC's block, one history row each; zoom (Ctrl+wheel, kept on refresh, wheel scroll, S–E, Fit, new pad"
      f" = fit), stereo view L / R; OS lock / moved block = nothing written")

win.set_mode(1)
assert not view.active
page.shutdown()
win.close()
shutil.rmtree(tmp, ignore_errors=True)
print("ALL OK")
