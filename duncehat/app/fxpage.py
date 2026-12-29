"""
fxpage.py - the EFFECTS tab: the MPC's EFFECT mode (MODE + PAD 9) on the computer, live.

    top      Effect set 1..20 (the MPC switches sets, like its 'Eff:' field), FX1 > FX2, Read again
    FX1      type (OFF / Grunger / EQ / Comp. / Phase / Tremolo / AutoPan / Reverb) + that type's settings
    FX2      the same plus Chorus / Flanger / Delay
    MASTER   compressor + 4-band EQ on the whole mix (each with its own ON / OFF)

All values come from fx.FxLink (fx.py: where they live, how they are written). The rows of FX1 / FX2 are rebuilt when
the type changes, so they only show what that effect has. The page reads the MPC every 2 s while it is open (changes
made on the MPC show up by themselves). Changing anything needs LIVE EDIT on and MIDI Screen v20.
Pads go to FX1 / FX2 with their Eff send: that's in the pad panel (SAMPLE + PROG and the PADS strip in SEQ + TRACK).
"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

import fx
from spin import SpinBox
from theme import C

READ_MS = 2000
WRITE_WAIT_MS = 500               # arrows / wheel on a number: written once you stop (Enter = at once)


class FxPage(QWidget):
    def __init__(self, link, fxl, parent=None):
        super().__init__(parent)
        self.link, self.fx = link, fxl
        self.ctl = {}                 # param key -> its control (only the rows on screen)
        self.timers = {}              # param key -> its write timer (a number box you are still turning)
        self._filling = False         # True while showing the MPC's values (no echo writes)
        self._shown_types = (None, None)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 16, 10)
        top = QHBoxLayout()
        title = QLabel("EFFECTS")
        title.setStyleSheet(f"font-size: 16px; font-weight: 900; color: {C['accent']}; letter-spacing: 1px;")
        top.addWidget(title)
        top.addSpacing(18)
        top.addWidget(QLabel("Effect set"))
        self.set_box = self._number(fx.SET)
        top.addWidget(self.set_box)
        top.addSpacing(12)
        top.addWidget(QLabel("FX1 > FX2"))
        self.to2 = self._choice(fx.FX1_TO_FX2)
        top.addWidget(self.to2)
        top.addSpacing(12)
        self.again = QPushButton("Read again")
        self.again.clicked.connect(self.fx.refresh)
        top.addWidget(self.again)
        top.addSpacing(12)
        self.state = QLabel("")
        self.state.setStyleSheet(f"color: {C['text_dim']};")
        top.addWidget(self.state, 1)
        root.addLayout(top)

        cols = QHBoxLayout()
        cols.setSpacing(14)
        self.slot_type, self.slot_grid = [], []
        for n, (name, tp) in enumerate((("FX1", fx.FX1_TYPE), ("FX2", fx.FX2_TYPE))):
            box, lay = self._column(name)
            row = QHBoxLayout()
            row.addWidget(QLabel("Type"))
            c = self._choice(tp)
            row.addWidget(c, 1)
            lay.addLayout(row)
            g = QGridLayout()
            g.setVerticalSpacing(3)
            lay.addLayout(g)
            lay.addStretch(1)
            self.slot_type.append(c)
            self.slot_grid.append(g)
            cols.addWidget(box, 1)
        box, lay = self._column("MASTER")
        self.master_grid = QGridLayout()
        self.master_grid.setVerticalSpacing(3)
        r = 0
        for on, params in ((fx.MASTER_COMP_ON, fx.MASTER_COMP), (fx.MASTER_EQ_ON, fx.MASTER_EQ)):
            for p in (on, *params):
                self._add_row(self.master_grid, r, p)
                r += 1
            self.master_grid.setRowMinimumHeight(r, 10)
            r += 1
        lay.addLayout(self.master_grid)
        lay.addStretch(1)
        cols.addWidget(box, 1)
        root.addLayout(cols, 1)

        hint = QLabel("Which pads go to FX1 / FX2: Eff send + Eff send level in the pad panel (SAMPLE + PROG, or "
                      "PADS under the grid in SEQ + TRACK).  Reverb and Delay are only heard from pads with a send "
                      "level.  Changes go into the MPC's memory: SAVE ALL SEQS & SONGS on the MPC keeps them.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {C['text_dim']};")
        root.addWidget(hint)

        self.timer = QTimer(self)
        self.timer.setInterval(READ_MS)
        self.timer.timeout.connect(self.fx.refresh)
        fxl.updated.connect(self._fill)
        link.state_changed.connect(self._enable)
        self._fill()

    # ---- building
    def _column(self, name):
        box = QFrame()
        box.setStyleSheet(f"QFrame {{ border: 1px solid {C['line']}; border-radius: 4px; }}"
                          f"QLabel {{ border: none; }}")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 8, 10, 8)
        head = QLabel(name)
        head.setStyleSheet(f"font-weight: 900; color: {C['accent']}; letter-spacing: 1px;")
        lay.addWidget(head)
        return box, lay

    def _choice(self, p):
        c = QComboBox()
        c.addItems(p.labels)
        c.activated.connect(lambda i, k=p.key: self._write(k, i))        # activated = picked by you, not by _fill
        c.setObjectName("fx:" + p.key)
        self.ctl[p.key] = c
        return c

    def _number(self, p):
        c = SpinBox()
        c.setRange(p.lo, p.hi)
        c.setSuffix(p.suffix)
        c.setKeyboardTracking(False)                  # typing: written on Enter, not per digit
        c.setMinimumWidth(96)
        t = QTimer(c)
        t.setSingleShot(True)
        t.setInterval(WRITE_WAIT_MS)
        t.timeout.connect(lambda k=p.key, c=c: self._write(k, c.value()))
        c.valueChanged.connect(lambda _v, t=t: None if self._filling else t.start())
        c.setObjectName("fx:" + p.key)
        self.ctl[p.key] = c
        self.timers[p.key] = t
        return c

    def _add_row(self, grid, r, p):
        lab = QLabel(p.label)
        grid.addWidget(lab, r, 0)
        grid.addWidget(self._choice(p) if p.labels else self._number(p), r, 1)
        if p.key.endswith("pan"):
            self.ctl[p.key].setToolTip("-50 = left, 0 = centre, 50 = right")

    def _rebuild_slot(self, n, tname):
        g = self.slot_grid[n]
        while g.count():
            w = g.takeAt(0).widget()
            if w is not None:
                k = w.objectName()[3:]
                self.ctl.pop(k, None)
                self.timers.pop(k, None)
                w.deleteLater()
        params = (fx.FX1, fx.FX2)[n].get(tname, [])
        for r, p in enumerate(params):
            self._add_row(g, r, p)
        if not params:
            g.addWidget(QLabel("(off)" if tname == "OFF" else ""), 0, 0)

    # ---- showing the MPC's values
    def _fill(self):
        F = self.fx
        types = (F.slot_type(0), F.slot_type(1)) if F.known() else (None, None)
        for n in (0, 1):
            if types[n] != self._shown_types[n]:
                labels = (fx.FX1_TYPES, fx.FX2_TYPES)[n]
                self._rebuild_slot(n, labels[types[n]] if types[n] is not None and types[n] < len(labels) else "")
        self._shown_types = types
        self._filling = True
        for key, c in self.ctl.items():
            v = F.value(key) if F.known() else None
            t = self.timers.get(key)
            if v is None or t is not None and t.isActive():
                continue              # (don't yank a box you are still turning: its write comes first)
            c.blockSignals(True)
            if isinstance(c, QComboBox):
                c.setCurrentIndex(v if 0 <= v < c.count() else -1)
            else:
                c.setValue(v)
            c.blockSignals(False)
        self._filling = False
        self._enable()

    def _enable(self):
        F, L = self.fx, self.link
        why = F.why_not() if F.known() else None
        can = F.known() and why is None or (why or "").startswith("Busy")
        for key, c in self.ctl.items():
            p = fx.BY_KEY[key]
            locked = bool(p.sync and F.known() and F.value(p.sync))
            c.setEnabled(bool(can and not locked))
            c.setToolTip(f"{p.label} is in beats while Seq sync is ON: set it on the MPC" if locked
                         else (("-50 = left, 0 = centre, 50 = right" if key.endswith("pan") else
                                "" if p.labels else f"{p.lo} … {p.hi}{p.suffix}") if can
                               else (why or "not read yet")))
        if not L.connected:
            self.state.setText("not connected")
        elif not F.known():
            self.state.setText("reading the MPC's effects…" if F.reading() else "not read yet")
        else:
            ro = "" if can else " · read-only: " + (why or "")
            self.state.setText(f"set {F.set_no} on the MPC{ro}")

    # ---- writing
    def _write(self, key, v):
        if self._filling:
            return
        self.fx.write(key, v)

    def showEvent(self, e):
        super().showEvent(e)
        self.fx.refresh()
        self.timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()
