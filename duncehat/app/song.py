"""
song.py - the MPC500's SONG mode (MODE + PAD 12), read and changed LIVE. The SONG tab (songpage.py) shows it.

A song = a list of steps, each step = a sequence number + how often it repeats. 20 songs, 250 steps each.

Where it lives (firmware RE 29 Dec 2026, OS 1.31, run in the emulator: claude/song-findings-2026-12-29.md):
    0x881D89F8 + song x 0x214     one song ("record", 532 bytes), song 1..20 (number 0 exists too, the OS never uses it)
        +0x00  name, 16 bytes, zero-filled (the MPC allows 10 characters)
        +0x11  1 = in use, 0 = "(unused)"
        +0x14  256 bytes: the sequence number of each step, 0 = end of song
        +0x114 256 signed bytes: repeats of each step, 1..99, 0 = the song stops here, -1 = HOLD
    u16 0x881D3B8C                the MPC's current song
    0x8847CBBC                    4 bytes: SONG page open (= song mode), ?, step now (0 = the first), repeats done
    0x881C43E8                    which 'Edit select' the SONG page shows (EDITS below)

Writing: the sequencer reads the record itself, so a guarded POKE is enough for the music. The OS also keeps tables with
the bars of every step (for its 'Now' field), but only for its CURRENT song, and it only makes them when a song is
selected. So after changing the current song the app selects it again (PARAM_OP, MIDI Screen v22). Side effect, the same as
on the MPC itself: it goes to the song's first step and that step's sequence.

Every write: MPC stopped? record still what the app has? -> POKE the bytes that differ -> read back. One write = one row in
HISTORY with the whole record before and after, so undo is the same write the other way round.
"""
import re

from PySide6.QtCore import QObject, QTimer, Signal

import protocol as P

BASE, REC, SONGS = 0x881D89F8, 0x214, 20
NAME_MAX, NAME_LEN, USED, STEPS, REPS = 10, 16, 0x11, 0x14, 0x114
STEP_MAX, REP_MAX, HOLD, STOP = 250, 99, -1, 0
CUR_SONG = 0x881D3B8C
POS = 0x8847CBBC
EDIT_FIELD = 0x881C43E8
PLAY_STATE = 0x8847CB90               # u32: 1 / 2 = playing / recording
PID_SONG = 0x60001                    # OS parameter 'select song' (group 6)
EDITS = ["Song select", "Assign seq", "Repeats", "Tempo", "Song name", "Insert before", "Delete step", "Convert song2sq",
         "Copy song", "Delete song"]
PLAY_FIELDS = (0, 1)                  # the SONG page only listens to PLAY / PLAY START on these two (firmware 884D6DC8)
SONG_PAD = 11                         # MODE + PAD 12
HEAD = STEPS                          # name + in-use flag, read for all 20 songs


# ------------------------------------------------------------------ pure functions: bytes <-> steps (easy to test)
def rec_addr(n):
    return BASE + n * REC


def parse(rec):
    """532 bytes -> {"name", "used", "steps": [(sequence, repeats), ...]}"""
    steps = []
    for i in range(STEP_MAX):
        s = rec[STEPS + i]
        if s == 0:
            break
        r = rec[REPS + i]
        steps.append((s, r - 256 if r > 127 else r))
    used = bool(rec[USED])
    return {"name": P.cstr(rec, 0, NAME_LEN) if used else "", "used": used, "steps": steps if used else []}


def build(name, steps):
    """The other way: a whole record. After the last step everything is 'end of song' with 1 repeat, like the OS makes a
    new song: a step added later can't bring back old numbers that were still lying there."""
    if len(steps) > STEP_MAX:
        raise ValueError(f"a song has at most {STEP_MAX} steps")
    rec = bytearray(REC)
    b = clean_name(name).encode("ascii")
    rec[0:len(b)] = b
    rec[USED] = 1
    rec[REPS:REPS + 256] = bytes([1]) * 256
    for i, (s, r) in enumerate(steps):
        if not 1 <= s <= 99 or not HOLD <= r <= REP_MAX:
            raise ValueError(f"step {i + 1}: sequence {s}, repeats {r}")
        rec[STEPS + i], rec[REPS + i] = s, r & 0xFF
    return bytes(rec)


def clean_name(name):
    """What the MPC can show: printable ASCII, 10 characters."""
    return "".join(c for c in name if 32 <= ord(c) < 127).strip()[:NAME_MAX].rstrip()


def default_name(n):
    return f"Song{n:02d}"


def rep_text(r):
    return "HOLD" if r == HOLD else "STOP" if r == STOP else f"×{r}"


def length(steps, info):
    """(bars, seconds, open): how long the song plays. info(sequence number) -> (bars, BPM) or None. Counted as 4/4.
    A HOLD step counts once and ends the sum (open = True: it goes on until you press STEP >); a 0 step stops the song."""
    bars, secs = 0, 0.0
    for s, r in steps:
        if r == STOP:
            break
        i = info(s)
        if i:
            k = 1 if r == HOLD else r
            bars += i[0] * k
            secs += i[0] * k * 4 * 60 / i[1] if i[1] else 0
        if r == HOLD:
            return bars, secs, True
    return bars, secs, False


# ------------------------------------------------------------------ the MPC side
class SongLink(QObject):
    """Reads the 20 songs, writes one whole song at a time, and starts the song on the MPC.

    One job at a time (self._job). A job is a dict with the kind of work and a list of steps still to do; every reply
    from the MPC moves it one step on (_on_reply). Nothing here waits: the window keeps working while it runs."""

    updated = Signal()                    # new data read, or a write landed
    message = Signal(str)                 # for the bottom bar
    logged = Signal(str)                  # for HISTORY (no undo)
    journaled = Signal(dict)              # for HISTORY, undoable: {"label", "song", "before", "after"}
    failed = Signal()                     # a change was refused or didn't work (the page drops what it had waiting)
    moved = Signal()                      # the song position changed (while it plays)

    PLAY_WAIT_MS, PLAY_TRIES = 120, 25    # waiting for the MPC's SONG page: 3 s at most

    def __init__(self, link):
        super().__init__()
        self.link = link
        self.heads = {}                   # song number -> (name, used)
        self.shown = 1                    # the song on the page: its record is read whole
        self.rec = None                   # ... these 532 bytes, as last read
        self.current = None               # the MPC's current song
        self.mode = False                 # the MPC's SONG page is open
        self.step, self.done_reps = 0, 0  # the MPC's position in the song
        self._job = None
        self._again = False               # a refresh was asked while a job ran
        self._gen = 0                     # number of the running job (late replies of an older one are ignored)
        link.song_reply.connect(self._on_reply)

    # ---- what the page asks
    def known(self):
        return self.rec is not None

    def song(self):
        return parse(self.rec) if self.rec is not None else {"name": "", "used": False, "steps": []}

    def busy(self):
        """A change (or Play song) is on its way. Plain reading doesn't count: a change just takes over from it."""
        return self._job is not None and self._job["kind"] in ("write", "play")

    def can_select(self):
        return (self.link.version or 0) >= P.SONGOPS_VERSION

    def first_free(self):
        return next((n for n in range(1, SONGS + 1) if n in self.heads and not self.heads[n][1]), None)

    def why_not(self, n=None):
        """None = song n may be changed now, else the reason."""
        L = self.link
        if not L.connected or L.lost:
            return "The MPC isn't answering"
        if not L.allow_writes:
            return "LIVE EDIT is off: switch it on (top bar) to change songs"
        if L.recording:
            return "The MPC is recording: no changes now"
        if L.playing:
            return "Stop the MPC first: it reads the song while it plays"
        if not self.known():
            return "The songs aren't read yet"
        if (n or self.shown) == self.current and not self.can_select():
            return (f"Song {self.current:02d} is the MPC's current song: changing it needs MIDI Screen v22 (MIDISCR.WAV "
                    f"from duncehat/build), it runs v{L.version or '?'}")
        return None

    # ---- jobs
    def _start(self, job):
        self._gen += 1
        self._job = job
        return True

    def _tag(self, what):
        return f"song:{self._gen}:{what}"

    def _peek_rec(self, n, what, size=REC):
        """Ask for (the first size bytes of) a record in pieces; they come back as <what>:<offset>."""
        j, step = self._job, self.link.peek_max
        j["parts"], j["want"] = {}, (size + step - 1) // step
        for off in range(0, size, step):
            self.link.peek(rec_addr(n) + off, min(step, size - off), self._tag(f"{what}:{off}"))

    def _part(self, off, d):
        """One piece came in. The whole block when it was the last one, else None."""
        j = self._job
        j["parts"][int(off)] = bytes(d.get("bytes") or [])
        if len(j["parts"]) < j["want"]:
            return None
        return b"".join(j["parts"][o] for o in sorted(j["parts"]))

    def show(self, n):
        """The page shows song n (this only reads: the MPC stays where it is)."""
        L = self.link
        if n != self.shown:
            self.shown, self.rec = n, None
            self.updated.emit()
            if self.heads and not self.busy() and L.connected and not L.recording and not L.lost:
                self._start({"kind": "read", "song": n})       # its steps first, so you don't wait for all 20 names ...
                self._again = True                             # ... those come right after (_end -> refresh)
                self._peek_rec(n, "rec")
                return
        self.refresh()

    def refresh(self):
        """Current song + all 20 names + the shown song."""
        L = self.link
        if self._job:
            self._again = True
            return False
        if not L.connected or L.recording or L.lost:       # (recording: every message would end up in the take)
            return False
        self._start({"kind": "read", "song": self.shown, "todo": list(range(1, SONGS + 1)), "heads": {}})
        L.peek(CUR_SONG, 2, self._tag("cur"))
        return True

    def poll(self):
        """Every second or so while the page is open: position, current song, and has the shown song changed?"""
        L = self.link
        if self._job or not L.connected or L.recording or L.lost:
            return
        if not self.known():
            self.refresh()
            return
        self._start({"kind": "poll", "song": self.shown})
        L.peek(POS, 4, self._tag("pos"))

    def _end(self):
        self._job = None
        if self._again:
            self._again = False
            self.refresh()

    # ---- changing a song
    def write(self, steps=None, name=None, label="", n=None, done=None):
        """The shown song gets these steps and / or this name (what isn't given stays). An unused song becomes one."""
        n = n or self.shown
        s = self.song()
        steps = s["steps"] if steps is None else list(steps)
        name = (s["name"] or default_name(n)) if name is None else clean_name(name) or default_name(n)
        if len(steps) > STEP_MAX:
            return self._refuse(f"A song has at most {STEP_MAX} steps")
        return self._put(n, self.rec, build(name, steps), label, done=done)

    def delete(self):
        """Like the MPC's own Delete song: not in use + no first step. The rest of the record stays where it is."""
        new = bytearray(self.rec or b"")
        if not new or not new[USED]:
            return self._refuse("This song is already unused")
        new[USED] = new[STEPS] = 0
        return self._put(self.shown, self.rec, bytes(new), f"Delete song {self.shown:02d} ({self.song()['name']})")

    def copy(self, to):
        """The shown song to an UNUSED number (never over another song)."""
        s = self.song()
        if not s["used"]:
            return self._refuse("This song is empty: nothing to copy")
        if to not in self.heads or self.heads[to][1]:
            return self._refuse("Copy goes to an unused song only")
        name = default_name(to) if re.fullmatch(r"Song\d\d", s["name"]) else s["name"]
        return self._put(to, None, build(name, s["steps"]),
                         f"Copy song {self.shown:02d} ({s['name']}) to {to:02d}", show=True)

    def _refuse(self, why, done=None):
        self.message.emit(why)
        self.failed.emit()
        self.updated.emit()               # the boxes go back to what the MPC has
        if done:
            done(False, why, False)
        return False

    def _put(self, n, old, new, label, done=None, journal=True, show=False):
        """The guarded write. old = the record as the app knows it (None: an unused song, not read whole yet)."""
        why = self.why_not(n) or ("Busy with the last change: try again in a moment" if self.busy() else None)
        if why:
            return self._refuse(why, done)
        if old == new:
            self.updated.emit()
            if done:
                done(True, label, False)
            return True
        self._start({"kind": "write", "song": n, "old": old, "new": new, "label": label, "done": done,
                     "journal": journal, "show": show, "poked": False})     # (a read that was running is dropped)
        self.link.peek(PLAY_STATE, 4, self._tag("state"))
        return True

    def _w_stop(self, why):
        """The write ends without having worked."""
        j, self._job = self._job, None
        text = f"{j['label']}: {why}"
        if j["poked"]:
            text += " · it may be half written: check the steps"
            self.logged.emit(text)
        self.message.emit(text)
        self.failed.emit()
        if j["done"]:
            j["done"](False, text, j["poked"])
        self._again = False
        self.refresh()

    def _w_step(self, what, off, d):
        j, L, n = self._job, self.link, self._job["song"]
        if d.get("timeout") and what != "sel":                 # ("sel" = the song itself is in and checked by then)
            return self._w_stop("the MPC didn't answer")
        if what == "state":                                    # 1. stopped? (the LED the app knows can be 250 ms old)
            if P.u32(d["bytes"], 0) in (1, 2):
                return self._w_stop("stop the MPC first")
            L.peek(CUR_SONG, 2, self._tag("wcur"))
        elif what == "wcur":
            self.current = P.u16(d["bytes"], 0)
            if n == self.current and not self.can_select():
                return self._w_stop("this became the MPC's current song: that needs MIDI Screen v22")
            self._peek_rec(n, "get")
        elif what == "get":                                    # 2. still what the app has?
            now = self._part(off, d)
            if now is None:
                return
            if j["old"] is None and now[USED]:
                return self._w_stop("that song is in use now")
            if j["old"] is not None and now != j["old"]:
                return self._w_stop("the song changed on the MPC meanwhile, read again: try once more")
            j["old"] = now
            j["todo"] = [o for o in range(0, REC, 32) if now[o:o + 32] != j["new"][o:o + 32]]
            j["left"] = len(j["todo"])
            j["poked"] = True
            for o in j["todo"]:                                # 3. only the pieces that differ
                L.poke(rec_addr(n) + o, j["new"][o:o + 32], self._tag(f"put:{o}"))
        elif what == "put":
            j["left"] -= 1
            if not j["left"]:
                self._peek_rec(n, "chk")
        elif what == "chk":                                    # 4. did it land?
            now = self._part(off, d)
            if now is None:
                return
            if now != j["new"]:
                if not j.get("again"):                         # look once more before raising the alarm: seen on HW
                    j["again"] = True                          # (2026-12-29) with the right bytes on the MPC
                    self._peek_rec(n, "chk")
                    return
                return self._w_stop("the MPC has something else than what was written")
            if n == self.current:                              # 5. the OS makes its bar tables again
                L.param_op(P.POP_SET, PID_SONG, n, self._tag("sel"))
            else:
                self._w_done()
        elif what == "sel":
            if d.get("status", 3) != 0:
                j["label"] += " (the MPC's bar counter for this song is old: choose the song again on its SONG page)"
            self._w_done()

    def _w_done(self):
        j, self._job = self._job, None
        n, new = j["song"], j["new"]
        s = parse(new)
        self.heads[n] = (s["name"], s["used"])
        if j["show"]:
            self.shown = n
        if n == self.shown:
            self.rec = new
        if j["journal"]:
            self.journaled.emit({"label": "SONG · " + j["label"], "song": n, "before": j["old"], "after": new})
        self.message.emit(j["label"] + " · in the MPC's memory: SAVE on the MPC to keep it")
        self.updated.emit()
        if j["done"]:
            j["done"](True, j["label"], True)
        self._end()

    def undo_run(self, entry, direction, done):
        """HISTORY's undo / redo (model.LiveAction): the same guarded write, from the one record to the other."""
        a, b = entry["before"], entry["after"]
        old, new = (b, a) if direction == "undo" else (a, b)
        n = entry["song"]
        return self._put(n, old, new, entry["label"], journal=False, done=done, show=n != self.shown)

    # ---- selecting + playing
    def select(self, n, then=None):
        """Make n the MPC's current song (it goes to the first step). Changes no data."""
        L = self.link
        if not self.can_select():
            return self._refuse(f"Choosing a song from the app needs MIDI Screen v22 (it runs v{L.version or '?'}): pick "
                                f"song {n:02d} on the MPC's SONG page")
        if L.playing or L.recording:
            return self._refuse("Stop the MPC first")
        if self.busy():
            return self._refuse("Busy with the last change: try again in a moment")
        self._start({"kind": "play", "song": n, "then": then, "tries": 0})
        L.param_op(P.POP_SET, PID_SONG, n, self._tag("pick"))
        return True

    def play(self):
        """Play the shown song from the start: choose it, open the MPC's SONG page, PLAY START. Only key presses, like
        you would do it, so this works with LIVE EDIT off too."""
        L, n = self.link, self.shown
        if not L.connected or L.lost:
            return self._refuse("The MPC isn't answering")
        if L.playing or L.recording:
            return self._refuse("The MPC is already playing: STOP first")
        if not self.song()["steps"]:
            return self._refuse(f"Song {n:02d} has no steps yet")
        if n != self.current:
            return self.select(n, then="play")
        if self.busy():
            return self._refuse("Busy with the last change: try again in a moment")
        self._start({"kind": "play", "song": n, "then": "play", "tries": 0})
        L.peek(EDIT_FIELD, 1, self._tag("field"))
        return True

    def _p_stop(self, why):
        self._job = None
        self.message.emit(why)
        self.failed.emit()
        self._end()

    def _p_wait(self, want):
        """Look at the MPC's page again in a moment (want = is the SONG page open?)."""
        j, gen = self._job, self._gen
        j["want"], j["tries"] = want, j["tries"] + 1
        if j["tries"] > self.PLAY_TRIES:
            return self._p_stop("The MPC's SONG page didn't open: press MODE + PAD 12, then PLAY START, on the MPC")
        QTimer.singleShot(self.PLAY_WAIT_MS, lambda: self.link.peek(POS, 4, f"song:{gen}:page")
                          if self._job is j and self._gen == gen else None)

    def _p_step(self, what, d):
        j, L = self._job, self.link
        if d.get("timeout"):
            return self._p_stop("The MPC didn't answer: nothing started")
        if what == "pick":
            if d.get("status", 3) != 0:
                return self._p_stop("The MPC didn't take the song: " + P.PARAM_STATUS.get(d.get("status"), "?"))
            self.current = j["song"]
            self.logged.emit(f"SONG → {j['song']:02d}")
            self.updated.emit()
            if j["then"] == "play":
                L.peek(EDIT_FIELD, 1, self._tag("field"))
            else:
                self._end()
        elif what == "field":
            j["field"] = d["bytes"][0]
            L.peek(POS, 4, self._tag("page0"))
        elif what == "page0":                                  # is the SONG page open, and on the right line?
            is_open = bool(d["bytes"][0])
            if j["field"] in PLAY_FIELDS:
                if is_open:
                    return self._go()
                L.select_mode(SONG_PAD)
                return self._p_wait(True)
            at = EDITS[j["field"]] if j["field"] < len(EDITS) else "another line"
            if not L.allow_writes:
                return self._p_stop(f"The MPC's SONG page is on '{at}', it doesn't play there: turn it to Song select "
                                    "(or switch LIVE EDIT on, then the app does it)")
            if is_open:                                        # leave the page first: it shows the line it opened with
                L.tap("SEQUENCE")
                self._p_wait(False)
            else:
                L.poke(EDIT_FIELD, [0], self._tag("line"))
        elif what == "line":
            L.select_mode(SONG_PAD)
            self._p_wait(True)
        elif what == "page":
            if bool(d["bytes"][0]) != j["want"]:
                return self._p_wait(j["want"])
            if j["want"]:
                self._go()
            else:
                L.poke(EDIT_FIELD, [0], self._tag("line"))

    def _go(self):
        n = self._job["song"]
        self.mode = True
        self.link.tap("PLAY_START")
        self.message.emit(f"Playing song {n:02d} from the start")
        self._end()

    # ---- replies
    def _on_reply(self, tag, d):
        _, gen, what, *off = tag.split(":")
        j = self._job
        if j is None or int(gen) != self._gen:
            return                                             # belongs to a job that was dropped
        if not d.get("timeout") and "bytes" in d and not d["bytes"]:
            d = {**d, "timeout": True}                         # an empty read = no answer
        if j["kind"] == "write":
            return self._w_step(what, off[0] if off else None, d)
        if j["kind"] == "play":
            return self._p_step(what, d)
        if d.get("timeout"):                                   # reading: just try again next time
            return self._end()
        if what == "cur":
            self.current = P.u16(d["bytes"], 0) or None
            for n in j["todo"]:
                self.link.peek(rec_addr(n), HEAD, self._tag(f"head:{n}"))
        elif what == "head":
            j["heads"][int(off[0])] = (P.cstr(d["bytes"], 0, NAME_LEN), bool(d["bytes"][USED]))
            if len(j["heads"]) == SONGS:
                self.heads = j["heads"]
                self._peek_rec(j["song"], "rec")
        elif what == "rec":
            rec = self._part(off[0], d)
            if rec is not None:
                if j["song"] == self.shown:
                    self.rec = rec
                self._end()
                self.updated.emit()
        elif what == "pos":
            b = d["bytes"]
            new = (bool(b[0]), b[2], b[3])
            if new != (self.mode, self.step, self.done_reps):
                self.mode, self.step, self.done_reps = new
                self.moved.emit()
            self.link.peek(CUR_SONG, 2, self._tag("pcur"))
        elif what == "pcur":
            cur = P.u16(d["bytes"], 0) or None
            if cur != self.current:
                self.current = cur
                self.updated.emit()
            if self.link.fast_reads() and not self.link.playing:
                self.link.hash(rec_addr(j["song"]), REC, self._tag("hash"))
            else:
                self._end()
        elif what == "hash":
            same = d.get("status") != 0 or j["song"] != self.shown or d["hash"] == P.fnv_hash(self.rec or b"")
            self._end()
            if not same:                                       # changed on the MPC's own SONG page
                self.refresh()
