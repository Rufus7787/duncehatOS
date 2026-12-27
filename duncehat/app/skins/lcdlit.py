"""
skins/lcdlit.py - "LCD Lit": the MPC500's lit LCD as the theme, plus a DIVE page for menu diving.

Look: the cyan backlight (#8ff0ff -> #45c8f5) with deep navy ink is used for what has your attention: the current
mode button, selections, headers, the MPC's track and DO IT. Everything else stays dark charcoal like the MPC's body,
so the screen is bright where it matters and calm elsewhere.

DIVE page (the app opens on it): a big copy of the MPC's LCD with the MPC keys around it, like on the hardware, all
playable from the keyboard (each key has its "sticker"), and on the right a PROGRAMS overview: which program sits on
which track of which sequence, where else it is used, and which pads of a program no track plays.

Everything that changes the MPC goes through the app's own methods (link.tap / select_mode / wheel for keys,
SeqTrackPage's track list + _seq_picked for a jump), so busy checks, LIVE EDIT and the history still apply.
The PROGRAMS table only READS what SEQ + TRACK already read (its sequence, its cache, its program maps).
"""
import time
from collections import Counter, defaultdict

from PySide6.QtCore import Qt, QRectF, QPointF, QTimer, QSize
from PySide6.QtGui import QPainter, QColor, QPen, QLinearGradient, QKeySequence, QShortcut, QBrush, QFontMetrics
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QGridLayout, QLabel, QPushButton, QSplitter,
                               QAbstractButton, QTreeWidget, QTreeWidgetItem, QSizePolicy, QHeaderView)

import skins
import seqread as S
from lcd import LcdWidget
from mpc_panel import PAD_INFO
from theme import C, ui_font, panel_font

ID = "lcdlit"
TITLE = "LCD Lit"
BLURB = ("The MPC's lit cyan LCD as the theme, and a DIVE page: a big LCD with the MPC keys around it (keyboard "
         "stickers) and a PROGRAMS overview: which program is on which track.")

# the LCD's own colours (theme.py took them from photos of Rufus' MPC)
LIT_TOP, LIT_BOT = "#8ff0ff", "#45c8f5"      # backlight, top -> bottom
INK, INK2 = "#0d23a8", "#0d1f8f"            # lit pixels = deep navy
TINT = "#0f2f52"                            # "unlit LCD": dark blue for things that are on but not focused
STICKER = "#ead04f"                         # keyboard stickers in the yellow of the function print

PALETTE = {
    "bg": "#101114", "chrome": "#17181c", "chrome_hi": "#212328", "line": "#2c3038",   # charcoal chrome
    "text": "#e1e7ea", "text_dim": "#8b959b",
    "accent": LIT_TOP,                      # was yellow: focus / selection / the MPC's track are lit cyan now
    "accent2": LIT_BOT,
}

LIT_GRAD = f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {LIT_TOP}, stop:1 {LIT_BOT})"
STYLESHEET = f"""
QPushButton:checked, QToolButton:checked {{ background: {TINT}; border-color: {LIT_BOT}; color: {LIT_TOP}; }}
QPushButton:checked:disabled {{ background: #15222c; border-color: #2a4452; color: #56707c; }}
QMenu::item:selected {{ background: {LIT_GRAD}; color: {INK}; }}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{ selection-background-color: {LIT_BOT}; selection-color: {INK}; }}
QListWidget::item:selected {{ background: {TINT}; border-left: 3px solid {LIT_TOP}; }}
QLabel#litHead {{ background: {LIT_GRAD}; color: {INK}; font-weight: 900; letter-spacing: 2px; font-size: 13px;
    padding: 4px 10px; border-radius: 4px; }}
QLabel#fn {{ color: {C['label_fn']}; font-weight: bold; letter-spacing: 1px; font-size: 11px; background: transparent; }}
QLabel#trail {{ background: {C['window']}; color: {LIT_TOP}; border: 1px solid {C['line']}; border-radius: 4px;
    padding: 6px 10px; font-family: Consolas, 'DejaVu Sans Mono', monospace; font-size: 13px; }}
#diveFace {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {C['body_hi']}, stop:1 {C['body']});
    border: 1px solid {C['body_edge']}; border-radius: 12px; }}
QTreeWidget#progTree {{ background: {C['window']}; border: 1px solid {C['line']}; border-radius: 4px;
    alternate-background-color: #0c0e12; font-size: 13px; }}
QTreeWidget#progTree::item {{ padding: 3px 2px; }}
QTreeWidget#progTree::item:selected {{ background: {LIT_GRAD}; color: {INK}; }}
QTreeWidget#progTree QHeaderView::section {{ background: {C['chrome_hi']}; color: {C['label_fn']}; border: none;
    border-right: 1px solid {C['line']}; padding: 4px 6px; font-weight: bold; letter-spacing: 1px; font-size: 11px; }}
"""

MODES = [PAD_INFO[k][1] for k in range(1, 13)]       # SLIDER, LOAD ... SONG: MODE + pad 1..12 (yellow print)


def mode_key(k):
    """Keyboard key of mode k (0-based): F1..F10, F12; STEP EDIT gets Shift+F11 (plain F11 = full screen)."""
    return "Shift+F11" if k == 10 else f"F{k + 1}"


# ------------------------------------------------------------------ a painted MPC key with its keyboard sticker
CAPS = {  # kind -> (top colour, bottom colour, text colour): the cap colours of the hardware + "lit" for DO IT
    "cream": (C["cream"], C["cream_lo"], "#1b1b1e"),
    "grey": (C["grey_btn"], C["grey_btn_lo"], "#1b1b1e"),
    "red": (C["red_btn"], C["red_btn_lo"], C["label"]),
    "dark": ("#2c2d33", "#1e1f23", C["label_fn"]),     # mode keys: yellow print like on the pads
    "lit": (LIT_TOP, LIT_BOT, INK),
}


class KeyCap(QAbstractButton):
    """One MPC key, drawn like a rubber cap, with a small yellow sticker (top right) naming its keyboard key.
    num = a green number in front of the label (the pad number of a mode, like the green print on the pads)."""

    def __init__(self, label, sticker="", kind="dark", num="", parent=None):
        super().__init__(parent)
        self.setText(label)
        self.sticker, self.kind, self.num = sticker, kind, num
        self.setFocusPolicy(Qt.NoFocus)                  # the keyboard stays with the DIVE page (its shortcuts)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)             # repaint on hover (border lights up)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        # measured, not fixed: Windows draws text wider than Linux
        w = QFontMetrics(panel_font(14)).horizontalAdvance(self.num + "  " + self.text()) + 26
        if self.sticker:
            w = max(w, QFontMetrics(ui_font(10, True)).horizontalAdvance(self.sticker) + 30)
        return QSize(max(46, w), 46)

    def minimumSizeHint(self):                           # never narrower than its label (no cut-off text)
        fm = QFontMetrics(panel_font(14))
        return QSize(max(40, fm.horizontalAdvance(self.num + "  " + self.text()) + 14), 46)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        top, bot, ink = CAPS[self.kind]
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -2.5)
        if self.isDown():
            r.translate(0, 1)                            # pressed: the cap sinks a little
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor(top).darker(115) if self.isDown() else QColor(top))
        g.setColorAt(1, QColor(bot))
        p.setBrush(g)
        hover = self.underMouse() and self.isEnabled()
        p.setPen(QPen(QColor(LIT_TOP) if hover else QColor(0, 0, 0, 200), 1.4 if hover else 1))
        p.drawRoundedRect(r, 6, 6)
        # label (pushed down a bit when there is a sticker, so they never overlap)
        body = r.adjusted(4, 9 if self.sticker else 0, -4, 0)
        p.setFont(panel_font(14))
        fm = p.fontMetrics()
        text = fm.elidedText(self.text(), Qt.ElideRight, int(body.width() - (fm.horizontalAdvance(self.num + " ")
                                                                            if self.num else 0)))
        if self.num:                                     # green number + yellow name, centred together
            nw, tw = fm.horizontalAdvance(self.num + " "), fm.horizontalAdvance(text)
            x = body.center().x() - (nw + tw) / 2
            p.setPen(QColor(C["label_num"]))
            p.drawText(QRectF(x, body.top(), nw, body.height()), Qt.AlignVCenter | Qt.AlignLeft, self.num)
            p.setPen(QColor(ink))
            p.drawText(QRectF(x + nw, body.top(), tw + 2, body.height()), Qt.AlignVCenter | Qt.AlignLeft, text)
        else:
            p.setPen(QColor(ink))
            p.drawText(body, Qt.AlignCenter, text)
        if self.sticker:
            paint_sticker(p, QPointF(r.right() - 3, r.top() + 3), self.sticker)


def paint_sticker(p, top_right, text):
    """A small yellow label with dark print, its top-right corner at top_right (like the MPC MODE panel's H stickers)."""
    p.setFont(ui_font(10, True))
    w = p.fontMetrics().horizontalAdvance(text) + 8
    box = QRectF(top_right.x() - w, top_right.y(), w, 14)
    p.setPen(QPen(QColor(0, 0, 0, 160), 0.8))
    p.setBrush(QColor(STICKER))
    p.drawRoundedRect(box, 2.5, 2.5)
    p.setPen(QColor("#1b1b1e"))
    p.drawText(box, Qt.AlignCenter, text)


class DataWheel(QWidget):
    """The DATA wheel: scroll on it, or drag up / down (one step per 14 pixels). The notch turns with it."""

    def __init__(self, turn):
        super().__init__()
        self.turn, self.angle, self.drag = turn, 0.0, None
        self.setFixedSize(124, 124)
        self.setCursor(Qt.SizeVerCursor)
        self.setToolTip("DATA wheel: scroll or drag up / down · keys PgUp / PgDn or + / − (Shift = 10 steps)")

    def step(self, d):
        self.angle += 18 * d
        self.update()
        self.turn(d)

    def wheelEvent(self, e):
        y = e.angleDelta().y()
        if y:                                             # (a sideways touchpad swipe has y = 0: no turn)
            self.step(1 if y > 0 else -1)

    def mousePressEvent(self, e):
        self.drag = e.position().y()

    def mouseMoveEvent(self, e):
        if self.drag is None:
            return
        while e.position().y() < self.drag - 14:         # up = +, like turning the wheel clockwise
            self.drag -= 14
            self.step(+1)
        while e.position().y() > self.drag + 14:
            self.drag += 14
            self.step(-1)

    def mouseReleaseEvent(self, _):
        self.drag = None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c, rad = QPointF(62, 62), 56.0
        p.setPen(QPen(QColor(0, 0, 0, 220), 2))
        g = QLinearGradient(0, 6, 0, 118)
        g.setColorAt(0, QColor(C["wheel"]))
        g.setColorAt(1, QColor(C["wheel_lo"]))
        p.setBrush(g)
        p.drawEllipse(c, rad, rad)
        p.save()                                          # knurling + the finger dimple turn with the wheel
        p.translate(c)
        p.rotate(self.angle)
        p.setPen(QPen(QColor(0, 0, 0, 70), 1.2))
        for i in range(36):
            p.rotate(10)
            p.drawLine(QPointF(0, -rad + 2), QPointF(0, -rad + 7))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(C["wheel_lo"]))
        p.drawEllipse(QPointF(0, -rad * 0.6), 8, 8)
        p.restore()
        p.setPen(QColor("#2a2a2e"))
        p.setFont(panel_font(12))
        p.drawText(QRectF(c.x() - 30, c.y() - 8, 60, 16), Qt.AlignCenter, "DATA")


def fn_label(text):
    """A small heading in the yellow function print."""
    lb = QLabel(text)
    lb.setObjectName("fn")
    return lb


# ------------------------------------------------------------------ the face: big LCD + the keys around it
class DiveFace(QWidget):
    """The MPC's face around a big copy of its LCD. `act(name)` is the page's method that does a key."""

    TRAIL = 9                      # keys shown in the trail
    LOG = 8                        # screens kept in the dive log

    def __init__(self, win, act):
        super().__init__()
        self.setObjectName("diveFace")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.link, self.act, self.buttons = win.link, act, {}
        grid = QGridLayout(self)
        grid.setContentsMargins(26, 18, 26, 18)
        grid.setHorizontalSpacing(26)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(1, 1)                      # spare width goes to the LCD's column
        grid.setRowStretch(0, 1)                         # the keys float a bit above the middle of the face
        grid.setRowStretch(6, 2)

        # MODE column: the 12 modes of MODE + pad, as keys (F1..F12)
        modes = QGridLayout()
        modes.setSpacing(6)
        modes.addWidget(fn_label("MODE  ·  hold MODE + pad"), 0, 0, 1, 2)
        modes.setRowStretch(7, 1)
        for k, name in enumerate(MODES):
            b = self._key(f"mode{k}", name, mode_key(k).replace("Shift+", "⇧"), "dark", str(k + 1))
            modes.addWidget(b, 1 + k % 6, k // 6)
        grid.addLayout(modes, 1, 0, 3, 1)

        # the big LCD: 3x the strip's mirror, same 4.4 : 1 shape; scroll on it = DATA wheel
        self.lcd = LcdWidget()
        self.lcd.setMinimumSize(528, 120)                # (a smaller window squeezes it, keeping the shape)
        self.lcd.setMaximumSize(726, 165)
        self.lcd.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.lcd.state.set(win.mirror.state.codes, win.mirror.state.cursor)   # what the MPC shows right now
        self.lcd.wheel_turned.connect(lambda d: act(("DATA", d)))
        self.lcd.setToolTip("The MPC's LCD, live. Scroll on it = DATA wheel.")
        self.link.display.connect(self.lcd.set_display)
        grid.addWidget(self.lcd, 1, 1)

        # under the LCD: the menu keys, then CANCEL / DO IT
        row = QHBoxLayout()
        row.setSpacing(8)
        for name, label, st in (("SEQUENCE", "MAIN", "M"), ("TRACK", "TRACK", "T"), ("PARAMS", "PARAMS", "P")):
            row.addWidget(self._key(name, label, st, "grey"))
        row.addSpacing(18)
        row.addWidget(self._key("FULL_LEVEL", "CANCEL", "Esc", "cream"))
        row.addWidget(self._key("LEVELS_12", "DO IT", "Enter", "lit"))
        grid.addLayout(row, 2, 1)
        tr = QHBoxLayout()                               # transport, as on the MPC's bottom row
        tr.setSpacing(8)
        tr.addWidget(fn_label("TRANSPORT"))
        for name, label, st, kind in (("PLAY_START", "|◀ START", "Home", "cream"), ("STOP", "■ STOP", "Space", "cream"),
                                      ("PLAY", "▶ PLAY", "Space", "cream"), ("REC_PLAY", "● REC + PLAY", "", "red")):
            tr.addWidget(self._key(name, label, st, kind))
        grid.addLayout(tr, 3, 1)

        # right of the LCD: the cursor cross and the DATA wheel with − / +
        side = QGridLayout()
        side.setSpacing(6)
        side.addWidget(fn_label("CURSOR"), 0, 0, 1, 3, Qt.AlignHCenter)
        for name, label, st, r, c in (("CURSOR_UP", "▲", "↑", 1, 1), ("CURSOR_LEFT", "◀", "◀", 2, 0),
                                      ("CURSOR_RIGHT", "▶", "▶", 2, 2), ("CURSOR_DOWN", "▼", "↓", 3, 1)):
            # (← and → lose their heads in the narrow panel font on Windows, so those stickers show triangles)
            b = self._key(name, label, st, "cream")
            b.setFixedWidth(54)
            side.addWidget(b, r, c)
        self.wheel = DataWheel(lambda d: act(("DATA", d)))
        side.addWidget(self.wheel, 4, 0, 1, 3, Qt.AlignHCenter)
        for d, label, st, c in ((-1, "−", "PgDn", 0), (+1, "+", "PgUp", 2)):
            b = self._key(("DATA", d), label, st, "cream")
            b.setFixedWidth(64)
            b.setAutoRepeat(True)                        # held = keeps turning, like TopRemote's − / +
            side.addWidget(b, 5, c)
        grid.addLayout(side, 1, 2, 3, 1, Qt.AlignTop)

        # the trail: the last keys sent to the MPC (from any page), so you see the path you dived
        self.trail_keys = []
        self.trail = QLabel()
        self.trail.setObjectName("trail")
        self.trail.setToolTip("The last keys the app sent to the MPC, newest on the right")
        self.link.sent.connect(self._sent)
        self._sent(None)
        grid.addWidget(fn_label("DIVE TRAIL"), 4, 0, Qt.AlignRight | Qt.AlignVCenter)
        grid.addWidget(self.trail, 4, 1, 1, 2)

        # the dive log: small copies of the last screens the LCD stayed on (newest first)
        self.log_lcds, self.log_texts = [], []
        logs = QGridLayout()
        logs.setSpacing(10)
        for i in range(self.LOG):
            m = LcdWidget()
            m.setMinimumSize(140, 50)
            m.setMaximumSize(242, 50)                    # (it draws itself 4.4 : 1 inside, whatever the width)
            m.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            m.hide()
            logs.addWidget(m, i // 4, i % 4)
            self.log_lcds.append(m)
        grid.addWidget(fn_label("SCREENS\nYOU PASSED"), 5, 0, Qt.AlignRight | Qt.AlignTop)
        grid.addLayout(logs, 5, 1, 1, 2)
        self._settle = QTimer(self)                      # a screen counts once it stayed for 0.7 s
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._log_screen)
        self.link.display.connect(lambda *_: self._settle.start(700))

    def _key(self, name, label, sticker, kind, num=""):
        b = KeyCap(label, sticker, kind, num)
        b.clicked.connect(lambda _=False, n=name: self.act(n))
        tip = {"SEQUENCE": "MAIN (the SEQUENCE key): back to the main screen"}.get(name, label)
        b.setToolTip(tip + (f"  ·  key: {sticker}" if sticker else ""))
        self.buttons[name] = b
        return b

    def _sent(self, label):
        if label:
            self.trail_keys = (self.trail_keys + [label])[-self.TRAIL:]
        self.trail.setText("  ›  ".join(self.trail_keys) if self.trail_keys else "(keys you press show up here)")

    def _log_screen(self):
        st = self.lcd.state
        text = st.text()
        if text.strip() == "" or (self.log_texts and self.log_texts[0] == text):
            return
        if text in self.log_texts:                       # been there: move it to the front
            i = self.log_texts.index(text)
            del self.log_texts[i]
        self.log_texts.insert(0, text)
        self.log_texts = self.log_texts[:self.LOG]
        self._log_codes = getattr(self, "_log_codes", {})
        self._log_codes[text] = list(st.codes)
        for i, m in enumerate(self.log_lcds):
            if i < len(self.log_texts):
                m.set_display(self._log_codes[self.log_texts[i]], -1)   # -1 = no blinking cursor
                m.setToolTip(self.log_texts[i][:16].rstrip() + "\n" + self.log_texts[i][16:].rstrip())
            m.setVisible(i < len(self.log_texts))


# ------------------------------------------------------------------ PROGRAMS: what SEQ + TRACK already read
_PARSED = {}                       # cache key -> (events bytes, parsed notes): parse a cached sequence only once


def program_rows(sp):
    """Every track of every sequence the app has read, with its program. Read-only: SEQ + TRACK's current sequence
    (sp.live.seq, freshest), its cache of the other sequences (the Prefetcher fills it) and the sequence list.

    -> (rows, notes): rows = [dict(seq, sname, track, tname, program, notes, muted, current)], one per track, or one
       with track=None for a sequence that is empty / not read yet; notes = {program: set of MIDI notes played}."""
    rows, notes_of = [], defaultdict(set)
    cur = sp.live.seq
    cur_num = cur["head_raw"][S.NUM_OFF] if cur and cur.get("head_raw") else None
    entries = {n: e for n, e in sp.seqs.lst.entries.items()}
    if cur and cur_num not in entries:                   # (list not walked yet: at least the MPC's sequence)
        entries[cur_num] = {"name": cur["name"], "events": len(cur["notes"])}
    cache = sp.live.reader.cache
    for num in sorted(n for n in entries if n is not None):
        e = entries[num]
        if cur and num == cur_num:
            tracks, notes = cur["tracks"], cur["notes"]
        else:
            key = S.SeqCache.key(num, e["name"])
            c = cache.get(key)
            if not c:
                state = "empty" if not e.get("events") else "not read yet"
                rows.append(dict(seq=num, sname=e["name"], track=None, state=state, current=False))
                continue
            if key not in _PARSED or _PARSED[key][0] is not c["events"]:
                _PARSED[key] = (c["events"], S.parse_events(c["events"])[0])
            tracks = {t: S.parse_track(b) for t, b in c["tracks"].items()}
            notes = _PARSED[key][1]
        count = Counter(n["track"] for n in notes)
        for t in sorted(set(tracks) | set(count)):
            tr = tracks.get(t) or {}
            prog = (tr.get("program") or "").strip() or "?"
            rows.append(dict(seq=num, sname=e["name"], track=t, tname=(tr.get("name") or "").strip(),
                             program=prog, notes=count.get(t, 0), muted=bool(tr.get("muted")),
                             current=num == cur_num))
        for n in notes:
            tr = tracks.get(n["track"])
            if tr:
                notes_of[(tr.get("program") or "").strip()].add(n["note"])
    return rows, notes_of


def where(r):
    return f"S{r['seq']:02d} T{r['track']:02d}"


class PadMap(QWidget):
    """The 48 pads (banks A-D x 12) of one program: lit = some track plays it, dark = no track plays it."""

    def __init__(self):
        super().__init__()
        self.played, self.known = set(), False
        self.setMinimumHeight(4 * 26 + 6)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def show_pads(self, played, known):
        self.played, self.known = set(played), known
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cw, ch = (self.width() - 2) / 12, (self.height() - 2) / 4
        p.setFont(ui_font(10, True))
        for i in range(48):
            r = QRectF(1 + (i % 12) * cw, 1 + (i // 12) * ch, cw, ch).adjusted(2, 2, -2, -2)
            lit = self.known and i in self.played
            if lit:
                g = QLinearGradient(r.topLeft(), r.bottomLeft())
                g.setColorAt(0, QColor(LIT_TOP))
                g.setColorAt(1, QColor(LIT_BOT))
                p.setBrush(QBrush(g))
                p.setPen(Qt.NoPen)
            else:
                p.setBrush(QColor("#1a1c21"))
                p.setPen(QPen(QColor(C["line"]), 1))
            p.drawRoundedRect(r, 3, 3)
            p.setPen(QColor(INK) if lit else QColor(C["text_dim"] if self.known else "#4a4d55"))
            p.drawText(r, Qt.AlignCenter, f"{'ABCD'[i // 12]}{i % 12 + 1:02d}")


class ProgramsPanel(QWidget):
    """Right side of DIVE: sequence x track -> program, grouped by sequence or by program. Click a track = show its
    program (lit everywhere it is used, its pads below); double-click = open that track in SEQ + TRACK."""

    def __init__(self, win, go):
        super().__init__()
        self.win, self.sp, self.go = win, win.seqpage, go
        self.by_prog, self.sel_prog, self.sig = False, None, None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        h = QLabel("PROGRAMS")
        h.setObjectName("litHead")
        head.addWidget(h, 1)
        self.view_btns = []
        for i, text in enumerate(("BY SEQUENCE", "BY PROGRAM")):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, k=i: self._view(k == 1))
            head.addWidget(b)
            self.view_btns.append(b)
        lay.addLayout(head)
        self.tree = QTreeWidget()
        self.tree.setObjectName("progTree")
        self.tree.setFocusPolicy(Qt.NoFocus)             # arrows stay the MPC's cursor keys
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(10)
        self.tree.itemClicked.connect(self._clicked)
        self.tree.itemDoubleClicked.connect(self._double)
        lay.addWidget(self.tree, 1)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setStyleSheet(f"color: {C['text_dim']};")
        lay.addWidget(self.info)
        self.pads_head = fn_label("PADS")
        lay.addWidget(self.pads_head)
        self.pads = PadMap()
        lay.addWidget(self.pads)
        self.hint = QLabel("▶ = the MPC's track · click = show where its program is used and its pads · "
                           "double-click = open in SEQ + TRACK")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(f"color: {C['text_dim']}; font-size: 11px;")
        lay.addWidget(self.hint)

        # refresh when SEQ + TRACK learned something (batched: many signals come in bursts)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.refresh)
        sp, L = self.sp, win.link
        for sig in (sp.live.changed, sp.live.header_changed, sp.live.mutes_changed, sp.seqs.lst.ready,
                    sp.prefetch.progress, sp.maps.ready):
            sig.connect(self.later)
        self._where = None
        L.state_changed.connect(self._moved)

    def later(self, *_):
        if not self._timer.isActive():
            self._timer.start(250)

    def _moved(self):
        """The LEDs / transport are read 4x a second: only a new MPC sequence or track is worth a refresh."""
        w = (self.win.link.mpc_seq, self.win.link.mpc_track)
        if w != self._where:
            self._where = w
            self.later()

    def _view(self, by_prog):
        self.by_prog = by_prog
        for i, b in enumerate(self.view_btns):
            b.setChecked(i == int(by_prog))
        self.sig = None
        self.refresh()

    def refresh(self):
        if not self.isVisible():
            return
        rows, self.notes_of = program_rows(self.sp)
        L = self.win.link
        sig = (repr(rows), L.mpc_track, self.sel_prog, self.by_prog)
        if sig != self.sig:                              # only rebuild when something changed (no flicker)
            self.sig = sig
            self._fill(rows, L.mpc_track)
        self._show_pads()

    def _fill(self, rows, mpc_track):
        t = self.tree
        scroll = t.verticalScrollBar().value()
        t.clear()
        tracks = [r for r in rows if r["track"] is not None]
        used = defaultdict(list)                         # program -> rows that use it
        for r in tracks:
            used[r["program"]].append(r)
        if self.by_prog:
            t.setHeaderLabels(["PROGRAM · WHERE", "TRACK NAME", "NOTES", "SEQUENCE"])
            groups = [(f"{p}   ·   {len(rs)} track{'s' * (len(rs) != 1)} in "
                       f"{len({r['seq'] for r in rs})} sequence{'s' * (len({r['seq'] for r in rs}) != 1)}", p, rs)
                      for p, rs in sorted(used.items(), key=lambda kv: kv[0].lower())]
        else:
            t.setHeaderLabels(["SEQ · TRACK", "PROGRAM", "NOTES", "ALSO ON"])
            groups, seqs = [], {}
            for r in rows:
                seqs.setdefault(r["seq"], []).append(r)
            for num, rs in seqs.items():
                state = rs[0].get("state") if rs[0]["track"] is None else None
                head = f"{num:02d}  {rs[0]['sname']}" + ("   ·   on the MPC" if rs[0]["current"] else "") + \
                       (f"   ·   {state}" if state else "")
                groups.append((head, None, [r for r in rs if r["track"] is not None]))
        lit_brush = QBrush(QColor(LIT_BOT))
        for head, prog, rs in groups:
            g = QTreeWidgetItem([head])
            t.addTopLevelItem(g)
            g.setFirstColumnSpanned(True)                # (only works once the item is in the tree)
            g.setFlags(Qt.ItemIsEnabled)
            cur_seq = any(r["current"] for r in rs)
            f = ui_font(12, True)
            g.setFont(0, f)
            g.setForeground(0, QColor(LIT_TOP if (cur_seq and not self.by_prog) or prog == self.sel_prog
                                      else C["label_fn"]))
            for c in range(4):                           # (all columns: a spanned row paints them all)
                g.setBackground(c, QColor("#1a2430" if (cur_seq and not self.by_prog) else C["chrome_hi"]))
            for r in rs:
                name = r["tname"] if r["tname"] and r["tname"].replace(" ", "").lower() != f"track{r['track']:02d}" \
                    else ""
                if self.by_prog:
                    cols = [where(r), name, str(r["notes"]), r["sname"]]
                else:
                    others = [where(o) for o in used[r["program"]] if o is not r]
                    cols = [f"T{r['track']:02d}" + (f"  {name}" if name else ""), r["program"], str(r["notes"]),
                            ", ".join(others) or "—"]
                    if others:
                        cols[3] = (cols[3] if len(cols[3]) < 40 else cols[3][:38] + "…")
                open_track = r["current"] and r["track"] == mpc_track
                if open_track:
                    cols[0] = "▶ " + cols[0]
                it = QTreeWidgetItem(cols)
                it.setData(0, Qt.UserRole, (r["seq"], r["track"], r["program"], r["sname"]))
                it.setToolTip(0, f"Sequence {r['seq']:02d} {r['sname']} · track {r['track']:02d}"
                                 + (f" ({name})" if name else "") + f" · program {r['program']}"
                                 + (" · muted" if r["muted"] else "") + "\nDouble-click = open in SEQ + TRACK")
                if not self.by_prog and len(used[r["program"]]) > 1:
                    it.setToolTip(3, "Also on: " + ", ".join(f"{where(o)} ({o['sname']})"
                                                             for o in used[r["program"]] if o is not r))
                it.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
                for c in range(4):
                    if open_track:                       # the MPC's own track: lit like the LCD
                        it.setBackground(c, lit_brush)
                        it.setForeground(c, QColor(INK))
                    elif r["program"] == self.sel_prog:  # same program as the one you picked: "unlit LCD" blue
                        it.setBackground(c, QColor(TINT))
                        it.setForeground(c, QColor(LIT_TOP))
                    elif r["muted"]:
                        it.setForeground(c, QColor(C["text_dim"]))
                if open_track:
                    it.setFont(0, ui_font(13, True))
                g.addChild(it)
            g.setExpanded(True)
        hd = t.header()
        hd.setStretchLastSection(True)
        for c in range(3):
            hd.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        t.verticalScrollBar().setValue(scroll)
        progs = len(used)
        todo = sum(1 for r in rows if r["track"] is None and r.get("state") == "not read yet")
        self.info.setText(f"{len(tracks)} tracks · {progs} program{'s' * (progs != 1)} in "
                          f"{len({r['seq'] for r in rows})} sequences"
                          + (f" · {todo} not read yet (SEQ + TRACK reads them in the background)" if todo else ""))

    def _clicked(self, it, _col):
        d = it.data(0, Qt.UserRole)
        if d:
            self.sel_prog = d[2]
            self.refresh()

    def _double(self, it, _col):
        d = it.data(0, Qt.UserRole)
        if d:
            self.go(d[0], d[1], d[3])

    def _show_pads(self):
        """The picked program's pads: lit = some track (of any sequence read) plays that pad's note."""
        prog = self.sel_prog
        if not prog or prog in ("OFF", "?"):
            self.pads_head.setText("PADS  ·  click a track to see its program's pads")
            self.pads.show_pads((), False)
            return
        m = self.sp.maps.note_map(prog)
        if m is None:
            self.sp.maps.load({prog})                    # a read (PEEK) of its pad -> note table: ready -> refresh
            self.pads_head.setText(f"PADS OF {prog}  ·  reading its pad notes from the MPC…")
            self.pads.show_pads((), False)
            return
        notes = self.notes_of.get(prog, set())
        played = {i for i, n in enumerate(m) if n in notes}
        free = 48 - len(played)
        self.pads_head.setText(f"PADS OF {prog}  ·  {free} of 48 pads no track plays (dark)")
        self.pads.show_pads(played, True)


# ------------------------------------------------------------------ the DIVE page
class DivePage(QWidget):
    """The face (left) + PROGRAMS (right). Its keys are shortcuts of THIS page (Qt.WidgetWithChildrenShortcut):
    they only work while the page (or something on it) has the keyboard, so other pages keep their own keys."""

    def __init__(self, win):
        super().__init__()
        self.win, self.link, self.sp = win, win.link, win.seqpage
        self.done = []                                   # what the keys did (the test reads it)
        self._pending = None                             # (sequence name, track, until): pick it once it's there
        self.setFocusPolicy(Qt.StrongFocus)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 10)
        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 8, 0)
        self.face = DiveFace(win, self.act)
        ll.addWidget(self.face, 1)
        self.progs = ProgramsPanel(win, self.go)
        self.progs.setMinimumWidth(420)
        split.addWidget(left)
        split.addWidget(self.progs)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([1260, 620])
        lay.addWidget(split)
        self.sp.live.changed.connect(self._arrived)

        keys = [("Left", "CURSOR_LEFT"), ("Right", "CURSOR_RIGHT"), ("Up", "CURSOR_UP"), ("Down", "CURSOR_DOWN"),
                ("PgUp", ("DATA", 1)), ("PgDown", ("DATA", -1)), ("+", ("DATA", 1)), ("=", ("DATA", 1)),
                ("-", ("DATA", -1)), ("Shift+PgUp", ("DATA", 10)), ("Shift+PgDown", ("DATA", -10)),
                ("Return", "LEVELS_12"), ("Enter", "LEVELS_12"), ("Esc", "FULL_LEVEL"),
                ("M", "SEQUENCE"), ("T", "TRACK"), ("P", "PARAMS"), ("Home", "PLAY_START"), ("Space", "SPACE")]
        keys += [(mode_key(k), f"mode{k}") for k in range(12)]
        self.shortcuts = []
        pad = {"+": Qt.Key_Plus, "-": Qt.Key_Minus, "Enter": Qt.Key_Enter}   # the number pad's keys are other keys
        for seq, what in keys:
            for ks in [QKeySequence(seq)] + ([QKeySequence(Qt.KeypadModifier | pad[seq])] if seq in pad else []):
                sc = QShortcut(ks, self, context=Qt.WidgetWithChildrenShortcut)
                sc.activated.connect(lambda w=what: self.act(w))
                sc.setAutoRepeat(isinstance(what, tuple) or what.startswith("CURSOR"))   # held = repeats
                self.shortcuts.append(sc)

    def act(self, what):
        """One MPC key, from a click or the keyboard. Always the app's own Link methods (like TopRemote)."""
        L = self.link
        self.done.append(what)
        if isinstance(what, tuple):                      # ("DATA", steps)
            L.wheel(what[1])
            L.sent.emit(f"DATA {what[1]:+d}")
            if abs(what[1]) == 1:
                self.face.wheel.angle += 18 * what[1]
                self.face.wheel.update()
        elif what.startswith("mode"):
            k = int(what[4:])
            L.select_mode(k)
            L.sent.emit(f"MODE + PAD {k + 1} ({MODES[k]})")
        elif what == "SPACE":                            # Space = PLAY, or STOP while it plays
            L.tap("STOP" if L.playing else "PLAY")
        else:
            L.tap(what)

    def go(self, seq, track, sname):
        """Double-click in PROGRAMS: that track in SEQ + TRACK, the way a click in its own lists does it."""
        sp = self.sp
        cur = sp.live.seq
        if cur and cur.get("head_raw") and cur["head_raw"][S.NUM_OFF] == seq:
            self._pick(track)
            self.win.set_mode(1)
            return
        self._pending = (sname, track, time.time() + 15)
        sp._seq_picked(seq)                              # = a click in the SEQS list (checked, busy-safe)
        self.win.set_mode(1)

    def _pick(self, track):
        lst = self.sp.tracks
        for i in range(lst.count()):
            it = lst.item(i)
            if it.data(Qt.UserRole) == track:
                lst.setCurrentItem(it)                   # = a click on the row (select on the MPC if ticked)
                lst.scrollToItem(it)
                return
        self.sp._focus(track)                            # not listed (hidden?): at least highlight it

    def _arrived(self):
        p = self._pending
        seq = self.sp.live.seq
        if not p or not seq:
            return
        if time.time() > p[2]:
            self._pending = None
        elif seq["name"] == p[0]:
            self._pending = None
            QTimer.singleShot(300, lambda t=p[1]: self._pick(t))   # after SEQ + TRACK rebuilt its list

    # SEQ + TRACK only watches the MPC while it is shown: DIVE needs its reads too (for PROGRAMS)
    def showEvent(self, e):
        self.sp.live.active = True
        self.sp.seqs.refresh()
        self.progs.sig = None
        self.progs.later()
        super().showEvent(e)

    def hideEvent(self, e):
        for b in self.face.buttons.values():             # a held - / + (auto-repeat) would keep turning DATA while
            if b.isDown():                               # hidden (Ctrl+1 with the mouse still down): let it go
                b.setDown(False)
        if not self.sp.isVisible():
            self.sp.live.active = False
        super().hideEvent(e)


def build(win):
    page = DivePage(win)
    win.dive = page
    i = skins.add_page(win, "DIVE", page, focus=page, remote=False,
                       message="DIVE · the MPC's LCD, big · arrows = cursor · PgUp / PgDn = DATA · Enter = DO IT · "
                               "Esc = CANCEL · F1–F12 = modes · M / T / P = MAIN / TRACK / PARAMS · Space = play / stop")
    # the current mode lights up like the LCD. On the switch itself: the top bar's own stylesheet (background for
    # everything in it) would beat a rule in the app stylesheet
    win.switch.setStyleSheet(f"QPushButton:checked {{ background: {LIT_GRAD}; color: {INK}; border-color: {LIT_TOP}; }}")
    win.set_mode(i)                                      # the menu diver starts here
