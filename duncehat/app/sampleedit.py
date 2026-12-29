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
import json
import os
import shutil
import threading
import time

import numpy as np
from PySide6.QtCore import Qt, QObject, QTimer, Signal, QByteArray, QBuffer, QIODevice, QStandardPaths, QPointF, QLineF
from PySide6.QtGui import QPainter, QColor, QPen, QKeySequence, QShortcut, QPolygonF
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
                               QSlider, QRadioButton, QButtonGroup, QCheckBox, QLineEdit, QComboBox,
                               QFileDialog, QMessageBox, QFrame, QStackedWidget, QListWidget, QListWidgetItem, QApplication)

import chop as K
import pgmfile as G
import wavio as W
import programs as PR
from seqtrack import ProgMaps
from spin import DoubleSpinBox, SpinBox
from theme import C, qc

from padviews import BANK_COLS, PAD_ROWS, PAD_KEYS, PadGrid      # noqa: F401 (moved there, 28 Dec: the PROGRAMS view uses them too)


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
        """Stop. The sound's buffer is closed only once its sink is really gone: Qt's audio thread can still read it
        after sink.stop() (HW 28 Dec: 'QIODevice::read (QBuffer): device not open', then a crash without a
        traceback after fast pad presses that played on the PC)."""
        self.t.stop()
        sink, buf = self.sink, self.buf
        self.sink = self.buf = None
        if sink:
            sink.stop()
            if buf:
                sink.destroyed.connect(lambda _o=None, b=buf: (b.close(), b.deleteLater()))
            sink.deleteLater()
        elif buf:
            buf.close()
            buf.deleteLater()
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


# ------------------------------------------------------------------ the page
def bounce_dir():
    base = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or os.path.expanduser("~")
    return os.path.join(base, "duncehatOS", "bounces")


def card_copies_dir():
    """Where "Get WAVs from card" puts the WAVs it copies (programs.card_copy reads them)."""
    base = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or os.path.expanduser("~")
    return os.path.join(base, "duncehatOS", "card copies")


def demo_card_dir():
    base = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or os.path.expanduser("~")
    return os.path.join(base, "duncehatOS", "demo_card")


def write_folder(root, name, files):
    """files = [(file name, bytes)] -> root/name/. Returns the folder. Only ever writes inside that folder."""
    folder = os.path.join(root, name)
    os.makedirs(folder, exist_ok=True)
    for fn, data in files:
        path = os.path.join(folder, fn)
        os.makedirs(os.path.dirname(path), exist_ok=True)          # (the PROGRAMS sidecar: <name>/_duncehat/…)
        with open(path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())                                   # on the card before we give it back
    return folder


class _WriteJob(QObject):
    """Bounce, the part that writes to the card. Runs in a thread (no Qt widgets here, only signals): a whole song =
    6 MB over the MPC's slow USB froze the window for half a minute on the main thread (HW 29 Dec)."""
    progress = Signal(str)
    finished = Signal(str)                             # "" = written, else what went wrong

    def __init__(self, root, name, files):
        super().__init__()
        self.root, self.name, self.files = root, name, files

    def run(self):
        err = ""
        try:
            for k, (fn, data) in enumerate(self.files, 1):
                self.progress.emit(f"Bounce: writing to the card, {k} / {len(self.files)}  {fn}  "
                                   f"({len(data) / 1048576:.1f} MB)…")
                write_folder(self.root, self.name, [(fn, data)])
        except Exception as e:                         # (never let the thread die silently)
            err = str(e) or type(e).__name__
        self.finished.emit(err)


class _FetchJob(QObject):
    """'Get WAVs from card', the part that touches the card: find the WAVs (a few folder levels deep), copy the ones
    wanted that changed since the last copy (index.json: card path, size, mtime). Runs in a thread: no Qt widgets
    here, only signals (Qt hands them to the main thread)."""
    progress = Signal(str)
    finished = Signal(dict)

    def __init__(self, root, want, frames, dest, depth):
        super().__init__()
        self.root, self.want, self.frames, self.dest, self.depth = root, want, frames, dest, depth

    def run(self):
        r = {"copied": 0, "same": 0, "dup": 0, "missing": [], "failed": [], "bytes": 0, "error": None}
        try:
            self._run(r)
        except Exception as err:                       # (never let the thread die silently)
            r["error"] = str(err)
        r.setdefault("t_scan", time.time())
        r["t_copy"] = time.time()
        self.finished.emit(r)

    def _run(self, r):
        root = self.root
        found = {}                                     # NAME (as the MPC names it: 16 chars, any case) -> [paths]
        self.progress.emit("Get WAVs from card: looking on the card…")
        for dirpath, dirs, files in os.walk(root):
            depth = os.path.relpath(dirpath, root).count(os.sep) + (dirpath != root)
            dirs[:] = [] if depth >= self.depth else sorted(
                d for d in dirs if not d.startswith((".", "$")) and d.upper() != "SYSTEM VOLUME INFORMATION")
            for f in files:
                stem, ext = os.path.splitext(f)
                if ext.upper() == ".WAV":
                    found.setdefault(stem[:16].strip().upper(), []).append(os.path.join(dirpath, f))
        os.makedirs(self.dest, exist_ok=True)
        try:
            with open(os.path.join(self.dest, "index.json"), encoding="utf-8") as f:
                index = json.load(f)
        except (OSError, ValueError):
            index = {}
        todo, seen = [], []                            # seen = (key, copy) of every sample that has a copy now
        for key, name in sorted(self.want.items()):
            paths = found.get(key)
            if not paths:
                r["missing"].append(name)
                continue
            if len(paths) > 1:                         # same name in two folders: the one as long as in memory
                r["dup"] += 1
                want_n = self.frames.get(key)
                paths = sorted(paths, key=lambda p: 0 if want_n is not None and self._frames(p) == want_n else 1)
            src = paths[0]
            try:
                st = os.stat(src)
            except OSError:
                r["missing"].append(name)
                continue
            old = index.get(key)
            dst = os.path.join(self.dest, name + ".WAV")
            if old and old.get("size") == st.st_size and old.get("mtime") == st.st_mtime and os.path.isfile(dst):
                r["same"] += 1                          # already copied, unchanged on the card
                seen.append((key, dst))
                continue
            todo.append((key, name, src, dst, st))
        r["t_scan"] = time.time()
        for k, (key, name, src, dst, st) in enumerate(todo, 1):
            dt = time.time() - r["t_scan"]
            rate = f"  ·  {r['bytes'] / 1024 / dt:.0f} KB/s" if dt > 0.5 and r["bytes"] else ""
            self.progress.emit(f"Get WAVs from card: {k} / {len(todo)}  {name}{rate}")
            try:
                shutil.copyfile(src, dst + ".part")
                os.replace(dst + ".part", dst)
                index[key] = {"card": os.path.relpath(src, root), "size": st.st_size, "mtime": st.st_mtime}
                r["bytes"] += st.st_size
                r["copied"] += 1
                seen.append((key, dst))
            except OSError as err:
                r["failed"].append(f"{name} ({err.strerror or err})")
        gone = index.get("__missing__", {})          # not on the card, or only with another length than in the
        for key, name in self.want.items():          # memory (changed on the MPC, not saved): no trip for them next
            if name in r["missing"]:                 # time while the memory's length stays the same
                gone[key] = self.frames.get(key)
            else:
                gone.pop(key, None)
        for key, dst in seen:
            n = self.frames.get(key)
            if n is not None and self._frames(dst) != n:
                gone[key] = n
        index["__missing__"] = gone
        try:
            with open(os.path.join(self.dest, "index.json"), "w", encoding="utf-8") as f:
                json.dump(index, f, indent=1)
        except OSError:
            pass

    @staticmethod
    def _frames(path):
        try:
            return PR.wav_info(path)[0]
        except (OSError, W.WavError):
            return None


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

        self.editor = QWidget()                     # the sample editor: chop a WAV into a NEW program (files, bounce)
        lay = QVBoxLayout(self.editor)
        lay.setContentsMargins(0, 0, 0, 0)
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
        self.m_hits.setToolTip("Drums: cut at every hit (transients). Slider: right = more cuts")
        self.m_notes = QRadioButton("Notes")
        self.m_notes.setToolTip("Bass lines and melodies: cut at every note, where the string is plucked again or the\n"
                                "pitch changes. Slider: right = more cuts (soft plucks, finger noise)")
        self.m_equal = QRadioButton("Equal")
        self.m_equal.setToolTip("Slices of the same length")
        self.m_beat = QRadioButton("Beat grid")
        self.m_beat.setToolTip("Cut on the beats of a tempo (the loop's BPM is guessed when you open it)")
        for k, b in enumerate((self.m_hits, self.m_equal, self.m_beat, self.m_notes)):      # (ids: see do_chop)
            self.mode.addButton(b, k)
        self.m_hits.setChecked(True)
        self.sens = QSlider(Qt.Horizontal)
        self.sens.setRange(0, 100)
        self.sens.setValue(50)
        self.sens.setFixedWidth(120)
        self.sens.setToolTip("How easily Hits / Notes cuts: right = more cuts")
        self.n_slices = SpinBox()
        self.n_slices.setRange(1, K.MAX_SLICES)
        self.n_slices.setValue(8)
        self.n_slices.setSuffix(" slices")
        self.bpm = DoubleSpinBox()
        self.bpm.setRange(30, 300)
        self.bpm.setDecimals(1)
        self.bpm.setValue(90)
        self.bpm.setSuffix(" BPM")
        self.bpm_alt = QPushButton("")                  # the other tempo that fits (80 / 160): one click
        self.bpm_alt.setVisible(False)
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
        for wdg in (self.m_hits, self.m_notes, self.sens, self._gap(), self.m_equal, self.n_slices, self._gap(), self.m_beat,
                    self.bpm, self.bpm_alt, self.per_beat, self.hit_snap_cb, self._gap(), self.chop_btn, self.clear_btn, self._gap(), self.snap_cb):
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
        self.fade = DoubleSpinBox()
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
        self.after_cb = QCheckBox("then LOAD it on the MPC")
        self.after_cb.setChecked(True)
        self.after_cb.setToolTip("After the bounce the app loads the program into the MPC's memory by itself")
        self.save_btn = QPushButton("Save to folder…")
        self.save_btn.setToolTip("The same files into a folder of your choice (no MPC needed)")
        prog.addWidget(self.bounce_btn, len(rows) + 1, 0, 1, 2)
        prog.addWidget(self.after_cb, len(rows) + 2, 0, 1, 2)
        prog.addWidget(self.save_btn, len(rows) + 3, 0, 1, 2)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setMinimumWidth(340)
        self.info.setStyleSheet(f"color: {C['text_dim']};")
        prog.addWidget(self.info, len(rows) + 4, 0, 1, 2)
        prog.setRowStretch(len(rows) + 5, 1)
        bot.addLayout(prog)
        bot.addStretch(1)

        pc = QWidget()
        pc.setLayout(bot)
        lay.addWidget(pc)

        # --- the page (option A, 28 Dec): a program list on the left drives the right side. "+ New from WAV…" =
        # the sample editor above; a program = the PROGRAMS view (programs.py) of that program in the MPC's memory.
        # self.bottom keeps the old meaning: 0 = editor ("PC"), 1 = programs ("LIVE"), see set_source.
        # Option B (the PC / LIVE switch) is still here: self.src_row, hidden. Showing it and hiding the list is
        # the whole change back (plus a program picker in the programs view).
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(10)
        side = QVBoxLayout()
        side.addWidget(self._title("PROGRAMS"))
        self.prog_list = QListWidget()
        self.prog_list.setFixedWidth(236)
        self.prog_list.setToolTip("The programs in the MPC's memory (re-read by itself every few seconds while the "
                                  "MPC is stopped).\n● = the one its pads play: that one you can edit (LIVE EDIT on). "
                                  "Others: look only")
        side.addWidget(self.prog_list, 1)
        self.list_note = QLabel("")
        self.list_note.setWordWrap(True)
        self.list_note.setFixedWidth(236)
        self.list_note.setStyleSheet(f"color: {C['text_dim']}; font-size: 11px;")
        side.addWidget(self.list_note)
        self.src_row = QWidget()                    # option B's PC / LIVE buttons (hidden)
        srow = QHBoxLayout(self.src_row)
        srow.setContentsMargins(0, 0, 0, 0)
        self.src_btns = []
        sg = QButtonGroup(self)
        for k, text in enumerate(("PC", "LIVE  ·  MPC")):
            b = QPushButton(text)
            b.setCheckable(True)
            sg.addButton(b, k)
            srow.addWidget(b)
            self.src_btns.append(b)
        self.src_btns[0].setChecked(True)
        self.src_row.hide()
        side.addWidget(self.src_row)
        root.addLayout(side)
        self.bottom = QStackedWidget()
        self.programs = PR.ProgramsView(link)
        self.programs.copies_dir = lambda: bounce_dir()          # (looked up at call time: tests swap bounce_dir)
        self.programs.card_dir = lambda: card_copies_dir()
        self.programs.fetch.connect(self.fetch_card)
        self._card_t = QTimer(self, singleShot=True, interval=500)      # (the sample list changes in bursts)
        self._card_t.timeout.connect(self._update_card_state)
        self.programs.smap.ready.connect(self._card_t.start)
        self._fstep = None              # "Get WAVs from card" in progress: "topc" / "copy" / "tompc"
        self.programs.play_audio = lambda data: self.player.play(data, 0)
        self.programs.message.connect(self.message)
        self.programs.logged.connect(self.logged)
        self.bottom.addWidget(self.editor)
        self.bottom.addWidget(self.programs)
        root.addWidget(self.bottom, 1)
        self.livepads = self.programs.panel         # (the name the rest of the page and the tests use)
        self.live_btn = self.programs.live_btn
        self.live_maps = ProgMaps(link, tag="seqsm")                  # the program names (slot order)
        self.load_program = None        # duncehat.py: load_program(name) = LOAD it on the MPC (card.py)
        self.set_live = None            # duncehat.py: SEQ + TRACK's LIVE EDIT switch (one switch for the whole app)
        self.seq_now = lambda: None     # duncehat.py: the sequence SEQ + TRACK read last (which tracks use what)
        self._picked = False            # the user clicked a row (no more automatic picks, except after a bounce)
        self._await = None              # program name bounced: show it once it's in the MPC's memory
        self._mpc_idx = None            # the MPC's current program (read with each rescan)
        self._list_sig = None
        sg.idClicked.connect(self.set_source)
        self.prog_list.itemClicked.connect(self._list_clicked)
        self.live_btn.clicked.connect(self._toggle_live)
        self.live_maps.ready.connect(self._live_programs)
        link.peek_reply.connect(self._on_idx)
        # the MPC's program list changes behind our back (a LOAD or a bounce loaded on the MPC): re-read the names
        # every RESCAN_MS while the page is shown and the MPC is stopped; the list only rebuilds when something changed
        self._rescan_t = QTimer(self, interval=RESCAN_MS)
        self._rescan_t.timeout.connect(self._rescan)
        self.livepads.live.status.connect(lambda _t: (self._live_context(), self._live_programs()))
        self.livepads.live.message.connect(self.message)
        self.livepads.live.logged.connect(self.logged)
        link.state_changed.connect(self._sync_live_btn)
        link.state_changed.connect(self._live_programs)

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
        self.sens.valueChanged.connect(lambda _v: self._auto_chop(self.m_notes if self.m_notes.isChecked()
                                                                  else self.m_hits))     # (one slider for both)
        self.bpm_alt.clicked.connect(self._other_bpm)
        self.bpm.valueChanged.connect(lambda _v: self._show_other_bpm())
        self.n_slices.valueChanged.connect(lambda _v: self._auto_chop(self.m_equal))
        self.bpm.valueChanged.connect(lambda _v: self._auto_chop(self.m_beat))
        self.per_beat.currentIndexChanged.connect(lambda _i: self._auto_chop(self.m_beat))
        self.hit_snap_cb.toggled.connect(lambda _on: self._auto_chop(self.m_beat))
        self.snap_cb.toggled.connect(lambda _on: self._auto_chop())

        ed = lambda f: (lambda: f() if self.bottom.currentIndex() == 0 else None)      # editor-only keys
        QShortcut(QKeySequence("Space"), self, activated=ed(self.play), context=Qt.WidgetWithChildrenShortcut)
        for k, key in PAD_KEYS.items():
            QShortcut(QKeySequence(key), self, activated=lambda k=k: self._key_pad(k),
                      context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Delete"), self, activated=ed(self.delete_cut), context=Qt.WidgetWithChildrenShortcut)
        self._refresh()

    # ---- the program list (left) + the MPC's programs
    def set_source(self, k):
        """0 = the sample editor (a new program from a WAV), 1 = the PROGRAMS view (a program in the MPC's memory)."""
        self.src_btns[k].setChecked(True)
        self.bottom.setCurrentIndex(k)
        self._live_active(k == 1 and self.isVisible())
        self._mark_row()

    def _live_active(self, on):
        self.programs.set_active(on)
        if on:
            self._sync_live_btn()

    def showEvent(self, e):
        super().showEvent(e)
        self._rescan_t.start()
        self.live_maps.reset()                       # programs may have been loaded / deleted on the MPC since
        self._live_programs()
        self._live_active(self.bottom.currentIndex() == 1)

    def hideEvent(self, e):
        self._rescan_t.stop()
        self._live_active(False)
        super().hideEvent(e)

    def _list_clicked(self, item):
        self._picked = True
        self.pick_row(item.data(Qt.UserRole))

    def pick_row(self, idx):
        """idx = "new" (the sample editor) or a program slot. The MPC's own program = follow the MPC (editable)."""
        if idx == "new":
            self.set_source(0)
            return
        mpc = self.livepads.live.mpc_prog if self.livepads.live.mpc_prog is not None else self._mpc_idx
        self.livepads._pick_program(None if idx == mpc else idx)
        self.set_source(1)

    def _key_pad(self, k):
        if self.bottom.currentIndex() == 0:
            self.play_pad(self.pads.bank * 12 + k)
        else:
            self.programs.key_pad(k)

    def _on_idx(self, tag, d):
        if tag != "seqsi:idx" or d.get("timeout"):
            return
        b = bytes(d.get("bytes") or [])
        if len(b) >= 2:
            idx = int.from_bytes(b[:2], "little")
            if idx != self._mpc_idx:
                self._mpc_idx = idx
                self._live_programs()

    def _used(self):
        used = {}
        for t, tr in sorted(((self.seq_now() or {}).get("tracks") or {}).items()):
            name = (tr.get("program") or "").strip()
            if name and name.upper() != "OFF":
                used.setdefault(name, []).append(t)
        return used

    def _live_programs(self):
        """Fill the program list: every program in the MPC's memory + the tracks of SEQ + TRACK's sequence that
        use it. Reads nothing while the MPC records (our SysEx would end up in the recording)."""
        if not self.isVisible():
            return
        if not self.link.connected:
            self._fill_list([], {})
            return
        if self.link.recording:
            return
        if not self.live_maps.scanned:
            self.live_maps.scan()                    # ready -> here again
            return
        mpc = self.livepads.live.mpc_prog
        if mpc is not None and mpc not in dict(self.live_maps.programs()):
            self._rescan()                           # the MPC is on a program we don't know yet: read the list again
            return
        used = self._used()
        progs = self.live_maps.programs()
        self.livepads.set_programs(progs, used)      # (hidden box: keeps "browsed program gone -> follow the MPC")
        self._fill_list(progs, used)

    def _mpc_now(self):
        live = self.livepads.live
        return live.mpc_prog if live.mpc_prog is not None else self._mpc_idx

    def _fill_list(self, progs, used):
        mpc = self._mpc_now()
        draft = self.prog_name.text().strip() if self.data is not None else ""
        sig = (tuple(progs), tuple(sorted((k, tuple(v)) for k, v in used.items())), mpc, draft)
        if sig != self._list_sig:
            if self._list_sig is not None and sig[0] != self._list_sig[0]:
                self.programs.program_list_changed()     # programs came / went: so may samples (start / end)
            self._list_sig = sig
            L = self.prog_list
            L.blockSignals(True)
            L.clear()
            there = draft.upper() in {n.strip().upper() for _i, n in progs}      # bounced and loaded meanwhile
            first = QListWidgetItem("+  New from WAV…" if not draft else f"✎  {draft}  (chop, is on the MPC)" if there
                                    else f"✎  New: {draft}  (not on the MPC yet)")
            first.setData(Qt.UserRole, "new")
            first.setToolTip("Chop a WAV into a new program and bounce it to the MPC")
            L.addItem(first)
            for idx, name in progs:
                tracks = used.get(name.strip(), [])
                on = ("\n      on " + ", ".join(f"T{t:02d}" for t in tracks)) if tracks else ""
                it = QListWidgetItem(f"{'●' if idx == mpc else '   '} {idx:02d}  {name}{on}")
                it.setData(Qt.UserRole, idx)
                it.setToolTip("The MPC's program (its pads play this one)" if idx == mpc else
                              "In the MPC's memory, not the one its pads play: look only")
                L.addItem(it)
            L.blockSignals(False)
            self.list_note.setText("" if self.link.connected else "The MPC is not connected: no programs to show.")
        names = {n.strip().upper(): i for i, n in progs}
        if self._await and self._await.upper() in names and self.bottom.currentIndex() == 0:
            name, self._await = self._await, None    # the bounced program is on the MPC now: show it
            self.pick_row(names[name.upper()])
            self.message.emit(f"{name} is in the MPC's memory now: showing it")
        elif not self._picked and self.data is None and mpc is not None and mpc in dict(progs) \
                and self.bottom.currentIndex() == 0:
            self.pick_row(mpc)                       # first time here: show the MPC's program
        self._mark_row()

    def _mark_row(self):
        """Select the row of what the right side shows."""
        if self.bottom.currentIndex() == 0:
            want = "new"
        else:
            live = self.livepads.live
            want = live.view if live.view is not None else self._mpc_now()
        L = self.prog_list
        for r in range(L.count()):
            if L.item(r).data(Qt.UserRole) == want:
                if L.currentRow() != r:
                    L.blockSignals(True)
                    L.setCurrentRow(r)
                    L.blockSignals(False)
                return

    def programs_changed(self):
        """A program was loaded from the app: read the list now instead of at the next tick."""
        if not self.live_maps.busy and self.link.connected:
            self.link.peek(PR.PROG_IDX, 2, "seqsi:idx")
            self.live_maps.reset()
            self.live_maps.scan()

    def _rescan(self):
        """Read the program names again (quietly: not while playing / recording, not while a scan runs)."""
        m = self.live_maps
        if m.busy or not self.link.connected or self.link.playing or self.link.recording or not self.isVisible():
            return
        self.link.peek(PR.PROG_IDX, 2, "seqsi:idx")     # which one the MPC is on (the ● in the list)
        m.reset()
        m.scan()                                     # ready -> _live_programs -> the list (only if changed)

    def _live_context(self):
        live = self.livepads.live
        self.programs._head()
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
                                      f"its own program: pick the ● one in the list to edit that.", warn=True)
        else:
            self.livepads.set_context(f"Program {name}: the one the MPC's pads play{where}. "
                                      f"LIVE EDIT on = changes go straight into its memory (SAVE on the MPC to keep them).")

    def _toggle_live(self, on):
        if self.set_live:
            self.set_live(on)
        self.live_switched()

    def live_switched(self):
        """LIVE EDIT changed (here, or the master button in the top bar: duncehat.py connects it)."""
        self._sync_live_btn()
        self.livepads._enable()
        self.programs._head()
        self.programs.show_pad()                     # the trim controls (LIVE EDIT sends no signal: HW 28 Dec)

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
        self._picked = True
        self.set_source(0)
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
        hits, notes_ = len(K.transients(data, W.MPC_RATE)), None
        if hits < 4:                                 # no drums: count the notes instead
            notes_ = len(K.notes(data, W.MPC_RATE))
        self._bpm_fits = K.bpm_fits(len(data), W.MPC_RATE)
        bpm, bars = K.bpm_guess(len(data), W.MPC_RATE, notes_ or hits)
        if bpm:
            self._quiet = True                       # our own guess: don't switch to Beat grid for it
            self.bpm.setValue(bpm)
            self._quiet = False
            self.bpm.setToolTip(f"Guess: a loop of {bars} bar{'s' if bars > 1 else ''} at {bpm} BPM")
        self._show_other_bpm()
        safe = name.replace(" ", "_")                # spaces work on the MPC itself, but file names stay safer without
        self.prog_name.setText(G.clean_name(safe, 10) or "PROG")
        self.prefix.setText(G.clean_name(safe, 7).rstrip("_") or "SMP")
        self.do_chop()
        if notes_ and notes_ >= 4 and self.m_hits.isChecked():
            self.message.emit(f"Hits finds almost nothing here: a bass line or melody? Notes would cut it in {notes_}")

    # ---- cuts
    def _auto_chop(self, radio=None):
        """A chop setting changed: select its mode (radio) and chop again in a moment."""
        if self._quiet or self.data is None:
            return
        if radio is not None and not radio.isChecked():
            radio.setChecked(True)
        self._chop_t.start()                         # (re)start: the last change in 150 ms wins

    # ---- two tempos can fit one loop (3 s = 1 bar at 80 or 2 bars at 160): the box has our guess, the button the other
    _bpm_fits = ()

    def _show_other_bpm(self):
        """The button next to the BPM box: the tempo that fits as well, only while the box shows one of the two."""
        now = round(self.bpm.value(), 1)
        other = next((f for f in self._bpm_fits if f[0] != now), None)
        ok = other is not None and any(f[0] == now for f in self._bpm_fits)
        self.bpm_alt.setVisible(ok)
        if ok:
            self.bpm_alt.setText(f"or {other[0]:g}")
            self.bpm_alt.setToolTip(f"The same loop counted as {other[1]} bar{'s' if other[1] > 1 else ''} at "
                                    f"{other[0]:g} BPM: click if that's the right one")

    def _other_bpm(self):
        now = round(self.bpm.value(), 1)
        other = next((f for f in self._bpm_fits if f[0] != now), None)
        if other:
            self.bpm.setValue(other[0])                  # (like typing it: picks Beat grid and chops)

    def do_chop(self):
        if self.data is None:
            return
        m = self.mode.checkedId()
        if m == 0:
            starts = K.transients(self.data, W.MPC_RATE, self.sens.value())
        elif m == 3:
            starts = K.notes(self.data, W.MPC_RATE, self.sens.value())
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
        if hasattr(self, "prog_list"):
            self._fill_list(self.live_maps.programs() if self.link.connected else [], self._used())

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

    def _sidecar(self):
        """The whole break + where each slice came from, for the PROGRAMS view's waveform (programs.sidecar)."""
        if self.data is None:
            return []
        names, st = self.sample_names(), self.wave.starts
        sl = [(nm, self.pad_of(i), st[i], st[i + 1] if i + 1 < len(st) else len(self.data))
              for i, nm in enumerate(names) if self.pad_of(i) is not None]
        return PR.sidecar(self.data, sl, self.src_name)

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
            write_folder(bounce_dir(), name, self._bfiles + self._sidecar())   # (+ the break: local copy only)
        except OSError as err:
            self.message.emit(f"Bounce: couldn't save the local copy: {err}")
            return
        self._await = name               # once the MPC has loaded it, the list shows it (see _fill_list)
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
            self.usb.click("pc")

    def _usb_changed(self):
        if self._fstep:
            self._fetch_usb()
            return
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
                if self.after_cb.isChecked() and self.load_program:
                    QTimer.singleShot(400, lambda: self.load_program(name))     # (the LOAD page is back first)
            else:
                self._bounce_end("Bounce: the files are on the card, but the MPC doesn't have it back yet: close "
                                 "anything that has the drive open and click Card → MPC")

    # ---- "Get WAVs from card": Card → PC, copy the WAVs of the samples in the MPC's memory, Card → MPC
    FETCH_DEPTH = 4                     # folder levels searched on the card

    def fetch_card(self, force=None):
        """force = look on the card even when every sample has a copy here (Shift+click; None = read Shift)."""
        L = self.link
        if self._bstep or self._fstep:
            self.message.emit("Get WAVs from card: the card is busy (a bounce or a fetch is running)")
            return
        if not L.connected or not getattr(L, "usb_ops", False):
            self.message.emit("Get WAVs from card: " + ("the MPC is not connected" if not L.connected else
                              f"Card → PC needs MIDI Screen v17 on the MPC (it runs v{L.version})"))
            return
        if L.playing or L.recording:
            self.message.emit("Get WAVs from card: stop the MPC first (while its card is on the PC it can't play)")
            return
        if self.usb.busy:
            self.message.emit("Get WAVs from card: the USB button is busy, try again in a moment")
            return
        want = self.programs.wanted()
        if not want:
            self.message.emit("Get WAVs from card: no samples in the MPC's memory to look for (yet: wait for the "
                              "sample list to be read)")
            return
        if force is None:
            force = bool(QApplication.keyboardModifiers() & Qt.ShiftModifier)
        self._fwant = want if force else self._still_needed(want)
        if not self._fwant:                          # nothing to get: no card trip at all (Rufus 28 Dec)
            self.message.emit(f"All {len(want)} samples are already on this PC: nothing to get from the card "
                              f"(Shift+click = look anyway)")
            self.programs.flash_card_btn("✓ All here")
            self.programs.set_card_state(len(want), len(want))
            return
        self._fstep = "topc"
        self._ft = {"start": time.time()}           # when each part ended (the summary says where the time went)
        self._fbytes = 0
        self.programs.set_fetching(True)
        if self.usb.on and (self.usb.drive or self.link.demo):
            self._fetch_scan()
        else:
            self.message.emit("Get WAVs from card: card → PC…")
            self.usb.click("pc")

    def _still_needed(self, want):
        """The samples worth a card trip: no copy on this PC with the length the MPC's memory has, and not looked
        for in vain last time at that same length."""
        have = {}                                    # NAME -> path of a WAV on this PC (bounce copies + card copies)
        for root in (bounce_dir(), card_copies_dir()):
            try:
                tops = [root] + [os.path.join(root, d) for d in os.listdir(root)
                                 if os.path.isdir(os.path.join(root, d)) and not d.startswith("_")]
            except OSError:
                continue
            for folder in tops:
                try:
                    for f in os.listdir(folder):
                        stem, ext = os.path.splitext(f)
                        if ext.upper() == ".WAV":
                            have.setdefault(stem[:16].strip().upper(), os.path.join(folder, f))
                except OSError:
                    pass
        try:
            with open(os.path.join(card_copies_dir(), "index.json"), encoding="utf-8") as f:
                missing = json.load(f).get("__missing__", {})
        except (OSError, ValueError, AttributeError):
            missing = {}
        need = {}
        for key, name in want.items():
            smp = self.programs.smap.get(name)
            frames = smp["frames"] if smp else None
            path = have.get(key)
            if path and (frames is None or self._frames_of(path) == frames):
                continue                             # a copy with the memory's length
            if key in missing and missing[key] == frames:
                continue                             # not on the card last time, nothing changed since
            need[key] = name
        return need

    @staticmethod
    def _frames_of(path):
        try:
            return PR.wav_info(path)[0]
        except (OSError, W.WavError):
            return None

    def _fetch_usb(self):
        if self.usb.busy:
            return
        if self._fstep == "topc":
            if self.usb.on and (self.usb.drive or self.link.demo):
                self._fetch_scan()
            else:
                self._fetch_end("Get WAVs from card stopped: the card didn't come to the PC (see the message before "
                                "this)")
        elif self._fstep == "tompc":
            if not self.usb.on:
                self._fetch_end(self._fnote, log=True)
            else:
                self._fetch_end("Get WAVs from card: copied, but the MPC doesn't have its card back yet: close "
                                "anything that has the drive open and click Card → MPC")

    def _fetch_scan(self):
        """Card is on the PC: search + copy in a BACKGROUND THREAD. On the main thread a slow card (the MPC's USB,
        plus Explorer reading every WAV on a new drive) froze the window: 'Not responding' (HW 28 Dec)."""
        self._ft["pc"] = time.time()
        self._fstep = "copy"
        frames = {}
        for key in self._fwant:
            smp = self.programs.smap.get(key)
            if smp:
                frames[key] = smp["frames"]
        self._fjob = _FetchJob(self._card_root(), dict(self._fwant), frames, card_copies_dir(), self.FETCH_DEPTH)
        self._fjob.progress.connect(self.message)
        self._fjob.finished.connect(self._fetch_copied)
        threading.Thread(target=self._fjob.run, daemon=True, name="card-copy").start()

    def _fetch_copied(self, r):
        """Back on the main thread: the job's result -> the summary, then the card goes back."""
        self._fjob = None
        self._ft["scan"], self._ft["copy"] = r["t_scan"], r["t_copy"]
        self._fbytes = r["bytes"]
        if r.get("error"):
            self._fetch_give_back(f"Get WAVs from card: couldn't read the card ({r['error']}). Card back to the MPC")
            return
        miss, n = r["missing"], r["copied"]
        self._fgot = n
        text = (f"Got {n} WAV{'s' if n != 1 else ''} from the card" + (f", {r['same']} already here" if r["same"] else "")
                + (f" · not on the card: {', '.join(miss[:6])}{' …' if len(miss) > 6 else ''}" if miss else "")
                + (f" · {r['dup']} name(s) in more than one folder" if r["dup"] else "")
                + (f" · {len(r['failed'])} couldn't be copied: {', '.join(r['failed'][:3])}" if r["failed"] else ""))
        self._fetch_give_back(text)

    def _fetch_give_back(self, text):
        self._fnote = text
        self._fstep = "tompc"
        self.message.emit(text + " · card → MPC…")
        self.usb.click("mpc")

    def _fetch_times(self):
        """'card → PC 9 s · search 1 s · copy 3 s (1.2 MB, 410 KB/s) · card → MPC 6 s' (the parts that happened)."""
        t, out = self._ft, []
        t["end"] = time.time()
        if "pc" in t:
            out.append(f"card → PC {t['pc'] - t['start']:.0f} s")
        if "scan" in t:
            out.append(f"search {t['scan'] - t['pc']:.1f} s")
        if "copy" in t:
            dt = t["copy"] - t["scan"]
            mb = self._fbytes / 1048576
            out.append(f"copy {dt:.1f} s ({mb:.1f} MB" + (f", {self._fbytes / 1024 / dt:.0f} KB/s)" if dt > 0.05 else ")"))
            out.append(f"card → MPC {t['end'] - t['copy']:.0f} s")
        return " · ".join(out)

    def _fetch_end(self, text, log=False):
        if getattr(self, "_ft", None):
            text += f"  [{self._fetch_times()}]"
        self._fstep = None
        self.message.emit(text)
        if log:
            self.logged.emit(text)
        self.programs.set_fetching(False)
        got = getattr(self, "_fgot", None)
        self.programs.flash_card_btn(f"✓ Got {got}" if log and got is not None else "✗ See status line")
        self._update_card_state()

    def _update_card_state(self):
        """The 'N / M WAVs' counter next to the button (after the sample list is read and after a fetch)."""
        want = self.programs.wanted() if self.programs.smap.done else {}
        if want:
            self.programs.set_card_state(len(want) - len(self._still_needed(want)), len(want))
        else:
            self.programs.set_card_state(0, 0)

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
            self.usb.click("mpc")
            return
        self._bstep = "write"
        self._bjob = _WriteJob(root, name, self._bfiles)
        self._bjob.progress.connect(self.message)
        self._bjob.finished.connect(self._card_written)
        threading.Thread(target=self._bjob.run, daemon=True, name="card-write").start()

    def _card_written(self, err):
        """Back on the main thread: the card goes back to the MPC, also after a failed write."""
        self._bjob = None
        root = self._card_root() or ""
        if err:
            self._bstep = "tompc"
            self._bnote = f"Bounce: writing to the card failed ({err}). Card is back on the MPC; files in {bounce_dir()}"
            self.message.emit(f"Bounce: writing to the card failed ({err}). Giving the card back…")
            self.usb.click("mpc")
            return
        self._bstep = "tompc"
        self.message.emit(f"Bounce: written to {root[:2] if not self.link.demo else 'the demo card'}, card → MPC…")
        self.usb.click("mpc")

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
