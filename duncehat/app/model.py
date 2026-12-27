"""
model.py - the shared state and the history.

Design rule (decided 2026-12-04): every change goes through here as an action object with do/undo.
Undo, the history panel and (later) sync all come from that one list.

History entries are of three kinds:
  edit  - a change in the app (grid notes, tempo...): undoable, click it in the history to jump back/forward
  live  - a change the app made in the MPC's memory (SEQ + TRACK, LIVE EDIT): undoable too, but ASYNC: the undo
          writes the old bytes back over MIDI, which takes round trips (LiveAction; the MPC's own undo isn't used)
  mpc   - something sent to / done on the MPC (button, pad, wheel): logged only
"""
import copy
import itertools
import json
import time

from PySide6.QtCore import QObject, Signal

PPQ = 96                      # ticks per quarter note, like the MPC sequencer
_ids = itertools.count(1)


class Note:
    """track = the MPC track it came from (0 = made in the app); level = the MPC's 12 LEVELS byte (0 = none).
    moved() makes a NEW note, so it gets no `ev`: it isn't that event on the MPC (yet)."""
    __slots__ = ("id", "pad", "tick", "length", "vel", "track", "level", "ev")

    def __init__(self, pad, tick, length, vel=100, nid=None, track=0, level=0, ev=None):
        self.id = nid or next(_ids)
        self.pad, self.tick, self.length, self.vel = int(pad), int(tick), max(1, int(length)), int(vel)
        self.track, self.level = int(track), int(level)
        self.ev = ev                  # SEQ + TRACK: event number in the MPC's sequence (None = not from the MPC)

    def copy(self):
        return Note(self.pad, self.tick, self.length, self.vel, self.id, self.track, self.level, self.ev)

    def moved(self, pad=None, tick=None, length=None, vel=None):
        """A NEW note (new id) like this one, with some fields changed: copies keep their MPC track and level."""
        return Note(self.pad if pad is None else pad, self.tick if tick is None else tick,
                    self.length if length is None else length, self.vel if vel is None else vel,
                    track=self.track, level=self.level)

    def to_json(self):
        j = [self.pad, self.tick, self.length, self.vel]
        return j + [self.track, self.level] if (self.track or self.level) else j

    @property
    def end(self):
        return self.tick + self.length


class Pattern(QObject):
    """One grid: notes on the 48 pads (A01..D12), a length in bars, a tempo."""
    changed = Signal()

    def __init__(self, name="Pattern 1", bars=2, tempo=92.0, beats=4):
        super().__init__()
        self.name, self.bars, self.tempo, self.beats = name, bars, tempo, beats
        self.notes = {}
        self.tracks = {}          # MPC track number -> {"name", "program", "muted"} (patterns read from the MPC)

    @property
    def length(self):
        return self.bars * self.beats * PPQ

    def set_note(self, n):
        self.notes[n.id] = n

    def remove(self, nid):
        self.notes.pop(nid, None)

    def sorted(self):
        return sorted(self.notes.values(), key=lambda n: (n.tick, n.pad))

    def is_muted(self, n):
        t = self.tracks.get(n.track)
        return bool(t and t["muted"])

    def to_json(self):
        d = {"name": self.name, "bars": self.bars, "tempo": self.tempo, "beats": self.beats,
             "notes": [n.to_json() for n in self.sorted()]}
        if self.tracks:
            d["tracks"] = {str(k): v for k, v in self.tracks.items()}
        return d

    def load_json(self, d):
        self.name, self.bars, self.tempo, self.beats = d["name"], d["bars"], d["tempo"], d.get("beats", 4)
        self.notes = {}
        for j in d["notes"]:                  # [pad, tick, length, vel] or [..., track, level]
            self.set_note(Note(*j[:4], track=j[4] if len(j) > 4 else 0, level=j[5] if len(j) > 5 else 0))
        self.tracks = {int(k): v for k, v in d.get("tracks", {}).items()}
        self.changed.emit()


# ------------------------------------------------------------------ actions
class Action:
    kind = "edit"

    def __init__(self, label):
        self.label = label

    def do(self):
        pass

    def undo(self):
        pass


class NotesEdit(Action):
    """Generic note change. before = notes as they were (removed or changed), after = as they become.
    Add: before=[], Delete: after=[], Move/resize/velocity: same ids in both."""

    def __init__(self, label, pattern, before, after):
        super().__init__(label)
        self.p = pattern
        self.before = [n.copy() for n in before]
        self.after = [n.copy() for n in after]

    def do(self):
        for n in self.before:
            self.p.remove(n.id)
        for n in self.after:
            self.p.set_note(n.copy())
        self.p.changed.emit()

    def undo(self):
        for n in self.after:
            self.p.remove(n.id)
        for n in self.before:
            self.p.set_note(n.copy())
        self.p.changed.emit()


class SetAttr(Action):
    def __init__(self, label, obj, attr, old, new, signal=None):
        super().__init__(label)
        self.obj, self.attr, self.old, self.new, self.signal = obj, attr, old, new, signal

    def do(self):
        setattr(self.obj, self.attr, self.new)
        if self.signal:
            self.signal.emit()

    def undo(self):
        setattr(self.obj, self.attr, self.old)
        if self.signal:
            self.signal.emit()


class LiveAction(Action):
    """A change the app made in the MPC's memory (SEQ + TRACK, LIVE EDIT). entry = LiveSeq's journal entry (label,
    sequence, before / after bytes: CONTRACT.md), runner = SeqTrackPage.undo_run, which puts the bytes back (undo) or
    writes them again (redo) over MIDI. That takes MIDI round trips, so this action has no do() / undo(): History
    calls start() and waits for done(ok, text, changed)."""
    kind = "live"

    def __init__(self, entry, runner):
        super().__init__(entry["label"])
        self.entry, self.runner = entry, runner

    def start(self, direction, done):
        """direction "undo" / "redo". True = started: done is called exactly once (maybe right away, inside this
        call). False = refused, nothing changed (the runner may call done(False, reason, False) first to say why)."""
        return bool(self.runner(self.entry, direction, done))


UNDOABLE = ("edit", "live")       # entry kinds that undo / redo / jump work on


class Entry:
    __slots__ = ("label", "kind", "time", "action", "applied", "who", "broken", "accepted")

    def __init__(self, label, kind, action=None, who="me", t=None):
        self.label, self.kind, self.action, self.who = label, kind, action, who
        self.time = t or time.time()
        self.applied = True
        self.broken = False       # a live undo / redo failed half way: the MPC holds a mix, undo can't pass it
        self.accepted = False     # a broken one the user accepted as it is (History.accept): only a log row now

    @property
    def undoable(self):
        return self.kind in UNDOABLE and not self.accepted


class History(QObject):
    """The log + the undo list. Sync "edit" entries are undone / redone right away. "live" entries (LiveAction) run on
    the MPC: undo() / redo() / jump() START them, `busy` is True until the runner says done, an entry only flips
    (applied) when that went OK. One that failed after writing something is `broken` (⚠): a barrier, undo / redo stop
    there (the MPC holds half of it; the user fixes that on the MPC)."""
    changed = Signal()
    message = Signal(str)         # "Undo: …", "Redo: …", why not, what failed (for the status line)

    def __init__(self, limit=5000):
        super().__init__()
        self.entries = []
        self.limit = limit
        self.who = "me"
        self.busy = False         # a live step is running on the MPC
        self._plan = []           # steps still to do: [(Entry, "undo" / "redo"), ...] (jump = several)
        self._goal = None         # what the plan is for: ("undo" / "redo" / "jump", label, number of steps)
        self._token = None        # the running live step (its done() is ignored when it comes twice)
        self._sync = None         # done() called while the runner was still starting (result kept here)
        self._starting = None     # the token of the step whose start() is running
        self._running = None      # the entry of the live step on the MPC now
        self._first = None        # did the first step of the plan happen / start?
        self._pushed = False      # something was pushed while a step ran

    # ---- undoable edits
    def push(self, action, already_done=False):
        """Run an action (unless it already happened, e.g. a drag or a write on the MPC) and put it on the history."""
        # a new edit after some undos drops the undone (redo) edits, like every editor
        self._drop_redo()
        if self.busy:             # (a change while an undo runs: the rest of a jump is off, see _finish)
            self._pushed = True
            self._plan = []
        if not already_done:
            action.do()
        self.entries.append(Entry(action.label, action.kind, action, self.who))
        self._trim()
        self.changed.emit()

    def _drop_redo(self):
        # (a redo that is running on the MPC stays until it is done: _result drops it then if it didn't happen)
        out = []
        for e in self.entries:
            if not e.undoable or e.applied or e is self._running:
                out.append(e)
            elif e.broken:                         # half of it IS on the MPC: leave a trace in the log
                out.append(Entry(f"⚠ {e.label}: half redone, dropped", "info", None, e.who, e.time))
        self.entries = out

    def accept(self, index):
        """A ⚠ entry (a live undo / redo that stopped half way): take the MPC as it is now. The entry is no longer
        undoable (it stays as a greyed log row, "accepted half done"), so undo / redo / jump can reach the older
        entries again. True = done."""
        e = self.entries[index] if 0 <= index < len(self.entries) else None
        if e is None or not e.broken:
            return False
        if self.busy:
            self.message.emit("Busy with the last undo… (wait until the MPC has it)")
            return False
        e.broken, e.accepted = False, True
        self.message.emit(f"'{e.label}' accepted as it is on the MPC now: undo goes past it")
        self.changed.emit()
        return True

    def log(self, label, kind="mpc"):
        """Informational entry (MPC button, pad, connection...). Repeats of the same thing within 1.5 s are merged."""
        if self.entries:
            last = self.entries[-1]
            if last.kind == kind and last.label.split(" ×")[0] == label and time.time() - last.time < 1.5:
                n = int(last.label.split(" ×")[1]) + 1 if " ×" in last.label else 2
                last.label = f"{label} ×{n}"
                last.time = time.time()
                self.changed.emit()
                return
        self.entries.append(Entry(label, kind, None, self.who))
        self._trim()
        self.changed.emit()

    def _trim(self):
        if len(self.entries) > self.limit:
            self.entries = self.entries[-self.limit:]

    def _next_undo(self):
        return next((e for e in reversed(self.entries) if e.undoable and e.applied), None)

    def _next_redo(self):
        return next((e for e in self.entries if e.undoable and not e.applied), None)

    def can_undo(self):
        e = self._next_undo()
        return e is not None and not e.broken

    def can_redo(self):
        e = self._next_redo()
        return e is not None and not e.broken

    def last_applied(self):
        """Index of the last applied undoable entry (the '◀ now' row), -1 = none."""
        return max((i for i, e in enumerate(self.entries) if e.undoable and e.applied), default=-1)

    def undo(self):
        """Undo the last applied edit. Returns its label (done, or started on the MPC) or None (nothing / refused:
        `message` says why)."""
        e = self._next_undo()
        if self._refuse(e, "undo"):
            return None
        return e.label if self._start([(e, "undo")], ("undo", e.label, 1)) else None

    def redo(self):
        e = self._next_redo()
        if self._refuse(e, "redo"):
            return None
        return e.label if self._start([(e, "redo")], ("redo", e.label, 1)) else None

    def _refuse(self, e, direction):
        if self.busy:
            self.message.emit("Busy with the last undo… (wait until the MPC has it)")
            return True
        if e is None:
            self.message.emit(f"Nothing to {direction}")
            return True
        if e.broken:
            self.message.emit(self._barrier(e))
            return True
        return False

    @staticmethod
    def _barrier(e):
        return (f"⚠ '{e.label}' is only half {'undone' if e.applied else 'redone'} on the MPC: undo / redo can't go "
                "past it (check what it changed on the MPC)")

    def jump(self, index):
        """Make entry 'index' the last applied edit: undo everything after it, redo everything up to it.
        Live steps go one by one (each waits for the MPC), the first failure stops the rest."""
        if not (0 <= index < len(self.entries)):
            return
        if self.busy:
            self.message.emit("Busy with the last undo… (wait until the MPC has it)")
            return
        target = self.entries[index]
        if not target.undoable:
            # jump to the edit state at that moment in time: the last edit at or before it
            edits = [i for i in range(index + 1) if self.entries[i].undoable]
            index = edits[-1] if edits else -1
        plan = [(e, "undo") for e in reversed(self.entries[index + 1:]) if e.undoable and e.applied]
        plan += [(e, "redo") for e in self.entries[:index + 1] if e.undoable and not e.applied]
        if not plan:
            self.message.emit(f"Already there: {self.entries[index].label}" if index >= 0
                              else "Already there: no changes before this row")
            return
        note = None
        for k, (e, d) in enumerate(plan):          # a broken entry on the way: go as far as it, not past it
            if e.broken:
                note, plan = self._barrier(e), plan[:k]
                break
        if not plan:
            self.message.emit(note)
            return
        label = self.entries[index].label if index >= 0 else "the start"
        self._start(plan, ("jump", label, len(plan), note))

    # ---- running the steps (sync edits right away, live ones wait for their runner)
    def _start(self, plan, goal):
        """Run the steps. True = the first one was done or started."""
        self._plan, self._goal, self._pushed, self._first = list(plan), goal, False, None
        self._run()
        return bool(self._first)

    def _run(self):
        while self._plan:
            e, d = self._plan.pop(0)
            if e not in self.entries or e.applied != (d == "undo") or e.broken:
                self._plan = []                    # the list changed under the plan: stop here
                break
            if e.kind == "edit":                   # app edit: right now
                e.action.undo() if d == "undo" else e.action.do()
                e.applied = d == "redo"
                self._step_said(e, d)
                continue
            self._token = token = object()         # live: start it on the MPC
            self._sync, self._starting, self._running = None, token, e
            self.busy = True
            self._say_start(e, d)
            self.changed.emit()                    # (the panel greys its buttons while it runs)
            try:
                started = e.action.start(d, lambda ok, text="", changed=False, t=token, e=e, d=d:
                                         self._done(t, e, d, ok, text, changed))
            except Exception as ex:                # a bug in the runner must not leave the history busy for ever
                started, self._sync = False, (False, f"error: {ex}", False)
            self._starting = None
            res, self._sync = self._sync, None
            if not started:                        # refused: nothing changed
                self._token, self._running, self.busy = None, None, False
                self._first = False if self._first is None else self._first
                self._plan = []
                if res is not None and (res[0] or res[2]):
                    self._result(e, d, *res)       # (it said done after all: believe what it did)
                else:
                    what = "Undo" if d == "undo" else "Redo"
                    self.message.emit(f"{what} of '{e.label}' not done: {res[1] if res and res[1] else 'not possible now'}")
                break
            if self._first is None:
                self._first = True
            if res is not None:                    # done() came already, inside start()
                if not self._result(e, d, *res):
                    break
                continue
            return                                 # wait for done()
        self._end()

    def _done(self, token, e, d, ok, text, changed):
        if token is not self._token:
            return                                 # done() twice, or for a step that was given up
        if self._starting is token:                # still inside start(): _run picks it up
            self._sync = (bool(ok), text, bool(changed))
            return
        if self._result(e, d, bool(ok), text, bool(changed)):
            self._run()
        else:
            self._end()

    def _result(self, e, d, ok, text, changed):
        """A live step finished. True = go on with the plan."""
        self._token, self._running = None, None
        self.busy = False
        if ok:
            e.applied = d == "redo"
            if self._pushed:                       # a new edit came in meanwhile: an undone step is now a dropped redo
                self._drop_redo()
            self._step_said(e, d)
            self.changed.emit()
            return True
        if changed:
            e.broken = True
        if self._pushed:
            self._drop_redo()
        self._plan = []
        what = "Undo" if d == "undo" else "Redo"
        tail = " · ⚠ half done on the MPC, undo stops there" if changed else " · nothing changed"
        said = (text or "").lower()
        if "nothing changed" in said or "part of it is done" in said or "check the mpc" in said:   # (runner said it)
            tail = " · ⚠ undo stops there" if changed else ""
        self.message.emit(f"{what} of '{e.label}' failed: {text or 'no reason given'}{tail}")
        self.changed.emit()
        return False

    def _step_said(self, e, d):
        if self._first is None:
            self._first = True
        kind, label, n, note = (self._goal + (None,))[:4]
        if kind != "jump":
            self.message.emit(f"{'Undo' if d == 'undo' else 'Redo'}: {e.label}")
        elif self._pushed:                         # a new change came in: the rest of the jump was called off
            self.message.emit(f"{'Undo' if d == 'undo' else 'Redo'}: {e.label} · the jump stopped there (a new "
                              "change came in)")
        elif not self._plan:                       # the last step of a jump
            self.message.emit(note or f"Jumped to: {label}")

    def _say_start(self, e, d):
        n = self._goal[2]
        step = f" ({n - len(self._plan)} of {n})" if n > 1 else ""
        self.message.emit(f"{'Undo' if d == 'undo' else 'Redo'}: {e.label} · on the MPC{step}…")

    def _end(self):
        self._plan, self._token, self._running = [], None, None
        self.busy = False
        self.changed.emit()

    def clear_log(self):
        self.entries = [e for e in self.entries if e.kind in UNDOABLE]      # (accepted ⚠ rows stay too)
        self.changed.emit()

    def to_json(self):
        return [dict({"label": e.label, "kind": e.kind, "time": e.time, "who": e.who, "applied": e.applied},
                     **({"broken": True} if e.broken else {}), **({"accepted": True} if e.accepted else {}))
                for e in self.entries]


class Project(QObject):
    """What gets saved: the patterns + the history (as a readable log; the undo steps live only in this session)."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.patterns = [Pattern()]
        self.current = 0
        self.history = History()
        self.path = None
        self.old_log = []          # history of earlier sessions (loaded from the file, read-only)

    @property
    def pattern(self):
        return self.patterns[self.current]

    def save(self, path):
        data = {"app": "duncehatOS", "version": 1, "saved": time.time(),
                "patterns": [p.to_json() for p in self.patterns], "current": self.current,
                "history": self.old_log + self.history.to_json()}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        self.path = path

    def load(self, path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.patterns = []
        for d in data["patterns"]:
            p = Pattern()
            p.load_json(d)
            self.patterns.append(p)
        self.current = min(data.get("current", 0), len(self.patterns) - 1)
        self.old_log = data.get("history", [])
        self.history.entries = []
        self.history.changed.emit()
        self.path = path
        self.changed.emit()
