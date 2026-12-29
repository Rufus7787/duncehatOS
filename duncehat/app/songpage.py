"""
songpage.py - the SONG tab: the MPC's SONG mode (MODE + PAD 12) as a list you can see whole.

    left      the 20 songs (● = the MPC's current song). Click = look at it, the MPC stays where it is
    middle    the steps of that song: sequence, repeats, bars, time. Under it: change the chosen step, move, remove
    right     the MPC's sequences: double-click = add it to the end of the song

All bytes and checks are in song.py (SongLink); this file only draws and asks. Every change goes straight into the MPC's
memory (LIVE EDIT on, MPC stopped) and is one row in HISTORY, so Ctrl+Z takes it back.
"""
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut, QValidator
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import song as SG
from seqlist import grey_out, popup
from spin import SpinBox
from theme import C

POLL_MS = 700                     # position + changes on the MPC, while the page is open
WRITE_WAIT_MS = 500               # arrows / wheel on Repeats: written once you stop (Enter = at once)
KEEP = "· SAVE ALL SEQS & SONGS on the MPC keeps songs"


class RepeatsBox(SpinBox):
    """-1 shows as HOLD and 0 as STOP, like the MPC means them."""

    def __init__(self):
        super().__init__()
        self.setRange(SG.HOLD, SG.REP_MAX)
        self.setKeyboardTracking(False)          # typing: written on Enter, not per digit
        self.setMinimumWidth(90)
        self.setToolTip("1–99 times\n0 = STOP: the song stops at this step\n"
                        "-1 = HOLD: the sequence repeats until you press STEP > on the MPC")

    def textFromValue(self, v):
        return "HOLD" if v == SG.HOLD else "STOP" if v == SG.STOP else str(v)

    def valueFromText(self, t):
        t = t.strip().upper()
        return SG.HOLD if t == "HOLD" else SG.STOP if t == "STOP" else super().valueFromText(t)

    def validate(self, t, pos):
        """Qt asks this after every key. "H" on its own isn't a value yet, but it can become HOLD: Intermediate = keep
        typing. (Invalid = Qt refuses the key: that's why you couldn't type HOLD at all, HW 2026-12-29.)"""
        w = t.strip().upper()
        if w in ("HOLD", "STOP"):
            return QValidator.State.Acceptable, t, pos
        if w and ("HOLD".startswith(w) or "STOP".startswith(w)):
            return QValidator.State.Intermediate, t, pos
        return super().validate(t, pos)


def clock(secs):
    s = round(secs)
    return f"{s // 60}:{s % 60:02d}"


class SongPage(QWidget):
    message = Signal(str)

    def __init__(self, link, songs, seqs, parent=None):
        """songs = SongLink; seqs = the sequence list SEQ + TRACK already has (seqlist.SeqList): names, bars, tempo."""
        super().__init__(parent)
        self.link, self.sl, self.seqs = link, songs, seqs
        self._filling = False                # True while showing the MPC's values (no echo writes)
        self._row = 0                        # the chosen step
        self._want_row = None                # ... after the next write lands
        self._queue = []                     # what you clicked while the last change was still going to the MPC
        self._menu_for = None                # right-clicked song whose menu opens as soon as it's read

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 16, 10)
        top = QHBoxLayout()
        title = QLabel("SONG")
        title.setStyleSheet(f"font-size: 16px; font-weight: 900; color: {C['accent']}; letter-spacing: 1px;")
        top.addWidget(title)
        top.addSpacing(18)
        top.addWidget(QLabel("Name"))
        self.name = QLineEdit()
        self.name.setObjectName("song:name")
        self.name.setMaxLength(SG.NAME_MAX)
        self.name.setFixedWidth(130)
        self.name.editingFinished.connect(self._rename)
        top.addWidget(self.name)
        top.addSpacing(12)
        self.play_btn = QPushButton("▶  Play song")
        self.play_btn.setObjectName("song:play")
        self.play_btn.setToolTip("Opens the MPC's SONG page and plays this song from the start")
        self.play_btn.clicked.connect(self._play)
        top.addWidget(self.play_btn)
        self.total = QLabel("")
        self.total.setStyleSheet("font-weight: bold;")
        self.total.setToolTip("Counted as 4/4, with every sequence at its own tempo")
        top.addSpacing(12)
        top.addWidget(self.total)
        top.addSpacing(12)
        self.state = QLabel("")
        self.state.setStyleSheet(f"color: {C['text_dim']};")
        top.addWidget(self.state, 1)
        self.again = QPushButton("Read again")
        self.again.clicked.connect(self._read)
        top.addWidget(self.again)
        root.addLayout(top)

        cols = QHBoxLayout()
        cols.setSpacing(14)
        self.songs = self._tree(["#", "Song"], 1)
        self.songs.setObjectName("song:songs")
        self.songs.setToolTip("Click = look at this song (the MPC stays where it is). ● = the MPC's current song.\n"
                              "Right-click: copy, delete, make it the MPC's current song")
        self.songs.itemClicked.connect(lambda it, _c: self._show(it.data(0, Qt.UserRole)))
        self.songs.customContextMenuRequested.connect(self._song_menu)
        cols.addWidget(self._box("SONGS", self.songs), 2)

        self.steps = self._tree(["Step", "Sequence", "Repeats", "Bars", "Starts at"], 1)
        self.steps.setObjectName("song:steps")
        self.steps.currentItemChanged.connect(lambda it, _old: self._pick(it))
        self.steps.customContextMenuRequested.connect(self._step_menu)
        mid = self._box("STEPS", self.steps)
        edit = QHBoxLayout()
        self.step_l = QLabel("Step 001")
        self.step_l.setMinimumWidth(62)
        edit.addWidget(self.step_l)
        self.seq_box = QComboBox()
        self.seq_box.setObjectName("song:seq")
        self.seq_box.setToolTip("The sequence this step plays")
        self.seq_box.activated.connect(self._set_seq)       # activated = picked by you, not by _fill
        edit.addWidget(self.seq_box, 1)
        edit.addWidget(QLabel("Repeats"))
        self.rep_box = RepeatsBox()
        self.rep_box.setObjectName("song:rep")
        self.rep_timer = QTimer(self)
        self.rep_timer.setSingleShot(True)
        self.rep_timer.setInterval(WRITE_WAIT_MS)
        self.rep_timer.timeout.connect(lambda: self._do(self._set_rep))
        self.rep_box.valueChanged.connect(lambda _v: None if self._filling else self.rep_timer.start())
        edit.addWidget(self.rep_box)
        self.btns = {}
        for key, text, tip, fn in (("up", "▲", "Move this step up (Alt+Up)", lambda: self._move(-1)),
                                   ("down", "▼", "Move this step down (Alt+Down)", lambda: self._move(1)),
                                   ("dup", "Duplicate", "The same step again, right after this one", self._duplicate),
                                   ("del", "Remove", "Take this step out (Del)", self._remove)):
            b = QPushButton(text)
            b.setObjectName("song:" + key)
            b.setToolTip(tip)
            if len(text) == 1:
                b.setFixedWidth(34)
            b.clicked.connect(lambda _=False, f=fn: self._do(f))
            edit.addWidget(b)
            self.btns[key] = b
        mid.layout().addLayout(edit)
        cols.addWidget(mid, 5)

        self.seq_tree = self._tree(["#", "Sequence", "Bars", "BPM"], 1)
        self.seq_tree.setObjectName("song:seqs")
        self.seq_tree.setToolTip("Double-click = add to the end of the song\nRight-click = put it before the chosen step")
        self.seq_tree.itemDoubleClicked.connect(lambda it, _c: self._add_later(it.data(0, Qt.UserRole)))
        self.seq_tree.customContextMenuRequested.connect(self._seq_menu)
        cols.addWidget(self._box("SEQUENCES  ·  double-click = add", self.seq_tree), 3)
        root.addLayout(cols, 1)

        for keys, fn in (("Del", self._remove), ("Alt+Up", lambda: self._move(-1)), ("Alt+Down", lambda: self._move(1))):
            QShortcut(QKeySequence(keys), self.steps, activated=lambda f=fn: self._do(f), context=Qt.WidgetShortcut)

        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self.sl.poll)
        songs.updated.connect(self._fill)
        songs.failed.connect(self._drop)
        songs.moved.connect(self._mark)
        seqs.ready.connect(self._fill)
        self._was_playing = False
        link.state_changed.connect(self._state)
        self._fill()

    # ---- building
    def _tree(self, heads, wide):
        t = QTreeWidget()
        t.setRootIsDecorated(False)
        t.setHeaderLabels(heads)
        t.setUniformRowHeights(True)
        t.setAllColumnsShowFocus(True)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setContextMenuPolicy(Qt.CustomContextMenu)
        h = t.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(QHeaderView.ResizeToContents)
        h.setSectionResizeMode(wide, QHeaderView.Stretch)
        return t

    def _box(self, name, w):
        f = QFrame()
        lay = QVBoxLayout(f)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QLabel(name)
        head.setObjectName("h")
        lay.addWidget(head)
        lay.addWidget(w, 1)
        return f

    # ---- what a sequence is called, how long it is
    def _info(self, num):
        e = self.seqs.entries.get(num)
        return (e["bars"], e["tempo"]) if e else None

    def _seq_name(self, num):
        e = self.seqs.entries.get(num)
        return e["name"] if e else "(unused)" if self.seqs.used is not None else "…"

    # ---- showing the MPC's values
    def _fill(self):
        self._filling = True
        S = self.sl
        song = S.song()
        dim, acc, bad = QColor(C["text_dim"]), QColor(C["accent"]), QColor(C["danger"])
        self.songs.clear()
        for n in range(1, SG.SONGS + 1):
            name, used = S.heads.get(n, ("", False))
            it = QTreeWidgetItem([("● " if n == S.current else "") + f"{n:02d}", name if used else "(unused)"])
            it.setData(0, Qt.UserRole, n)
            it.setTextAlignment(0, Qt.AlignRight | Qt.AlignVCenter)
            for c in (0, 1):
                if n == S.current:
                    it.setForeground(c, acc)
                elif not used:
                    it.setForeground(c, dim)
            self.songs.addTopLevelItem(it)
            if n == S.shown:
                self.songs.setCurrentItem(it)

        if not self.name.hasFocus() or not self.name.isModified():
            self.name.setText(song["name"])
            self.name.setPlaceholderText(SG.default_name(S.shown))

        if self._want_row is not None and not S.busy():
            self._row, self._want_row = self._want_row, None
        self._row = max(0, min(self._row, len(song["steps"]) - 1))
        scroll = self.steps.verticalScrollBar().value()
        self.steps.clear()
        secs, stopped = 0.0, False
        for i, (s, r) in enumerate(song["steps"]):
            info = self._info(s)
            it = QTreeWidgetItem([f"{i + 1:03d}", f"{s:02d}  {self._seq_name(s)}", SG.rep_text(r),
                                  str(info[0] * max(1, r)) if info and r != SG.STOP else "", "" if stopped else clock(secs)])
            for c in (0, 2, 3, 4):
                it.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
            if info is None and self.seqs.used is not None:
                it.setForeground(1, bad)
                it.setToolTip(1, "There is no sequence with this number on the MPC")
            if stopped or r == SG.STOP:
                stopped = True
                for c in range(5):
                    it.setForeground(c, dim)
                it.setToolTip(0, "The song stops at the STOP step: this isn't played")
            _b, one, _o = SG.length([(s, r)], self._info)
            secs += one
            self.steps.addTopLevelItem(it)
            if i == self._row:
                self.steps.setCurrentItem(it)
        self.steps.verticalScrollBar().setValue(scroll)
        bars, secs, is_open = SG.length(song["steps"], self._info)
        self.total.setText(f"{clock(secs)}{' + HOLD' if is_open else ''}  ·  {bars} bars" if song["steps"] else "")

        self.seq_tree.clear()
        self.seq_box.clear()
        for num in sorted(self.seqs.entries):
            e = self.seqs.entries[num]
            it = QTreeWidgetItem([f"{num:02d}", e["name"], str(e["bars"]), f"{e['tempo']:.1f}" if e["tempo"] else "?"])
            it.setData(0, Qt.UserRole, num)
            for c in (0, 2, 3):
                it.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
            self.seq_tree.addTopLevelItem(it)
            self.seq_box.addItem(f"{num:02d}  {e['name']}", num)
        self._filling = False
        self._show_step()
        self._mark()
        self._enable()
        if self._queue:
            QTimer.singleShot(0, self._next)

    def _pick(self, it):
        if it is None or self._filling:
            return
        self._flush()                             # Repeats still waiting to be written: that was for the old step
        self._row = self.steps.indexOfTopLevelItem(it)
        self._show_step()
        self._enable()

    def _show_step(self):
        """The row under the list shows the chosen step."""
        steps = self.sl.song()["steps"]
        self._filling = True
        if self._row < len(steps):
            s, r = steps[self._row]
            self.step_l.setText(f"Step {self._row + 1:03d}")
            self.seq_box.setCurrentIndex(self.seq_box.findData(s))
            if not self.rep_timer.isActive():     # (don't yank a box you are still turning: its write comes first)
                self.rep_box.setValue(r)
        else:
            self.step_l.setText("No steps")
            self.seq_box.setCurrentIndex(-1)
        self._filling = False

    def _mark(self):
        """The step that plays now: yellow, with the repeat it is on."""
        S = self.sl
        on = self.link.playing and S.mode and S.current == S.shown
        steps = S.song()["steps"]
        for i in range(self.steps.topLevelItemCount()):
            it = self.steps.topLevelItem(i)
            now = on and i == S.step
            it.setText(0, f"▶ {i + 1:03d}" if now else f"{i + 1:03d}")
            r = steps[i][1] if i < len(steps) else 1
            it.setText(2, f"{S.done_reps + 1} / {r}" if now and r > 1 else SG.rep_text(r))
            f = QFont(self.steps.font())
            f.setBold(now)
            for c in range(5):
                it.setFont(c, f)
            if now:
                self.steps.scrollToItem(it)

    def _state(self):
        """The MPC's lights changed. Started or stopped: the mark on the playing step comes or goes."""
        if self.link.playing != self._was_playing:
            self._was_playing = self.link.playing
            self._mark()
        self._enable()

    def _enable(self):
        S = self.sl
        why = S.why_not()
        steps = S.song()["steps"]
        ok, has = why is None, bool(steps)        # (not greyed while a change is on its way: see _do)
        self.name.setEnabled(ok)
        self.seq_box.setEnabled(ok and has)
        self.rep_box.setEnabled(ok and has)
        self.btns["up"].setEnabled(ok and has and self._row > 0)
        self.btns["down"].setEnabled(ok and has and self._row < len(steps) - 1)
        self.btns["dup"].setEnabled(ok and has and len(steps) < SG.STEP_MAX)
        self.btns["del"].setEnabled(ok and has)
        self.play_btn.setText("■  Stop" if self.link.playing else "▶  Play song")
        self.play_btn.setEnabled(self.link.connected and (self.link.playing or has))
        if not S.known():
            self.state.setText("not connected" if not self.link.connected else "reading the MPC's songs…")
        else:
            self.state.setText(f"read-only: {why}" if why else "" if has else "double-click a sequence to add it")
        self.state.setToolTip(why or KEEP.strip("· "))

    # ---- one change takes about half a second on the MIDI cable. Click faster than that and the next ones wait here;
    #      each looks at the steps when its turn comes, so three quick double-clicks = three steps
    def _do(self, fn):
        if self.sl.busy():
            self._queue.append(fn)
        else:
            fn()

    def _next(self):
        if self._queue and not self.sl.busy():
            self._queue.pop(0)()
            if not self.sl.busy():                 # it had nothing to do: on to the next
                self._next()

    def _drop(self):
        self._queue.clear()
        self._want_row = None

    # ---- asking for changes. Each makes the new list of steps and hands it to SongLink.write
    def _write(self, steps, label, row=None):
        if self.sl.write(steps, label=f"Song {self.sl.shown:02d}: {label}") and row is not None:
            self._want_row = row

    def _what(self, i):
        s, r = self.sl.song()["steps"][i]
        return f"{s:02d} {self._seq_name(s)}"

    def _add(self, num, before=None):
        steps = self.sl.song()["steps"]
        at = len(steps) if before is None else before
        self._write(steps[:at] + [(num, 1)] + steps[at:], f"step {at + 1} + {num:02d} {self._seq_name(num)}", at)

    def _add_later(self, num):
        self._do(lambda: self._add(num))

    def _set_seq(self, i):
        steps, num = self.sl.song()["steps"], self.seq_box.itemData(i)
        if self._row < len(steps) and num:
            old = self._what(self._row)
            steps[self._row] = (num, steps[self._row][1])
            self._write(steps, f"step {self._row + 1} sequence {old} → {num:02d} {self._seq_name(num)}", self._row)

    def _set_rep(self):
        steps, r = self.sl.song()["steps"], self.rep_box.value()
        if self._row < len(steps) and steps[self._row][1] != r:
            old = steps[self._row][1]
            steps[self._row] = (steps[self._row][0], r)
            self._write(steps, f"step {self._row + 1} repeats {SG.rep_text(old)} → {SG.rep_text(r)}", self._row)

    def _flush(self):
        if self.rep_timer.isActive():
            self.rep_timer.stop()
            self._set_rep()

    def _move(self, d):
        steps, i = self.sl.song()["steps"], self._row
        if 0 <= i < len(steps) and 0 <= i + d < len(steps):
            what = self._what(i)
            steps[i], steps[i + d] = steps[i + d], steps[i]
            self._write(steps, f"{what} from step {i + 1} to {i + d + 1}", i + d)

    def _duplicate(self):
        steps, i = self.sl.song()["steps"], self._row
        if i < len(steps):
            self._write(steps[:i + 1] + [steps[i]] + steps[i + 1:], f"step {i + 1} ({self._what(i)}) twice", i + 1)

    def _remove(self):
        steps, i = self.sl.song()["steps"], self._row
        if i < len(steps):
            self._write(steps[:i] + steps[i + 1:], f"step {i + 1} ({self._what(i)}) removed", i)

    def _rename(self):
        new, old = SG.clean_name(self.name.text()), self.sl.song()
        self.name.setModified(False)
        if self._filling or new == old["name"] or (not new and not old["used"]):
            self.name.setText(old["name"])
            return
        self.sl.write(name=new, label=f"Song {self.sl.shown:02d}: name '{old['name']}' → '{new or SG.default_name(self.sl.shown)}'")

    def _play(self):
        if self.link.playing:
            self.link.tap("STOP")
            return
        self._flush()
        self._do(self.sl.play)

    def _show(self, n):
        self._flush()
        if n != self.sl.shown:
            self._row = 0
        self.sl.show(n)

    # ---- right-click menus
    def song_menu(self, n):
        S, m = self.sl, QMenu(self)
        name, used = S.heads.get(n, ("", False))
        if n != S.shown:                                  # copy / delete work on the song you see
            self._show(n)
        a = m.addAction(f"Make {n:02d} the MPC's current song", lambda: S.select(n))
        a.setEnabled(S.can_select() and not self.link.playing and n != S.current)
        m.addSeparator()
        to = S.first_free()
        c = m.addAction(f"Copy to {to:02d} (unused)" if to else "Copy: no unused song left", lambda: S.copy(to))
        c.setEnabled(bool(used and to))
        d = m.addAction(f"Delete {n:02d} {name}", S.delete)
        d.setEnabled(used)
        no_del, no_copy = S.why_not(n), S.why_not(to or n)     # a copy only writes to the other number
        if used and no_del:
            grey_out(m, no_del, [c, d] if no_copy else [d])
        return m

    def _song_menu(self, pos):
        it = self.songs.itemAt(pos)
        if it:
            self._menu_for = n = it.data(0, Qt.UserRole)
            at = self.songs.viewport().mapToGlobal(pos)
            if n != self.sl.shown:
                self._show(n)
            self._menu_when_read(n, at)

    def _menu_when_read(self, n, at, tries=20):
        """Copy / Delete need the song's steps. Another song than the one on screen is read first (about 0.3 s), then its
        menu opens; after 2 s without an answer it opens anyway and says why things are grey."""
        if self._menu_for != n or self.sl.shown != n or not self.isVisible():
            return                                        # you clicked something else meanwhile
        if not self.sl.known() and self.link.connected and tries:
            QTimer.singleShot(100, lambda: self._menu_when_read(n, at, tries - 1))
            return
        self._menu_for = None
        popup(self, self.song_menu(n), at)

    def _step_menu(self, pos):
        it = self.steps.itemAt(pos)
        if not it:
            return
        self.steps.setCurrentItem(it)
        m = QMenu(self)
        for key, text in (("up", "Move up"), ("down", "Move down"), ("dup", "Duplicate"), ("del", "Remove")):
            m.addAction(text, self.btns[key].click).setEnabled(self.btns[key].isEnabled())
        why = self.sl.why_not()
        if why:
            grey_out(m, why)
        popup(self, m, self.steps.viewport().mapToGlobal(pos))

    def _seq_menu(self, pos):
        it = self.seq_tree.itemAt(pos)
        if not it:
            return
        num, row, m = it.data(0, Qt.UserRole), self._row, QMenu(self)
        m.addAction("Add to the end", lambda: self._add(num))
        if self.sl.song()["steps"]:
            m.addAction(f"Put before step {row + 1}", lambda: self._add(num, row))
        why = self.sl.why_not()
        if why:
            grey_out(m, why)
        popup(self, m, self.seq_tree.viewport().mapToGlobal(pos))

    # ---- reading
    def _read(self):
        if not self.link.recording:
            self.seqs.refresh()
        self.sl.refresh()

    def showEvent(self, e):
        super().showEvent(e)
        self._read()
        self.timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()
