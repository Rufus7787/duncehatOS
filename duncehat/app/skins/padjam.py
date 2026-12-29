"""
skins/padjam.py - "Pad Jam": the MPC500's own hardware look, and a JAM page for playing pads with friends.

Look      charcoal body, big grey rubber pads, brick-red REC / OVERDUB caps, yellow function print, green numbers.
          Warm app chrome and a slightly bigger font everywhere.
Workflow  "pads first": the app opens on JAM (the last button on the mode switch, Ctrl+8).
    left   the 12 pads in the MPC500's layout (taken from mpc_panel.py) + FULL LEVEL + PAD BANK A-D.
           Click = hit (higher on the pad = harder), release = pad up. Keys 1 2 3 / Q W E / A S D / Z X C like
           MPC MODE (Shift = 127). Right-click a pad = pick it without playing it.
           Each pad: its name (A01), the sample name the MPC reported, a flash when a note for it comes in from the
           MPC, and a mini strip of its hits in the current sequence on the highlighted track.
    right  a second LCD (scroll on it = DATA wheel), big transport keys, the 16 steps of bar 1 for the picked pad
           and "EDIT IN SEQ + TRACK" (jumps to page 1 with that pad picked).
What it changes on the MPC: only what the MPC MODE panel changes too, through the same Link calls (link.pad, link.tap,
link.wheel). The pattern is read from SEQ + TRACK's live copy and never written: no notes are made from this page.
"""
import time

from PySide6.QtCore import Qt, QRectF, QPointF, QTimer, Signal
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QLinearGradient
from PySide6.QtWidgets import (QWidget, QAbstractButton, QLabel, QHBoxLayout, QVBoxLayout, QGridLayout,
                               QSizePolicy)

import skins
from theme import C
from lcd import LcdWidget
from mpc_panel import MpcPanel, PAD_INFO, PAD_KEYS, build_controls, led, speckle, text as ink
from model import PPQ
from grid import pad_label

ID = "padjam"
TITLE = "Pad Jam"
BLURB = ("The MPC500's own hardware: charcoal, grey rubber pads, brick-red REC. Opens on a JAM page: "
         "12 big pads, LCD, transport and the picked pad's steps, for jamming with friends.")

# theme.C colours this skin changes (theme.py lists them all). Mostly the app chrome: warmer, a bit lighter lines,
# so it feels like the same charcoal plastic as the MPC instead of a cold black.
PALETTE = {
    "bg":        "#141312",
    "chrome":    "#1d1c1a",
    "chrome_hi": "#282623",
    "line":      "#3b3833",
    "text":      "#ece7dc",
    "text_dim":  "#a49e92",
    "body":      "#1e1d1c",
    "body_hi":   "#2a2927",
    "body_edge": "#403e3a",
    "pad":       "#a8a59e",      # rubber: a touch warmer than the Original
    "pad_hi":    "#c0bdb5",
    "pad_lo":    "#7c7a74",
    "pad_hit":   "#efe9da",
    "danger":    "#e4563f",      # REC print: brick red, but light enough to read on the dark chrome
}

# Extra Qt style rules, added after the normal ones: warm "checked" buttons, and transparent labels on the JAM page
# (the page paints its own charcoal body behind them). The bigger type is on the JAM page only: the other pages are
# laid out tight for 12 px (13 px cut "click = select on MPC" and the sequence names in SEQ + TRACK).
STYLESHEET = f"""
QPushButton:checked, QToolButton:checked {{ background: #3a2620; border-color: {C['label_fn']}; color: {C['label_fn']}; }}
QMenu::item:selected {{ background: #3a2620; color: {C['label_fn']}; }}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{ selection-background-color: #3a2620; }}
#jam QLabel {{ background: transparent; }}
#jamright {{ background: {C['body_hi']}; border: 1px solid {C['body_edge']}; border-radius: 10px; }}
"""

VEL_RANGE = 85          # top of a pad = 127, bottom = 127 - 85 = 42 (the same curve as the MPC MODE panel)
GLOW_S = 0.5            # how long a hit flashes (seconds)


def pad_grid():
    """{pad 0..11: (row, col)} with row 0 at the top, read from the MPC MODE panel's own pad rectangles
    (so this page always has the same layout as the hardware drawing: pads 10-12 on top, 1-3 at the bottom)."""
    pads = [c for c in build_controls() if c.kind == "pad"]
    rows = sorted({c.rect.top() for c in pads})
    cols = sorted({c.rect.left() for c in pads})
    return {c.key: (rows.index(c.rect.top()), cols.index(c.rect.left())) for c in pads}


def colour(name):
    """A theme colour by name, or a plain '#rrggbb'."""
    return QColor(C.get(name, name))


# ---------------------------------------------------------------------------------------------- a key cap
class Cap(QAbstractButton):
    """A plastic key like the MPC's: shadow, gradient body, rim light, print, optional LED in the corner.
    lit = function -> True when the LED should be on (e.g. lambda: link.playing)."""
    STYLES = {   # style -> (top colour, bottom colour, print colour)
        "cream": ("cream", "cream_lo", "#2b2a27"),
        "red":   ("red_btn", "red_btn_lo", "label"),
        "grey":  ("grey_btn", "grey_btn_lo", "#1f1e1c"),
    }

    def __init__(self, label, style="cream", led_colour=None, lit=None, sub="", height=56, font=15):
        super().__init__()
        self.setText(label)
        self.kind, self.led_colour, self.lit, self.sub, self.font_px = style, led_colour, lit, sub, font
        self.flash = 0.0                          # time of a note in this bank (bank caps glow briefly)
        self.setFocusPolicy(Qt.NoFocus)           # the keyboard stays with the pads
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(height)
        self.setMinimumWidth(60)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        return self.minimumSize()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        top, low, print_c = self.STYLES[self.kind]
        r = QRectF(self.rect()).adjusted(4, 3, -4, -6)
        down = self.isDown()
        on = self.isChecked() or bool(self.lit and self.lit())
        rad = 6.0
        p.setPen(Qt.NoPen)
        if not down:                              # drop shadow: the cap stands up from the body
            p.setBrush(QColor(0, 0, 0, 140))
            p.drawRoundedRect(r.translated(1, 3), rad, rad)
        rr = r.translated(0, 2) if down else r
        g = QLinearGradient(rr.topLeft(), rr.bottomLeft())
        t, l = colour(top), colour(low)
        if down:
            t, l = t.darker(115), l.darker(110)
        g.setColorAt(0, t.lighter(110))
        g.setColorAt(0.5, t)
        g.setColorAt(1, l)
        p.setBrush(QBrush(g))
        p.drawRoundedRect(rr, rad, rad)
        p.setPen(QPen(QColor(255, 255, 255, 80 if not down else 30), 1))   # rim light on the top edge
        p.drawLine(QPointF(rr.left() + rad, rr.top() + 1), QPointF(rr.right() - rad, rr.top() + 1))
        if time.perf_counter() - self.flash < GLOW_S:                         # a note came in for this bank
            p.setPen(QPen(colour("label_fn"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rr.adjusted(-2, -2, 2, 2), rad + 2, rad + 2)
        if self.led_colour:
            led(p, rr.left() + 13, rr.top() + 12, on, C[self.led_colour], r=4.0)
        # the print: centred; a small second line (key hint) at the bottom
        cy = rr.center().y() - (6 if self.sub else 0)
        ink(p, self.text(), rr.center().x() + (6 if self.led_colour else 0), cy, self.font_px, C.get(print_c, print_c))
        if self.sub:
            ink(p, self.sub, rr.center().x(), rr.bottom() - 11, 12, C.get(print_c, print_c), bold=False)


# ---------------------------------------------------------------------------------------------- the 12 pads
class PadField(QWidget):
    """The 12 pads, painted big. It only reports what you do (hit / pick / keys); the page decides what to send."""
    hit = Signal(int, int)          # pad 0..11 of the current bank, velocity (0 = pad up)
    picked = Signal(int)            # right-click: pick a pad for the step row without playing it
    key = Signal(str)               # BANK_A..D, PLAY_STOP, PLAY_START (F1-F4, Space, Home: like MPC MODE)

    KEYS = {Qt.Key_F1: "BANK_A", Qt.Key_F2: "BANK_B", Qt.Key_F3: "BANK_C", Qt.Key_F4: "BANK_D",
            Qt.Key_Space: "PLAY_STOP", Qt.Key_Home: "PLAY_START"}

    def __init__(self, page):
        super().__init__()
        self.page = page                # reads its state when painting (bank, names, hits, glow, held, picked pad)
        self.layout_ = pad_grid()
        self.rects = {}                 # pad -> QRectF, worked out in resizeEvent
        self.down = None                # pad under the mouse button
        self.tile = speckle(160, 160, seed=11)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(520, 420)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)

    # ---- geometry: as big as the space allows, rubber-pad shaped (MPC pads are ~1.4 x as wide as high)
    def resizeEvent(self, e):
        w, h = self.width(), self.height()
        band, gap = 30, 16              # print line above each pad, space between pads
        above, below = 14, 24           # the plate's edge above the top print line / below the bottom pads
        ph = (h - 8 - above - below - 4 * band - 3 * gap) / 4
        pw = ph * 1.45
        if 3 * pw + 2 * gap * 1.6 > w - 40:           # too wide for the space: size from the width instead
            pw = (w - 40 - 2 * gap * 1.6) / 3
            ph = pw / 1.45
        x0 = (w - (3 * pw + 2 * gap * 1.6)) / 2
        y0 = (h - (4 * (ph + band) + 3 * gap + above + below)) / 2 + above
        self.rects = {i: QRectF(x0 + c * (pw + gap * 1.6), y0 + band + r * (ph + band + gap), pw, ph)
                      for i, (r, c) in self.layout_.items()}
        super().resizeEvent(e)

    def pad_at(self, pos):
        for i, r in self.rects.items():
            if r.adjusted(-4, -4, 4, 4).contains(pos):
                return i
        return None

    # ---- painting
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.rects:
            return
        pg = self.page
        now = time.perf_counter()
        # the plate the pads sit in: a slightly raised charcoal panel with a bevel
        allr = QRectF()
        for r in self.rects.values():
            allr = allr.united(r)
        plate = allr.adjusted(-28, -44, 28, 24)      # 44 = print line (30) + the edge above it (14)
        p.setPen(QPen(colour("body_edge"), 1.5))
        p.setBrush(colour("body"))
        p.drawRoundedRect(plate, 14, 14)
        p.save()
        p.setClipRect(plate.adjusted(2, 2, -2, -2))
        p.drawTiledPixmap(plate, self.tile)
        p.restore()
        for i, r in self.rects.items():
            self._print(p, i, r)
            self._pad(p, i, r, now, pg)

    def _print(self, p, i, r):
        """The panel print above a pad: PAD n in white, its MODE function in yellow, its NUMERIC digit in green."""
        top, fn, num, _letters = PAD_INFO[i + 1]
        y = r.top() - 14
        ink(p, f"PAD {i + 1}", r.left() + 2, y, 14, C["label"], align="l")
        right = r.right() - 2
        if num:
            right -= ink(p, num, right, y, 14, C["label_num"], align="r") + 8
        ink(p, fn, right, y, 13, C["label_fn"], align="r")

    def _pad(self, p, i, r, now, pg):
        held = i in pg.held
        a = pg.link.bank * 12 + i                 # absolute pad 0..47
        p.save()
        p.setPen(Qt.NoPen)
        # gutter (brick red around the picked pad: that's the one the step row shows)
        p.setBrush(colour("red_btn") if i == pg.sel else QColor(0, 0, 0, 170))
        p.drawRoundedRect(r.adjusted(-5, -5, 5, 5), 10, 10)
        if not held:
            p.setBrush(QColor(0, 0, 0, 120))
            p.drawRoundedRect(r.translated(1, 3), 8, 8)
        rr = r.translated(0, 2.5) if held else r
        g = QLinearGradient(rr.topLeft(), rr.bottomLeft())
        base = colour("pad").darker(108) if held else colour("pad")
        g.setColorAt(0, base if held else colour("pad_hi"))
        g.setColorAt(0.14, base)
        g.setColorAt(1, colour("pad_lo"))
        p.setBrush(QBrush(g))
        p.drawRoundedRect(rr, 8, 8)
        p.setPen(QPen(QColor(0, 0, 0, 60), 1.2))  # soft rubber edge
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rr.adjusted(1, 1, -1, -1), 7, 7)
        # hit flash: from your click/key or from a note the MPC sends (link.note_in)
        glow = pg.glow.get(i)
        if glow:
            t, vel = glow
            k = 1.0 if held else max(0.0, 1.0 - (now - t) / GLOW_S)
            if k > 0:
                p.setPen(Qt.NoPen)
                c = colour("pad_hit")
                c.setAlpha(int(200 * k * (0.35 + vel / 196)))
                p.setBrush(c)
                p.drawRoundedRect(rr, 8, 8)
                p.setPen(QPen(colour("label_fn"), 3 * k))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rr.adjusted(-2, -2, 2, 2), 9, 9)
        # print on the rubber, like pencil: pad name, key sticker / velocity, sample name
        dark, mid = "#3e3d3a", "#5c5a56"
        s = max(0.75, min(1.4, rr.height() / 150))      # text grows with the pad
        ink(p, pad_label(a), rr.left() + 12, rr.top() + 18 * s, 21 * s, dark, align="l")
        if held:
            ink(p, f"vel {pg.held[i]}", rr.right() - 12, rr.top() + 18 * s, 15 * s, C["red_btn"], align="r")
        else:
            ink(p, PAD_KEYS[i + 1], rr.right() - 12, rr.top() + 18 * s, 15 * s, mid, align="r")
        name = pg.pad_name(a)
        if name:
            ink(p, name[:16], rr.center().x(), rr.center().y() - 2 * s, 20 * s, dark)
        self._strip(p, QRectF(rr.left() + 12, rr.bottom() - 26 * s, rr.width() - 24, 15 * s), a, pg)
        if i == self._hover and not held:
            p.setPen(QPen(QColor(255, 255, 255, 90), 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rr.adjusted(-1, -1, 1, 1), 8, 8)
        p.restore()

    _hover = None

    def _strip(self, p, r, a, pg):
        """Mini strip: this pad's hits in the whole sequence (highlighted track), bar lines, the playhead."""
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#2a2927"))
        p.drawRoundedRect(r, 3, 3)
        length = max(1, pg.length)
        bar = pg.beats * PPQ
        p.setPen(QPen(QColor("#4c4a46"), 1))
        for b in range(1, max(1, length // bar)):                 # bar lines (skipped when there are too many)
            if length // bar > 32:
                break
            x = r.left() + r.width() * b * bar / length
            p.drawLine(QPointF(x, r.top() + 2), QPointF(x, r.bottom() - 2))
        green = colour("label_num")
        for tick, vel in pg.hits.get(a, ()):
            x = r.left() + 2 + (r.width() - 4) * min(tick, length - 1) / length
            hh = (r.height() - 4) * (0.35 + 0.65 * vel / 127)
            p.fillRect(QRectF(x, r.bottom() - 2 - hh, 2.2, hh), green)
        pos = pg.playhead()
        if pos is not None:
            x = r.left() + r.width() * pos / length
            p.setPen(QPen(colour("label_fn"), 1.6))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))

    # ---- mouse: press = hit with a velocity from the height on the pad, release = pad up
    def mousePressEvent(self, e):
        self.setFocus()
        i = self.pad_at(e.position())
        if i is None:
            return
        if e.button() == Qt.RightButton:
            self.picked.emit(i)
            return
        if e.button() != Qt.LeftButton:
            return
        r = self.rects[i]
        rel = max(0.0, min(1.0, (e.position().y() - r.top()) / r.height()))   # 0 = top edge, 1 = bottom edge
        self.down = i
        self.hit.emit(i, int(round(127 - rel * VEL_RANGE)))

    def mouseReleaseEvent(self, e):
        if self.down is not None and e.button() == Qt.LeftButton:
            i, self.down = self.down, None
            self.hit.emit(i, 0)

    def mouseMoveEvent(self, e):
        h = self.pad_at(e.position())
        if h != self._hover:
            self._hover = h
            self.update()

    def leaveEvent(self, e):
        self._hover = None
        self.update()

    # ---- keyboard: the same pad keys as MPC MODE (mpc_panel.MpcPanel.PADKEYS)
    def keyPressEvent(self, e):
        if e.isAutoRepeat():
            return
        k = e.key()
        if k in MpcPanel.PADKEYS:
            self.hit.emit(MpcPanel.PADKEYS[k], 127 if e.modifiers() & Qt.ShiftModifier else 100)
        elif k in self.KEYS:
            self.key.emit(self.KEYS[k])
        else:
            super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if not e.isAutoRepeat() and e.key() in MpcPanel.PADKEYS:
            self.hit.emit(MpcPanel.PADKEYS[e.key()], 0)

    def focusOutEvent(self, e):
        self.page.release_all()          # a key held while the focus moves away would never send its pad up
        super().focusOutEvent(e)


# ---------------------------------------------------------------------------------------------- 16 steps (read-only)
class StepRow(QWidget):
    """Bar 1 of the picked pad in 16ths: a lit (brick red) step = the pad has a hit there on the highlighted track.
    Read-only: to change notes use SEQ + TRACK."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setMinimumHeight(118)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def steps(self):
        """{step 0..15: loudest velocity} of the picked pad in bar 1 (nearest 16th; swung notes land on their step)."""
        pg = self.page
        six = PPQ // 4                                   # ticks per 16th note
        out = {}
        for tick, vel in pg.hits.get(pg.link.bank * 12 + pg.sel, ()):
            s = (tick + six // 2) // six
            if s < min(16, pg.beats * 4) and tick < pg.beats * PPQ:
                out[s] = max(vel, out.get(s, 0))
        return out

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pg = self.page
        n = min(16, pg.beats * 4)                         # 3/4 has 12 steps in a bar
        lit = self.steps()
        pos = pg.playhead()
        now_step = int(pos % (pg.beats * PPQ)) // (PPQ // 4) if pos is not None else None
        gap, group = 4, 10
        cw = (self.width() - 2 - 15 * gap - 3 * group) / 16
        for s in range(16):
            x = 1 + s * (cw + gap) + (s // 4) * group
            ink(p, str(s + 1), x + cw / 2, 10, 13 if s % 4 == 0 else 11,
                C["label_num"] if s % 4 == 0 else C["text_dim"])
            r = QRectF(x, 22, cw, self.height() - 26)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 130))
            p.drawRoundedRect(r.translated(0, 2), 4, 4)
            g = QLinearGradient(r.topLeft(), r.bottomLeft())
            if s >= n:                                    # past the end of a short bar
                g.setColorAt(0, QColor("#2a2927"))
                g.setColorAt(1, QColor("#201f1d"))
            elif s in lit:
                k = 0.55 + 0.45 * lit[s] / 127           # louder = brighter red
                g.setColorAt(0, colour("red_btn").lighter(int(100 + 40 * k)))
                g.setColorAt(1, colour("red_btn_lo"))
            else:
                g.setColorAt(0, QColor("#4a4844"))
                g.setColorAt(1, QColor("#33312e"))
            p.setBrush(QBrush(g))
            p.drawRoundedRect(r, 4, 4)
            if s in lit:
                led(p, r.center().x(), r.top() + 9, True, C["led_red"], r=3.0)
            if s == now_step:
                p.setPen(QPen(colour("label_fn"), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(-1, -1, 1, 1), 5, 5)


# ---------------------------------------------------------------------------------------------- the JAM page
class JamPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.setObjectName("jam")
        self.win, self.link, self.sp = win, win.link, win.seqpage
        self.sel = 0                    # picked pad (0..11 in the current bank): the step row shows it
        self.held = {}                  # pad -> velocity, while it is down (mouse or key)
        self.glow = {}                  # pad -> (time, velocity) of its last hit
        self.hits = {}                  # absolute pad 0..47 -> [(tick, velocity)] on the highlighted track
        self.length, self.beats = 2 * 4 * PPQ, 4
        self._n = 0
        self.tile = speckle(160, 160, seed=5)

        # --- left: title + sequence line, the pads, FULL LEVEL + PAD BANK
        title = QLabel("PAD JAM")
        title.setStyleSheet(f"color: {C['label_fn']}; font-size: 28px; font-weight: 900; letter-spacing: 4px;")
        self.info = QLabel()
        self.info.setStyleSheet(f"color: {C['text']}; font-size: 17px;")
        self.info.setTextFormat(Qt.RichText)
        head = QHBoxLayout()
        head.addWidget(title)
        head.addSpacing(24)
        head.addWidget(self.info, 1)

        self.pads = PadField(self)
        self.pads.hit.connect(self.play)
        self.pads.picked.connect(self._pick)
        self.pads.key.connect(self._key)

        self.full = Cap("FULL LEVEL", "cream", "led_red", lit=lambda: self.link.full_level, sub="always 127",
                        height=60)
        self.full.setFixedWidth(200)
        self.full.setCheckable(True)
        self.full.setToolTip("Every hit from this page at velocity 127 (only in the app: the MPC's own FULL LEVEL key "
                             "is not touched). Also lit when the MPC's FULL LEVEL is on.")
        self.full.toggled.connect(lambda on: self.win.say("FULL LEVEL " + ("on: every hit at 127" if on else
                                                                          "off: higher on the pad = harder")))
        self.banks = []
        bank_row = QHBoxLayout()
        bank_row.setSpacing(6)
        bank_row.addStretch(1)
        bank_row.addWidget(self.full)
        bank_row.addSpacing(18)
        lbl = QLabel("PAD\nBANK")
        lbl.setStyleSheet(f"color: {C['label']}; font-size: 13px; font-weight: bold;")
        bank_row.addWidget(lbl)
        for b, name in enumerate("ABCD"):
            cap = Cap(name, "cream", "led_green", lit=lambda b=b: self.link.bank == b, sub=f"F{b + 1}",
                      height=60, font=20)
            cap.clicked.connect(lambda _=False, k=f"BANK_{name}": self._key(k))
            cap.setToolTip(f"PAD BANK {name} (F{b + 1}): pads {name}01-{name}12")
            cap.setFixedWidth(110)
            self.banks.append(cap)
            bank_row.addWidget(cap)
        bank_row.addStretch(1)

        left = QVBoxLayout()
        left.setSpacing(10)
        left.addLayout(head)
        left.addWidget(self.pads, 1)
        left.addLayout(bank_row)

        # --- right: LCD, transport, steps of the picked pad
        right = QWidget()
        right.setObjectName("jamright")
        right.setAttribute(Qt.WA_StyledBackground, True)
        right.setFixedWidth(600)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(20, 18, 20, 18)
        rl.setSpacing(10)
        self.lcd = LcdWidget()
        self.lcd.setFixedHeight(127)                    # (it keeps the LCD's 4.4 : 1 shape)
        self.lcd.setToolTip("Live copy of the MPC's LCD. Scroll on it = DATA wheel.")
        st = win.mirror.state                      # start with what the main mirror shows now
        self.lcd.set_display(list(st.codes), st.cursor)
        self.link.display.connect(self.lcd.set_display)
        self.lcd.wheel_turned.connect(lambda d: (self.link.wheel(d), self.link.sent.emit(f"DATA {d:+d}")))
        rl.addWidget(self._heading("LCD", "scroll on it = DATA wheel"))
        rl.addWidget(self.lcd)
        rl.addSpacing(8)
        rl.addWidget(self._heading("TRANSPORT", "Space = PLAY / STOP · Home = PLAY START"))
        tr = QGridLayout()
        tr.setSpacing(8)
        keys = [("PLAY START", "PLAY_START", "cream", None, None),          # (label, MPC key, cap, LED, lit when)
                ("PLAY", "PLAY", "cream", "led_green", lambda: self.link.playing),
                ("STOP", "STOP", "cream", None, None),
                ("REC + PLAY", "REC_PLAY", "red", "led_red", lambda: self.link.rec),
                ("OVERDUB + PLAY", "OVERDUB_PLAY", "red", "led_red", lambda: self.link.overdub)]
        self.transport = {}
        for k, (label, key, style, ledc, lit) in enumerate(keys):
            cap = Cap(label, style, ledc, lit=lit, height=78, font=17)
            cap.clicked.connect(lambda _=False, key=key: self.link.tap(key))
            self.transport[key] = cap
            if k < 3:
                tr.addWidget(cap, 0, k * 2, 1, 2)            # 3 keys on the top row ...
            else:
                tr.addWidget(cap, 1, (k - 3) * 3, 1, 3)      # ... the 2 red ones below, wider
        rl.addLayout(tr)
        rl.addSpacing(8)
        self.step_head = self._heading("STEPS", "")
        rl.addWidget(self.step_head)
        self.steps = StepRow(self)
        self.steps.setToolTip("Bar 1 of the picked pad on the highlighted track, in 16ths (read-only).\n"
                              "Pick a pad: play it, or right-click it.")
        rl.addWidget(self.steps)
        self.edit = Cap("EDIT IN SEQ + TRACK  \u25b8", "grey", height=60, font=16)
        self.edit.setToolTip("Open SEQ + TRACK with this pad picked (its bank in view, its pad in the PADS panel)")
        self.edit.clicked.connect(self._edit_in_seq)
        rl.addWidget(self.edit)
        rl.addSpacing(8)
        self.last = QLabel("last hit  —")
        self.last.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # a long text never makes the page wider
        self.last.setStyleSheet(f"color: {C['label_num']}; font-size: 16px; font-weight: bold;")
        rl.addWidget(self.last)
        rl.addStretch(1)
        rl.addWidget(self._heading("KEYS", ""))
        self.route = QLabel()                              # what the pads send + the keyboard map
        self.route.setStyleSheet(f"color: {C['text']}; font-size: 14px;")
        rl.addWidget(self.route)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 12, 18, 14)
        lay.setSpacing(18)
        lay.addLayout(left, 1)
        lay.addWidget(right)

        # --- what we listen to
        self.link.note_in.connect(self._note_in)          # notes from the MPC: light the pad
        self.link.state_changed.connect(self._state)      # bank / transport LEDs / pad names
        self.timer = QTimer(self)                          # glow fade, playhead, the pattern now and then
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self._read_pattern()
        self._state()

    def _heading(self, big, small):
        """Panel print over a group: white caps + a dim hint."""
        lbl = QLabel()
        lbl.setTextFormat(Qt.RichText)
        lbl.setText(self._head_html(big, small))
        return lbl

    @staticmethod
    def _head_html(big, small):
        return (f"<span style='color:{C['label']}; font-size:14px; font-weight:bold; letter-spacing:2px'>{big}</span>"
                f"&nbsp;&nbsp;<span style='color:{C['text_dim']}; font-size:12px'>{small}</span>")

    # ---- painting: the charcoal body with its fine matte speckle
    def paintEvent(self, _):
        p = QPainter(self)
        g = QLinearGradient(0, 0, 0, self.height())
        g.setColorAt(0, colour("body_hi"))
        g.setColorAt(1, colour("body"))
        p.fillRect(self.rect(), QBrush(g))
        p.drawTiledPixmap(self.rect(), self.tile)

    # ---- showing / hiding
    def showEvent(self, e):
        # SEQ + TRACK's LiveSeq only watches the MPC while its page is visible. The pad strips and steps need its copy
        # of the sequence, so it watches while JAM is shown too: the same read-only reads (they pause while the MPC
        # records), nothing written.
        self.sp.live.active = True
        self.timer.start()
        self._read_pattern()
        super().showEvent(e)

    def hideEvent(self, e):
        self.release_all()
        self.timer.stop()
        if not self.sp.isVisible():                        # (going to SEQ + TRACK: it keeps watching itself)
            self.sp.live.active = False
        super().hideEvent(e)

    # ---- pads -> the MPC
    def play(self, i, vel):
        """Pad i (0..11 of the current bank) down (vel > 0) or up (vel 0), through link.pad: the same call the
        MPC MODE panel makes, so Link's pad_route (pad event, MIDI note or both) decides what goes out."""
        if vel:
            if i in self.held:                             # already down (mouse + key at once): no double hit
                return
            if self.full.isChecked() or self.link.full_level:
                vel = 127
            self.held[i] = vel
            self.glow[i] = (time.perf_counter(), vel)
            self.link.pad(i, vel, True)
            a = self.link.bank * 12 + i
            self.last.setText(f"last hit  {pad_label(a)}  vel {vel}  note {self.link.note_map[a]}")
            self._pick(i)
        else:
            if self.held.pop(i, None) is None:             # never sent a pad down: no pad up either
                return
            self.link.pad(i, 0, False)
        self.pads.update()

    def release_all(self):
        for i in list(self.held):
            self.play(i, 0)

    def _key(self, name):
        if name == "PLAY_STOP":
            self.link.tap("STOP" if self.link.playing else "PLAY")
        else:
            if name.startswith("BANK_"):
                # pads still down get their pad up first: link.pad works in the CURRENT bank, so after the switch
                # the "up" would be the other bank's note and the held one would never stop
                self.release_all()
            self.link.tap(name)                            # BANK_A..D, PLAY_START: the MPC's own keys

    def _pick(self, i):
        if i != self.sel:
            self.sel = i
            self._step_title()
            self.steps.update()
        self.pads.update()

    def pad_name(self, a):
        """Sample name of absolute pad a, if the app knows it (the MPC's pad list, else the PADS panel's names)."""
        names = self.link.pad_names
        n = names[a] if a < len(names) else ""
        if not n:
            alt = getattr(self.sp.pads.live, "_names", None) or []
            n = alt[a] if a < len(alt) else ""
        return (n or "").strip()

    def playhead(self):
        return self.sp.live.playhead() if self.sp.live.seq else None

    # ---- MPC -> this page
    def _note_in(self, note, vel, _ch):
        if not vel:
            return
        a = self.link.pad_for_note(note)
        if a is None:
            return
        if a // 12 == self.link.bank:
            self.glow[a % 12] = (time.perf_counter(), vel)
            self.pads.update()
        else:
            self.banks[a // 12].flash = time.perf_counter()   # a pad in another bank: its bank key glows
            self.banks[a // 12].update()

    def _keys_text(self):
        """The keyboard map + what the pads send (Settings > Pads send doesn't signal: checked on the tick too)."""
        t = (f"pads   1 2 3  ·  Q W E  ·  A S D  ·  Z X C   (Shift = 127)\n"
             f"right-click a pad = pick it for STEPS without playing it\n"
             f"F1-F4 = PAD BANK  ·  pads send: {self.link.pad_route}  (Settings > Pads send)")
        if t != self.route.text():
            self.route.setText(t)

    def _state(self):
        self._keys_text()
        self._step_title()
        for cap in self.banks + list(self.transport.values()) + [self.full]:
            cap.update()
        self.pads.update()

    def _tick(self):
        self._n += 1
        if self._n % 6 == 0:                               # ~3x a second: has SEQ + TRACK's copy changed?
            self._read_pattern()
            self._keys_text()
        now = time.perf_counter()
        for i in [i for i, (t, _) in self.glow.items() if now - t > GLOW_S and i not in self.held]:
            del self.glow[i]
        if self.glow or self.held or self.link.playing:
            self.pads.update()
            self.steps.update()
        for cap in self.banks:
            if now - cap.flash < GLOW_S + 0.1:
                cap.update()

    def _read_pattern(self):
        """Copy the hits of the highlighted track out of SEQ + TRACK's live pattern (read-only), and the header."""
        seq, g = self.sp.live.seq, self.sp.grid
        hits, focus = {}, g.focus_track
        if seq and g.pat is not None:
            pat = g.pat
            for n in pat.notes.values():
                if focus is None or n.track == focus:      # no highlighted track (All) = every track
                    hits.setdefault(n.pad, []).append((n.tick, n.vel))
            for v in hits.values():
                v.sort()
            length, beats = pat.length, max(1, pat.beats)
        else:
            length, beats = self.length, self.beats
        if (hits, length, beats) != (self.hits, self.length, self.beats):
            self.hits, self.length, self.beats = hits, length, beats
            self.pads.update()
            self.steps.update()
        self._header(seq, focus)

    def _header(self, seq, focus):
        if not seq:
            html = f"<span style='color:{C['text_dim']}'>sequence not read yet</span>"
        else:
            num = C["label_num"]
            tr = seq["tracks"].get(focus) if focus is not None else None
            track = (f"TRACK <b style='color:{num}'>{focus:02d}</b>" if focus is not None else "ALL TRACKS")
            name = ((tr or {}).get("name") or "").strip()
            if name and name.replace(" ", "").lower() != f"track{focus:02d}":   # only a name of its own
                track += f" {name}"
            if tr and tr.get("muted"):
                track += f" <b style='color:{C['danger']}'>MUTED</b>"
            prog = (tr or {}).get("program") or ""
            html = (f"<b>{seq['name']}</b> &nbsp; <b style='color:{num}'>{(seq['tempo'] or 0):.1f}</b> BPM"
                    f" &nbsp; <b style='color:{num}'>{seq['bars']}</b> bars &nbsp;·&nbsp; {track}"
                    + (f" &nbsp;·&nbsp; PROGRAM {prog}" if prog else ""))
        if html != self.info.text():
            self.info.setText(html)

    def _step_title(self):
        a = self.link.bank * 12 + self.sel
        name = self.pad_name(a)
        self.step_head.setText(self._head_html("STEPS", f"{pad_label(a)} {name} · bar 1 · read-only"))

    # ---- jump to SEQ + TRACK with this pad picked
    def _edit_in_seq(self):
        a = self.link.bank * 12 + self.sel
        self.win.set_mode(1)
        g = self.sp.grid
        if g.roll is None:                    # (piano roll open: leave it as it is)
            g.ensure_bank_visible(a // 12)    # view only: scroll its bank into sight
            g.set_active_pad(a)               # view only: the velocity lane shows this pad
        self.sp.pads.select_pad(a)            # PADS panel: this pad (reads its sound settings, writes nothing)
        self.win.say(f"SEQ + TRACK · pad {pad_label(a)} picked · click a track to highlight it")


# ---------------------------------------------------------------------------------------------- skin entry point
def build(win):
    """Add the JAM page and open the app on it."""
    page = JamPage(win)
    win.jam = page
    i = skins.add_page(win, "JAM", page, focus=page.pads,
                       message="JAM · click or play the pads (1 2 3 / Q W E / A S D / Z X C) · higher on a pad = "
                               "harder · F1-F4 bank · Space PLAY/STOP", remote=False)
    win.set_mode(i)
