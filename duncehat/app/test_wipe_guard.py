"""
test_wipe_guard.py - the "Clear memory" guard (HW trap 2026-12-27: a load with Clear memory: YES wipes MIDI Screen).
No hardware, no worker thread: messages are fed straight into Link, sent requests are recorded.

    python test_wipe_guard.py

Checks:
    1. wipe_warning: the OS's wipe screens are caught (also split over the two LCD lines, any case); the safe
       LOAD screens (Clear memory: NO, Replace same sample, Assign to pad) and the main page are not
    2. Link: a wipe screen on the LCD sets wipe_reason + emits wipe_risk once; a safe screen clears it again
    3. our own DO IT on a wipe screen asks first: No = nothing sent ("held back" in the history), Yes = the normal
       DO IT flag read goes out; on a safe screen it doesn't ask at all
    4. link lost: LOST_AFTER LED timeouts in a row = link_lost(True) once; any reply or LCD message = link_lost(False)
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtWidgets import QApplication

import link as LK

app = QApplication.instance() or QApplication(sys.argv)
fails = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        fails.append(what)


def screen(line1, line2=""):
    """Two 16-char LCD lines -> the 32 codes MIDI Screen sends."""
    text = line1.ljust(16)[:16] + line2.ljust(16)[:16]
    return [ord(ch) for ch in text]


# ---- 1. the pure check
W = LK.wipe_warning
check(W("Load:With sample" + "Clear memory:YES") == "Clear memory: YES", "program load, Clear memory:YES")
check(W("Load:With sample" + "Clear memory: Yes") == "Clear memory: YES", "any case, with a space")
check(W("Clear all progs " + "& samples!") == "Clear all progs & samples", "confirm page, split over two lines")
check(W("DO IT will clear" + " entire memory!") == "clear entire memory", "project load, split over two lines")
check(W("Load:With sample" + "Clear memory:NO ") == "", "Clear memory: NO is safe")
check(W("Replace same    " + "sample: NO") == "", "Replace same sample is safe")
check(W("Assign to pad   " + "        DO IT") == "", "load sample / assign to pad is safe")
check(W("001.01 \u2669:120.0 A" + "Sq01 Sequence01") == "", "main page is safe")

# ---- 2. Link follows the LCD
L = LK.Link(demo=True)                 # not started: no worker, no timers running
sent = []
L._req = lambda kind, args, tag=None, tries=1, timeout=0.3: sent.append((kind, tag))
risks, losts, labels = [], [], []
L.wipe_risk.connect(risks.append)
L.link_lost.connect(losts.append)
L.sent.connect(labels.append)


def show(*lines):
    L._on_message({"type": "display", "codes": screen(*lines), "cursor": 0})


show("Load:With sample", "Clear memory:NO")
check(L.wipe_reason == "" and risks == [], "safe LOAD screen: no warning")
show("Load:With sample", "Clear memory:YES")
check(L.wipe_reason == "Clear memory: YES" and risks == ["Clear memory: YES"], "YES on the LCD: one warning")
show("Load:With sample", "Clear memory:YES")
check(risks == ["Clear memory: YES"], "same screen again: no second warning")
show("Clear all progs ", "& samples!")
check(risks[-1] == "Clear all progs & samples", "confirm page: reason changes")

# ---- 3. our own DO IT on that screen
asked = []
L.confirm_doit = lambda reason: (asked.append(reason), False)[1]
sent.clear()
L.tap("LEVELS_12")
check(asked == ["Clear all progs & samples"], "DO IT on a wipe screen asks first")
check(not any(tag and tag.startswith("lvl:") for _, tag in sent), "answered No: nothing sent")
check(any("held back" in t for t in labels), "answered No: 'held back' goes to the history")
check(not L._lvl, "answered No: no half-pressed DO IT left behind")

L.confirm_doit = lambda reason: (asked.append(reason), True)[1]
sent.clear()
L.tap("LEVELS_12")
check(("peek", "lvl:LEVELS_12") in sent, "answered Yes: the normal DO IT goes out")
L._lvl.clear()

show("Load:With sample", "Clear memory:NO")
check(L.wipe_reason == "" and risks[-1] == "", "back to NO: warning cleared")
asked.clear()
sent.clear()
L.tap("LEVELS_12")
check(asked == [] and ("peek", "lvl:LEVELS_12") in sent, "safe screen: DO IT without a question")
L._lvl.clear()

# ---- 4. link lost / back
for k in range(L.LOST_AFTER - 1):
    L._on_reply("leds", {"timeout": True})
check(losts == [] and not L.lost, f"{L.LOST_AFTER - 1} LED timeouts: not lost yet")
L._on_reply("leds", {"timeout": True})
check(losts == [True] and L.lost, f"{L.LOST_AFTER} in a row: link lost")
L._on_reply("leds", {"timeout": True})
check(losts == [True], "more timeouts: no second signal")
L._on_reply("leds", {"bytes": [0] * 13})
check(losts == [True, False] and not L.lost, "a reply: link back")
for k in range(L.LOST_AFTER):
    L._on_reply("leds", {"timeout": True})
show("Main", "")
check(losts[-1] is False and not L.lost, "an LCD message also means the link is back")
L._on_reply("leds", {"timeout": True})
L._on_reply("leds", {"bytes": [0] * 13})
L._on_reply("leds", {"timeout": True})
L._on_reply("leds", {"timeout": True})
check(not L.lost, "timeouts with a reply between them don't add up")

print("ALL OK" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
