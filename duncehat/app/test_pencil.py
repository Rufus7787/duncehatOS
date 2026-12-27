"""
test_pencil.py - the Pencil tool in the live SEQ + TRACK grid (FL Studio style) and the stacked-notes badge, the way
they are used: the real main window (--demo, virtual MPC, offscreen), LIVE EDIT on, mouse + keys on the grid,
Ctrl+Z on the grid, HISTORY rows. Checks the MPC's memory byte for byte.

    python test_pencil.py

    1. P = Pencil, E / Esc = back to Select (that Esc keeps the selection), P again = off
    2. click an empty spot = one new note: snapped (floor, like double-click), on the highlighted track, velocity +
       length copied from the last clicked note; exactly that 16-byte event is new in the MPC; one HISTORY row;
       Ctrl+Z removes it again (bytes as before)
    3. no highlighted track: the MPC's current track; no track known at all: refused, nothing written
    4. drag before you let go = the note lands where you let go (snapped); Shift = free tick
    5. the template's tune comes along on the same pad's own row; a tune row gives its own tune
    6. press on a note in Pencil = move, like Select (no note added)
    7. right-click = remove; right-drag over several notes = all of them in ONE HISTORY row
    8. refused with the reason, nothing written: LIVE EDIT off, recording, playing (add and remove)
    9. stacked notes: badge + 'N notes stacked here: tracks ..' only for same pad + same tick on different tracks

The page hooks this lane asks the coordinator for (A.md): _add_note(pad, tick, level, length, vel) connected to
grid.pencil_add, and the stack text in the info line. Until they are in SeqTrackPage, this file puts stand-ins in
(the same code as in A.md), so it runs either way.
"""
import inspect
import os
import sys
import time
from collections import Counter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QPoint, QPointF, QStandardPaths
from PySide6.QtGui import QColor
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

import seqtrack as ST                       # noqa: E402
from seqtrack import SeqTrackPage, LiveGrid, pad_label, PPQ   # noqa: E402
from model import Note, Project             # noqa: E402

# ---- stand-ins for the page hooks (A.md "Hooks for the coordinator"), only while SeqTrackPage doesn't have them
HOOKED = "length" in inspect.signature(SeqTrackPage._add_note).parameters
if not HOOKED:
    def _add_note(self, pad, tick, level=0, length=0, vel=0):
        g = self.grid
        self._pending_add = None
        track = self._track_for_new()
        if track is None:
            self.message.emit("Pick a track first (click it in the track list): the new note goes on that track")
            return
        if track not in self.live.seq["tracks"]:
            self.message.emit(f"Reading track {track:02d} (no notes yet)…")

            def then(ok):
                if ok:
                    self._add_note(pad, tick, level, length, vel)
                else:
                    self.message.emit(f"Couldn't read track {track:02d} from the MPC: nothing added")
            self._show_track(track, then, pin=True)
            return
        if self._prog_waiting(track):
            self._pending_add = (pad, tick, level, length, vel)
            self.message.emit(f"Reading track {track:02d}'s program first…")
            return
        vel = vel or self._last_vel              # (0 = not given: the last clicked note's velocity, as before)
        length = max(1, min(length or (g.snap if g.snap > 1 else PPQ // 4), self.live.length - tick))
        op = {"op": "add", "tick": tick, "track": track, "note": self._note_for(track, pad), "vel": vel,
              "len": length, "level": level}
        self._structure([op], f"Add · Track {track:02d} pad {pad_label(pad)} at {g.fmt(tick)} · velocity "
                              f"{vel}" + (f" · tune {S.tune_label(level)}" if level else ""), select=True,
                        retry="double-click")
    SeqTrackPage._add_note = _add_note

    _orig_info = SeqTrackPage._note_info

    def _note_info(self, n):
        _orig_info(self, n)
        st = self.grid.stack_text(n) if n else ""
        if st:
            self.info.setText(self.info.text() + "  ·  " + st)
    SeqTrackPage._note_info = _note_info

from duncehat import MainWindow             # noqa: E402  (after the spy and the stand-ins)
from theme import STYLESHEET, C             # noqa: E402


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
if not HOOKED:
    grid.pencil_add.connect(page._add_note)
wait(lambda: made and L.connected and live.seq is not None, 20, "sequence read")
mpc = made[-1]
wait(lambda: live.tc_word is not None and L.version >= 15, 15, "Timing Correct + version")
page.fold_btn.setChecked(False)              # all 48 pad rows (the clicks below count on fixed rows)
page._set_live(True)
page._confirm = lambda text, title="": True
msgs = []
page.message.connect(msgs.append)
settle(0.5)


# ---------------------------------------------------------------- helpers
def idle():
    return (not hist.busy and not grid.busy and not live._busy_writing() and not live.reader.busy
            and not live._tcw and live.seq is not None)


def quiet(secs=0.25):
    wait(idle, 20, "idle")
    settle(secs)
    wait(idle, 20, "idle again")


def blk():
    return bytes(mpc.seq_blk)


def events(b=None):
    b = blk() if b is None else b
    n = (len(b) - S.EV_OFF) // S.EV_SIZE
    evs = [bytes(b[S.EV_OFF + S.EV_SIZE * i:S.EV_OFF + S.EV_SIZE * (i + 1)]) for i in range(n)]
    return [e for e in evs if int.from_bytes(e[:4], "little") != S.END]


def ev_diff(before, after):
    """(events only in after, events only in before), as Counters of the 16 raw bytes."""
    a, b = Counter(events(after)), Counter(events(before))
    return a - b, b - a


def in_sync(what):
    mem = S.parse_events(blk()[S.EV_OFF:])[0]
    keys = ("tick", "track", "note", "vel", "len", "level", "idx")
    assert sorted(tuple(e[k] for k in keys) for e in mem) == sorted(tuple(e[k] for k in keys)
                                                                   for e in live.seq["notes"]), what


def rows():
    return [e for e in hist.entries if e.kind == "live"]


def key(k, mods=Qt.NoModifier):
    grid.setFocus()
    QTest.keyClick(grid, k, mods)


def view(ppt=1.0, pad=None):
    """1 px = 1 tick from tick 0 (exact ticks under the mouse), pad (optional) about 60 px below the ruler."""
    grid.ppt, grid.scroll_x = ppt, 0
    grid.scroll_y = 0 if pad is None else max(0, pad * grid.row_h - 60)
    grid._clamp()
    grid.update()
    settle(0.05)


def at(tick, pad):
    return QPoint(int(round(grid.x_of(tick))), int(grid.y_of(pad) + grid.row_h / 2))


def mid(note):
    r = grid.note_rect(note)
    return QPoint(int(r.left() + min(6, r.width() / 3)), int(r.center().y()))


def notes(track=None, pad=None):
    return sorted((n for n in grid.pat.notes.values() if n.ev is not None and (track is None or n.track == track)
                   and (pad is None or n.pad == pad)), key=lambda n: (n.tick, n.pad))


def empty_spot(pad, t0, t1):
    """A tick in t0..t1 on pad's row where a click hits no note of ANY track (so nothing gets stacked by chance)."""
    for t in range(t0, t1, grid.snap):
        pt = at(t + 3, pad)
        if not grid.notes_here(QPointF(pt)) and not any(n.pad == pad and t - 2 <= n.tick < t + grid.snap
                                                        for n in grid.pat.notes.values()):
            return t
    raise AssertionError(f"no empty spot on pad {pad}")


def one_row(what, do, expect):
    """Do one edit, wait for its single HISTORY row; returns (MPC bytes before, after, the row)."""
    quiet()
    b0, old = blk(), set(map(id, rows()))
    do()
    wait(lambda: sum(id(x) not in old for x in rows()) >= 1, 15, f"{what}: HISTORY row")
    quiet()
    new = [x for x in rows() if id(x) not in old]
    assert len(new) == 1 and new[0].label.startswith(expect), (what, [x.label for x in new])
    in_sync(what)
    return b0, blk(), new[0]


def undo():
    key(Qt.Key_Z, Qt.ControlModifier)
    wait(lambda: not hist.busy, 20, "undo")
    quiet()


def nothing_written(what, do, why):
    quiet()
    b0, n0, k = blk(), len(rows()), len(msgs)
    do()
    settle(0.3)
    assert blk() == b0 and len(rows()) == n0, f"{what}: wrote something"
    assert any(why in m for m in msgs[k:]), (what, msgs[k:])
    assert grid.drag is None, (what, grid.drag)


# ---------------------------------------------------------------- 1. modes
E = live.length                                      # (the demo sequence: 2 bars = 768 ticks)
view()
grid.snap = 24
assert grid.tool == "select"
said = []
grid.tool_changed.connect(said.append)
key(Qt.Key_P)
assert grid.tool == "pencil" and said == ["pencil"]
key(Qt.Key_E)
assert grid.tool == "select"
key(Qt.Key_E)                                        # (E in Select: nothing)
assert grid.tool == "select"
key(Qt.Key_P)
keep = {notes()[0].id}
grid.sel = set(keep)
key(Qt.Key_Escape)
assert grid.tool == "select" and grid.sel == keep, "Esc in Pencil: only back to Select, the selection stays"
key(Qt.Key_P)
key(Qt.Key_P)
assert grid.tool == "select" and said == ["pencil", "select", "pencil", "select", "pencil", "select"], said
grid.sel = set()
print("ok  1. P = Pencil on / off, E or Esc = Select (that Esc keeps the selection)")

# ---------------------------------------------------------------- 2. click add, template, Ctrl+Z
T = 2
page._focus(T)
view()
tmpl = next(n for n in notes(T) if n.length not in (24, PPQ // 4) and n.vel != 127
            and grid.grid_rect().contains(QPointF(mid(n))) and n.level == 0)
QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, mid(tmpl))      # Select: click = it's the template
settle(0.05)
assert grid._proto is tmpl and page._last_vel == tmpl.vel
vel, length = tmpl.vel, tmpl.length
key(Qt.Key_P)
pad = 20
view(pad=pad)
t = empty_spot(pad, 2 * 96, 6 * 96)
pt = at(t + 10, pad)                                 # 10 ticks into the cell: floor-snaps back to t
QTest.mouseMove(grid, pt)
settle(0.05)
assert grid._pen == (pad, None, t), grid._pen       # the ghost is where the click will add
grid.grab()                                          # paints the ghost + '✎ Track 02' (no crash)
b0, b1, row = one_row("pencil click", lambda: QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, pt), "Add")
new, gone = ev_diff(b0, b1)
want = S.event_bytes(t, T, page._note_for(T, pad), vel, length, 0)
assert not gone and list(new.elements()) == [want], (list(new.elements()), want)
sel = [n for n in grid.pat.notes.values() if n.id in grid.sel]
assert len(sel) == 1 and (sel[0].tick, sel[0].pad, sel[0].track) == (t, pad, T)
assert f"velocity {vel}" in row.label, row.label
undo()
assert blk() == b0, "Ctrl+Z of a pencil add: the MPC as before"
in_sync("pencil add undone")
print(f"ok  2. click = 1 note at {t} (snapped) on track {T:02d}, vel {vel} + len {length} from the last clicked note; "
      f"exactly that event is new; one row {row.label!r}; Ctrl+Z = gone again")

# ---------------------------------------------------------------- 3. no highlighted track: the MPC's track
page._focus(None)
view(pad=pad)
mt = L.mpc_track
assert mt is not None and grid.pencil_track() == mt, (mt, grid.pencil_track())
t = empty_spot(pad, 2 * 96, E)
b0, b1, row = one_row("pencil on the MPC's track",
                      lambda: QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, at(t + 1, pad)), "Add")
new, _ = ev_diff(b0, b1)
e = S.parse_events(list(new.elements())[0])[0][0]
assert (e["tick"], e["track"]) == (t, mt), (e, mt)
grid.grab()


def no_track():
    L.mpc_track = None                               # (as before the first LED read): nobody to put it on
    last, page._last_track = page._last_track, None  # ... and no clicked note to fall back on (_track_for_new)
    assert grid.pencil_track() is None
    grid.grab()                                      # the red '✎ no track' label
    QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, at(t + 200, pad))
    L.mpc_track, page._last_track = mt, last


nothing_written("no track", no_track, "pick a track first")
print(f"ok  3. nothing highlighted: on the MPC's track {mt:02d}; no track known: refused, nothing written")

# ---------------------------------------------------------------- 4. drag before release; Shift = free
page._focus(T)
view(pad=pad)
t0 = empty_spot(pad, 96, 3 * 96)
t1 = empty_spot(pad + 1, 4 * 96, E - 24)
p0, p1 = at(t0 + 5, pad), at(t1 + 7, pad + 1)
spots = []


def drag_add():
    QTest.mousePress(grid, Qt.LeftButton, Qt.NoModifier, p0)
    QTest.mouseMove(grid, QPoint((p0.x() + p1.x()) // 2, (p0.y() + p1.y()) // 2))
    QTest.mouseMove(grid, p1)
    spots.append(grid.drag["spot"])
    QTest.mouseRelease(grid, Qt.LeftButton, Qt.NoModifier, p1)


b0, b1, row = one_row("pencil drag", drag_add, "Add")
assert spots == [(pad + 1, None, t1)], spots
new, _ = ev_diff(b0, b1)
assert list(new.elements()) == [S.event_bytes(t1, T, page._note_for(T, pad + 1), vel, length, 0)]
tf = empty_spot(pad, 3 * 96, E - 24) + 13           # off the grid (1/16 = 24)
assert tf % 24
b0, b1, row = one_row("pencil Shift",
                      lambda: QTest.mouseClick(grid, Qt.LeftButton, Qt.ShiftModifier, at(tf, pad)), "Add")
new, _ = ev_diff(b0, b1)
assert S.parse_events(list(new.elements())[0])[0][0]["tick"] == tf
print(f"ok  4. drag: lands where you let go ({t0} -> {t1}, pad +1, snapped); Shift: free tick {tf}")

# ---------------------------------------------------------------- 5. tune: copied on the same pad, a tune row's own
page._focus(None)
view()
tuned = next(n for n in notes(pad=8) if n.level and grid.grid_rect().contains(QPointF(mid(n))))
key(Qt.Key_E)
QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, mid(tuned))
settle(0.05)
assert grid._proto is tuned
key(Qt.Key_P)
page._focus(tuned.track)
view(pad=8)
t = empty_spot(8, 0, E)
b0, b1, row = one_row("pencil tune copy",
                      lambda: QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, at(t + 2, 8)), "Add")
e = S.parse_events(list(ev_diff(b0, b1)[0].elements())[0])[0][0]
assert e["level"] == tuned.level and e["len"] == tuned.length and e["vel"] == tuned.vel, (e, tuned.level)
other = 9 if 9 not in grid.tuned_pads() else 10
t = empty_spot(other, 0, E)
b0, b1, row = one_row("pencil other pad",
                      lambda: QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, at(t + 2, other)), "Add")
e = S.parse_events(list(ev_diff(b0, b1)[0].elements())[0])[0][0]
assert e["level"] == 0, e                            # another pad: no tune (it's that pad's own sound)
grid.toggle_unfold(8)
rows8 = grid._layout()["rows"][8]
tune = rows8[0]                                      # the top tune row (+1: a spare row above the highest tune)
y = int(grid.y_of_tune(8, tune) + grid.sub_h / 2)
t = empty_spot(8, 0, E)
assert grid.tune_at(y) == (8, tune)
b0, b1, row = one_row("pencil tune row",
                      lambda: QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, QPoint(at(t + 2, 8).x(), y)), "Add")
e = S.parse_events(list(ev_diff(b0, b1)[0].elements())[0])[0][0]
assert e["level"] == S.tune_byte(tune), (e, tune)
grid.toggle_unfold(8)
print(f"ok  5. tune: same pad's row = the template's ({S.tune_label(tuned.level)}), other pad = 0, "
      f"tune row {tune:+d} = its own")

# ---------------------------------------------------------------- 6. press on a note = move, like Select
page._focus(T)
view()
n = next(n for n in notes(T) if 0 < n.pad < 40 and grid.grid_rect().contains(QPointF(mid(n)))
         and not notes(T, n.pad + 1))
k0 = len(events())


def move_down():
    p0 = mid(n)
    p1 = QPoint(p0.x(), p0.y() + grid.row_h)
    QTest.mousePress(grid, Qt.LeftButton, Qt.NoModifier, p0)
    QTest.mouseMove(grid, QPoint(p0.x(), p0.y() + 5))
    QTest.mouseMove(grid, p1)
    QTest.mouseRelease(grid, Qt.LeftButton, Qt.NoModifier, p1)


was = (n.tick, n.pad)
b0, b1, row = one_row("pencil move", move_down, "Move")
assert len(events()) == k0 and grid.tool == "pencil"
assert any((m.tick, m.pad) == (was[0], was[1] + 1) for m in notes(T)), "moved one pad down"
print(f"ok  6. Pencil press on a note = move (one row {row.label!r}, no note added)")

# ---------------------------------------------------------------- 7. right-click / right-drag = remove
view()
victim = next(n for n in notes(T) if grid.grid_rect().contains(QPointF(mid(n))))
vb = S.event_bytes(victim.tick, victim.track, live.note_event(victim.ev)["note"], victim.vel, victim.length,
                   victim.level)
b0, b1, row = one_row("pencil right-click",
                      lambda: QTest.mouseClick(grid, Qt.RightButton, Qt.NoModifier, mid(victim)), "Remove")
new, gone = ev_diff(b0, b1)
assert not new and sum(gone.values()) == 1, (new, gone)
assert list(gone.elements())[0][:8] == vb[:8], "the clicked note's event went"
# three or more notes in one row of track T, next to each other on screen
by_pad = {}
for m in notes(T):
    if grid.grid_rect().contains(QPointF(mid(m))):
        by_pad.setdefault(m.pad, []).append(m)
pad_r, row_notes = max(by_pad.items(), key=lambda kv: len(kv[1]))
row_notes = row_notes[:4]
assert len(row_notes) >= 3, "test needs 3 notes in one row"
want = {m.ev for m in notes(T, pad_r) if row_notes[0].tick <= m.tick <= row_notes[-1].tick}
p0, p1 = mid(row_notes[0]), mid(row_notes[-1])
hit = []


def right_drag():
    QTest.mousePress(grid, Qt.RightButton, Qt.NoModifier, p0)
    for k in range(1, 5):
        QTest.mouseMove(grid, QPoint(p0.x() + (p1.x() - p0.x()) * k // 4, p0.y()))
    hit.extend(grid.drag["hit"])
    grid.grab()                                      # (the red 'going' notes)
    QTest.mouseRelease(grid, Qt.RightButton, Qt.NoModifier, p1)


b0, b1, row = one_row("pencil right-drag", right_drag, f"Remove {len(want)} notes")
new, gone = ev_diff(b0, b1)
assert not new and sum(gone.values()) == len(want) >= 3, (len(want), gone)
print(f"ok  7. right-click = 1 note removed; right-drag over {len(want)} notes = ONE row {row.label!r}")

# ---------------------------------------------------------------- 8. refusals: nothing written, the reason said
view(pad=pad)
t = empty_spot(pad, 2 * 96, E)
spot = at(t + 1, pad)
target = next(n for n in notes(T) if grid.grid_rect().contains(QPointF(mid(n))))
click = lambda: QTest.mouseClick(grid, Qt.LeftButton, Qt.NoModifier, spot)
rclick = lambda: QTest.mouseClick(grid, Qt.RightButton, Qt.NoModifier, mid(target))


def under(flag, do):
    """do() with a Link flag set right before it (the LED poll may set it back while we wait)."""
    def run():
        setattr(L, flag, True)
        if flag == "playing":
            mpc.playing = True
        try:
            do()
        finally:
            setattr(L, flag, False)
            mpc.playing = False
    return run


page._set_live(False)
nothing_written("LIVE EDIT off (add)", click, "LIVE EDIT")
nothing_written("LIVE EDIT off (remove)", rclick, "LIVE EDIT")
page._set_live(True)
nothing_written("recording (add)", under("rec", click), "recording")
nothing_written("recording (remove)", under("rec", rclick), "recording")
nothing_written("playing (add)", under("playing", click), "stop the MPC first")
nothing_written("playing (remove)", under("playing", rclick), "stop the MPC first")
settle(0.3)
print("ok  8. LIVE EDIT off / recording / playing: refused with the reason, nothing written (add and remove)")

# ---------------------------------------------------------------- 9. stacked notes
quiet()


def brute(pat):
    seen = {}
    for m in pat.notes.values():
        seen.setdefault((m.pad, m.tick), set()).add(m.track)
    return {k: sorted(v) for k, v in seen.items() if len(v) > 1}


page._focus(None)
view()
assert grid.stacks(grid.pat.notes.values()) == brute(grid.pat)
base = next(n for n in notes() if n.track != T and grid.grid_rect().contains(QPointF(mid(n)))
            and (n.pad, n.tick) not in brute(grid.pat) and n.pad not in grid.tuned_pads())
assert grid.stack_text(base) == ""
page._focus(T)                                       # base is another track's note now: faded, a pencil click adds
view()
assert grid.note_at(QPointF(mid(base))) is None
b0, b1, row = one_row("pencil stack", lambda: QTest.mouseClick(grid, Qt.LeftButton, Qt.ShiftModifier,
                                                              at(base.tick, base.pad)), "Add")
mine_ = [m for m in notes(T, base.pad) if m.tick == base.tick]
assert len(mine_) == 1, "the new note sits on the same pad + tick"
top = mine_[0]
lo, hi = sorted((base.track, T))
text = f"2 notes stacked here: tracks {lo:02d}, {hi:02d}"
assert grid.stack_text(top) == text, grid.stack_text(top)
assert grid.stacks(grid.pat.notes.values()) == brute(grid.pat)
page._pick_note(top)
assert text in page.info.text(), page.info.text()
menus = []
grid._popup = lambda m, where: menus.append(m)      # (the note menu: look at it instead of opening it)
grid.note_menu([top], QPoint(0, 0))
assert text in menus[-1].actions()[0].defaultWidget().text(), "the note menu's LCD line says it too"
del grid._popup


def pixel(n):
    """Colour in the badge's corner (top right inside the note)."""
    r = grid.note_rect(n)
    img = grid.grab().toImage()
    return QColor(img.pixel(int(r.right() - 3), int(r.top() + 5)))


bright = lambda c: c.red() + c.green() + c.blue()
grid.ppt = 4.0                                       # (wide enough for the '×2' text)
grid.scroll_x = max(0, top.tick - 40)
grid._clamp()
settle(0.05)
assert bright(pixel(top)) < 120, pixel(top).name()       # the dark badge
plain = next(n for n in notes(T) if (n.pad, n.tick) not in brute(grid.pat) and n.pad < 12 and n.vel >= 60
             and not grid.pat.is_muted(n) and n.length * grid.ppt > 20)
grid.scroll_x = max(0, plain.tick - 40)
grid._clamp()
settle(0.05)
assert bright(pixel(plain)) > 200, ("a note that isn't stacked has no badge", pixel(plain).name())
# not stacked: same pad + tick on the SAME track, or same tick on another pad (a separate grid, made-up notes)
g2 = LiveGrid(Project(), L)
p2 = g2.pat
for nid, (pad_, tick_, tr_) in enumerate([(3, 96, 1), (3, 96, 1), (4, 96, 2), (5, 0, 1), (5, 0, 7), (5, 0, 7)]):
    p2.set_note(Note(pad_, tick_, 24, 100, nid=nid + 1, track=tr_, ev=nid))
assert g2.stacks(p2.notes.values()) == {(5, 0): [1, 7]}, g2.stacks(p2.notes.values())
assert g2.stack_text(p2.notes[1]) == "" and g2.stack_text(p2.notes[5]) == "2 notes stacked here: tracks 01, 07"
# a page without the pencil hook: the click still adds, through the double-click's add_requested
got = []
g2.add_requested.connect(lambda *a: got.append(a))
g2.resize(1200, 600)
g2.ppt, g2.focus_track = 1.0, 1
g2.set_tool("pencil")
g2._pen_release(QPointF(g2.x_of(50), g2.y_of(6) + g2.row_h / 2), False)
assert got == [(6, 48, 0)], got
print(f"ok  9. stacked: {text!r} (badge drawn, info line); same track / other pad: no badge")

key(Qt.Key_E)
quiet()
in_sync("end")
win.close()
settle(0.2)
print("ALL OK" + ("" if HOOKED else "  (page hooks: stand-ins from A.md)"))
