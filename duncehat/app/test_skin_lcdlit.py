"""
test_skin_lcdlit.py - the "LCD Lit" skin against the VIRTUAL MPC (no hardware).

    python test_skin_lcdlit.py

Checks:
    1. the window builds with the skin and opens on DIVE; DIVE opens with set_mode and with its switch button;
       the 5 normal tabs still open
    2. the big LCD shows what the MPC shows (the same codes as the strip's mirror)
    3. DIVE's keys: F6 = MODE + PAD 6 (the virtual MPC shows its PROGRAM screen), M = MAIN, arrows, PgUp, Enter, Esc,
       a click on a key cap; and NOT on another page (F6 / PgUp on SEQ + TRACK leave DIVE alone)
    4. PROGRAMS: lists the sequences + tracks with their program, a click shows that program's pads (some played,
       some not), a double-click opens the track in SEQ + TRACK (the MPC's sequence, and another sequence)
    5. nothing raised
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)
import skins
from skins import lcdlit

ERRORS = []
sys.excepthook = lambda t, v, tb: (ERRORS.append(f"{t.__name__}: {v}"), sys.__excepthook__(t, v, tb))   # kept + printed


def settle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def wait(cond, secs=10.0, what=""):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("timeout: " + what)


def ok(cond, text):
    print(("  ok  " if cond else "  FAIL ") + text)
    if not cond:
        raise SystemExit(1)


t0 = time.time()
print("1. window + pages")
win = skins.test_window("lcdlit", demo=True)
win.resize(1920, 1010)
win.show()
win.activateWindow()
settle(1.0)
page = win.dive
dive = win.stack.indexOf(page)
ok(win.skin_id == "lcdlit" and dive == 6, f"skin built, DIVE is page {dive}")
ok(win.stack.currentIndex() == dive and not win.remote.isVisible(), "the app opens on DIVE, without the strip")
for i in range(6):                                   # the 6 normal tabs (EFFECTS = 5, 28 Dec)
    win.set_mode(i)
    settle(0.2)
    ok(win.stack.currentIndex() == i, f"normal tab {i} ({win.switch.btns[i].text()}) opens")
win.switch.btns[dive].click()
settle(0.3)
ok(win.stack.currentIndex() == dive and win.switch.btns[dive].isChecked(), "DIVE opens with its switch button")
win.set_mode(1)
settle(0.2)
win.set_mode(dive)
settle(0.3)
ok(win.stack.currentIndex() == dive, "DIVE opens with set_mode")

print("2. big LCD")
face = page.face
wait(lambda: face.lcd.state.codes == win.mirror.state.codes and "Sq" in face.lcd.state.text(), 8, "LCD mirror")
ok(True, f"big LCD = the strip's mirror: {face.lcd.state.text()[:16]!r}")
ok(face.lcd.width() >= 528 and abs(face.lcd.width() / face.lcd.height() - 4.4) < 0.3,
   f"big LCD {face.lcd.width()}x{face.lcd.height()} (the 4.4 : 1 shape)")

print("3. keys")
page.setFocus()
wait(lambda: QApplication.focusWidget() is page, 3, "DIVE has the keyboard")
page.done.clear()
QTest.keyClick(page, Qt.Key_F6)
wait(lambda: "Program" in face.lcd.state.text(), 6, "PROGRAM screen after F6")
ok(page.done == ["mode5"], f"F6 = MODE + PAD 6: the MPC shows {face.lcd.state.text()[:16]!r}")
ok(face.trail_keys and "PAD 6" in face.trail_keys[-1], f"the trail shows it: {face.trail_keys[-1]!r}")
for key, want in ((Qt.Key_Right, "CURSOR_RIGHT"), (Qt.Key_Down, "CURSOR_DOWN"), (Qt.Key_PageUp, ("DATA", 1)),
                  (Qt.Key_PageDown, ("DATA", -1)), (Qt.Key_Escape, "FULL_LEVEL"), (Qt.Key_Return, "LEVELS_12")):
    QTest.keyClick(page, key)
    settle(0.15)
    ok(page.done[-1] == want, f"key {key.name} -> {want}")
QTest.keyClick(page, Qt.Key_M)
wait(lambda: "Sq" in face.lcd.state.text(), 6, "main screen after M")
ok(page.done[-1] == "SEQUENCE", "M = MAIN: back on the main screen")
face.buttons["CURSOR_UP"].click()
ok(page.done[-1] == "CURSOR_UP", "a click on a key cap")
wait(lambda: any(m.isVisible() for m in face.log_lcds), 3, "dive log")
ok(len(face.log_texts) >= 2, f"the dive log kept {len(face.log_texts)} screens")
win.set_mode(1)
settle(0.3)
win.seqpage.grid.setFocus()
settle(0.1)
page.done.clear()
for key in (Qt.Key_F6, Qt.Key_PageUp, Qt.Key_M):
    QTest.keyClick(win.seqpage.grid, key)
settle(0.3)
ok(page.done == [], "DIVE's keys do nothing on SEQ + TRACK")
win.set_mode(dive)
settle(0.3)

print("4. PROGRAMS")
pp = page.progs
wait(lambda: pp.tree.topLevelItemCount() >= 3, 15, "sequences listed")
rows, _ = lcdlit.program_rows(win.seqpage)
tracks = [r for r in rows if r["track"]]
ok(len(tracks) >= 4 and all(r["program"] == "Demo_Kit" for r in tracks),
   f"{len(tracks)} tracks in {len({r['seq'] for r in rows})} sequences, program Demo_Kit")
top = pp.tree.topLevelItem(0)
ok(top.text(0).startswith("01") and top.childCount() >= 3, f"first group: {top.text(0)!r}, {top.childCount()} tracks")
pp._clicked(top.child(1), 0)
wait(lambda: pp.pads.known, 6, "pad map of the program")
ok(pp.sel_prog == "Demo_Kit" and 0 < len(pp.pads.played) < 48,
   f"click = program pads: {len(pp.pads.played)} played, {48 - len(pp.pads.played)} free")
pp._view(True)
ok(pp.tree.topLevelItem(0).text(0).startswith("Demo_Kit"), "BY PROGRAM groups by program")
pp._view(False)
it = pp.tree.topLevelItem(0).child(1)
seq, track = it.data(0, Qt.UserRole)[:2]
pp._double(it, 0)
wait(lambda: win.seqpage.grid.focus_track == track, 5, "track focused")
ok(win.stack.currentIndex() == 1, f"double-click = SEQ + TRACK on sequence {seq:02d} track {track:02d}")
win.set_mode(dive)
settle(0.5)
other = next(pp.tree.topLevelItem(i) for i in range(pp.tree.topLevelItemCount())
             if pp.tree.topLevelItem(i).childCount() and not pp.tree.topLevelItem(i).text(0).startswith("01"))
it = other.child(0)
seq, track, _p, name = it.data(0, Qt.UserRole)
pp._double(it, 0)
wait(lambda: win.seqpage.live.seq and win.seqpage.live.seq["name"] == name, 20, f"MPC on sequence {name}")
wait(lambda: win.seqpage.grid.focus_track == track, 5, "track focused after the switch")
ok(win.stack.currentIndex() == 1, f"double-click on another sequence: the MPC went to {seq:02d} {name}, track {track:02d}")

print("5. errors")
ok(not ERRORS, "nothing raised" + ("" if not ERRORS else ": " + "; ".join(ERRORS)))
print(f"ALL OK ({time.time() - t0:.0f} s)")
sys.stdout.flush()
os._exit(0)                     # (skip tearing down the link's thread: it would only print a warning)
