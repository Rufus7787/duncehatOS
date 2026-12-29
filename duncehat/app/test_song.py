"""
test_song.py - the SONG tab (songpage.py / song.py) against the VIRTUAL MPC.

    python test_song.py

Checks:
    1. bytes <-> steps: build / parse, HOLD, STOP, names, length; the record is the one the MPC's own routines made
    2. SONG opens = read from the MPC: 20 songs, the steps of song 1; LIVE EDIT off = grey, refused, nothing written
    3. LIVE EDIT on: three quick double-clicks = three steps, in order; the OS makes its bar tables again each time
    4. repeats (typing, HOLD, STOP), sequence, move, duplicate, remove, name
    5. HISTORY: undo everything = the old bytes again, redo = the new ones
    6. a new song on an unused number, copy only to an unused one, delete + undo
    7. a change made on the MPC: shows up by itself; the app's write on the old state is refused, the MPC's stays
    8. Play song: another song = selected first; from the Repeats line; the playing step is marked; no edits while playing
    9. MIDI Screen v21: reading + playing fine, the MPC's current song can't be changed, another song can
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)

import link as LK                                     # noqa: E402
import protocol as P                                  # noqa: E402
import song as SG                                     # noqa: E402

made = []
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport
from duncehat import MainWindow                       # noqa: E402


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


# ---- 1. bytes
steps = [(10, 1), (9, 3), (3, SG.HOLD), (4, SG.STOP)]
rec = SG.build("Song01", steps)
assert len(rec) == 532 and SG.parse(rec) == {"name": "Song01", "used": True, "steps": steps}
assert rec[0x14:0x19] == bytes([10, 9, 3, 4, 0]) and rec[0x114:0x119] == bytes([1, 3, 0xFF, 0, 1])
# what the OS's own routines made in the emulator (select 1, seq 10, step 2, seq 9, repeats 3): the same bytes
osrec = b"Song01" + bytes(11) + b"\x01" + bytes(2) + bytes([10, 9]) + bytes(254) + bytes([1, 3]) + b"\x01" * 254
assert SG.build("Song01", [(10, 1), (9, 3)]) == osrec
assert SG.rec_addr(21) == 0x881DB59C, "the songs end where the sequences start"
assert SG.clean_name("  Gravité 2026 long") == "Gravit 202" and SG.parse(bytes(532))["steps"] == []
assert len(SG.parse(SG.build("x", [(1, 1)] * 250))["steps"]) == 250
for bad in ([(0, 1)], [(100, 1)], [(1, 100)], [(1, -2)], [(1, 1)] * 251):
    try:
        SG.build("x", bad)
        raise SystemExit(f"{bad[:1]} accepted")
    except ValueError:
        pass
info = {1: (4, 120.0), 2: (8, 60.0)}.get
assert SG.length([(1, 2), (2, 1), (5, 1)], info) == (16, 48.0, False)
assert SG.length([(1, 1), (2, SG.HOLD), (1, 9)], info) == (12, 40.0, True)
assert SG.length([(1, 1), (1, SG.STOP), (1, 9)], info) == (4, 8.0, False)
print("ok  1. record <-> steps, HOLD / STOP, names, 250 steps, length; same bytes as the MPC's own routines")

# ---- 2. read, LIVE EDIT off
win = MainWindow(demo=True)
win.resize(1600, 980)
win.show()
L = win.link
wait(lambda: made and L.connected and L.version, 15, "virtual MPC up")
mpc = made[0]
said = []
win.songs.message.connect(said.append)
win.set_mode(6)
page, S = win.songpage, win.songs
page.timer.setInterval(150)
assert win.stack.currentWidget() is page
wait(lambda: S.known() and page.seqs.used is not None, 8, "first read")
settle(0.3)
START = [(3, 2), (7, 1), (12, 1), (3, 1)]
mpc_steps = lambda n=1: SG.parse(bytes(mpc.songs[n * SG.REC:(n + 1) * SG.REC]))["steps"]
rows = lambda: [[page.steps.topLevelItem(i).text(c) for c in range(5)] for i in range(page.steps.topLevelItemCount())]
assert S.song()["steps"] == START and S.current == 1 and len(S.heads) == 20
assert page.songs.topLevelItemCount() == 20 and page.songs.topLevelItem(0).text(0) == "● 01"
assert rows()[0] == ["001", "03  Verse", "×2", "8", "0:00"] and rows()[1][1] == "07  Chorus", rows()
assert "bars" in page.total.text() and page.name.text() == "Song01"
before = bytes(mpc.songs)
assert not page.btns["del"].isEnabled() and "LIVE EDIT is off" in page.state.text(), page.state.text()
page.seq_tree.itemDoubleClicked.emit(page.seq_tree.topLevelItem(0), 0)
settle(0.4)
assert "LIVE EDIT is off" in said[-1] and bytes(mpc.songs) == before and mpc.song_tables == 0
print("ok  2. SONG read: 20 songs, song 1's four steps with names, bars, times; LIVE EDIT off = refused, nothing written")

# ---- 3. add
win.live_btn.click()
wait(lambda: page.btns["del"].isEnabled(), 2, "controls on")
item = lambda num: next(page.seq_tree.topLevelItem(i) for i in range(page.seq_tree.topLevelItemCount())
                        if page.seq_tree.topLevelItem(i).data(0, Qt.UserRole) == num)
idle = lambda: not S.busy() and not page._queue
for num in (7, 12, 1):
    page.seq_tree.itemDoubleClicked.emit(item(num), 0)
wait(lambda: len(mpc_steps()) == 7 and idle(), 15, "three steps")
assert mpc_steps() == START + [(7, 1), (12, 1), (1, 1)] == S.song()["steps"], mpc_steps()
assert mpc.song_tables == 3 and page._row == 6
hist = win.project.history
edits = lambda: [e for e in hist.entries if e.kind == "live"]
assert len(edits()) == 3 and "SONG · Song 01: step 7 + 01" in edits()[-1].label, edits()[-1].label
print("ok  3. three quick double-clicks = three steps in order, the OS's bar tables made again after each, 3 undo rows")


# ---- 4. edit a step
def choose(i):
    page.steps.setCurrentItem(page.steps.topLevelItem(i))


def landed(want, what):
    wait(lambda: mpc_steps() == want and idle(), 8, f"{what}: {mpc_steps()}")
    assert S.song()["steps"] == want


w = mpc_steps()
choose(1)
assert page.step_l.text() == "Step 002" and page.seq_box.currentData() == 7 and page.rep_box.value() == 1
page.rep_box.setValue(4)
w[1] = (7, 4)
landed(w, "repeats 4")
assert page.rep_box.value() == 4 and rows()[1][2] == "×4"
page.rep_box.lineEdit().setText("hold")
page.rep_box.interpretText()
w[1] = (7, SG.HOLD)
landed(w, "HOLD typed")
assert page.rep_box.text() == "HOLD" and "HOLD" in page.total.text()


def type_rep(text):                                    # key by key, like you do: setText() above skips Qt's check
    box = page.rep_box.lineEdit()
    box.selectAll()
    QTest.keyClicks(box, text)
    QTest.keyClick(box, Qt.Key_Return)


for text, r in (("stop", SG.STOP), ("HOLD", SG.HOLD), ("12", 12), ("hold", SG.HOLD)):
    type_rep(text)
    w[1] = (7, r)
    landed(w, f"{text} typed key by key")
type_rep("ho")                                         # not a value: the old one stays
settle(0.7)
assert mpc_steps() == w and page.rep_box.value() == SG.HOLD, (mpc_steps(), page.rep_box.text())
page.rep_box.setValue(0)
w[1] = (7, SG.STOP)
landed(w, "STOP")
assert rows()[1][2] == "STOP" and rows()[3][4] == ""
page.rep_box.setValue(5)
choose(2)                                              # another step before the wait is over: it was for step 2
w[1] = (7, 5)
landed(w, "repeats before switching step")
assert page._row in (1, 2) and mpc_steps()[2] == (12, 1)
choose(2)
page.seq_box.setCurrentIndex(page.seq_box.findData(1))
page.seq_box.activated.emit(page.seq_box.currentIndex())
w[2] = (1, 1)
landed(w, "sequence of step 3")
page.btns["up"].click()
w[1], w[2] = w[2], w[1]
landed(w, "up")
assert page._row == 1
page.btns["down"].click()
page.btns["down"].click()                              # (quick: the second one waits)
w = [w[0], w[2], w[3], w[1]] + w[4:]
landed(w, "down twice")
assert page._row == 3
page.btns["dup"].click()
w.insert(4, w[3])
landed(w, "duplicate")
page.btns["del"].click()
del w[4]
landed(w, "remove")
page.name.setText("Gravity")
page.name.setModified(True)
page.name.editingFinished.emit()
wait(lambda: bytes(mpc.songs[SG.REC:SG.REC + 8]) == b"Gravity\0" and idle(), 5, "name")
assert mpc_steps() == w and page.songs.topLevelItem(0).text(1) == "Gravity"
real_peek, bad = mpc.peek, []


def one_bad_read(times):
    """The next `times` read-backs of song 1's repeats come in wrong (once on HW 2026-12-29: a false alarm)."""
    bad[:] = [times]

    def peek(addr, n):
        got = real_peek(addr, n)
        at = SG.rec_addr(1) + SG.REPS
        if addr <= at < addr + n and bad[0] and S._job and S._job.get("poked"):
            bad[0] -= 1
            got = list(got)
            got[at - addr] ^= 1
        return got
    mpc.peek = peek


one_bad_read(1)
choose(0)
page.rep_box.setValue(6)
w[0] = (w[0][0], 6)
landed(w, "one bad read-back")
assert bad == [0] and "half written" not in said[-1] and "repeats" in edits()[-1].label, said[-1]
one_bad_read(2)                                        # wrong twice = really wrong: say so
n_edits = len(edits())
page.rep_box.setValue(7)
wait(lambda: "half written" in said[-1], 5, "alarm after two bad reads")
mpc.peek = real_peek
wait(lambda: not S._job and S.known() and S.song()["steps"][0][1] == 7, 5, "read again")
assert len(edits()) == n_edits
mpc.songs[SG.REC + SG.REPS] = 6                        # (put back by hand: that change has no undo row)
wait(lambda: S.song()["steps"] == w, 5, "back")
print("ok  4. repeats 4 / HOLD / STOP, sequence, up, down twice, duplicate, remove, name: all on the MPC and on screen")

# ---- 5. undo / redo
after = bytes(mpc.songs)
n = len(edits())
for _ in range(n):
    wait(lambda: not hist.busy and not S.busy(), 5, "idle")
    assert hist.undo(), said[-1]
    wait(lambda: not hist.busy, 5, "undone")
assert mpc_steps() == START and bytes(mpc.songs[:SG.REC + 0x20]) == before[:SG.REC + 0x20] and bytes(mpc.songs) == before
for _ in range(n):
    assert hist.redo(), said[-1]
    wait(lambda: not hist.busy, 5, "redone")
assert bytes(mpc.songs) == after and S.song()["steps"] == w
print(f"ok  5. {n} x undo = the MPC's old bytes exactly, {n} x redo = the new ones")

# ---- 6. new, copy, delete
page._show(2)
wait(lambda: S.known() and idle(), 5, "song 2 read")
assert rows() == [] and "double-click" in page.state.text() and not page.btns["del"].isEnabled()
page.seq_tree.itemDoubleClicked.emit(item(3), 0)
wait(lambda: mpc_steps(2) == [(3, 1)] and idle(), 5, "new song")
assert mpc.songs[2 * SG.REC:2 * SG.REC + 6] == b"Song02" and S.heads[2] == ("Song02", True)
tables = mpc.song_tables
assert mpc.song == 1 and tables == mpc.song_tables, "another song: the MPC stays on its own"
assert S.first_free() == 3 and S.copy(1) is False and "unused song only" in said[-1] and mpc_steps(1) == w
assert S.copy(3)
wait(lambda: mpc_steps(3) == [(3, 1)] and idle(), 5, "copy")
assert mpc.songs[3 * SG.REC:3 * SG.REC + 6] == b"Song03" and S.shown == 3
full = bytes(mpc.songs[3 * SG.REC:4 * SG.REC])
S.delete()
wait(lambda: not mpc.songs[3 * SG.REC + SG.USED] and idle(), 5, "delete")
assert S.heads[3][1] is False and rows() == []
wait(lambda: not hist.busy, 5)
assert hist.undo()
wait(lambda: not hist.busy and idle(), 5, "undelete")
assert bytes(mpc.songs[3 * SG.REC:4 * SG.REC]) == full and S.song()["steps"] == [(3, 1)]
print("ok  6. new song 2 (Song02), copy only to an unused number, delete + undo = back whole")

# right-click another song than the one on screen: its menu waits until it's read, then Copy / Delete work
import songpage as SP                                  # noqa: E402
menus, real_popup = [], SP.popup
SP.popup = lambda _o, m, _at: menus.append({a.text(): a.isEnabled() for a in m.actions()})
assert S.shown == 3
page.songs.customContextMenuRequested.emit(page.songs.visualItemRect(page.songs.topLevelItem(1)).center())
wait(lambda: menus, 5, "menu")
assert menus[0]["Copy to 04 (unused)"] and menus[0]["Delete 02 Song02"] and S.shown == 2, menus
page.songs.customContextMenuRequested.emit(page.songs.visualItemRect(page.songs.topLevelItem(0)).center())
page._show(3)                                          # clicked on before it was read: no menu for the old one
settle(0.6)
assert len(menus) == 1, menus
SP.popup = real_popup
wait(lambda: S.known() and idle(), 5)

# ---- 7. changed on the MPC
mpc.songs[3 * SG.REC + SG.REPS] = 9
wait(lambda: S.song()["steps"] == [(3, 9)], 5, "the MPC's change shows")
page.timer.stop()
settle(0.3)
mpc.songs[3 * SG.REC + SG.REPS] = 8                    # changed again, the app doesn't know yet
page.seq_tree.itemDoubleClicked.emit(item(7), 0)
wait(lambda: "changed on the MPC" in said[-1], 5, "refused")
wait(lambda: S.song()["steps"] == [(3, 8)], 5, "read again")
assert mpc_steps(3) == [(3, 8)]
page.timer.start()
print("ok  7. a change on the MPC shows up by itself; a write on old data is refused and the MPC's version stays")

# ---- 8. play
S.delete()                                             # (song 3 out of the way)
wait(lambda: not S.song()["used"] and idle(), 5)
page._show(2)
wait(lambda: S.known() and idle(), 5)
S.write([(12, 2), (3, 1)], label="t")                  # Break = 1 bar, twice
wait(lambda: mpc_steps(2) == [(12, 2), (3, 1)] and idle(), 5)
mpc.song_field = 2                                     # the MPC's SONG page was left on 'Repeats': no PLAY there
win.live_btn.click()                                   # LIVE EDIT off
page._play()
wait(lambda: "Repeats" in said[-1], 5, "says why")
assert not mpc.playing and mpc.song == 2
win.live_btn.click()
page._play()
wait(lambda: mpc.playing, 5, "playing")
assert mpc.page == "SONG" and mpc.song_field == 0 and mpc.song == 2 and mpc.seq_num == 12
wait(lambda: L.playing and S.mode, 3, "the app sees it")
wait(lambda: rows()[0][0] == "▶ 001", 3, "step 1 marked")
assert page.play_btn.text().endswith("Stop") and not page.btns["del"].isEnabled()
songs_now = bytes(mpc.songs)
page.seq_tree.itemDoubleClicked.emit(item(7), 0)
settle(0.2)
assert "Stop the MPC first" in said[-1] and bytes(mpc.songs) == songs_now
wait(lambda: rows()[0][2] == "2 / 2", 6, "second repeat shown")
wait(lambda: rows()[1][0] == "▶ 002", 6, "step 2 marked")
page._play()                                           # = Stop now
wait(lambda: not mpc.playing and not L.playing, 3, "stopped")
wait(lambda: rows()[1][0] == "002", 3, "mark gone")
page._play()                                           # the SONG page is open now: PLAY START right away
wait(lambda: mpc.playing and mpc.song_step == 0, 3, "again from the start")
L.tap("STOP")
wait(lambda: not mpc.playing and not L.playing, 3)
print("ok  8. Play song 2: selected, SONG page opened (off the Repeats line), step + repeat marked, no edits while playing")

# ---- 9. an older MIDI Screen
mpc.ms_version = L.version = 21
page._show(1)
wait(lambda: S.known() and S.shown == 1 and idle(), 5)
page._play()
wait(lambda: "v22" in said[-1], 3)                     # song 1 isn't the MPC's current one: can't choose it
page._show(2)
wait(lambda: S.known() and idle(), 5)
settle(0.3)
acts = {a.text(): a.isEnabled() for a in page.song_menu(2).actions()}
assert acts["Copy to 03 (unused)"] and not acts["Delete 02 Song02"], acts     # copying doesn't change song 2 itself
assert "v22" in S.why_not() and not page.btns["del"].isEnabled()
page._show(1)
wait(lambda: S.known() and idle(), 5)
settle(0.2)
assert S.why_not() is None
k = len(mpc_steps(1))
page.seq_tree.itemDoubleClicked.emit(item(7), 0)
wait(lambda: len(mpc_steps(1)) == k + 1 and idle(), 5, "another song on v21")
print("ok  9. v21: reading works, the MPC's current song is refused with the reason, another song can be changed")

win.close()
settle(0.2)
print("ALL OK")
