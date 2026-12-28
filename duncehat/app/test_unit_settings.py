"""
test_unit_settings.py - the MPC's own global settings (unitsettings.py) in Options > MPC unit, against the VIRTUAL
MPC (no hardware).

    python test_unit_settings.py

Checks:
    1. the bit fields: get / put touch only their own bits (every field of the global settings object)
    2. Options open = read from the MPC: every row shows the MPC's value; LIVE EDIT off = controls grey, a write
       is refused with the reason, nothing written
    3. LIVE EDIT on: Receive channel 5 from the window = only bits 3-7 of G+0x17 change (Soft thru kept), the row
       follows, a HISTORY row; Sync / Count in / Master level / Tap average / TC% the same way; TC + swing kept
       when Tap average changes (same word)
    4. pad sensitivity + curve: PAD3 sensitivity 12 = 11 in the pad table, curve D on PAD1
    5. a change made on the MPC shows up by itself (the window reads every 3 s); a change on the MPC between the
       read and the write = the MPC wins, nothing written
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication, QWidget

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)

import link as LK                                     # noqa: E402
import unitsettings as U                              # noqa: E402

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


# ---- 1. bit fields
mem = {a: 0xFF for a in range(U.G, U.G + 0x20)}
for f in U.FIELDS:
    old = [mem[f.addr + i] for i in range(f.width)]
    new = f.put(old, 0)
    word_old, word_new = int.from_bytes(bytes(old), "little"), int.from_bytes(bytes(new), "little")
    assert word_old ^ word_new == f.mask << f.shift, f.key            # only its own bits went 1 -> 0
    m2 = dict(mem)
    for i, v in enumerate(f.put(old, f.lo)):
        m2[f.addr + i] = v
    assert f.get(m2) == f.lo, f.key
spans = {}
for f in U.FIELDS:                                   # no two settings share a bit (TC + swing + tap average share a word)
    for bit in range(f.bits):
        b = (f.addr - U.G) * 8 + f.shift + bit
        assert b not in spans, (f.key, spans.get(b))
        spans[b] = f.key
print(f"ok  1. {len(U.FIELDS)} bit fields: get / put only touch their own bits, none overlap")

# ---- 2. read, LIVE EDIT off
win = MainWindow(demo=True)
win.show()
L = win.link
wait(lambda: made and L.connected, 15, "virtual MPC up")
mpc = made[0]
said = []
win.unit.message.connect(said.append)
win.show_options("MPC unit")
opt = win.options
opt.poller.timer.setInterval(300)
wait(lambda: win.unit.known(), 5, "first read")
settle(0.2)
ctl = lambda key: opt.findChild(QWidget, "unit:" + key)
want = {"unit.rx_channel": "ALL", "unit.soft_thru": "ON", "unit.pad_to_sampler": "ON", "unit.sync": "OFF",
        "unit.master_level": "0 dB", "unit.count_in": "REC ONLY", "unit.click_rec": "YES", "unit.click_play": "NO",
        "unit.click_rate": "1/4", "unit.click_sound": "MPC TICK", "unit.tc": "1/16", "unit.step_incr": "Manual",
        "unit.step_dura": "As play"}
for key, text in want.items():
    assert ctl(key).currentText() == text, (key, ctl(key).currentText())
assert ctl("unit.swing").value() == 50 and ctl("unit.tap_average").value() == 2
assert abs(ctl("unit.low_bat").value() - 6.5) < 0.001 and ctl("unit.step_tcpct").value() == 50
assert opt.pad_sens.value() == 8 and opt.pad_curve.currentText() == "Curve B"
assert not L.allow_writes and not ctl("unit.sync").isEnabled() and "LIVE EDIT" in ctl("unit.sync").toolTip()
before = dict(mpc.mem)
assert win.unit.write("unit.sync", 1) is False and "LIVE EDIT is off" in said[-1]
settle(0.3)
assert mpc.mem == before, "nothing written with LIVE EDIT off"
assert "Read from the MPC" in opt.unit_status.text()
print(f"ok  2. Options > MPC unit read from the MPC ({len(want) + 4} rows + pads checked); LIVE EDIT off = grey, refused")

# ---- 3. writes
win.live_btn.click()
assert ctl("unit.sync").isEnabled()
rows = len(win.project.history.entries)
c = ctl("unit.rx_channel")
c.setCurrentIndex(5)
c.activated.emit(5)                                   # = picked with the mouse
wait(lambda: mpc.mem.get(U.G + 0x17) == 5 << 3, 3, "receive channel written")
wait(lambda: not win.unit._job, 3, "write done")
assert c.currentText() == "5" and ctl("unit.sync").currentText() == "OFF", "sync kept (same byte)"
assert "Receive channel: ALL → 5" in said[-1], said[-1]
assert len(win.project.history.entries) > rows and "Receive channel" in win.project.history.entries[-1].label


def write(key, raw, check):
    win.unit.write(key, raw)
    wait(lambda: not win.unit._job, 3, key)
    wait(check, 2, key + " on the MPC")


write("unit.sync", 1, lambda: mpc._unit_byte(U.G + 0x17) == 5 << 3 | 1 << 1)
write("unit.soft_thru", 2, lambda: mpc._unit_byte(U.G + 0x16) & 0x80 == 0 and mpc._unit_byte(U.G + 0x17) & 1)
assert mpc._unit_byte(U.G + 0x16) & 0x40, "pad to sampler kept (same byte as soft thru)"
write("unit.count_in", 2, lambda: mpc._unit_byte(U.G + 0x19) >> 6 == 2)
assert mpc._unit_byte(U.G + 0x19) & 0x3F == 0x02, "the other metronome bits kept"
write("unit.master_level", 3, lambda: mpc._unit_byte(U.G + 0x13) >> 5 == 3)
tc_before = mpc.tc_word >> 6
write("unit.tap_average", 4, lambda: mpc.tc_word >> 3 & 7 == 4)
assert mpc.tc_word >> 6 == tc_before, "TC + swing kept when the tap average changes"
write("unit.step_tcpct", 75, lambda: (mpc._unit_byte(U.G + 0x1C) | mpc._unit_byte(U.G + 0x1D) << 8) >> 7 & 0x7F == 75)
write("unit.low_bat", 700, lambda: mpc._unit_byte(U.G + 0x1E) | mpc._unit_byte(U.G + 0x1F) << 8 == 700)
settle(0.3)
assert ctl("unit.sync").currentText() == "Master" and ctl("unit.master_level").currentText() == "-18 dB"
print("ok  3. LIVE EDIT on: receive channel / sync / count in / master level / tap average / TC% / low battery "
      "written, only their own bits; TC + swing kept; HISTORY row")

# ---- 4. pads
opt.pad_pick.setCurrentIndex(2)
win.unit.write_pad("sens", 2, 11)
wait(lambda: mpc._unit_byte(U.PADS + 2) == 11, 3, "pad 3 sensitivity")
wait(lambda: not win.unit._job, 3, "pad write done")
win.unit.write_pad("curve", 0, 3)
wait(lambda: mpc._unit_byte(U.PADS + 12) == 3, 3, "pad 1 curve")
wait(lambda: not win.unit._job, 3, "curve write done")
settle(0.2)
assert opt.pad_sens.value() == 12
assert mpc._unit_byte(U.PADS + 1) == 7, "other pads untouched"
print("ok  4. pad sensitivity PAD3 = 12 (11 in the table), curve D on PAD1, other pads untouched")

# ---- 5. changes on the MPC
mpc.mem[U.G + 0x17] = 16 << 3 | 0x04                 # on the MPC: receive channel 16, sync Slave
wait(lambda: ctl("unit.rx_channel").currentText() == "16" and ctl("unit.sync").currentText() == "Slave", 3,
     "MPC change shows")
win.unit.refresh()
wait(lambda: not win.unit._reading, 2, "read")
mpc_byte = U.G + 0x13
L_peek = L.peek


def sneaky(addr, n, tag):                            # the MPC changes master level just before our check read
    if tag == "unit:w:chk":
        mpc.mem[mpc_byte] = 6 << 5
    L_peek(addr, n, tag)


L.peek = sneaky
win.unit.write("unit.master_level", 1)
wait(lambda: not win.unit._job, 3, "guarded write done")
L.peek = L_peek
assert mpc._unit_byte(mpc_byte) == 6 << 5 and "kept the MPC's" in said[-1], (hex(mpc._unit_byte(mpc_byte)), said[-1])
print("ok  5. a change on the MPC shows by itself; changed between read and write = the MPC wins, nothing written")

opt.close()
win.close()
settle(0.2)
print("ALL OK")
