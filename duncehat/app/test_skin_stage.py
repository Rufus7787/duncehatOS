"""
test_skin_stage.py - the Stage skin (skins/stage.py) against the VIRTUAL MPC.

    python test_skin_stage.py

Checks:
    1. the window builds with the skin and OPENS on the STAGE page (no remote strip); the page opens with set_mode
       and with its button on the mode switch; the 5 normal tabs still open (remote strip back on 1..4)
    2. the stage reads the MPC: sequence tiles = SEQ + TRACK's sequences list, the current one lit; track tiles =
       its track list; header shows the sequence name + BPM; the second LCD follows the MPC's screen
    3. LIVE EDIT off: a click on a track tile changes nothing and the reason shows big + red on the stage
       (and in the bottom bar); the LIVE EDIT badge follows link.allow_writes
    4. LIVE EDIT on: a click mutes the track on the MPC (the seqpage's M button shows it too); a mute made
       elsewhere (the seqpage's own _mute_clicked) shows up on the stage
    5. solo: Shift+click and SOLO MODE solo a track (the others go SILENT), SOLO OFF ends it
    6. a sequence tile switches the MPC (through the seqpage's _seq_picked), the header follows
    7. transport keys: PLAY lights up, STOP; the stage keeps the LiveSeq watching while shown and hands it back
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)
import skins                                     # noqa: E402

T0 = time.time()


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


def ok(text):
    print("  ok ·", text)


win = skins.test_window("stage", demo=True)
win.resize(1920, 1010)
win.show()
st, sp, L = win.stage, win.seqpage, win.link
S = win.stage_index

# --- 1. builds, opens on STAGE, every page opens --------------------------------------------------------------------
print("1. window + pages")
assert win.skin_id == "stage"
assert win.stack.currentIndex() == S and win.stack.currentWidget() is st, "the app should open on STAGE"
assert not win.remote.isVisible(), "STAGE hides the remote strip"
assert win.switch.btns[S].text() == "STAGE"
ok("opens on STAGE, remote strip hidden")
for i in range(5):
    win.set_mode(i)
    settle(0.05)
    assert win.stack.currentIndex() == i
    assert win.remote.isVisible() == (i != 0), f"remote strip on tab {i}"
ok("the 5 normal tabs open")
win.switch.btns[S].click()                       # the STAGE button on the mode switch
settle(0.05)
assert win.stack.currentIndex() == S and win.switch.btns[S].isChecked()
ok("STAGE opens with its mode-switch button")

# --- 2. live data ---------------------------------------------------------------------------------------------------
print("2. reading the MPC")
wait(lambda: L.connected and L.mpc_seq is not None and sp.live.seq is not None, 15, "sequence read (the stage keeps LiveSeq watching)")
wait(lambda: sp.seqs.lst.used is not None and st._seq_keys == sorted(sp.seqs.lst.entries) and st._seq_keys,
     10, "sequence tiles")
cur = L.mpc_seq
assert st.seq_grid.tiles[cur].look == "now", "the MPC's sequence is lit"
assert all(t.look == "idle" for n, t in st.seq_grid.tiles.items() if n != cur)
ok(f"sequence tiles {st._seq_keys}, {cur:02d} lit")
tracks = [sp.tracks.item(i).data(Qt.UserRole) for i in range(sp.tracks.count())]
wait(lambda: st._trk_keys == tracks and tracks, 5, "track tiles")
ok(f"track tiles {tracks}")
assert st.seq_name.text == sp.live.seq["name"], (st.seq_name.text, sp.live.seq["name"])
assert st.bpm.text == f"{sp.live.seq['tempo']:.1f}"
ok(f"header: {st.seq_lbl.text} · {st.seq_name.text} · {st.bpm.text} BPM")
assert st.lcd.state.codes == win.mirror.state.codes, "the stage LCD shows what the strip's LCD shows"
ok("second LCD = the MPC's screen")

# --- 3. LIVE EDIT off: refused, said big ----------------------------------------------------------------------------
print("3. LIVE EDIT off")
assert not L.allow_writes and "OFF" in st.badge.text()
num = next(t for t in tracks if not sp.live.seq["tracks"][t]["muted"])
QTest.mouseClick(st.trk_grid.tiles[num], Qt.LeftButton)
settle(0.3)
assert not sp.live.seq["tracks"][num]["muted"], "nothing may change with LIVE EDIT off"
assert "LIVE EDIT" in st.banner.text() and st.banner.kind == "no", (st.banner.text(), st.banner.kind)
assert "LIVE EDIT" in win.info.text()
ok(f"refused: '{st.banner.text()}' (red strip + bottom bar)")
sp.message.emit("Switching the MPC to sequence 02…")
assert st.banner.kind == "info"
sp.message.emit("Busy selecting a track on the MPC: click the sequence again in a moment")
assert st.banner.kind == "no"
ok("other messages show neutral, busy ones red")

# --- 4. LIVE EDIT on: mute here, mute elsewhere ---------------------------------------------------------------------
print("4. mutes")
sp._set_live(True)                               # (the LIVE EDIT button on SEQ + TRACK)
settle(0.3)
assert "ON" in st.badge.text()
ok("badge says LIVE EDIT ON")
QTest.mouseClick(st.trk_grid.tiles[num], Qt.LeftButton)
wait(lambda: sp.live.seq["tracks"][num]["muted"], 10, "muted on the MPC")
wait(lambda: st.trk_grid.tiles[num].look == "muted", 3, "tile shows MUTED")
assert sp.rows[num].mute.isChecked(), "the seqpage's M button shows it too"
ok(f"click mutes track {num:02d} (stage tile + seqpage row)")
wait(lambda: not sp.live._busy_writing(), 5, "write done")
sp._mute_clicked(num, False)                     # unmute from SEQ + TRACK
wait(lambda: not sp.live.seq["tracks"][num]["muted"], 10, "unmuted on the MPC")
wait(lambda: st.trk_grid.tiles[num].look == "idle", 3, "stage mirrors it")
ok("a mute made elsewhere shows on the stage")

# --- 5. solo --------------------------------------------------------------------------------------------------------
print("5. solo")
wait(lambda: not sp.live._busy_writing(), 5, "write done")
QTest.mouseClick(st.trk_grid.tiles[num], Qt.LeftButton, Qt.ShiftModifier)
wait(lambda: (sp._solo_state() or {}).get("on") == {num}, 10, "solo on")
wait(lambda: st.trk_grid.tiles[num].look == "solo", 3, "tile shows SOLO")
others = [t for t in tracks if t != num]
assert all(st.trk_grid.tiles[t].look == "silent" for t in others), [st.trk_grid.tiles[t].look for t in others]
assert st.solo_off.isVisible()
ok(f"Shift+click solos {num:02d}, the others go SILENT, SOLO OFF shows")
QTest.mouseClick(st.solo_off, Qt.LeftButton)
wait(lambda: sp._solo_state() is None, 10, "solo off")
wait(lambda: not st.solo_off.isVisible(), 3, "SOLO OFF hidden")
ok("SOLO OFF ends it")
wait(lambda: not sp.live._busy_writing(), 5, "write done")
st.solo_mode.setChecked(True)
other = others[0]
QTest.mouseClick(st.trk_grid.tiles[other], Qt.LeftButton)
wait(lambda: (sp._solo_state() or {}).get("on") == {other}, 10, "SOLO MODE click")
ok(f"SOLO MODE: a plain click solos {other:02d}")
wait(lambda: not sp.live._busy_writing(), 5, "write done")
QTest.mouseClick(st.trk_grid.tiles[other], Qt.LeftButton)   # again = solo off (like the seqpage's S)
wait(lambda: sp._solo_state() is None, 10, "SOLO MODE click again")
st.solo_mode.setChecked(False)
ok("SOLO MODE: clicking it again = solo off")

# --- 6. switching sequences -----------------------------------------------------------------------------------------
print("6. sequences")
wait(lambda: not sp.live._busy_writing(), 5, "write done")
target = next(n for n in st._seq_keys if n != cur)
QTest.mouseClick(st.seq_grid.tiles[target], Qt.LeftButton)
wait(lambda: L.mpc_seq == target, 15, "MPC switched")
wait(lambda: st.seq_grid.tiles[target].look == "now" and st.seq_grid.tiles[cur].look == "idle", 5, "tiles follow")
wait(lambda: sp.live.seq and sp.live.seq["name"] == sp.seqs.lst.entries[target]["name"], 15, "sequence read")
wait(lambda: st.seq_name.text == sp.live.seq["name"], 3, "header follows")
ok(f"tile {target:02d} switched the MPC; header says {st.seq_name.text}")

# --- 7. transport + LiveSeq hand-over -------------------------------------------------------------------------------
print("7. transport")
QTest.mouseClick(st.k_play, Qt.LeftButton)
wait(lambda: L.playing and st.k_play.lit, 3, "PLAY lit")
QTest.mouseClick(st.k_stop, Qt.LeftButton)
wait(lambda: not L.playing and not st.k_play.lit, 3, "stopped")
ok("PLAY lights up, STOP stops")
assert sp.live.active
win.set_mode(1)
settle(0.05)
assert sp.live.active, "SEQ + TRACK keeps watching"
win.set_mode(S)
settle(0.05)
win.set_mode(0)
settle(0.05)
assert not sp.live.active, "MPC MODE: nobody watches the sequence (like the Original)"
win.set_mode(S)
settle(0.05)
assert sp.live.active
ok("LiveSeq watching follows STAGE / SEQ + TRACK, off elsewhere")

sp._set_live(False)
win.close()
print(f"ALL OK ({time.time() - T0:.1f} s)")
