"""
history_panel.py - the visible history: every edit (undoable, click to jump there) and every MPC action (log).
Edits are app edits (✎ yellow, the parked DAW) and changes the app made on the MPC (✎ blue, "live": their undo
writes the old bytes back over MIDI, so it takes a moment; ⚠ = an undo that only got half way).
"""
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem, QPushButton,
                               QCheckBox, QLabel, QMenu)

from theme import C

ICON = {"edit": "✎", "live": "✎", "mpc": "▸", "edit-info": "•", "info": "·"}
COLOUR = {"edit": C["accent"], "live": C["accent2"], "mpc": C["accent2"], "edit-info": C["text"],
          "info": C["text_dim"]}
TIP = {"edit": "Click to go back (or forward) to right after this edit",
       "live": "Click to go back (or forward) to right after this change on the MPC",
       "mpc": "Only logged (no undo of its own). Click = back to this moment: the changes after it are undone",
       "info": "Click = back to this moment: the changes after it are undone"}


class HistoryPanel(QWidget):
    message = Signal(str)

    def __init__(self, history, parent=None):
        super().__init__(parent)
        self.h = history
        head = QHBoxLayout()
        t = QLabel("HISTORY")
        t.setObjectName("h")
        head.addWidget(t)
        head.addStretch(1)
        self.show_mpc = QCheckBox("MPC actions")
        self.show_mpc.setChecked(True)
        self.show_mpc.toggled.connect(self.rebuild)
        head.addWidget(self.show_mpc)
        self.list = QListWidget()
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.itemClicked.connect(self._clicked)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)       # right-click a ⚠ row: accept it as it is
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.setStyleSheet("QListWidget::item { padding: 3px 4px; } "
                                f"QListWidget::item:selected {{ background: #2b2717; }}")
        btns = QHBoxLayout()
        self.undo_b = QPushButton("↶ Undo")
        self.undo_b.clicked.connect(self._undo)
        self.redo_b = QPushButton("↷ Redo")
        self.redo_b.clicked.connect(self._redo)
        clr = QPushButton("Clear log")
        clr.setToolTip("Remove the MPC actions from the list (your edits stay)")
        clr.clicked.connect(self.h.clear_log)
        for b in (self.undo_b, self.redo_b):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(clr)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(head)
        lay.addWidget(self.list, 1)
        lay.addLayout(btns)
        hint = QLabel("Ctrl+Z / Undo = the newest change back, Ctrl+Y / Redo = forward again (every tab). "
                      "Click any row = back to that moment, a struck-out row = forward to it. ✎ = a change, "
                      "▸ = an MPC action (only logged). A new change throws the struck-out rows away. "
                      "An undo only runs on the sequence it was made on.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {C['text_dim']}; font-size: 11px;")
        lay.addWidget(hint)
        self.h.changed.connect(self.rebuild)
        self.rebuild()

    def _undo(self):
        self.h.undo()                    # what happened (or why not) comes from History.message

    def _redo(self):
        self.h.redo()

    def rebuild(self):
        self.list.setUpdatesEnabled(False)
        self.list.clear()
        show_mpc = self.show_mpc.isChecked()
        last_applied = self.h.last_applied()
        rows = [(i, e) for i, e in enumerate(self.h.entries) if show_mpc or e.kind != "mpc"][-800:]
        for i, e in rows:
            stamp = time.strftime("%H:%M:%S", time.localtime(e.time))
            mark = "   ◀ now" if i == last_applied else ""
            warn = "⚠ " if e.broken else ""
            partial = self._partial(e)
            part = " (part)" if partial and not any(w in e.label for w in ("failed", "not done", "part way")) else ""
            it = QListWidgetItem(f"{stamp}  {ICON.get(e.kind, '·')}  {warn}{e.label}{part}{mark}")
            it.setData(Qt.UserRole, i)
            col = QColor(COLOUR.get(e.kind, C["text"]))
            if e.undoable and not e.applied:
                col = QColor("#5b5a56")
                f = it.font()
                f.setStrikeOut(True)
                it.setFont(f)
            if i == last_applied:
                f = it.font()
                f.setBold(True)
                it.setFont(f)
            if e.broken:
                col = QColor(C["danger"])
            if e.accepted:
                col = QColor("#5b5a56")
            it.setForeground(col)
            if e.broken:
                it.setToolTip(f"Only half {'undone' if e.applied else 'redone'} on the MPC (the MPC changed it, or a "
                              "write failed): undo / redo stop here. Check what it changed on the MPC. Right-click: "
                              "accept it as it is now.")
            elif e.accepted:
                it.setToolTip("Accepted half done: the MPC keeps it as it is, undo / redo go past it")
            elif e.kind in TIP:
                it.setToolTip(TIP[e.kind] + ("\nOnly part of this change happened on the MPC (some steps failed): "
                                             "undo puts back the part that did" if partial else ""))
            self.list.addItem(it)
        self.list.setUpdatesEnabled(True)
        self.list.scrollToBottom()
        self.undo_b.setEnabled(self.h.can_undo() and not self.h.busy)
        self.redo_b.setEnabled(self.h.can_redo() and not self.h.busy)

    @staticmethod
    def _partial(e):
        """A live entry whose job stopped part way (the journal entry's "partial")."""
        return bool(e.kind == "live" and getattr(e.action, "entry", None) and e.action.entry.get("partial"))

    def _menu(self, pos):
        it = self.list.itemAt(pos)
        e = self.h.entries[it.data(Qt.UserRole)] if it is not None else None
        if e is None or not e.broken:
            return
        m = QMenu(self)
        m.addAction("Accept as it is now (clear ⚠)", lambda i=it.data(Qt.UserRole): self.h.accept(i))
        m.exec(self.list.viewport().mapToGlobal(pos))

    def _clicked(self, it):
        i = it.data(Qt.UserRole)
        e = self.h.entries[i]
        # every row is a moment in time: a change (✎) = right after it, a log line (▸ / ·) = the changes before it
        # stay, the ones after it are undone (Rufus 2026-12-25: so one click goes back to before the first change)
        self.h.jump(i)                       # History.message says where it got to
