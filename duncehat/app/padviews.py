"""
padviews.py - pad pictures shared by the sample editor and the PROGRAMS view (sampleedit.py, programs.py).

    PadGrid    the 12 pads of one bank, laid out like the MPC500 (10-12 on top, 1-3 at the bottom), with the
               keys Z X C / A S D / Q W E / 1 2 3 and full sample names. hit(pad) on press, released(pad) on release
    PadStrip   all 48 pads in one thin row: used / empty, the bank on screen outlined, the chosen pad marked.
               Click = picked(pad)
    PadWave    a small waveform: one sample (the app's own copy), or the whole break it was cut from with that slice
               lit up; the MPC's start / end of the sample drawn on top. editable = drag S / E (trim_moved while
               dragging, trim_done on release); the view writes them into the MPC. Ctrl+wheel = zoom at the mouse,
               wheel = scroll, double-click = all (fit), zoom_to(a, b) = show that part
"""
import numpy as np
from PySide6.QtCore import Qt, QPointF, QRectF, QLineF, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QPushButton

import pgmfile as G
from theme import C, qc

BANK_COLS = ["#e8c94a", "#45c8f5", "#9dff3a", "#ff7a5c"]        # same as the PAD panel (progedit.py)
PAD_ROWS = [(9, 10, 11), (6, 7, 8), (3, 4, 5), (0, 1, 2)]        # pad index in a bank, per row, top row first
PAD_KEYS = {0: "Z", 1: "X", 2: "C", 3: "A", 4: "S", 5: "D", 6: "Q", 7: "W", 8: "E", 9: "1", 10: "2", 11: "3"}


class PadGrid(QWidget):
    hit = Signal(int)                   # pad 0..47 pressed
    released = Signal(int)              # ... and let go (the PROGRAMS view sends the MPC a note off)
    bank_changed = Signal(int)

    def __init__(self, pad_w=112, pad_h=56):
        super().__init__()
        self.bank = 0
        self.names = {}
        self.current = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        banks = QHBoxLayout()
        self.bank_btns = []
        for b in range(4):
            btn = QPushButton("ABCD"[b])
            btn.setCheckable(True)
            btn.setFixedWidth(34)
            btn.clicked.connect(lambda _=False, k=b: self.show_bank(k))
            banks.addWidget(btn)
            self.bank_btns.append(btn)
        banks.addStretch(1)
        lay.addLayout(banks)
        grid = QGridLayout()
        grid.setSpacing(4)
        self.btns = {}
        for r, row in enumerate(PAD_ROWS):
            for c, k in enumerate(row):
                btn = QPushButton()
                btn.setFixedSize(pad_w, pad_h)
                btn.setFocusPolicy(Qt.NoFocus)
                btn.pressed.connect(lambda k=k: self.hit.emit(self.bank * 12 + k))
                btn.released.connect(lambda k=k: self.released.emit(self.bank * 12 + k))
                grid.addWidget(btn, r, c)
                self.btns[k] = btn
        lay.addLayout(grid)
        self.show_bank(0)

    def show_bank(self, b):
        changed = b != self.bank
        self.bank = b
        for k, btn in enumerate(self.bank_btns):
            btn.setChecked(k == b)
        self.refresh()
        if changed:
            self.bank_changed.emit(b)

    def set_names(self, names, current=None):
        self.names, self.current = names, current
        self.refresh()

    def refresh(self):
        col = BANK_COLS[self.bank]
        for k, btn in self.btns.items():
            pad = self.bank * 12 + k
            name = self.names.get(pad, "")
            btn.setText(f"{G.pad_label(pad)}  ({PAD_KEYS[k]})\n{name}")
            btn.setToolTip(name)
            on = pad == self.current
            btn.setStyleSheet(
                f"QPushButton {{ background: {C['pad_lo'] if name else C['chrome_hi']}; color: "
                f"{C['body'] if name else C['text_dim']}; border: 2px solid {col if on else (col + '66' if name else C['line'])};"
                f" border-radius: 5px; font-weight: {'bold' if name else 'normal'}; }}"
                f"QPushButton:pressed {{ background: {C['pad_hit']}; }}")


class PadStrip(QWidget):
    """48 cells in one row, 4 groups of 12 (A B C D). Filled = the pad has a sample."""
    picked = Signal(int)
    GAP = 6                             # px between the banks

    def __init__(self):
        super().__init__()
        self.setFixedHeight(18)
        self.setMinimumWidth(48 * 6 + 3 * self.GAP)
        self.setCursor(Qt.PointingHandCursor)
        self.used = [False] * 48
        self.bank = 0
        self.current = None

    def set_state(self, used, bank, current):
        self.used, self.bank, self.current = list(used), bank, current
        self.update()

    def _cell(self, pad):
        cw = (self.width() - 3 * self.GAP) / 48
        x = pad * cw + (pad // 12) * self.GAP
        return QRectF(x + 0.5, 2, max(1.0, cw - 1.5), self.height() - 4)

    def pad_at(self, x):
        for pad in range(48):
            r = self._cell(pad)
            if r.left() - 1 <= x <= r.right() + 1:
                return pad
        return None

    def paintEvent(self, _):
        p = QPainter(self)
        for pad in range(48):
            r = self._cell(pad)
            col = qc(BANK_COLS[pad // 12])
            if self.used[pad]:
                col.setAlpha(230 if pad // 12 == self.bank else 120)
                p.fillRect(r, col)
            else:
                p.fillRect(r, qc("chrome_hi"))
            if pad == self.current:
                p.setPen(QPen(qc("label"), 2))
                p.drawRect(r.adjusted(-1, -1, 1, 1))
        b0, b1 = self._cell(self.bank * 12), self._cell(self.bank * 12 + 11)
        p.setPen(QPen(qc(BANK_COLS[self.bank]), 1))
        p.drawRect(QRectF(b0.left() - 2, 0.5, b1.right() - b0.left() + 4, self.height() - 1))

    def mousePressEvent(self, e):
        pad = self.pad_at(e.position().x())
        if pad is not None:
            self.picked.emit(pad)


class PadWave(QWidget):
    """set_audio(mono float array) + where (in frames) the pad's slice is in it:
        whole sample:  region = (0, len), mpc = (start, end + 1) of the sample on the MPC
        whole break:   region = the slice in the break, mpc = start / end inside that slice, others = other cuts"""
    trim_moved = Signal(int, int)        # start, end (exclusive), frames of the shown audio, from the region's start
    trim_done = Signal()
    GRAB = 8                             # px: how close to S / E counts as on it
    MIN = 16                             # frames between S and E

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(110)
        self.setMouseTracking(True)
        self.editable = False
        self.drag = None                 # "s" / "e" while dragging
        self.v0 = self.v1 = 0            # frames on screen (zoom)
        self._key = None                 # what's shown: the same key again keeps the zoom (refreshes redraw a lot)
        self.chans = None                # [L, R] of a stereo sample (else None)
        self.stereo = False              # stereo view: L and R in their own lanes
        self.mono = None
        self.region = None
        self.mpc = None
        self.cuts = []
        self.note = "Pick a pad"

    def clear(self, note):
        self.mono, self.region, self.mpc, self.cuts, self.note, self._key = None, None, None, [], note, None
        self.chans = None
        self.update()

    def set_audio(self, data, region=None, mpc=None, cuts=(), key=None):
        """data = float frames (mono) or frames x channels."""
        data = np.asarray(data)
        mono = data.mean(axis=1) if data.ndim == 2 else data
        self.chans = [data[:, 0], data[:, 1]] if data.ndim == 2 and data.shape[1] == 2 else None
        same = key is not None and key == self._key and self.mono is not None and len(mono) == len(self.mono)
        self.mono = mono
        self.region = region or (0, len(mono))
        self.mpc = mpc
        self.cuts = list(cuts)
        self._key = key
        if not same:
            self.fit()
        self.update()

    # ---- zoom
    def fit(self):
        self.v0, self.v1 = 0, len(self.mono) if self.mono is not None else 0
        self.update()

    def zoom_to(self, a, b, margin=0.08):
        if self.mono is None:
            return
        pad = int((b - a) * margin)
        self._set_view(a - pad, b + pad)

    def _set_view(self, v0, v1):
        n = len(self.mono)
        w = max(64, min(n, int(v1 - v0)))
        v0 = int(max(0, min(v0, n - w)))
        self.v0, self.v1 = v0, v0 + w
        self.update()

    def wheelEvent(self, e):
        if self.mono is None:
            return
        d = e.angleDelta().y() or e.angleDelta().x()
        span = self.v1 - self.v0
        if e.modifiers() & Qt.ControlModifier:
            f = self.frame_at(e.position().x())
            k = 0.8 if d > 0 else 1.25
            self._set_view(f - (f - self.v0) * k, f + (self.v1 - f) * k)
        else:
            self._set_view(self.v0 - d / 120 * span * 0.15, self.v1 - d / 120 * span * 0.15)
        e.accept()

    def mouseDoubleClickEvent(self, e):
        if not self.handle_at(e.position().x()):
            self.fit()

    @staticmethod
    def _draw(p, seg, w, mid, amp):
        p.setPen(QPen(qc("accent2"), 1))
        if len(seg) >= 2 * w:
            edges = np.linspace(0, len(seg), w + 1).astype(np.int64)[:-1]
            lo, hi = np.minimum.reduceat(seg, edges), np.maximum.reduceat(seg, edges)
            p.drawLines([QLineF(x, mid - hi[x] * amp, x, mid - lo[x] * amp) for x in range(len(edges))])
        elif len(seg) > 1:
            xs = np.arange(len(seg)) * w / max(1, len(seg))
            for k in range(len(seg) - 1):
                p.drawLine(QPointF(xs[k], mid - seg[k] * amp), QPointF(xs[k + 1], mid - seg[k + 1] * amp))

    def lanes(self):
        """The waves to draw, top to bottom: [L, R] in stereo view of a stereo sample, else [the mono mix]."""
        return self.chans if self.stereo and self.chans else [self.mono]

    def set_stereo(self, on):
        self.stereo = bool(on)
        self.update()

    def x_at(self, f):
        return (f - self.v0) * self.width() / max(1, self.v1 - self.v0)

    def frame_at(self, x):
        return int(round(self.v0 + x * (self.v1 - self.v0) / max(1, self.width())))

    def handle_at(self, x):
        if not self.editable or self.mono is None or not self.mpc:
            return None
        a = self.region[0]
        ds, de = abs(x - self.x_at(a + self.mpc[0])), abs(x - self.x_at(a + self.mpc[1]))
        if min(ds, de) > self.GRAB:
            return None
        return "s" if ds <= de else "e"

    def mousePressEvent(self, e):
        h = self.handle_at(e.position().x())
        if h and e.button() == Qt.LeftButton:
            self.drag = h

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if not self.drag:
            self.setCursor(Qt.SizeHorCursor if self.handle_at(x) else Qt.ArrowCursor)
            return
        a, b = self.region
        f = self.frame_at(x) - a
        s, en = self.mpc
        if self.drag == "s":
            s = max(0, min(f, en - self.MIN))
        else:
            en = min(b - a, max(f, s + self.MIN))
        self.mpc = (s, en)
        self.update()
        self.trim_moved.emit(s, en)

    def mouseReleaseEvent(self, e):
        if self.drag:
            self.drag = None
            self.trim_done.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, qc("window"))
        if self.mono is None or not len(self.mono):
            p.setPen(qc("text_dim"))
            p.drawText(self.rect(), Qt.AlignCenter, self.note)
            return
        a, b = self.region
        lit = qc("accent", 50)
        p.fillRect(QRectF(self.x_at(a), 0, max(1.0, self.x_at(b) - self.x_at(a)), h), lit)
        lanes = self.lanes()
        lane_h = h / len(lanes)
        for c, wav in enumerate(lanes):              # one lane per channel in stereo view, else the mono mix
            top = c * lane_h
            mid, amp = top + lane_h / 2, lane_h / 2 - 4
            self._draw(p, wav[self.v0:self.v1], w, mid, amp)
            p.setPen(QPen(qc("line"), 1))
            p.drawLine(0, int(mid), w, int(mid))
            if len(lanes) == 2:
                if c:
                    p.drawLine(0, int(top), w, int(top))     # the border between L and R
                p.setPen(qc("text_dim"))
                p.drawText(w - 14, int(top) + 28, "LR"[c])
        if self.v1 - self.v0 < len(self.mono):     # zoomed in: where we are in the whole thing
            n = len(self.mono)
            p.fillRect(QRectF(self.v0 * w / n, h - 3, max(3.0, (self.v1 - self.v0) * w / n), 3), qc("text_dim"))
        for c in self.cuts:                          # the other cuts of the break (thin)
            x = int(self.x_at(c))
            p.setPen(QPen(qc("text_dim"), 1))
            p.drawLine(x, 0, x, h)
        if self.mpc:                                 # the MPC's start / end: outside = grey
            s, e = self.mpc
            dim = qc("body", 150)
            x0, x1 = self.x_at(a + s), self.x_at(a + e)
            if x0 > self.x_at(a):
                p.fillRect(QRectF(self.x_at(a), 0, x0 - self.x_at(a), h), dim)
            if x1 < self.x_at(b):
                p.fillRect(QRectF(x1, 0, self.x_at(b) - x1, h), dim)
            p.setPen(QPen(qc("label"), 2))
            p.drawLine(QPointF(x0, 0), QPointF(x0, h))
            p.drawLine(QPointF(x1, 0), QPointF(x1, h))
            p.drawText(QPointF(x0 + 3, 12), "S")
            p.drawText(QPointF(x1 - 10, 12), "E")
            if self.editable:                        # grips: you can drag these
                for x in (x0, x1):
                    p.fillRect(QRectF(x - 4, h - 14, 8, 14), qc("accent"))
