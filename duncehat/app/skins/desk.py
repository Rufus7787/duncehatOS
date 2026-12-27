"""
skins/desk.py - "Mixing Desk": duncehatOS as a studio mixing console.

Look: a warm mid-grey console body with dark recessed wells (lists, inputs, the remote strip), dark button caps,
cream fader caps and green / yellow / red LED meters. A light-grey body was tried first, but the SEQ grid paints its
pad-name column and rows in hard-coded near-black (grid.py), so the pad names went dark-on-black there and the
SAMPLE + PROG headings almost vanished: light grey can't look right on EVERY tab, warm mid-grey can.

Workflow "channel strips": a DESK page (the app opens on it) with one vertical strip per track of the current
sequence, like the channels of a mixing desk. Everything comes from the SEQ + TRACK page's live state (win.seqpage),
and everything that changes the MPC goes through that page's own methods, so LIVE EDIT, the busy checks and the undo
journal (HISTORY) work exactly as they do there:

    M / S      -> seqpage._mute_clicked / _solo_clicked      (and they mirror mutes / solos made anywhere else)
    SELECT     -> seqpage.select_on_mpc                      (the MPC goes to that track)
    OPEN       -> seqpage._focus + set_mode(1)               (highlight the track in SEQ + TRACK)
    fader      -> seqtools.plan_velocity + seqtools.run      (Tools > Velocity %: one undoable HISTORY row)
"""
from PySide6.QtCore import Qt, QTimer, QRectF
from PySide6.QtGui import QColor, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSlider,
                               QVBoxLayout, QWidget)

import skins
from theme import C

ID = "desk"
TITLE = "Mixing Desk"
BLURB = ("A studio mixing console: warm grey body, cream fader caps, LED meters. Opens on DESK: one channel strip "
         "per track (mute, solo, select, open, velocity fader).")

# --- colours -----------------------------------------------------------------------------------------------------
# Only the app's "chrome" changes. The MPC's own colours (body, caps, LCD, print) stay, so MPC MODE still looks like
# the hardware: a charcoal MPC standing on a grey desk.
PALETTE = {
    "bg":        "#58534c",   # the console body: warm mid-grey
    "chrome":    "#25221f",   # recessed wells: lists, input boxes, the remote strip (dark, like a meter bridge)
    "chrome_hi": "#3a3631",   # button caps: dark, so every white / yellow / red label on them stays readable
    "line":      "#7a736a",   # seams and button rims (lighter than the caps: a small bevel)
    "text":      "#f2ede2",   # cream print
    "text_dim":  "#d0c8b9",   # still readable on the grey body (about 4.5 : 1)
    "accent":    "#f0c840",   # console yellow (checked buttons, focus, the MPC's track)
    "accent2":   "#56c8ee",
}

# The desk's own colours (used only by this module, so they are plain constants)
CREAM, CREAM_LO = "#e9e3d5", "#b8b2a4"      # fader caps, OPEN cap
GREY_CAP = "#a19d95"                         # SELECT cap (like the MPC's grey buttons)
BRICK = "#b23a2c"                            # a lit MUTE (like the MPC's REC button)
WELL = "#1c1a17"                             # scribble strip / readouts: a dark window
LED_GREEN, LED_YELLOW, LED_RED = "#7cf03a", "#f0c840", "#ff4a3a"
NUM_GREEN = "#6fd24f"                        # green numbers, like the MPC's NUMERIC print

# Extra Qt style rules. They come after the normal ones, so on a tie they win. An #id rule beats the app's
# "QPushButton:checked" (an id counts more than a state), so the desk's M / S keep their own lit colours.
# (QListWidget QLabel: the track list's rows sit in a dark well, like the Original. Without it their labels take the
# grey body colour, and a muted track's hard-coded grey name (seqtrack.MUTED_GREY) would vanish into it.)
STYLESHEET = f"""
QPushButton:disabled, QComboBox:disabled {{ color: #8d877c; }}
QListWidget QLabel {{ background: #1d1b18; }}
QPushButton, QToolButton {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #47423c, stop:1 #34302b); }}
QFrame#deskBridge {{ background: {PALETTE['chrome']}; border-bottom: 1px solid #14120f; }}
QFrame#deskBridge QLabel, QFrame#deskStrip QLabel, QFrame#deskStrip QSlider {{ background: transparent; }}
QLabel#deskTitle {{ color: {PALETTE['accent']}; font-weight: bold; letter-spacing: 2px; font-size: 11px; }}
QLabel#deskSeq {{ color: {PALETTE['text']}; font-size: 16px; font-weight: 900; }}
QScrollArea#deskScroll {{ border: none; }}
QWidget#deskBed {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4d4943, stop:1 #423e38); }}
QLabel#deskEmpty {{ background: transparent; color: {PALETTE['text_dim']}; font-size: 14px; }}
QFrame#deskStrip {{ border: 1px solid #2e2b27; border-radius: 6px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #615c54, stop:0.5 #6c665d, stop:1 #5c574f); }}
QFrame#deskStrip[muted="true"] {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
    stop:0 #4f4b45, stop:0.5 #57524b, stop:1 #4b4741); }}
QFrame#deskStrip[mpc="true"] {{ border: 2px solid {PALETTE['accent']}; }}
QFrame#deskScribble {{ background: {WELL}; border: 1px solid #0d0c0a; border-radius: 3px; }}
QLabel#deskNum {{ color: {NUM_GREEN}; font-size: 18px; font-weight: 900; padding: 0 4px; border-radius: 3px; }}
QLabel#deskNum[mpc="true"] {{ background: {PALETTE['accent']}; color: #1b1b1e; }}
QLabel#deskName {{ color: {PALETTE['text']}; font-weight: bold; }}
QLabel#deskName[muted="true"] {{ color: #8f897e; font-weight: normal; }}
QLabel#deskProg {{ color: #b9b1a2; }}
QLabel#deskCnt {{ color: {NUM_GREEN}; }}
QLabel#deskRead {{ background: {WELL}; color: {NUM_GREEN}; border-radius: 3px; padding: 1px 4px;
    font-family: Consolas, 'DejaVu Sans Mono', monospace; }}
QLabel#deskRead[off="true"] {{ color: #a39b8c; }}
QPushButton#deskSelect, QPushButton#deskOpen {{ color: #1b1b1e; font-weight: bold; border: 1px solid #2a2723;
    border-radius: 3px; padding: 3px 4px;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #b3afa7, stop:1 {GREY_CAP}); }}
QPushButton#deskOpen {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #f6f1e6, stop:1 {CREAM_LO}); }}
QPushButton#deskSelect:hover, QPushButton#deskOpen:hover {{ border-color: {PALETTE['accent']}; }}
QPushButton#deskMute, QPushButton#deskSolo {{ font-weight: bold; font-size: 13px; padding: 2px 0; }}
QPushButton#deskMute:checked {{ background: {BRICK}; color: #fff4ee; border-color: #ff7a66; }}
QPushButton#deskMute:checked:disabled {{ background: #5e2a23; color: #d6aaa2; border-color: #7a3a30; }}
QPushButton#deskSolo:checked {{ background: {LED_YELLOW}; color: #1b1b1e; border-color: #fff0a0; }}
QSlider#deskFader::groove:vertical {{ background: #12100e; width: 6px; border-radius: 3px; border: 1px solid #070606; }}
QSlider#deskFader::handle:vertical {{ height: 26px; margin: 0 -11px; border-radius: 3px; border: 1px solid #5d584f;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #faf6ec, stop:0.46 {CREAM}, stop:0.47 #2a2723,
    stop:0.53 #2a2723, stop:0.54 #ddd7c9, stop:1 {CREAM_LO}); }}
QSlider#deskFader::handle:vertical:disabled {{ background: #8a8479; border-color: #4a463f; }}
"""


def _prop(w, name, value):
    """Set a dynamic property (used by the [name="true"] rules above) and let the style read it again."""
    if w.property(name) != value:
        w.setProperty(name, value)
        w.style().unpolish(w)
        w.style().polish(w)


# --- small painted parts -----------------------------------------------------------------------------------------
class Led(QWidget):
    """The activity LED at the top of a strip: flashes green when a note comes in, then fades (DeskPage ticks it)."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(16, 16)
        self.level = 0.0                      # 0 = dark, 1 = fully lit

    def hit(self, vel):
        self.level = max(self.level, 0.45 + 0.55 * min(127, vel) / 127)   # a harder hit = a brighter flash
        self.update()

    def decay(self):
        """One fade step. Returns True while still lit (the page stops its timer when every LED is dark)."""
        if self.level > 0:
            self.level = max(0.0, self.level - 0.12)
            self.update()
        return self.level > 0

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        off, on = QColor("#24301c"), QColor(LED_GREEN)
        k = self.level                        # mix the dark and the lit green by the level
        col = QColor(int(off.red() + (on.red() - off.red()) * k), int(off.green() + (on.green() - off.green()) * k),
                     int(off.blue() + (on.blue() - off.blue()) * k))
        if k > 0:                             # a soft glow around a lit LED
            g = QRadialGradient(8, 8, 8)
            glow = QColor(LED_GREEN)
            glow.setAlpha(int(120 * k))
            g.setColorAt(0, glow)
            g.setColorAt(1, QColor(0, 0, 0, 0))
            p.setBrush(g)
            p.setPen(Qt.NoPen)
            p.drawEllipse(0, 0, 16, 16)
        p.setBrush(col)
        p.setPen(QPen(QColor("#0d0c0a"), 1))
        p.drawEllipse(QRectF(3.5, 3.5, 9, 9))


class Meter(QWidget):
    """A column of LED segments: the track's average velocity (0..127). Green, then yellow, then red at the top,
    like a console's level meter. Read-only: it only shows what the notes are."""
    SEGS = 18

    def __init__(self):
        super().__init__()
        self.setFixedWidth(14)
        self.setMinimumHeight(120)
        self.value = 0

    def set(self, value):
        if value != self.value:
            self.value = value
            self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#14120f"))
        n, h = self.SEGS, self.height() - 4
        seg = h / n
        lit = round(self.value / 127 * n)
        for i in range(n):                    # i = 0 is the bottom segment
            col = QColor(LED_GREEN if i < n * 0.6 else LED_YELLOW if i < n * 0.83 else LED_RED)
            if i >= lit:
                col = col.darker(420)         # unlit: the same colour, very dark (you still see the scale)
            y = 2 + h - (i + 1) * seg
            p.fillRect(QRectF(3, y + 1, self.width() - 6, seg - 2), col)


class Fader(QSlider):
    """The velocity-scale fader: 25 % .. 200 %, 100 % (unity) in the middle of the travel feel. Only a mouse drag
    counts: the wheel and clicks on the slot do nothing (an accidental scroll must never rewrite notes), a
    double-click puts it back to 100 % without writing anything."""
    LO, HI, UNITY = 25, 200, 100

    def __init__(self):
        super().__init__(Qt.Vertical)
        self.setObjectName("deskFader")
        self.setRange(self.LO, self.HI)
        self.setValue(self.UNITY)
        self.setPageStep(0)                   # a click on the slot doesn't jump
        self.setSingleStep(5)
        self.setFocusPolicy(Qt.NoFocus)       # no keyboard steps either
        self.setFixedWidth(36)
        self.setMinimumHeight(120)

    def wheelEvent(self, e):
        e.ignore()                            # let the scroll area have the wheel

    def mousePressEvent(self, e):
        # Only a left-button drag counts. Qt's styles jump the handle to a MIDDLE-click (SH_Slider_AbsoluteSetButtons)
        # and the release would then scale the whole track: an accidental click must never rewrite notes
        if e.button() != Qt.LeftButton:
            e.ignore()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, _e):
        self.setValue(self.UNITY)

    def paintEvent(self, e):
        super().paintEvent(e)                 # the slot and the cream cap (style sheet), then the scale marks
        p = QPainter(self)
        cap, w = 26, self.width()
        travel = self.height() - cap
        for v in (200, 150, 100, 50, 25):
            y = cap / 2 + (self.HI - v) / (self.HI - self.LO) * travel
            unity = v == self.UNITY
            p.setPen(QPen(QColor(CREAM if unity else "#2a2723"), 2 if unity else 1))
            p.drawLine(0, int(y), 7 if unity else 5, int(y))
            p.drawLine(w - (7 if unity else 5), int(y), w, int(y))


class ElideLabel(QLabel):
    """A label that shortens a long text with '…' instead of making the strip wider (full text in the tooltip)."""

    def __init__(self, name):
        super().__init__()
        self.setObjectName(name)
        self.setMinimumWidth(1)

    def set(self, text):
        self.setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self):
        s = super().minimumSizeHint()
        s.setWidth(1)
        return s

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self.palette().color(self.foregroundRole()))   # the style sheet's colour ends up in the palette
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width())
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, text)


# --- one channel strip -------------------------------------------------------------------------------------------
class Strip(QFrame):
    """One track, top to bottom like a console channel: LED + number, scribble strip (name, program, notes),
    SELECT / OPEN, M / S, the meter + fader, the readouts. It only SHOWS state; the page does the actions."""

    def __init__(self, num, page):
        super().__init__()
        self.num = num
        self.setObjectName("deskStrip")
        self.notes = set()                   # MIDI note numbers this track's events play (activity LED)
        self.vels = []                       # velocities of its notes (meter + the fader's preview)
        self.avg = 0
        self.why = None                      # why the fader can't write now (None = it can)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        top = QHBoxLayout()                  # 1. the meter bridge: activity LED and the track number
        self.led = Led()
        self.led.setToolTip("Lights when a note from the MPC's MIDI OUT matches this track")
        self.num_lbl = QLabel(f"{num:02d}")
        self.num_lbl.setObjectName("deskNum")
        top.addWidget(self.led)
        top.addStretch(1)
        top.addWidget(self.num_lbl)
        lay.addLayout(top)

        scr = QFrame()                       # 2. the scribble strip: a small dark window with the names
        scr.setObjectName("deskScribble")
        sl = QVBoxLayout(scr)
        sl.setContentsMargins(6, 4, 6, 4)
        sl.setSpacing(1)
        self.name, self.prog = ElideLabel("deskName"), ElideLabel("deskProg")
        self.cnt = QLabel()
        self.cnt.setObjectName("deskCnt")
        for w in (self.name, self.prog, self.cnt):
            sl.addWidget(w)
        lay.addWidget(scr)

        self.select = QPushButton("SELECT")  # 3. SELECT / OPEN
        self.select.setObjectName("deskSelect")
        self.select.setToolTip("Select this track on the MPC (like a click in the SEQ + TRACK list)")
        self.open = QPushButton("OPEN")
        self.open.setObjectName("deskOpen")
        self.open.setToolTip("Highlight this track in SEQ + TRACK and go there")
        self.mute, self.solo = QPushButton("M"), QPushButton("S")   # 4. M / S
        self.mute.setObjectName("deskMute")
        self.solo.setObjectName("deskSolo")
        ms = QHBoxLayout()
        ms.setSpacing(4)
        for b in (self.mute, self.solo):
            b.setCheckable(True)
            ms.addWidget(b)
        for w in (self.select, self.open):
            w.setFocusPolicy(Qt.NoFocus)
            lay.addWidget(w)
        lay.addLayout(ms)

        fr = QHBoxLayout()                   # 5. meter + fader (they take the spare height)
        fr.setSpacing(6)
        self.meter = Meter()
        self.meter.setToolTip("Average velocity of this track's notes")
        self.fader = Fader()
        fr.addStretch(1)
        fr.addWidget(self.meter)
        fr.addWidget(self.fader)
        fr.addStretch(1)
        lay.addLayout(fr, 1)
        self.scale = QLabel()                # 6. readouts: the fader's setting and the average velocity
        self.read = QLabel()
        for w in (self.scale, self.read):
            w.setObjectName("deskRead")
            w.setAlignment(Qt.AlignCenter)
            lay.addWidget(w)

        # the buttons call the page (it knows the SEQ page); `lambda _=False` swallows Qt's "checked" argument
        self.select.clicked.connect(lambda _=False: page.select(num))
        self.open.clicked.connect(lambda _=False: page.open_track(num))
        self.mute.clicked.connect(lambda on: page.mute(num, on))
        self.solo.clicked.connect(lambda _=False: page.solo(num))
        self.fader.valueChanged.connect(self._preview)
        self.fader.sliderReleased.connect(lambda: page.scale(self))
        self._preview(Fader.UNITY)

    def update_from(self, row, track, vels, notes, why):
        """Copy what the SEQ page shows for this track. row = its TrackRow (seqtrack.py): reading the row's own
        buttons means a mute / solo changed anywhere (the list, the MPC, an undo) shows up here the same way."""
        self.name.set(row.name.text())
        self.prog.set(row.prog.text() or "no program")
        self.cnt.setText(f"{len(vels)} note{'' if len(vels) == 1 else 's'}")
        for mine, theirs in ((self.mute, row.mute), (self.solo, row.solo)):
            mine.blockSignals(True)          # a mirror, not a click: no clicked / toggled
            mine.setChecked(theirs.isChecked())
            mine.blockSignals(False)
            mine.setEnabled(theirs.isEnabled())       # (an app-made solo locks M, like in the list)
            mine.setToolTip(theirs.toolTip())
        muted = bool(track.get("muted"))
        _prop(self, "muted", muted)
        _prop(self.name, "muted", muted or not vels)    # muted or empty: a dimmed name, like the SEQ list
        self.vels, self.notes = vels, notes
        self.avg = round(sum(vels) / len(vels)) if vels else 0
        self.meter.set(self.avg)
        self.why = why or (None if vels else "No notes on this track")
        self.fader.setEnabled(self.why is None)
        self.fader.setToolTip(self.why or "Velocity scale: drag and let go = every note of this track × that %\n"
                                          "(Tools > Velocity %: one undoable HISTORY row). Double-click = 100 %.")
        self._preview(self.fader.value())

    def set_mpc(self, on):
        _prop(self, "mpc", on)
        _prop(self.num_lbl, "mpc", on)
        self.num_lbl.setToolTip("The MPC is on this track right now" if on else "")

    def _preview(self, v):
        """While dragging: what the average would become (the same rounding + 1..127 clamp as seqtools)."""
        if self.why:
            short = ("LIVE EDIT off" if "LIVE EDIT" in self.why else "no notes" if not self.vels else
                     "recording" if "recording" in self.why else "busy")
            self.scale.setText(short)
        else:
            self.scale.setText(f"VEL ×{v}%")
        _prop(self.scale, "off", bool(self.why))
        new = round(sum(max(1, min(127, round(x * v / 100))) for x in self.vels) / len(self.vels)) if self.vels else 0
        self.read.setText(f"avg {self.avg if self.vels else '—'}" + (f"→{new}" if v != Fader.UNITY and self.vels
                                                                      else ""))


# --- the DESK page -----------------------------------------------------------------------------------------------
class DeskPage(QWidget):
    """The strips side by side (scrolls sideways when there are many), under a dark meter bridge."""

    def __init__(self, win):
        super().__init__()
        self.win, self.sp, self.link = win, win.seqpage, win.link
        self.strips = {}                     # track number -> Strip, in track order
        self._dirty = True                   # something changed while the page was hidden: refresh when shown
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        bridge = QFrame()                    # the meter bridge: title, sequence, LIVE EDIT
        bridge.setObjectName("deskBridge")
        bl = QHBoxLayout(bridge)
        bl.setContentsMargins(14, 8, 14, 8)
        bl.setSpacing(12)
        t = QLabel("MIXING DESK")
        t.setObjectName("deskTitle")
        self.seq_lbl = QLabel("—")
        self.seq_lbl.setObjectName("deskSeq")
        self.info = QLabel("waiting for the MPC's sequence…")
        self.info.setStyleSheet(f"color: {C['text_dim']};")
        self.live_btn = QPushButton()        # mirrors the SEQ page's LIVE EDIT button (and flips it)
        self.live_btn.setCheckable(True)
        self.live_btn.setFocusPolicy(Qt.NoFocus)
        self.live_btn.setToolTip("LIVE EDIT: may the app change the MPC's memory? (the same switch as in SEQ + TRACK)")
        self.live_btn.clicked.connect(self._live_clicked)
        for w in (t, self.seq_lbl, self.info):
            bl.addWidget(w)
        bl.addStretch(1)
        bl.addWidget(self.live_btn)
        lay.addWidget(bridge)

        self.scroll = QScrollArea()          # the strips: side by side, a scroll bar when they don't fit
        self.scroll.setObjectName("deskScroll")
        self.scroll.setWidgetResizable(True)
        self.bed = QWidget()
        self.bed.setObjectName("deskBed")
        self.row = QHBoxLayout(self.bed)
        self.row.setContentsMargins(14, 12, 14, 12)
        self.row.setSpacing(8)
        self.empty = QLabel("No sequence read yet: the strips appear once the MPC's sequence is in.")
        self.empty.setObjectName("deskEmpty")
        self.row.addWidget(self.empty)
        self.row.addStretch(1)
        self.scroll.setWidget(self.bed)
        lay.addWidget(self.scroll, 1)
        hint = QLabel("M / S = mute / solo on the MPC (Ctrl+click S: add to the solo) · SELECT = the MPC goes to "
                      "the track · OPEN = show it in SEQ + TRACK · fader = scale the track's velocities "
                      "(LIVE EDIT, undo in HISTORY) · LED = notes coming in from the MPC")
        hint.setWordWrap(True)
        hint.setContentsMargins(14, 4, 14, 6)
        hint.setStyleSheet(f"color: {C['text_dim']};")
        lay.addWidget(hint)

        # One refresh for a burst of changes: every signal only (re)starts this 0 ms timer, so the refresh runs
        # once, after the SEQ page has finished its own update (e.g. LiveSeq emits mutes_changed BEFORE the solo's
        # done() updates the page: reading right away would show the old state).
        self._later = QTimer(self)
        self._later.setSingleShot(True)
        self._later.setInterval(0)
        self._later.timeout.connect(self.refresh)
        live = self.sp.live
        for sig in (live.changed, live.header_changed, live.mutes_changed, live.notes_written,
                    self.sp.writes.toggled):
            sig.connect(self.later)
        model = self.sp.tracks.model()       # the SEQ page refills its track list after EVERY change of the
        for sig in (model.modelReset, model.rowsInserted, model.rowsRemoved):   # tracks (_fill_tracks): one hook
            sig.connect(self.later)          # for reads, edits, undo, the 48 button, a track listed later...
        self.link.state_changed.connect(self._mark_mpc)    # the MPC's current track (read with the LEDs)
        self.link.note_in.connect(self._note_in)
        self._leds = QTimer(self)            # fades the activity LEDs; runs only while one is lit
        self._leds.setInterval(40)
        self._leds.timeout.connect(self._fade)
        self._mpc_seen = None
        self._live_label()

    # ---- watching the MPC while this page is shown
    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self._activate)  # after the stack's hide of the old page (that may switch it off)
        self.later()

    def hideEvent(self, e):
        super().hideEvent(e)
        QTimer.singleShot(0, self._deactivate)

    def _activate(self):
        """LiveSeq only watches the MPC while someone shows its data (`active`, normally set by the SEQ page when it
        is shown). This page shows it too, so it switches the watch on here, with the same slower LED reads."""
        if self.isVisible():
            self.sp.live.active = True
            self.link.set_led_interval(500)

    def _deactivate(self):
        if not self.isVisible() and not self.sp.isVisible():    # (going to SEQ + TRACK: it keeps watching)
            self.sp.live.active = False
            self.link.set_led_interval(250)

    # ---- refresh: rebuild the strips when the tracks change, else only update them
    def later(self, *_):
        self._later.start()

    def refresh(self):
        if not self.isVisible():
            self._dirty = True               # nobody looks: do it when the page is shown again
            return
        self._dirty = False
        import seqtools as T                 # here, not at the top: seqtools imports grid, which must only be
        sp, live = self.sp, self.sp.live     # imported after the skin's colours are in
        nums = sorted(sp.rows)               # the tracks the SEQ page lists (with notes, set up, or pinned)
        if nums != list(self.strips):
            self._rebuild(nums)
        p = sp.holder.pattern if sp.holder.patterns else None
        vels = {}                            # track -> velocities of its notes, as the grid shows them
        for n in (p.notes.values() if p else ()):
            vels.setdefault(n.track, []).append(n.vel)
        notes = {}                           # track -> the MIDI note numbers its events play (activity LED)
        for e in (live.seq or {}).get("notes", ()):
            notes.setdefault(e["track"], set()).add(e["note"])
        why = T.why_not(live, "notes")       # None when a velocity job could start now (LIVE EDIT, idle)
        for num, st in self.strips.items():
            st.update_from(sp.rows[num], p.tracks.get(num, {}) if p else {}, vels.get(num, []),
                           notes.get(num, set()), why)
        seq = live.seq
        self.seq_lbl.setText(seq["name"] if seq else "—")
        bpm = f"{seq['tempo']:.1f}" if seq and seq.get("tempo") else "—"   # (None: tempo not readable)
        self.info.setText(f"{seq['bars']} bars · {bpm} bpm · {len(nums)} track"
                          f"{'' if len(nums) == 1 else 's'}" if seq else "waiting for the MPC's sequence…")
        self._live_label()
        self._mpc_seen = None                # (new strips: draw the MPC's track again)
        self._mark_mpc()

    def _rebuild(self, nums):
        for st in self.strips.values():      # take the old strips out (deleteLater: Qt frees them safely)
            self.row.removeWidget(st)
            st.deleteLater()
        self.strips = {}
        self.empty.setVisible(not nums)
        for i, num in enumerate(nums):
            st = Strip(num, self)
            st.ensurePolished()              # (the style sheet's font) -> a width that fits the readouts
            st.setFixedWidth(max(118, st.fontMetrics().horizontalAdvance("avg 127→127") + 44))
            self.row.insertWidget(1 + i, st)   # after the (hidden) empty label, before the stretch
            self.strips[num] = st

    def _mark_mpc(self):
        t = self.link.mpc_track
        if t != self._mpc_seen:              # state_changed comes often (LEDs, transport): only act on a change
            self._mpc_seen = t
            for num, st in self.strips.items():
                st.set_mpc(num == t)

    def _live_label(self):
        on = self.link.allow_writes
        self.live_btn.setChecked(on)
        self.live_btn.setText("●  LIVE EDIT: ON" if on else "○  LIVE EDIT: OFF")
        self.live_btn.setStyleSheet(f"QPushButton {{ font-weight: bold; color: {C['danger'] if on else C['text_dim']};"
                                    f" padding: 4px 12px; }}")

    def _live_clicked(self, on):
        self.sp.writes.setChecked(on)        # the SEQ page's own switch (its toggled -> _set_live: log + message)
        self._live_label()
        self.later()

    # ---- actions: all through the SEQ page's own methods
    def mute(self, num, on):
        self.sp._mute_clicked(num, on)       # LIVE EDIT / busy checks, undo journal, HISTORY row: all in there
        self.later()                         # a refused click: the SEQ page put its M back, mirror that

    def solo(self, num):
        add = bool(QApplication.keyboardModifiers() & (Qt.ControlModifier | Qt.ShiftModifier))
        self.sp._solo_clicked(num, add)
        self.later()

    def select(self, num):
        self.sp.select_on_mpc(num)           # the checked track select (DATA wheel on the MPC's track field)

    def open_track(self, num):
        if num not in self.sp.rows:
            return
        self.sp._focus(num)                  # highlight it in the list + grid, like the note menu's "Go to track"
        self.win.set_mode(1)
        self.win.say(f"SEQ + TRACK · track {num:02d} highlighted (opened from the DESK)")

    def scale(self, st):
        """Fader let go: every note of the track × the fader's %, as ONE seqtools job (= one undoable HISTORY row),
        then the fader springs back to 100 % (it's a trim: each move scales what is there now)."""
        import seqtools as T
        pct, live = st.fader.value(), self.sp.live
        st.fader.setValue(Fader.UNITY)
        if pct == Fader.UNITY or st.why:
            return
        mine = [n for n in (live.seq or {}).get("notes", ()) if n["track"] == st.num]
        plan = T.plan_velocity(live, mine, "mul", pct)
        if isinstance(plan, dict):
            plan["label"] = f"Track {st.num:02d}: {plan['label']}"   # (our own plan dict: a clearer HISTORY row)
        T.run(self.sp, plan)                 # refusals / progress go to the status line via the page's message

    # ---- activity LEDs
    def _note_in(self, note, vel, _ch):
        """A note came in from the MPC. It isn't tagged with a track, so this is a guess: light every track whose
        events play that note number, and the MPC's current track (live pad hits play through it)."""
        if not vel or not self.isVisible():
            return
        for num, st in self.strips.items():
            if note in st.notes or num == self.link.mpc_track:
                st.led.hit(vel)
        if not self._leds.isActive():
            self._leds.start()

    def _fade(self):
        lit = [st.led.decay() for st in self.strips.values()]
        if not any(lit):
            self._leds.stop()                # all dark: no timer running until the next note


def build(win):
    """Called once with the finished window: add the DESK page and open the app on it."""
    page = DeskPage(win)
    i = skins.add_page(win, "DESK", page, message="DESK · one strip per track · M / S / SELECT / OPEN · "
                       "fader = velocity × % (LIVE EDIT)", remote=True)
    win.desk = page                          # (handy for tests and the debug server)
    win.set_mode(i)
