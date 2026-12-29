"""
test_card.py - LOAD / SAVE from the app (card.py, cardwin.py) against the VIRTUAL MPC (vcard.py).

    python test_card.py

Checks:
    1. the window reads the card: top folder, into a folder, back up, long lists, samples and sequences
    2. load a program from a folder; what's in the memory already is left alone, never replaced
    3. several programs in one go; from another folder; the MPC's page left on another field or type first
    4. a sample: no pad, on a pad (a used pad asks first), a name that is in memory
    5. a sequence always goes into an unused number
    6. SAVE EVERYTHING: asks first; No = nothing sent; calm while the MPC can't answer; the counter; no Autoload folder yet
    7. never: DO IT with Clear memory YES / Replace YES, DO IT on another file, a job while the MPC plays / has USB on
    8. an error on the MPC ends up in the message, and the page is left clean
    9. BOUNCE loads its program by itself; unticked = not
"""
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)

import card as CD                                     # noqa: E402
import link as LK                                     # noqa: E402
import protocol as P                                  # noqa: E402
import sampleedit as SE                               # noqa: E402

made = []
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport
from duncehat import MainWindow                       # noqa: E402


def wait(cond, secs=12.0, what=""):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.004)
    raise AssertionError(f"timeout: {what} · {said[-2:]} · {vc.text() if made else ''}")


def settle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.004)


said, sent, asked = [], [], []
win = MainWindow(demo=True)
win.show()
L, cd, cw = win.link, win.card, win.cardwin
wait(lambda: made and L.connected and L.version, 8, "connected")
mpc = made[-1]
vc = mpc.card
vc.work_time = 0.8
cd.finished.connect(lambda ok, t: said.append((ok, t)))
L.sent.connect(sent.append)
answer = [True]
cw.confirm = lambda title, text: (asked.append(title), answer[0])[1]


def job(start, secs=40):
    """Run one job to its end and give back (ok, text)."""
    n = len(said)
    start()
    wait(lambda: len(said) > n or not cd.busy(), secs, "job")
    wait(lambda: not cd.busy(), secs, "job end")
    return said[-1] if len(said) > n else (True, "")


def names():
    return [e["name"] for e in cd.entries]


def entry(name):
    return next(e for e in cd.entries if e["name"] == name)


settle(0.5)
# ---- 1. browsing
job(cw.open)
assert names() == ["AMEN", "Autoload", "KITS"] and cd.path == [], (names(), cd.path)
job(lambda: cw._double(cw.tree.topLevelItem(0), 0))
assert cd.path == ["AMEN"] == vc.folder and names() == ["AMEN", "SUB", "RESESE"], (cd.path, names())
assert "AMEN" in cw.where.text() and cw.up_btn.isEnabled()
job(lambda: cw.kinds.button(CD.SAMPLE).click())
assert len(cd.entries) == 40 and cd.path == ["AMEN"], (len(cd.entries), cd.path)       # same folder, other type
assert len(cd.entries) == 40 and cd.entries[-1]["name"] == "AMEN_40" and not cw.pad_box.isHidden()
job(lambda: cd.browse(CD.PROGRAM, ["KITS", "OLD"]))
assert names() == ["DUSTY"] and vc.folder == ["KITS", "OLD"]
job(cw.up_btn.click)
assert names() == ["OLD", "BOOMBAP"] and vc.folder == ["KITS"]
job(lambda: cd.browse(path=[]))
assert names() == ["AMEN", "Autoload", "KITS"] and not vc.done
print("ok  1. the card as a list: folders in and up, 40 samples, two folders deep; nothing loaded by looking")

# ---- 2. one program
progs = lambda: vc._programs()
job(lambda: cd.enter("KITS"))
ok, text = job(lambda: cw._double(cw.tree.topLevelItem(1), 0))
assert ok and "BOOMBAP" in text and vc.done == [("load", "BOOMBAP")] and progs()[-1] == "BOOMBAP", (text, vc.done)
assert not vc.choices[0] and not vc.choices[3] and vc.page == CD.MAIN
assert cw.tree.topLevelItem(1).text(2) == "in memory"
ok, text = job(lambda: cd.load([entry("BOOMBAP")]))
assert not ok and "already" in text and len(vc.done) == 1, text
cd._programs_real = cd._programs                      # the MPC's own check too: the app's name list is out of date


def blind():
    yield ("sleep", 1)
    return set()


cd._programs = blind
ok, text = job(lambda: cd.load([entry("BOOMBAP")]))
cd._programs = cd._programs_real
assert not ok and "already" in text and len(vc.done) == 1 and vc.page == CD.MAIN, (text, vc.done)
print("ok  2. a program from a folder; the same name again: left alone, also when only the MPC notices")

# ---- 3. several, another folder, and the MPC's page left somewhere else
job(lambda: cd.browse(path=["AMEN"]))
for r in range(3):
    cw.tree.topLevelItem(r).setSelected(True)
assert "3 programs" in cw.load_btn.text()
ok, text = job(cw.load_btn.click, 60)
assert ok and progs()[-3:] == ["AMEN", "SUB", "RESESE"] and all(n in text for n in ("AMEN", "SUB", "RESESE")), text
vc.func, vc.stype, vc.cursor = 1, 3, 5                 # somebody turned the MPC's own wheel meanwhile
ok, text = job(lambda: cd.load_file(CD.PROGRAM, ["KITS", "OLD"], "DUSTY", "PGM"))
assert ok and progs()[-1] == "DUSTY", text
vc.file_cursor = -1                                    # a page that shows no cursor on the file line
mpc.page = "MAIN"
ok, text = job(lambda: cd.browse(CD.PROGRAM, ["AMEN"]))
assert ok and names() == ["AMEN", "SUB", "RESESE"], (text, names())
vc.file_cursor = 21
ok, text = job(lambda: cd.load_file(CD.PROGRAM, ["NOPE"], "X", "PGM"))
assert not ok and "no folder NOPE" in text, text
print("ok  3. three programs in one go, a file two folders deep, the MPC's page on SAVE first, a folder that isn't there")

# ---- 4. samples
job(lambda: cd.browse(CD.SAMPLE, []))
ok, text = job(lambda: cd.load([entry("NEWSNARE")]))
assert ok and vc.done[-1] == ("load", "NEWSNARE", 0) and mpc.sample_header("NEWSNARE")[0], text
job(lambda: cd.browse(CD.SAMPLE, ["AMEN"]))
win.set_mode(1)                                        # SEQ + TRACK, with its pad panel
panel = win.seqpage.pads
wait(lambda: panel.live.rec and panel.pad_btns[0].text() != "A01", 10, "pad panel read")
assert panel.pad_btns[29].text() == "C06"
cw.pad_box.setCurrentIndex(1 + 29)                     # C06, empty
ok, text = job(lambda: cw._load([entry("AMEN_33")]))
assert ok and vc.done[-1] == ("load", "AMEN_33", 30) and "C06" in text and not asked, (text, vc.done[-1], asked)
wait(lambda: "AMEN_33" in panel.pad_btns[29].text(), 8, "the pad panel shows the new sample (HW 2026-12-29: stayed empty)")
wait(lambda: "AMEN_33" in cw.pad_box.itemText(30), 8, "so does the window's pad list")
assert cw.pad_box.currentIndex() == 30
win.set_mode(0)
cw.pad_box.setCurrentIndex(1)                          # A01 = KICK_01: asks first
answer[0] = False
cw._load([entry("AMEN_34")])
settle(0.3)
assert len(asked) == 1 and not cd.busy() and vc.done[-1][1] == "AMEN_33"
answer[0] = True
cw.pad_box.setCurrentIndex(0)
job(lambda: cd.browse(CD.SAMPLE, []))
ok, text = job(lambda: cd.load([entry("KICK_01")]))
assert not ok and "already" in text and vc.page == CD.MAIN and not any(d[0] == "REPLACED" for d in vc.done), text
print("ok  4. samples: memory only, on pad C06, a used pad asks first, a name in memory is never replaced")

# ---- 5. a sequence: never over one of his
used = mpc.used_seqs()
job(lambda: cd.browse(CD.SEQUENCE, ["AMEN"]))
assert names() == ["AMENCORE"]
ok, text = job(lambda: cd.load([entry("AMENCORE")]))
assert ok and vc.done[-1][3] == "new" and vc.done[-1][2] not in used, (text, vc.done[-1])
assert used < mpc.used_seqs() and f"{vc.done[-1][2]:02d}" in text
print(f"ok  5. a sequence went into the first unused number ({vc.done[-1][2]:02d})")

# ---- 6. SAVE
assert cw.unsaved > 0 and "since the last save" in cw.save_line.text()
answer[0] = False
n = len(sent)
cw.save_btn.click()
settle(0.3)
assert not cd.busy() and len(sent) == n and not any(d[0] == "save" for d in vc.done)
answer[0] = True
lost, calm = [], []
L.link_lost.connect(lost.append)
L.status.connect(lambda t, s: calm.append((t, s)))
vc.work_time = 3.0
ok, text = job(cw.save_btn.click)
assert ok and vc.done[-1] == ("save", "Autoload") and "Saved" in text and cw.unsaved == 0, (text, vc.done[-1])
assert True not in lost and ("the MPC is saving…", "wait") in calm and not any(s == "error" for _t, s in calm), calm
assert "ALL SQS&SON.ALL" in vc.tree["Autoload"]
del vc.tree["Autoload"]
vc.work_time = 1.2
ok, text = job(cw.save_btn.click)
assert ok and "Autoload" in vc.tree, text
print("ok  6. SAVE EVERYTHING: No = nothing sent, Yes = old folder replaced, calm while it writes, also without a folder")

# ---- 7. the things that must never happen
vc.work_time = 0.5
job(lambda: cd.browse(CD.PROGRAM, ["KITS", "OLD"]))
mpc.prog = mpc.prog[:P.PROG_STRIDE]                    # DUSTY isn't in memory any more
k = len(vc.done)
real_doit = vc._doit
for byte in (0, 1, 3):                                 # clear memory YES / program only / replace YES by itself
    def bad(b=byte):
        real_doit()
        if vc.page == (CD.P_SAME if b == 3 else CD.P_PROG):
            vc.choices[b] = 1
    vc._doit = bad
    ok, text = job(lambda: cd.load([entry("DUSTY")]))
    assert not ok and ("stopped" in text or "Stopped" in text) and len(vc.done) == k and vc.page == CD.MAIN, (byte, text)
vc._doit = real_doit
assert vc.wiped == 0
job(lambda: cd.browse(CD.PROGRAM, ["AMEN"]))
pressed = []
vc._doit = lambda: pressed.append(vc.rows()[vc.idx][0])
real_select = cd._select


def off_by_one(i):                                     # the wheel ends up on another file
    yield from real_select(i)
    vc.idx = 0


cd._select = off_by_one
ok, text = job(lambda: cd.load([entry("RESESE")]))
cd._select, vc._doit = real_select, real_doit
assert not ok and "not on that file" in text and not pressed, (text, pressed)
mpc.playing = True
wait(lambda: L.playing, 4, "playing")
n = len(sent)
ok, text = job(lambda: cd.load([entry("SUB")]))
assert not ok and "Stop the MPC" in text and len(sent) == n
assert not cw.load_btn.isEnabled() and not cw.save_btn.isEnabled()
mpc.playing = False
wait(lambda: not L.playing, 4, "stopped")
win.usb.on = True
assert "Card → MPC" in job(lambda: cd.browse())[1]
win.usb.on = False
print("ok  7. never: Clear memory / Replace YES, DO IT on another file, anything while playing or with the card on the PC")

# ---- 8. an error on the MPC
job(lambda: cd.browse(CD.PROGRAM, ["AMEN"]))
vc.popup = "Insufficient    Memory !!"
ok, text = job(lambda: cd.load([entry("AMEN"), entry("SUB")]))
assert not ok and "Insufficient" in text and vc.page == CD.MAIN and not L.card_job and L.card_busy is None, text
assert L.hold_text() is None
print("ok  8. 'Insufficient Memory' on the MPC = that text in the app, the rest of the list isn't loaded")

cw.open()
wait(lambda: not cd.busy(), 20)
cw.close()
wait(lambda: mpc.page == "MAIN", 3, "closing the window = the MPC's main page")

# ---- 9. BOUNCE
tmp = tempfile.mkdtemp()
SE.bounce_dir = lambda: os.path.join(tmp, "bounces")
SE.demo_card_dir = lambda: os.path.join(tmp, "card")
os.makedirs(SE.demo_card_dir())
sp = win.samplepage
sp.ask_replace = lambda name: True
t = np.arange(44100) / 44100
sp.set_sample(np.stack([np.sin(2 * np.pi * 110 * t) * np.exp(-((t * 4) % 1) * 6)], 1), "TEST")
sp.prog_name.setText("BNC1")
pgm = 10756
vc.tree["BNC1"], vc.tree["BNC2"] = {"BNC1.PGM": pgm}, {"BNC2.PGM": pgm}      # (the demo card on disk is another one)
vc.folder = ["AMEN"]                                    # the page was left inside a folder: found the way out again
n = len(said)
sp.bounce()
wait(lambda: len(said) > n, 40, "loaded after the bounce")
assert said[-1][0] and "BNC1" in said[-1][1] and progs()[-1] == "BNC1", (said[-1], progs())
wait(lambda: any("BNC1" in sp.prog_list.item(r).text() for r in range(sp.prog_list.count())), 8, "in the program list")
sp.after_cb.setChecked(False)
sp.prog_name.setText("BNC2")
n = len(said)
sp.bounce()
wait(lambda: sp._bstep is None and not win.usb.busy, 30, "second bounce")
settle(1.0)
assert len(said) == n and "BNC2" not in progs()
print("ok  9. BOUNCE loads its program by itself and it shows in the list; unticked = only on the card")

win.close()
settle(0.2)
print("ALL OK")
