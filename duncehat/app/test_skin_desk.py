"""
test_skin_desk.py - the "Mixing Desk" skin (skins/desk.py) against the VIRTUAL MPC (no hardware).

    python test_skin_desk.py [folder]        (folder: also save pictures of the DESK page there)

Checks:
    1. the window builds with the skin and opens on DESK; its switch button and set_mode open it; the 5 normal tabs
       still open; LiveSeq watches the MPC while DESK or SEQ + TRACK is shown, not on the other tabs
    2. one strip per track of the SEQ page's list, with the same name / note count
    3. LIVE EDIT off: M is refused (stays off on the MPC and on the desk), the fader is greyed with the reason;
       the desk's LIVE EDIT button flips the SEQ page's switch
    4. M / S on a strip change the MPC (through the SEQ page) and get a HISTORY row; a mute made in the SEQ list
       shows up on the desk
    5. the activity LED lights for a note of its track and fades out again (its timer stops)
    6. the velocity fader: one job = the track's notes × the %, one HISTORY row, Ctrl+Z puts them back
    7. SELECT moves the MPC to the track, OPEN highlights it in SEQ + TRACK and goes there
    8. 1600 x 900 still shows the strips; many tracks (48) scroll sideways; nothing raised
"""
import os
import sys
import time
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)
OUT = sys.argv[1] if len(sys.argv) > 1 else None

import skins                                     # noqa: E402  (after the QApplication)

errors, failed = [], []


def hook(t, v, tb):                              # an exception in a Qt slot lands here: count it as a failure
    errors.append(f"{t.__name__}: {v}")
    traceback.print_exception(t, v, tb)


sys.excepthook = hook


def check(ok, text):
    print(("ok    " if ok else "FAIL  ") + text)
    if not ok:
        failed.append(text)


def wait(cond, secs=10.0, what=""):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    check(False, "timeout: " + what)
    return False


def settle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def shot(win, name):
    if OUT:
        win.grab().save(os.path.join(OUT, name))


t0 = time.time()
win = skins.test_window("desk", demo=True)
win.resize(1920, 1010)
win.show()
desk, sp, link = win.desk, win.seqpage, win.link
hist = win.project.history
D = win.stack.indexOf(desk)

# 1. the window, the page, the tabs
check(win.skin_id == "desk", "window built with the Mixing Desk skin")
check(win.stack.currentIndex() == D, "the app opens on DESK")
check(win.switch.btns[D].text() == "DESK", "DESK button on the mode switch")
wait(lambda: desk.strips, 15, "strips after the first read of the sequence")
settle(0.3)
check(sp.live.active, "LiveSeq watches the MPC while DESK is shown")
for i in range(5):
    win.set_mode(i)
    settle(0.3)
    check(win.stack.currentIndex() == i and win.stack.currentWidget().isVisible(), f"normal tab {i} opens")
    if i == 0:
        check(not sp.live.active, "MPC MODE: LiveSeq doesn't watch (like the Original)")
    if i == 1:
        check(sp.live.active, "SEQ + TRACK: LiveSeq watches")
win.switch.btns[D].click()
settle(0.3)
check(win.stack.currentIndex() == D and sp.live.active, "the DESK button opens it again, the watch is back on")

# 2. one strip per listed track
check(list(desk.strips) == sorted(sp.rows), f"one strip per track of the SEQ list: {sorted(sp.rows)}")
check(all(st.name.text() == sp.rows[n].name.text() and st.cnt.text().split()[0] == sp.rows[n].cnt.text()
          for n, st in desk.strips.items()), "names and note counts like the SEQ list")
seq = sp.live.seq
nums = [n for n in desk.strips if not seq["tracks"][n]["muted"]]
a, b = nums[0], nums[1]
sa = desk.strips[a]

# 3. LIVE EDIT off
check(not link.allow_writes, "LIVE EDIT starts off")
sa.mute.click()
settle(0.5)
check(not sa.mute.isChecked() and not seq["tracks"][a]["muted"], "M refused while LIVE EDIT is off (desk + MPC)")
check(not sa.fader.isEnabled() and "LIVE EDIT" in sa.fader.toolTip() and sa.scale.text() == "LIVE EDIT off",
      "fader greyed with the reason")
desk.live_btn.click()
settle(0.3)
check(link.allow_writes and sp.writes.isChecked(), "the desk's LIVE EDIT button switches the SEQ page's LIVE EDIT on")
wait(lambda: sa.fader.isEnabled(), 3, "fader enabled with LIVE EDIT on")

# 4. M / S through the SEQ page
n0 = len(hist.entries)
sa.mute.click()
wait(lambda: seq["tracks"][a]["muted"], 10, "mute from the desk reaches the MPC")
settle(0.2)
check(sa.mute.isChecked() and sp.rows[a].mute.isChecked(), f"track {a:02d} muted: desk and SEQ list agree")
check(len(hist.entries) > n0, "the mute got a HISTORY row")
sa.mute.click()
wait(lambda: not seq["tracks"][a]["muted"], 10, "unmute from the desk")
sp.rows[b].mute.click()                          # the SEQ list's own M: the desk must mirror it
wait(lambda: seq["tracks"][b]["muted"], 10, "mute from the SEQ list")
settle(0.2)
check(desk.strips[b].mute.isChecked(), f"a mute made in the SEQ list shows on the desk (track {b:02d})")
desk.strips[b].mute.click()
wait(lambda: not seq["tracks"][b]["muted"], 10, "unmute again")
sa.solo.click()
wait(lambda: sp.rows[a].solo.isChecked(), 10, "solo from the desk")
settle(0.2)
check(sa.solo.isChecked(), f"track {a:02d} soloed: desk and SEQ list agree")
sa.solo.click()
wait(lambda: not sp.rows[a].solo.isChecked(), 10, "solo off from the desk")
settle(0.2)
check(not sa.solo.isChecked(), "solo off shows on the desk")

# 5. activity LED
lit_t = next(n for n, st in desk.strips.items() if st.notes and n != link.mpc_track)
note = next(iter(desk.strips[lit_t].notes))
dark = [n for n, st in desk.strips.items() if note not in st.notes and n != link.mpc_track]
link.note_in.emit(note, 110, 0)
check(desk.strips[lit_t].led.level > 0 and desk._leds.isActive(), f"note {note} in: track {lit_t:02d}'s LED lights")
check(all(desk.strips[n].led.level == 0 for n in dark), "tracks without that note stay dark")
shot(win, "desk_led.png")
wait(lambda: not desk._leds.isActive(), 3, "LEDs fade out and the timer stops")
link.note_in.emit(note, 0, 0)                    # a note off never lights anything
check(not desk._leds.isActive(), "note off: no flash")

# 6. the velocity fader (seqtools: one job, one HISTORY row, undoable)
ft = max(desk.strips, key=lambda n: len(desk.strips[n].vels))
fs = desk.strips[ft]
mine = lambda: [e["vel"] for e in sp.live.seq["notes"] if e["track"] == ft]   # noqa: E731
before = mine()
want = [max(1, min(127, round(v * 150 / 100))) for v in before]
fs.fader.setValue(150)
check("→" in fs.read.text() and fs.scale.text() == "VEL ×150%", f"dragging shows the preview: {fs.read.text()}")
shot(win, "desk_fader.png")
n0 = len(hist.entries)
fs.fader.sliderReleased.emit()                   # (what letting go of the cap does)
check(fs.fader.value() == 100, "the fader springs back to 100 %")
wait(lambda: mine() == want and len(hist.entries) == n0 + 1, 10, "velocities × 150 % on the MPC")
check(len(hist.entries) == n0 + 1 and f"Track {ft:02d}" in hist.entries[-1].label,
      f"one HISTORY row: {hist.entries[-1].label!r}")
wait(lambda: fs.avg == round(sum(want) / len(want)), 3, "the meter shows the new average")
win._undo()
wait(lambda: mine() == before, 10, "Ctrl+Z puts the velocities back")
fs.fader.setValue(30)
fs.fader.mouseDoubleClickEvent(None)
check(fs.fader.value() == 100, "double-click = back to 100 % (nothing written)")

# 7. SELECT / OPEN
target = next(n for n in desk.strips if n != link.mpc_track)
desk.strips[target].select.click()
wait(lambda: link.mpc_track == target, 20, f"SELECT: the MPC goes to track {target:02d}")
wait(lambda: desk.strips[target].property("mpc") is True, 3, "the desk marks the MPC's track")
desk.strips[target].open.click()
settle(0.3)
check(win.stack.currentIndex() == 1 and sp.grid.focus_track == target, "OPEN: highlighted in SEQ + TRACK")

# 8. other sizes, many tracks
win.set_mode(D)
win.resize(1600, 900)
settle(0.5)
check(all(st.isVisible() and st.height() > 300 for st in desk.strips.values()), "1600 x 900: strips still fit")
shot(win, "desk_1600.png")
sp.all48_btn.click()                             # the SEQ page's 48 button: every track listed
wait(lambda: len(desk.strips) == 48, 15, "48 strips")
settle(0.3)
check(desk.scroll.horizontalScrollBar().maximum() > 0, "many strips scroll sideways")
shot(win, "desk_48.png")

check(not errors, "nothing raised" + (f": {errors}" if errors else ""))
print(f"{time.time() - t0:.1f} s")
link.stop() if hasattr(link, "stop") else None
if failed:
    print(f"{len(failed)} FAILED")
    sys.exit(1)
print("ALL OK")
