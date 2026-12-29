"""
settings.py - every setting of the app in ONE place (the Options window, Ctrl+, : options.py).

How it works (three parts):
    REGISTRY  every setting is declared once below with add(): its key, default, the section it sits in,
              a label + a one-line help text, and where else it can be switched (a page's own checkbox).
              The Options window builds its rows from this list, so a new setting = one add() line.
    store     one Store object holds the values. get(key) / set(key, value); every change is written to
              Documents/duncehatOS/settings.json at once (no OK / Apply) and announced with the Qt signal
              store.changed(key, value).
    bind()    ties a widget (checkbox, checkable button, combo box, spin box) to a key: the widget starts
              at the saved value, a click saves it, and a change made somewhere else (the Options window)
              moves the widget too. watch() does the same for things that aren't widgets (link.pad_route).

The store starts in MEMORY only (defaults, nothing written): tests build windows and pages without touching
your settings. Only the real app (duncehat.main) calls use_file() to load and save settings.json.

LIVE EDIT is deliberately NOT a setting: it is always off when the app starts (the master button in the
top bar switches it; --live-writes on the command line still starts with it on).
"""
import json
import os

from PySide6.QtCore import QObject, QStandardPaths, Signal
from PySide6.QtWidgets import QAbstractButton, QAbstractSpinBox, QComboBox

SECTIONS = ["MPC link", "SEQ + TRACK", "History", "Samples", "Look", "MPC unit", "Debug"]


class Setting:
    """One entry of the registry (plain data; the value itself lives in the store)."""

    def __init__(self, key, default, section, label, help, choices=None, where=None, restart=False,
                 lo=None, hi=None):
        self.key, self.default, self.section = key, default, section
        self.label, self.help, self.where, self.restart = label, help, where, restart
        self.choices = choices            # [(value, text), ...] for a pick-one setting, else None
        self.lo, self.hi = lo, hi         # number range (spin box settings)

    def clean(self, v):
        """A value read from the file, made safe: wrong type / unknown choice / out of range = the default.
        (settings.json is a text file: it may have been edited by hand, or be from an older version.)"""
        d = self.default
        if self.choices is not None:
            return v if any(v == c for c, _t in self.choices) else d
        if isinstance(d, bool):
            return v if isinstance(v, bool) else d
        if isinstance(d, (int, float)):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return d
            v = type(d)(v)
            if self.lo is not None and v < self.lo or self.hi is not None and v > self.hi:
                return d
            return v
        return v if isinstance(v, type(d)) else d


REGISTRY = {}                             # key -> Setting, in the order of the add() calls (= the window's order)


def add(key, default, section, label, help, **kw):
    assert section in SECTIONS, section
    REGISTRY[key] = Setting(key, default, section, label, help, **kw)


# --- the registry --------------------------------------------------------------------------------------------------
# MPC link: how the app talks to the MPC
add("link.pad_route", "event+note", "MPC link", "Pads send",
    "What a pad click in the app sends to the MPC.",
    choices=[("event+note", "Pad event + MIDI note (default)"),
             ("event", "Pad event only (like the panel; menus, MODE + PAD)"),
             ("note", "MIDI note only (sound / recording, no menus)")],
    where="Settings menu")
add("link.channel", 0, "MPC link", "MIDI channel for notes",
    "The channel the app's MIDI notes go out on.",
    choices=[(c, f"Channel {c + 1}") for c in range(16)], where="Settings menu")
add("seq.follow", True, "MPC link", "Follow the MPC",
    "Keep watching the MPC: another sequence, new notes, mutes, the playhead.", where="SEQ + TRACK")
add("seq.click_selects", True, "MPC link", "Click a track = select it on the MPC",
    "The app presses [TRACK] and turns the DATA wheel (never while the MPC records).", where="SEQ + TRACK")
add("seq.audition", True, "MPC link", "Audition notes",
    "Clicking a note (or Tab to it) plays its pad on the MPC.", where="SEQ + TRACK")

# SEQ + TRACK: what the page shows
add("seq.fold", True, "SEQ + TRACK", "Fold the grid",
    "Only pads with notes get a row.", where="SEQ + TRACK (Fold)")
add("all48_tracks", False, "SEQ + TRACK", "List all 48 tracks",           # key from before settings.py: kept
    "Off = only the tracks in use (empty ones are left out).", where="SEQ + TRACK (48)")
add("seq.hide_muted", False, "SEQ + TRACK", "Hide muted tracks",
    "Hides them here and their notes in the grid; the MPC doesn't change.", where="SEQ + TRACK")
add("seq.show_pads", True, "SEQ + TRACK", "Show the PADS panel",
    "The sound settings of the current program, next to the grid.", where="SEQ + TRACK (PADS)")
add("seq.show_seqs", True, "SEQ + TRACK", "Show the sequence list",
    "The list of all sequences on the MPC.", where="SEQ + TRACK (SEQS)")
add("seqlist.unused", False, "SEQ + TRACK", "Sequence list: show unused numbers",
    "Also the empty numbers after the last sequence (up to 99).", where="sequence list")

# History
add("history.mpc_actions", True, "History", "Show MPC actions",
    "Button presses and pad hits sent to the MPC, next to the edits.", where="HISTORY")

# Samples: the sample editor's chop settings + the views
add("sample.snap_hits", True, "Samples", "Snap to hits",
    "Beat grid: each cut moves onto the real hit.", where="SAMPLE + PROG")
add("sample.snap_zero", True, "Samples", "Snap to zero crossings",
    "Cuts land where the wave crosses zero: no clicks.", where="SAMPLE + PROG")
add("sample.fade_ms", 3.0, "Samples", "Fade-out (ms)",
    "At the end of each slice, so there's no click where the next hit starts.", where="SAMPLE + PROG",
    lo=0.0, hi=50.0)
add("sample.normalize", False, "Samples", "Normalize each slice",
    "Each slice as loud as it can go.", where="SAMPLE + PROG")
add("sample.play_mode", 0, "Samples", "Play mode of new programs",
    "How the pads of a bounced program play.", choices=[(0, "One shot"), (1, "Note on")], where="SAMPLE + PROG")
add("sample.load_after", True, "Samples", "Load after a bounce",
    "BOUNCE TO MPC also loads the program into the MPC's memory.", where="SAMPLE + PROG")
add("sample.stereo", False, "Samples", "Stereo view",
    "Left and right channel in their own lanes (stereo samples only).", where="SAMPLE + PROG (both views)")
add("programs.whole_break", True, "Samples", "Show the whole break",
    "A pad cut from a break shows the break with its slice lit up.", where="SAMPLE + PROG (programs)")

# Look: the skin row is built by options.py itself (it lives in skin.json, picked from the next start)

# Debug
add("debug.seq", False, "Debug", "Print the MPC reads (--seq-debug)",
    "What the watch sees: pointers, header changes, sample walks. In the console window.")
add("debug.led", False, "Debug", "Print the MPC's LEDs (--led-debug)",
    "Which LEDs are lit, to map them to the panel. In the console window.", restart=True)


# --- the store -----------------------------------------------------------------------------------------------------
def documents_path():
    d = os.path.join(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation), "duncehatOS")
    return os.path.join(d, "settings.json")


class Store(QObject):
    changed = Signal(str, object)         # key, new value

    def __init__(self):
        super().__init__()
        self.path = None                  # None = memory only (tests)
        self.values = {}                  # only what was read or set; get() falls back to the default
        self.extra = {}                   # keys in the file this version doesn't know: written back untouched

    def use_file(self, path=None):
        """Load settings.json (and save every change to it from now on). A missing or broken file = defaults."""
        self.path = path or documents_path()
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        for k, v in saved.items():
            if k in REGISTRY:
                self.values[k] = REGISTRY[k].clean(v)
            else:
                self.extra[k] = v
        for k, v in list(self.values.items()):     # tell widgets bound before the file was read
            self.changed.emit(k, v)

    def get(self, key):
        return self.values.get(key, REGISTRY[key].default)

    def set(self, key, value):
        value = REGISTRY[key].clean(value)
        if value == self.get(key) and key in self.values:
            return
        self.values[key] = value
        self._save()
        self.changed.emit(key, value)

    def reset(self, section=None):
        """Back to the defaults (one section, or everything)."""
        for k, s in REGISTRY.items():
            if section is None or s.section == section:
                self.set(k, s.default)

    def is_default(self, key):
        return self.get(key) == REGISTRY[key].default

    def _save(self):
        if not self.path:
            return
        data = dict(self.extra)
        data.update(self.values)
        tmp = self.path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            os.replace(tmp, self.path)    # write a new file, then swap: a crash mid-write can't leave half a file
        except OSError:
            pass                          # not worth a message: the setting still works for this run


store = Store()


# --- binding widgets -------------------------------------------------------------------------------------------------
class _Binder(QObject):
    """Lives as a CHILD of the widget: when the widget is deleted, Qt deletes this too and drops its
    connection to store.changed (a plain lambda would keep firing at a widget that's gone)."""

    def __init__(self, widget, key, put, read):
        super().__init__(widget)
        self.key, self.put, self.read = key, put, read
        store.changed.connect(self.on_changed)

    def on_changed(self, key, value):
        if key == self.key and self.read() != value:
            self.put(value)


def bind(widget, key):
    """Widget <-> setting, both ways. The widget jumps to the saved value right away (its own toggled /
    valueChanged handler runs, so the page acts on it as if you had clicked)."""
    s = REGISTRY[key]
    if isinstance(widget, QAbstractButton):
        read, put = widget.isChecked, widget.setChecked
        widget.toggled.connect(lambda on: store.set(key, bool(on)))
    elif isinstance(widget, QComboBox):
        def read():
            d = widget.currentData()
            return widget.currentIndex() if d is None else d

        def put(v):
            i = widget.findData(v)
            widget.setCurrentIndex(i if i >= 0 else (v if isinstance(v, int) else 0))
        widget.currentIndexChanged.connect(lambda _i: store.set(key, read()))
    elif isinstance(widget, QAbstractSpinBox):
        read, put = widget.value, widget.setValue
        widget.valueChanged.connect(lambda v: store.set(key, v))
    else:
        raise TypeError(f"bind: no idea how to bind a {type(widget).__name__}")
    _Binder(widget, key, put, read)
    if read() != store.get(key):
        put(store.get(key))
    return widget


def watch(key, fn, owner):
    """fn(value) now and on every change of key; stops when owner (a QObject) is deleted."""
    _Binder(owner, key, fn, lambda: object())   # read() never equals the value: fn always runs
    fn(store.get(key))
