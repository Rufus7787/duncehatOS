"""
test_fx.py - the EFFECTS tab (fxpage.py / fx.py) and the pad sends (progedit.py) against the VIRTUAL MPC.

    python test_fx.py

Checks:
    1. the map: 111 parameter ids, each once; no two settings share a byte of the 268-byte record; PARAM_OP bytes
    2. EFFECTS opens = read from the MPC: set 1, FX1 Reverb rows with its values; LIVE EDIT off = grey + refused
    3. LIVE EDIT on: reverb level 77 from the page = one PARAM_OP SET, the record + the row follow, HISTORY row;
       an FX type out of range is clamped by the app (the OS would switch the slot OFF)
    4. FX2 -> Delay: its rows appear; Delay pan -20 (the OS answers stored + 50: shown as -20 again)
    5. effect set 3 from the page: the MPC switches set, the page shows set 3's own values
    6. a change made on the MPC shows up by itself; a rate in beats (Seq sync ON) is view-only
    7. MIDI Screen v19 on the MPC: reads work, a change is refused with the reason, nothing sent
    8. pad send: Eff send FX1 + send level 64 on A01 = pad bytes +0x92 / +0x93 in the MPC's program
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication, QComboBox, QSpinBox, QWidget

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)

import link as LK                                     # noqa: E402
import fx                                             # noqa: E402
import progedit as PE                                 # noqa: E402
import protocol as P                                  # noqa: E402

made = []
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport
from duncehat import MainWindow                       # noqa: E402


def wait(cond, secs=10.0, what=""):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError(f"timeout: {what}")


def settle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


# ---- 1. the map
ids = [p.pid for p in fx.ALL]
assert len(ids) == len(set(ids)) == 0x6F and set(ids) == set(range(1, 0x70)), len(ids)
owner = {}
for p in fx.ALL:
    assert p.lo <= p.hi, p.key
    if p.off is None:
        continue
    for b in range(p.off, p.off + (1 if p.byte else 2)):
        assert b not in owner and b < fx.REC_LEN, (p.key, owner.get(b))
        owner[b] = p.key
b = P.encode_param_op(93, P.POP_SET, fx.GROUP | 0x60, -30)       # same bytes as the add-on's emulator test
assert b[:10] == [0x7D, 0x26, 93, 2, 0x60, 0x00, 0x20, 0x62, 0x7F, 0x7F], b
print(f"ok  1. {len(ids)} effect parameter ids, each once; {len(owner)} record bytes, none shared; PARAM_OP bytes")

# ---- 2. read, LIVE EDIT off
win = MainWindow(demo=True)
win.resize(1600, 980)
win.show()
L = win.link
wait(lambda: made and L.connected and L.version, 15, "virtual MPC up")
mpc = made[0]
said = []
win.fxl.message.connect(said.append)
win.set_mode(5)
page = win.fxpage
assert win.stack.currentWidget() is page
page.timer.setInterval(300)                          # (2 s in the app)
wait(lambda: win.fxl.known(), 5, "first read")
settle(0.2)
ctl = lambda key: page.findChild(QWidget, "fx:" + key)
assert page.set_box.value() == 1 and ctl("fx1.type").currentText() == "Reverb" and ctl("fx2.type").currentText() == "OFF"
assert ctl("fx1.rev.time").value() == 40 and ctl("fx1.rev.level").value() == 60 and ctl("fx1.rev.damp").value() == 12
assert ctl("fx1.eq.hi_gain") is None, "only the rows of FX1's type"
assert ctl("master.eq.hi_freq").value() == 800 and ctl("master.comp.on").currentText() == "OFF"
assert not L.allow_writes and not ctl("fx1.rev.level").isEnabled() and "LIVE EDIT" in ctl("fx1.rev.level").toolTip()
assert win.fxl.write("fx1.rev.level", 10) is False and "LIVE EDIT is off" in said[-1]
settle(0.3)
assert mpc.fx_writes == [], mpc.fx_writes
assert "set 1 on the MPC" in page.state.text(), page.state.text()
print("ok  2. EFFECTS read from the MPC: set 1, FX1 Reverb (time 40, level 60, damp 12), master; LIVE EDIT off = "
      "grey, refused, nothing sent")

# ---- 3. writes
win.live_btn.click()
wait(lambda: ctl("fx1.rev.level").isEnabled(), 2, "controls on")
rows = len(win.project.history.entries)
c = ctl("fx1.rev.level")
c.setValue(77)                                       # arrows / typing: written once you stop
wait(lambda: ("fx1.rev.level", 77) in mpc.fx_writes, 3, "reverb level sent")
wait(lambda: not win.fxl._job, 3, "write done")
lvl = fx.BY_KEY["fx1.rev.level"]
assert lvl.from_record(mpc.fx_recs[1]) == 77 and win.fxl.value("fx1.rev.level") == 77
assert "FX1 Reverb · Level: 60 → 77" in said[-1], said[-1]
assert len(win.project.history.entries) > rows and "Level: 60 → 77" in win.project.history.entries[-1].label
n = len(mpc.fx_writes)
assert win.fxl.write("fx1.rev.level", 77) is True and len(mpc.fx_writes) == n, "same value: nothing sent"
assert win.fxl.write("fx1.type", 99)                  # clamped to 7 (Reverb) by the app: no change, nothing sent
settle(0.3)
assert len(mpc.fx_writes) == n and fx.FX1_TYPE.from_record(mpc.fx_recs[1]) == 7
win.fxl.write("fx1.rev.filter", 50)                  # a number past its range: clamped (0..30)
wait(lambda: not win.fxl._job and ("fx1.rev.filter", 30) in mpc.fx_writes, 3, "input filter clamped")
print("ok  3. LIVE EDIT on: reverb level 77 = one PARAM_OP SET, record + row follow, HISTORY row; same value / "
      "type 99 / filter 50 clamped by the app")

# ---- 4. FX2 -> Delay, pan
c = ctl("fx2.type")
c.setCurrentIndex(10)
c.activated.emit(10)                                 # = picked with the mouse
wait(lambda: ctl("fx2.delay.time") is not None, 5, "Delay rows")
assert fx.FX2_TYPE.from_record(mpc.fx_recs[1]) == 10 and ctl("fx2.delay.pan").value() == 0
win.fxl.write("fx2.delay.pan", -20)
wait(lambda: not win.fxl._job and ("fx2.delay.pan", -20) in mpc.fx_writes, 3, "pan written")
settle(0.5)
assert fx.BY_KEY["fx2.delay.pan"].from_record(mpc.fx_recs[1]) == -20
assert win.fxl.value("fx2.delay.pan") == -20 and ctl("fx2.delay.pan").value() == -20
assert "L20" in said[-1], said[-1]
print("ok  4. FX2 Delay: its rows appear; pan -20 written (L20), the OS's +50 in the reply taken off")

# ---- 5. effect set 3
page.set_box.setValue(3)
wait(lambda: mpc.fx_set == 3, 3, "set 3 on the MPC")
wait(lambda: win.fxl.set_no == 3 and win.fxl.known() and not win.fxl.reading(), 5, "set 3 read")
settle(0.3)
assert ctl("fx1.type").currentText() == "OFF" and ctl("fx2.type").currentText() == "OFF"
assert fx.BY_KEY["fx1.rev.level"].from_record(mpc.fx_recs[1]) == 77, "set 1 kept its values"
assert "set 3 on the MPC" in page.state.text()
print("ok  5. effect set 3 from the page: the MPC switched, set 3's own values shown, set 1 kept")

# ---- 6. changes on the MPC, rates in beats
rec3 = mpc.fx_recs[3]
for key, v in (("fx1.type", 5), ("fx1.trem.depth", 42)):           # on the MPC: FX1 Tremolo, depth 42
    q = fx.BY_KEY[key]
    rec3[q.off:q.off + 2] = bytes(q.to_bytes(v))
wait(lambda: ctl("fx1.trem.depth") is not None and ctl("fx1.trem.depth").value() == 42, 5, "MPC change shows")
assert ctl("fx1.trem.rate").isEnabled()
q = fx.BY_KEY["fx1.trem.sync"]
rec3[q.off] = 1                                      # Seq sync ON: the rate is in beats now
wait(lambda: not ctl("fx1.trem.rate").isEnabled(), 5, "rate locked")
assert "Seq sync" in ctl("fx1.trem.rate").toolTip()
n = len(mpc.fx_writes)
assert win.fxl.write("fx1.trem.rate", 10) is False and "in beats" in said[-1]
settle(0.2)
assert len(mpc.fx_writes) == n
print("ok  6. FX1 Tremolo set on the MPC shows by itself; Seq sync ON = Rate view-only, write refused")

# ---- 7. an older MIDI Screen
mpc.ms_version = 19
L.version = 19
n = len(mpc.fx_writes)
assert win.fxl.write("fx1.trem.depth", 50) is False and "MIDI Screen v20" in said[-1], said[-1]
win.fxl.refresh()
wait(lambda: not win.fxl.reading(), 3, "read with v19")
settle(0.3)
assert len(mpc.fx_writes) == n and win.fxl.known() and not ctl("fx1.trem.depth").isEnabled()
assert "MIDI Screen v20" in page.state.text(), page.state.text()
mpc.ms_version = L.version = P.PARAMOPS_VERSION
print("ok  7. MIDI Screen v19: still read, a change is refused with 'needs MIDI Screen v20', nothing sent")

# ---- 8. pad sends (pad panel)
win.set_mode(4)
pads, live = win.samplepage.livepads, win.samplepage.livepads.live
wait(lambda: live.rec is not None and live.prog == 0 and live.active, 15, "the MPC's program read")
assert "fxsend" in pads.ctrl and "fxlevel" in pads.ctrl
a01 = PE.HEAD
assert live.write("fxsend", 0, 1)
wait(lambda: mpc.prog[a01 + 0x92] == 1 and live._w is None, 10, "Eff send FX1")
assert live.write("fxlevel", 0, 64)
wait(lambda: mpc.prog[a01 + 0x93] == 64 and live._w is None, 10, "send level 64")
wait(lambda: pads.ctrl["fxsend"].currentText() == "FX1", 8, "pad panel shows Eff send FX1")
print("ok  8. pad A01: Eff send FX1 + send level 64 = pad bytes +0x92 / +0x93 in the MPC's program")

win.close()
print("ALL OK")
