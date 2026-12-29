"""
options.py - the Options window (Settings > Options…, Ctrl+,): every setting of the app in one place.

The rows are built from settings.REGISTRY (settings.py), so this file has no list of settings of its own.
Each control is bound with settings.bind(), the same call the pages use for their own checkboxes: flip
"hide muted" here and the checkbox on SEQ + TRACK flips with it, and the other way round. Changes count at
once (and are saved at once): there is no OK / Apply button.

Layout: a search box on top, the sections on the left (click = scroll there), the rows on the right. A row =
label, one line of help, "also on: <page>" when the page has its own switch for it, the control on the right.
"""
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QPushButton, QScrollArea, QVBoxLayout, QWidget)

import settings as ST
import skins
import unitsettings as U
from spin import DoubleSpinBox, SpinBox
from theme import C


class OptionsWindow(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Options")
        self.resize(760, 640)
        self.rows = []                        # (row widget, searchable text, section)
        self.heads = {}                       # section -> its header widget

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search options…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        top.addWidget(self.search, 1)
        lay.addLayout(top)

        body = QHBoxLayout()
        self.sections = QListWidget()
        self.sections.setFixedWidth(150)
        self.sections.addItems(ST.SECTIONS)
        self.sections.currentTextChanged.connect(self._jump)
        body.addWidget(self.sections)

        inner = QWidget()
        self.col = QVBoxLayout(inner)
        self.col.setContentsMargins(12, 0, 22, 12)          # room for the scroll bar
        for sec in ST.SECTIONS:
            self._section(sec)
        self.col.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(inner)
        body.addWidget(self.scroll, 1)
        lay.addLayout(body, 1)

        foot = QHBoxLayout()
        note = QLabel("Changes count at once and are kept for the next start.  LIVE EDIT is the button in the "
                      "top bar: always off when the app starts.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {C['text_dim']};")
        foot.addWidget(note, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        foot.addWidget(close)
        lay.addLayout(foot)

    # ---- building
    def _section(self, sec):
        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(0, 14, 0, 4)
        t = QLabel(sec.upper())
        t.setObjectName("h")
        hl.addWidget(t)
        hl.addStretch(1)
        keys = [k for k, s in ST.REGISTRY.items() if s.section == sec]
        if keys:
            r = QPushButton("Reset section")
            r.setToolTip(f"Put every {sec} setting back to its default")
            r.clicked.connect(lambda _=False, s=sec: ST.store.reset(s))
            hl.addWidget(r)
        self.col.addWidget(head)
        self.heads[sec] = head
        for k in keys:
            self._row(ST.REGISTRY[k])
        if sec == "Look":
            self._skin_row()
        if sec == "MPC unit":
            self._unit_rows()

    def _row(self, s):
        ctl = self._control(s)
        help_ = s.help + ("  (after a restart)" if s.restart else "")
        self._add_row(s.label, help_, s.where, ctl, s.section, s.key)

    def _add_row(self, label, help_, where, ctl, sec, key=""):
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 6, 0, 6)
        text = QVBoxLayout()
        text.setSpacing(1)
        text.addWidget(QLabel(label))
        h = QLabel(help_)
        h.setWordWrap(True)
        h.setStyleSheet(f"color: {C['text_dim']}; font-size: 11px;")
        text.addWidget(h)
        if where:
            w = QLabel(f"also on: {where}")
            w.setStyleSheet(f"color: {C['accent']}; font-size: 11px;")
            text.addWidget(w)
        rl.addLayout(text, 1)
        rl.addWidget(ctl, 0, Qt.AlignRight | Qt.AlignVCenter)
        self.col.addWidget(row)
        self.rows.append((row, " ".join((label, help_, where or "", key)).lower(), sec))

    def _control(self, s):
        if s.choices is not None:
            c = QComboBox()
            for v, t in s.choices:
                c.addItem(t, v)
        elif isinstance(s.default, bool):
            c = QCheckBox()
        elif isinstance(s.default, float):
            c = DoubleSpinBox()
            c.setDecimals(1)
            c.setRange(s.lo, s.hi)
        else:
            c = SpinBox()
            c.setRange(s.lo, s.hi)
        c.setObjectName("opt:" + s.key)       # the MCP / tests find a row's control by its key
        return ST.bind(c, s.key)

    def _skin_row(self):
        """The skin isn't in settings.json: skins.py keeps it in skin.json and uses it from the next start."""
        box = QWidget()
        bl = QHBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        self.skin_box = c = QComboBox()
        c.setObjectName("opt:skin")
        for sid, title, _blurb in [(skins.ORIGINAL, "Original (default)", "")] + skins.available():
            c.addItem(title, sid)
        c.setCurrentIndex(max(0, c.findData(skins.saved())))
        self.restart_btn = QPushButton("Restart now")
        self.restart_btn.clicked.connect(lambda: skins.restart(self.win))
        c.currentIndexChanged.connect(self._skin_picked)
        bl.addWidget(c)
        bl.addWidget(self.restart_btn)
        self._skin_picked()
        self._add_row("Skin", "The look of the app. Used from the next start (Restart now switches at once).",
                      "Settings menu", box, "Look", "skin theme colours")

    def _skin_picked(self, _i=None):
        sid = self.skin_box.currentData()
        if sid != skins.saved():
            skins.save(sid)
        running = getattr(self.win, "skin_id", skins.ORIGINAL)
        self.restart_btn.setEnabled(sid != running and "--debug-port" not in sys.argv)

    # ---- the MPC's own settings (unitsettings.py): read from the MPC, written with LIVE EDIT on
    def _unit_rows(self):
        unit = getattr(self.win, "unit", None)
        self.unit_ctl = {}                    # key -> control
        if unit is None:
            return
        self.unit = unit
        self.poller = U.Poller(unit)
        self._unit_busy = False               # True while the window fills the controls (not a change by you)
        self.unit_status = QLabel("")
        self.unit_status.setWordWrap(True)
        self.unit_status.setStyleSheet(f"color: {C['text_dim']}; font-size: 11px;")
        self.col.addWidget(self.unit_status)
        for page, where in U.PAGES:
            fields = [f for f in U.FIELDS if f.page == page]
            for f in fields:
                self._add_row(f.label, f.help, f"the MPC's {page} page  ({where})", self._unit_control(f), "MPC unit",
                              f.key + " " + page)
            if page == "OTHER":
                self._pad_row()
        unit.updated.connect(self._unit_sync)
        if hasattr(self.win, "seqpage"):
            self.win.seqpage.live_changed.connect(lambda _on: self._unit_sync())
        self._unit_sync()

    def _unit_control(self, f):
        if f.labels:
            c = QComboBox()
            c.addItems(f.labels)
            c.activated.connect(lambda i, k=f.key: self.unit.write(k, i))     # activated = picked by you
        else:
            c = DoubleSpinBox() if f.scale != 1 else SpinBox()
            if f.scale != 1:
                c.setDecimals(2)
                c.setSingleStep(f.scale * 10)
            c.setRange(f.lo * f.scale, f.hi * f.scale)
            c.setSuffix(f.suffix)
            c.setKeyboardTracking(False)      # typing: written on Enter, not per digit
            t = QTimer(c)                     # arrows / wheel: written once you stop (not every step)
            t.setSingleShot(True)
            t.setInterval(600)
            t.timeout.connect(lambda k=f.key, c=c, sc=f.scale: self.unit.write(k, round(c.value() / sc)))
            c.valueChanged.connect(lambda _v, t=t: None if self._unit_busy else t.start())
        c.setObjectName("unit:" + f.key)
        self.unit_ctl[f.key] = c
        return c

    def _pad_row(self):
        box = QWidget()
        bl = QHBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        self.pad_pick = QComboBox()
        self.pad_pick.addItems([f"PAD{i + 1}" for i in range(12)])
        self.pad_pick.currentIndexChanged.connect(lambda _i: self._unit_sync())
        self.pad_sens = SpinBox()
        self.pad_sens.setRange(1, 16)
        self.pad_sens.setKeyboardTracking(False)
        self.pad_sens.setObjectName("unit:pad_sens")
        t = QTimer(self.pad_sens)
        t.setSingleShot(True)
        t.setInterval(600)
        t.timeout.connect(lambda: self.unit.write_pad("sens", self.pad_pick.currentIndex(), self.pad_sens.value() - 1))
        self.pad_sens.valueChanged.connect(lambda _v: None if self._unit_busy else t.start())
        self.pad_curve = QComboBox()
        self.pad_curve.addItems([f"Curve {c}" for c in U.CURVES])
        self.pad_curve.setObjectName("unit:pad_curve")
        self.pad_curve.activated.connect(lambda i: self.unit.write_pad("curve", self.pad_pick.currentIndex(), i))
        for w in (self.pad_pick, self.pad_sens, self.pad_curve):
            bl.addWidget(w)
        self._add_row("Pad sensitivity + velocity curve",
                      "Per pad: low = harder to get a loud hit. Curve A–D = how hit strength turns into velocity.",
                      "the MPC's OTHER page  (MODE + PAD 8)", box, "MPC unit", "pad sensitivity velocity curve other")

    def _unit_sync(self):
        u, L = self.unit, self.win.link
        self._unit_busy = True
        try:
            for key, c in self.unit_ctl.items():
                f = U.BY_KEY[key]
                raw = u.value(key)
                if raw is not None:
                    c.blockSignals(True)
                    if f.labels:
                        c.setCurrentIndex(raw if raw < c.count() else -1)
                    else:
                        c.setValue(raw * f.scale)
                    c.blockSignals(False)
            p = self.pad_pick.currentIndex()
            sens, curve = u.pad("sens", p), u.pad("curve", p)
            self.pad_sens.blockSignals(True)
            if sens is not None:
                self.pad_sens.setValue(sens + 1)
            self.pad_sens.blockSignals(False)
            if curve is not None and curve < 4:
                self.pad_curve.setCurrentIndex(curve)
        finally:
            self._unit_busy = False
        edit = u.known() and bool(L.allow_writes) and not L.recording
        for c in list(self.unit_ctl.values()) + [self.pad_sens, self.pad_curve]:
            c.setEnabled(edit)
            c.setToolTip("" if edit else (u.why_not() or ""))
        self.pad_pick.setEnabled(u.known())
        if not u.known():
            text = "Not read from the MPC yet (is it connected?)."
        else:
            import time
            ago = int(time.time() - (u.read_at or time.time()))
            text = (f"Read from the MPC {ago} s ago, every 3 s while this window is open. "
                    + ("Changes go straight into the MPC." if edit else
                       "Switch LIVE EDIT on (top bar) to change them from here."))
        self.unit_status.setText(text + "  Pages on the MPC itself may need leaving and opening again to show a "
                                        "change.")

    # ---- search + jumping
    def _filter(self, text):
        needle = text.strip().lower()
        shown = {sec: False for sec in ST.SECTIONS}
        for row, hay, sec in self.rows:
            on = not needle or all(w in hay for w in needle.split())
            row.setVisible(on)
            shown[sec] |= on
        for sec, head in self.heads.items():
            head.setVisible(shown[sec])

    def _jump(self, sec):
        head = self.heads.get(sec)
        if head is not None and head.isVisible():
            self.scroll.verticalScrollBar().setValue(head.y())

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "poller", None):
            self.poller.watch(True)

    def hideEvent(self, e):
        super().hideEvent(e)
        if getattr(self, "poller", None):
            self.poller.watch(False)

    def show_section(self, sec=None):
        self.show()
        self.raise_()
        self.activateWindow()
        if sec:
            self.sections.setCurrentRow(ST.SECTIONS.index(sec))
