"""
test_skin_nightglass.py - the Night Glass skin (skins/nightglass.py) against the VIRTUAL MPC (offscreen, no hardware).

    python test_skin_nightglass.py [folder]      (folder: also save a picture of SEQ + TRACK with the dock there)

Checks:
    1. the window builds with the skin: its colours are in theme.C, it opens in SEQ + TRACK, and stack page 1 is
       now a splitter holding win.seqpage + the history dock (so set_mode(1) and the SEQ + TRACK button still work);
       the notes are cyan (grid.BANK_COLS, the list seqtrack.py shares, changed in place)
    2. the 5 normal tabs open, through set_mode and through their switch buttons; the HISTORY tab is untouched
    3. the big UNDO / REDO buttons: grey with nothing to undo; a mute click (LIVE EDIT on) lights UNDO and names
       the change; UNDO puts the mute back on the virtual MPC (through win._undo, the live undo journal), then
       REDO does it again; while the undo runs on the MPC both buttons are grey
    4. fold / unfold (button and Ctrl+H): the grid gets the room, the rail still undoes
    5. window sizes: 1600 x 900 is not made wider; a narrow window folds the dock by itself, a wide one brings
       it back
    6. the glass tint over the grid lets the mouse through (clicks still reach the grid)
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSplitter

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)
OUT = sys.argv[1] if len(sys.argv) > 1 else None

import skins                                   # noqa: E402  (after the QApplication)
import grid                                    # noqa: E402
import seqtrack                                # noqa: E402
import theme                                   # noqa: E402
from skins import nightglass as NG             # noqa: E402

T0 = time.time()


def wait(cond, secs=15.0, what=""):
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


# 1. the window, with the skin
win = skins.test_window(NG.ID, demo=True)
win.resize(1920, 1010)
win.show()
win.activateWindow()
settle(0.3)
page, hist, L = win.seqpage, win.project.history, win.link
split, dock = win.nightglass_split, win.nightglass_dock
assert win.skin_id == "nightglass"
assert theme.C["accent"] == NG.CYAN and theme.C["bg"] == NG.NAVY_BG
assert win.stack.count() == 6, win.stack.count()          # 6 normal tabs (EFFECTS, 28 Dec)
assert isinstance(win.stack.widget(1), QSplitter) and win.stack.widget(1) is split
assert split.widget(0) is page and split.widget(1) is dock and page.isVisible()
assert win.stack.currentIndex() == 1 and win.switch.btns[1].isChecked(), "should open in SEQ + TRACK"
assert dock.panel.h is hist and win.history.h is hist          # two panels, one history
assert grid.BANK_COLS == NG.NOTE_COLS and seqtrack.BANK_COLS is grid.BANK_COLS, grid.BANK_COLS   # cyan notes
assert len(set(grid.BANK_COLS)) == 4                           # banks A-D still look different
print("ok  1. builds with Night Glass: opens in SEQ + TRACK, page 1 = splitter(seqpage, dock), cyan notes")

# 2. the normal tabs
for i in range(5):
    win.set_mode(i)
    assert win.stack.currentIndex() == i and win.switch.btns[i].isChecked(), i
for i in (3, 0, 4, 2, 1):
    win.switch.btns[i].click()
    app.processEvents()
    assert win.stack.currentIndex() == i, i
assert page.isVisible() and dock.isVisible()
assert win.history.isVisibleTo(win.stack.widget(3)), "the HISTORY tab keeps its own panel"
print("ok  2. all 5 tabs open via set_mode and the switch; HISTORY tab unchanged")

# 3. big UNDO / REDO against the virtual MPC
wait(lambda: L.connected and page.live.seq is not None, 20, "sequence read")
live = page.live
settle(0.3)
assert not dock.undo_b.isEnabled() and not dock.redo_b.isEnabled(), "nothing to undo yet"
assert "nothing" in dock.undo_l.text()
page._set_live(True)                           # LIVE EDIT on (the page's own switch)
tm = sorted(page.rows)[0]
was = bool(live.seq["tracks"][tm]["muted"])
page.rows[tm].mute.click()                     # an edit through the page's guarded writer
wait(lambda: hist.can_undo() and not hist.busy, 20, "mute in the history")
wait(lambda: bool(live.seq["tracks"][tm]["muted"]) == (not was), 20, "mute on the MPC")
assert dock.undo_b.isEnabled() and dock.rail_undo.isEnabled(), "UNDO lights up after an edit"
assert "nothing" not in dock.undo_l.text() and dock.undo_l.text(), dock.undo_l.text()
assert not dock.redo_b.isEnabled()
if OUT:
    win.grab().save(os.path.join(OUT, "nightglass_undo.png"))
dock.undo_b.click()
if hist.busy:                                  # live undo: it runs on the MPC for a moment
    assert not dock.undo_b.isEnabled() and not dock.redo_b.isEnabled(), "grey while the MPC works"
    assert NG.SHOUT in dock.warn.styleSheet(), "the status line shouts while busy"
wait(lambda: not hist.busy, 20, "undo done")
wait(lambda: bool(live.seq["tracks"][tm]["muted"]) == was, 20, "mute back on the MPC")
assert dock.redo_b.isEnabled() and not dock.undo_b.isEnabled(), (dock.undo_b.isEnabled(), dock.redo_b.isEnabled())
dock.redo_b.click()
wait(lambda: not hist.busy, 20, "redo done")
wait(lambda: bool(live.seq["tracks"][tm]["muted"]) == (not was), 20, "mute again on the MPC")
assert dock.undo_b.isEnabled() and not dock.redo_b.isEnabled()
print(f"ok  3. UNDO / REDO: track {tm:02d} mute undone and redone on the virtual MPC, buttons follow the history")

# 4. fold / unfold
dock.fold()
settle(0.1)
assert dock.folded() and dock.width() == NG.RAIL_W, dock.width()
folded_w = page.width()
assert folded_w > 1920 - 120, folded_w                          # the grid got the room
assert dock.rail_undo.isEnabled()
dock.rail_undo.click()                         # the rail's ↶ is the same undo
wait(lambda: not hist.busy, 20, "rail undo")
wait(lambda: bool(live.seq["tracks"][tm]["muted"]) == was, 20, "rail undo on the MPC")
dock.unfold()
settle(0.1)
assert not dock.folded() and NG.DOCK_MIN <= dock.width() <= NG.DOCK_MAX, dock.width()
page.grid.setFocus()
QTest.keyClick(page.grid, Qt.Key_H, Qt.ControlModifier)        # Ctrl+H (the shortcut on the splitter)
settle(0.1)
ctrl_h = dock.folded()
if ctrl_h:
    QTest.keyClick(page.grid, Qt.Key_H, Qt.ControlModifier)
    settle(0.1)
    assert not dock.folded()
print(f"ok  4. fold / unfold: rail {NG.RAIL_W} px, page {folded_w} px when folded, rail undo works"
      + ("" if ctrl_h else " (Ctrl+H not delivered offscreen: skipped)"))

# 5. window sizes. Qt's offscreen plugin on Windows draws text ~2.2x wide (see test_layout.py), so the Original's
# minimum width is already over 1600 there: these checks only mean something on Linux or in the real app
WIDE_TEXT = sys.platform == "win32"
if WIDE_TEXT:
    print("note: offscreen on win32 draws text 2.2x wide: window-size checks skipped (look at the real app)")
else:
    win.resize(1600, 900)
    settle(0.4)
    assert win.width() <= 1600, f"window made wider: {win.width()}"
    assert dock.folded() or dock.width() >= NG.DOCK_MIN
    w1600 = "rail" if dock.folded() else f"{dock.width()} px"
    win.resize(1280, 800)                          # narrower than the page + dock: folds by itself
    settle(0.4)
    assert dock.folded() and dock.auto, "too narrow: the dock folds itself"
    win.resize(1920, 1010)
    settle(0.4)
    assert not dock.folded(), "wide again: the dock comes back"
    print(f"ok  5. 1600 x 900 stays 1600 wide (dock: {w1600}); 1280 folds the dock, 1920 brings it back")

# 6. the glass tint lets the mouse through
tint = next(c for c in page.grid.children() if isinstance(c, NG.GlassTint))
assert tint.testAttribute(Qt.WA_TransparentForMouseEvents) and tint.geometry() == page.grid.rect()
mid = page.grid.rect().center()
assert page.grid.childAt(mid) is not tint
print("ok  6. glass tint covers the grid and is transparent for the mouse")

page._set_live(False)
win.close()
print(f"ALL OK  ({time.time() - T0:.1f} s)")
