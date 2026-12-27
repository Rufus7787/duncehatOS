"""
test_history.py - the history as a real undo: live entries (changes the app made on the MPC) are undone / redone
ASYNC by a runner (SeqTrackPage.undo_run, here a fake), next to the parked DAW's sync edits. Offscreen.

    python test_history.py

Checks: 1. History with a fake async runner (finishes from a QTimer, like a MIDI round trip): undo / redo flip
           `applied` only when done says ok, busy refuses a second undo, a new push drops the redo branch, jump back 3
           and forward 2 (runner calls in the right order), a failure that changed nothing keeps the state, one that
           changed something = broken (⚠): a barrier for undo / redo / jump, done() called inside the runner, a
           runner that refuses, sync "edit" and async "live" entries mixed in one jump
        2. HistoryPanel: strike-out + grey when undone, '◀ now' on the last applied change, ⚠ + tooltip when broken,
           a click = history.jump, Undo / Redo buttons follow can_undo / can_redo / busy
        3. the main window (demo): Ctrl+Z / Ctrl+Y reach the history from the SEQ + TRACK grid and from MPC MODE (no
           pad played on Z there), NOT while a QLineEdit / QSpinBox has focus (it keeps its own undo);
           seqpage.journaled -> a live row in HISTORY whose undo goes to seqpage.undo_run; the real undo_run with a
           fake undo.LiveUndo: grid busy while it runs, refreshed after, refusals said on the status line
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QTimer, QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)

from model import History, LiveAction, Action, UNDOABLE    # noqa: E402
from history_panel import HistoryPanel                     # noqa: E402


def wait(cond, what, secs=10.0):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.003)
    raise AssertionError("timeout: " + what)


def settle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.003)


class FakeRunner:
    """Stands in for SeqTrackPage.undo_run. calls = [(label, direction)]. plan = what the next calls answer:
    "ok", "fail" (nothing changed), "half" (failed after a write), "refuse" (returns False), "sync" (done inside)."""

    def __init__(self):
        self.calls, self.plan, self.delay = [], [], 15

    def __call__(self, entry, direction, done):
        how = self.plan.pop(0) if self.plan else "ok"
        self.calls.append((entry["label"], direction))
        if how == "refuse":
            done(False, "select Sequence 01 on the MPC first", False)
            return False
        if how == "sync":
            done(True, "", True)
            return True
        res = {"ok": (True, "", True), "fail": (False, "note not found", False),
               "half": (False, "note 2 of 3 not found", True)}[how]
        QTimer.singleShot(self.delay, lambda: done(*res))
        return True


def entry(label):
    return {"label": label, "seq": {"num": 1, "name": "Sequence01"}, "recs": [{"k": "mute", "t": 1,
            "before": False, "after": True}], "partial": False}


class Counter(Action):
    """A sync app edit (like the DAW's NotesEdit): do / undo change a number."""

    def __init__(self, label, box, amount):
        super().__init__(label)
        self.box, self.amount = box, amount

    def do(self):
        self.box[0] += self.amount

    def undo(self):
        self.box[0] -= self.amount


def applied(h):
    return [e.applied for e in h.entries if e.kind in UNDOABLE]


def fresh(n=5):
    h, r = History(), FakeRunner()
    msgs = []
    h.message.connect(msgs.append)
    for i in range(n):
        h.log(f"pad {i}")                          # MPC log lines in between: jump must skip them
        h.push(LiveAction(entry(f"live {i}"), r), already_done=True)
    return h, r, msgs


# ---------------------------------------------------------------- 1. History
h, r, msgs = fresh(3)
assert h.entries[1].kind == "live" and h.can_undo() and not h.can_redo()
lbl = h.undo()
assert lbl == "live 2" and h.busy and applied(h) == [True, True, True], (lbl, h.busy, applied(h))
assert msgs[-1].startswith("Undo: live 2") and "on the MPC" in msgs[-1], msgs
assert h.undo() is None and msgs[-1].startswith("Busy with the last undo"), msgs[-1]
assert h.redo() is None and h.jump(1) is None and r.calls == [("live 2", "undo")]
wait(lambda: not h.busy, "undo done")
assert applied(h) == [True, True, False] and msgs[-1] == "Undo: live 2", (applied(h), msgs[-1])
assert h.can_redo()
h.redo()
wait(lambda: not h.busy, "redo done")
assert applied(h) == [True, True, True] and r.calls[-1] == ("live 2", "redo") and msgs[-1] == "Redo: live 2"
print("ok  1a. undo / redo start the runner, flip only when done, busy refuses undo / redo / jump meanwhile")

h.undo()
wait(lambda: not h.busy, "undo")
h.undo()
wait(lambda: not h.busy, "undo 2")
assert applied(h) == [True, False, False]
h.push(LiveAction(entry("new"), r), already_done=True)
assert [e.label for e in h.entries if e.kind == "live"] == ["live 0", "new"] and not h.can_redo()
assert [e.label for e in h.entries if e.kind == "mpc"] == ["pad 0", "pad 1", "pad 2"]   # log lines stay
h, r, msgs = fresh(2)
h.undo()
wait(lambda: not h.busy, "undo for 1b")
h.undo()                                           # live 0 is being undone on the MPC when a new change comes in
h.push(LiveAction(entry("during undo"), r), already_done=True)
wait(lambda: not h.busy, "undo while a push came")
assert [e.label for e in h.entries if e.kind == "live"] == ["during undo"], [e.label for e in h.entries]
h, r, msgs = fresh(2)
h.undo()
wait(lambda: not h.busy, "undo for 1b redo")
h.redo()                                           # live 1 being redone: it stays, lands before the new one
h.push(LiveAction(entry("during redo"), r), already_done=True)
assert [e.label for e in h.entries if e.kind == "live"] == ["live 0", "live 1", "during redo"]
wait(lambda: not h.busy, "redo while a push came")
assert applied(h) == [True, True, True]
print("ok  1b. a new push drops the undone (redo) live entries, the log lines stay; also while an undo / redo runs")

h, r, msgs = fresh(5)
idx = [i for i, e in enumerate(h.entries) if e.kind == "live"]
h.jump(idx[1])                                     # back 3: undo 4, 3, 2
assert h.busy
wait(lambda: not h.busy, "jump back")
assert r.calls == [("live 4", "undo"), ("live 3", "undo"), ("live 2", "undo")], r.calls
assert applied(h) == [True, True, False, False, False] and msgs[-1] == "Jumped to: live 1", msgs[-1]
assert any("(2 of 3)" in m for m in msgs), msgs
r.calls = []
h.jump(idx[3])                                     # forward 2: redo 2, 3
wait(lambda: not h.busy, "jump forward")
assert r.calls == [("live 2", "redo"), ("live 3", "redo")] and applied(h) == [True] * 4 + [False], (r.calls, applied(h))
r.calls = []
h.jump(idx[3] - 1)                                 # a log line: = the last change at or before it (live 2)
wait(lambda: not h.busy, "jump to a log line")
assert r.calls == [("live 3", "undo")], r.calls
print("ok  1c. jump back 3 / forward 2: one runner call at a time, in order; a log row = the change before it")

h, r, msgs = fresh(3)
r.plan = ["fail"]
assert h.undo() == "live 2"
wait(lambda: not h.busy, "failed undo")
e2 = h.entries[-1]
assert e2.applied and not e2.broken and h.can_undo() and "failed" in msgs[-1] and "nothing changed" in msgs[-1]
r.plan = ["ok", "fail"]
h.jump(1)                                          # undo 2 ok, undo 1 fails: stops there, 0 untouched
wait(lambda: not h.busy, "jump with a failure")
assert r.calls[-2:] == [("live 2", "undo"), ("live 1", "undo")] and applied(h) == [True, True, False], applied(h)
print("ok  1d. a failure that changed nothing keeps the state (entry stays applied, not broken); a jump stops there")

h, r, msgs = fresh(3)
r.plan = ["ok", "half"]
h.jump(h.entries.index(next(e for e in h.entries if e.label == "live 0")))
wait(lambda: not h.busy, "half undo")
e1 = next(e for e in h.entries if e.label == "live 1")
assert e1.broken and e1.applied and "⚠" in msgs[-1] and applied(h) == [True, True, False], (msgs[-1], applied(h))
n = len(r.calls)
assert h.undo() is None and "⚠" in msgs[-1] and not h.can_undo() and len(r.calls) == n
h.jump(h.entries.index(next(e for e in h.entries if e.label == "live 0")))
assert len(r.calls) == n and "⚠" in msgs[-1] and not h.busy
assert h.can_redo() and h.redo() == "live 2"       # forward from the broken one is fine (doesn't cross it)
wait(lambda: not h.busy, "redo after broken")
assert h.to_json()[3]["broken"] is True and "broken" not in h.to_json()[1]
print("ok  1e. failed after a write = broken (⚠): undo / jump refuse to pass it, nothing called; redo after it works")

h, r, msgs = fresh(3)
r.plan = ["sync", "sync"]
assert h.undo() == "live 2" and not h.busy and applied(h) == [True, True, False]
r.plan = ["sync", "sync"]
h.jump(1)                                          # the whole chain inside the calls (no QTimer at all)
assert not h.busy and applied(h) == [True, False, False] and msgs[-1] == "Jumped to: live 0", (applied(h), msgs[-1])
r.plan = ["refuse"]
calls = len(r.calls)
assert h.undo() is None and not h.busy and applied(h) == [True, False, False] and len(r.calls) == calls + 1
assert "not done" in msgs[-1] and "Sequence 01" in msgs[-1], msgs[-1]
print("ok  1f. done() inside the runner (sync) works for undo and a whole jump; a refusal changes nothing, says why")

h, r, msgs = History(), FakeRunner(), []
h.message.connect(msgs.append)
box = [0]
h.push(Counter("+1", box, 1))
h.push(LiveAction(entry("live A"), r), already_done=True)
h.push(Counter("+10", box, 10))
h.push(LiveAction(entry("live B"), r), already_done=True)
h.push(Counter("+100", box, 100))
assert box[0] == 111
assert h.undo() == "+100" and box[0] == 11 and not h.busy and msgs[-1] == "Undo: +100"
h.jump(0)                                          # live B (async), +10 (sync), live A (async)
assert h.busy and box[0] == 11
wait(lambda: not h.busy, "mixed jump back")
assert box[0] == 1 and r.calls == [("live B", "undo"), ("live A", "undo")] and applied(h) == [True] + [False] * 4
h.jump(4)
wait(lambda: not h.busy, "mixed jump forward")
assert box[0] == 111 and r.calls[2:] == [("live A", "redo"), ("live B", "redo")] and applied(h) == [True] * 5
h.clear_log()
assert len(h.entries) == 5
print("ok  1g. sync edits + live entries in one jump: each in order, the sync ones wait for the live one before")

# ---------------------------------------------------------------- 2. HistoryPanel
h, r, msgs = fresh(3)
panel = HistoryPanel(h)
r.plan = ["ok", "half"]


def rows():
    return [panel.list.item(i) for i in range(panel.list.count())]


def row(label):
    return next(it for it in rows() if f" {label}" in it.text())


assert "◀ now" in row("live 2").text() and not row("live 2").font().strikeOut()
assert "on the MPC" in row("live 1").toolTip() and "✎" in row("live 1").text()
assert panel.undo_b.isEnabled() and not panel.redo_b.isEnabled()
it = row("live 1")
panel.list.itemClicked.emit(it)                    # = a click: jump to right after live 1
assert h.busy and not panel.undo_b.isEnabled() and not panel.redo_b.isEnabled()
wait(lambda: not h.busy, "panel jump")
assert row("live 2").font().strikeOut() and "◀ now" in row("live 1").text() and panel.redo_b.isEnabled()
assert row("live 2").foreground().color().name() == "#5b5a56"
panel.undo_b.click()                               # undo live 1 goes half way
wait(lambda: not h.busy, "half undo from the button")
b = row("live 1")
assert b.text().split("✎  ")[1].startswith("⚠ ") and "half" in b.toolTip() and not panel.undo_b.isEnabled(), b.text()
assert "◀ now" in b.text()                         # (still applied: the MPC holds part of it)
print("ok  2. panel: ◀ now / strike-out + grey / ⚠ + tooltip, click = jump, buttons off while busy and at a ⚠")

# ---------------------------------------------------------------- 3. the main window
import link as LK                                  # noqa: E402
from duncehat import MainWindow                    # noqa: E402
from theme import STYLESHEET                       # noqa: E402

app.setStyleSheet(STYLESHEET)
win = MainWindow(demo=True)
win.show()
win.activateWindow()
win.set_mode(1)
page, hist = win.seqpage, win.project.history
wait(lambda: win.link.connected and page.live.seq is not None, "sequence read")
settle(0.3)

runs = []


def stub(entry, direction, done):
    runs.append((entry["label"], direction))
    QTimer.singleShot(10, lambda: done(True, "", True))
    return True


page.undo_run = stub                               # the main window's lambda looks it up at each push
page.journaled.emit(entry("Velocity 100 → 80 (1 note)"))
e = hist.entries[-1]
assert e.kind == "live" and e.applied and e.label == "Velocity 100 → 80 (1 note)", (e.kind, e.label)
win.set_mode(3)
assert any("Velocity 100 → 80" in win.history.list.item(i).text() and "◀ now" in win.history.list.item(i).text()
           for i in range(win.history.list.count()))
win.set_mode(1)
page.grid.setFocus()
settle(0.05)
assert QApplication.focusWidget() is page.grid, QApplication.focusWidget()
QTest.keyClick(page.grid, Qt.Key_Z, Qt.ControlModifier)
wait(lambda: runs and not hist.busy, "Ctrl+Z from the grid")
assert runs == [("Velocity 100 → 80 (1 note)", "undo")] and not e.applied
assert win.info.text() == "Undo: Velocity 100 → 80 (1 note)", win.info.text()
QTest.keyClick(page.grid, Qt.Key_Y, Qt.ControlModifier)
wait(lambda: len(runs) == 2 and not hist.busy, "Ctrl+Y from the grid")
QTest.keyClick(page.grid, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)    # = redo too: nothing left to redo
settle(0.05)
assert runs[1] == ("Velocity 100 → 80 (1 note)", "redo") and e.applied and len(runs) == 2
assert win.info.text() == "Nothing to redo", win.info.text()
print("ok  3a. Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z from the SEQ + TRACK grid reach the history; journaled -> a live row")

from PySide6.QtGui import QShortcut, QKeySequence    # noqa: E402
fired = []
undo_keys = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() in ("Ctrl+Z", "Ctrl+Y", "Ctrl+Shift+Z")]
assert len(undo_keys) == 3, [sc.key().toString() for sc in win.findChildren(QShortcut)]
for sc in undo_keys:
    sc.activated.connect(lambda k=sc.key().toString(): fired.append(k))
sb = page.tempo_box
sb.setFocus()
settle(0.05)
le = sb.findChild(QLineEdit)
before = le.text()
QTest.keyClick(sb, Qt.Key_A, Qt.ControlModifier)
QTest.keyClicks(sb, "1")
assert le.text() != before
QTest.keyClick(sb, Qt.Key_Z, Qt.ControlModifier)
settle(0.05)
assert len(runs) == 2 and le.text() == before, (runs, le.text(), before)
assert fired == [], fired                          # the spin box took Ctrl+Z itself (ShortcutOverride)
edit = QLineEdit(page)
edit.show()
edit.setFocus()
settle(0.05)
QTest.keyClicks(edit, "Beat")
QTest.keyClick(edit, Qt.Key_Z, Qt.ControlModifier)
assert fired == [] and edit.text() == "", (fired, edit.text())
QTest.keyClick(edit, Qt.Key_Y, Qt.ControlModifier)
QTest.keyClick(edit, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
settle(0.05)
assert len(runs) == 2 and edit.text() == "Beat" and fired == [], (runs, edit.text(), fired)
edit.deleteLater()
page.grid.setFocus()
QTest.keyClick(page.grid, Qt.Key_Z, Qt.ControlModifier)        # (the counter itself works)
wait(lambda: len(runs) == 3 and not hist.busy, "Ctrl+Z from the grid again")
assert fired == ["Ctrl+Z"], fired
fired.clear()
print("ok  3b. a focused QSpinBox / QLineEdit keeps its own Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z (ShortcutOverride: the "
      "window's shortcuts never fire), history untouched")

win.set_mode(0)
pads = []
real_down, real_up = win.panel._pad_down, win.panel._pad_up
win.panel._pad_down = lambda i, v: pads.append(("down", i))
win.panel._pad_up = lambda i: pads.append(("up", i))
win.panel.setFocus()
settle(0.05)
QTest.keyClick(win.panel, Qt.Key_Y, Qt.ControlModifier)
wait(lambda: len(runs) == 4 and not hist.busy, "Ctrl+Y in MPC MODE")
QTest.keyClick(win.panel, Qt.Key_Z, Qt.ControlModifier)
wait(lambda: len(runs) == 5 and not hist.busy, "Ctrl+Z in MPC MODE")
assert runs[3][1] == "redo" and runs[4][1] == "undo" and pads == [], (runs, pads)
QTest.keyClick(win.panel, Qt.Key_Z)                # plain Z is still pad A01
assert pads == [("down", 0), ("up", 0)], pads
win.panel._pad_down, win.panel._pad_up = real_down, real_up
print("ok  3c. MPC MODE: Ctrl+Y / Ctrl+Z = redo / undo, no pad down / up sent; plain Z still plays pad 1")

# ---- 3d. the real SeqTrackPage.undo_run, with a fake undo.LiveUndo (Part B's engine is tested on its own)
import types                                       # noqa: E402


class FakeUndo:
    made, answer = [], None

    def __init__(self, live, maps=None):
        FakeUndo.made.append(live)

    def busy(self):
        return False

    def why_not(self, entry, direction):
        return FakeUndo.answer

    def run(self, entry, direction, done):
        QTimer.singleShot(10, lambda: done(True, "", True))
        return True


sys.modules["undo"] = types.SimpleNamespace(LiveUndo=FakeUndo)
del page.undo_run                                  # the class's own undo_run again
page._undo = None
refreshed = []
real_refresh = page._refresh
page._refresh = lambda keep=(): (refreshed.append(set(keep)), real_refresh(keep))
win.set_mode(1)
page.journaled.emit(entry("Delete 1 note"))
assert hist.undo() == "Delete 1 note" and page.grid.busy and hist.busy
wait(lambda: not hist.busy, "undo_run with the fake engine")
assert not page.grid.busy and refreshed and FakeUndo.made == [page.live] and win.info.text() == "Undo: Delete 1 note"
FakeUndo.answer = "Undo needs Sequence 05 'Beat05' on the MPC (it shows 01 now): select it first"
assert hist.redo() is None and not hist.busy and not page.grid.busy
assert "not done" in win.info.text() and "Sequence 05" in win.info.text(), win.info.text()
FakeUndo.answer = None
page.grid.busy = True
assert hist.redo() is None and "still writing" in win.info.text(), win.info.text()
page.grid.busy = False
assert hist.redo() == "Delete 1 note"
wait(lambda: not hist.busy, "redo")
assert hist.entries[-1].applied and len(FakeUndo.made) == 1
print("ok  3d. SeqTrackPage.undo_run: one LiveUndo, grid busy while it runs, _refresh after, refusals (why_not, "
      "grid busy) reach the status line, nothing flips")

assert "No Ctrl+Z" not in win.help_text() and "Ctrl+Z undoes" in win.help_text()
win.close()
print("ALL OK")
