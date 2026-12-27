"""
skins - extra looks (and workflows) for duncehatOS, next to the Original.

The Original is not a skin: it is the app exactly as it always was, and it stays the default. A skin is a module
in this folder with:

    ID, TITLE, BLURB    its name in Settings > Skin (BLURB = the tooltip)
    PALETTE             dict of theme.C colours to change. They go in BEFORE any widget is built, because most
                        widgets read C when they are made (inline stylesheets) or when they paint
    STYLESHEET          extra Qt stylesheet rules, added after the normal ones (a later rule wins a tie)
    build(win)          optional: called once with the finished MainWindow, to add pages or move things around

The choice is kept in Documents/duncehatOS/skin.json and used at the next start (colours are read when widgets are
built, so switching needs a restart: Settings > Skin > Restart now). `--skin NAME` tries a skin for one run without
saving it; `--skin original` forces the Original.

Tests never call main(), so they always get the Original. A skin's own test uses test_window() below, which does
the same steps as main().
"""
import importlib
import json
import os
import re
import sys
import traceback

from PySide6.QtCore import QStandardPaths, QProcess
from PySide6.QtGui import QAction, QActionGroup, QKeySequence, QShortcut
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu, QPushButton, QWidget

import theme

ORDER = ("nightglass", "padjam", "desk", "lcdlit", "stage")   # menu order
ORIGINAL = "original"


# --- the saved choice --------------------------------------------------------------------------------------------
def _path():
    d = os.path.join(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation), "duncehatOS")
    return d, os.path.join(d, "skin.json")


def saved():
    """The skin picked in Settings > Skin ("original" when nothing was ever picked, or the file is broken)."""
    try:
        with open(_path()[1], encoding="utf-8") as f:
            sid = json.load(f).get("skin", ORIGINAL)
    except (OSError, ValueError, AttributeError):
        return ORIGINAL
    return sid if sid in ORDER else ORIGINAL


def save(sid):
    d, p = _path()
    try:
        os.makedirs(d, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"skin": sid}, f)
    except OSError:
        pass                                     # only a look: not worth an error


# --- loading -----------------------------------------------------------------------------------------------------
def get(sid):
    """The skin module, or None for the Original (or a skin that fails to load: then we fall back, loudly)."""
    if not sid or sid == ORIGINAL or sid not in ORDER:
        return None
    try:
        return importlib.import_module(f"skins.{sid}")
    except Exception:                            # a broken skin must never stop the app from starting
        traceback.print_exc()
        print(f"[skins] skin {sid!r} did not load: starting with the Original look")
        return None


def available():
    """[(id, title, blurb)] of the skins that load, in menu order."""
    out = []
    for sid in ORDER:
        m = get(sid)
        if m:
            out.append((sid, getattr(m, "TITLE", sid), getattr(m, "BLURB", "")))
    return out


def pick(argv):
    """Which skin this run uses: --skin NAME (this run only) or the saved choice. None = the Original."""
    if "--skin" in argv:
        i = argv.index("--skin")
        if i + 1 < len(argv):
            return get(argv[i + 1].lower())
    return get(saved())


# --- applying ----------------------------------------------------------------------------------------------------
def apply(app, skin, base_stylesheet):
    """Colours + app stylesheet. Must run before the MainWindow is built. Original: just the normal stylesheet."""
    if skin is None:
        app.setStyleSheet(base_stylesheet)
        return
    theme.C.update(getattr(skin, "PALETTE", {}))         # the same dict every module imported: changed in place
    app.setStyleSheet(theme.make_stylesheet() + getattr(skin, "STYLESHEET", ""))


def build(skin, win):
    """The skin's own pages / layout, once the window is built. A crash here keeps the normal window working."""
    win.skin_id = skin.ID if skin else ORIGINAL
    fn = getattr(skin, "build", None)
    if fn is None:
        return
    try:
        fn(win)
    except Exception:
        traceback.print_exc()
        win.say(f"Skin {getattr(skin, 'TITLE', skin.ID)}: its pages could not be set up (see the console). "
                f"Settings > Skin > Original brings the normal look back.")


def test_window(sid, demo=True, **kwargs):
    """What main() does, for a skin's test file: colours, the window, the skin's pages. Needs a QApplication."""
    import duncehat                              # here, not at the top: duncehat imports this module
    skin = get(sid)
    assert skin is not None, f"skin {sid!r} did not load"
    apply(QApplication.instance(), skin, theme.STYLESHEET)
    win = duncehat.MainWindow(demo=demo, **kwargs)
    build(skin, win)
    return win


# --- helpers for skins -------------------------------------------------------------------------------------------
def _restyle_switch(switch):
    """The mode switch's buttons, rounded only on the outer ends (the same style ModeSwitch gives them)."""
    last = len(switch.btns) - 1
    for i, b in enumerate(switch.btns):
        corner = ("border-top-left-radius: 5px; border-bottom-left-radius: 5px;" if i == 0 else
                  "border-top-right-radius: 5px; border-bottom-right-radius: 5px;" if i == last else "")
        b.setStyleSheet(f"QPushButton {{ border-radius: 0; font-weight: bold; letter-spacing: 1px;"
                        f" padding: 5px 14px; {corner} }}")


def add_page(win, title, page, focus=None, message="", remote=False):
    """Add a page to the window: a new button on the mode switch (top left) + Ctrl+<n>. Returns its index.

    focus   = widget that gets the keyboard when the page opens (default: the page)
    message = text for the bottom bar when the page opens
    remote  = show the strip with the LCD + MPC keys above it (like SEQ + TRACK) or not
    """
    i = win.stack.addWidget(page)
    if len(win.switch.btns) != i:
        raise RuntimeError(f"mode switch has {len(win.switch.btns)} buttons but the new page is number {i}")
    b = QPushButton(title)
    b.setCheckable(True)
    b.setMinimumWidth(90)
    b.clicked.connect(lambda _=False: win.set_mode(i))
    win.switch.layout().addWidget(b)
    win.switch.btns.append(b)
    _restyle_switch(win.switch)
    win.extra_pages[i] = {"focus": focus or page, "message": message, "remote": remote}
    n = i + 1
    if n <= 9:                                   # Ctrl+6, Ctrl+7 ... like Ctrl+1..5 for the normal tabs
        QShortcut(QKeySequence(f"Ctrl+{n}"), win, activated=lambda: win.set_mode(i))
        QShortcut(QKeySequence(Qt.ControlModifier | Qt.KeypadModifier | getattr(Qt, f"Key_{n}")), win,
                  activated=lambda: win.set_mode(i))
    return i


def recolor(root, mapping):
    """Swap hard-coded colours (e.g. "#3a3320") in the widgets' own stylesheets under root. Only catches what is
    set now: a widget that sets its stylesheet again later (on a refresh) brings the old colour back."""
    low = {k.lower(): v for k, v in mapping.items()}
    if not low:
        return 0
    pat = re.compile("|".join(re.escape(k) for k in sorted(low, key=len, reverse=True)), re.I)
    n = 0
    for w in [root] + root.findChildren(QWidget):
        ss = w.styleSheet()
        if ss and pat.search(ss):
            w.setStyleSheet(pat.sub(lambda m: low[m.group(0).lower()], ss))
            n += 1
    return n


# --- Settings > Skin ---------------------------------------------------------------------------------------------
# a tiny helper process: waits until this copy has let go of the MIDI ports (Windows lets only one program open
# a port), then starts the app again
_RELAUNCH = "import sys, time, subprocess; time.sleep(2.5); subprocess.Popen(sys.argv[1:])"


def restart(win):
    """Close this copy and start a fresh one (without a --skin override, so the saved choice is used)."""
    args = list(sys.argv)
    if "--skin" in args:
        i = args.index("--skin")
        del args[i:i + 2]
    if args and os.path.isfile(args[0]):
        args[0] = os.path.abspath(args[0])        # the script, so the new copy finds it from any folder
    QProcess.startDetached(sys.executable, ["-c", _RELAUNCH, sys.executable] + args, os.getcwd())
    win.close()


def skin_menu(win, parent):
    m = QMenu("Skin", parent)
    m.setToolTipsVisible(True)

    def fill():                                  # rebuilt each time it opens: shows the current choice
        m.clear()
        grp = QActionGroup(m)
        cur, running = saved(), getattr(win, "skin_id", ORIGINAL)
        for sid, title, blurb in [(ORIGINAL, "Original (default)", "The duncehatOS look as it always was.")] \
                + available():
            a = QAction(title + ("  ·  running now" if sid == running and sid != cur else ""), m, checkable=True)
            a.setChecked(sid == cur)
            a.setToolTip(blurb)
            a.triggered.connect(lambda _=False, s=sid, t=title: choose(s, t))
            grp.addAction(a)
            m.addAction(a)
        m.addSeparator()
        r = m.addAction("Restart now to switch")
        r.setEnabled(cur != running and "--debug-port" not in sys.argv)
        r.triggered.connect(lambda: restart(win))

    def choose(sid, title):
        save(sid)
        running = getattr(win, "skin_id", ORIGINAL)
        win.say(f"Skin: {title} " + ("(running now)" if sid == running else
                                    "from the next start · Settings > Skin > Restart now switches at once"))

    m.aboutToShow.connect(fill)
    return m
