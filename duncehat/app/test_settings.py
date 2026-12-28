"""
test_settings.py - settings.py (the store + bind), the Options window and the master LIVE EDIT button, against the
VIRTUAL MPC (no hardware). Never touches your own settings.json (a temp folder + Qt's test mode).

    python test_settings.py

Checks:
    1. the store in memory: defaults, set / changed signal, reset, nothing written
    2. settings.json: missing / broken file = defaults, bad values = defaults, unknown keys kept, the old
       all48_tracks key still read, every change written at once
    3. bind(): a page's checkbox starts at the saved value, a click saves it, a change elsewhere moves it;
       the two Stereo view boxes are one setting; a deleted widget doesn't break the store
    4. the Options window: one row per setting, its control drives the page's checkbox (and back),
       search hides other rows, Reset section, Ctrl+, opens it
    5. LIVE EDIT master button: off at the start, a click turns LIVE EDIT on for the whole app, the pages'
       own buttons are hidden and follow; switched on a page = the master follows
    6. the Settings menu's Pads send / MIDI channel go through the store (and the Options window sees them)
"""
import json
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QPushButton, QWidget

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)

import settings as ST                                 # noqa: E402
from duncehat import MainWindow, bind_settings         # noqa: E402


def settle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


S = ST.store
assert S.path is None, "tests must start with the memory-only store"

# ---- 1. memory store
seen = []
S.changed.connect(lambda k, v: seen.append((k, v)))
assert S.get("seq.fold") is True and S.get("seq.hide_muted") is False and S.get("link.pad_route") == "event+note"
S.set("seq.hide_muted", True)
assert S.get("seq.hide_muted") is True and seen[-1] == ("seq.hide_muted", True)
n = len(seen)
S.set("seq.hide_muted", True)
assert len(seen) == n, "same value again = no signal"
S.set("link.channel", 99)                              # not a choice: the default
assert S.get("link.channel") == 0
S.reset("SEQ + TRACK")
assert S.get("seq.hide_muted") is False
S.values.clear()
print("ok  1. memory store: defaults, set + changed, bad choice = default, reset")

# ---- 2. the file
tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "settings.json")
S.use_file(path)                                       # no file yet
assert S.get("seq.fold") is True and not os.path.exists(path)
S.set("seq.fold", False)
with open(path, encoding="utf-8") as f:
    assert json.load(f) == {"seq.fold": False}
with open(path, "w", encoding="utf-8") as f:
    f.write("{ not json")
S.values.clear()
S.use_file(path)
assert S.get("seq.fold") is True, "broken file = defaults"
with open(path, "w", encoding="utf-8") as f:
    json.dump({"all48_tracks": True, "seq.fold": "yes", "sample.fade_ms": 400, "sample.play_mode": 1,
               "future.thing": [1, 2]}, f)
S.values.clear()
S.use_file(path)
assert S.get("all48_tracks") is True, "the key from before settings.py"
assert S.get("seq.fold") is True and S.get("sample.fade_ms") == 3.0, "wrong type / out of range = default"
assert S.get("sample.play_mode") == 1
S.set("seq.audition", False)
with open(path, encoding="utf-8") as f:
    saved = json.load(f)
assert saved["future.thing"] == [1, 2] and saved["seq.audition"] is False, saved
S.path = None                                          # back to memory only for the rest
S.values.clear()
S.extra.clear()
print("ok  2. settings.json: missing / broken / bad values = defaults, old 48 key read, unknown keys kept")

# ---- 3. bind()
S.set("seq.hide_muted", True)                          # saved before the window is built
win = MainWindow(demo=True)
win.show()
bind_settings(win)
settle(0.5)
sp, sa = win.seqpage, win.samplepage
assert sp.hide_cb.isChecked(), "the page starts at the saved value"
sp.fold_btn.click()
assert S.get("seq.fold") is False
S.set("seq.fold", True)
assert sp.fold_btn.isChecked(), "a change elsewhere moves the page's button"
sa.stereo_cb.setChecked(True)
assert sa.programs.stereo_cb.isChecked() and S.get("sample.stereo") is True, "the two Stereo view boxes = one setting"
sa.stereo_cb.setChecked(False)
assert not sa.programs.stereo_cb.isChecked()
gone = QCheckBox()
ST.bind(gone, "seq.audition")
gone.deleteLater()
settle(0.1)
S.set("seq.audition", False)                           # the deleted box's binder went with it: no crash
S.set("seq.audition", True)
assert sp.audition_cb.isChecked()
print("ok  3. bind: saved value on start, click saves, change elsewhere moves it, stereo boxes linked, delete safe")

# ---- 4. the Options window
act = [a for a in win.actions() if a.shortcut().toString() == "Ctrl+,"]
assert act, "Ctrl+, on the window"
act[0].trigger()
settle(0.3)
opt = win.options
assert opt is not None and opt.isVisible()
for key in ST.REGISTRY:
    assert opt.findChild(QWidget, "opt:" + key) is not None, key
assert opt.findChild(QComboBox, "opt:skin") is not None
box = opt.findChild(QCheckBox, "opt:seq.hide_muted")
assert box.isChecked()
box.click()
assert not sp.hide_cb.isChecked() and S.get("seq.hide_muted") is False, "Options drives the page"
sp.hide_cb.click()
assert box.isChecked(), "the page drives Options"
route = opt.findChild(QComboBox, "opt:link.pad_route")
route.setCurrentIndex(route.findData("note"))
assert win.link.pad_route == "note"
opt.search.setText("stereo")
shown = [hay for row, hay, _s in opt.rows if not row.isHidden()]
assert shown and all("stereo" in h for h in shown), shown
assert opt.heads["Samples"].isVisible() and not opt.heads["Debug"].isVisible()
opt.search.setText("")
assert all(not row.isHidden() for row, _h, _s in opt.rows)
sp.fold_btn.click()                                    # off
[b for b in opt.heads["SEQ + TRACK"].findChildren(QPushButton) if b.text() == "Reset section"][0].click()
assert sp.fold_btn.isChecked() and not sp.hide_cb.isChecked(), "Reset section"
opt.close()
print(f"ok  4. Options: {len(ST.REGISTRY)} settings + skin, both ways with the page, search, Reset section, Ctrl+,")

# ---- 5. master LIVE EDIT
L = win.link
assert not L.allow_writes and not win.live_btn.isChecked() and "OFF" in win.live_btn.text()
assert win.live_btn.isVisible() and not sp.writes.isVisible() and not sa.live_btn.isVisible()
win.live_btn.click()
assert L.allow_writes and sp.writes.isChecked() and sa.live_btn.isChecked() and "ON" in win.live_btn.text()
sp._set_live(False)                                    # switched off elsewhere (a skin, the PROGRAMS code)
assert not L.allow_writes and not win.live_btn.isChecked() and "OFF" in win.live_btn.text()
sa._toggle_live(True)
assert L.allow_writes and win.live_btn.isChecked()
win.live_btn.click()
assert not L.allow_writes
w2 = MainWindow(demo=True, live_writes=True)
assert w2.live_btn.isChecked() and "ON" in w2.live_btn.text(), "--live-writes still starts with it on"
w2.close()
print("ok  5. master LIVE EDIT: off at start, one switch for every page, pages follow + it follows them")

# ---- 6. Settings menu through the store
win._set_route("event")
assert S.get("link.pad_route") == "event" and L.pad_route == "event"
assert win.options.findChild(QComboBox, "opt:link.pad_route").currentData() == "event"
S.set("link.channel", 9)
assert L.channel == 9
S.reset()
assert L.pad_route == "event+note" and L.channel == 0
print("ok  6. Settings menu Pads send / MIDI channel go through the store")

win.close()
settle(0.2)
print("ALL OK")
