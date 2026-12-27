"""
skins/nightglass.py - "Night Glass": the dark take on the glass design, for long late-night sessions.

Look:   deep navy-black glass instead of charcoal, LCD cyan (the MPC's own backlight colour) for selection and accents
        instead of the yellow function print, soft low-glare text. Yellow is kept for things that must shout
        (warnings in the undo dock below). The MPC MODE panel keeps its hardware colours.
Workflow "one-screen editor":
        the app opens in SEQ + TRACK, and that page gets the HISTORY docked on its right, with two big UNDO / REDO
        buttons on top. So editing, checking what happened and taking it back all happen on one screen.
        The HISTORY tab (Ctrl+4) is untouched: both panels show the same history (win.project.history).

How it's done without touching shared code: build() takes win.seqpage out of the window's page stack and puts it,
together with the dock, into a QSplitter at the same place (index 1). So win.seqpage, set_mode(1), Ctrl+2 and the
SEQ + TRACK button all keep working: they only ever ask the stack for "page 1".
"""
from PySide6.QtCore import Qt, QEvent, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSplitter, QVBoxLayout, QWidget)

import skins
import grid
from history_panel import HistoryPanel
from theme import C

ID = "nightglass"
TITLE = "Night Glass"
BLURB = ("Dark navy glass with LCD-cyan accents, for long late-night sessions. Opens in SEQ + TRACK with the "
         "history and big UNDO / REDO buttons docked on the right.")

# --- colours ------------------------------------------------------------------------------------------------------
# Only the app's chrome changes. The panel keys (body, pad, cream, red_btn, label_fn ...) stay as they are, so
# MPC MODE still looks like the real MPC500.
NAVY_BG = "#0b1524"        # page background: navy so dark it reads as black glass
NAVY = "#0e1d31"           # bars, lists, boxes
NAVY_HI = "#14273f"        # raised: buttons, tooltips
NAVY_LINE = "#1e3550"      # hairlines between things
CYAN = "#5fd6fa"           # LCD cyan: selection, accents
CYAN_HI = "#8ff0ff"        # LCD cyan, lit: text on a selected thing
SEL_BG = "#103a55"         # background of a selected / checked thing (was a brownish yellow #3a3320)
SHOUT = "#ffd84a"          # the one yellow: things that must catch your eye

PALETTE = {
    "bg":        NAVY_BG,
    "chrome":    NAVY,
    "chrome_hi": NAVY_HI,
    "line":      NAVY_LINE,
    "text":      "#c5d3e0",   # soft blue-white: less glare than the Original's cream white at night
    "text_dim":  "#7189a3",
    "accent":    CYAN,        # everything that was yellow (checked buttons, badges, the mode switch) turns LCD cyan
    "accent2":   CYAN_HI,
}

# Extra Qt stylesheet rules, added after the normal ones (theme.make_stylesheet). A later rule with the same
# selector wins, so these replace the Original's yellow-brown "checked" colours and add the glass shine.
STYLESHEET = f"""
QPushButton, QToolButton {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #183250, stop:0.5 #132943, stop:0.51 #10233a,
                                stop:1 #0e1f34);
    border: 1px solid {NAVY_LINE}; border-top-color: #2a4a6e; }}
QPushButton:hover, QToolButton:hover {{ border-color: {CYAN}; }}
QPushButton:checked, QToolButton:checked {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #17506f, stop:0.5 #11405b, stop:0.51 #0d3249,
                                stop:1 #0b2a3f);
    border-color: {CYAN}; color: {CYAN_HI}; }}
QPushButton:disabled, QToolButton:disabled {{ color: #4a5e76; }}
QPushButton:checked:disabled {{ background: #0f2134; border-color: #24405e; color: #4a5e76; }}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{ selection-background-color: {SEL_BG}; }}
QComboBox:disabled {{ color: #4a5e76; }}
QMenu::item:selected {{ background: {SEL_BG}; color: {CYAN_HI}; }}
QListWidget::item:selected {{ background: {SEL_BG}; }}
QToolTip {{ background: {NAVY_HI}; color: #dbe6f0; border: 1px solid {CYAN}; }}
QScrollBar::handle {{ background: #24405e; }}
QScrollBar::handle:hover {{ background: #2f5a80; }}
QSplitter::handle {{ background: {NAVY_LINE}; }}
QSplitter#nightglassSplit::handle {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {NAVY_BG}, stop:0.5 #2a4a6e, stop:1 {NAVY_BG}); }}
QSplitter#nightglassSplit::handle:hover {{ background: {CYAN}; }}
"""

# Note colours per pad bank A-D: grid.BANK_COLS is one list object that grid.py and seqtrack.py both use when they
# paint (notes, velocity bars, the bank's name in the row header). build() swaps its contents in place, so this only
# happens with Night Glass running. Four cyan-family shades: banks still look different, dark ink reads on all.
NOTE_COLS = [CYAN_HI, CYAN, "#7fe8c8", "#a9b8ff"]     # A light LCD cyan, B LCD cyan, C aqua mint, D periwinkle

# Hard-coded colours in widgets' own stylesheets, swapped once in build() (skins.recolor). Only catches stylesheets
# that are set once; rows that restyle themselves on every refresh (the track list's S button) keep the old colour.
RECOLOR = {
    "#2b2717": SEL_BG,     # HISTORY list: selected row
    "#2e2a10": SEL_BG,     # "SOLO 21 ✕" button in the TRACKS header
    "#2e2a18": SEL_BG,     # checked buttons in the program editor
}

DOCK_W = 340               # the history dock's width when it opens (px); you can drag the splitter
DOCK_MIN, DOCK_MAX = 290, 480
RAIL_W = 46                # folded dock: a narrow rail that still has undo / redo


class GlassTint(QWidget):
    """A see-through navy pane laid over the note grid.

    The grid paints its rows, row header, ruler and velocity lane in hard-coded charcoal greys (grid.py), which
    PALETTE can't reach (without this they stay grey next to the navy page). Instead of changing
    grid.py, this child widget sits on top of it and paints with the "Screen" blend mode: Screen only ever makes
    pixels lighter, and by very little on bright ones. So the near-black greys get a faint navy tint (they match the
    rest of the page), while the notes, text and lines on top stay almost exactly as bright as they were.
    It ignores the mouse (WA_TransparentForMouseEvents), so every click / drag / hover still goes to the grid."""

    def __init__(self, target, colour="#030b1a"):
        super().__init__(target)                 # a child of the grid: painted right after the grid, on top of it
        self.colour = QColor(colour)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.setGeometry(target.rect())
        target.installEventFilter(self)          # follow the grid's size (eventFilter below)
        self.raise_()

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
        return False                             # never eat the grid's events

    def paintEvent(self, e):
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Screen)
        p.fillRect(e.rect(), self.colour)


class UndoDock(QWidget):
    """The right-hand side of SEQ + TRACK: big UNDO / REDO, a status line, and a second HistoryPanel.

    The buttons call win._undo / win._redo, exactly like Ctrl+Z / Ctrl+Y, so the live undo journal, the busy checks
    and the "nothing to undo" messages all work the same. They grey out from the history's own state:
    History.changed fires on every push / undo / redo / busy change, and then _sync asks can_undo() / can_redo()."""

    def __init__(self, win, splitter):
        super().__init__()
        self.win = win
        self.h = win.project.history
        self.split = splitter
        self.open_w = DOCK_W                     # remembered width, for unfolding again
        self.auto = False                        # folded by itself (too narrow), not by you
        self.setObjectName("nightglassDock")

        # --- the full dock
        self.full = QWidget()
        fl = QVBoxLayout(self.full)
        fl.setContentsMargins(10, 8, 10, 8)
        fl.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.undo_b = self._big("↶  UNDO", "Undo the newest change (Ctrl+Z)", win._undo)
        self.redo_b = self._big("↷  REDO", "Redo the change you just undid (Ctrl+Y)", win._redo)
        fold = self._small("»", "Fold the history away (Ctrl+H). The rail keeps undo / redo.", self.fold)
        fold.setFixedWidth(26)
        fold.setMinimumHeight(64)
        fold.setStyleSheet(f"QPushButton {{ font-size: 16px; font-weight: bold; color: {C['text_dim']}; padding: 0; }}")
        top.addWidget(self.undo_b, 1)
        top.addWidget(self.redo_b, 1)
        top.addWidget(fold)
        fl.addLayout(top)

        # what UNDO / REDO would take back / bring back: one small line under each big button
        nxt = QHBoxLayout()
        nxt.setContentsMargins(0, 0, 34, 0)      # (34 = under the » button: nothing there)
        self.undo_l, self.redo_l = QLabel(), QLabel()
        for lbl in (self.undo_l, self.redo_l):
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setMinimumWidth(1)               # elided by hand in _sync, so a long label never widens the dock
            lbl.setStyleSheet(f"color: {C['text_dim']}; font-size: 11px;")
            nxt.addWidget(lbl, 1)
        fl.addLayout(nxt)

        # one status line: a calm hint normally, yellow when something needs your attention
        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.setMinimumHeight(30)
        fl.addWidget(self.warn)

        # the history itself: a second panel on the same History object (the DAW page does the same)
        self.panel = HistoryPanel(self.h)
        self.panel.undo_b.hide()                 # its small Undo / Redo: the big ones above do that here
        self.panel.redo_b.hide()
        for lbl in self.panel.findChildren(QLabel):
            if lbl.wordWrap():                   # its long help text: too tall for a narrow dock, a short one
                lbl.setText("Click a row = back to that moment · a struck-out row = forward to it · "
                            "✎ = a change · ▸ = an MPC action (only logged)")
        self.panel.message.connect(win.say)
        fl.addWidget(self.panel, 1)

        # --- the folded dock: a narrow rail with unfold + small undo / redo (undo stays one click away)
        self.rail = QWidget()
        rl = QVBoxLayout(self.rail)
        rl.setContentsMargins(5, 8, 5, 8)
        rl.setSpacing(6)
        unf = self._small("«", "Show the history (Ctrl+H)", self.unfold)
        unf.setMinimumHeight(40)
        unf.setStyleSheet(f"QPushButton {{ font-size: 16px; font-weight: bold; color: {C['text_dim']}; padding: 0; }}")
        rl.addWidget(unf)
        self.rail_undo = self._small("↶", "Undo the newest change (Ctrl+Z)", win._undo)
        self.rail_redo = self._small("↷", "Redo (Ctrl+Y)", win._redo)
        for b in (self.rail_undo, self.rail_redo):
            b.setMinimumHeight(40)
            b.setStyleSheet(f"QPushButton {{ font-size: 18px; font-weight: bold; color: {CYAN_HI}; padding: 0; }}"
                            f"QPushButton:disabled {{ color: #4d6480; }}")
            rl.addWidget(b)
        rl.addStretch(1)
        self.rail.hide()

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.full)
        lay.addWidget(self.rail)
        self.setMinimumWidth(RAIL_W)             # (see "fold / unfold" below)
        self.setMaximumWidth(DOCK_MAX)
        splitter.installEventFilter(self)

        self.h.changed.connect(self._sync)
        self._sync()

    # ---- building blocks
    def _big(self, text, tip, slot):
        b = QPushButton(text)
        b.setToolTip(tip)
        b.setMinimumHeight(64)
        b.setFocusPolicy(Qt.NoFocus)             # like the MPC keys in the strip: the keyboard stays with the grid
        b.clicked.connect(slot)
        # glass key: a glossy top half (the step at 0.5 in the gradient) and LCD-cyan print. Pressed = the LCD
        # lights up: dark ink on cyan. Disabled = the print goes out.
        b.setStyleSheet(
            "QPushButton { font-size: 17px; font-weight: 900; letter-spacing: 2px; padding: 6px 4px;"
            f" color: {CYAN_HI}; border: 1px solid {CYAN}; border-radius: 6px;"
            " background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #1d5f80, stop:0.5 #144763,"
            " stop:0.51 #0e3550, stop:1 #0b2a41); }"
            " QPushButton:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #2a7598,"
            " stop:0.5 #1a5675, stop:0.51 #12425f, stop:1 #0e344f); }"
            f" QPushButton:pressed {{ background: {CYAN}; color: {NAVY_BG}; }}"
            f" QPushButton:disabled {{ color: #4d6480; border-color: #1c3048; background: #0e1b2c; }}")
        return b

    def _small(self, text, tip, slot):
        b = QPushButton(text)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(slot)
        return b

    # ---- state from the history
    def _next(self):
        """(the entry UNDO would take back, the one REDO would bring back): None where there is none.
        Uses only History's public parts: entries, last_applied() and the entries' own flags."""
        i = self.h.last_applied()
        undo = self.h.entries[i] if i >= 0 else None
        redo = next((e for e in self.h.entries if e.undoable and not e.applied), None)
        return undo, redo

    def _sync(self):
        h = self.h
        can_u, can_r = h.can_undo() and not h.busy, h.can_redo() and not h.busy
        for b in (self.undo_b, self.rail_undo):
            b.setEnabled(can_u)
        for b in (self.redo_b, self.rail_redo):
            b.setEnabled(can_r)
        undo, redo = self._next()
        for lbl, e, none in ((self.undo_l, undo, "nothing to undo"), (self.redo_l, redo, "nothing to redo")):
            text = e.label if e else none
            w = max(40, lbl.width() - 4)
            lbl.setText(lbl.fontMetrics().elidedText(text, Qt.ElideRight, w))
            lbl.setToolTip(text if e else "")
        # the status line: yellow = look here
        if h.busy:
            self._say_warn("⏳  Undo running on the MPC… wait until it's done", True)
        elif (undo and undo.broken) or (redo and redo.broken):
            self._say_warn("⚠  A change is only half done on the MPC: undo / redo stop there. "
                           "Check the MPC, then right-click the ⚠ row to accept it.", True)
        elif not self.win.link.allow_writes:
            self._say_warn("LIVE EDIT is off: the app only watches, so there is nothing new to undo", False)
        else:
            self._say_warn("Ctrl+Z / Ctrl+Y work too · Ctrl+H folds this away", False)

    def _say_warn(self, text, shout):
        self.warn.setText(text)
        self.warn.setStyleSheet(f"color: {SHOUT}; font-weight: bold;" if shout else
                                f"color: {C['text_dim']}; font-size: 11px;")

    # ---- fold / unfold
    # The dock's own minimum is only the rail's width, so it can never make the window wider than the Original.
    # When the window (or a drag on the splitter) leaves it less than DOCK_MIN, it folds to the rail by itself
    # ("auto"), and unfolds again by itself once the window is wide enough.
    def folded(self):
        return self.rail.isVisible()

    def _room(self):
        """How wide the dock may be: the splitter minus the handle minus what SEQ + TRACK needs at the least."""
        return self.split.width() - self.split.handleWidth() - self.win.seqpage.minimumSizeHint().width()

    def fold(self, auto=False):
        if self.folded():
            return
        self.auto = auto
        self.full.hide()
        self.rail.show()
        self.setMaximumWidth(RAIL_W)
        total = sum(self.split.sizes())
        self.split.setSizes([total - RAIL_W, RAIL_W])      # the grid takes the room the dock gave up
        self.win.say("History folded to the rail: " + ("the window is too narrow for it next to the grid · "
                                                       if auto else "") +
                     "« (or Ctrl+H) brings it back · ↶ / ↷ on the rail still undo / redo")

    def unfold(self, auto=False):
        if not self.folded():
            return
        room = self._room()
        if room < DOCK_MIN:
            if not auto:
                self.win.say("No room for the history next to the grid at this window width: make the window "
                             "wider, or use the HISTORY tab (Ctrl+4)")
            return
        self.auto = False
        self.rail.hide()
        self.full.show()
        self.setMaximumWidth(DOCK_MAX)
        w = min(self.open_w, room)
        self.split.setSizes([sum(self.split.sizes()) - w, w])
        self._sync()

    def toggle(self):
        self.unfold() if self.folded() else self.fold()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.folded():
            return
        if self.width() >= DOCK_MIN:
            self.open_w = self.width()           # remembered for unfolding
            self._sync()                         # re-elide the "next" labels for the new width
        else:                                    # squeezed: fold (after this resize is over, not in the middle of it)
            QTimer.singleShot(0, lambda: self.width() < DOCK_MIN and not self.folded() and self.fold(auto=True))

    def eventFilter(self, obj, e):
        # the splitter got wider (window maximised again...): bring back a dock that folded itself
        if e.type() == QEvent.Resize and self.auto and self.folded():
            QTimer.singleShot(0, lambda: self.unfold(auto=True))
        return False


def build(win):
    """Called once with the finished MainWindow (skins.build). Everything here only runs with this skin chosen."""
    seq = win.seqpage
    stack = win.stack
    i = stack.indexOf(seq)                       # 1 = SEQ + TRACK
    current = stack.currentIndex()

    # let the page's top bar measure its tightest layout now (it does so on its first resize anyway): until then its
    # minimum width is the full-size bar's, which next to the dock would make the window wider than the screen
    seq.topbar.refit()

    # SEQ + TRACK becomes [ the page | the history dock ] in a splitter, at the very same stack index
    split = QSplitter(Qt.Horizontal)
    split.setObjectName("nightglassSplit")       # (STYLESHEET gives its handle a glass line)
    split.setHandleWidth(7)
    split.setChildrenCollapsible(False)          # folding is done by the » button (a rail stays), not by dragging
    stack.removeWidget(seq)                      # (removeWidget only takes it out of the stack: seq lives on)
    split.addWidget(seq)
    seq.show()                                   # the stack had hidden it (not the current page): a splitter keeps
                                                 # a hidden child hidden, so show it again
    dock = UndoDock(win, split)
    split.addWidget(dock)
    split.setStretchFactor(0, 1)                 # a bigger window = a wider grid; the dock keeps its width
    split.setStretchFactor(1, 0)
    split.setSizes([1600, DOCK_W])
    stack.insertWidget(i, split)
    stack.setCurrentIndex(current)               # (inserting can move the current page)

    # Ctrl+H folds / unfolds the dock, only while SEQ + TRACK is open (the shortcut lives on the splitter)
    sc = QShortcut(QKeySequence("Ctrl+H"), split, activated=dock.toggle)
    sc.setContext(Qt.WidgetWithChildrenShortcut)

    # cyan notes: replace the CONTENTS of the shared list (a new list would only change this module's name for it)
    grid.BANK_COLS[:] = NOTE_COLS

    # navy glass over the note grid and the waveform (their backgrounds are hard-coded greys / black)
    GlassTint(seq.grid)
    GlassTint(win.samplepage.wave)

    # hard-coded brown-yellow "selected" colours in a few widgets' own stylesheets -> navy-cyan
    skins.recolor(win, RECOLOR)
    # the yellow section titles (OSCILLATOR, CHOP, PADS...) in SYNTH and SAMPLE + PROG -> cyan. Only those two
    # pages: MPC MODE's panel keeps its yellow function print, like the real MPC500 (it paints that, no stylesheet)
    for page in (win.synthpage, win.samplepage):
        skins.recolor(page, {"#ead04f": CYAN})

    # LIVE EDIT on / off changes the dock's hint line. Connected after the page's own _set_live, so by the time
    # this runs link.allow_writes already has the new value
    seq.writes.toggled.connect(lambda _on: dock._sync())

    # keep handles for tests and for poking around in the debug console
    win.nightglass_split, win.nightglass_dock = split, dock

    # the one-screen editor opens on SEQ + TRACK, not on MPC MODE
    win.set_mode(i)
