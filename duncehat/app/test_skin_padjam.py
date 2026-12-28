"""
test_skin_padjam.py - the Pad Jam skin against the VIRTUAL MPC (no hardware).

    python test_skin_padjam.py

Checks:
    1. the window builds with the skin and opens on JAM (remote strip hidden); JAM opens with set_mode and with its
       button on the mode switch; the 5 normal tabs still open (remote strip as always)
    2. the pads are in the MPC MODE panel's layout (pads 10-12 on top, 1-3 at the bottom)
    3. a click plays the pad through link.pad: top = loud, bottom = soft, release = pad up; FULL LEVEL = 127;
       the pad route is respected (event only = no MIDI note); keys Z / Shift+Q like MPC MODE; bank B
    4. a note from the MPC lights its pad (or its bank key, for another bank)
    5. the pad strips / 16 steps show the highlighted track's hits from SEQ + TRACK's live copy
    6. LCD mirror follows link.display, scroll = DATA wheel; PLAY / STOP keys
    7. EDIT IN SEQ + TRACK opens page 1 with the pad picked; leaving JAM with a pad down sends the pad up
    8. nothing was written to the MPC (no POKE / note / sequence / track ops), and no Python errors
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QPoint, QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)

import skins
from model import PPQ

errors = []
sys.excepthook = lambda *a: (errors.append(a), sys.__excepthook__(*a))   # a slot's exception is kept AND printed


def wait(cond, secs=10.0, what=""):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("timeout: " + what)


def settle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


t0 = time.time()
win = skins.test_window("padjam", demo=True)
win.resize(1920, 1010)
win.show()
settle(1.0)
L, jam = win.link, win.jam
J = win.stack.indexOf(jam)

# record what goes to the MPC (on this Link object only: the classes are untouched)
calls = {"pad": [], "note": [], "wheel": [], "writes": []}
_pad, _note, _wheel = L.pad, L.note, L.wheel
L.pad = lambda i, v, on=True, note=True: (calls["pad"].append((i, v, on)), _pad(i, v, on, note))[1]
L.note = lambda n, v, on=True: (calls["note"].append((n, v, on)), _note(n, v, on))[1]
L.wheel = lambda d: (calls["wheel"].append(d), _wheel(d))[1]
for name in ("poke", "note_add", "note_del", "note_move", "seq_op", "track_op"):
    orig = getattr(L, name)
    setattr(L, name, lambda *a, _n=name, _o=orig, **k: (calls["writes"].append(_n), _o(*a, **k))[1])

# 1. opens on JAM, switch button, normal tabs
assert win.stack.currentIndex() == J and J == 6, (win.stack.currentIndex(), J)
assert not win.remote.isVisible(), "remote strip should be hidden on JAM"
assert win.switch.btns[J].text() == "JAM" and win.switch.btns[J].isChecked()
for i in range(6):                                   # the 6 normal tabs (EFFECTS = 5, 28 Dec)
    win.set_mode(i)
    settle(0.3 if i != 1 else 0.8)
    assert win.stack.currentIndex() == i and win.remote.isVisible() == (i in (1, 2, 3, 4, 5)), i
win.switch.btns[J].click()
settle(0.2)
assert win.stack.currentIndex() == J and not win.remote.isVisible() and jam.pads.hasFocus()
print("ok  opens on JAM (remote hidden); JAM via its switch button; tabs 0-4 open as always")

# 2. layout: from mpc_panel's own pad rectangles
lay = jam.pads.layout_
assert lay[9] == (0, 0) and lay[11] == (0, 2) and lay[0] == (3, 0) and lay[2] == (3, 2) and lay[4] == (2, 1), lay
r = jam.pads.rects
assert r[9].top() < r[6].top() < r[3].top() < r[0].top() and r[0].left() < r[1].left() < r[2].left()
print("ok  pads in the MPC500 layout: 10 11 12 / 7 8 9 / 4 5 6 / 1 2 3")


# 3. playing: mouse velocity, release, FULL LEVEL, route, keys, bank
def click_pad(i, rel):
    # wait out the double-click time first: Qt's offscreen plugin on Windows turns a quick second press on the same
    # spot into something the pad never sees as a press (the real Windows app does get it: checked over the MCP)
    settle(app.doubleClickInterval() / 1000 + 0.03)
    q = jam.pads.rects[i]                      # fresh: the pads are laid out again whenever the page resizes
    pt = QPoint(int(q.center().x()), int(q.top() + rel * q.height()))
    QTest.mousePress(jam.pads, Qt.LeftButton, Qt.NoModifier, pt)
    app.processEvents()
    down = calls["pad"][-1]
    QTest.mouseRelease(jam.pads, Qt.LeftButton, Qt.NoModifier, pt)
    app.processEvents()
    return down, calls["pad"][-1]


(i, v_top, on), up = click_pad(4, 0.03)
assert i == 4 and on and v_top >= 120 and up == (4, 0, False), (i, v_top, up)
n0 = len(calls["note"])
(_, v_low, _), _ = click_pad(4, 0.97)
assert v_low <= 50, v_low
got = calls["note"][n0:]
assert (L.note_map[4], v_low, True) in got, (got, L.note_map[4], v_low)   # event+note: the MIDI note goes out too
jam.full.click()
(_, v_full, _), _ = click_pad(4, 0.97)
assert v_full == 127, v_full
jam.full.click()
L.pad_route = "event"
n_notes = len(calls["note"])
click_pad(1, 0.5)
assert len(calls["note"]) == n_notes, "route 'event': no MIDI note may go out"
L.pad_route = "event+note"
assert jam.sel == 1, jam.sel
QTest.keyPress(jam.pads, Qt.Key_Z)
assert calls["pad"][-1] == (0, 100, True), calls["pad"][-1]
QTest.keyRelease(jam.pads, Qt.Key_Z)
assert calls["pad"][-1] == (0, 0, False)
QTest.keyPress(jam.pads, Qt.Key_Q, Qt.ShiftModifier)
assert calls["pad"][-1] == (6, 127, True), calls["pad"][-1]
QTest.keyRelease(jam.pads, Qt.Key_Q, Qt.ShiftModifier)
jam.banks[1].click()
settle(0.1)
assert L.bank == 1 and jam.banks[1].lit()
click_pad(0, 0.5)
assert "B01" in jam.last.text(), jam.last.text()
QTest.keyPress(jam.pads, Qt.Key_F1)
settle(0.1)
assert L.bank == 0
QTest.mouseClick(jam.pads, Qt.RightButton, Qt.NoModifier, jam.pads.rects[2].center().toPoint())
assert jam.sel == 2 and calls["pad"][-1][0] != 2, "right-click picks without playing"
print(f"ok  click: top vel {v_top}, bottom vel {v_low}, release = pad up; FULL LEVEL 127; route 'event' = no note; "
      "Z / Shift+Q; bank B; right-click picks")

# 4. notes from the MPC
L.note_in.emit(L.note_map[7], 90, 0)
assert 7 in jam.glow
L.note_in.emit(L.note_map[12 + 3], 90, 0)                 # B04: another bank -> its bank key glows
assert time.perf_counter() - jam.banks[1].flash < 0.2
print("ok  MIDI in lights its pad (another bank: its bank key)")

# 5. hits from SEQ + TRACK's live copy
sp = win.seqpage
wait(lambda: sp.live.seq is not None and jam.hits, 15, "sequence read while JAM is shown")
settle(0.4)
focus, pat = sp.grid.focus_track, sp.grid.pat
want = {}
for n in pat.notes.values():
    if focus is None or n.track == focus:
        want.setdefault(n.pad, []).append((n.tick, n.vel))
assert {k: sorted(v) for k, v in want.items()} == jam.hits, "hits differ from the grid's pattern"
pad = min(jam.hits)                                       # a pad that has hits on this track (bank A)
jam._pick(pad % 12)
steps = jam.steps.steps()
exp = {(t + 12) // 24 for t, _ in jam.hits[pad] if t < pat.beats * PPQ and (t + 12) // 24 < 16}
assert set(steps) == exp and steps, (steps, exp)
print(f"ok  pad strips = track {focus}'s notes ({sum(map(len, jam.hits.values()))}); "
      f"{'ABCD'[pad // 12]}{pad % 12 + 1:02d} steps {sorted(s + 1 for s in steps)}")

# 6. LCD, DATA wheel, transport
codes = [ord(c) for c in "PAD JAM TEST    " + "LINE TWO        "]
L.display.emit(codes, -1)
assert jam.lcd.state.codes == codes
jam.lcd.wheel_turned.emit(1)
assert calls["wheel"][-1] == 1
jam.transport["PLAY"].click()
settle(0.2)
assert L.playing and jam.transport["PLAY"].lit()
settle(1.0)
jam.transport["STOP"].click()
settle(0.2)
assert not L.playing
assert "OVERDUB_PLAY" in jam.transport and "REC_PLAY" in jam.transport
print("ok  LCD mirror follows the MPC; scroll = DATA +1; PLAY / STOP")

# 7. EDIT IN SEQ + TRACK, pad up when leaving with a pad down
jam._pick(1)
jam.edit.click()
settle(0.3)
assert win.stack.currentIndex() == 1 and sp.grid.active_pad == 1 and sp.pads.live.pad == 1
win.set_mode(J)
settle(0.2)
q = jam.pads.rects[3]
QTest.mousePress(jam.pads, Qt.LeftButton, Qt.NoModifier, q.center().toPoint())
assert calls["pad"][-1][:1] == (3,) and calls["pad"][-1][2]
win.set_mode(0)
settle(0.1)
assert calls["pad"][-1] == (3, 0, False) and not jam.held, calls["pad"][-1]
QTest.mouseRelease(jam.pads, Qt.LeftButton, Qt.NoModifier, q.center().toPoint())
assert calls["pad"][-1] == (3, 0, False), "no second pad up"
print("ok  EDIT IN SEQ + TRACK -> page 1, pad A02 picked (grid + PADS); leaving JAM sends the held pad up")

# 8. nothing written, no errors
assert not calls["writes"], calls["writes"]
assert not L.allow_writes
assert not errors, errors
win.close()
print(f"ok  no writes to the MPC, no Python errors ({time.time() - t0:.1f} s)")
print("ALL OK")
