"""
test_undo_review.py - the points of the live undo review (patches/REVIEW.md), each one proved against the VIRTUAL MPC
in the real main window (--demo, offscreen, LIVE EDIT on).

    python test_undo_review.py

    1. a NOTE_ADD whose answer gets lost during an undo = "maybe changed": the entry gets ⚠ and is never run again
       blindly (the note is on the MPC once, not twice)                                                  (REVIEW #1)
    2. the undo of a length change goes through set_length: refused while playing, refused with notes after the new
       end, fine once they are gone                                                                         (#2)
    3. a sequence is its number AND a name it went by: another sequence under the same number is refused; after a
       rename in the app, the entries before it still work                                                  (#3)
    4. Fix Tempo's "still sequence n here" check is kept with the record and checked again by the undo; the page's
       undo refreshes the SEQS list                                                                         (#4)
    5. the link stops while an undo runs: done comes (⚠), nothing stays busy; the watchdog stops an undo that hears
       nothing (and calls it "nothing changed" when no write was out)                                       (#5)
    6. an error inside a step or its after-callback: the run ends cleanly, the next change is journaled again (#6)
    7. a jump whose first step leaves a read running goes on with the next step                             (#7)
    8. a mute undo whose answer gets lost: changed=True (it did happen on the MPC)                          (#8)
    9. HISTORY: right-click a ⚠ row -> "Accept as it is now": older entries can be undone again; a broken redo that
       is dropped leaves a log line                                                                         (#12)
   10. nits: Z let go after Ctrl in MPC MODE sends no pad up; a jump cut short by a new change doesn't say "Jumped
       to"; partial entries show "(part)"; only the writer's own messages count as the reason
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QTimer, QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
import link as LK
import protocol as P
import seqread as S

app = QApplication(sys.argv)

made = []                                   # keep a handle on the virtual MPC the link creates in its worker thread
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    """The virtual MPC, but it can 'lose' the next N answers of one kind (the MPC did it, the reply never came)."""
    drop = {}                               # reply command -> how many to lose

    def __init__(self):
        super().__init__()
        made.append(self.mpc)

    def send_sysex(self, body):
        super().send_sysex(body)
        for cmd, n in list(SpyTransport.drop.items()):
            if n > 0 and any(len(m) > 2 and m[2] == cmd for m in self.mpc.out):
                SpyTransport.drop[cmd] = n - 1
                self.mpc.out = [m for m in self.mpc.out if not (len(m) > 2 and m[2] == cmd)]


LK.VirtualTransport = SpyTransport

import history_panel                         # noqa: E402
import undo as U                             # noqa: E402
from duncehat import MainWindow              # noqa: E402  (after the spy)
from model import History, LiveAction        # noqa: E402
from theme import STYLESHEET                 # noqa: E402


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


app.setStyleSheet(STYLESHEET)
win = MainWindow(demo=True)
win.resize(1600, 1000)
win.show()
win.set_mode(1)
page, hist = win.seqpage, win.project.history
live, L = page.live, win.link
wait(lambda: made and L.connected and live.seq is not None, 20, "sequence read")
mpc = made[-1]
wait(lambda: live.tc_word is not None and L.version >= 15, 15, "Timing Correct + version")
page._set_live(True)
said, ents, msgs = [], [], []
hist.message.connect(said.append)
live.journaled.connect(ents.append)          # (LiveSeq's own entries, before the page folds anything)
live.message.connect(msgs.append)
undo = page._engine()
settle(0.5)


# ---------------------------------------------------------------- helpers
def idle():
    return (not hist.busy and not page.grid.busy and not live._busy_writing() and not live.reader.busy
            and not live._tcw and live.seq is not None and not undo.busy())


def quiet(secs=0.2):
    wait(idle, 20, "idle")
    settle(secs)
    wait(idle, 20, "idle again")


def read():
    quiet()
    gen = live.reader.gen
    live.read()
    wait(lambda: live.reader.gen != gen and not live.reader.busy, 20, "read")
    quiet()


def job(start, what):
    """Start a LiveSeq write (start(done) -> bool), wait until it's over. Returns the done() arguments."""
    quiet()
    res = []
    assert start(lambda *a: res.append(a)), what
    wait(lambda: res and not live._busy_writing(), 15, what)
    quiet()
    return res[0]


def run(e, direction, secs=20):
    """Undo / redo e with the page's engine, wait for done. -> (ok, text, changed); done comes exactly once."""
    quiet()
    res = []
    assert undo.why_not(e, direction) is None, undo.why_not(e, direction)
    assert undo.run(e, direction, lambda *a: res.append(a))
    wait(lambda: res, secs, "undo done")
    settle(0.3)
    assert len(res) == 1, res
    quiet()
    return res[0]


def mpc_notes():
    return S.parse_events(bytes(mpc.seq_blk)[S.EV_OFF:])[0]


def bars_on_mpc():
    return int.from_bytes(bytes(mpc.seq_blk[S.BARS_OFF:S.BARS_OFF + 2]), "little")


def copies(key):
    return sum(1 for m in mpc_notes() if all(m[f] == v for f, v in key.items()))


def mpc_vel(idx):
    return next(m for m in mpc_notes() if m["idx"] == idx)["vel"]


def first_note():
    return sorted(live.seq["notes"], key=lambda m: m["idx"])[0]


# ---- 2. length: through set_length (stopped, no notes past the new end)
old = live.seq["bars"]
ents.clear()
job(lambda d: live.set_length(old + 2, done=d), "lengthen")
e_len = ents[-1]
assert [(r["k"], r["off"]) for r in e_len["recs"]] == [("blk", S.BARS_OFF)], e_len["recs"]
L.playing = True
why = undo.why_not(e_len, "undo")
L.playing = False
assert why and why.startswith("Stop the MPC first") and "length" in why, why
end = old * S.BAR_TICKS
live.replaying = True                        # a note in the new bars the history doesn't know (recorded on the MPC)
job(lambda d: live.edit_structure([{"op": "add", "tick": end + 10, "track": 1, "note": 37, "vel": 100, "len": 24}],
                                  "x", done=d), "add after the old end")
live.replaying = False
ok, text, ch = run(e_len, "undo")
text2 = text
assert not ok and not ch and "events after bar" in text and bars_on_mpc() == old + 2, (ok, ch, text, bars_on_mpc())
late = next(n for n in live.seq["notes"] if n["tick"] == end + 10)
live.replaying = True
job(lambda d: live.edit_structure([{"op": "del", "n": late}], "x", done=d), "remove it again")
live.replaying = False
for direction, want in (("undo", old), ("redo", old + 2), ("undo", old)):
    ok, text, ch = run(e_len, direction)
    assert ok and ch and bars_on_mpc() == want == live.seq["bars"], (direction, text, bars_on_mpc())
print(f"ok  2. length undo goes through set_length: refused while playing ('{why}'), refused with a note past "
      f"the new end ('{text2}'), {old + 2} -> {old} -> {old + 2} -> {old} "
      "bars once it's gone")

# ---- 3. sequence = number AND a name it went by (renames in the app followed)
n = sorted(live.seq["notes"], key=lambda m: m["idx"])[-1]
key3 = {f: n[f] for f in ("tick", "track", "note", "vel", "len")}
ents.clear()
job(lambda d: live.edit_structure([{"op": "del", "n": n}], "Remove 1 note", done=d), "del")
e_del = ents[-1]
name0 = live.seq["name"]
raw0 = bytes(mpc.seq_blk[S.NAME_OFF:S.NAME_OFF + S.SNAME_LEN])
mpc.seq_blk[S.NAME_OFF:S.NAME_OFF + S.SNAME_LEN] = S.name_bytes("OtherSong", S.SNAME_LEN)   # (other music in 01)
read()
why = undo.why_not(e_del, "undo")
assert why and f"'{name0}'" in why and "'OtherSong'" in why, why
res = []
assert not undo.run(e_del, "undo", res.append) and not res and copies(key3) == 0
mpc.seq_blk[S.NAME_OFF:S.NAME_OFF + S.SNAME_LEN] = raw0
read()
ents.clear()
quiet()
assert live.rename_seq("Renamed")
wait(lambda: ents and live.seq["name"] == "Renamed", 10, "rename")
e_ren = ents[-1]
quiet()
assert undo.why_not(e_del, "undo") is None, undo.why_not(e_del, "undo")      # the page told the engine the rename
fresh = U.LiveUndo(live)                     # an engine that never saw the rename: it refuses
assert "'Renamed'" in (fresh.why_not(e_del, "undo") or ""), fresh.why_not(e_del, "undo")
ok, text, ch = run(e_del, "undo")
assert ok and copies(key3) == 1, text
ok, text, ch = run(e_ren, "undo")
assert ok and live.seq["name"] == name0, text
print(f"ok  3. another sequence under number 01 is refused ('{why}'); after a rename in the app the earlier entry "
      "still undoes (a fresh engine that didn't see the rename refuses)")

# ---- 4. Fix Tempo: the "still sequence n here" check is kept and checked again by the undo
arena0 = mpc.arena_bytes()
verse = S.ARENA_LO                            # the first block of the chain (another sequence)
num = arena0[S.NUM_OFF]
a = verse + S.TEMPO_OFF
t_old, t_new = arena0[S.TEMPO_OFF:S.TEMPO_OFF + 2], S.tempo_bytes(93.5)
ents.clear()
res = job(lambda d: live.write_abs([(verse + S.NUM_OFF, bytes([num]), bytes([num])), (a, t_old, t_new)],
                                   "Fix tempo: 1 sequence(s) → 93.5 BPM", done=d), "fix tempo")
e_abs = ents[-1]
assert res == (True, 1) and e_abs["recs"] == [{"k": "abs", "addr": a, "before": t_old, "after": t_new,
                                               "check": (verse + S.NUM_OFF, bytes([num]))}], e_abs["recs"]
mpc._poke_arena(verse + S.NUM_OFF, 77)        # the block moved (stand-in: another number byte at that address now)
ok, text, ch = run(e_abs, "undo")
assert not ok and not ch and mpc.arena_bytes()[S.TEMPO_OFF:S.TEMPO_OFF + 2] == t_new, (ok, ch, text)
mpc._poke_arena(verse + S.NUM_OFF, num)
refreshed, real_refresh = [], page.seqs.refresh
page.seqs.refresh = lambda: (refreshed.append(1), real_refresh())
quiet()
res = []
assert page.undo_run(e_abs, "undo", lambda *a: res.append(a))
wait(lambda: res, 20, "page undo of Fix Tempo")
page.seqs.refresh = real_refresh
assert res[0][0] and mpc.arena_bytes() == arena0 and refreshed, (res, refreshed)
quiet()
print(f"ok  4. Fix Tempo record keeps its check {e_abs['recs'][0]['check'][0]:#x}; the block 'moved': undo stops, "
      "nothing written; back: undone, the SEQS list refreshed")

# ---- 5. the link stops while an undo runs / the MPC stays silent
n = first_note()
vel0 = n["vel"]
ents.clear()
job(lambda d: live.write_notes([(n["idx"], {"vel": 33})], "Velocity -> 33", done=d), "vel")
e_v = ents[-1]
quiet()
res = []
assert undo.run(e_v, "undo", lambda *a: res.append(a))
wait(lambda: live._ew is not None, 5, "the undo's write started")
L.stop()                                      # port gone (Link.stop drops what's in flight, no timeout reply)
wait(lambda: res, 5, "done after the link stopped")
wait(lambda: not live._busy_writing(), 5, "LiveSeq not busy")
assert len(res) == 1 and not res[0][0] and res[0][2], res      # changed: a write was out, it may have landed
assert not undo.busy() and not live.replaying and not live._busy_writing()
text5 = res[0][1]
L.start()
wait(lambda: L.connected and L.version, 15, "link up again")
mpc = made[-1]                                # (the demo link makes a new virtual MPC)
read()
if live.note_event(n["idx"])["vel"] == 33:
    assert run(e_v, "undo")[0]
assert mpc_vel(n["idx"]) == vel0
# the watchdog: nothing answers while the undo waits (stand-in: LiveSeq busy with a job that never ends)
assert job(lambda d: live.write_notes([(n["idx"], {"vel": 34})], "Velocity -> 34", done=d), "vel")
e_v = ents[-1]
quiet()
U.WATCHDOG_MS, real_dog = 800, U.WATCHDOG_MS
live._bw = {"todo": [], "via": L.worker}       # (a job whose answer never comes)
page.live.active = False                       # (and no watch traffic either)
res = []
assert undo.run(e_v, "undo", lambda *a: res.append(a))
settle(0.2)
live.message.emit("Sequence 03 is selected on the MPC")      # (not the writer's: never the reason)
assert undo._job["msg"] is None
wait(lambda: res, 5, "watchdog")
live._bw = None
U.WATCHDOG_MS = real_dog
page.live.active = page.isVisible()
assert not res[0][0] and not res[0][2] and "stopped answering" in res[0][1], res   # nothing was out: not changed
assert run(e_v, "undo")[0] and mpc_vel(n["idx"]) == vel0
print(f"ok  5. link stopped mid-undo: done(False, …, changed=True) '{text5[:60]}…', nothing busy, LiveSeq writes "
      "again after the restart; watchdog: 'stopped answering', changed=False when no write was out")

# ---- 6. an error inside a step: the run ends, nothing stays busy, the next change is journaled again
t = next(t for t, tr in sorted(live.seq["tracks"].items()) if "raw_name" in tr)
name_t = live.seq["tracks"][t]["name"]
ents.clear()
job(lambda d: live.write_fields([(S.TRACK_OFF + S.TRACK_SIZE * t, live.seq["tracks"][t]["raw_name"],
                                  S.name_bytes("ErrTest", S.TNAME_LEN))], "rename", done=d), "rename")
e_tr = ents[-1]
undo._track_bytes = lambda off, new: {}["boom"]
ok, text, ch = run(e_tr, "undo")
del undo._track_bytes
assert not ok and ch and "error" in text and not live.replaying and not undo.busy(), (ok, ch, text)
read()
assert live.seq["tracks"][t]["name"] == name_t                  # (the write itself did land)
muted = live.seq["tracks"][t]["muted"]
ents.clear()
job(lambda d: live.set_mutes({t: not muted}, done=d), "mute")
assert ents and ents[-1]["recs"][0]["k"] == "mute", ents      # journaled: replaying isn't stuck
e_m = ents[-1]
undo._do_mutes = lambda recs: [][1]
ok, text2, ch2 = run(e_m, "undo")
del undo._do_mutes
assert not ok and not ch2 and "error" in text2, (ok, ch2, text2)        # nothing was written yet
assert run(e_m, "undo")[0] and live.seq["tracks"][t]["muted"] == muted
print(f"ok  6. error in the after-callback: '{text[:50]}…' changed=True; in the dispatch: changed=False; "
      "nothing busy, the next mute click journaled again")

# ---- 8. a mute undo whose answers get lost (it did happen on the MPC): changed=True
ents.clear()
job(lambda d: live.set_mutes({t: not muted}, done=d), "mute")
e_m = ents[-1]
SpyTransport.drop = {P.TRACK_OP_R: 2}         # (TRACK_OP is sent twice: both answers lost)
ok, text, ch = run(e_m, "undo")
SpyTransport.drop = {}
assert not ok and ch and "check the MPC" in text, (ok, ch, text)
read()
assert live.seq["tracks"][t]["muted"] == muted
print(f"ok  8. mute undo with its answers lost: changed=True ('{text[:70]}…')")

# ---- 7. a jump goes on when its step left a read running (undo of a record of a track the app doesn't list)
h = History()
hm = []
h.message.connect(hm.append)
h.log("start", "info")
n = first_note()
vel0 = n["vel"]
ents.clear()
job(lambda d: live.write_notes([(n["idx"], {"vel": 44})], "Velocity -> 44", done=d), "vel")
h.push(LiveAction(ents[-1], page.undo_run), already_done=True)
t40 = next(t for t in range(40, 0, -1) if t not in live.seq["tracks"])
off = S.TRACK_OFF + S.TRACK_SIZE * t40 + S.USED_OFF
cur = bytes(mpc.seq_blk[off:off + 1])
job(lambda d: live.write_fields([(off, cur, bytes([cur[0] ^ 1]))], f"Track {t40} marked", done=d), "blk")
h.push(LiveAction(ents[-1], page.undo_run), already_done=True)
quiet()
h.jump(0)                                     # the log row before both: undo the blk (re-reads), then the velocity
wait(lambda: not h.busy, 40, "jump")
quiet()
assert [e.applied for e in h.entries if e.undoable] == [False, False], hm
assert hm[-1] == "Jumped to: the start" and mpc_vel(n["idx"]) == vel0 and mpc.seq_blk[off] == cur[0], hm
print("ok  7. jump over 2 steps whose first one re-reads: both undone ('Jumped to: the start')")

# ---- 1. a lost NOTE_ADD answer during an undo: ⚠, never run again blindly          (+ 9: accept the ⚠)
hist.entries = []
hist.changed.emit()
quiet()
n = first_note()
vel0 = n["vel"]
assert live.write_notes([(n["idx"], {"vel": 55})], "Velocity -> 55")
wait(lambda: hist.entries and hist.entries[-1].label == "Velocity -> 55", 10, "velocity row")
quiet()
n = first_note()
key1 = {f: n[f] for f in ("tick", "track", "note", "vel", "len")}
assert live.edit_structure([{"op": "del", "n": n}], "Remove 1 note")
wait(lambda: hist.entries[-1].label == "Remove 1 note", 10, "remove row")
row = hist.entries[-1]
quiet()
assert copies(key1) == 0
SpyTransport.drop = {P.NOTE_ADD_R: 1}         # the MPC adds the note, its answer is lost
hist.undo()
wait(lambda: not hist.busy, 30, "undo with a lost answer")
quiet()
assert SpyTransport.drop == {P.NOTE_ADD_R: 0}
SpyTransport.drop = {}
assert row.broken and row.applied and copies(key1) == 1, (row.broken, row.applied, copies(key1))
assert "check the MPC" in said[-1] and "⚠" in said[-1], said[-1]
text1 = said[-1]
assert hist.undo() is None and "⚠" in said[-1]
quiet()
assert copies(key1) == 1                      # the barrier: not added a second time
print(f"ok  1. lost NOTE_ADD answer: the entry is ⚠ ('{text1[:90]}…'), Ctrl+Z again is refused, the note is on the "
      "MPC once")

# ---- 9. HISTORY: right-click ⚠ -> accept as it is now; older entries can be undone again
panel = win.history
win.set_mode(3)                               # the HISTORY tab
settle(0.2)
i = hist.entries.index(row)
assert not hist.can_undo()
it = next(panel.list.item(k) for k in range(panel.list.count()) if panel.list.item(k).data(Qt.UserRole) == i)
picked = []


def pick():                                   # (the menu runs its own event loop: pick from inside it)
    m = next(m for m in panel.findChildren(history_panel.QMenu) if m.isVisible())
    picked.append([x.text() for x in m.actions()])
    m.actions()[0].trigger()
    m.close()


QTimer.singleShot(150, pick)
panel._menu(panel.list.visualItemRect(it).center())
assert picked == [["Accept as it is now (clear ⚠)"]] and row.accepted and not row.broken and not row.undoable
it = next(panel.list.item(k) for k in range(panel.list.count()) if panel.list.item(k).data(Qt.UserRole) == i)
assert it.toolTip().startswith("Accepted half done") and it.foreground().color().name() == "#5b5a56"
assert "⚠" not in it.text() and hist.can_undo() and panel.undo_b.isEnabled()
win.set_mode(1)
hist.undo()
wait(lambda: not hist.busy, 20, "undo the velocity")
quiet()
assert copies(dict(key1, vel=vel0)) == 1 and said[-1] == "Undo: Velocity -> 55", said[-1]   # (the same note)
# a broken REDO that is dropped by a new change leaves a log line
h = History()


def flaky(entry, direction, done):            # undo works, redo stops half way
    done(direction == "undo", "" if direction == "undo" else "Redo stopped: x (part of it is done: check the MPC)",
         True)
    return True


h.push(LiveAction({"label": "Paste 3", "seq": None, "recs": [{}], "partial": False}, flaky), already_done=True)
h.undo()
h.redo()
assert h.entries[0].broken and not h.entries[0].applied
h.push(LiveAction({"label": "Tempo", "seq": None, "recs": [{}], "partial": False}, flaky), already_done=True)
assert [(e.kind, e.label) for e in h.entries] == [("info", "⚠ Paste 3: half redone, dropped"), ("live", "Tempo")]
print("ok  9. right-click ⚠ -> 'Accept as it is now (clear ⚠)': greyed log row, the velocity before it undoes "
      "again; a dropped broken redo leaves '⚠ Paste 3: half redone, dropped'")

# ---- 10. nits
# a jump cut short by a new change doesn't say "Jumped to"
h = History()
hm = []
h.message.connect(hm.append)


def slow(entry, direction, done):
    QTimer.singleShot(30, lambda: done(True, "", True))
    return True


for k in range(3):
    h.push(LiveAction({"label": f"E{k}", "seq": None, "recs": [{}], "partial": False}, slow), already_done=True)
h.jump(0)
settle(0.005)
h.push(LiveAction({"label": "new", "seq": None, "recs": [{}], "partial": False}, slow), already_done=True)
wait(lambda: not h.busy, 5, "jump")
assert not any(m.startswith("Jumped to") for m in hm) and "jump stopped there" in hm[-1], hm
# partial entries: "(part)" (unless the label says it already) + tooltip
h = History()
pp = history_panel.HistoryPanel(h)
h.push(LiveAction({"label": "Track 03 muted on the MPC · stopped part way", "seq": None, "recs": [{}],
                   "partial": True}, slow), already_done=True)
h.push(LiveAction({"label": "Fix tempo", "seq": None, "recs": [{}], "partial": True}, slow), already_done=True)
h.push(LiveAction({"label": "Velocity", "seq": None, "recs": [{}], "partial": False}, slow), already_done=True)
texts = [pp.list.item(k).text() for k in range(3)]
tips = [pp.list.item(k).toolTip() for k in range(3)]
assert "(part)" not in texts[0] and "Fix tempo (part)" in texts[1] and "(part)" not in texts[2], texts
assert "Only part" in tips[0] and "Only part" in tips[1] and "Only part" not in tips[2], tips
# MPC MODE: Ctrl+Z, then Ctrl let go BEFORE Z: no stray pad up
win.set_mode(0)
pads, fired = [], []
real_down, real_up = win.panel._pad_down, win.panel._pad_up
win.panel._pad_down = lambda i, v: pads.append(("down", i))
win.panel._pad_up = lambda i: pads.append(("up", i))
real_undo = win._undo
win.panel.setFocus()
settle(0.05)
QTest.keyPress(win.panel, Qt.Key_Z, Qt.ControlModifier)
QTest.keyRelease(win.panel, Qt.Key_Control, Qt.NoModifier)
QTest.keyRelease(win.panel, Qt.Key_Z, Qt.NoModifier)
settle(0.05)
assert pads == [], pads
QTest.keyClick(win.panel, Qt.Key_Z)          # plain Z is still pad A01
assert pads == [("down", 0), ("up", 0)], pads
win.panel._pad_down, win.panel._pad_up = real_down, real_up
print("ok  10. nits: a jump cut short by a new change says 'the jump stopped there', not 'Jumped to'; partial rows "
      "'(part)' + tooltip; MPC MODE Ctrl+Z with Ctrl let go first: no pad up; a non-writer message is never the "
      "reason (5)")

print("ALL OK")
win.close()
