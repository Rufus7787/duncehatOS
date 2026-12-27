"""
test_undo_e2e.py - live undo END TO END, the way it is used: the real main window (--demo, virtual MPC, offscreen),
LIVE EDIT on, edits made with the mouse / keys on the SEQ + TRACK page, Ctrl+Z / Ctrl+Y on the grid and clicks in the
HISTORY tab. After every step the virtual MPC's whole current sequence block (header + track records + events) is
compared byte for byte with a copy taken before (and the solo switch / Timing Correct, which live outside it).

    python test_undo_e2e.py

    1. one edit each, through the page: velocity lane, length edge, move in place (POKE), move past other events
       (NOTE_MOVE), double-click add, Del of 3 notes, paste, move notes to another track, copy to a track, mute
       click, solo (v15), tempo box, rename a track. Each: exactly one live row in HISTORY (no extra "mpc" line),
       Ctrl+Z -> the bytes from before + the grid shows the old notes, Ctrl+Y -> the bytes from after.
       Also: the first note on an empty track (ONE row: the 'marked as recorded on' write is folded into the
       Add's entry; one Ctrl+Z un-marks the track and removes the note); a BPM typed + Enter,
       Ctrl+Z with the focus still in the box = the MPC's undo (it used to do nothing)
       NOTE: after an undo that puts notes back with NOTE_ADD / NOTE_MOVE, events at the very same tick can come
       back in another order (the MPC puts them after the others at that tick, patches/B.md point 3): those checks
       accept exactly that (same ticks in the same order, same events per tick) and list it at the end
    2. a chain of 5 edits: click the first one's row in HISTORY (jump) -> the state right after edit 1; click the
       last -> all 5 back; the Undo button until nothing is left -> the original bytes
    3. undo after a full re-read, and after another sequence was selected and then this one again
    4. refused: another sequence on the MPC (the text names the sequence, nothing flips), a delete while playing
       (a velocity undo works while playing), LIVE EDIT off
    5. a note changed behind the app's back: the undo stops; the entry gets ⚠ only if something was already
       written, else it stays as it was; a clear message; nothing else written
    6. a new edit after two undos drops the redo branch (the struck-out rows are gone)
    7. while an undo runs: a second Ctrl+Z is refused ("Busy…"), a grid edit is refused, nothing breaks; a mute
       click meanwhile is a change of its own with its own row (it used to vanish from HISTORY)
    8. no journaled job also shows up as an "mpc" log line, and an undo / redo adds no rows
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QPoint, QPointF, QEvent, QStandardPaths
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
import link as LK
import seqread as S

app = QApplication(sys.argv)

made = []                                   # keep a handle on the virtual MPC the link creates in its worker thread
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport

from duncehat import MainWindow             # noqa: E402  (after the spy)
from theme import STYLESHEET                # noqa: E402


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
win.activateWindow()
win.set_mode(1)
page, hist = win.seqpage, win.project.history
live, grid, L = page.live, page.grid, win.link
wait(lambda: made and L.connected and live.seq is not None, 20, "sequence read")
mpc = made[-1]
wait(lambda: live.tc_word is not None and L.version >= 15, 15, "Timing Correct + version")
page.fold_btn.setChecked(False)              # all 48 pad rows (the drags below count on fixed rows)
page._set_live(True)
page._confirm = lambda text, title="": True  # 'the target track plays another program' questions: yes
said = []
hist.message.connect(said.append)
settle(0.5)


# ---------------------------------------------------------------- helpers
def idle():
    return (not hist.busy and not grid.busy and not live._busy_writing() and not live.reader.busy
            and not live._tcw and live.seq is not None)


def quiet(secs=0.25):
    """Everything has settled: no undo, no write, no read (also the follow-ups: mark used, re-reads)."""
    wait(idle, 20, "idle")
    settle(secs)
    wait(idle, 20, "idle again")


def blk():
    return bytes(mpc.seq_blk)


def state():
    """What the MPC holds that the app's edits can change."""
    return blk(), mpc.solo_switch, mpc.tc_word, bytes(mpc.arena_pre) + bytes(mpc.arena_post)   # (+ other seqs)


def diff_text(a, b):
    if a[0] != b[0] and len(a[0]) == len(b[0]):
        ea, eb = events(a[0]), events(b[0])
        d = [(i, ea[i].hex(), eb[i].hex()) for i in range(len(ea)) if ea[i] != eb[i]]
        return f"events differ: {d[:6]}"
    if a[0] != b[0]:
        d = [i for i in range(min(len(a[0]), len(b[0]))) if a[0][i] != b[0][i]]
        return f"block differs: len {len(a[0])} vs {len(b[0])}, first offsets {[hex(i) for i in d[:8]]}"
    return "solo switch / tc / arena differ: " + str([k for k in range(1, 4) if a[k] != b[k]])


def events(b):
    n = (len(b) - S.EV_OFF) // S.EV_SIZE
    return [bytes(b[S.EV_OFF + S.EV_SIZE * i:S.EV_OFF + S.EV_SIZE * (i + 1)]) for i in range(n)]


def same_but_order(a, b):
    """a, b = state(): equal except that events with the very same tick are in another order (NOTE_ADD / NOTE_MOVE
    on the MPC always put an event after the others at its tick: patches/B.md point 3)."""
    if a[1:] != b[1:] or a[0][:S.EV_OFF] != b[0][:S.EV_OFF] or len(a[0]) != len(b[0]):
        return False
    ea, eb = events(a[0]), events(b[0])
    tick = lambda e: int.from_bytes(e[:4], "little")
    if [tick(e) for e in ea] != [tick(e) for e in eb]:
        return False
    group = lambda evs: sorted((tick(e), e) for e in evs)
    return group(ea) == group(eb)


ORDER_ONLY = []                                # scenarios where only the same-tick order came back different


def same(a, b, what, allow_order):
    if a == b:
        return True
    if allow_order and same_but_order(a, b):
        ORDER_ONLY.append(what)
        return True
    return False


def gnotes():
    """What the grid shows."""
    return sorted((n.tick, n.track, n.pad, n.vel, n.length, n.level) for n in grid.pat.notes.values())


def rows():
    return [e for e in hist.entries if e.kind == "live"]


def in_sync(what):
    """The app's copy of the sequence = what a fresh parse of the MPC's memory gives."""
    if not page.isVisible():
        win.set_mode(1)                        # (the page only watches the MPC while it is shown)
    b = blk()
    notes, _ = S.parse_events(b[S.EV_OFF:])
    keys = ("tick", "track", "note", "vel", "len", "idx")
    mine = sorted(({k: n[k] for k in keys} for n in live.seq["notes"]), key=lambda n: n["idx"])
    fresh = [{k: n[k] for k in keys} for n in notes]
    assert mine == fresh, (what, [(a, c) for a, c in zip(mine, fresh) if a != c][:3], len(mine), len(fresh))
    # (v15 TRACK_OP mute / solo: the MPC bumps its counters at +0x1E / +0x1F; the watch brings them over in ~1 s)
    end = time.time() + 4
    while live.seq["head_raw"] != blk()[:S.HEAD_LEN] and time.time() < end:
        settle(0.05)
    h, b = live.seq["head_raw"], blk()
    assert h == b[:S.HEAD_LEN], (what, "header copy", [(hex(i), h[i], b[i]) for i in range(S.HEAD_LEN) if h[i] != b[i]])


def key(k, mods=Qt.ControlModifier):
    grid.setFocus()
    QTest.keyClick(grid, k, mods)


def undo_key():
    key(Qt.Key_Z)


def redo_key():
    key(Qt.Key_Y)


def mid(note):
    r = grid.note_rect(note)
    return QPoint(int(r.left() + min(6, r.width() / 3)), int(r.center().y()))


def drag_note(note, dx, dy, mods=Qt.NoModifier):
    p0 = mid(note)
    p1 = QPoint(p0.x() + dx, p0.y() + dy)
    QTest.mousePress(grid, Qt.LeftButton, Qt.NoModifier, p0)
    if dx:
        QTest.mouseMove(grid, QPoint(p0.x() + (5 if dx > 0 else -5), p0.y()))
    else:
        QTest.mouseMove(grid, QPoint(p0.x(), p0.y() + (5 if dy > 0 else -5)))
    QApplication.sendEvent(grid, QMouseEvent(QEvent.MouseMove, QPointF(p1), QPointF(grid.mapToGlobal(p1)),
                                             Qt.NoButton, Qt.LeftButton, mods))
    QTest.mouseRelease(grid, Qt.LeftButton, mods, p1)


def lane_point(note, vel):
    v = grid.vel_rect()
    x = grid.x_of(note.tick) + 1
    y = v.bottom() - 3 - vel / 127 * (v.height() - 10)
    return QPoint(int(round(x)), int(round(y)))


def drag_vel(note, vel):
    p = lane_point(note, vel)
    QTest.mousePress(grid, Qt.LeftButton, Qt.NoModifier, p)
    QTest.mouseMove(grid, p)
    QTest.mouseRelease(grid, Qt.LeftButton, Qt.NoModifier, p)


def press_edge(note, dx):
    r = grid.note_rect(note)
    p0 = QPoint(int(r.right() - 2), int(r.center().y()))
    p1 = QPoint(p0.x() + dx, p0.y())
    QTest.mousePress(grid, Qt.LeftButton, Qt.NoModifier, p0)
    QTest.mouseMove(grid, p1)
    QTest.mouseRelease(grid, Qt.LeftButton, Qt.NoModifier, p1)


def view(ppt=1.0):
    """A fixed view: 1 px = 1 tick from tick 0, top rows, no track highlighted."""
    win.set_mode(1)
    grid.ppt, grid.scroll_x, grid.scroll_y = ppt, 0, 0
    grid._clamp()
    grid.update()
    settle(0.05)


def notes(track=None, pad=None):
    return sorted((n for n in grid.pat.notes.values() if n.ev is not None and (track is None or n.track == track)
                   and (pad is None or n.pad == pad)), key=lambda n: (n.tick, n.pad))


def one_edit(what, do, expect=None):
    """Make one edit through the page, wait until it is in HISTORY; returns (state before, after, grid before,
    after, its Entry)."""
    quiet()
    s0, g0, old = state(), gnotes(), set(map(id, rows()))
    seen = set(map(id, hist.entries))
    do()
    wait(lambda: sum(id(x) not in old for x in rows()) == 1, 15, f"{what}: live row in HISTORY")
    quiet()
    s1, g1 = state(), gnotes()
    assert s1 != s0, f"{what}: nothing changed on the MPC"
    e = rows()[-1]
    assert id(e) not in old and sum(id(x) not in old for x in rows()) == 1, what
    assert e.applied and not e.broken, what
    if expect:
        assert e.label.startswith(expect), (what, e.label)
    new = [x for x in hist.entries if id(x) not in seen]
    # 8. no "mpc" line that says the same as the journaled job (it used to be logged AND journaled)
    dup = [x.label for x in new if x.kind == "mpc" and (x.label == e.label or e.label in x.label)]
    assert not dup, (what, dup)
    in_sync(what + " (after)")
    return s0, s1, g0, g1, e


def undo_redo(what, s0, s1, g0, g1, e, check_grid=True, allow_order=False):
    """Ctrl+Z on the grid -> the MPC as before, the grid shows the old notes; Ctrl+Y -> as after."""
    n_entries = len(hist.entries)
    undo_key()
    wait(lambda: not e.applied and not hist.busy, 20, f"{what}: undo")
    quiet()
    assert same(state(), s0, what + " undo", allow_order), (what, "undo", diff_text(state(), s0), said[-3:])
    if check_grid:
        assert gnotes() == g0, (what, "grid after undo")
    in_sync(what + " (undone)")
    assert said[-1] == f"Undo: {e.label}", (what, said[-1])
    redo_key()
    wait(lambda: e.applied and not hist.busy, 20, f"{what}: redo")
    quiet()
    assert same(state(), s1, what + " redo", allow_order), (what, "redo", diff_text(state(), s1), said[-3:])
    if check_grid:
        assert gnotes() == g1, (what, "grid after redo")
    in_sync(what + " (redone)")
    assert said[-1] == f"Redo: {e.label}", (what, said[-1])
    assert len(hist.entries) == n_entries, (what, [x.label for x in hist.entries[n_entries:]])   # 8. no extra rows


def scenario(what, do, expect=None, check_grid=True, allow_order=False):
    r = one_edit(what, do, expect)
    k = len(ORDER_ONLY)
    undo_redo(what, *r, check_grid=check_grid, allow_order=allow_order)
    note = (" (same events, but their order WITHIN one tick differs: " + ", ".join(ORDER_ONLY[k:]) + ")"
            if ORDER_ONLY[k:] else "")
    print(f"ok  1. {what}: one live row {r[4].label!r}; Ctrl+Z = the bytes from before, Ctrl+Y = after{note}")
    return r


# ---------------------------------------------------------------- 1. single edits through the page
view()
page._focus(None)
first_state = state()                        # (scenario 2 + the end: everything undone = this)

# velocity lane
t4 = notes(4)[0]
grid.sel = {t4.id}
scenario("velocity lane", lambda: drag_vel(t4, 64), "Velocity")

# length: drag the right edge
grid.sel = set()
t4 = notes(4)[0]
scenario("length edge", lambda: press_edge(t4, 100), "Length")

# move one pad row down, in place (POKE: only the note byte)
view()
hat = notes(2)[3]
scenario("move in place (pad row down)", lambda: drag_note(hat, 0, grid.row_h), "Move")

# move a small nudge in time within its neighbours (POKE: tick bytes)
hat = notes(2)[3]
lo, hi = live.move_bounds({hat.ev})[hat.ev]
assert lo < hat.tick < hi, (lo, hat.tick, hi)
want = min(hi, hat.tick + 2)
scenario("move in place (time nudge)", lambda: drag_note(hat, want - hat.tick, 0, Qt.ShiftModifier), "Move")

# move far: past other events (NOTE_MOVE, the MPC reorders)
hat = notes(2)[2]
r = scenario("move past other events", lambda: drag_note(hat, 200, 0, Qt.ShiftModifier), "Move",
             allow_order=True)
assert r[0][0][:4] == r[1][0][:4]                                  # (same number of events: a move)

# double-click an empty spot: add a note on the highlighted track
view()
page._focus(2)
grid.snap = 24
pad = 20
grid.scroll_y = pad * grid.row_h - 60
grid._clamp()
grid.update()
settle(0.05)
pt = QPoint(int(grid.x_of(2 * 96 + 10)), int(grid.y_of(pad) + grid.row_h / 2))
assert grid.note_at(QPointF(pt)) is None
scenario("double-click add", lambda: QTest.mouseDClick(grid, Qt.LeftButton, Qt.NoModifier, pt), "Add")
page._focus(None)

# the first note on a track without notes: the Add + 'marked as recorded on' (+0x23, else the MPC doesn't play it)
# are two jobs, but ONE row (the page folds the mark into the Add's entry): one Ctrl+Z = as before
quiet()
s0, seen = state(), set(map(id, hist.entries))
t_new = next(t for t in range(48, 30, -1) if t not in live.seq["tracks"])
page._show_track(t_new, lambda ok: page._add_note(5, 96), pin=True)
wait(lambda: sum(x.kind == "live" and id(x) not in seen for x in hist.entries) == 1, 15, "add on an empty track")
quiet()
one = [x for x in hist.entries if id(x) not in seen]
assert [x.kind for x in one] == ["live"] and one[0].label.startswith("Add"), [(x.kind, x.label) for x in one]
assert [r["k"] for r in one[0].action.entry["recs"]] == ["add", "blk"], one[0].action.entry["recs"]
s1 = state()
used = lambda: mpc.seq_blk[S.TRACK_OFF + S.TRACK_SIZE * t_new + S.USED_OFF]
assert used() == 1
undo_key()
wait(lambda: not hist.busy, 20, "undo")
quiet()
assert state() == s0 and used() == 0, diff_text(state(), s0)
redo_key()
wait(lambda: not hist.busy, 20, "redo")
quiet()
assert state() == s1, diff_text(state(), s1)
assert [x.kind for x in hist.entries if id(x) not in seen] == ["live"]       # (no extra rows from undo / redo)
in_sync("first note on a track")
page._focus(None)
print(f"ok  1. first note on empty track {t_new:02d}: 1 row (the 'recorded on' mark folded into the Add); "
      "Ctrl+Z = un-marked + note gone, Ctrl+Y = both back")

# Del of 3 selected notes (on 2 tracks)
view()
victims = [notes(1)[1], notes(2)[5], notes(3)[0]] if notes(3) else [notes(1)[1], notes(1)[2], notes(2)[5]]


def del3():
    grid.sel = {n.id for n in victims}
    key(Qt.Key_Delete, Qt.NoModifier)


scenario("Del of 3 notes", del3, "Remove 3", allow_order=True)

# paste: Ctrl+C on 3 hats, click an empty spot in bar 2, Ctrl+V
view()
page._focus(2)
src = notes(2)[:3]


def paste():
    grid.sel = {n.id for n in src}
    key(Qt.Key_C)
    empty = next(p_ for p_ in range(1, 12) if not any(n.pad == p_ for n in grid.pat.notes.values()))
    QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, QPoint(int(grid.x_of(384 + 5)),
                                                                int(grid.y_of(empty) + grid.row_h / 2)))
    assert grid.cursor_tick == 384, grid.cursor_tick
    key(Qt.Key_V)


scenario("paste", paste, "Paste 3")
page._focus(None)

# move notes to another track (right-click menu -> move_requested): only their track bytes
view()
tracks = sorted(live.seq["tracks"])
mv = notes(1)[:2]
target = next(t for t in tracks if t not in (1,))
scenario("move to another track", lambda: grid.move_requested.emit(mv, target), "Move 2 notes to track")

# copy to a track (copy_requested: adds notes)
cp = notes(1)[:2]
scenario("copy to a track", lambda: grid.copy_requested.emit(cp, target), "Copy 2 notes to track")
page._focus(None)

# mute click (the M button in the track list)
view()
tm = sorted(page.rows)[0]
was = live.seq["tracks"][tm]["muted"]
scenario("mute click", lambda: page.rows[tm].mute.click())
assert live.seq["tracks"][tm]["muted"] == (not was) and page.rows[tm].mute.isChecked() == (not was)
undo_key()
wait(lambda: not hist.busy, 20, "mute undo")
quiet()
assert live.seq["tracks"][tm]["muted"] == was and page.rows[tm].mute.isChecked() == was, "M button after undo"
redo_key()
wait(lambda: not hist.busy, 20, "mute redo")
quiet()
print("ok  1. mute: the M button follows undo / redo")

# solo (v15: the MPC's own solo; bit 6 + the solo switch)
ts = sorted(page.rows)[1]
r = scenario("solo", lambda: page.rows[ts].solo.click(), "Solo")
assert r[1][1] != r[0][1] or r[1][0] != r[0][0]
r = scenario("solo off", lambda: page.rows[ts].solo.click(), "Solo off")

# tempo spin box
t0 = live.seq["tempo"]
scenario("tempo box", lambda: page.tempo_box.setValue(t0 + 7))
assert abs(page.tempo_box.value() - (t0 + 7)) < 0.01
undo_key()
wait(lambda: not hist.busy, 20, "tempo undo")
quiet()
assert abs(page.tempo_box.value() - t0) < 0.01 and abs(live.seq["tempo"] - t0) < 0.01, page.tempo_box.value()
redo_key()
wait(lambda: not hist.busy, 20, "tempo redo")
quiet()
print("ok  1. tempo: the BPM box follows undo / redo")

# typed into the BPM box + Enter: the focus stays in the box, Ctrl+Z there = the MPC's undo (the box has nothing of
# its own to undo any more); while typing, Ctrl+Z still undoes the typing
from PySide6.QtWidgets import QLineEdit             # noqa: E402
sb = page.tempo_box
le = sb.findChild(QLineEdit)
t0 = live.seq["tempo"]


def type_tempo():
    sb.setFocus()
    settle(0.05)
    QTest.keyClick(sb, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClicks(sb, "123")
    QTest.keyClick(sb, Qt.Key_Z, Qt.ControlModifier)            # typing undone in the box (nothing to the MPC)
    assert le.text() != "123 bpm" and live.seq["tempo"] == t0, le.text()
    QTest.keyClicks(sb, "123")
    QTest.keyClick(sb, Qt.Key_Return)


s0, s1, g0, g1, e = one_edit("tempo typed", type_tempo)
assert QApplication.focusWidget() is sb and abs(live.seq["tempo"] - 123) < 0.01
QTest.keyClick(sb, Qt.Key_Z, Qt.ControlModifier)
wait(lambda: not e.applied and not hist.busy, 20, "Ctrl+Z in the BPM box")
quiet()
assert state() == s0 and abs(sb.value() - t0) < 0.01, (sb.value(), t0)
QTest.keyClick(sb, Qt.Key_Y, Qt.ControlModifier)
wait(lambda: e.applied and not hist.busy, 20, "Ctrl+Y in the BPM box")
quiet()
assert state() == s1 and abs(sb.value() - 123) < 0.01
print("ok  1. BPM typed + Enter, focus still in the box: Ctrl+Z / Ctrl+Y = the MPC's undo / redo (while typing, "
      "Ctrl+Z undoes the typing)")

# rename a track (the track list's rename -> _ask_name)
tr = sorted(page.rows)[0]
old_name = live.seq["tracks"][tr]["name"]
page._ask_name = lambda title, cur: "UndoMe"
scenario("rename track", lambda: page._rename_track(tr), f"Track {tr:02d}")
assert live.seq["tracks"][tr]["name"] == "UndoMe" and page.rows[tr].name.text() == "UndoMe"
undo_key()
wait(lambda: not hist.busy, 20, "rename undo")
quiet()
assert live.seq["tracks"][tr]["name"] == old_name, live.seq["tracks"][tr]["name"]
assert page.rows[tr].name.text() == (old_name or f"Track{tr:02d}"), page.rows[tr].name.text()
redo_key()
wait(lambda: not hist.busy, 20, "rename redo")
quiet()
assert page.rows[tr].name.text() == "UndoMe"
print("ok  1. rename track: the track list shows the old name after undo, the new one after redo")




# ---------------------------------------------------------------- 2. a chain of 5 edits, HISTORY clicks, Undo button
def row_of(e):
    """The HISTORY tab's row (QListWidgetItem) of entry e."""
    i = hist.entries.index(e)
    lst = win.history.list
    return next(lst.item(k) for k in range(lst.count()) if lst.item(k).data(Qt.UserRole) == i)


def click_row(e):
    win.set_mode(3)
    settle(0.05)
    lst = win.history.list
    it = row_of(e)
    lst.scrollToItem(it)
    settle(0.05)
    QTest.mouseClick(lst.viewport(), Qt.LeftButton, Qt.NoModifier, lst.visualItemRect(it).center())


def struck(e):
    return row_of(e).font().strikeOut()


view()
page._focus(None)
chain, after = [], []
k0 = len(rows())


def edit(what, do, expect=None):
    r = one_edit(what, do, expect)
    chain.append(r[4])
    after.append(r[1])
    return r


t4 = notes(4)[0]
grid.sel = {t4.id}
s_start = edit("chain 1: velocity", lambda: drag_vel(t4, 30), "Velocity")[0]
grid.sel = set()
edit("chain 2: tempo", lambda: page.tempo_box.setValue(live.seq["tempo"] + 3))
page._ask_name = lambda title, cur: "Chained"
edit("chain 3: rename sequence", page._rename_seq, "Sequence")
view()
victim = notes(2)[4]
edit("chain 4: remove a note", lambda: (setattr(grid, "sel", {victim.id}), key(Qt.Key_Delete, Qt.NoModifier)),
     "Remove")
edit("chain 5: mute", lambda: page.rows[sorted(page.rows)[-1]].mute.click())
assert len(rows()) == k0 + 5

click_row(chain[0])                                     # back to right after edit 1 (undo 5, 4, 3, 2)
wait(lambda: not hist.busy and not chain[1].applied, 30, "jump to edit 1")
quiet()
assert [e.applied for e in chain] == [True, False, False, False, False], [e.applied for e in chain]
assert same(state(), after[0], "jump back to chain 1", True), diff_text(state(), after[0])
assert said[-1] == f"Jumped to: {chain[0].label}", said[-1]
assert live.seq["name"] != "Chained" and all(struck(e) for e in chain[1:]) and "◀ now" in row_of(chain[0]).text()
in_sync("jump back")
click_row(chain[-1])                                    # forward again: all 5
wait(lambda: not hist.busy and chain[-1].applied, 30, "jump to edit 5")
quiet()
assert all(e.applied for e in chain) and same(state(), after[-1], "jump forward to chain 5", True), \
    diff_text(state(), after[-1])
assert live.seq["name"] == "Chained" and page.name_btn.text().startswith("Chained") if hasattr(page, "name_btn") \
    else live.seq["name"] == "Chained"
in_sync("jump forward")
print(f"ok  2. chain of 5: click edit 1 in HISTORY = the MPC right after edit 1 (4 undone, struck out); click edit "
      f"5 = all 5 back")

clicks = 0
while hist.can_undo():                                  # the Undo button until there is nothing left
    assert win.history.undo_b.isEnabled()
    win.history.undo_b.click()
    clicks += 1
    wait(lambda: not hist.busy, 30, f"undo button {clicks}")
    quiet(0.05)
assert not win.history.undo_b.isEnabled() and all(not e.applied for e in rows()), [e.label for e in rows() if e.applied]
assert same(state(), first_state, "undo everything", True), diff_text(state(), first_state)
in_sync("all undone")
print(f"ok  2. the Undo button {clicks} times (every change of this test): the MPC holds the original bytes again"
      + (" (order within a tick differs)" if "undo everything" in ORDER_ONLY else ""))
while hist.can_redo():                                  # (and everything back, for what follows)
    hist.redo()
    wait(lambda: not hist.busy, 30, "redo all")
quiet()
assert same(state(), after[-1], "redo everything", True), diff_text(state(), after[-1])
print("ok  2. ... and Redo until the end: the MPC as after the last edit")

# ---------------------------------------------------------------- 3. after a full re-read / another sequence and back
view()
t4 = notes(4)[0]
grid.sel = {t4.id}
s0, s1, g0, g1, e = one_edit("velocity before a re-read", lambda: drag_vel(t4, 90), "Velocity")
r0 = live.reader.gen
live.read()
wait(lambda: live.reader.gen > r0 and not live.reader.busy, 30, "re-read")
quiet()
undo_redo("after a re-read", s0, s1, g0, g1, e)
print("ok  3. undo / redo after a full re-read of the sequence (the notes are found by content)")

num = live.seq["head_raw"][S.NUM_OFF]
other = next(b[S.NUM_OFF] for b in mpc.blocks() if b[S.NUM_OFF] != num)
grid.sel = set()
s0, s1, g0, g1, e = one_edit("tempo before switching", lambda: page.tempo_box.setValue(live.seq["tempo"] - 4))
mpc._select(other)                                      # like turning the wheel on the MPC
wait(lambda: live.seq and live.seq["head_raw"][S.NUM_OFF] == other and not live.reader.busy, 30, "other seq read")
quiet()
sx = state()
undo_key()                                              # 4. refused there: names the sequence, nothing flips
settle(0.3)
assert e.applied and not e.broken and not hist.busy, "flipped on another sequence"
assert f"Sequence {num:02d}" in said[-1] and "not done" in said[-1] and "select it first" in said[-1], said[-1]
assert state() == sx, "wrote on another sequence"
print(f"ok  4. on another sequence ({other:02d}): Ctrl+Z refused: {said[-1]!r}")
mpc._select(num)
wait(lambda: live.seq and live.seq["head_raw"][S.NUM_OFF] == num and not live.reader.busy, 30, "back")
quiet()
view()
undo_redo("after another sequence and back", s0, s1, g0, g1, e)
print("ok  3. undo / redo after another sequence was selected and then this one again")

# ---------------------------------------------------------------- 4. refusals: playing, LIVE EDIT off
view()
victim = notes(2)[6]
sD, sD1, gD, gD1, eD = one_edit("remove before playing",
                                lambda: (setattr(grid, "sel", {victim.id}), key(Qt.Key_Delete, Qt.NoModifier)),
                                "Remove")
t4 = notes(4)[0]
grid.sel = {t4.id}
sV, sV1, gV, gV1, eV = one_edit("velocity before playing", lambda: drag_vel(t4, 45), "Velocity")
grid.sel = set()
L.playing = mpc.playing = True
settle(0.3)
undo_key()                                              # the velocity: fine while playing
wait(lambda: not eV.applied and not hist.busy, 20, "velocity undo while playing")
quiet()
assert state() == sV1[:0] + sV, diff_text(state(), sV)
undo_key()                                              # the remove: needs the MPC stopped
settle(0.3)
assert eD.applied and not eD.broken and state() == sV and "Stop the MPC first" in said[-1], said[-1]
print(f"ok  4. while playing: a velocity undo works, the remove's undo is refused: {said[-1]!r}")
L.playing = mpc.playing = False
settle(0.7)
page._set_live(False)
undo_key()
settle(0.3)
assert eD.applied and state() == sV and "LIVE EDIT is off" in said[-1], said[-1]
print(f"ok  4. LIVE EDIT off: refused, nothing written: {said[-1]!r}")
page._set_live(True)
undo_key()
wait(lambda: not eD.applied and not hist.busy, 20, "remove undo")
quiet()
assert same(state(), sD, "remove undo after stop", True), diff_text(state(), sD)
for _ in range(2):
    redo_key()
    wait(lambda: not hist.busy, 20, "redo")
quiet()
assert eD.applied and eV.applied and state() == sV1, diff_text(state(), sV1)
print("ok  4. stopped + LIVE EDIT on again: the remove's undo works; both redone")

# ---------------------------------------------------------------- 5. a note changed behind the app's back
view()
t4 = notes(4)[0]
grid.sel = {t4.id}
s0, s1, g0, g1, e = one_edit("velocity, then changed on the MPC", lambda: drag_vel(t4, 70), "Velocity")
ev = live.seq["notes"][[n["idx"] for n in live.seq["notes"]].index(t4.ev)]["idx"]
o = S.EV_OFF + S.EV_SIZE * ev + S.EV_FIELDS["vel"][0]
mpc.seq_blk[o] = 33                                     # like a step edit on the MPC (the watch doesn't see it)
sx = state()
undo_key()
wait(lambda: not hist.busy, 20, "undo of a changed note")
quiet()
assert state() == sx, diff_text(state(), sx)            # nothing written
assert e.applied and not e.broken, "flipped / broken although nothing was written"
assert "failed" in said[-1] and "nothing changed" in said[-1] and "changed on the MPC" in said[-1], said[-1]
print(f"ok  5. one note changed on the MPC: undo stops, nothing written, entry unchanged: {said[-1]!r}")
undo_key()                                              # again, now the app has read the MPC's value
wait(lambda: not hist.busy, 20, "undo again")
quiet()
assert state() == sx and e.applied and not e.broken and "nothing changed" in said[-1], said[-1]
print(f"ok  5. ... again after the re-read: {said[-1]!r}")
mpc.seq_blk[o] = s1[0][o]                               # put it back the way the app left it
live.read()
wait(lambda: not live.reader.busy, 20, "read")
quiet()

# several notes in one drag (tick 0), the FIRST one changed on the MPC: the undo writes the others, then stops
view()
grid.sel = set()
kick = next(n for n in notes() if n.tick == 0)
s0, s1, g0, g1, e = one_edit("velocity of the notes at tick 0", lambda: drag_vel(kick, 111), "Velocity of")
recs = e.action.entry["recs"]
assert len(recs) >= 2 and all(r["k"] == "ev" for r in recs), recs
first = recs[0]["after"]
ev = next(i for i, b in enumerate(events(blk())) if b == first)
o = S.EV_OFF + S.EV_SIZE * ev + S.EV_FIELDS["len"][0]
mpc.seq_blk[o] ^= 0x01                                  # its length changed on the MPC
sx = state()
undo_key()
wait(lambda: not hist.busy, 20, "half undo")
quiet()
assert e.broken and e.applied, (e.broken, e.applied)
assert "⚠" in said[-1] and "part of it is done" in said[-1], said[-1]
now = events(blk())
changed = [i for i, (a, b) in enumerate(zip(events(sx[0]), now)) if a != b]
want = sorted(i for i, b in enumerate(events(sx[0])) if any(b == r["after"] for r in recs[1:]))
assert changed == want and state()[1:] == sx[1:] and blk()[:S.EV_OFF] == sx[0][:S.EV_OFF], (changed, want)
assert all(now[i] == next(r["before"] for r in recs if r["after"] == events(sx[0])[i]) for i in changed)
assert "⚠" in row_of(e).text(), row_of(e).text()
assert not hist.can_undo() and not win.history.undo_b.isEnabled()
undo_key()
settle(0.2)
assert "⚠" in said[-1] and "can't go past" in said[-1] and state() == state(), said[-1]
print(f"ok  5. first of {len(recs)} notes changed on the MPC: the others went back, then it stopped; entry ⚠ "
      f"(a barrier), only those {len(changed)} events written: {said[-2]!r}")

# ---------------------------------------------------------------- 6. a new edit after two undos drops the redo branch
# (the ⚠ barrier stays where it is: start a fresh branch from a state the app knows)
mpc.seq_blk[o] ^= 0x01
live.read()
wait(lambda: not live.reader.busy, 20, "read")
quiet()
view()
t4 = notes(4)[0]
grid.sel = {t4.id}
a = one_edit("branch a", lambda: drag_vel(t4, 50), "Velocity")[4]
grid.sel = set()
b = one_edit("branch b", lambda: page.tempo_box.setValue(live.seq["tempo"] + 1))[4]
for _ in range(2):
    undo_key()
    wait(lambda: not hist.busy, 20, "undo")
quiet()
assert not a.applied and not b.applied and struck(a) and struck(b)
grid.sel = {t4.id}
c = one_edit("branch c", lambda: drag_vel(t4, 20), "Velocity")[4]
assert a not in hist.entries and b not in hist.entries and c in hist.entries
lst = win.history.list
assert not any(lst.item(k).font().strikeOut() for k in range(lst.count())), "struck-out rows left"
assert not hist.can_redo()
print("ok  6. a new edit after two undos: the two undone rows are gone, nothing to redo")

# ---------------------------------------------------------------- 7. while an undo runs
view()
victims = [notes(1)[1], notes(2)[5], notes(2)[7]]
grid.sel = {n.id for n in victims}
s0, s1, g0, g1, e = one_edit("remove 3 for the busy test", lambda: key(Qt.Key_Delete, Qt.NoModifier), "Remove 3")
other_note = notes(4)[0]
vel0 = live.note_event(other_note.ev)["vel"]
said.clear()
undo_key()
assert hist.busy and grid.busy, "the undo should still run"
undo_key()                                              # a second Ctrl+Z right away
assert said[-1].startswith("Busy with the last undo"), said[-1]
msgs = []
page.message.connect(msgs.append)
refused = []
grid.refused.connect(refused.append)
grid.sel = {other_note.id}
key(Qt.Key_Delete, Qt.NoModifier)                       # a grid edit while it runs: refused
drag_vel(other_note, 10)
assert any("Busy" in m for m in msgs) and refused, (msgs, refused)
wait(lambda: not hist.busy, 20, "the undo ends")
quiet()
assert not e.applied and same(state(), s0, "busy test undo", True), diff_text(state(), s0)
assert next(n for n in live.seq["notes"] if n["track"] == 4)["vel"] == vel0 and same(state(), s0, "busy", True)
in_sync("busy test")
print(f"ok  7. while an undo runs: Ctrl+Z again = {said[1]!r}; Del / velocity drag refused ({refused[-1]!r}); "
      "the undo finished fine")
redo_key()
wait(lambda: not hist.busy, 20, "redo")
quiet()
assert e.applied and same(state(), s1, "busy test redo", True)

# a mute click while an undo runs (here: of the swing, between its PEEK and POKE) is a change of its own: its row
sw0 = page.swing_box.value()
s0, s1, g0, g1, e = one_edit("swing box", lambda: page.swing_box.setValue(sw0 + 6 if sw0 < 69 else 50),
                             "MPC Timing Correct")
assert s1[2] != s0[2]
tm = sorted(page.rows)[0]
was = live.seq["tracks"][tm]["muted"]
seen = set(map(id, hist.entries))
undo_key()
wait(lambda: live._tcw is not None, 10, "the swing undo writes")
page.rows[tm].mute.click()                              # (not a grid edit: the mute button takes it)
wait(lambda: not hist.busy and not live._busy_writing() and not live._tcw, 20, "both done")
quiet()
mine = [x for x in hist.entries if id(x) not in seen]
assert [x.kind for x in mine] == ["live"] and mine[0].label.startswith(f"Track {tm:02d} "), \
    [(x.kind, x.label) for x in mine]
assert mpc.tc_word == s0[2] and mpc.track_muted(tm) == (not was), "swing undone + the mute on the MPC"
assert e not in hist.entries                            # (undone, then a new change came: a dropped redo)
undo_key()                                              # the mute is undoable like any other change
wait(lambda: not mine[0].applied and not hist.busy, 20, "mute undo")
quiet()
assert mpc.track_muted(tm) == was and state()[0] == s0[0], diff_text(state(), s0)
print("ok  7. a mute click while an undo runs gets its own live row (it used to vanish from HISTORY) and "
      "can be undone")

# ---------------------------------------------------------------- 8. no duplicate "mpc" line for a journaled job
lives = {x.label for x in hist.entries if x.kind == "live"}
dups = [x.label for x in hist.entries if x.kind == "mpc" and x.label in lives]
assert not dups, dups
print(f"ok  8. HISTORY: {len(lives)} live rows, none of them also as an 'mpc' line")

if ORDER_ONLY:
    print("NOTE: same events but another order within one tick after: " + ", ".join(sorted(set(ORDER_ONLY))))
win.close()
settle(0.2)
print("ALL OK")
