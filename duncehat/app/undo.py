"""
undo.py - undo / redo of the app's live edits on the MPC (the HISTORY's "live" entries).

Nothing is stored on the MPC and the MPC's own undo is not used. Every guarded write in LiveSeq already reads the bytes
BEFORE it changes them and reads them back AFTER; LiveSeq keeps those as small records, one "journal entry" per job
(see patches/CONTRACT.md):

    entry = {"label": str, "seq": {"num", "name"} or None, "recs": [rec, ...], "partial": bool}
    rec   = {"k": "ev",   "before": 16 bytes, "after": 16 bytes}     in-place note change (vel, len, pad, tick, track)
            {"k": "add",  "after": 16 bytes} / {"k": "del", "before": 16 bytes} / {"k": "move", "before", "after"}
            {"k": "blk",  "off": offset in the block, "before": bytes, "after": bytes}   header / track record
            {"k": "mute" / "solo", "t": track, "before": bool, "after": bool} / {"k": "soloswitch", "before", "after"}
            {"k": "abs",  "addr": address, "before": bytes, "after": bytes}          (Fix Tempo: other sequences)
            {"k": "tc",   "before": word, "after": word}                             (the MPC's Timing Correct)

LiveUndo plays an entry backwards (undo: the inverse of every record, last one first) or forwards again (redo),
against what the MPC holds NOW. Event numbers shift when notes come and go, so notes are found by their CONTENT
(tick, track, note, velocity, length, level), never by number. Every step goes through LiveSeq's own guarded writers
(write_notes, edit_structure, write_fields, set_mutes, set_solo, write_abs, set_tc), so the same checks protect an
undo: when something isn't on the MPC as the app left it, the undo stops and nothing more is written.
"""
import time

from PySide6.QtCore import QObject, QTimer

import protocol as P
import seqread as S
from grid import pad_label

FIELDS = ("tick", "track", "note", "vel", "len", "level")   # the note fields we know (seqread.EV_FIELDS)
STRUCT = {"add", "del", "move"}         # records that need NOTE_ADD / NOTE_DEL / NOTE_MOVE (MPC stopped)
POLL_MS = 20                            # waiting for a write without a done callback (set_tc), or a read to end
WAIT_MAX_MS = 60000                     # ... at most this long, then give up
WATCHDOG_MS = 15000                     # no answer at all from the MPC this long while an undo runs: stop it
# records -> which LiveSeq writer does them (consecutive records of the same writer = one call)
WRITER = {"ev": "notes", "add": "struct", "del": "struct", "move": "struct", "blk": "fields", "mute": "mutes",
          "solo": "solo", "soloswitch": "solo", "abs": "abs", "tc": "tc"}


def ev_get(b, field):
    off, size = S.EV_FIELDS[field]
    return int.from_bytes(bytes(b[off:off + size]), "little")


def ev_fields(b):
    """16 event bytes -> {tick, track, note, vel, len, level} (the keys of LiveSeq's note dicts)."""
    return {f: ev_get(b, f) for f in FIELDS}


def pos_text(tick):
    """Bar.beat.tick like the MPC shows it: 0 -> '1.1.00'."""
    return f"{tick // S.BAR_TICKS + 1}.{tick % S.BAR_TICKS // 96 + 1}.{tick % 96:02d}"


def inverse(r):
    """The record that undoes r (same format, so undo and redo both just apply records 'forwards')."""
    k = r["k"]
    if k == "add":
        return {"k": "del", "before": r["after"]}
    if k == "del":
        return {"k": "add", "after": r["before"]}
    out = dict(r)
    out["before"], out["after"] = r["after"], r["before"]
    return out


def groups(recs):
    """[(writer, [rec, ...]), ...]: consecutive records of the same writer together."""
    out = []
    for r in recs:
        w = WRITER[r["k"]]
        if out and out[-1][0] == w:
            out[-1][1].append(r)
        else:
            out.append((w, [r]))
    return out


class LiveUndo(QObject):
    """Undo / redo of one journal entry on the MPC. One run at a time; done(ok, text, changed) exactly once.
    maps (optional) = the page's ProgMaps: only for naming pads in messages ('pad A01' instead of 'note 37')."""
    _running = set()                    # keeps an engine alive while it runs (callbacks come much later)

    def __init__(self, live, maps=None):
        super().__init__()
        self.live = live
        self.maps = maps
        self._job = None
        # sequence number -> the names it went by in this session. An entry belongs to "its" sequence by number AND
        # name, but a rename (in the app) must not lock the entries before it: seen() follows the renames
        self.names = {}
        self._dog = QTimer(self)        # the watchdog: the MPC stopped answering while a step runs
        self._dog.setInterval(500)
        self._dog.timeout.connect(self._watchdog)

    def busy(self):
        return self._job is not None

    # ---- sequence identity
    @staticmethod
    def _renames(entry):
        """The names a rename in this entry goes between (blk records at the sequence name, both sides)."""
        return {S.cstr(r[side]) or "Sequence" for r in entry.get("recs") or [] if r["k"] == "blk"
                and r["off"] == S.NAME_OFF for side in ("before", "after")}

    def seen(self, entry):
        """Every journal entry of this session comes here (SeqTrackPage feeds them): remember which names its
        sequence number went by, so an undo accepts the sequence after a rename too, but not another sequence that
        was loaded under the same number (its add / mute records would go into the wrong music)."""
        want = entry.get("seq")
        if want:
            self.names.setdefault(want["num"], set()).update({want["name"]} | self._renames(entry))

    def _seq_why(self, entry, need):
        """None when the MPC's current sequence is the entry's (number, and a name it went by), else why not."""
        want, seq = entry.get("seq"), self.live.seq
        if want is None:
            return None
        if not seq:
            return f"{need} (none read now): select it first"
        num, name = seq["head_raw"][S.NUM_OFF], seq["name"]
        if num != want["num"]:
            return f"{need} (it shows {num:02d} now): select it first"
        if name not in self.names.get(num, set()) | {want["name"]} | self._renames(entry):
            return f"{need} (it shows {num:02d} '{name}' now, another sequence?): select it first"
        return None

    # ---- before starting
    def why_not(self, entry, direction):
        """None when this undo / redo can start now, else one line saying why not (and what to do).
        A read or a write of LiveSeq that is still going is no reason: run() waits for it (a step of a jump often
        starts while the step before it reads the sequence again)."""
        live, L = self.live, self.live.link
        word = "Undo" if direction == "undo" else "Redo"
        recs = entry.get("recs") or []
        kinds = {r["k"] for r in recs}
        if not recs:
            return f"Nothing to {word.lower()} on the MPC in this step"
        if self._job:
            return "Busy with another undo / redo: try again in a moment"
        if not L.allow_writes:
            return f"LIVE EDIT is off: switch it on (top right) to {word.lower()} on the MPC"
        if L.recording:
            return "The MPC is recording: no changes now"
        want = entry.get("seq")
        if want is not None:
            why = self._seq_why(entry, f"{word} needs Sequence {want['num']:02d} '{want['name']}' on the MPC")
            if why:
                return why
        elif kinds - {"abs", "tc"} and not live.seq:
            return "No sequence read from the MPC yet: try again in a moment"
        if kinds & STRUCT:
            if L.playing:
                return f"Stop the MPC first: this {word.lower()} adds, removes or moves notes"
            if not (live._busy_writing() or live.reader.busy):      # (busy: the writer checks again when it starts)
                why = live.can_edit_structure()
                if why:
                    return why
        if any(r["k"] == "blk" and r["off"] == S.BARS_OFF for r in recs) and L.playing:
            return f"Stop the MPC first: this {word.lower()} changes the sequence length"
        if kinds & {"solo", "soloswitch"} and not L.track_ops:
            return f"{word} of a solo needs MIDI Screen v{P.TRACKOPS_VERSION} on the MPC"
        if "tc" in kinds and (live.tc_word is None or not P.tc_unpack(live.tc_word)):
            return "The MPC's Timing Correct wasn't read yet: try again in a moment"
        return None

    # ---- running
    def run(self, entry, direction, done):
        """direction "undo" = the inverse of entry["recs"] in reverse order, "redo" = the recs again, in order.
        done(ok, text, changed) at the end; changed = something was written (also when it stopped part way).
        False (and done is not called) when it can't start: why_not() says why."""
        if self.why_not(entry, direction):
            return False
        recs = entry["recs"]
        recs = [inverse(r) for r in reversed(recs)] if direction == "undo" else [dict(r) for r in recs]
        word = "Undo" if direction == "undo" else "Redo"
        self._job = {"entry": entry, "groups": groups(recs), "done": done, "word": word, "changed": False,
                     "label": f"{word}: {entry['label']}", "reread": False, "msg": None, "waited": 0,
                     "w": None, "open": False, "heard": time.monotonic()}
        LiveUndo._running.add(self)
        self.live.message.connect(self._on_message)
        self.live.link.peek_reply.connect(self._on_reply)
        self._dog.start()
        QTimer.singleShot(0, self._cb(self._next))
        return True

    def _write(self, attr, writer, *args, **kw):
        """Start one of LiveSeq's guarded writers for this undo. live.replaying is True only while the job STARTS:
        LiveSeq marks that job, so it makes no history line of its own. A change the user makes while the undo runs
        (a mute click between two steps) is a job of its own and still gets its row (Claude 2026-12-23).
        attr = LiveSeq's attribute of that job ("_ew", "_sw", ...): its dict is kept, its "recs" say what REALLY got
        written (a note that was already like that writes nothing) and "unknown" that an answer got lost."""
        job = self._job
        job["open"] = True                            # its messages are ours now (_on_message)
        self.live.replaying = True
        try:
            started = writer(*args, **kw)
        finally:
            self.live.replaying = False
        job["open"] = bool(started)
        job["w"] = getattr(self.live, attr, None) if started else None
        return started

    def _wrote(self):
        """The writer that just ended: did it write something, or may it have (an answer that never came)?"""
        job = self._job
        w, job["open"] = job["w"] or {}, False
        maybe = bool(w.get("unknown"))
        job["changed"] |= bool(w.get("recs")) or maybe
        return maybe

    def _cb(self, fn):
        """Wrap a callback that comes later (a writer's done / after, a timer): ignored once this run is over (the
        watchdog may have ended it), and an error in it ends the run cleanly instead of leaving the history, the
        grid and LiveSeq busy for good."""
        job = self._job

        def call(*a):
            if self._job is not job or job is None:
                return
            try:
                fn(*a)
            except Exception as ex:                     # (a bug or odd data: stop, say so, never hang)
                if self._job is not job:
                    raise                               # (the run had ended: e.g. the history's done failed)
                self._finish(False, f"{job['word']} stopped: error: {ex} (check the MPC)",
                             changed=job["changed"] or job["open"])
        return call

    def _on_message(self, text):
        if self._job and self._job["open"]:
            self._job["msg"] = text                  # a writer's own reason (only while our writer runs)

    def _on_reply(self, tag, d):
        if self._job and not d.get("timeout"):
            self._job["heard"] = time.monotonic()    # the MPC answers (anything): the watchdog waits on

    def _watchdog(self):
        """No answer from the MPC for WATCHDOG_MS, or the link is gone: stop. A write in flight may or may not have
        landed, so that counts as changed (⚠: never run blindly again)."""
        job, L = self._job, self.live.link
        if job is None:
            self._dog.stop()
            return
        if L.connected and L.worker is not None and time.monotonic() - job["heard"] < WATCHDOG_MS / 1000:
            return
        self._finish(False, f"{job['word']} stopped: the MPC stopped answering (the link is gone?). "
                     "Check the MPC: the app shows what it holds after the next read",
                     changed=job["changed"] or job["open"])

    def _next(self):
        job, live = self._job, self.live
        if job is None:
            return
        if not job["groups"]:
            self._finish(True)
            return
        if live.reader.busy or live._busy_writing() or live._tcw:   # e.g. LiveSeq reads again after a job: wait
            job["waited"] += POLL_MS
            if job["waited"] > WAIT_MAX_MS:
                self._stop("the MPC stayed busy")
                return
            QTimer.singleShot(POLL_MS, self._cb(self._next))
            return
        job["waited"] = 0
        kind, recs = job["groups"].pop(0)
        if kind not in ("abs", "tc"):
            why = self._seq_check()
            if why:
                self._stop(why)
                return
        job["msg"] = None
        getattr(self, "_do_" + kind)(recs)

    def _seq_check(self):
        if not self.live.seq:
            return "no sequence read from the MPC"
        return self._seq_why(self._job["entry"], "another sequence is selected on the MPC")

    def _after(self):
        QTimer.singleShot(0, self._cb(self._next))   # let the writer finish its own bookkeeping first

    def _stop(self, why, own=False, maybe=False):
        job = self._job
        if maybe:                                    # an answer got lost: nobody knows if that write landed
            part = ((" (" if own else ": it may or may not have happened (")
                    + "check the MPC: the grid shows what it holds after the re-read)")
        elif job["changed"]:
            part = " (part of it is done: check the MPC)"
        else:
            part = "" if own else ", nothing changed"
        self._finish(False, f"{job['word']} stopped: {why}{part}")

    def _failed(self, default, maybe=False):
        """A writer refused or stopped: its own message says best why (and whether it wrote)."""
        msg = self._job["msg"]
        self._stop((msg or default).rstrip("."), own=bool(msg), maybe=maybe)

    def _finish(self, ok, text=None, changed=None):
        job, self._job = self._job, None
        self.live.replaying = False
        self._dog.stop()
        for sig, slot in ((self.live.message, self._on_message), (self.live.link.peek_reply, self._on_reply)):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        LiveUndo._running.discard(self)
        if job["reread"]:
            self.live.read()                         # a track record changed that the app had no copy of
        if ok:
            text = f"{'Undone' if job['word'] == 'Undo' else 'Redone'}: {job['entry']['label']}"
        job["done"](ok, text, job["changed"] if changed is None else bool(changed))

    # ---- finding notes by content
    def _find(self, b, claimed):
        """The note dict (app's copy) that has exactly these known fields and isn't used yet in this step."""
        if ev_get(b, "type") != S.TYPE_NOTE:
            return None
        want = ev_fields(b)
        for n in self.live.seq["notes"]:
            if id(n) not in claimed and all(n.get(f, 0) == v for f, v in want.items()):
                claimed.add(id(n))
                return n
        return None

    def _note_text(self, b):
        f = ev_fields(b)
        tr = self.live.seq["tracks"].get(f["track"]) if self.live.seq else None
        m = self.maps.note_map(tr.get("program")) if self.maps and tr else None
        m = m or getattr(self.live.link, "note_map", None) or []
        what = f"pad {pad_label(m.index(f['note']))}" if f["note"] in m else f"note {f['note']}"
        return f"Track {f['track']:02d} {what} at {pos_text(f['tick'])}"

    def _lost(self, b):
        return f"{self._note_text(b)} isn't on the MPC as the app left it (changed on the MPC?)"

    # ---- the writers
    def _do_notes(self, recs):
        """In-place note changes: one write_notes (it re-checks every note's bytes before it POKEs)."""
        live, claimed, edits = self.live, set(), []
        for r in recs:
            n = self._find(r["before"], claimed)
            if n is None:
                self._stop(self._lost(r["before"]))
                return
            ch = {f: v for f, v in ev_fields(r["after"]).items() if n.get(f, 0) != v}
            if ch:
                edits.append((n, ch))
        if not edits:
            self._after()
            return
        # a tick change in place must keep the order of the events in memory (else it needs NOTE_MOVE)
        ticks = live.seq["ticks"]
        new = {n["idx"]: ch["tick"] for n, ch in edits if "tick" in ch}
        for i, t in new.items():
            prev = new.get(i - 1, ticks[i - 1]) if i > 0 else 0
            nxt = new.get(i + 1, ticks[i + 1]) if i + 1 < len(ticks) else t
            if not prev <= t <= nxt:
                n = next(n for n, _ch in edits if n["idx"] == i)
                self._stop(f"Track {n['track']:02d} at {pos_text(n['tick'])} can't go back to {pos_text(t)} in "
                           "place any more (other notes moved since)")
                return

        def done(ok, failed):
            maybe = self._wrote()
            if failed:
                self._failed("the MPC did not keep a note change", maybe)
            else:
                self._after()
        if not self._write("_ew", live.write_notes, [(n["idx"], ch) for n, ch in edits], self._job["label"],
                           done=self._cb(done)):
            self._failed("the MPC is busy")

    def _do_struct(self, recs):
        """Add / remove / move notes: one edit_structure job. All note dicts are found BEFORE it starts (event
        numbers shift while it runs; LiveSeq keeps the idx in the dicts up to date)."""
        claimed, ops = set(), []
        for r in recs:
            if r["k"] == "add":
                ops.append(dict(ev_fields(r["after"]), op="add", raw=bytes(r["after"])))
                continue
            n = self._find(r["before"], claimed)
            if n is None:
                self._stop(self._lost(r["before"]))
                return
            if r["k"] == "del":
                ops.append({"op": "del", "n": n})
                continue
            a, b = ev_fields(r["after"]), ev_fields(r["before"])
            if any(a[f] != b[f] for f in ("track", "vel", "len")):      # a move only changes tick, pad, tune
                self._stop(f"{self._note_text(r['before'])}: that move can't be replayed")
                return
            ops.append({"op": "move", "n": n, "tick": a["tick"], "note": a["note"], "level": a["level"]})

        def done(ok, failed):
            maybe = self._wrote()                     # (a NOTE_ADD whose answer got lost: maybe it's in)
            if failed:
                self._failed("the MPC did not take a note change", maybe)
            else:
                self._after()
        if not self._write("_sw", self.live.edit_structure, ops, self._job["label"], done=self._cb(done)):
            self._failed("the MPC can't add / remove notes now")

    def _do_fields(self, recs):
        """Header / track record bytes: one guarded write_fields per record (so we know exactly what got in).
        Its PEEK compare is the check: the bytes must still be what the app left there."""
        if not recs:
            self._after()
            return
        r = recs.pop(0)

        def done(ok):
            maybe = self._wrote()
            if ok:
                self._do_fields(recs)
            else:
                self._failed("that changed on the MPC", maybe)
        if r["off"] == S.BARS_OFF and len(r["after"]) == 2:
            # the sequence length: through set_length, so its checks run too (MPC stopped, no notes after the new
            # end, the bar table plain 4/4). A raw write could leave notes past the end, which the app never makes
            bars, was = (int.from_bytes(bytes(r[k]), "little") for k in ("after", "before"))
            if self.live.seq["bars"] == bars:
                self._do_fields(recs)                 # already that long
                return
            if self.live.seq["bars"] != was:
                self._stop(f"the length was changed on the MPC since (it's {self.live.seq['bars']} bars now)")
                return
            if not self._write("_bw", self.live.set_length, bars, done=self._cb(done)):
                self._failed("the length can't change now")
            return
        if not self._write("_bw", self.live.write_fields, [(r["off"], r["before"], r["after"])], self._job["label"],
                           done=self._cb(done), after=self._cb(lambda: self._track_bytes(r["off"], r["after"]))):
            self._failed("the MPC is busy")

    def _track_bytes(self, off, new):
        """Bytes written into track records: bring the app's track dicts along (names, program, ...)."""
        live, seq, hit = self.live, self.live.seq, {}
        for k, v in enumerate(new):
            o = off + k
            if o < S.TRACK_OFF:
                continue                              # header: write_fields keeps that copy itself
            t, j = divmod(o - S.TRACK_OFF, S.TRACK_SIZE)
            tr = seq["tracks"].get(t)
            if tr is None or "raw" not in tr:
                self._job["reread"] = True            # no copy of that record: read the sequence at the end
                continue
            if t not in hit:
                live._raw_sync(tr)                    # our earlier mute / name writes first
                hit[t] = bytearray(tr["raw"])
            hit[t][j] = v
        for t, raw in hit.items():
            tr = seq["tracks"][t]
            keep = {k: tr[k] for k in ("muted", "soloed") if k in tr}     # the watch's (fresher) mute / solo state
            tr.update(S.parse_track(bytes(raw)))
            tr.update(keep)

    def _do_mutes(self, recs):
        tracks = self.live.seq["tracks"]
        want = {}
        for r in recs:
            want[r["t"]] = r["after"]
        was = {t: tracks.get(t, {}).get("muted") for t in want}
        todo = {t: on for t, on in want.items() if was[t] != on}       # already like that: nothing to do
        if not todo:
            self._after()
            return

        def done(ok):
            maybe = self._wrote()                     # (from what the writer saw stick, not the app's copy)
            if ok:
                self._after()
            else:
                self._failed("the MPC did not take a mute change", maybe)
        if not self._write("_mw", self.live.set_mutes, todo, self._job["label"], done=self._cb(done)):
            self._failed("the MPC is busy")

    def _do_solo(self, recs):
        live, tracks = self.live, self.live.seq["tracks"]
        bits, switch = {}, None
        for r in recs:
            if r["k"] == "soloswitch":
                switch = r["after"]
            else:
                bits[r["t"]] = r["after"]
        was = {t: tracks.get(t, {}).get("soloed", False) for t in bits}
        was_sw = live.solo_switch
        bits = {t: on for t, on in bits.items() if was[t] != on}
        if switch is not None and was_sw == switch:
            switch = None
        if not bits and switch is None:
            self._after()
            return

        def done(ok):
            maybe = self._wrote()
            if ok:
                self._after()
            else:
                self._failed("the MPC did not take a solo change", maybe)
        if not self._write("_mw", live.set_solo, bits, switch, self._job["label"], done=self._cb(done)):
            self._failed("the MPC is busy")

    def _do_abs(self, recs):
        """Other sequences' headers (Fix Tempo): one write_abs, every item PEEK-compared first. A record's "check"
        (Fix Tempo's "this block still has its number") goes in again before it as a check-only item: the addresses
        are absolute, and blocks move when notes are added or removed in a sequence before them."""
        def done(ok, written):
            maybe = self._wrote()
            if ok:
                self._after()
            else:
                self._failed("something changed on the MPC", maybe)
        items = []
        for r in recs:
            if r.get("check"):
                addr, b = r["check"]
                items.append((addr, bytes(b), bytes(b)))
            items.append((r["addr"], r["before"], r["after"]))
        if not self._write("_aw", self.live.write_abs, items, self._job["label"], done=self._cb(done)):
            self._failed("the MPC is busy")

    def _do_tc(self, recs):
        """The MPC's Timing Correct word: set_tc (it checks the word is still what the app saw)."""
        live = self.live
        if not recs:
            self._after()
            return
        r = recs.pop(0)
        cur = live.tc_word
        if cur == r["after"]:
            self._do_tc(recs)
            return
        v = P.tc_unpack(r["after"])
        if cur != r["before"] or not v or P.tc_pack(cur, *v) != r["after"]:
            self._stop("Timing Correct was changed on the MPC since")
            return
        if not self._write("_tcw", live.set_tc, *v):
            self._failed("the MPC is busy")
            return

        def wait():                                   # set_tc has no done callback: watch its job end
            if self._job is None:
                return
            if live._tcw is not None:
                self._job["waited"] += POLL_MS
                if self._job["waited"] > WAIT_MAX_MS:
                    self._stop("the MPC didn't answer")
                    return
                QTimer.singleShot(POLL_MS, wait)
                return
            self._job["waited"] = 0
            maybe = self._wrote()
            self._job["changed"] |= live.tc_word != r["before"]
            if live.tc_word == r["after"]:
                self._do_tc(recs)
            else:
                self._failed("the MPC didn't keep the Timing Correct", maybe)
        wait = self._cb(wait)
        QTimer.singleShot(POLL_MS, wait)
