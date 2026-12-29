"""
test_prog_browse.py - SAMPLE + PROG's LIVE side: the MPC's programs, against the VIRTUAL MPC (no hardware, no window).

    python test_prog_browse.py

Checks (since 28 Dec: a program LIST on the left instead of the PC / LIVE switch + program box):
    1. the list = "+ New from WAV…" + every program in the MPC's memory, ● on the MPC's own one, which the page
       shows by itself the first time; the LIVE EDIT button is the app's one switch (SEQ + TRACK's)
    2. picking another program shows ITS pads (sample names, settings from its own slot), read-only: controls
       off, a write is refused and nothing changes in the MPC's memory, even with LIVE EDIT on; the context
       line says so. SEQ + TRACK's pad panel is not dragged along (own reply tags) and has no program box
    3. "The MPC's program" = back to the program the pads play: editable, a change lands in the MPC's memory
    4. "+ New from WAV…" / another page: the programs view stops reading the MPC
    5. a program loaded on the MPC later shows up in the list by itself (re-read every RESCAN_MS), pick kept
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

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
import progedit as PE                                # noqa: E402
from duncehat import MainWindow                      # noqa: E402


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
win.set_mode(4)
page = win.samplepage
assert win.stack.currentWidget() is page
pads, live = page.livepads, page.livepads.live

# a second program in the MPC's memory, with its own sample on A01 and its own attack on A01
mpc.add_program("Other_Kit", P.DEFAULT_NOTES[1:48] + P.DEFAULT_NOTES[:1])
start = mpc.prog.rfind(b"Other_Kit") - 4
assert start % PE.PROG_SIZE == 0
idx = start // PE.PROG_SIZE                          # (slot 1)
o = start + PE.HEAD
mpc.prog[o:o + 16] = b"OTHER_KICK".ljust(16, b"\0")
mpc.prog[o + PE.FIELDS["attack"][1]] = 77
attack0 = PE.HEAD + PE.FIELDS["attack"][1]           # A01's attack in program #0 (Demo_Kit)

def rows():
    return [page.prog_list.item(r).text() for r in range(page.prog_list.count())]


def row_of(data):
    for r in range(page.prog_list.count()):
        if page.prog_list.item(r).data(Qt.UserRole) == data:
            return page.prog_list.item(r)
    raise AssertionError(f"no row for {data}: {rows()}")


def click_row(data):
    it = row_of(data)
    page.prog_list.setCurrentItem(it)
    page.prog_list.itemClicked.emit(it)


# ---- 1. the list
page._rescan_t.setInterval(200)                      # (10 s in the app)
wait(lambda: any("Other_Kit" in t for t in rows()), 15, "Other_Kit in the list")
wait(lambda: page.bottom.currentIndex() == 1 and live.active, 10, "the MPC's program shown by itself")
wait(lambda: live.rec is not None and live.prog == 0, 15, "the MPC's program read")
items = rows()
assert items[0] == "+  New from WAV…" and items[1].startswith("● 00  Demo_Kit") \
    and items[2].startswith(f"    {idx:02d}  Other_Kit"), items
assert page.prog_list.currentItem().data(Qt.UserRole) == 0
assert "the one the MPC's pads play" in pads.context.text(), pads.context.text()
# LIVE EDIT = the master button in the top bar (28 Dec); the page's own button is hidden but follows it
assert win.live_btn.isVisible() and not page.live_btn.isVisible() and not L.allow_writes \
    and win.live_btn.text() == "○  LIVE EDIT: OFF"
win.live_btn.click()
assert L.allow_writes and win.live_btn.isChecked() and win.live_btn.text() == "●  LIVE EDIT: ON"
assert page.live_btn.isChecked() and page.live_btn.text() == "LIVE EDIT  ON"
assert all(w.isEnabled() for w in pads.ctrl.values())
print(f"ok  1. list {items}; MPC's program shown first; LIVE EDIT button = the app's switch (on)")

# ---- 2. look at Other_Kit: read-only
seq_prog = win.seqpage.pads.live.prog
mine_a01 = live._names[0]
click_row(idx)
wait(lambda: live.prog == idx and live.rec is not None, 15, "Other_Kit read")
assert live.browsing and live.prog_name == "Other_Kit"
assert live.rec["names"][0] == "OTHER_KICK" and live.rec["attack"] == 77, live.rec
wait(lambda: page.programs.grid.names.get(0) == "OTHER_KICK", 10, "big pad A01 = OTHER_KICK")
assert not any(w.isEnabled() for w in pads.ctrl.values())
assert "Looking at program Other_Kit (read-only)" in pads.context.text(), pads.context.text()
assert "read-only" in page.programs.badge.text()
before = bytes(mpc.prog)
assert live.write("attack", 0, 10) is False
settle(0.5)
assert bytes(mpc.prog) == before, "browsing wrote into the MPC"
assert win.seqpage.pads.live.prog == seq_prog, "SEQ + TRACK's panel followed SAMPLE + PROG's reads"
assert win.seqpage.pads.prog_box.isHidden() and pads.prog_box.isHidden()
print("ok  2. Other_Kit: A01 = OTHER_KICK, attack 77, controls off, write refused, MPC memory unchanged; "
      "SEQ + TRACK's panel untouched")

# ---- 3. back to the MPC's program: editable
click_row(0)
wait(lambda: live.prog == 0 and live.rec is not None and live._names[0] == mine_a01, 15, "Demo_Kit read again")
assert live.view is None and not live.browsing and all(w.isEnabled() for w in pads.ctrl.values())
old = mpc.prog[attack0]
assert live.write("attack", 0, 33)
wait(lambda: mpc.prog[attack0] == 33 and live._w is None, 10, "attack written")
assert live.write("attack", 0, old)
wait(lambda: mpc.prog[attack0] == old and live._w is None, 10, "attack back")
print(f"ok  3. back to Demo_Kit (A01 = '{mine_a01}'): attack 33 written into the MPC and back to {old}")

# ---- 3b. right-click a setting > "on all 48 pads": every pad of the MPC's own program, one HISTORY row, other
#      programs untouched; it stops when another program is selected on the MPC
fx = [PE.PROG_BASE - P.PROG_BASE + PE.HEAD + p * PE.PAD_SIZE + 0x92 for p in range(48)] if hasattr(P, "PROG_BASE") \
    else [attack0 - 0x66 + p * PE.PAD_SIZE + 0x92 for p in range(48)]
rows_, said = [], []
live.logged.connect(rows_.append)
live.message.connect(said.append)
before = bytes(mpc.prog)
assert live.write_all("fxsend", 0, 2) and not live.write_all("fxsend", 0, 1), "second one refused while busy"
wait(lambda: live._w is None and not live._queue, 30, "48 pads written")
assert [mpc.prog[a] for a in fx] == [2] * 48, [mpc.prog[a] for a in fx]
changed = [i for i in range(len(before)) if before[i] != mpc.prog[i]]
assert set(changed) <= set(fx), "only the Eff send bytes changed"
assert rows_ == ["Eff send → FX2 on all 48 pads"], rows_
assert live.write_all("fxsend", 0, 0)
wait(lambda: live._bulk and live._bulk["ok"] >= 3, 20, "a few pads done")
mpc_prog0 = live.prog
live._w and live._bulk_stop("test")
wait(lambda: live._w is None and not live._queue, 10, "stopped")
assert "of 48 pads (stopped" in rows_[-1], rows_
assert live.write_all("fxsend", 0, 0)
wait(lambda: live._w is None and not live._queue, 30, "all off again")
assert bytes(mpc.prog) == before, "everything back"
pads._all_menu("fxsend", pads.ctrl["fxsend"], pads.ctrl["fxsend"].rect().center())
menu_ = app.activePopupWidget()
assert menu_ and "Eff send: Off on all 48 pads" in menu_.actions()[0].text(), menu_ and menu_.actions()[0].text()
menu_.close()
print("ok  3b. Eff send on all 48 pads: 48 bytes changed, one HISTORY row, stops half way and says so, menu item")

# ---- 5. a program loaded on the MPC later (a LOAD or a bounce) shows up by itself
mpc.add_program("New_Kit", P.DEFAULT_NOTES)
wait(lambda: any("New_Kit" in t for t in rows()), 15, "New_Kit in the list without reopening the page")
assert page.prog_list.currentItem().data(Qt.UserRole) == 0, "the rescan changed the picked program"
n = page.prog_list.count()
settle(1.0)
assert page.prog_list.count() == n, "the list grew or shrank with nothing new on the MPC"
print(f"ok  5. New_Kit loaded on the MPC: in the list after a rescan, pick kept, {n - 1} programs")

# ---- 4. the editor, another page
click_row("new")
assert page.bottom.currentIndex() == 0 and not live.active
click_row(0)
assert live.active
win.set_mode(1)
assert not live.active
win.seqpage._set_live(False)
print("ok  4. editor / another page: the programs view stops reading the MPC")
page.shutdown()
win.close()
print("ALL OK")
