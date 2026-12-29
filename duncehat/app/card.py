"""
card.py - LOAD and SAVE from the app: works the MPC's own LOAD / SAVE pages, and checks every step.

Nothing here writes into the MPC's memory (no POKE). It presses the same keys you would press, so the MPC's own OS does
the loading and saving, with all its own checks. What makes it safe: before each DO IT the app reads back from the MPC's
memory WHERE it is (page, file, the YES / NO choices) and stops when anything is not what it should be.

Seen on the real MPC (HW 2026-12-29, claude/load-save-findings-2026-12-29.md):
    'Load:Program    ' ' Fld:AMEN      >'      one page for LOAD and SAVE. Cursor 0 = Load / Save, 5 = the type,
                                               line 2 = the file. '>' = a folder you can enter (cursor right),
                                               '<' = you're inside one (cursor left = up)
    a program:   DO IT -> 'Load:With sample' 'Clear memory: NO' -> DO IT -> 'Replace same' 'sample: NO' -> DO IT = loads
    a sample:    DO IT -> 'Assign to pad  A' 'OF' (hit a pad, or none) -> DO IT = loads
    a sequence:  DO IT -> 'Load into' 'Sq:09-THE CRYPT' (the wheel changes the MPC's current sequence!) -> DO IT = loads
    everything:  'Save:Entire mem.' 'Autoload' -> DO IT -> 'Autoload folder' 'exists? Replace?' -> DO IT = saves.
                 The OS then DELETES the old Autoload folder first and writes the new one after that.

The file list of the page is in the MPC's memory (28 bytes per line), so the app can show a whole folder at once.

How the jobs are written: each one is a Python GENERATOR. `data = yield ("peek", address, n)` means "ask the MPC, and
come back here with the answer". Python freezes the function at the yield, the window keeps running, and when the reply
is in, _step() wakes the function up again right there. So a job reads like a simple list of steps, without blocking.
"""
import time

from PySide6.QtCore import QObject, QTimer, Signal

import lcdfont
import protocol as P
import seqread as S

PAGE = 0x88483F4C                      # u32: the page the MPC shows
MAIN = 0x88494C60                      # LOAD / SAVE itself; the pages behind its DO IT:
P_PROG, P_SAME, P_ASSIGN, P_SEQ = 0x88495274, 0x884952E4, 0x8849531C, 0x88495354
P_EXISTS, P_AUTOLOAD = 0x88495514, 0x88494D10
STATE = 0x881C3F58                     # u32 USB on, then bytes: Load / Save, load type, save type, Project / Autoload
CHOICES = 0x88495554                   # bytes: clear memory, program only, ?, replace same sample (0 = NO)
ASSIGN_PAD = 0x884956FC                # byte: 0 = no pad, 1..48 = A01..D12
COUNT, INDEX = 0x881D0296, 0x881D02EC  # u16: lines in the file list, the chosen one
ENTRIES, ENTRY = 0x881C9288, 28        # +0 name (17), +17 extension (4, "..." = a folder), +24 size
MAX_ENTRIES = 1024

LOAD, SAVE = 0, 1
PROGRAM, SAMPLE, SEQUENCE = 0, 1, 2
KINDS = {PROGRAM: ("program", "programs", ("PGM",)), SAMPLE: ("sample", "samples", ("WAV", "SND")),
         SEQUENCE: ("sequence", "sequences", ("SEQ", "MID"))}
SAVE_ENTIRE, AUTOLOAD = 5, 1
AT_FUNC, AT_TYPE, AT_FILE = 0, 5, 21   # cursor positions: 'Load', the type, the file
MAX_PROGS = 128


class CardError(Exception):
    """Stops a job; the text is for Rufus."""


def parse_entry(b):
    return {"name": P.cstr(b, 0, 17), "ext": P.cstr(b, 17, 4).upper(), "size": P.u32(b, 24)}


def is_folder(e):
    return e["ext"] == "..."


def lcd_text(codes):
    return "".join(lcdfont.char_for_code(c)[0] for c in codes)


class CardLink(QObject):
    """One job at a time. Signals: listed (a folder was read), progress (text), finished (ok, text), busy_changed."""
    listed = Signal()
    progress = Signal(str)
    finished = Signal(bool, str)
    logged = Signal(str)                # for HISTORY
    loaded = Signal(int, str)           # kind, name: something new is in the MPC's memory
    saved = Signal()                    # everything is on the card
    busy_changed = Signal()

    STEP_MS = 90                        # between looks at the MPC
    BURST = 8                           # wheel steps sent before looking again
    PAGE_WAIT = 4.0                     # s: a page has to show up within this
    LONG_MAX = 20 * 60                  # s: a big save can take minutes
    STUCK = 6.0                         # s: the MPC answers but stays on some other page = it shows an error

    def __init__(self, link, usb=None):
        super().__init__()
        self.link, self.usb = link, usb
        self.kind = PROGRAM
        self.path = []                  # folder names from the card's root
        self.entries = []               # the folder as last read: [{"name", "ext", "size"}, ...] in the MPC's order
        self.in_memory = set()          # program names in the MPC's memory (upper case)
        self._sig = None                # how the list in the MPC's memory looked when `path` was true
        self._job = None
        self._gen = 0
        self._cursor, self._lcd = -1, " " * 32
        self._silent = 0                # looks without an answer during the last long wait
        self._seen = []                 # LCD texts since the last long wait started
        link.display.connect(self._on_lcd)
        link.card_reply.connect(self._on_reply)

    # ---- what the window asks
    def busy(self):
        return self._job is not None

    def why_not(self):
        """None = the LOAD / SAVE pages may be used now, else the reason."""
        L = self.link
        if self._job:
            return "Busy with the card: one moment"
        if not L.connected or L.lost:
            return L.hold_text() or "The MPC isn't connected"
        if L.playing or L.recording:
            return "Stop the MPC first"
        if self.usb and self.usb.busy:
            return "The card is on its way over USB: one moment"
        if self.usb and self.usb.on:
            return "The card is on the PC now: click Card → MPC first"
        return None

    def browse(self, kind=None, path=None):
        """Read a folder. No path = the folder we're in."""
        kind = self.kind if kind is None else kind
        return self._start(self._j_browse(kind, list(self.path if path is None else path)))

    def enter(self, name):
        return self.browse(path=self.path + [name])

    def up(self):
        return self.browse(path=self.path[:-1])

    def load(self, items, pad=None):
        """items = entries of the folder shown, loaded one after another. pad 0..47: only for one sample."""
        return self._start(self._j_load(self.kind, list(self.path), [(e["name"], e["ext"]) for e in items], pad))

    def load_file(self, kind, path, name, ext):
        """One file, wherever we were (after a bounce)."""
        return self._start(self._j_load(kind, list(path), [(name, ext)], None))

    def save_autoload(self):
        return self._start(self._j_save())

    # ---- running a job
    def _start(self, gen):
        why = self.why_not()
        if why:
            gen.close()
            self.finished.emit(False, why)
            return False
        self._gen += 1
        self._job = gen
        self.link.card_job = True
        self.busy_changed.emit()
        self._step(None)
        return True

    def _step(self, value, error=None):
        """Wake the job up with an answer (or an error) and do what it asks for next."""
        try:
            want = self._job.throw(error) if error else self._job.send(value)
        except StopIteration as end:
            return self._end(True, end.value or "")
        except CardError as err:
            return self._end(False, str(err))
        gen = self._gen
        if want[0] == "peek":
            self.link.peek(want[1], want[2], f"card:{gen}")
        else:                                              # ("sleep", ms)
            QTimer.singleShot(want[1], lambda: self._step(None) if self._job and self._gen == gen else None)

    def _on_reply(self, tag, d):
        if self._job is None or tag != f"card:{self._gen}":
            return
        b = d.get("bytes")
        if d.get("timeout") or not b:
            self._step(None, CardError("The MPC didn't answer"))
        else:
            self._step(bytes(b))

    def _end(self, ok, text):
        self._job = None
        self.link.card_job = False
        self._long(None)
        if text:
            self.finished.emit(ok, text)
        self.busy_changed.emit()

    def _on_lcd(self, codes, cursor):
        self._cursor, text = cursor, lcd_text(codes)
        if text != self._lcd:
            self._lcd = text
            self._seen.append(text)

    def _long(self, what):
        """The MPC is loading / saving and can't answer: the app keeps quiet and doesn't raise the alarm."""
        if what != self.link.card_busy:
            self.link.set_card_busy(what)

    # ---- small steps (each one is used with `yield from`)
    def _peek(self, addr, n):
        out = b""
        while len(out) < n:
            out += yield ("peek", addr + len(out), min(self.link.peek_max, n - len(out)))
        return out

    def _page(self):
        return P.u32((yield from self._peek(PAGE, 4)), 0)

    def _state(self):
        """(Load / Save, load type, save type, Project / Autoload)"""
        b = yield from self._peek(STATE, 8)
        if P.u32(b, 0):
            raise CardError("The card is on the PC (USB): give it back first")
        return tuple(b[4:8])

    def _until_page(self, want, what):
        end = time.time() + self.PAGE_WAIT
        page = None
        while time.time() < end:
            yield ("sleep", self.STEP_MS)
            page = yield from self._page()
            if page == want:
                yield ("sleep", self.STEP_MS)              # its DO IT / CANCEL lights come on right after
                return
        yield from self._back()
        raise CardError(f"{what} didn't open. The MPC shows: {self._line()}")

    def _line(self):
        return " / ".join(t.strip() for t in (self._lcd[:16], self._lcd[16:]) if t.strip()) or "(nothing)"

    def _back(self):
        """CANCEL until the LOAD / SAVE page itself is back (never DO IT)."""
        for _ in range(5):
            if (yield from self._page()) == MAIN:
                return
            self.link.tap("FULL_LEVEL")                    # = CANCEL on these pages
            yield ("sleep", 250)

    def _doit(self):
        if self.link.wipe_reason:                          # must never happen: the choices are checked before this
            yield from self._back()
            raise CardError(f"Stopped: the MPC shows '{self.link.wipe_reason}'")
        self.link.tap("LEVELS_12")                         # = DO IT on these pages

    def _press(self, key, moved):
        """A cursor key, then wait until moved(cursor) is true (the cursor comes with the LCD)."""
        self.link.tap(key)
        end = time.time() + 0.8
        while time.time() < end:
            yield ("sleep", 40)
            if moved(self._cursor):
                return True
        return False

    def _home(self):
        """Cursor on 'Load' / 'Save'. ◀ only from the type field: on the file line ◀ means one folder up."""
        for _ in range(10):
            if self._cursor == AT_FUNC:
                return
            if self._cursor == AT_TYPE:
                yield from self._press("CURSOR_LEFT", lambda c: c == AT_FUNC)
            else:
                yield from self._press("CURSOR_UP", lambda c: c in (AT_FUNC, AT_TYPE))
        raise CardError(f"Couldn't get the MPC's cursor to the first line. It shows: {self._line()}")

    def _turn_to(self, which, want):
        """DATA wheel, one click at a time, until byte `which` of the page's state is `want`."""
        for _ in range(16):
            now = (yield from self._state())[which]
            if now == want:
                return
            self.link.wheel_steps(1 if want > now else -1)
            yield ("sleep", self.STEP_MS)
        raise CardError(f"The MPC's page didn't follow the wheel. It shows: {self._line()}")

    def _open(self, func, which, typ):
        """The LOAD / SAVE page on this function + type, cursor on line 2."""
        if (yield from self._page()) != MAIN:
            self.link.select_mode(1 if func == LOAD else 2)      # MODE + PAD 2 / 3
            self.link.sent.emit("MODE + PAD 2 (LOAD)" if func == LOAD else "MODE + PAD 3 (SAVE)")
            yield from self._until_page(MAIN, "The LOAD / SAVE page")
        yield ("sleep", 150)
        yield from self._home()
        yield from self._turn_to(0, func)
        if not (yield from self._press("CURSOR_RIGHT", lambda c: c == AT_TYPE)):
            raise CardError(f"The MPC's cursor didn't move. It shows: {self._line()}")
        yield from self._turn_to(which, typ)
        yield from self._press("CURSOR_DOWN", lambda c: c not in (AT_FUNC, AT_TYPE))
        if self._cursor in (AT_FUNC, AT_TYPE):
            raise CardError(f"The MPC's cursor didn't get to the second line. It shows: {self._line()}")

    # ---- the file list
    def _signature(self):
        n = P.u16((yield from self._peek(COUNT, 2)), 0)
        head = (yield from self._peek(ENTRIES, 2 * ENTRY)) if n else b""
        return n, head[:ENTRY * min(n, 2)]

    def _settled(self):
        """After a folder change: the list is read from the card, wait until it stands still."""
        yield ("sleep", 250)
        last, end = None, time.time() + 8
        while time.time() < end:
            try:
                now = yield from self._signature()
            except CardError:                              # (busy with the card for a moment)
                now = None
            if now is not None and now == last:
                return now
            last = now
            yield ("sleep", 120)
        raise CardError("The MPC's file list doesn't stand still")

    def _read_list(self):
        n = min(P.u16((yield from self._peek(COUNT, 2)), 0), MAX_ENTRIES)
        raw = (yield from self._peek(ENTRIES, n * ENTRY)) if n else b""
        return [parse_entry(raw[k * ENTRY:(k + 1) * ENTRY]) for k in range(n)]

    def _inside(self):
        """Are we inside a folder? Only the LCD tells ('<' in front of the file), and it can lag behind (a popup, the
        USB text). So first wait until it shows the same file as the MPC's memory."""
        end = time.time() + 4
        while time.time() < end:
            n = P.u16((yield from self._peek(COUNT, 2)), 0)
            name = ""
            if n:
                i = P.u16((yield from self._peek(INDEX, 2)), 0)
                name = parse_entry((yield from self._peek(ENTRIES + i * ENTRY, ENTRY)))["name"][:6]
            if self._lcd.startswith("Load:") and self._lcd[21:21 + len(name)] == name:
                return self._lcd[16] == "<"
            yield ("sleep", 100)
        raise CardError(f"The MPC's screen and its file list don't agree. It shows: {self._line()}")

    def _select(self, i):
        """Turn the wheel until line i of the file list is the chosen one."""
        now = P.u16((yield from self._peek(INDEX, 2)), 0)
        stuck = 0
        while now != i:
            # one message = one line, whatever number it carries (HW 2026-12-29): so a burst of single steps, then
            # look where it is. Steps that got lost, or came late, are put right in the next round
            self.link.wheel_steps(max(-self.BURST, min(self.BURST, i - now)))
            yield ("sleep", self.STEP_MS + 15 * min(self.BURST, abs(i - now)))
            st = yield from self._state()
            if st[:2] != (LOAD, self.kind):
                raise CardError(f"The wheel moved another field on the MPC. It shows: {self._line()}")
            new = P.u16((yield from self._peek(INDEX, 2)), 0)
            stuck = stuck + 1 if new == now else 0
            if stuck > 8:
                raise CardError(f"The MPC's file list doesn't move. It shows: {self._line()}")
            now = new

    def _go(self, kind, path):
        """The LOAD page, this type, this folder. Quick when we're there already."""
        there = False
        if self._sig and (yield from self._page()) == MAIN:
            st = yield from self._state()
            there = (st[:2] == (LOAD, kind) and self._cursor == AT_FILE       # (exactly there: -1 = not known)
                     and (yield from self._signature()) == self._sig)
        if not there:
            self.kind, self._sig = kind, None
            yield from self._open(LOAD, 1, kind)
            yield from self._settled()
            for _ in range(12):                            # up to the root: '<' in front of the file = inside a folder
                if not (yield from self._inside()):
                    break
                self.link.tap("CURSOR_LEFT")
                yield from self._settled()
            else:
                raise CardError("Couldn't get to the top folder of the card")
            self.path = []
        while self.path != path[:len(self.path)]:          # up to where the two paths meet, then down
            before = yield from self._signature()
            self.link.tap("CURSOR_LEFT")
            if (yield from self._settled()) == before:
                self._sig = None
                raise CardError(f"The MPC didn't leave the folder. It shows: {self._line()}")
            self.path = self.path[:-1]
        while len(self.path) < len(path):
            name = path[len(self.path)]
            rows = yield from self._read_list()
            i = next((k for k, e in enumerate(rows) if is_folder(e) and e["name"].upper() == name.upper()), None)
            if i is None:
                self._sig = None
                raise CardError(f"The card has no folder {'/'.join(path[:len(self.path) + 1])}")
            yield from self._select(i)
            self.link.tap("CURSOR_RIGHT")
            yield from self._settled()
            self.path = self.path + [rows[i]["name"]]
        self._sig = yield from self._signature()

    def _programs(self):
        """Names of the programs in the MPC's memory (stops after two empty slots, like the rest of the app)."""
        names, empty, i = set(), 0, 0
        while i < MAX_PROGS and empty < 2:
            name = P.cstr((yield from self._peek(P.PROG_BASE + i * P.PROG_STRIDE + 4, 16)), 0, 16).strip()
            empty = 0 if name else empty + 1
            if name:
                names.add(name.upper())
            i += 1
        self.in_memory = names
        return names

    def _j_browse(self, kind, path):
        self.progress.emit("Reading the card…")
        yield from self._go(kind, path)
        self.entries = yield from self._read_list()
        if kind == PROGRAM:
            yield from self._programs()
        self.listed.emit()
        return ""

    # ---- the wait while the MPC reads / writes the card
    def _work(self, what, start_page):
        """After the last DO IT. Returns the page the MPC ends on: MAIN = done, P_EXISTS = it asks something."""
        self._seen, self._silent = [], 0
        self._long(what)
        t0, odd = time.time(), None
        try:
            while time.time() - t0 < self.LONG_MAX:
                yield ("sleep", 400)
                self.progress.emit(f"The MPC is {what}… {int(time.time() - t0)} s")
                try:
                    page = yield from self._page()
                except CardError:                          # no answer = still at it
                    odd, self._silent = None, self._silent + 1
                    continue
                if what == "saving" and page == MAIN and not self._silent and time.time() - t0 < 3:
                    continue                               # (it only starts writing in a moment)
                if page == MAIN or (page == P_EXISTS and start_page != P_EXISTS):
                    return page
                odd = odd or time.time()                   # it answers, but is somewhere else
                if time.time() - odd > self.STUCK:
                    line = self._line()
                    self._long(None)
                    yield from self._back()
                    raise CardError(f"The MPC stopped with: {line}")
            raise CardError(f"The MPC is still {what} after {self.LONG_MAX // 60} minutes. Look at its screen")
        finally:
            self._long(None)

    def _errors(self):
        """Error popups that passed by on the LCD while the MPC worked."""
        bad = ("insufficient", "error", "unknownfile", "notfound", "nomemorycard", "wrongcard", "isfull", "toomany",
               "notready", "invalid", "toobig", "cardchanged", "directoryfull")
        for t in self._seen:
            if any(k in "".join(t.lower().split()) for k in bad):
                return " ".join(t.split())
        return None

    # ---- LOAD
    def _j_load(self, kind, path, files, pad):
        done, skipped = [], []
        what = KINDS[kind][0]
        for k, (name, ext) in enumerate(files):
            left = f" ({k + 1} of {len(files)})" if len(files) > 1 else ""
            self.progress.emit(f"Loading {name}{left}…")
            try:
                note = yield from self._load_one(kind, path, name, ext, pad)
            except CardError as err:
                if done:
                    raise CardError(f"Loaded {', '.join(done)}. Then {name}: {err}") from None
                raise CardError(f"{name}: {err}") from None
            if note is None:
                skipped.append(name)
            else:
                done.append(name + note)
                self.logged.emit(f"LOAD {what} {name}{note}")
                self.loaded.emit(kind, name)
        if kind == PROGRAM:
            yield from self._programs()
        self.listed.emit()
        text = f"Loaded {', '.join(done)}" if done else ""
        if skipped:
            text += (" · " if text else "") + f"{', '.join(skipped)}: already in the MPC's memory, left alone"
        if not done:
            raise CardError(text)
        return text

    def _load_one(self, kind, path, name, ext, pad):
        """Returns a note for the message, or None when that name is in the MPC's memory already (nothing loaded)."""
        if kind == PROGRAM and name.upper() in (yield from self._programs()):
            return None
        yield from self._go(kind, path)
        rows = yield from self._read_list()
        i = next((k for k, e in enumerate(rows) if e["name"].upper() == name.upper() and e["ext"] == ext), None)
        if i is None:
            raise CardError(f"not in {'/'.join(path) or 'the top folder'} on the card")
        yield from self._select(i)
        # last look before DO IT: right page, right type, right file
        got = parse_entry((yield from self._peek(ENTRIES + i * ENTRY, ENTRY)))
        ok = ((yield from self._page()) == MAIN and (yield from self._state())[:2] == (LOAD, kind)
              and P.u16((yield from self._peek(INDEX, 2)), 0) == i and (got["name"], got["ext"]) == (rows[i]["name"], ext))
        if not ok:
            raise CardError(f"the MPC is not on that file. It shows: {self._line()}")
        yield from self._doit()
        return (yield from {PROGRAM: self._ask_program, SAMPLE: self._ask_sample, SEQUENCE: self._ask_sequence}[kind](
            name, pad))

    def _ask_program(self, name, _pad):
        yield from self._until_page(P_PROG, "'Load: With sample'")
        c = yield from self._peek(CHOICES, 4)
        if c[0] or c[1]:                                   # Clear memory: YES would wipe everything, MIDI Screen too
            yield from self._back()
            raise CardError("stopped: the MPC is not on 'With sample' + 'Clear memory: NO'")
        yield from self._doit()
        yield from self._until_page(P_SAME, "'Replace same sample'")
        c = yield from self._peek(CHOICES, 4)
        if c[0] or c[3]:
            yield from self._back()
            raise CardError("stopped: the MPC is not on 'Replace same sample: NO'")
        before = yield from self._peek(P.PROG_IDX, 2)
        yield from self._doit()
        if (yield from self._work("loading", P_SAME)) == P_EXISTS:
            yield from self._back()                        # a program with that name: never replace it
            return None
        err = self._errors()
        if name.upper()[:16] not in (yield from self._programs()):
            raise CardError(f"didn't get into the memory. The MPC said: {err or self._line()}")
        if err:
            raise CardError(f"loaded, but the MPC said: {err}. Some samples may be missing")
        moved = (yield from self._peek(P.PROG_IDX, 2)) != before
        return " (the MPC switched its current track to it)" if moved else ""

    def _ask_sample(self, name, pad):
        yield from self._until_page(P_ASSIGN, "'Assign to pad'")
        want = 0 if pad is None else pad + 1
        for _ in range(3):
            if (yield from self._peek(ASSIGN_PAD, 1))[0] == want:
                break
            if pad is not None:
                self.link.tap("BANK_" + "ABCD"[pad // 12])
                yield ("sleep", 150)
                self.link.pad_event(pad % 12)
                yield ("sleep", 200)
        else:
            yield from self._back()
            raise CardError("the MPC didn't take the pad, nothing loaded")
        yield from self._doit()
        if (yield from self._work("loading", P_ASSIGN)) == P_EXISTS:
            yield from self._back()                        # that sample name is in memory: never replace it
            return None
        err = self._errors()
        if err:
            raise CardError(f"the MPC said: {err}")
        return f" on pad {'ABCD'[pad // 12]}{pad % 12 + 1:02d}" if pad is not None else ""

    def _ask_sequence(self, name, _pad):
        """Always into an unused number. The wheel on this page IS the MPC's current sequence."""
        yield from self._until_page(P_SEQ, "'Load into Sq'")

        def look():
            n = P.u16((yield from self._peek(P.CUR_SEQ, 2)), 0)
            return n, P.u32((yield from self._peek(S.CURSEQ, 4)), 0) == P.SEQ_DUMMY

        start = n = (yield from look())[0]
        free = (yield from look())[1]
        way = 1
        for _ in range(250):
            if free:
                break
            if n >= 99:
                way = -1
            if way < 0 and n <= 1:
                break
            self.link.wheel_steps(way)
            yield ("sleep", self.STEP_MS)
            n, free = yield from look()
        yield ("sleep", 150)
        if not free or not (yield from look())[1]:
            yield from self._back()
            raise CardError(f"no unused sequence number found, nothing loaded (it was on {start:02d})")
        yield from self._doit()
        yield from self._work("loading", P_SEQ)
        err = self._errors()
        if err:
            raise CardError(f"the MPC said: {err}")
        now, still_empty = yield from look()
        if still_empty:
            raise CardError(f"didn't get into the memory. The MPC shows: {self._line()}")
        return f" into sequence {now:02d}"

    # ---- SAVE
    def _j_save(self):
        self.progress.emit("Opening SAVE on the MPC…")
        self._sig = None                                   # the card's folders change: read them again after this
        yield from self._open(SAVE, 2, SAVE_ENTIRE)
        yield from self._turn_to(3, AUTOLOAD)
        if (yield from self._page()) != MAIN:
            raise CardError(f"The MPC isn't on its SAVE page. It shows: {self._line()}")
        st = yield from self._state()
        if (st[0], st[2], st[3]) != (SAVE, SAVE_ENTIRE, AUTOLOAD):
            raise CardError(f"The MPC isn't on 'Entire mem. / Autoload'. It shows: {self._line()}")
        yield from self._doit()
        # an Autoload folder on the card: it asks first. No such folder: it starts saving right away (no answers then)
        end = time.time() + self.PAGE_WAIT
        while time.time() < end:
            yield ("sleep", self.STEP_MS)
            try:
                page = yield from self._page()
            except CardError:
                break
            if page == P_AUTOLOAD:
                yield ("sleep", 2 * self.STEP_MS)
                yield from self._doit()
                break
        yield from self._work("saving", P_AUTOLOAD)
        err = self._errors()
        if err:
            raise CardError(f"The save did NOT finish: the MPC said {err}")
        # proof that it wrote: it said so on its screen, or it was too busy with the card to answer
        said = any(k in "".join(t.lower().split()) for t in self._seen for k in ("saved", "saving"))
        if not said and not self._silent:
            raise CardError(f"I can't tell if the MPC saved: look at its screen ({self._line()})")
        self.logged.emit("SAVE everything to Autoload")
        self.saved.emit()
        return "Saved: everything is in the Autoload folder on the card"
