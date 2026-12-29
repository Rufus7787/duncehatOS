"""
duncehat.py - duncehatOS: the MPC500 on your desktop.

    pip install PySide6 mido python-rtmidi
    python duncehat.py            real MPC over the U2MIDI cable (Open500 + MIDISCR.WAV loaded on the MPC)
    python duncehat.py --demo     virtual MPC, no hardware needed
    python duncehat.py --led-debug  also print which MPC LEDs are lit (to map them to the panel)
    python duncehat.py --live-writes   start with LIVE EDIT on (the app may write into the MPC's memory); off by default
    python duncehat.py --daw      also show DAW mode (the old ADVANCED grid; parked, see below)
    python duncehat.py --seq-debug   print what the SEQ + TRACK watch sees (pointer, header changes, mutes)
    python duncehat.py --debug-port 8765   remote control for tests / Claude (debugserver.py, 127.0.0.1 only)

LIVE EDIT = the master button in the top bar, next to the tabs: one switch for the whole app, OFF at every start.
Settings > Options… (Ctrl+,) = every setting in one window (settings.py + options.py), saved in
Documents/duncehatOS/settings.json.

Modes (Ctrl+1 … Ctrl+5, or the switch at the top):
  MPC MODE     the front panel, every control clickable; it drives the real MPC (press H for keyboard stickers)
  SEQ + TRACK  the MPC's own sequence, LIVE: tracks, mutes, notes, playhead (seqtrack.py). The MPC is the boss.
               The LCD mirror and the most-used MPC keys sit in a strip at the top (like FL Studio 11's toolbar),
               so the sequence gets the whole width.
  SYNTH        knobs + keyboard for the Mono Synth add-on that runs on the MPC (synth.py; needs MONOSYN.WAV loaded)
  HISTORY      every MPC action and every edit, full size (click an edit to jump back to it; Ctrl+Z / Ctrl+Y in
               every tab undo / redo the app's changes on the MPC too: model.LiveAction)
  SAMPLE + PROG  open a WAV, chop it (hits / notes / equal / beat grid), slices on pads, bounce a program + its samples
               to the MPC's card over USB (sampleedit.py, chop.py, wavio.py, pgmfile.py)
  EFFECTS      the MPC's EFFECT mode live: effect set, FX1 / FX2 type + settings, master compressor + EQ
               (fxpage.py, fx.py; changes need MIDI Screen v20). Pad sends are in the pad panel.
  SONG         the MPC's SONG mode live: the 20 songs, their steps + repeats, play a song
  DAW          (--daw only, Ctrl+8) app-only patterns: grid editor, MIDI import/export, project files.
               Parked on 2026-12-12 so it doesn't get in the way; comes back later as "DAW mode"
               (build in the app, bounce to the MPC over USB).
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from debugserver import DebugServer, debug_port_from_argv

from PySide6.QtCore import Qt, QTimer, QStandardPaths, QRectF, QPointF, QEvent, QObject
from PySide6.QtGui import QKeySequence, QShortcut, QPainter, QColor, QPen, QAction, QActionGroup, QIcon, QPixmap
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QStackedWidget, QSplitter, QToolButton, QMenu, QFileDialog, QMessageBox, QGridLayout,
                               QFrame, QSizePolicy, QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit)

from theme import C, qc, STYLESHEET, ui_font
from link import Link, list_ports, nice
from mpc_panel import MpcPanel
from lcd import LcdWidget
from model import Project, LiveAction
from grid import GridPage
from history_panel import HistoryPanel
from seqtrack import SeqTrackPage
from synth import SynthPage
from sampleedit import SamplePage
from usb import UsbController, UsbButton
from card import CardLink                         # LOAD / SAVE: works the MPC's own pages
from cardwin import CardWindow
import skins                                      # extra looks + workflows; Original = no change
import settings as ST                             # every setting in one place (settings.json); options.py = the window
from options import OptionsWindow
import unitsettings                               # the MPC's own global settings (Options > MPC unit)
import fx                                         # EFFECT mode: effect set, FX1, FX2, master (EFFECTS tab)
from fxpage import FxPage
from song import SongLink                         # SONG mode: 20 songs of steps (SONG tab)
from songpage import SongPage

APP = "duncehatOS"


class Led(QWidget):
    def __init__(self):
        super().__init__()
        self.state = "off"
        self.setFixedSize(14, 14)

    def set(self, state):
        self.state = state
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        col = {"ok": C["led_green"], "error": C["led_red"], "wait": C["accent"]}.get(self.state, C["led_off"])
        if self.state != "off":
            g = QColor(col)
            g.setAlpha(70)
            p.setBrush(g)
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(7, 7), 7, 7)
        p.setBrush(QColor(col))
        p.setPen(QPen(QColor("#000"), 1))
        p.drawEllipse(QPointF(7, 7), 4, 4)


class ModeSwitch(QWidget):
    """MPC MODE | SEQ + TRACK (| DAW) segmented switch."""

    def __init__(self, on_change, names=("MPC MODE", "SEQ + TRACK")):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.btns = []
        last = len(names) - 1
        for i, name in enumerate(names):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setMinimumWidth(110)
            b.setStyleSheet(
                f"QPushButton {{ border-radius: 0; font-weight: bold; letter-spacing: 1px; padding: 5px 14px;"
                f" {'border-top-left-radius: 5px; border-bottom-left-radius: 5px;' if i == 0 else 'border-top-right-radius: 5px; border-bottom-right-radius: 5px;' if i == last else ''} }}")
            b.clicked.connect(lambda _=False, k=i: on_change(k))
            lay.addWidget(b)
            self.btns.append(b)

    def set(self, i):
        for k, b in enumerate(self.btns):
            b.setChecked(k == i)


class SampleView(QWidget):
    """Waveform of the current sample (TRIM page on the MPC): 256 columns + start/end."""

    def __init__(self):
        super().__init__()
        self.sig, self.peaks, self.have, self.trim = None, [0] * 256, [False] * 8, None
        self.setMinimumHeight(90)

    def on_message(self, d):
        t = d["type"]
        if t in ("wave", "trim") and d["sig"] != self.sig:
            self.sig, self.peaks, self.have, self.trim = d["sig"], [0] * 256, [False] * 8, None
        if t == "wave" and 0 <= d["chunk"] < 8:
            self.peaks[d["chunk"] * 32:(d["chunk"] + 1) * 32] = d["peaks"]
            self.have[d["chunk"]] = True
            self.update()
        elif t == "trim":
            self.trim = d
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.fillRect(r, QColor("#0b1a2a"))
        p.setPen(QPen(qc("line"), 1))
        p.drawRect(r)
        if not any(self.have):
            p.setPen(QColor(C["text_dim"]))
            p.setFont(ui_font(11))
            p.drawText(r, Qt.AlignCenter, "open TRIM on the MPC (MODE + PAD 5)\nto see the sample here")
            return
        mid = r.center().y()
        cw = r.width() / 256
        x0 = x1 = None
        if self.trim and self.trim["length"]:
            L = self.trim["length"]
            x0 = r.left() + r.width() * self.trim["start"] / L
            x1 = r.left() + r.width() * self.trim["end"] / L
        for c in range(256):
            if not self.have[c // 32]:
                continue
            x = r.left() + c * cw
            h = self.peaks[c] / 127 * (r.height() / 2 - 4)
            inside = x0 is None or x0 <= x <= x1
            p.fillRect(QRectF(x, mid - h, max(1.0, cw * 0.8), 2 * h), QColor(C["accent2"] if inside else "#2e5d80"))
        if x0 is not None:
            p.setPen(QPen(qc("accent"), 1.4))
            p.drawLine(QPointF(x0, r.top()), QPointF(x0, r.bottom()))
            p.drawLine(QPointF(x1, r.top()), QPointF(x1, r.bottom()))
            p.setFont(ui_font(10, True))
            p.drawText(QPointF(r.left() + 4, r.bottom() - 4),
                       f"start {self.trim['start']}   end {self.trim['end']}   len {self.trim['length']}")


class TopRemote(QWidget):
    """The MPC keys you need most, in one strip across the top of the window (like FL Studio 11's toolbar):
    LCD mirror | menus | cursor | DATA wheel, CANCEL, DO IT | transport. Thin lines separate the groups."""

    GROUPS = [
        ("MPC menus", [("MODE", "MODE"), ("MAIN", "SEQUENCE"), ("TRACK", "TRACK"), ("PARAMS", "PARAMS")]),
        ("Cursor", [("◀", "CURSOR_LEFT"), ("▲", "CURSOR_UP"), ("▼", "CURSOR_DOWN"), ("▶", "CURSOR_RIGHT")]),
        ("DATA wheel (or scroll on the LCD)", [("−", -1), ("+", +1)]),
        ("", [("CANCEL", "FULL_LEVEL"), ("DO IT", "LEVELS_12")]),
        ("Transport", [("■ STOP", "STOP"), ("▶ PLAY", "PLAY"), ("● REC+PLAY", "REC_PLAY"), ("|◀ START", "PLAY_START")]),
    ]

    def __init__(self, link, lcd):
        super().__init__()
        self.link = link
        self.setObjectName("remote")
        self.setAttribute(Qt.WA_StyledBackground, True)      # without this a plain QWidget ignores its background
        self.setStyleSheet(f"#remote {{ background: {C['chrome']}; border-bottom: 1px solid {C['line']}; }}"
                           f" QPushButton {{ padding: 4px 9px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 4, 12, 4)
        lay.setSpacing(4)
        lay.addWidget(lcd)
        for tip, keys in self.GROUPS:
            if tip:                      # a group with a name starts with a separator line
                lay.addSpacing(8)
                lay.addWidget(self._sep())
                lay.addSpacing(8)
            else:
                lay.addSpacing(6)
            for label, key in keys:
                lay.addWidget(self._button(label, key, tip))
        lay.addStretch(1)

    def _sep(self):
        f = QFrame()
        f.setFixedSize(1, 34)
        f.setStyleSheet(f"background: {C['line']};")
        return f

    def _button(self, label, key, tip):
        b = QPushButton(label)                           # MODE gets Qt's own menu arrow
        b.setFocusPolicy(Qt.NoFocus)                     # keys stay with the grid
        b.setFixedHeight(32)
        if len(label) == 1:
            b.setFixedWidth(34)                          # arrows and -/+ : small square keys
        if tip:
            b.setToolTip(tip)
        if key == "MODE":                                # MODE is "hold + pad": pick the mode from a list instead
            menu = QMenu(b)
            for k, name in enumerate(("SLIDER", "LOAD", "SAVE", "RECORD", "TRIM", "PROGRAM", "MIDI/SYNC",
                                      "OTHER", "EFFECT", "SEQ EDIT", "STEP EDIT", "SONG")):
                menu.addAction(f"{k + 1:>2}  {name}",
                               lambda k=k, n=name: (self.link.select_mode(k), self.link.sent.emit(f"MODE + PAD {k + 1} ({n})")))
            b.setMenu(menu)
        elif isinstance(key, int):                       # DATA -1 / +1, repeats while held
            b.clicked.connect(lambda _=False, d=key: (self.link.wheel_steps(d), self.link.sent.emit(f"DATA {d:+d}")))
            b.setAutoRepeat(True)            # (wheel_steps: every click its own step, see there)
        else:
            b.clicked.connect(lambda _=False, k=key: self.link.tap(k))
        if key == "REC_PLAY":
            b.setStyleSheet(f"color: {C['danger']};")
        return b


class MainWindow(QMainWindow):
    def __init__(self, demo=False, led_debug=False, daw=False, live_writes=False):
        super().__init__()
        self.setWindowTitle(APP + (" — demo (virtual MPC)" if demo else ""))
        self.resize(1600, 980)
        self.daw = daw
        self.project = Project()          # DAW patterns + the history log (the log is used in every mode)
        self.link = Link(demo=demo, led_debug=led_debug or ST.store.get("debug.led"))
        self.link.allow_writes = live_writes      # LIVE EDIT: always off at the start (unless --live-writes)
        ST.watch("debug.seq", lambda on: setattr(self.link, "seq_debug", on or "--seq-debug" in sys.argv), self)
        ST.watch("link.pad_route", lambda r: setattr(self.link, "pad_route", r), self)
        ST.watch("link.channel", lambda c: setattr(self.link, "channel", c), self)
        self.options = None                       # the Options window, built the first time it opens
        self.unit = unitsettings.UnitLink(self.link)    # MIDI/SYNC, OTHER, metronome… read / written live
        self.unit.message.connect(lambda t: self.say(t))
        self.unit.logged.connect(lambda t: self.project.history.log(t, "info"))
        self.fxl = fx.FxLink(self.link)                 # EFFECT mode, read live, written with MIDI Screen v20
        self.fxl.message.connect(lambda t: self.say(t))
        self.fxl.logged.connect(lambda t: self.project.history.log(t, "mpc"))
        self.songs = SongLink(self.link)                # SONG mode, read live; writes = guarded POKEs (v22 for the
        self.songs.message.connect(lambda t: self.say(t))                               # MPC's current song)
        self.songs.logged.connect(lambda t: self.project.history.log(t, "mpc"))
        self.songs.journaled.connect(lambda entry: self.project.history.push(
            LiveAction(entry, self.songs.undo_run), already_done=True))
        self.extra_pages = {}             # pages a skin added: stack index -> focus / message / remote (skins/)

        # --- top bar
        top = QWidget()
        top.setStyleSheet(f"background: {C['chrome']}; border-bottom: 1px solid {C['line']};")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(12, 6, 12, 6)
        brand = QLabel("duncehat<span style='color:%s'>OS</span>" % C["accent"])
        brand.setStyleSheet("font-size: 17px; font-weight: 900; font-style: italic; letter-spacing: 1px;")
        tl.addWidget(brand)
        tl.addSpacing(18)
        self.switch = ModeSwitch(self.set_mode, ("MPC MODE", "SEQ + TRACK", "SYNTH", "HISTORY", "SAMPLE + PROG", "EFFECTS", "SONG") + (("DAW",) if daw else ()))
        tl.addWidget(self.switch)
        tl.addSpacing(12)
        # LIVE EDIT: the master switch (not a tab): may the app change the MPC's memory? One switch for every
        # page; the pages' own LIVE EDIT buttons are hidden below (they still exist: skins and tests use them)
        self.live_btn = QPushButton()
        self.live_btn.setCheckable(True)
        self.live_btn.setFocusPolicy(Qt.NoFocus)      # Space / Enter on the page never flips it by accident
        self.live_btn.setMinimumWidth(150)
        self.live_btn.clicked.connect(self._live_clicked)
        tl.addWidget(self.live_btn)
        tl.addSpacing(18)
        self.led = Led()
        tl.addWidget(self.led)
        self.status = QLabel("starting…")
        self.status.setStyleSheet(f"color: {C['text_dim']};")
        tl.addWidget(self.status, 1)
        self.file_btn = self._menu_button("File", [
            ("New project", self.new_project, "Ctrl+N"), ("Open project…", self.open_project, "Ctrl+O"),
            ("Save project", self.save_project, "Ctrl+S"), ("Save project as…", self.save_as, "Ctrl+Shift+S")])
        tl.addWidget(self.file_btn)
        self.file_btn.setVisible(daw)              # project files only hold DAW patterns
        self.usb = UsbController(self.link, self)  # card over USB without a cable pull (usb.py, MIDI Screen v16)
        self.usb_btn = UsbButton(self.usb)
        self.card = CardLink(self.link, self.usb)  # LOAD / SAVE from the app (card.py), its window: cardwin.py
        self.card_btn = QPushButton("LOAD / SAVE")
        self.card_btn.setObjectName("cardBtn")
        self.card_btn.setFocusPolicy(Qt.NoFocus)
        self.card_btn.setToolTip("The MPC's card: load programs, samples and sequences, save everything (Ctrl+L)")
        tl.addWidget(self.card_btn)
        tl.addWidget(self.usb_btn)
        self.port_btn = QToolButton()
        self.port_btn.setText("MIDI")
        self.port_btn.setPopupMode(QToolButton.InstantPopup)
        self.port_menu = QMenu(self.port_btn)
        self.port_menu.aboutToShow.connect(self._fill_ports)
        self.port_btn.setMenu(self.port_menu)
        tl.addWidget(self.port_btn)
        self.set_btn = QToolButton()
        self.set_btn.setText("Settings")
        self.set_btn.setPopupMode(QToolButton.InstantPopup)
        self.set_btn.setMenu(self._settings_menu())
        tl.addWidget(self.set_btn)
        help_b = QPushButton("?")
        help_b.setFixedWidth(30)
        help_b.clicked.connect(self.show_help)
        tl.addWidget(help_b)

        # --- MPC mode page
        self.panel = MpcPanel(self.link)
        mpc_page = QWidget()
        ml = QVBoxLayout(mpc_page)
        ml.setContentsMargins(10, 8, 10, 4)
        ml.addWidget(self.panel, 1)

        # --- the strip under the top bar: LCD mirror + the most-used MPC keys (every tab but MPC MODE)
        self.mirror = LcdWidget()
        self.mirror.setFixedSize(242, 55)                # the LCD keeps a 4.4 : 1 shape
        self.mirror.wheel_turned.connect(lambda d: (self.link.wheel(d), self.link.sent.emit(f"DATA {d:+d}")))
        self.mirror.setToolTip("Live copy of the MPC's LCD. Scroll on it = DATA wheel.")
        self.remote = TopRemote(self.link, self.mirror)

        # --- SEQ + TRACK page: the live sequence gets the whole width now
        self.seqpage = SeqTrackPage(self.link)

        # --- SYNTH page: the Mono Synth add-on on the MPC
        self.synthpage = SynthPage(self.link)

        # --- HISTORY page: its own tab, full size
        self.history = HistoryPanel(self.project.history)
        hist_page = QWidget()
        hl = QVBoxLayout(hist_page)
        hl.setContentsMargins(16, 10, 16, 10)
        hl.addWidget(self.history)

        self.stack = QStackedWidget()
        self.stack.addWidget(mpc_page)
        self.stack.addWidget(self.seqpage)
        self.stack.addWidget(self.synthpage)
        self.stack.addWidget(hist_page)

        # --- SAMPLE + PROG page: chop a sample, slices on pads, bounce a program to the card (sampleedit.py)
        self.samplepage = SamplePage(self.link, self.usb)
        self.samplepage.set_live = self.seqpage._set_live      # one LIVE EDIT switch for the whole app
        self.seqpage.live_changed.connect(lambda _on: (self._sync_live(), self.samplepage.live_switched()))
        self.seqpage.writes.setVisible(False)                   # the master button in the top bar replaces them
        self.samplepage.live_btn.setVisible(False)
        self._sync_live()
        self.samplepage.seq_now = lambda: self.seqpage.live.seq   # LIVE: which tracks use a program
        self.stack.addWidget(self.samplepage)

        # --- EFFECTS page: the MPC's EFFECT mode live (fxpage.py, fx.py)
        self.fxpage = FxPage(self.link, self.fxl)
        self.stack.addWidget(self.fxpage)

        # --- SONG page: the MPC's SONG mode live (songpage.py, song.py); it shares SEQ + TRACK's sequence list
        self.songpage = SongPage(self.link, self.songs, self.seqpage.seqs.lst)
        self.seqpage.live_changed.connect(lambda _on: self.songpage._enable())
        self.stack.addWidget(self.songpage)

        # --- DAW page (parked: only with --daw)
        self.gridpage = None
        self.sample = SampleView()
        if daw:
            self.gridpage = GridPage(self.project, self.link)
            dside = QWidget()
            dside.setMaximumWidth(400)
            dl = QVBoxLayout(dside)
            dl.setContentsMargins(10, 8, 10, 8)
            dl.addWidget(self.sample)
            dl.addWidget(HistoryPanel(self.project.history), 1)
            dsplit = QSplitter(Qt.Horizontal)
            dsplit.addWidget(self.gridpage)
            dsplit.addWidget(dside)
            dsplit.setStretchFactor(0, 1)
            dsplit.setSizes([1250, 330])
            self.stack.addWidget(dsplit)

        # --- bottom bar
        bottom = QWidget()
        bottom.setStyleSheet(f"background: {C['chrome']}; border-top: 1px solid {C['line']};")
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(12, 3, 12, 3)
        self.last = QLabel("")
        self.last.setStyleSheet(f"color: {C['accent']}; font-weight: bold;")
        self.info = QLabel("")
        self.info.setStyleSheet(f"color: {C['text_dim']};")
        self.stats_l = QLabel("")
        self.stats_l.setStyleSheet(f"color: {C['text_dim']};")
        bl.addWidget(self.last)
        bl.addSpacing(16)
        bl.addWidget(self.info, 1)
        self.midi_in_l = QLabel("● MIDI IN")
        self.midi_in_l.setToolTip("Lights up when MIDI notes come in from the MPC (pads, sequencer).\n"
                                  "Stays dark when you hit pads? Check the track's MIDI out channel: TRACK → PARAMS.")
        self._midi_in_off()
        self._midi_in_timer = QTimer(self)
        self._midi_in_timer.setSingleShot(True)
        self._midi_in_timer.timeout.connect(self._midi_in_off)
        bl.addWidget(self.midi_in_l)
        bl.addSpacing(16)
        bl.addWidget(self.stats_l)

        root = QWidget()
        rl = QVBoxLayout(root)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(top)
        # --- "Clear memory" banner: hidden unless the MPC shows a screen where DO IT wipes sample memory
        #     (and MIDI Screen with it), or the MPC stopped answering (link.wipe_warning / Link.link_lost)
        self.wipe_banner = QLabel("")
        self.wipe_banner.setWordWrap(True)
        self.wipe_banner.setStyleSheet(f"background: {C['danger']}; color: white; font-weight: bold; padding: 6px 12px;")
        self.wipe_banner.hide()
        rl.addWidget(self.wipe_banner)
        rl.addWidget(self.remote)
        rl.addWidget(self.stack, 1)
        rl.addWidget(bottom)
        self.setCentralWidget(root)

        # --- wiring
        L = self.link
        L.status.connect(self.on_status)
        L.note_in.connect(self._midi_in_on)
        L.stats.connect(self.on_stats)
        L.display.connect(self.mirror.set_display)
        L.message.connect(self.sample.on_message)
        L.sent.connect(self.on_sent)
        L.lcd_unknown.connect(lambda c: self.say(
            f"MPC screen: character code 0x{c:02X} is not known yet (shown as ?)"))
        L.state_changed.connect(self._bank_follow)
        L.wipe_risk.connect(self._show_wipe_banner)
        L.link_lost.connect(self._show_wipe_banner)
        L.confirm_doit = self._confirm_doit
        for w in (self.panel, self.seqpage, self.synthpage, self.gridpage, self.history, self.samplepage):
            sig = getattr(w, "status_msg", None) or getattr(w, "message", None)
            if sig:
                sig.connect(self.say)
        self.seqpage.logged.connect(lambda text: self.project.history.log(text, "mpc"))
        # a change the app made on the MPC (LIVE EDIT), with its before / after bytes: undoable in HISTORY
        self.seqpage.journaled.connect(
            lambda entry: self.project.history.push(LiveAction(entry, self.seqpage.undo_run), already_done=True))
        self.project.history.message.connect(self.say)
        self.usb.say.connect(self.say)
        self.usb.logged.connect(lambda text: self.project.history.log(text, "mpc"))
        self.samplepage.logged.connect(lambda text: self.project.history.log(text, "mpc"))
        self.cardwin = CardWindow(self, self.card)
        self.card_btn.clicked.connect(self.cardwin.open)
        self.card.progress.connect(self.say)
        self.card.finished.connect(lambda _ok, text: self.say(text))
        self.card.logged.connect(lambda text: self.project.history.log(text, "mpc"))
        self.card.loaded.connect(self._card_loaded)
        self.samplepage.load_program = lambda name: self.card.load_file(0, [name], name, "PGM")   # after a BOUNCE
        for sig in (self.seqpage.journaled, self.songs.journaled, self.fxl.logged, self.card.loaded):
            sig.connect(lambda *_: self.cardwin.changed())

        keys = [("Ctrl+1", lambda: self.set_mode(0)), ("Ctrl+2", lambda: self.set_mode(1)),
                ("Ctrl+3", lambda: self.set_mode(2)), ("Ctrl+4", lambda: self.set_mode(3)), ("Ctrl+5", lambda: self.set_mode(4)),
                ("Ctrl+6", lambda: self.set_mode(5)), ("Ctrl+7", lambda: self.set_mode(6)), ("Ctrl+L", self.cardwin.open), ("F11", self._fullscreen)]
        # undo / redo in every tab. A focused text box keeps its own Ctrl+Z while you type in it: it asks for the key
        # first (Qt's ShortcutOverride); should one not, _undo / _redo pass the key on to it
        keys += [("Ctrl+Z", self._undo), ("Ctrl+Y", self._redo), ("Ctrl+Shift+Z", self._redo)]
        self._eat_release = _CtrlKeyRelease(self.panel)
        self.panel.installEventFilter(self._eat_release)
        self._spin_keys = _SpinUndoKeys(self)              # BPM / bars / swing box: Ctrl+Z = MPC undo once it's set
        QApplication.instance().installEventFilter(self._spin_keys)
        if daw:
            keys += [("Ctrl+8", lambda: self.set_mode(7))]
            QShortcut(QKeySequence("Space"), self.gridpage, activated=self.gridpage.toggle_play,
                      context=Qt.WidgetWithChildrenShortcut)
        for seq, fn in keys:
            QShortcut(QKeySequence(seq), self, activated=fn)
            if seq[-1].isdigit():              # the same with the number pad (Ctrl + numpad 2 is another key)
                QShortcut(QKeySequence(Qt.ControlModifier | Qt.KeypadModifier | getattr(Qt, "Key_" + seq[-1])),
                          self, activated=fn)

        self.autosave = QTimer(self)
        self.autosave.timeout.connect(self._autosave)
        if daw:
            self.autosave.start(60_000)
        self.set_mode(0)
        L.start()
        self.project.history.log("Session started" + (" (demo)" if demo else ""), "info")

    # ---- helpers
    def _menu_button(self, text, items):
        b = QToolButton()
        b.setText(text)
        b.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(b)
        for label, fn, key in items:
            a = m.addAction(label, fn)
            if key:
                a.setShortcut(QKeySequence(key))
                self.addAction(a)
        b.setMenu(m)
        return b

    STICKERS = "Keyboard stickers on the panel (H)"

    def _settings_menu(self):
        m = QMenu(self)
        a = m.addAction("Options…  (every setting in one place)", self.show_options)
        a.setShortcut(QKeySequence("Ctrl+,"))
        self.addAction(a)                          # the shortcut works on every page
        m.addSeparator()
        sub = m.addMenu("Pads send")
        grp = QActionGroup(self)
        routes = []
        for route, label in (("event+note", "Pad event + MIDI note (default)"),
                             ("event", "Pad event only (like the panel; menus, MODE + PAD)"),
                             ("note", "MIDI note only (sound/recording, no menus)")):
            a = QAction(label, self, checkable=True)
            a.triggered.connect(lambda _=False, r=route: self._set_route(r))
            grp.addAction(a)
            sub.addAction(a)
            routes.append((route, a))
        ch = m.addMenu("MIDI channel for notes")
        grp2 = QActionGroup(self)
        chans = []
        for c in range(16):
            a = QAction(f"Channel {c + 1}", self, checkable=True)
            a.triggered.connect(lambda _=False, k=c: ST.store.set("link.channel", k))
            grp2.addAction(a)
            ch.addAction(a)
            chans.append((c, a))

        def ticks():                               # the ticks come from the settings (the Options window may have
            for r, a in routes:                    # changed them since the menu was last open)
                a.setChecked(r == ST.store.get("link.pad_route"))
            for c, a in chans:
                a.setChecked(c == ST.store.get("link.channel"))
        m.aboutToShow.connect(ticks)
        ticks()
        m.addSeparator()
        self.stickers_act = a = m.addAction(self.STICKERS)  # the stickers are on MPC MODE's panel: set_mode greys it
        a.triggered.connect(lambda: (setattr(self.panel, "hints", not self.panel.hints), self.panel.update()))
        a = m.addAction("Re-read pad notes from the MPC")
        a.triggered.connect(self.link._read_note_map)
        m.addSeparator()
        m.addMenu(skins.skin_menu(self, m))          # Skin: Original (default) or one of the extra looks
        return m

    def _set_route(self, r):
        ST.store.set("link.pad_route", r)         # the watch in __init__ sets link.pad_route
        self.say(f"Pads now send: {r}")

    def show_options(self, section=None):
        if self.options is None:
            self.options = OptionsWindow(self)
        self.options.show_section(section)

    # ---- LIVE EDIT, the master switch in the top bar
    def _live_clicked(self, on):
        self.seqpage.writes.setChecked(on)        # its toggled -> SeqTrackPage._set_live: log, message, skins
        self._sync_live()

    def _sync_live(self):
        on = bool(self.link.allow_writes)
        b = self.live_btn
        b.setChecked(on)
        b.setText("●  LIVE EDIT: ON" if on else "○  LIVE EDIT: OFF")
        b.setStyleSheet(f"QPushButton {{ font-weight: bold; color: {C['text_dim']}; padding: 5px 12px; }}"
                        f"QPushButton:checked {{ color: {C['danger']}; border-color: {C['danger']};"
                        f" background: #3a1612; }}")
        b.setToolTip("LIVE EDIT, one switch for every page.\n"
                     "ON: the app's edits (mutes, notes, pad sounds, trims) go straight into the MPC's memory.\n"
                     "Nothing is written to the card or flash: SAVE on the MPC to keep them.\n"
                     "OFF: the app only watches. Always OFF when the app starts.")

    def _fill_ports(self):
        m = self.port_menu
        m.clear()
        ins, outs = list_ports()
        m.addSection("Connect to")
        a = m.addAction("Virtual MPC (demo)")
        a.triggered.connect(lambda: self._connect(None, None, True))
        auto = m.addAction("Auto-detect (U2MIDI / MPC500)")
        auto.triggered.connect(lambda: self._connect(None, None, False))
        m.addSection("Input → Output")
        for i in ins:
            for o in outs:
                if i.split()[0] == o.split()[0]:
                    a = m.addAction(f"{i}  →  {o}")
                    a.triggered.connect(lambda _=False, a_=i, b_=o: self._connect(a_, b_, False))
        if not ins:
            m.addAction("(no MIDI inputs found)").setEnabled(False)

    def _connect(self, i, o, demo):
        self.link.set_ports(i, o, demo)
        self.setWindowTitle(APP + (" — demo (virtual MPC)" if demo else ""))
        self.project.history.log("Connected to " + ("virtual MPC" if demo else (i or "auto-detected port")), "info")

    def set_mode(self, i):
        if i >= self.stack.count():
            return
        self.stack.setCurrentIndex(i)
        self.switch.set(i)
        extra = self.extra_pages.get(i)                  # a page a skin added (skins.add_page), else None
        self.remote.setVisible(extra["remote"] if extra else i in (1, 2, 3, 4, 5, 6))   # MPC MODE has the whole panel
        self.stickers_act.setEnabled(i == 0)          # the stickers belong to MPC MODE's panel
        self.stickers_act.setText(self.STICKERS + ("" if i == 0 else "  ·  only in MPC MODE"))
        if extra:
            extra["focus"].setFocus()
            self.say(extra["message"])
            return
        (self.panel, self.seqpage.grid, self.synthpage, self.history.list, self.samplepage.wave, self.fxpage.set_box,
         self.songpage.steps, self.gridpage.grid if self.gridpage else None)[i].setFocus()
        self.say(("MPC MODE · click anything · press H for keyboard stickers",
                  "SEQ + TRACK · the MPC's sequence, live · click a track to highlight it, a note to see what it is"
                  + ("" if self.link.allow_writes else " · read-only"),
                  "SYNTH · the Mono Synth on the MPC · turn the knobs, play the keys (Z S X … / Q 2 W …)",
                  "HISTORY · everything you did on the MPC and in the app · click an edit (✎) to jump back to it",
                  "SAMPLE + PROG · open a WAV, chop it, the slices go on pads · BOUNCE TO MPC = program + samples "
                  "on the card",
                  "EFFECTS · the MPC's EFFECT mode, live · effect set, FX1, FX2, master comp + EQ"
                  + ("" if self.link.allow_writes else " · read-only"),
                  "SONG · the MPC's songs, live · double-click a sequence to add it as a step"
                  + ("" if self.link.allow_writes else " · read-only"),
                  "DAW (parked) · grid: click to add, drag to move, right-click to delete, Ctrl+wheel to zoom")[i])

    def _bank_follow(self):
        pass

    def say(self, text):
        self.info.setText(text)

    def _midi_in_on(self, note, vel, ch):
        if vel:
            self.midi_in_l.setStyleSheet(f"color: {C['accent']}; font-weight: bold;")
            self._midi_in_timer.start(150)

    def _midi_in_off(self):
        self.midi_in_l.setStyleSheet(f"color: {C['text_dim']};")

    def _card_loaded(self, kind, _name):
        """Something new in the MPC's memory (LOAD / SAVE window, BOUNCE): show it without 'Read again'."""
        if kind == 0:
            QTimer.singleShot(300, self.samplepage.programs_changed)
            QTimer.singleShot(300, lambda: self.seqpage.maps.rescan())
        elif kind == 1:
            QTimer.singleShot(300, self.samplepage.programs.smap.walk)
            for panel in (self.seqpage.pads, self.samplepage.programs.panel):      # it may be on a pad now
                QTimer.singleShot(300, panel.live.names_again)
        else:
            QTimer.singleShot(300, self.seqpage.seqs.refresh)

    # ---- "Clear memory" guard (see link.wipe_warning)
    REBOOT_ADDON = "To bring it back, on the MPC: LOAD → Sample → MIDISCR.WAV (card root) → DO IT, no pad."

    def _show_wipe_banner(self, *_):
        """One banner, two cases. The MPC stopped answering beats the warning: a wiped MIDI Screen leaves the LCD
        mirror frozen on the last screen it sent, which may well be the warning screen itself."""
        L = self.link
        calm = L.lost and (L.on_save_page or bool(L.card_busy))
        self.wipe_banner.setStyleSheet(f"background: {C['chrome'] if calm else C['danger']}; "
                                       f"color: {C['accent'] if calm else 'white'}; font-weight: bold; padding: 6px 12px;")
        if calm:
            text = (f"The MPC is {L.card_busy or 'saving to the card'}, hang on. It can't answer the app while it writes (a big save takes "
                    "a few minutes); this line goes away by itself. MPC back on its normal screen and still this line? "
                    "Then check the cable.")
        elif L.lost:
            if time.time() - L.wipe_seen_at < 120:
                text = "⚠ The MPC stopped answering after a Clear memory screen: MIDI Screen was probably wiped. "
            else:
                text = ("⚠ The MPC stopped answering. If you just loaded with Clear memory: YES, MIDI Screen is "
                        "gone (otherwise: cable, MIDI port, MPC off?). ")
            text += self.REBOOT_ADDON
        elif L.wipe_reason:
            text = (f"⚠ MPC screen: {L.wipe_reason}. DO IT now clears ALL programs and samples, MIDI Screen too "
                    "(the app goes silent). Set it to NO or press CANCEL. Pressing DO IT anyway? "
                    "Afterwards: LOAD → Sample → MIDISCR.WAV → DO IT.")
        else:
            self.wipe_banner.hide()
            return
        self.wipe_banner.setText(text)
        self.wipe_banner.show()

    def _confirm_doit(self, reason):
        """The app's own DO IT (panel, top strip, keyboard, MCP) on a wipe screen: ask first. No = nothing sent."""
        box = QMessageBox(QMessageBox.Warning, APP,
                          f"The MPC shows \"{reason}\".\n\nDO IT now clears all programs and samples on the MPC, "
                          "and MIDI Screen with them: the app loses the MPC until you load MIDISCR.WAV again "
                          "(LOAD → Sample → MIDISCR.WAV → DO IT).\n\nSend DO IT anyway?",
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    def on_status(self, text, state):
        self.status.setText(text)
        self.led.set(state)

    def on_stats(self, st):
        rtt = f" · {st['rtt_ms']:.0f} ms" if st.get("rtt_ms") else ""
        bad = f" · {st['timeouts']} no-reply" if st.get("timeouts") else ""
        self.stats_l.setText(f"in {st['in']} B · out {st['out']} B · {st['ok']} replies{rtt}{bad}")

    def on_sent(self, label):
        self.last.setText(label)
        self.project.history.log(label, "mpc")

    @staticmethod
    def _text_box(redo=False):
        """The focused text box (line edit, spin box...), or None. A spin box only while it has typing of its own
        to undo (redo): once its value is set (Enter, arrows, wheel) Ctrl+Z is the MPC's undo (_SpinUndoKeys)."""
        w = QApplication.focusWidget()
        if isinstance(w, QAbstractSpinBox):
            w = w.findChild(QLineEdit)
            return w if w is not None and (w.isRedoAvailable() if redo else w.isUndoAvailable()) else None
        return w if isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit)) else None

    def _undo(self):
        box = self._text_box()
        if box:
            box.undo()                     # (normally the box takes Ctrl+Z itself: ShortcutOverride)
            return
        self.project.history.undo()        # what happened (or why not) comes through history.message

    def _redo(self):
        box = self._text_box(redo=True)
        if box:
            box.redo()
            return
        self.project.history.redo()

    def _fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    # ---- project files
    def _project_dir(self):
        d = os.path.join(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation), "duncehatOS")
        os.makedirs(d, exist_ok=True)
        return d

    def new_project(self):
        if QMessageBox.question(self, APP, "Start a new project? Unsaved changes are lost "
                                           "(the autosave in Documents/duncehatOS keeps the last minute).") \
                != QMessageBox.Yes:
            return
        if not self.gridpage:
            return
        self.gridpage.set_playing(False)
        from model import Pattern
        pr = self.project
        pr.patterns, pr.current, pr.path, pr.old_log = [Pattern()], 0, None, []
        pr.history.entries = []
        pr.changed.emit()
        pr.history.changed.emit()
        self.gridpage.grid.fit()

    def open_project(self):
        if not self.gridpage:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open project", self._project_dir(),
                                              "duncehatOS projects (*.dhat.json *.json)")
        if path:
            self.gridpage.set_playing(False)
            self.project.load(path)
            self.gridpage.refresh()
            self.gridpage.grid.fit()
            self.project.history.log(f"Opened {os.path.basename(path)}", "info")

    def save_project(self):
        if not self.gridpage:
            return
        if not self.project.path:
            return self.save_as()
        self.project.save(self.project.path)
        self.say(f"Saved {self.project.path}")

    def save_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save project", os.path.join(self._project_dir(), "session.dhat.json"),
                                              "duncehatOS projects (*.dhat.json)")
        if path:
            self.project.save(path)
            self.say(f"Saved {path}")

    def _autosave(self):
        if not self.gridpage:
            return                         # only DAW patterns are saved; SEQ + TRACK lives in the MPC
        try:
            p = self.project.path
            self.project.save(os.path.join(self._project_dir(), "autosave.dhat.json"))
            self.project.path = p
        except Exception as e:
            self.say(f"autosave failed: {e}")

    def show_help(self):
        box = QMessageBox(QMessageBox.Information, APP, self.help_text(), QMessageBox.Ok, self)
        box.setStyleSheet("#qt_msgbox_label { min-width: 720px; }")   # the narrow default: taller than a laptop screen
        box.exec()

    def help_text(self):
        # One bullet = one line here: the message box wraps them itself (hard breaks inside a bullet gave broken lines)
        return "\n".join((
            "MPC MODE",
            "• Click any button, pad or cursor key: it goes to the MPC as if you pressed it.",
            "• Pads: higher on the pad = harder hit (FULL LEVEL on = 127).",
            "• MODE, SHIFT, REC, OVERDUB, ERASE, NOTE REPEAT, NUMERIC, TAP TEMPO: click = held until the next control "
            "(MODE then a pad = that mode, REC then PLAY = record).",
            "• DATA wheel: drag around it, or scroll on the wheel or the LCD.",
            "• Keyboard: H shows the stickers. Pads Z X C / A S D / Q W E / 1 2 3, arrows, PgUp/PgDn, Space, "
            "Enter = DO IT, Esc = CANCEL, F1–F4 = banks.",
            "• The volume/gain knobs and the Q-link slider are analog: only on the MPC itself.",
            "• LEDs follow what you do in the app (the MPC doesn't report them).",
            "",
            "SEQ + TRACK (the MPC's own sequence, live)",
            "• Follows the sequence selected on the MPC: another sequence, new notes, mutes, the playhead. "
            "↻ Read again after step edits on the MPC (the app doesn't see those).",
            "• LIVE EDIT off = the app only watches. On = changes go straight into the MPC's memory (not the card: "
            "SAVE on the MPC to keep them). Ctrl+Z undoes them, Ctrl+Y redoes. While the MPC records the app sends "
            "nothing.",
            "• Top bar: click the name = rename; bars / BPM = length and tempo; Grid + swing follow the MPC's Timing "
            "Correct (LIVE EDIT: set it); Quantize (Q); Fold = only pads with notes; ⇔ ⇕ or Ctrl / Alt + wheel = "
            "zoom; SEQS / PADS show or hide those panels.",
            "• SEQUENCES: click one = the MPC switches to it (while playing: queued next). Right-click: new / copy / "
            "delete, Fix tempo (all sequences one BPM). LIVE EDIT, MIDI Screen v14.",
            "• TRACKS: click = highlight (and select it on the MPC), All = overview. M = mute, S = solo "
            "(Ctrl+click: more tracks). Right-click: rename, program, show a track without notes.",
            "• Notes: click = what it is (audition: hear it), Tab / Shift+Tab = next / previous, drag on an empty "
            "spot = select (Shift: add), Ctrl+A = all. Right-click a note: go to track, piano roll, select, "
            "quantize, delete, move / copy to a track. Dashed = muted track.",
            "• LIVE EDIT: drag a note = time / pad, its right edge = length, the velocity lane = velocity. MPC "
            "stopped: double-click = add a note (highlighted track) / remove it, Del = remove, Ctrl+C or Ctrl+X, "
            "click a spot, Ctrl+V = paste.",
            "• 12 LEVELS: +3 / −5 on a note = its tune; ▸ next to a pad name = one row per semitone. Double-click a "
            "pad name = its piano roll (the keys play the pad at that pitch; Esc = back).",
            "• PADS (under the grid): sound settings of the MPC's current program, per pad and layer L1–L4 "
            "(changes need LIVE EDIT).",
            "• LOAD / SAVE (top right, Ctrl+L): the card's folders as a list. Double-click = open / load. SAVE EVERYTHING = "
            "the MPC's Autoload folder.",
            "• Card → PC / Card → MPC (top right): the MPC's card as a drive in Windows and back, without pulling "
            "the cable (MIDI Screen v16).",
            "",
            "SYNTH",
            "• The Mono Synth runs on the MPC: LOAD HUB.WAV, then MONOSYN.WAV, then press TURN ON here.",
            "• Knobs: drag up/down or scroll. Double-click = start value. Keys: Z S X … / Q 2 W …, Esc = panic.",
            "• Sequence it with an MPC track of type MIDI on the synth's channel. Not together with Master FX.",
            "",
            "HISTORY",
            "• Every MPC action and every edit. Click a change (✎) = back to right after it; ⚠ = only half undone.",
            "",
            "SAMPLE + PROG",
            "• Open / drop a WAV, Chop (Hits = drums, Notes = bass / melody, Equal, Beat grid); drag a cut = move, double-click = add, right-click = "
            "remove. Slices go on the pads (Z X C … play them on the PC).",
            "• BOUNCE TO MPC: the WAVs + a .PGM to the card (and Documents/duncehatOS/bounces), then the program is "
            "loaded by itself.",
            "",
            "EFFECTS",
            "• The MPC's EFFECT mode: Effect set 1–20, FX1 / FX2 type and its settings, master compressor + EQ. "
            "Read every 2 s (changes on the MPC show up). Changes: LIVE EDIT + MIDI Screen v20.",
            "• Which pads are heard through FX1 / FX2: Eff send + Eff send level in the pad panel. Rates in beats "
            "(Seq sync ON) are set on the MPC.",
            "",
            "SONG",
            "• The MPC's 20 songs. A song = steps, each a sequence + repeats (0 = STOP, -1 = HOLD). Double-click a "
            "sequence = add it at the end. Changes: LIVE EDIT on, MPC stopped; each one is an undo step.",
            "• Play song = the MPC's own SONG page, from the first step. Keep songs with SAVE ALL SEQS & SONGS.",
            "",
            "DAW: parked (start with --daw to see it).",
            "",
            "Ctrl+1 … Ctrl+7 switch modes (Ctrl+8 = DAW with --daw) · F11 full screen"))

    def closeEvent(self, e):
        if self.gridpage:
            self.gridpage.set_playing(False)
        self._autosave()
        self.synthpage.shutdown()
        self.samplepage.shutdown()
        self.seqpage.shutdown()                    # piano roll: put a retuned pad back before the link stops
        self.link.all_notes_off()
        self.link.stop()
        super().closeEvent(e)


class _CtrlKeyRelease(QObject):
    """MPC MODE's panel plays pad A01 on Z (mpc_panel.PADKEYS). Ctrl+Z goes to the undo shortcut, so the panel never
    sees the press; this eats the matching release too (else it would send a 'pad up' to the MPC). Also when Ctrl
    is let go first: a key whose press went to a shortcut has its next release eaten, whatever the modifiers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.eaten = set()                 # keys pressed with Ctrl whose press the panel never got

    def eventFilter(self, obj, e):
        t = e.type()
        if t in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease) and e.isAutoRepeat():
            return False
        k = e.key() if t in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease) else None
        if t == QEvent.ShortcutOverride and e.modifiers() & Qt.ControlModifier and k in obj.PADKEYS:
            self.eaten.add(k)              # (if the panel gets the press after all, KeyPress below takes it back)
        elif t == QEvent.KeyPress:
            self.eaten.discard(k)
        elif t == QEvent.KeyRelease:
            if k in self.eaten:
                self.eaten.discard(k)
                return True
            if (e.modifiers() & Qt.ControlModifier and k in obj.PADKEYS
                    and ("pad", obj.PADKEYS[k]) not in obj.held):
                return True
        return False


class _SpinUndoKeys(QObject):
    """A spin box (BPM, bars, swing) keeps the focus after you set it, and its text box takes Ctrl+Z / Ctrl+Y for
    itself (Qt's ShortcutOverride) even when it has nothing to undo: the undo of the tempo you just set did
    nothing. While a spin box of this window has no typing of its own to undo or redo, this lets the key through to
    the window's undo / redo (Claude 2026-12-23). While you type in it, Ctrl+Z still undoes your typing."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win

    def eventFilter(self, obj, e):
        if (e.type() == QEvent.ShortcutOverride and isinstance(obj, QAbstractSpinBox) and obj.window() is self.win
                and e.modifiers() & Qt.ControlModifier and e.key() in (Qt.Key_Z, Qt.Key_Y)):
            box = obj.findChild(QLineEdit)
            redo = e.key() == Qt.Key_Y or bool(e.modifiers() & Qt.ShiftModifier)
            if box is not None and not (box.isRedoAvailable() if redo else box.isUndoAvailable()):
                return True                # not accepted: the window's Ctrl+Z / Ctrl+Y shortcut runs
        return False


def bind_settings(win):
    """The pages' own switches <-> settings.json (settings.py): each starts at its saved value and every click is
    saved. Only the real app calls this (main()): tests build windows without it, so they start from the defaults
    (test_settings.py calls it on purpose)."""
    sp, sa, pr = win.seqpage, win.samplepage, win.samplepage.programs
    for widget, key in ((sp.follow, "seq.follow"), (sp.sel_cb, "seq.click_selects"), (sp.audition_cb, "seq.audition"),
                        (sp.fold_btn, "seq.fold"), (sp.all48_btn, "all48_tracks"), (sp.hide_cb, "seq.hide_muted"),
                        (sp.pads_btn, "seq.show_pads"), (sp.seqs_btn, "seq.show_seqs"),
                        (sp.seqs.unused_cb, "seqlist.unused"), (win.history.show_mpc, "history.mpc_actions"),
                        (sa.hit_snap_cb, "sample.snap_hits"), (sa.snap_cb, "sample.snap_zero"),
                        (sa.fade, "sample.fade_ms"), (sa.norm_cb, "sample.normalize"),
                        (sa.play_mode, "sample.play_mode"), (sa.stereo_cb, "sample.stereo"),
                        (sa.after_cb, "sample.load_after"), (pr.stereo_cb, "sample.stereo"), (pr.whole_cb, "programs.whole_break")):
        ST.bind(widget, key)


def _crash_log():
    """A crash inside Qt (no Python traceback, the window just goes) writes the Python stack of every thread to
    Documents/duncehatOS/crash.log (HW 28 Dec: the app closed silently)."""
    import faulthandler
    try:
        folder = os.path.join(os.path.expanduser("~"), "Documents", "duncehatOS")
        os.makedirs(folder, exist_ok=True)
        f = open(os.path.join(folder, "crash.log"), "a", encoding="utf-8")
        f.write(f"\n--- app started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.flush()
        faulthandler.enable(file=f, all_threads=True)
        return f
    except OSError:
        faulthandler.enable()                     # (the console, then)
        return None


def main():
    _crash_file = _crash_log()                    # noqa: F841 (kept open for the whole run)
    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    skin = skins.pick(sys.argv)                   # None = Original; --skin NAME tries one without saving it
    skins.apply(app, skin, STYLESHEET)            # a skin's colours go in before any widget is built
    ST.store.use_file()                           # Documents/duncehatOS/settings.json (before the window: debug.led)
    win = MainWindow(demo="--demo" in sys.argv, led_debug="--led-debug" in sys.argv, daw="--daw" in sys.argv,
                     live_writes="--live-writes" in sys.argv)
    bind_settings(win)
    skins.build(skin, win)                        # a skin's own pages / layout, on top of the normal window
    win.show()
    if "--wav" in sys.argv[:-1]:                  # --wav FILE: open it in SAMPLE + PROG (Open WAV… without the dialog)
        win.samplepage.load(sys.argv[sys.argv.index("--wav") + 1])
    port = debug_port_from_argv(sys.argv)
    if port:                                      # off unless asked: lets duncehat_mcp.py drive the app
        win.debug_server = DebugServer(win, port)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
