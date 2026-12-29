"""
vcard.py - the virtual MPC's LOAD / SAVE pages and a small pretend card, for --demo and the tests (card.py uses them).

Page addresses, bytes, LCD texts and cursor positions are the ones seen on the real MPC (HW 2026-12-29). A guess: the
popup texts after a load / save.
"""
import struct
import time

import card as CD
import protocol as P

LTYPES = ["Program", "Sample", "Sequence", "All sq&song", "Project", "Folder"]
STYPES = ["Program", "Sample", "Sequence", "All sq&song", "All pg&smpl", "Entire mem.", "To internal"]
FILTER = [("PGM",), ("WAV", "SND"), ("SEQ", "MID"), ("ALL",), ("PRJ",), ()]
OTHER_PAGE = 0x8848FE3C
FILE_AT = 21                              # cursor on the file line


def demo_tree():
    """A folder = a dict; a file = its size in bytes."""
    pgm = 10756
    return {
        "AMEN": {"AMEN.PGM": pgm, "SUB.PGM": pgm, "RESESE.PGM": pgm, "AMENCORE.MID": 1247,
                 **{f"AMEN_{k:02d}.WAV": 44100 + 900 * k for k in range(1, 41)}},
        "Autoload": {"Demo_Kit.PGM": pgm, "ALL SQS&SON.ALL": 90000},
        "KITS": {"OLD": {"DUSTY.PGM": pgm}, "BOOMBAP.PGM": pgm},
        "MIDISCR.WAV": 16864, "KICK_01.WAV": 12000, "NEWSNARE.WAV": 9000, "MPC500.BIN": 500000,
    }


class FakeCard:
    def __init__(self, mpc):
        self.mpc = mpc
        self.tree = demo_tree()
        self.folder = []                  # where the page is
        self.func, self.ltype, self.stype, self.proj = 0, 0, 0, 0
        self.idx, self.cursor = 0, 0
        self.page = CD.MAIN
        self.choices = bytearray(4)       # clear memory, program only, ?, replace same sample
        self.pad = 0
        self.deaf_until = 0.0
        self.work_time = 0.5              # how long a load / save keeps the MPC busy
        self.popup = None                 # tests: the next load / save ends with this popup text instead
        self.after = None                 # what happens when the work is done
        self.done = []                    # ("load", name, ...) / ("save", "Autoload")
        self.wiped = 0                    # tests: DO IT on a Clear memory: YES screen
        self.wheel_max = 1                # one wheel message moves a field one step, whatever number it carries
        self.file_cursor = FILE_AT

    # ---- the file list
    def here(self):
        d = self.tree
        for name in self.folder:
            d = d[name]
        return d

    def rows(self):
        """[(name, ext, size)]: folders first, then the files this type shows."""
        d = self.here()
        out = [(n, "...", 0) for n, v in d.items() if isinstance(v, dict)]
        want = FILTER[self.ltype]
        for n, v in d.items():
            if not isinstance(v, dict):
                stem, ext = n.rsplit(".", 1)
                if ext in want:
                    out.append((stem, ext, v))
        return out

    # ---- the page
    def open(self, which):
        self.func, self.cursor, self.page = int(which == "SAVE"), 0, CD.MAIN
        self.ltype = self.stype = self.proj = self.idx = 0

    def deaf(self):
        if time.perf_counter() < self.deaf_until:
            return True
        if self.after:
            job, self.after = self.after, None
            job()
        return False

    def _work(self, job):
        self.deaf_until = time.perf_counter() + self.work_time
        self.after = job

    def peek(self, addr, n):
        if addr == CD.PAGE:
            on = self.mpc.page in ("LOAD", "SAVE")
            return list(struct.pack("<I", self.page if on else OTHER_PAGE))[:n]
        if addr == CD.STATE:
            return ([int(self.mpc.usb_on), 0, 0, 0, self.func, self.ltype, self.stype, self.proj] + [0] * n)[:n]
        if addr == CD.CHOICES:
            return (list(self.choices) + [0] * n)[:n]
        if addr == CD.ASSIGN_PAD:
            return [self.pad]
        if addr == CD.COUNT:
            return list(struct.pack("<H", len(self.rows())))[:n]
        if addr == CD.INDEX:
            return list(struct.pack("<H", self.idx))[:n]
        if CD.ENTRIES <= addr < CD.ENTRIES + CD.ENTRY * CD.MAX_ENTRIES:
            raw = b"".join(a.encode()[:16].ljust(17, b"\0") + e.encode().ljust(7, b"\0") + struct.pack("<I", z)
                           for a, e, z in self.rows())
            off = addr - CD.ENTRIES
            return (list(raw[off:off + n]) + [0] * n)[:n]
        return None

    def text(self):
        if self.mpc.usb_on:
            return f"{'USB :':<16}{'USB<===>MPC500':<16}", 0
        if self.page == CD.P_PROG:
            return ("Load:Prog only  " if self.choices[1] else "Load:With sample") + \
                "Clear memory:" + ("YES" if self.choices[0] else " NO"), 5
        if self.page == CD.P_SAME:
            return "Replace same    sample: " + ("YES     " if self.choices[3] else "NO      "), 24
        if self.page == CD.P_ASSIGN:
            pad = f"{'ABCD'[(self.pad - 1) // 12]}{(self.pad - 1) % 12 + 1}" if self.pad else "OF"
            return f"Assign to pad  {'ABCD'[self.mpc.bank]}{pad:<16}", 15
        if self.page == CD.P_SEQ:
            name = "(unused)" if self.mpc.seq_dummy else f"Sequence{self.mpc.seq_num:02d}"
            return f"{'Load into':<16}" + f"Sq:{self.mpc.seq_num:02d}-{name}"[:16].ljust(16), 20
        if self.page == CD.P_EXISTS:
            return f"{'File exists':<16}{'Replace':<16}", 16
        if self.page == CD.P_AUTOLOAD:
            return f"{'Autoload folder':<16}{'exists? Replace?':<16}", -1
        if self.func == 1:
            line = ["Item:Demo_Kit", "Item:KICK_01", "Sq:01-Sequence01", "", "", ["Project", "Autoload"][self.proj],
                    ""][self.stype]
            return f"Save:{STYPES[self.stype]:<11}{line:<16}", self.cursor
        rows = self.rows()
        up = "<" if self.folder else " "
        if not rows:
            return f"Load:{LTYPES[self.ltype]:<11}{up}{'No file':<15}", self.cursor
        name, ext, _ = rows[self.idx]
        fld = ext == "..."
        return f"Load:{LTYPES[self.ltype]:<11}{up}{'Fld' if fld else 'Fil'}:{name[:10]:<10}{'>' if fld else ' '}", self.cursor

    # ---- keys. True = handled here
    def on_event(self, typ, code, data):
        m = self.mpc
        if m.usb_on:
            return False
        if typ == P.EV_WHEEL:
            self._wheel(data - (1 << 32) if data & 0x80000000 else data)
            return True
        if typ == P.EV_PAD:
            if self.page == CD.P_ASSIGN and data:
                self.pad = m.bank * 12 + code + 1
                return True
            return False
        if typ != P.EV_PRESS:
            return False
        if code == P.KEY_DOIT:
            self._doit()
            return True
        if code == P.KEY_CANCEL and self.page != CD.MAIN:
            self.page = {CD.P_SAME: CD.P_PROG, CD.P_EXISTS: CD.P_SAME}.get(self.page, CD.MAIN)
            return True
        name = P.KEY_NAME.get(code)
        if name in ("CURSOR_UP", "CURSOR_DOWN", "CURSOR_LEFT", "CURSOR_RIGHT") and self.page == CD.MAIN:
            self._cursor_key(name)
            return True
        return False

    def _cursor_key(self, name):
        top = self.cursor in (0, 5)
        if name == "CURSOR_UP":
            self.cursor = self.cursor if top else 5
        elif name == "CURSOR_DOWN":
            self.cursor = self.file_cursor if top else self.cursor
        elif top:
            self.cursor = 0 if name == "CURSOR_LEFT" else 5
        elif self.func == 0:
            rows = self.rows()
            if name == "CURSOR_LEFT" and self.folder:
                self.folder, self.idx = self.folder[:-1], 0
            elif name == "CURSOR_RIGHT" and rows and rows[self.idx][1] == "...":
                self.folder, self.idx = self.folder + [rows[self.idx][0]], 0

    def _wheel(self, d):
        step = lambda v, lo, hi: max(lo, min(hi, v + max(-self.wheel_max, min(self.wheel_max, d))))
        if self.page == CD.P_SEQ:
            self.mpc._select(step(self.mpc.seq_num, 1, 99))        # like the real one: the CURRENT sequence moves
        elif self.page != CD.MAIN:
            pass
        elif self.cursor == 0:
            self.func, self.idx = step(self.func, 0, 1), 0
        elif self.cursor == 5:
            if self.func:
                self.stype = step(self.stype, 0, 6)
            else:
                self.ltype, self.idx = step(self.ltype, 0, 5), 0
        elif self.func == 0:
            self.idx = step(self.idx, 0, max(0, len(self.rows()) - 1))
        elif self.stype == 5:
            self.proj = step(self.proj, 0, 1)

    # ---- DO IT
    def _finish(self, job):
        def end():
            self.page = CD.MAIN
            if self.popup:
                self.mpc.flash(self.popup)
                self.popup = None
            else:
                job()
            self.mpc.screen(force=True)
        self._work(end)

    def _programs(self):
        pr = self.mpc.prog
        return [bytes(pr[k + 4:k + 20]).split(b"\0")[0].decode() for k in range(0, len(pr), P.PROG_STRIDE)]

    def _doit(self):
        m = self.mpc
        if self.page == CD.P_AUTOLOAD:
            def save():
                self.tree["Autoload"] = {"ALL SQS&SON.ALL": 91000, **{f"{n}.PGM": 10756 for n in self._programs()}}
                self.done.append(("save", "Autoload"))
                m.flash("Files Saved!!")
            return self._finish(save)
        if self.func == 1:
            if self.stype == 5 and self.proj == 1:
                self.page = CD.P_AUTOLOAD if "Autoload" in self.tree else CD.MAIN
                if self.page == CD.MAIN:
                    self.page = CD.P_AUTOLOAD
                    self._doit()
                    self.page = CD.MAIN
            return
        rows = self.rows()
        if not rows or rows[self.idx][1] == "...":
            return
        name, ext, size = rows[self.idx]
        if self.page == CD.MAIN:
            self.choices[:] = bytes(4)
            if self.ltype == 1:
                self.pad = 0
            self.page = [CD.P_PROG, CD.P_ASSIGN, CD.P_SEQ][self.ltype] if self.ltype < 3 else CD.MAIN
        elif self.page == CD.P_PROG:
            if self.choices[0]:
                self.wiped += 1
            self.page = CD.P_SAME
        elif self.page == CD.P_SAME:
            if name in self._programs():
                self.page = CD.P_EXISTS
                return
            self._finish(lambda: (m.add_program(name, P.DEFAULT_NOTES), self.done.append(("load", name))))
        elif self.page == CD.P_ASSIGN:
            if m.sample_header(name)[0]:
                self.page = CD.P_EXISTS
                return
            pad = self.pad

            def smp():
                m.add_sample(name, size // 2)
                if pad:
                    o = 0x18 + (pad - 1) * 0xA4
                    m.prog[o:o + 16] = name.encode()[:16].ljust(16, b"\0")
                    m.pad_names[pad - 1] = name
                    m.publish_views()
                self.done.append(("load", name, pad))
            self._finish(smp)
        elif self.page == CD.P_SEQ:
            def seq():
                num, over = m.seq_num, not m.seq_dummy
                self.done.append(("load", name, num, "OVER" if over else "new"))
                if not over:
                    b = [P.OPEN500, P.SEQ_OP, 1, P.OP_NEW, num, 1, num]
                    m.seq_op(b + [P.chk(b, 1, 7)])
            self._finish(seq)
        elif self.page == CD.P_EXISTS:
            self.done.append(("REPLACED", name))          # card.py must never get here
            self.page = CD.MAIN
