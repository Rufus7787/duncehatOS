"""
sampleedit.py - the SAMPLE + PROG page: open a sample, chop it, put the slices on pads, bounce a program to the MPC.

First milestone (2026-12-23): chop a break -> fill a bank -> new program -> bounce.

    WaveView    the waveform. Ctrl+wheel = zoom at the mouse, wheel = scroll, click = select + play a slice,
                drag a cut = move it, double-click = add a cut, right-click a cut = remove it
    PadGrid     the 12 pads of one bank, laid out like the MPC500 (10-12 on top, 1-3 at the bottom);
                click or keys Z X C / A S D / Q W E / 1 2 3 = play the slice on that pad
    Player      plays on the PC's speakers (QtMultimedia, part of PySide6)
    SamplePage  the page + the bounce

Bounce = everything the MPC needs in one folder named after the program: the slices as 16-bit 44.1 kHz WAVs and
<PROGRAM>.PGM that points at them. The folder goes to:
    1. Documents/duncehatOS/bounces/<PROGRAM>/  always (your own copy, also without the MPC)
    2. the MPC's card: Card → PC (USB_OP), write, Card → MPC: the same button as in the top bar, run for you.
Then on the MPC: LOAD → Load: Program → open the folder → <PROGRAM>.PGM → DO IT (With sample).
(Loading it from the app needs a new MIDI Screen command: see load-sample-findings, LOAD_OP.)

Nothing here writes into the MPC's memory. Only files on its card, and only in that program's own folder.
"""
import os

import numpy as np
from PySide6.QtCore import Qt, QObject, QTimer, Signal, QByteArray, QBuffer, QIODevice, QStandardPaths, QPointF, QLineF
from PySide6.QtGui import QPainter, QColor, QPen, QKeySequence, QShortcut, QPolygonF
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton, QSpinBox,
                               QDoubleSpinBox, QSlider, QRadioButton, QButtonGroup, QCheckBox, QLineEdit, QComboBox,
                               QFileDialog, QMessageBox, QFrame, QStackedWidget)

import chop as K
import pgmfile as G
import wavio as W
from progedit import PadPanel
from seqtrack import ProgMaps
from theme import C, qc

BANK_COLS = ["#e8c94a", "#45c8f5", "#9dff3a", "#ff7a5c"]        # same as the PAD panel (progedit.py)
PAD_ROWS = [(9, 10, 11), (6, 7, 8), (3, 4, 5), (0, 1, 2)]        # pad index in a bank, per row, top row first
PAD_KEYS = {0: "Z", 1: "X", 2: "C", 3: "A", 4: "S", 5: "D", 6: "Q", 7: "W", 8: "E", 9: "1", 10: "2", 11: "3"}


# ------------------------------------------------------------------ playing on the PC
class Player(QObject):
    """Plays a piece of audio on the default output. `position` = frame in the sample, -1 when it stops."""
    position = Signal(int)
    message = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sink = None
        self.buf = None
        self.offset = 0
        self.frames = 0
        self.t = QTimer(self)
        self.t.timeout.connect(self._tick)

    def play(self, data, offset=0):
        """data = float frames x channels at 44.1 kHz; offset = where it starts in the sample (for the playhead)."""
        self.stop()
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
        except ImportError:
            self.message.emit("No QtMultimedia in this PySide6: can't play on the PC")
            return
        dev = QMediaDevices.defaultAudioOutput()
        if dev.isNull():
            self.message.emit("No audio output on this PC")
            return
        if data.shape[1] == 1:                       # always stereo: every sound card takes that
            data = np.repeat(data, 2, axis=1)
        fmt = QAudioFormat()
        fmt.setSampleRate(W.MPC_RATE)
        fmt.setChannelCount(2)
        fmt.setSampleFormat(QAudioFormat.Int16)
        self.buf = QBuffer(self)
        self.buf.setData(QByteArray(W.to_int16(data).tobytes()))
        self.buf.open(QIODevice.ReadOnly)
        self.sink = QAudioSink(dev, fmt, self)
        self.offset, self.frames = offset, len(data)
        self.sink.start(self.buf)
        self.t.start(16)

    def stop(self):
        self.t.stop()
        if self.sink:
            self.sink.stop()
            self.sink.deleteLater()
            self.sink = None
        if self.buf:
            self.buf.close()
            self.buf = None
        self.position.emit(-1)

    def _tick(self):
        if not self.sink:
            return
        played = int(self.sink.processedUSecs() * W.MPC_RATE / 1_000_000)
        if played >= self.frames:
            self.stop()
        else:
            self.position.emit(self.offset + played)


# ------------------------------------------------------------------ the waveform
class WaveView(QWidget):
    changed = Signal()                  # the cut list changed (moved / added / removed)
    picked = Signal(int)                # a slice was clicked
    GRAB = 5                            # px: how close to a cut counts as "on" it

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.data = None
        self.mono = None
        self.starts = [0]
        self.v0 = self.v1 = 0           # visible range in frames
        self.sel = None                 # selected slice
        self.play_pos = -1
        self.snap = True
        self.stereo = False             # draw L and R in their own lanes (only for a stereo sample)
        self.colour_of = lambda i: None # slice -> pad colour (set by the page)
        self._drag = None               # index of the cut being dragged
        self._hover = None

    # ---- data
    def set_audio(self, data):
        self.data, self.mono = data, K.mono(data)
        self.starts, self.sel, self.play_pos = [0], None, -1
        self.fit()

    def set_starts(self, starts):
        self.starts = sorted(set(int(s) for s in starts)) or [0]
        if self.sel is not None and self.sel >= len(self.starts):
            self.sel = None
        self.update()

    def set_stereo(self, on):
        self.stereo = bool(on)
        self.update()

    def lanes(self):
        """The waves to draw, top to bottom: [L, R] in stereo view, else [the mono mix]."""
        if self.stereo and self.data is not None and self.data.shape[1] == 2:
            return [self.data[:, 0], self.data[:, 1]]
        return [self.mono]

    def fit(self):
        self.v0, self.v1 = 0, len(self.mono) if self.mono is not None else 0
        self.update()

    def slice_range(self, i):
        end = self.starts[i + 1] if i + 1 < len(self.starts) else len(self.mono)
        return self.starts[i], end

    # ---- frames <-> pixels
    def x_at(self, f):
        return (f - self.v0) * self.width() / max(1, self.v1 - self.v0)

    def frame_at(self, x):
        f = self.v0 + x * (self.v1 - self.v0) / max(1, self.width())
        return int(min(max(0, f), len(self.mono) - 1))

    def slice_at(self, f):
        i = int(np.searchsorted(self.starts, f, side="right")) - 1
        return max(0, i)

    def cut_near(self, x):
        """Index of the cut under the mouse (never 0: the first slice always starts at the start)."""
        best, dist = None, self.GRAB + 1
        for i, s in enumerate(self.starts[1:], 1):
            d = abs(self.x_at(s) - x)
            if d < dist:
                best, dist = i, d
        return best

    # ---- drawing
    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, qc("window"))
        if self.mono is None or not len(self.mono):
            p.setPen(qc("text_dim"))
            p.drawText(self.rect(), Qt.AlignCenter, "Open a WAV (button above) or drop one here")
            return
        ruler = 16
        # slices: shaded in the colour of their pad's bank, the selected one brighter
        for i in range(len(self.starts)):
            a, b = self.slice_range(i)
            x0, x1 = self.x_at(a), self.x_at(b)
            if x1 < 0 or x0 > w:
                continue
            col = self.colour_of(i)
            c = QColor(col) if col else qc("text_dim")
            c.setAlpha(70 if i == self.sel else (28 if col else 10) + (8 if i % 2 else 0))
            p.fillRect(int(x0), ruler, int(x1 - x0) + 1, h - ruler, c)
        # the wave(s): one lane per channel in stereo view, else one lane for the mono mix
        lanes = self.lanes()
        lane_h = (h - ruler) / len(lanes)
        for c, wav in enumerate(lanes):
            top = ruler + c * lane_h
            mid, amp = top + lane_h / 2, lane_h / 2 - 4
            self._draw_wave(p, wav[self.v0:self.v1], w, mid, amp)
            p.setPen(QPen(qc("line"), 1))
            p.drawLine(0, int(mid), w, int(mid))
            if len(lanes) == 2:
                if c:
                    p.drawLine(0, int(top), w, int(top))     # the border between L and R
                p.setPen(qc("text_dim"))
                p.drawText(w - 14, int(top) + 28, "LR"[c])
        # time ruler
        p.fillRect(0, 0, w, ruler, qc("chrome"))
        p.setPen(qc("text_dim"))
        sec = (self.v1 - self.v0) / W.MPC_RATE
        step = next(s for s in (0.001, 0.005, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60, 1e9) if sec / s <= 12)
        t = (self.v0 / W.MPC_RATE // step) * step
        while t * W.MPC_RATE < self.v1:
            x = self.x_at(t * W.MPC_RATE)
            if x >= 0:
                p.drawLine(int(x), ruler - 4, int(x), ruler)
                p.drawText(int(x) + 3, ruler - 4, f"{t:.3f}".rstrip("0").rstrip(".") + "s")
            t += step
        # cuts + their numbers
        for i, s in enumerate(self.starts):
            x = self.x_at(s)
            if -20 < x < w + 20:
                hot = i in (self._drag, self._hover)
                p.setPen(QPen(qc("label") if hot else qc("accent"), 2 if hot else 1))
                p.drawLine(int(x), ruler, int(x), h)
                p.fillRect(int(x), ruler, 18, 14, qc("accent"))
                p.setPen(qc("body"))
                p.drawText(int(x) + 2, ruler + 11, str(i + 1))
        if self.play_pos >= 0:
            p.setPen(QPen(qc("label"), 1))
            x = int(self.x_at(self.play_pos))
            p.drawLine(x, ruler, x, h)

    @staticmethod
    def _draw_wave(p, seg, w, mid, amp):
        """One channel: per pixel column the min and max of the samples in it (or the samples themselves, zoomed in)."""
        p.setPen(QPen(qc("accent2"), 1))
        if len(seg) >= 2 * w:
            edges = np.linspace(0, len(seg), w + 1).astype(np.int64)[:-1]
            lo, hi = np.minimum.reduceat(seg, edges), np.maximum.reduceat(seg, edges)
            p.drawLines([QLineF(x, mid - hi[x] * amp, x, mid - lo[x] * amp) for x in range(len(edges))])
        elif len(seg):
            xs = (np.arange(len(seg)) * w / max(1, len(seg)))
            p.drawPolyline(QPolygonF([QPointF(xs[k], mid - seg[k] * amp) for k in range(len(seg))]))

    # ---- mouse
    def mousePressEvent(self, e):
        if self.mono is None:
            return
        x = e.position().x()
        cut = self.cut_near(x)
        if e.button() == Qt.RightButton:
            if cut:
                del self.starts[cut]
                self.sel = None
                self.changed.emit()
                self.update()
            return
        if e.button() != Qt.LeftButton:
            return
        if cut:
            self._drag = cut
        else:
            self.sel = self.slice_at(self.frame_at(x))
            self.update()
            self.picked.emit(self.sel)

    def mouseMoveEvent(self, e):
        if self.mono is None:
            return
        x = e.position().x()
        if self._drag is not None:
            i = self._drag
            lo = self.starts[i - 1] + 64                          # a slice is never shorter than 64 frames
            hi = (self.starts[i + 1] if i + 1 < len(self.starts) else len(self.mono)) - 64
            f = self.frame_at(x)
            if self.snap and not e.modifiers() & Qt.AltModifier:   # Alt = no snap while dragging
                f = K.zero_cross(self.data, f, radius=max(8, int((self.v1 - self.v0) / max(1, self.width()) * 4)))
            self.starts[i] = int(min(max(lo, f), hi))
            self.update()
            return
        hov = self.cut_near(x)
        if hov != self._hover:
            self._hover = hov
            self.setCursor(Qt.SizeHorCursor if hov else Qt.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            self.changed.emit()
            self.update()

    def mouseDoubleClickEvent(self, e):
        if self.mono is None or e.button() != Qt.LeftButton or self.cut_near(e.position().x()):
            return
        if len(self.starts) >= K.MAX_SLICES:
            return
        f = self.frame_at(e.position().x())
        if self.snap:
            f = K.zero_cross(self.data, f)
        if all(abs(f - s) >= 64 for s in self.starts):
            self.starts = sorted(self.starts + [f])
            self.sel = self.slice_at(f)
            self.changed.emit()
            self.update()

    def wheelEvent(self, e):
        if self.mono is None:
            return
        steps = e.angleDelta().y() / 120 or e.angleDelta().x() / 120
        span = self.v1 - self.v0
        if e.modifiers() & Qt.ControlModifier:                 # zoom around the mouse
            f = self.frame_at(e.position().x())
            new = int(min(len(self.mono), max(64, span / (1.25 ** steps))))
            a = int(f - (f - self.v0) * new / max(1, span))
        else:                                                  # scroll
            new = span
            a = int(self.v0 - steps * span * 0.1)
        a = min(max(0, a), len(self.mono) - new)
        self.v0, self.v1 = a, a + new
        self.update()


# ------------------------------------------------------------------ the pads
class PadGrid(QWidget):
    hit = Signal(int)                   # pad 0..47

    def __init__(self):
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
                btn.setFixedSize(112, 56)
                btn.setFocusPolicy(Qt.NoFocus)
                btn.pressed.connect(lambda k=k: self.hit.emit(self.bank * 12 + k))
                grid.addWidget(btn, r, c)
                self.btns[k] = btn
        lay.addLayout(grid)
        self.show_bank(0)

    def show_bank(self, b):
        self.bank = b
        for k, btn in enumerate(self.bank_btns):
            btn.setChecked(k == b)
        self.refresh()

    def set_names(self, names, current=None):
        self.names, self.current = names, current
        self.refresh()

    def refresh(self):
        col = BANK_COLS[self.bank]
        for k, btn in self.btns.items():
            pad = self.bank * 12 + k
            name = self.names.get(pad, "")
            btn.setText(f"{G.pad_label(pad)}  ({PAD_KEYS[k]})\n{name}")
            on = pad == self.current
            btn.setStyleSheet(
                f"QPushButton {{ background: {C['pad_lo'] if name else C['chrome_hi']}; color: "
                f"{C['body'] if name else C['text_dim']}; border: 2px solid {col if on else (col + '66' if name else C['line'])};"
                f" border-radius: 5px; font-weight: {'bold' if name else 'normal'}; }}"
                f"QPushButton:pressed {{ background: {C['pad_hit']}; }}")


# ------------------------------------------------------------------ the page
def bounce_dir():
    base = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or os.path.expanduser("~")
    return os.path.join(base, "duncehatOS", "bounces")


def demo_card_dir():
    base = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or os.path.expanduser("~")
    return os.path.join(base, "duncehatOS", "demo_card")


def write_folder(root, name, files):
    """files = [(file name, bytes)] -> root/name/. Returns the folder. Only ever writes inside that folder."""
    folder = os.path.join(root, name)
    os.makedirs(folder, exist_ok=True)
    for fn, data in files:
        with open(os.path.join(folder, fn), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())                                   # on the card before we give it back
    return folder


RESCAN_MS = 10000                    # LIVE: re-read the MPC's program names this often (only while stopped)


class SamplePage(QWidget):
    message = Signal(str)               # status bar
    logged = Signal(str)                # history line

    def __init__(self, link, usb):
        super().__init__()
        self.link, self.usb = link, usb
        self.data = None                # the whole sample, float frames x ch, 44.1 kHz
        self.src_name = ""
        self.slices = []                # rendered slices (cached until the cuts or options change)
        self._dirty = True
        self._quiet = False             # True while the page fills in its own settings (no auto chop then)
        self._bstep = None              # bounce in progress: "topc" / "tompc"
        self._bfiles = None
        self._bnote = None
        self.ask_replace = self._ask_replace       # tests swap this for a function that answers by itself
        self.setAcceptDrops(True)

        self.player = Player(self)
        self.player.message.connect(self.message)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(6)

        # --- row 1: file
        r1 = QHBoxLayout()
        self.open_btn = QPushButton("Open WAV…")
        self.open_btn.clicked.connect(self.open_dialog)
        self.file_l = QLabel("no sample")
        self.file_l.setStyleSheet(f"color: {C['text_dim']};")
        self.stereo_cb = QCheckBox("Stereo view")
        self.stereo_cb.setToolTip("Show the left and right channel in their own lanes (stereo samples only).\n"
                                  "Cuts are found on the mix of both either way")
        self.stereo_cb.setEnabled(False)
        self.stereo_cb.toggled.connect(lambda on: self.wave.set_stereo(on))
        self.fit_btn = QPushButton("Fit")
        self.fit_btn.setToolTip("Show the whole sample (Ctrl+wheel on the wave = zoom, wheel = scroll)")
        self.play_btn = QPushButton("▶ Play  (Space)")
        self.stop_btn = QPushButton("■")
        self.stop_btn.setFixedWidth(34)
        r1.addWidget(self.open_btn)
        r1.addWidget(self.file_l, 1)
        for b in (self.stereo_cb, self.fit_btn, self.play_btn, self.stop_btn):
            r1.addWidget(b)
        lay.addLayout(r1)

        # --- row 2: chop
        r2 = QHBoxLayout()
        r2.addWidget(self._title("CHOP"))
        self.mode = QButtonGroup(self)
        self.m_hits = QRadioButton("Hits")
        self.m_hits.setToolTip("Cut at every hit (transients). Sensitivity: right = more cuts")
        self.m_equal = QRadioButton("Equal")
        self.m_equal.setToolTip("Slices of the same length")
        self.m_beat = QRadioButton("Beat grid")
        self.m_beat.setToolTip("Cut on the beats of a tempo (the loop's BPM is guessed when you open it)")
        for k, b in enumerate((self.m_hits, self.m_equal, self.m_beat)):
            self.mode.addButton(b, k)
        self.m_hits.setChecked(True)
        self.sens = QSlider(Qt.Horizontal)
        self.sens.setRange(0, 100)
        self.sens.setValue(50)
        self.sens.setFixedWidth(120)
        self.n_slices = QSpinBox()
        self.n_slices.setRange(1, K.MAX_SLICES)
        self.n_slices.setValue(8)
        self.n_slices.setSuffix(" slices")
        self.bpm = QDoubleSpinBox()
        self.bpm.setRange(30, 300)
        self.bpm.setDecimals(1)
        self.bpm.setValue(90)
        self.bpm.setSuffix(" BPM")
        self.per_beat = QComboBox()
        self.per_beat.addItems(["1/4", "1/8", "1/16"])
        self.hit_snap_cb = QCheckBox("Snap to hits")
        self.hit_snap_cb.setChecked(True)
        self.hit_snap_cb.setToolTip("Beat grid: move each cut onto the real hit (up to 10 ms early / 30 ms late).\n"
                                    "Played breaks sit behind the grid, so plain grid cuts start with the tail of the hit before")
        self.chop_btn = QPushButton("Chop")
        self.chop_btn.setToolTip("Chop again with these settings. Changing a setting already re-chops;\n"
                                 "this is for after you moved cuts by hand")
        self.clear_btn = QPushButton("Clear cuts")
        self.snap_cb = QCheckBox("Snap to zero crossings")
        self.snap_cb.setChecked(True)
        self.snap_cb.setToolTip("Cuts land where the wave crosses zero: no clicks. Hold Alt while dragging = no snap")
        self.count_l = QLabel("")
        self.count_l.setStyleSheet(f"color: {C['accent']}; font-weight: bold;")
        for wdg in (self.m_hits, self.sens, self._gap(), self.m_equal, self.n_slices, self._gap(), self.m_beat,
                    self.bpm, self.per_beat, self.hit_snap_cb, self._gap(), self.chop_btn, self.clear_btn, self._gap(), self.snap_cb):
            r2.addWidget(wdg)
        r2.addStretch(1)
        r2.addWidget(self.count_l)
        lay.addLayout(r2)

        # --- the wave
        self.wave = WaveView()
        self.wave.colour_of = self._slice_colour
        lay.addWidget(self.wave, 1)
        hint = QLabel("click = play a slice · drag a cut = move · double-click = add a cut · right-click a cut = "
                      "remove · Ctrl+wheel = zoom · wheel = scroll")
        hint.setStyleSheet(f"color: {C['text_dim']}; font-size: 11px;")
        lay.addWidget(hint)

        # --- bottom: pads | program + bounce
        bot = QHBoxLayout()
        padbox = QVBoxLayout()
        padbox.addWidget(self._title("PADS"))
        self.pads = PadGrid()
        padbox.addWidget(self.pads)
        padbox.addStretch(1)
        bot.addLayout(padbox)
        line = QFrame()
        line.setFrameShape(QFrame.VLine)
        line.setStyleSheet(f"color: {C['line']};")
        bot.addWidget(line)

        prog = QGridLayout()
        prog.setHorizontalSpacing(10)
        prog.addWidget(self._title("PROGRAM"), 0, 0, 1, 2)
        self.prog_name = QLineEdit()
        self.prog_name.setMaxLength(G.NAME_LEN)
        self.prog_name.setPlaceholderText("program name")
        self.prefix = QLineEdit()
        self.prefix.setMaxLength(G.NAME_LEN - 3)
        self.prefix.setPlaceholderText("sample name start")
        self.prefix.setToolTip("Slices are called <this>_01, <this>_02 … (the MPC finds samples by name: keep them "
                               "unique, also against samples already in its memory)")
        self.first_bank = QComboBox()
        self.first_bank.addItems([f"Bank {b}  (pad {b}01 →)" for b in "ABCD"])
        self.play_mode = QComboBox()
        self.play_mode.addItems(["One shot", "Note on"])
        self.fade = QDoubleSpinBox()
        self.fade.setRange(0, 50)
        self.fade.setValue(3)
        self.fade.setSuffix(" ms")
        self.fade.setToolTip("Fade-out at the end of each slice (no click where the next hit starts)")
        self.norm_cb = QCheckBox("Normalize each slice")
        rows = [("Name", self.prog_name), ("Samples", self.prefix), ("First pad", self.first_bank),
                ("Play mode", self.play_mode), ("Fade-out", self.fade), ("", self.norm_cb)]
        for k, (lab, wdg) in enumerate(rows, 1):
            if lab:
                prog.addWidget(QLabel(lab), k, 0)
            prog.addWidget(wdg, k, 1)
        self.bounce_btn = QPushButton("BOUNCE TO MPC")
        self.bounce_btn.setObjectName("bounceBtn")
        self.bounce_btn.setMinimumHeight(40)
        self.bounce_btn.setStyleSheet(
            f"QPushButton {{ background: {C['red_btn']}; color: {C['label']}; font-weight: 900; letter-spacing: 2px;"
            f" border-radius: 5px; }} QPushButton:disabled {{ background: {C['chrome_hi']}; color: {C['text_dim']}; }}")
        self.bounce_btn.setToolTip("Slices + program to the MPC's card: Card → PC, write the folder, Card → MPC.\n"
                                   "Also saved in Documents/duncehatOS/bounces. Then on the MPC: LOAD → Program → "
                                   "open the folder → the .PGM → DO IT")
        self.save_btn = QPushButton("Save to folder…")
        self.save_btn.setToolTip("The same files into a folder of your choice (no MPC needed)")
        prog.addWidget(self.bounce_btn, len(rows) + 1, 0, 1, 2)
        prog.addWidget(self.save_btn, len(rows) + 2, 0, 1, 2)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setMinimumWidth(340)
        self.info.setStyleSheet(f"color: {C['text_dim']};")
        prog.addWidget(self.info, len(rows) + 3, 0, 1, 2)
        prog.setRowStretch(len(rows) + 4, 1)
        bot.addLayout(prog)
        bot.addStretch(1)

        # --- PC / LIVE: what the bottom half works on. PC = chop a WAV into a new program (files, bounce).
        # LIVE = the programs in the MPC's memory (look at any of them, edit the one its pads play)
        srow = QHBoxLayout()
        self.src_btns = []
        sg = QButtonGroup(self)
        for k, (text, tip) in enumerate((
                ("PC", "Chop a WAV into a new program: files on the PC, BOUNCE TO MPC puts them on the card"),
                ("LIVE  ·  MPC", "The programs in the MPC's memory: look at any of them (read-only),\n"
                                 "edit the one the MPC's pads play (with LIVE EDIT on)"))):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            sg.addButton(b, k)
            srow.addWidget(b)
            self.src_btns.append(b)
        self.src_btns[0].setChecked(True)
        self.live_btn = QPushButton("LIVE EDIT")
        self.live_btn.setCheckable(True)
        self.live_btn.setToolTip("The same switch as in SEQ + TRACK: on = pad changes go straight into the MPC's "
                                 "memory\n(not the card: SAVE on the MPC to keep them)")
        self.live_btn.hide()
        srow.addSpacing(16)
        srow.addWidget(self.live_btn)
        srow.addStretch(1)
        lay.addLayout(srow)
        self.bottom = QStackedWidget()
        pc = QWidget()
        pc.setLayout(bot)
        self.livepads = PadPanel(link, tag="seqsp", browse=True)      # own tags ("seq…": link.py only passes those on)
        self.bottom.addWidget(pc)
        self.bottom.addWidget(self.livepads)
        lay.addWidget(self.bottom)
        self.live_maps = ProgMaps(link, tag="seqsm")                  # the program names (slot order)
        self.set_live = None            # duncehat.py: SEQ + TRACK's LIVE EDIT switch (one switch for the whole app)
        self.seq_now = lambda: None     # duncehat.py: the sequence SEQ + TRACK read last (which tracks use what)
        sg.idClicked.connect(self.set_source)
        self.live_btn.clicked.connect(self._toggle_live)
        self.live_maps.ready.connect(self._live_programs)
        # the MPC's program list changes behind our back (a LOAD or a bounce loaded on the MPC): re-read the names
        # every RESCAN_MS while LIVE is shown and the MPC is stopped; set_programs only rebuilds when something changed
        self._rescan_t = QTimer(self, interval=RESCAN_MS)
        self._rescan_t.timeout.connect(self._rescan)
        self.livepads.live.status.connect(lambda _t: (self._live_context(), self._live_programs()))
        self.livepads.live.message.connect(self.message)
        self.livepads.live.logged.connect(self.logged)
        link.state_changed.connect(self._sync_live_btn)

        # --- wiring
        self.fit_btn.clicked.connect(self.wave.fit)
        self.play_btn.clicked.connect(self.play)
        self.stop_btn.clicked.connect(self.player.stop)
        self.chop_btn.clicked.connect(self.do_chop)
        self.clear_btn.clicked.connect(lambda: self._set_cuts([0]))
        self.snap_cb.toggled.connect(lambda on: setattr(self.wave, "snap", on))
        self.wave.changed.connect(self._cuts_changed)
        self.wave.picked.connect(self.play_slice)
        self.pads.hit.connect(self.play_pad)
        self.player.position.connect(self._playhead)
        self.bounce_btn.clicked.connect(self.bounce)
        self.save_btn.clicked.connect(self.save_dialog)
        for wdg in (self.first_bank, self.play_mode):
            wdg.currentIndexChanged.connect(self._refresh)
        for wdg in (self.prog_name, self.prefix):
            wdg.textChanged.connect(self._refresh)
        self.fade.valueChanged.connect(self._options_changed)
        self.norm_cb.toggled.connect(self._options_changed)
        self.first_bank.currentIndexChanged.connect(lambda b: self.pads.show_bank(b))
        self.usb.changed.connect(self._usb_changed)
        # auto chop: touching a mode's own control picks that mode, and any chop setting re-chops. A short timer
        # gathers the changes, so dragging the slider or typing "120" chops once, not at every step
        self._chop_t = QTimer(self, singleShot=True, interval=150)
        self._chop_t.timeout.connect(self.do_chop)
        self.mode.idClicked.connect(lambda _id: self._auto_chop())
        self.sens.valueChanged.connect(lambda _v: self._auto_chop(self.m_hits))
        self.n_slices.valueChanged.connect(lambda _v: self._auto_chop(self.m_equal))
        self.bpm.valueChanged.connect(lambda _v: self._auto_chop(self.m_beat))
        self.per_beat.currentIndexChanged.connect(lambda _i: self._auto_chop(self.m_beat))
        self.hit_snap_cb.toggled.connect(lambda _on: self._auto_chop(self.m_beat))
        self.snap_cb.toggled.connect(lambda _on: self._auto_chop())

        QShortcut(QKeySequence("Space"), self, activated=self.play, context=Qt.WidgetWithChildrenShortcut)
        for k, key in PAD_KEYS.items():
            QShortcut(QKeySequence(key), self, activated=lambda k=k: self.play_pad(self.pads.bank * 12 + k),
                      context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Delete"), self, activated=self.delete_cut, context=Qt.WidgetWithChildrenShortcut)
        self._refresh()

    # ---- LIVE: the MPC's programs
    def set_source(self, k):
        """0 = PC (chop, bounce), 1 = LIVE (the MPC's programs)."""
        self.src_btns[k].setChecked(True)
        self.bottom.setCurrentIndex(k)
        self.live_btn.setVisible(k == 1)
        self._live_active(k == 1 and self.isVisible())

    def _live_active(self, on):
        self.livepads.set_active(on)
        self._rescan_t.start() if on else self._rescan_t.stop()
        if on:
            self.live_maps.reset()                   # programs may have been loaded / deleted on the MPC since
            self._live_programs()
            self._sync_live_btn()
            self.livepads._enable()

    def showEvent(self, e):
        super().showEvent(e)
        self._live_active(self.bottom.currentIndex() == 1)

    def hideEvent(self, e):
        self._live_active(False)
        super().hideEvent(e)

    def _live_programs(self):
        """Fill LIVE's program box: every program in the MPC's memory + the tracks of SEQ + TRACK's sequence that
        use it. Reads nothing while the MPC records (our SysEx would end up in the recording)."""
        if self.link.recording or self.bottom.currentIndex() != 1:
            return
        if not self.live_maps.scanned:
            self.live_maps.scan()                    # ready -> here again
            return
        mpc = self.livepads.live.mpc_prog
        if mpc is not None and mpc not in dict(self.live_maps.programs()):
            self._rescan()                           # the MPC is on a program we don't know yet: read the list again
            return
        used = {}
        for t, tr in sorted(((self.seq_now() or {}).get("tracks") or {}).items()):
            name = (tr.get("program") or "").strip()
            if name and name.upper() != "OFF":
                used.setdefault(name, []).append(t)
        self.livepads.set_programs(self.live_maps.programs(), used)

    def _rescan(self):
        """Read the program names again (quietly: not while playing / recording, not while a scan runs)."""
        m = self.live_maps
        if m.busy or not self.link.connected or self.link.playing or self.link.recording:
            return
        if self.bottom.currentIndex() != 1 or not self.isVisible():
            return
        m.reset()
        m.scan()                                     # ready -> _live_programs -> set_programs (only if changed)

    def _live_context(self):
        live = self.livepads.live
        if live.prog is None:
            self.livepads.set_context("")
            return
        name = live.prog_name or f"#{live.prog}"
        seq = self.seq_now()
        on = [t for t, tr in sorted(((seq or {}).get("tracks") or {}).items())
              if (tr.get("program") or "").strip() == name]
        where = (" · used on " + ", ".join(f"track {t:02d}" for t in on)) if on else \
                (" · not used in sequence " + seq["name"].strip() if seq and seq.get("name") else "")
        if live.browsing:
            self.livepads.set_context(f"Looking at program {name} (read-only){where}. The MPC's pads still play "
                                      f"its own program: pick \"The MPC's program\" to edit that one.", warn=True)
        else:
            self.livepads.set_context(f"Program {name}: the one the MPC's pads play{where}. "
                                      f"LIVE EDIT on = changes go straight into its memory (SAVE on the MPC to keep them).")

    def _toggle_live(self, on):
        if self.set_live:
            self.set_live(on)
        self._sync_live_btn()
        self.livepads._enable()

    def _sync_live_btn(self):
        on = bool(self.link.allow_writes)
        if self.live_btn.isChecked() != on:
            self.live_btn.setChecked(on)
        self.live_btn.setText("LIVE EDIT  ON" if on else "LIVE EDIT  OFF")

    @staticmethod
    def _title(text):
        lab = QLabel(text)
        lab.setStyleSheet(f"color: {C['label_fn']}; font-weight: 900; letter-spacing: 2px;")
        return lab

    @staticmethod
    def _gap():
        g = QWidget()
        g.setFixedWidth(14)
        return g

    # ---- loading
    def open_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open a sample", "", "WAV files (*.wav *.WAV)")
        if path:
            self.load(path)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(u.toLocalFile().lower().endswith(".wav") for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.toLocalFile().lower().endswith(".wav"):
                self.load(u.toLocalFile())
                return

    def load(self, path):
        try:
            data, rate = W.read_wav(path)
        except (OSError, W.WavError) as err:
            self.message.emit(f"Can't open {os.path.basename(path)}: {err}")
            return False
        data, notes = W.for_mpc(data, rate)
        self.set_sample(data, os.path.splitext(os.path.basename(path))[0], notes)
        return True

    def set_sample(self, data, name, notes=()):
        self.player.stop()
        self.data = data
        self.src_name = name
        self.wave.set_audio(data)
        sec = len(data) / W.MPC_RATE
        ch = "stereo" if data.shape[1] == 2 else "mono"
        self.stereo_cb.setEnabled(ch == "stereo")
        self.file_l.setText(f"{name}   ·   {sec:.3f} s   ·   {ch}" + (f"   ·   {', '.join(notes)}" if notes else ""))
        self.file_l.setStyleSheet(f"color: {C['text']};")
        bpm, bars = K.bpm_guess(len(data), W.MPC_RATE)
        if bpm:
            self._quiet = True                       # our own guess: don't switch to Beat grid for it
            self.bpm.setValue(bpm)
            self._quiet = False
            self.bpm.setToolTip(f"Guess: a loop of {bars} bar{'s' if bars > 1 else ''} at {bpm} BPM")
        safe = name.replace(" ", "_")                # spaces work on the MPC itself, but file names stay safer without
        self.prog_name.setText(G.clean_name(safe, 10) or "PROG")
        self.prefix.setText(G.clean_name(safe, 7).rstrip("_") or "SMP")
        self.do_chop()

    # ---- cuts
    def _auto_chop(self, radio=None):
        """A chop setting changed: select its mode (radio) and chop again in a moment."""
        if self._quiet or self.data is None:
            return
        if radio is not None and not radio.isChecked():
            radio.setChecked(True)
        self._chop_t.start()                         # (re)start: the last change in 150 ms wins

    def do_chop(self):
        if self.data is None:
            return
        m = self.mode.checkedId()
        if m == 0:
            starts = K.transients(self.data, W.MPC_RATE, self.sens.value())
        elif m == 1:
            starts = K.equal(len(self.data), self.n_slices.value())
        else:
            starts = K.bpm_slices(len(self.data), W.MPC_RATE, self.bpm.value(),
                                  (1, 2, 4)[self.per_beat.currentIndex()], cap=False)
            if self.hit_snap_cb.isChecked():
                starts = K.snap_to_hits(self.data, W.MPC_RATE, starts)
            if len(starts) > K.MAX_SLICES:               # more grid cuts than pads: keep the beats + the best hits
                starts = K.best_of(self.data, W.MPC_RATE, starts)
        if self.snap_cb.isChecked():
            starts = K.snap_all(self.data, starts)
        self._set_cuts(starts)

    def _set_cuts(self, starts):
        self.wave.set_starts(starts)
        self._cuts_changed()

    def delete_cut(self):
        """Del: remove the cut at the start of the selected slice (it joins the slice before it)."""
        i = self.wave.sel
        if i:
            del self.wave.starts[i]
            self.wave.sel = i - 1
            self._cuts_changed()

    def _cuts_changed(self):
        self._dirty = True
        self.wave.update()
        self._refresh()

    def _options_changed(self):
        self._dirty = True
        self._refresh()

    def rendered(self):
        if self._dirty and self.data is not None:
            self.slices = K.render(self.data, self.wave.starts, self.fade.value(), W.MPC_RATE, self.norm_cb.isChecked())
            self._dirty = False
        return self.slices

    # ---- slices <-> pads
    def first_pad(self):
        return self.first_bank.currentIndex() * 12

    def pad_of(self, i):
        p = self.first_pad() + i
        return p if p < G.MPC_PADS else None

    def slice_of_pad(self, pad):
        i = pad - self.first_pad()
        return i if 0 <= i < len(self.wave.starts) else None

    def sample_names(self):
        pre = G.clean_name(self.prefix.text(), G.NAME_LEN - 3) or "SMP"
        return [f"{pre}_{i + 1:02d}" for i in range(len(self.wave.starts))]

    def _slice_colour(self, i):
        p = self.pad_of(i)
        return BANK_COLS[p // 12] if p is not None else None

    def _refresh(self):
        n = len(self.wave.starts) if self.data is not None else 0
        self.count_l.setText(f"{n} slice{'s' if n != 1 else ''}" if n else "")
        names = self.sample_names() if n else []
        padnames = {self.pad_of(i): nm for i, nm in enumerate(names) if self.pad_of(i) is not None}
        cur = self.pad_of(self.wave.sel) if self.wave.sel is not None else None
        self.pads.set_names(padnames, cur)
        lost = n - len(padnames)
        ok, why = self.can_bounce()
        self.bounce_btn.setEnabled(ok and self._bstep is None)
        self.save_btn.setEnabled(ok)
        if not ok:
            self.info.setText(why)
        else:
            first, last = G.pad_label(min(padnames)), G.pad_label(max(padnames))
            self.info.setText(f"{len(padnames)} samples on {first}–{last} → {self.prog_name.text().strip()}.PGM"
                              + (f"<br><span style='color:{C['danger']}'>{lost} slice(s) past D12 are left out "
                                 f"(start at an earlier bank)</span>" if lost else ""))
        self.wave.update()

    def can_bounce(self):
        if self.data is None:
            return False, "Open a sample first."
        if not G.clean_name(self.prog_name.text()):
            return False, "Give the program a name."
        if G.clean_name(self.prog_name.text()) != self.prog_name.text().strip():
            return False, "Program name: only letters, digits, space, - and _ (the MPC can't show others)."
        return True, ""

    # ---- playing
    def play(self):
        if self.data is None:
            return
        if self.player.sink:
            self.player.stop()
        elif self.wave.sel is not None:
            self.play_slice(self.wave.sel)
        else:
            self.player.play(self.data, 0)

    def play_slice(self, i):
        sl = self.rendered()
        if 0 <= i < len(sl):
            self.wave.sel = i
            self.player.play(sl[i], self.wave.starts[i])
            self._refresh()

    def play_pad(self, pad):
        i = self.slice_of_pad(pad)
        if i is not None:
            self.play_slice(i)

    def _playhead(self, f):
        self.wave.play_pos = f
        self.wave.update()

    # ---- the files
    def files(self):
        """[(file name, bytes)]: the slices that have a pad + the program. Names checked for the MPC."""
        sl = self.rendered()
        names = self.sample_names()
        play = self.play_mode.currentIndex()
        out, pads = [], {}
        for i, (data, nm) in enumerate(zip(sl, names)):
            p = self.pad_of(i)
            if p is None:
                continue
            out.append((nm + ".WAV", W.wav_bytes(data)))
            pads[p] = {"name": nm, "play": play}
        out.append((self.prog_name.text().strip() + ".PGM", G.build(pads)))
        return out

    def save_dialog(self):
        root = QFileDialog.getExistingDirectory(self, "Save the program folder in…")
        if root:
            self.save_to(root)

    def save_to(self, root):
        name = self.prog_name.text().strip()
        files = self.files()
        try:
            folder = write_folder(root, name, files)
        except OSError as err:
            self.message.emit(f"Couldn't save: {err}")
            return None
        self.message.emit(f"Saved {name} ({len(files) - 1} samples + {name}.PGM) in {folder}")
        return folder

    # ---- bounce: local copy, then Card → PC, write, Card → MPC
    def bounce(self):
        ok, why = self.can_bounce()
        if not ok or self._bstep:
            self.message.emit(why or "A bounce is already running")
            return
        name = self.prog_name.text().strip()
        self._bfiles = self.files()
        self._bnote = None              # set when the card write was skipped / failed (the card still goes back)
        try:
            write_folder(bounce_dir(), name, self._bfiles)
        except OSError as err:
            self.message.emit(f"Bounce: couldn't save the local copy: {err}")
            return
        L = self.link
        if not L.connected or not getattr(L, "usb_ops", False):
            why = ("the MPC is not connected" if not L.connected else
                   f"Card → PC needs MIDI Screen v17 on the MPC (it runs v{L.version})")
            self.message.emit(f"Bounce: {why}. Saved to {os.path.join(bounce_dir(), name)}: copy that folder to "
                              f"the card yourself")
            return
        if self.usb.busy:
            self.message.emit("Bounce: the USB button is busy, try again in a moment")
            return
        self._bstep = "topc"
        self._refresh()
        if self.usb.on and self.usb.drive:
            self._write_card()
        else:
            self.message.emit("Bounce: card → PC…")
            self.usb.click()

    def _usb_changed(self):
        if not self._bstep or self.usb.busy:
            return
        if self._bstep == "topc":
            if self.usb.on and (self.usb.drive or self.link.demo):
                self._write_card()
            else:
                self._bounce_end("Bounce stopped: the card didn't come to the PC (see the message before this). "
                                 f"The files are in {bounce_dir()}")
        elif self._bstep == "tompc":
            if not self.usb.on and self._bnote:
                self._bounce_end(self._bnote)
            elif not self.usb.on:
                name = self.prog_name.text().strip()
                n = len(self._bfiles) - 1
                text = (f"Bounced {name}: {n} samples + {name}.PGM in card folder {name}. On the MPC: LOAD → "
                        f"Load: Program → folder {name} → {name}.PGM → DO IT (With sample)")
                self.logged.emit(f"Bounce {name}: {n} samples + program to the card")
                self._bounce_end(text)
            else:
                self._bounce_end("Bounce: the files are on the card, but the MPC doesn't have it back yet: close "
                                 "anything that has the drive open and click Card → MPC")

    def _card_root(self):
        if self.link.demo:
            os.makedirs(demo_card_dir(), exist_ok=True)
            return demo_card_dir()
        return self.usb.drive

    def _write_card(self):
        name = self.prog_name.text().strip()
        root = self._card_root()
        exists = os.path.isdir(os.path.join(root, name))
        if exists and not self.ask_replace(name):
            self._bstep = "tompc"
            self._bnote = f"Bounce: nothing written (you kept the card's folder {name}). Card is back on the MPC"
            self.message.emit("Bounce: not replaced. Giving the card back to the MPC…")
            self.usb.click()
            return
        try:
            write_folder(root, name, self._bfiles)
        except OSError as err:
            self._bstep = "tompc"
            self._bnote = f"Bounce: writing to the card failed ({err}). Card is back on the MPC; files in {bounce_dir()}"
            self.message.emit(f"Bounce: writing to the card failed ({err}). Giving the card back…")
            self.usb.click()
            return
        self._bstep = "tompc"
        self.message.emit(f"Bounce: written to {root[:2] if not self.link.demo else 'the demo card'}, card → MPC…")
        self.usb.click()

    def _ask_replace(self, name):
        r = QMessageBox.question(self, "Replace?", f"The card already has a folder {name}.\n"
                                 f"Replace its files with this bounce?", QMessageBox.Yes | QMessageBox.No)
        return r == QMessageBox.Yes

    def _bounce_end(self, text):
        self._bstep = None
        self._bfiles = None
        self.message.emit(text)
        self._refresh()

    def shutdown(self):
        self.player.stop()
