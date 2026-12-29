"""
cardwin.py - the LOAD / SAVE window (button in the top bar, Ctrl+L): the MPC's card as a normal file list.

    top      Programs / Samples / Sequences, the folder we're in, ↑ up, ↻ read again
    middle   the folder. Double-click a folder = open it, a file = load it. Ctrl / Shift+click: several at once
    bottom   SAVE: everything to the Autoload folder (what the MPC loads by itself when you switch it on)

All the work, and every check, is in card.py (CardLink). This file only shows things and asks.
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QDialog, QFrame, QHBoxLayout, QHeaderView,
                               QLabel, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

import card as CD
from theme import C


def size_text(n):
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{max(1, round(n / 1024))} KB" if n else ""


class CardWindow(QDialog):
    def __init__(self, win, card):
        super().__init__(win)
        self.win, self.link, self.card = win, win.link, card
        self.unsaved = 0                      # changes the app made on the MPC since the last save
        self._leave = False                   # closing the window puts the MPC back on its main page
        self.confirm = self._confirm          # tests swap this for a function that answers by itself
        self.setWindowTitle("LOAD / SAVE · the MPC's card")
        self.resize(560, 640)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        r = QHBoxLayout()
        self.kinds = QButtonGroup(self)
        for k, text in ((CD.PROGRAM, "Programs"), (CD.SAMPLE, "Samples"), (CD.SEQUENCE, "Sequences")):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setAutoDefault(False)
            self.kinds.addButton(b, k)
            r.addWidget(b)
        self.kinds.button(CD.PROGRAM).setChecked(True)
        r.addStretch(1)
        self.up_btn = QPushButton("↑ Up")
        self.again_btn = QPushButton("↻")
        self.again_btn.setToolTip("Read this folder again")
        for b in (self.up_btn, self.again_btn):
            b.setAutoDefault(False)
            r.addWidget(b)
        lay.addLayout(r)

        self.where = QLabel("")
        self.where.setStyleSheet(f"color: {C['accent']}; font-weight: bold;")
        lay.addWidget(self.where)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Size", ""])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setStretchLastSection(False)
        lay.addWidget(self.tree, 1)

        r = QHBoxLayout()
        self.load_btn = QPushButton("LOAD")
        self.load_btn.setAutoDefault(False)
        self.load_btn.setMinimumHeight(34)
        self.load_btn.setStyleSheet("font-weight: bold;")
        self.pad_box = QComboBox()
        self.pad_box.setToolTip("Put the sample on a pad of the MPC's current program (layer 1).\n"
                                "'No pad' = only into the memory")
        r.addWidget(self.load_btn, 1)
        r.addWidget(self.pad_box)
        lay.addLayout(r)

        self.line = QLabel("")
        self.line.setWordWrap(True)
        self.line.setMinimumHeight(34)
        lay.addWidget(self.line)

        f = QFrame()
        f.setFixedHeight(1)
        f.setStyleSheet(f"background: {C['line']};")
        lay.addWidget(f)
        r = QHBoxLayout()
        self.save_btn = QPushButton("SAVE EVERYTHING  →  Autoload")
        self.save_btn.setAutoDefault(False)
        self.save_btn.setMinimumHeight(38)
        self.save_btn.setStyleSheet("font-weight: bold;")
        self.save_btn.setToolTip("All sequences, songs, effects, programs and samples (Save: Entire mem. > Autoload).\n"
                                 "The MPC loads this folder by itself when you switch it on")
        self.other_btn = QPushButton("Other saves…")
        self.other_btn.setAutoDefault(False)
        self.other_btn.setToolTip("One program, one sequence, a project folder: opens the SAVE page on the MPC, you do "
                                  "the rest with the keys at the top of the app")
        r.addWidget(self.save_btn, 1)
        r.addWidget(self.other_btn)
        lay.addLayout(r)
        self.save_line = QLabel("")
        self.save_line.setStyleSheet(f"color: {C['text_dim']};")
        lay.addWidget(self.save_line)

        self.kinds.idClicked.connect(lambda k: self.card.browse(kind=k))
        self.up_btn.clicked.connect(self.card.up)
        self.again_btn.clicked.connect(lambda: self.card.browse())
        self.tree.itemDoubleClicked.connect(self._double)
        self.tree.itemSelectionChanged.connect(self._sync)
        self.load_btn.clicked.connect(self._load)
        self.save_btn.clicked.connect(self.save)
        self.other_btn.clicked.connect(self._other)
        self.pad_box.activated.connect(lambda _i: self._sync())
        QShortcut(QKeySequence("Backspace"), self.tree, activated=self._back, context=Qt.WidgetShortcut)
        card.listed.connect(self._fill)
        card.progress.connect(self.say)
        card.finished.connect(self._finished)
        card.busy_changed.connect(self._sync)
        card.saved.connect(lambda: self.changed(reset=True))
        self.link.state_changed.connect(self._sync)
        self._pads()
        self._sync()

    # ---- showing
    def open(self):
        self.show()
        self.raise_()
        self.activateWindow()
        self._pads()
        why = self.card.why_not()
        if why:
            self.say(why)
        else:
            self._leave = True
            self.card.browse()

    def done(self, r):
        """Closed (Esc or ✕): the MPC goes from LOAD back to its main page. Not after 'Other saves…': you need SAVE."""
        if self._leave and self.card.why_not() is None:
            self.link.tap("SEQUENCE")
        self._leave = False
        super().done(r)

    def say(self, text):
        self.line.setText(text)

    def _finished(self, ok, text):
        self.line.setStyleSheet(f"color: {C['accent'] if ok else C['danger']};")
        self.say(text)

    def _pads(self):
        """'No pad' + the 48 pads of the MPC's current program, with what's on them."""
        keep = max(0, self.pad_box.currentIndex())
        self._shown_names = list(self.link.pad_names)
        self.pad_box.clear()
        self.pad_box.addItem("No pad", None)
        for k in range(48):
            name = self.link.pad_names[k]
            self.pad_box.addItem(f"{'ABCD'[k // 12]}{k % 12 + 1:02d}  {name or '(empty)'}", k)
        self.pad_box.setCurrentIndex(keep)

    def _fill(self):
        cd = self.card
        self.kinds.button(cd.kind).setChecked(True)
        self.where.setText("Card  /  " + "  /  ".join(cd.path) if cd.path else "Card (top folder)")
        self.tree.clear()
        for e in sorted(cd.entries, key=lambda e: not CD.is_folder(e)):      # folders on top, else the card's order
            folder = CD.is_folder(e)
            inside = cd.kind == CD.PROGRAM and not folder and e["name"].upper() in cd.in_memory
            it = QTreeWidgetItem([("📁  " if folder else "") + e["name"] + ("" if folder else "." + e["ext"]),
                                  size_text(e["size"]), "in memory" if inside else ""])
            it.setData(0, Qt.UserRole, e)
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            if inside:
                for c in range(3):
                    it.setForeground(c, QColor(C["text_dim"]))
            self.tree.addTopLevelItem(it)
        if not cd.entries:
            it = QTreeWidgetItem([f"(no {CD.KINDS[cd.kind][1]} or folders here)"])
            it.setFlags(Qt.NoItemFlags)
            self.tree.addTopLevelItem(it)
        if self.line.text() == "Reading the card…":
            self.say("")
        self._sync()

    def _files(self):
        got = [it.data(0, Qt.UserRole) for it in self.tree.selectedItems()]
        return [e for e in got if e and not CD.is_folder(e)]

    def _sync(self):
        if self.link.pad_names != self._shown_names and not self.pad_box.view().isVisible():
            self._pads()                      # a sample landed on a pad, or the MPC is on another program now
        why = self.card.why_not()
        free, n = why is None, len(self._files())
        for w in (self.tree, self.again_btn, self.save_btn, self.other_btn):
            w.setEnabled(free)
        for b in self.kinds.buttons():
            b.setEnabled(free)
        self.up_btn.setEnabled(free and bool(self.card.path))
        self.load_btn.setEnabled(free and n > 0)
        what = CD.KINDS[self.card.kind]
        self.load_btn.setText(f"LOAD {n} {what[1]}" if n > 1 else f"LOAD {what[0]}")
        self.pad_box.setVisible(self.card.kind == CD.SAMPLE)
        self.pad_box.setEnabled(free and n <= 1)
        if why and not self.card.busy():
            self.say(why)
        self.save_line.setText(f"{self.unsaved} change{'s' if self.unsaved != 1 else ''} from the app since the last save "
                               "(what you do on the MPC itself isn't counted)" if self.unsaved
                               else "No changes from the app to save yet (what you do on the MPC itself isn't counted)")

    def changed(self, reset=False):
        self.unsaved = 0 if reset else self.unsaved + 1
        self._sync()

    # ---- doing
    def _double(self, it, _col):
        e = it.data(0, Qt.UserRole)
        if e and CD.is_folder(e):
            self.card.enter(e["name"])
        elif e:
            self._load([e])

    def _back(self):
        if self.card.path:
            self.card.up()

    def _load(self, files=None):
        files = files or self._files()
        if not files:
            return
        pad = self.pad_box.currentData() if self.card.kind == CD.SAMPLE and len(files) == 1 else None
        if pad is not None and self.link.pad_names[pad]:
            label = self.pad_box.currentText().split()[0]
            if not self.confirm("Replace what's on this pad?",
                                f"Pad {label} plays {self.link.pad_names[pad]} now.\n\n{files[0]['name']} takes its place "
                                "in the MPC's current program (all 4 layers of the pad). The old sample stays in the "
                                "memory."):
                return
        self.card.load(files, pad)

    def save(self):
        if not self.confirm("Save everything to Autoload?",
                            "The MPC deletes the Autoload folder that's on the card and writes a new one with everything "
                            "in its memory.\n\nA big set takes a few minutes. Leave the card in and the MPC on until "
                            "it's done: the old one is gone from the start."):
            return
        self.card.save_autoload()

    def _other(self):
        self._leave = False
        self.link.select_mode(2)
        self.link.sent.emit("MODE + PAD 3 (SAVE)")
        self.say("The MPC is on its SAVE page. Use the keys at the top of the app: ▶ + the wheel = what to save, "
                 "DO IT = go on")

    def _confirm(self, title, text):
        box = QMessageBox(QMessageBox.Question, title, text, QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes
