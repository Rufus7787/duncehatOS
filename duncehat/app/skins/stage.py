"""
skins/stage.py - "Stage": duncehatOS for a dark room full of friends.

Black, white, the MPC's yellow function print and its LED red. Nothing subtle: huge type, chunky buttons.
The app opens on a new STAGE page (skins.add_page) with, from top to bottom:

    transport      |< START, > PLAY, [] STOP as big keys; REC+PLAY smaller and set apart (nobody hits it by accident)
    readouts       the current sequence (number + name), its BPM, a second LCD mirror, a big LIVE EDIT badge
    message strip  what the app just said (the same messages the bottom bar gets); a refusal shows up big and red
    SEQUENCES      the used sequences as big tiles: click = the MPC switches to it (queues it while playing)
    TRACK MUTE     big toggles per track, like the MPC's TRACK MUTE page: click = mute, Shift+click (or SOLO mode) = solo

Nothing here writes to the MPC by itself: every click goes through the SEQ + TRACK page's own methods
(_seq_picked, _mute_clicked, _solo_clicked, _apply_solo) and link.tap, so LIVE EDIT, the busy checks and the undo
journal work exactly as they do there. The page only READS the seqpage's data to draw itself.
"""
import re

from PySide6.QtCore import Qt, QTimer, QPointF, QRectF, QSize
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

import skins
from lcd import LcdWidget

ID = "stage"
TITLE = "Stage"
BLURB = ("For nights with friends: black, white, yellow and LED red, huge type. Opens on a STAGE page with big "
         "transport keys, sequence tiles and a TRACK MUTE grid.")

# --- the four colours of the stage (plus two helpers) ------------------------------------------------------------
BLACK = "#000000"
WHITE = "#ffffff"
YELLOW = "#ffd21f"       # the MPC's yellow function print, a bit brighter so it reads across a dark room
RED = "#ff2a1c"          # LED red, as photographed lit (theme.C["led_red"])
RED_FILL = "#c8150a"     # a deeper red for filled tiles: white text on it stays readable
GREY = "#9a9a9a"         # dimmed text (still readable on black)

PALETTE = {
    "bg": BLACK, "chrome": "#0b0b0b", "chrome_hi": "#181818", "line": "#4a4a4a",
    "text": WHITE, "text_dim": "#b0b0b0",
    "accent": YELLOW, "accent2": WHITE, "label_fn": YELLOW,
    "danger": RED, "led_red": RED,
    "body": "#111111", "body_hi": "#1c1c1c",           # MPC MODE's panel: a little blacker, still a hardware body
}

# Extra rules after the normal stylesheet. The Original's checked buttons are a dim brown (#3a3320): here they get
# a clearly yellow-ish fill. Inline styles of single widgets still win (Qt prefers a widget's own stylesheet).
STYLESHEET = f"""
QPushButton, QToolButton {{ border: 2px solid #4a4a4a; font-weight: bold; }}
QPushButton:hover, QToolButton:hover {{ border-color: {WHITE}; }}
QPushButton:checked, QToolButton:checked {{ background: #4a3c00; border-color: {YELLOW}; color: {YELLOW}; }}
QMenu::item:selected {{ background: {YELLOW}; color: {BLACK}; }}
QLabel#h {{ color: {YELLOW}; }}
QToolTip {{ background: {BLACK}; color: {WHITE}; border: 2px solid {YELLOW}; }}
"""

# Words that mean "the app said no" (LIVE EDIT off, busy, recording, ...): such a message turns the strip red
REFUSAL = re.compile(r"LIVE EDIT is off|switch LIVE EDIT on|\bbusy\b|recording|no changes|can't|cannot|isn't|"
                     r"didn't|not read|failed|refus|\bfirst\b|needs MIDI Screen|try again|in a moment|"
                     r"Nothing queued|Solo is on", re.I)
BANNER_PX = 26          # message strip text size (set in its stylesheet: the app's 12px rule would beat setFont)
MESSAGE_FADE_MS = 8000   # after this a message goes grey (it stays readable, but it's clearly old news)


def font(px, weight=QFont.Black):
    """A big bold font. A list of families: Windows has Segoe UI, Linux falls back to the next one it has."""
    f = QFont()
    f.setFamilies(["Segoe UI", "Arial", "Liberation Sans", "DejaVu Sans"])
    f.setPixelSize(px)
    f.setWeight(weight)
    return f


# ------------------------------------------------------------------------------------------------------------------
class BigText(QWidget):
    """One line of text, painted as big as asked and cut off with '…' when there's no room (never pushes the
    window wider: Windows draws text wider than Linux, so no fixed widths for text anywhere on this page)."""

    def __init__(self, px, color=WHITE, align=Qt.AlignLeft):
        super().__init__()
        self.text, self.color, self.align = "", color, align
        self.big = font(px)        # our own font: the app stylesheet's "font-size: 12px" would win over setFont()
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set(self, text, color=None):
        if (text, color or self.color) != (self.text, self.color):
            self.text, self.color = text, color or self.color
            self.update()

    def sizeHint(self):
        return QSize(200, QFontMetrics(self.big).height())

    def minimumSizeHint(self):
        return QSize(40, QFontMetrics(self.big).height())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setFont(self.big)
        p.setPen(QColor(self.color))
        shown = p.fontMetrics().elidedText(self.text, Qt.ElideRight, self.width())
        p.drawText(self.rect(), self.align | Qt.AlignVCenter, shown)


class Tile(QAbstractButton):
    """A big tile, painted by hand: a big number top left, a tag top right ("ON MPC", "MUTED"...), a name and
    a small second line at the bottom. `look` picks the colours (LOOKS). Used for sequences AND tracks."""

    # look -> (fill, border, number + name colour, tag colour)
    LOOKS = {
        "idle":    (BLACK, WHITE, WHITE, GREY),
        "now":     (YELLOW, YELLOW, BLACK, BLACK),      # the sequence the MPC is on
        "next":    (BLACK, YELLOW, YELLOW, YELLOW),     # queued as the next sequence (while playing)
        "pending": ("#2a2a2a", YELLOW, WHITE, YELLOW),  # the app is switching the MPC to it right now
        "muted":   (RED_FILL, RED, WHITE, WHITE),
        "solo":    (YELLOW, YELLOW, BLACK, BLACK),
        "silent":  (BLACK, "#5a5a5a", GREY, GREY),      # not muted, but silent because others are soloed
    }

    def __init__(self, key, min_h, big_px):
        super().__init__()
        self.key = key                      # sequence or track number
        self.big_px = big_px
        self.name, self.sub, self.tag, self.look, self.mark = "", "", "", "idle", False
        self.mods = Qt.NoModifier           # Shift / Ctrl held at the last click (read in the clicked handler)
        self.setMinimumSize(110, min_h)
        self.setMaximumHeight(int(min_h * 1.5))        # a few tiles must not grow into giant slabs
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)                 # keys stay with the page
        self.setAttribute(Qt.WA_Hover, True)            # repaint on mouse enter / leave (thicker border)

    def set(self, name, sub="", tag="", look="idle", mark=False):
        """Only repaints when something changed (the page calls this 4x a second)."""
        new = (name, sub, tag, look, mark)
        if new != (self.name, self.sub, self.tag, self.look, self.mark):
            self.name, self.sub, self.tag, self.look, self.mark = new
            self.setToolTip(f"{self.key:02d} {name}" + (f" · {tag}" if tag else ""))
            self.update()

    def mouseReleaseEvent(self, e):
        self.mods = e.modifiers()           # (before super(): that's where `clicked` is sent)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        fill, border, ink, tagc = self.LOOKS.get(self.look, self.LOOKS["idle"])
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        bg = QColor(fill)
        if self.isDown():                                # pressed: a flash of grey, so you SEE the hit
            bg = QColor("#555555")
        p.setPen(QPen(QColor(border), 6 if self.underMouse() else 3))
        p.setBrush(bg)
        p.drawRoundedRect(r, 10, 10)
        if self.mark:                                    # the MPC's current track: a fat bar on the left edge
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(BLACK if fill == YELLOW else YELLOW))
            p.drawRoundedRect(QRectF(r.left() + 6, r.top() + 10, 9, r.height() - 20), 3, 3)
        x = r.left() + (26 if self.mark else 16)
        inner = QRectF(x, r.top() + 10, r.right() - x - 14, r.height() - 18)
        # number, big, top left. Digits have no tails below the line: their height is the font's cap height
        p.setFont(font(self.big_px))
        fm = p.fontMetrics()
        base = inner.top() + fm.capHeight()             # baseline of the number
        p.setPen(QColor(ink))
        p.drawText(QPointF(inner.left(), base), f"{self.key:02d}")
        num_w = fm.horizontalAdvance("00  ")
        # tag, top right (in whatever room the number leaves)
        if self.tag:
            p.setFont(font(max(13, self.big_px // 3)))
            p.setPen(QColor(tagc))
            tag_r = QRectF(inner.left() + num_w, inner.top() - 2, inner.width() - num_w, base - inner.top() + 4)
            p.drawText(tag_r, Qt.AlignRight | Qt.AlignTop,
                       p.fontMetrics().elidedText(self.tag, Qt.ElideRight, int(tag_r.width())))
        # name (+ a small second line) under the number, cut off with '…' when long. Not enough room? The second
        # line goes first, then the name gets smaller: the number always stays whole
        room = inner.bottom() - base - 10
        name_f, sub_f = font(max(15, int(self.big_px * 0.55))), font(max(12, self.big_px // 3), QFont.Bold)
        name_h, sub_h = QFontMetrics(name_f).height(), QFontMetrics(sub_f).height()
        show_sub = bool(self.sub) and room >= name_h + sub_h
        if room < name_h:
            name_f = font(max(11, int(room * 0.7)))
            name_h = QFontMetrics(name_f).height()
        bottom = inner.bottom()
        if show_sub:
            p.setFont(sub_f)
            p.setPen(QColor(tagc if self.look != "idle" else GREY))
            p.drawText(QRectF(inner.left(), bottom - sub_h, inner.width(), sub_h), Qt.AlignLeft | Qt.AlignVCenter,
                       p.fontMetrics().elidedText(self.sub, Qt.ElideRight, int(inner.width())))
            bottom -= sub_h
        p.setFont(name_f)
        p.setPen(QColor(ink))
        p.drawText(QRectF(inner.left(), bottom - name_h, inner.width(), name_h), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.name, Qt.ElideRight, int(inner.width())))


def key_style(fill, ink, border, px, pressed="#bdbdbd"):
    """Stylesheet of a transport key (QPushButton): a chunky rounded cap."""
    return (f"QPushButton {{ background: {fill}; color: {ink}; border: 3px solid {border}; border-radius: 12px;"
            f" font-size: {px}px; font-weight: 900; padding: 4px 10px; }}"
            f" QPushButton:hover {{ border: 5px solid {YELLOW if border != YELLOW else WHITE}; }}"
            f" QPushButton:pressed {{ background: {pressed}; color: {BLACK}; }}")


class TileGrid(QScrollArea):
    """Tiles in rows of `cols`, scrolling when there are more than fit. A note (e.g. 'reading…') when empty."""

    def __init__(self, cols):
        super().__init__()
        self.cols = cols
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        self.grid = QGridLayout(body)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(10)
        self.note = QLabel("")
        self.note.setStyleSheet(f"color: {GREY}; font-size: 22px; font-weight: bold;")
        self.setWidget(body)
        self.tiles = {}                     # key (sequence / track number) -> Tile

    def fill(self, tiles, note=""):
        """Put these tiles in (the old ones go). Rows that aren't full keep the tile width the same."""
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w is not None and w is not self.note:
                w.deleteLater()
        for r in range(self.grid.rowCount()):            # forget the old spare-room row
            self.grid.setRowStretch(r, 0)
        self.tiles = {t.key: t for t in tiles}
        cols = min(self.cols, max(4, len(tiles)))       # few tiles: wider ones (4 tracks = 4 fat tiles in a row)
        for i, t in enumerate(tiles):
            self.grid.addWidget(t, i // cols, i % cols)
        for c in range(self.cols):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)
        rows = (len(tiles) + cols - 1) // cols
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.grid.addWidget(self.note, rows, 0, 1, cols)
        for r in range(rows):                            # tiles grow up to their maximum height, the rest of
            self.grid.setRowStretch(r, 1)                # the room goes below them
        self.grid.setRowStretch(rows + 1, 1)


# ------------------------------------------------------------------------------------------------------------------
class StagePage(QWidget):
    """The STAGE page. Reads: link (transport, current sequence / track, LIVE EDIT) and the seqpage (its LiveSeq,
    its sequences list, its track list). Writes: only through link.tap and the seqpage's own click handlers."""

    def __init__(self, win):
        super().__init__()
        self.win, self.link, self.sp = win, win.link, win.seqpage
        self.setObjectName("stage")
        self._seq_keys = self._trk_keys = None          # what the tile grids show now (rebuilt when it changes)
        self._seen_seq = None                           # MPC sequence seen last (a change -> read the list again)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 10)
        root.setSpacing(10)
        root.addLayout(self._build_top())

        # --- the message strip: the bottom bar's messages, big. Fixed height (2 lines) so nothing jumps
        self.banner = QLabel("")
        self.banner.setWordWrap(True)
        self.banner.setFixedHeight(QFontMetrics(font(BANNER_PX, QFont.Bold)).lineSpacing() * 2 + 20)
        self._banner_look("old")
        root.addWidget(self.banner)
        self._fade = QTimer(self)
        self._fade.setSingleShot(True)
        self._fade.timeout.connect(lambda: self._banner_look("old"))

        # --- SEQUENCES
        root.addLayout(self._header("SEQUENCES", "click = switch the MPC to it · while playing: queued as next"))
        self.seq_grid = TileGrid(8)
        root.addWidget(self.seq_grid, 2)

        # --- TRACK MUTE (+ SOLO mode / SOLO OFF on the right of its header)
        head = self._header("TRACK MUTE", "click = mute / unmute · Shift+click = solo")
        self.mute_hint = head.itemAt(1).widget()
        self.solo_off = QPushButton("SOLO OFF")
        self.solo_off.setStyleSheet(key_style(YELLOW, BLACK, YELLOW, 20))
        self.solo_off.setToolTip("Every track plays again (each gets its own mute back)")
        self.solo_off.clicked.connect(self._solo_off)
        self.solo_mode = QPushButton("SOLO MODE")
        self.solo_mode.setCheckable(True)
        self.solo_mode.setToolTip("On: a click solos a track (click it again: solo off), Shift+click adds / removes it.")
        self.solo_mode.toggled.connect(self._solo_mode_changed)
        for b in (self.solo_off, self.solo_mode):
            b.setFocusPolicy(Qt.NoFocus)
            b.setMinimumHeight(48)
            head.addWidget(b)
        self._solo_mode_changed(False)
        root.addLayout(head)
        self.trk_grid = TileGrid(8)
        root.addWidget(self.trk_grid, 3)

        # --- wiring: the same messages win.say gets (see MainWindow.__init__ "wiring")
        for w in (win.panel, win.seqpage, win.synthpage, win.gridpage, win.history, win.samplepage):
            sig = getattr(w, "status_msg", None) or getattr(w, "message", None)
            if sig:
                sig.connect(self.show_message)
        win.project.history.message.connect(self.show_message)
        win.usb.say.connect(self.show_message)
        # redraw soon after anything changes (a 0 ms timer: runs after the seqpage has handled the same signal,
        # and ten signals in a row still mean one redraw)
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.setInterval(0)
        self._soon.timeout.connect(self.sync)
        live = self.sp.live
        for sig in (live.changed, live.header_changed, live.mutes_changed, self.link.state_changed,
                    self.sp.seqs.lst.ready, self.sp.writes.toggled):
            sig.connect(lambda *_: self._soon.start())
        # ... and a slow poll for what has no signal (link.playing set by our own keys, the seqsel finishing)
        self._poll = QTimer(self)
        self._poll.timeout.connect(self.sync)

    # ---- building
    def _build_top(self):
        top = QHBoxLayout()
        top.setSpacing(12)
        # transport: the three keys you use all night
        self.k_start = self._key("|◀  START", "PLAY_START", "Play from the start (PLAY START)")
        self.k_play = self._key("▶  PLAY", "PLAY", "Play from here (PLAY)")
        self.k_stop = self._key("■  STOP", "STOP", "Stop (STOP)")
        for k in (self.k_start, self.k_play, self.k_stop):
            k.setMinimumSize(170, 124)
            top.addWidget(k)
        # REC+PLAY: smaller, after a gap and a line, with a warning above it
        top.addSpacing(30)
        line = QFrame()
        line.setFixedWidth(3)
        line.setStyleSheet(f"background: {RED_FILL};")
        top.addWidget(line)
        top.addSpacing(18)
        rec_col = QVBoxLayout()
        rec_col.addStretch(1)
        warn = QLabel("RECORDS!")
        warn.setStyleSheet(f"color: {RED}; font-size: 14px; font-weight: 900; letter-spacing: 2px;")
        rec_col.addWidget(warn, 0, Qt.AlignHCenter)
        self.k_rec = self._key("●  REC+PLAY", "REC_PLAY", "Record + play (REC+PLAY): records onto the MPC's track")
        self.k_rec.setMinimumSize(140, 56)
        rec_col.addWidget(self.k_rec)
        top.addLayout(rec_col)
        top.addSpacing(30)
        # readouts: sequence number + name, BPM
        info = QVBoxLayout()
        info.setSpacing(0)
        self.seq_lbl = BigText(22, YELLOW)
        self.seq_name = BigText(58)
        tempo_row = QHBoxLayout()
        self.bpm = BigText(46)
        self.bpm.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.bpm.setMinimumWidth(QFontMetrics(self.bpm.big).horizontalAdvance("000.0") + 16)
        self.bars = BigText(22, GREY)
        tempo_row.addWidget(self.bpm)
        tempo_row.addWidget(self.bars, 1)
        info.addWidget(self.seq_lbl)
        info.addWidget(self.seq_name)
        info.addLayout(tempo_row)
        info.addStretch(1)
        top.addLayout(info, 1)
        # right: a second LCD mirror (read-only: no DATA wheel on the couch) + the LIVE EDIT badge
        right = QVBoxLayout()
        right.setSpacing(8)
        self.lcd = LcdWidget()
        self.lcd.setFixedSize(352, 80)                  # the LCD keeps its 4.4 : 1 shape
        self.lcd.setToolTip("Live copy of the MPC's LCD")
        st = self.win.mirror.state                      # start with what the strip's LCD shows now
        self.lcd.set_display(list(st.codes), st.cursor)
        self.link.display.connect(self.lcd.set_display)
        self.badge = QLabel("")
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setMinimumHeight(48)
        self.badge.setToolTip("LIVE EDIT: may the app change the MPC (mutes, notes...)? "
                              "Switched on SEQ + TRACK (top right). Display only here.")
        right.addWidget(self.lcd)
        right.addWidget(self.badge)
        right.addStretch(1)
        top.addLayout(right)
        return top

    def _key(self, label, mpc_key, tip):
        b = QPushButton(label)
        b.setFocusPolicy(Qt.NoFocus)
        b.setToolTip(tip)
        b.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        b.clicked.connect(lambda _=False: self._tap(mpc_key))
        b.mpc_key, b.lit = mpc_key, None
        return b

    def _header(self, title, hint):
        row = QHBoxLayout()
        row.setSpacing(14)
        t = QLabel(title)
        t.setStyleSheet(f"color: {YELLOW}; font-size: 24px; font-weight: 900; letter-spacing: 3px;")
        h = QLabel(hint)
        h.setStyleSheet(f"color: {GREY}; font-size: 16px; font-weight: bold;")
        h.setMinimumWidth(10)                            # may be cut off on a narrow window, never pushes it wider
        row.addWidget(t)
        row.addWidget(h, 1)
        return row

    # ---- showing / hiding: keep the seqpage's LiveSeq watching the MPC while STAGE is on screen
    def showEvent(self, e):
        # LiveSeq only watches the MPC while SEQ + TRACK is visible (its showEvent sets live.active). The stage needs
        # the same live data, so it does what that showEvent does for the parts it uses (hook wish: see report).
        self.sp.live.active = True
        self.link.set_led_interval(500)
        self.sp.seqs.refresh()
        self._poll.start(250)
        self.sync()
        super().showEvent(e)

    def hideEvent(self, e):
        self._poll.stop()
        if not self.sp.isVisible():                     # switched to SEQ + TRACK? Then it keeps watching itself
            self.sp.live.active = False
            self.link.set_led_interval(250)
        super().hideEvent(e)

    # ---- messages
    def show_message(self, text):
        """Every message the bottom bar gets, big. A refusal (LIVE EDIT off, busy...) in red."""
        if not text:
            return
        if "LIVE EDIT is off" in text or "switch LIVE EDIT on" in text:
            text += "   ·   the switch is on SEQ + TRACK (Ctrl+2)"     # (its "top right" means there, not here)
        self.banner.setText(text)
        self._banner_look("no" if REFUSAL.search(text) else "info")
        self._fade.start(MESSAGE_FADE_MS)

    def _banner_look(self, kind):
        fill, ink, bar = {"no": (RED_FILL, WHITE, WHITE), "info": ("#141414", WHITE, YELLOW),
                          "old": ("#0b0b0b", GREY, "#3a3a3a")}[kind]
        self.banner.setStyleSheet(f"QLabel {{ background: {fill}; color: {ink}; border-left: 12px solid {bar};"
                                  f" border-radius: 6px; padding: 4px 14px; font-size: {BANNER_PX}px; font-weight: bold; }}")
        self.banner.kind = kind                          # (the test reads this)

    def _refuse(self, text):
        """The stage's own 'no' (e.g. busy): in the big strip AND the bottom bar, like every other message."""
        self.win.say(text)
        self.show_message(text)

    # ---- clicks: all through the existing methods
    def _tap(self, mpc_key):
        self.link.tap(mpc_key)                           # the same call as the strip's transport keys (TopRemote)
        self._soon.start()

    def _seq_clicked(self, num):
        self.sp._seq_picked(num)                         # = a click in SEQ + TRACK's sequences list
        self._soon.start()

    def _track_clicked(self, num):
        sp = self.sp
        seq = sp.live.seq
        if not seq:
            self._refuse("The sequence isn't read yet: try again in a moment")
            return
        if num not in seq["tracks"]:
            self._refuse(f"Track {num:02d} isn't read yet: try again in a moment")
            return
        tile = self.trk_grid.tiles.get(num)
        mods = (tile.mods if tile else Qt.NoModifier) & (Qt.ShiftModifier | Qt.ControlModifier)
        if self.solo_mode.isChecked():                   # SOLO mode: click = solo it, Shift+click = add / remove
            sp._solo_clicked(num, bool(mods))
        elif mods:                                       # normal mode: Shift+click = solo only this track
            sp._solo_clicked(num, False)
        else:
            st = sp._solo_state()
            if self.link.allow_writes and st and not st.get("native"):
                # (the app's own solo works with mutes: SEQ + TRACK locks M then too)
                self._refuse("Solo is on: SOLO OFF first, then mute")
                return
            if self.link.allow_writes and sp.live._busy_writing():
                self._refuse("Busy writing to the MPC: try again in a moment")
                return
            sp._mute_clicked(num, not seq["tracks"][num]["muted"])   # = the M button in the track list
        self._soon.start()

    def _solo_off(self):
        self.sp._apply_solo(set())                       # = the seqpage's 'SOLO … ✕' button
        self._soon.start()

    def _solo_mode_changed(self, on):
        self.mute_hint.setText("SOLO MODE · click = solo only this track (again = off) · Shift+click = add / remove"
                               if on else "click = mute / unmute · Shift+click = solo")
        self.solo_mode.setStyleSheet(key_style(YELLOW, BLACK, YELLOW, 20) if on else
                                     key_style(BLACK, YELLOW, YELLOW, 20, pressed=YELLOW))

    # ---- drawing what the MPC / the app has now
    def sync(self):
        if not self.isVisible():
            return
        L, sp = self.link, self.sp
        seq = sp.live.seq
        cur = L.mpc_seq
        if cur != self._seen_seq:                        # sequence changed (here or on the MPC): read the list
            if self._seen_seq is not None:               # again, like SEQ + TRACK does while it's shown
                sp.seqs.refresh()
            self._seen_seq = cur
        self._sync_keys(L)
        self._sync_readouts(L, seq, cur)
        self._sync_seqs(L, sp, cur)
        self._sync_tracks(L, sp, seq)

    def _sync_keys(self, L):
        """Light the transport keys like the MPC's LEDs (as far as the app knows them: link.playing / rec)."""
        looks = {self.k_start: L.playing and L.from_start and not L.recording,
                 self.k_play: L.playing and not L.from_start and not L.recording,
                 self.k_stop: False,
                 self.k_rec: L.recording}
        for k, lit in looks.items():
            if k.lit == lit:
                continue
            k.lit = lit
            if k is self.k_rec:
                k.setStyleSheet(key_style(RED_FILL, WHITE, RED, 18) if lit else key_style(BLACK, RED, RED, 18))
            else:
                k.setStyleSheet(key_style(YELLOW, BLACK, YELLOW, 34) if lit else key_style(WHITE, BLACK, WHITE, 34))

    def _sync_readouts(self, L, seq, cur):
        self.seq_lbl.set(f"SEQUENCE {cur:02d}" if cur else "SEQUENCE --")
        if seq:
            self.seq_name.set(seq["name"], WHITE)
            self.bpm.set(f"{seq['tempo']:.1f}" if seq.get("tempo") else "—")
            self.bars.set(f"BPM  ·  {seq['bars']} BARS" + ("  ·  PLAYING" if L.playing else ""),
                          YELLOW if L.playing else GREY)
        else:
            self.seq_name.set("(unused)" if cur else "reading…", GREY)
            self.bpm.set("—")
            self.bars.set("BPM", GREY)
        on = bool(L.allow_writes)
        if getattr(self.badge, "on", None) != on:
            self.badge.on = on
            self.badge.setText("●  LIVE EDIT ON" if on else "○  LIVE EDIT OFF · view only")
            self.badge.setStyleSheet(
                f"QLabel {{ background: {RED_FILL}; color: {WHITE}; border: 3px solid {RED}; border-radius: 8px;"
                f" font-size: 24px; font-weight: 900; padding: 4px 10px; }}" if on else
                f"QLabel {{ background: {BLACK}; color: {GREY}; border: 3px solid #5a5a5a; border-radius: 8px;"
                f" font-size: 20px; font-weight: 900; padding: 4px 10px; }}")

    def _sync_seqs(self, L, sp, cur):
        lst = sp.seqs.lst
        entries = lst.entries
        keys = sorted(entries)
        if keys != self._seq_keys:                      # other sequences than before: new tiles
            self._seq_keys = keys
            tiles = []
            for num in keys:
                t = Tile(num, 118, 46)
                t.clicked.connect(lambda _=False, n=num: self._seq_clicked(n))
                tiles.append(t)
            self.seq_grid.fill(tiles, "" if keys else
                               ("reading the sequence list…" if lst.used is None else "no sequences on the MPC"))
        busy_to = sp.seqsel.want if sp.seqsel.busy else None
        nxt = L.mpc_next if L.playing else 0
        for num, t in self.seq_grid.tiles.items():
            e = entries.get(num, {})
            sub = f"{e.get('bars', '?')} bars" + (f" · {e['tempo']:.1f} BPM" if e.get("tempo") else "")
            if num == busy_to and num != cur:
                t.set(e.get("name", ""), sub, "SWITCHING…", "pending")
            elif num == cur:
                t.set(e.get("name", ""), sub, "ON MPC", "now")
            elif num == nxt:
                t.set(e.get("name", ""), sub, "NEXT", "next")
            else:
                t.set(e.get("name", ""), sub)

    def _sync_tracks(self, L, sp, seq):
        # the tracks SEQ + TRACK lists (tracks with notes, plus the MPC's current one), in its order
        keys = [sp.tracks.item(i).data(Qt.UserRole) for i in range(sp.tracks.count())] if seq else []
        if keys != self._trk_keys:
            self._trk_keys = keys
            tiles = []
            for num in keys:
                t = Tile(num, 136, 60)
                t.clicked.connect(lambda _=False, n=num: self._track_clicked(n))
                tiles.append(t)
            self.trk_grid.fill(tiles, "" if keys else ("reading the sequence…" if seq is None and L.mpc_seq
                                                       else "no tracks with notes in this sequence"))
        st = sp._solo_state() if seq else None
        soloed = st["on"] if st else set()
        self.solo_off.setVisible(bool(soloed))
        for num, t in self.trk_grid.tiles.items():
            tr = seq["tracks"].get(num, {}) if seq else {}
            name = (tr.get("name") or "").strip() or f"Track{num:02d}"
            prog = tr.get("program") or ""
            if num in soloed:
                t.set(name, prog, "SOLO", "solo", num == L.mpc_track)
            elif soloed:                                 # someone else is soloed: this one is silent
                t.set(name, prog, "MUTED" if tr.get("muted") else "SILENT", "silent", num == L.mpc_track)
            elif tr.get("muted"):
                t.set(name, prog, "MUTED", "muted", num == L.mpc_track)
            else:
                t.set(name, prog, "", "idle", num == L.mpc_track)


# ------------------------------------------------------------------------------------------------------------------
def build(win):
    """Called once by skins.build(): add the STAGE page and open the app on it."""
    page = StagePage(win)
    win.stage = page
    i = skins.add_page(win, "STAGE", page, focus=page, remote=False,
                       message="STAGE · big transport, sequence tiles, TRACK MUTE · LIVE EDIT is switched on SEQ + TRACK")
    win.stage_index = i
    win.set_mode(i)
