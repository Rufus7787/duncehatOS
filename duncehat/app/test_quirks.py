"""
test_quirks.py - the quirks from the beat sessions of 28 / 29 Dec 2026 (numbers = the list in
beat-session-findings-2026-12-28.md), against the VIRTUAL MPC (no hardware, no window).

    python test_quirks.py

Checks:
    42 / 21  the MPC goes to another sequence while the watch is stuck: the grid follows by itself; until then
             renames / edits are refused with the reason; a dialog opened before the switch changes nothing
    5        a sequence list read too early after a copy is read again until the copy is in it
    41       solo on a track without notes shows, says it's silent, and goes off again with S and with the button
    12 / 25  pad names come from the highlighted track's own program: remembered names, else none (never wrong ones)
    26       the piano roll keeps its track after a re-read, and closes on another sequence
    8 / 22   the info line doesn't keep talking about a note of another sequence / track
    7 / 33   the Program menu has one OFF, and picks up a program made since
    37 / 36  MIDI files: newest folder first, by name inside; Effect Sets onto a track with program OFF: asks first
    24       a double-click just before a grid line lands on that line, elsewhere it is the cell you clicked
    16       number boxes: too big a number becomes the maximum, no digit is dropped
    30-32    link lost on a SAVE page = "saving", not an alarm; nothing goes out while the MPC doesn't answer
    3        after the LED reading that finds the MPC recording, no more reads go out
"""
import os
import shutil
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

QStandardPaths.setTestModeEnabled(True)
import link as LK
import protocol as P
import seqread as S

app = QApplication(sys.argv)
made = []
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport
from seqtrack import SeqTrackPage                    # noqa: E402
from spin import DoubleSpinBox, SpinBox              # noqa: E402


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


L = LK.Link(demo=True)
page = SeqTrackPage(L)
page.resize(1400, 900)
msgs = []
page.message.connect(msgs.append)
L.start()
page.show()
live, grid = page.live, page.grid
wait(lambda: made and L.connected, what="link up")
mpc = made[0]
wait(lambda: live.seq is not None and page.seqs.lst.used is not None, 15, "sequence + list read")
page._set_live(True)
wait(lambda: page._table_name == live.seq["name"], 15, "track table read")
settle(0.5)
num = lambda: live.seq["head_raw"][S.NUM_OFF] if live.seq else None
idle = lambda: not (live.reader.busy or live._busy_writing() or page.sel.busy or page.seqsel.busy)

# ---- 5. the list after a copy: the first walk "misses" the copy, like on the hardware
real_refresh, missed = page.seqs.lst.refresh, []


def early():
    """The first two list reads after the copy come back without it."""
    if len(missed) < 2:
        missed.append(1)
        page.seqs.lst.entries.pop(2, None)
        page.seqs.lst.ready.emit()
        return
    real_refresh()


page.seqs.lst.refresh = early
page._seq_op("copy", 1, 2)
wait(lambda: 2 in page.seqs.lst.entries, 10, "copy shows up by itself")
page.seqs.lst.refresh = real_refresh
wait(lambda: page._list_want is None and idle(), 10, "list settled")
print("ok  #5 the list missed the copy twice: read again by itself until 02 is in it")

# ---- 42. on the copy, with the watch stuck (a step that never gets its answer)
assert num() == 1
note = next(n for n in grid.pat.sorted() if n.ev is not None)
grid.sel = {note.id}
page._pick_note(note)
assert "Track" in page.info.text()
asked = []
page._ask_name = lambda title, cur: (asked.append(cur), "NEWNAME")[1]
live._step = "ptr"                                       # stuck: the watch does nothing from here on
live.CATCH_UP_S = 1.5                                    # (room to look at the moment in between)
mpc._select(2)
wait(lambda: L.mpc_seq == 2, 5, "app knows the MPC is on 02")
assert num() == 1 and live.other_seq() == 2
msgs.clear()
page._rename_seq()
assert not asked and "still reading" in msgs[-1], (asked, msgs)
assert live.set_mute(1, True) is False and "still reading" in msgs[-1], msgs
assert "still reading" in (live.can_edit_structure() or "") and "still reading" in (page._track_write_why() or "")
wait(lambda: num() == 2 and idle(), 10, "grid followed by itself")
live.CATCH_UP_S = 0.7
assert page.title.text() == live.seq["name"] != "DemoSeq01", page.title.text()
assert live.hold() is None
assert page.info.text().startswith("Click a note"), page.info.text()
print("ok  #42 watch stuck + MPC on the copy: edits refused meanwhile, the grid + name follow by themselves")
print("ok  #8 / #22 info line cleared with the sequence")


def switch_meanwhile(title, cur):
    mpc._select(1)
    wait(lambda: num() == 1, 10, "switched while the dialog is open")
    return "WRONG"


page._ask_name = switch_meanwhile
page._rename_seq()
settle(0.5)
names = {b[S.NUM_OFF]: bytes(b[S.NAME_OFF:S.NAME_OFF + 16]).split(b"\0")[0] for b in mpc.blocks()}
assert b"WRONG" not in names.values() and "nothing changed" in msgs[-1], (names, msgs[-1])
print("ok  #42 MPC switches while the rename dialog is open: neither sequence gets the name")

live._late = (None, 0.0, 0)                              # a number that never matches: no endless reading
reads = []
live.reader.started.connect(lambda: reads.append(1))
L._on_track = lambda b: None
L.mpc_seq = 77
settle(5.5)
assert len(reads) == 3 and live.hold() is None, (len(reads), live.hold())
del L._on_track
wait(lambda: L.mpc_seq == 1 and live.other_seq() is None and idle(), 5, "back to normal")
print("ok  #42 a number that never matches: 3 reads, then it stops and edits work again")

# ---- 41. solo on an empty track
if not page.all48_btn.isChecked():
    page.all48_btn.click()
wait(lambda: 48 in page.rows and idle(), 10, "all 48 listed")
bit = lambda t: mpc.seq_blk[S.TRACK_OFF + S.TRACK_SIZE * t + 0x29] & S.SOLO_BIT
for off_by in ("S", "button"):
    msgs.clear()
    page.rows[48].solo.click()
    wait(lambda: live._mw is None and live.solo_switch and mpc.solo_switch == 1 and bit(48), 5, "solo 48")
    assert page.rows[48].solo.isChecked() and page.solo_off.isVisible() and "48" in page.solo_off.text()
    assert any("silence" in m for m in msgs), msgs
    (page.rows[48].solo if off_by == "S" else page.solo_off).click()
    wait(lambda: live._mw is None and mpc.solo_switch == 0, 5, f"solo off with {off_by}")
    wait(lambda: not page.solo_off.isVisible() and not page.rows[48].solo.isChecked(), 5, "shown off")
page.rows[1].solo.click()
wait(lambda: live._mw is None and bit(1) and not bit(48), 5, "solo 01 takes over from the empty one")
page.rows[1].solo.click()
wait(lambda: live._mw is None and mpc.solo_switch == 0, 5, "off")
print("ok  #41 solo on empty track 48: lit, 'silence' said, off again with S and with the SOLO button")

# ---- 12 / 25. pad names
page.all48_btn.click()
mpc.add_program("Other_Kit", P.DEFAULT_NOTES)
mpc.add_program("OFF", P.DEFAULT_NOTES)
page.maps.rescan()
wait(lambda: "Other_Kit" in page.maps.index and not page.maps.busy, 10, "programs")
idx = page.maps.index["Other_Kit"]
rec2 = S.TRACK_OFF + S.TRACK_SIZE * 2
page._set_program(2, "Other_Kit", idx)
wait(lambda: live._bw is None and live.seq["tracks"][2]["program"] == "Other_Kit" and idle(), 10, "track 02 = Other_Kit")
wait(lambda: page.maps.note_map("Other_Kit") and not page.maps.busy and idle(), 10, "its pad table")
wait(lambda: any(L.pad_names) and page._prog_names.get("Demo_Kit"), 10, "names of the MPC's program")
page._focus(1)
assert grid.pad_name(0) == L.pad_names[0] == "KICK_01", grid.pad_name(0)
page._focus(2)
assert grid.pad_name(0) == "", grid.pad_name(0)
page._prog_names["Other_Kit"] = [f"OTHER_{i}" for i in range(48)]
assert grid.pad_name(0) == "OTHER_0"
hat = next(n for n in grid.pat.sorted() if n.track == 2)
assert f"OTHER_{hat.pad}" in grid.note_line(hat)
page._focus(None)
assert grid.pad_name(hat.pad) == f"OTHER_{hat.pad}" and grid.pad_name(0) == "KICK_01"
print("ok  #12 / #25 pad names = the highlighted track's own program (unknown: none); All = whose notes are on the pad")

# ---- 26. piano roll
page._focus(1)
page._open_roll(0)
live.read()
wait(lambda: not live.reader.busy, 10, "re-read")
settle(0.2)
assert grid.roll == 0 and grid.focus_track == 1 and {n.track for n in grid.visible_notes()} <= {1}
mpc._select(2)
wait(lambda: num() == 2 and idle(), 10, "on 02")
assert grid.roll is None
mpc._select(1)
wait(lambda: num() == 1 and idle(), 10, "back on 01")
print("ok  #26 piano roll: still track 01 only after a re-read; closed on another sequence")

# ---- 8. info line on another track
page._focus(1)
n1 = next(n for n in grid.pat.sorted() if n.track == 1)
grid.sel = {n1.id}
page._pick_note(n1)
page._focus(2)
assert page.info.text().startswith("Click a note"), page.info.text()
print("ok  #8 info line cleared when another track is highlighted")

# ---- 7 / 33. program menu
m = QMenu()
page._program_menu(m, 1)
texts = [a.text() for a in m.actions()]
assert sum(t.split()[0] == "OFF" for t in texts) == 1, texts
wait(lambda: not page.maps.busy, 10, "rescan done")
before = dict(page.maps.index)
mpc.add_program("Fresh_Kit", P.DEFAULT_NOTES)
page._program_menu(QMenu(), 1)
assert page.maps.index == before                         # the old list stays usable while it reads
wait(lambda: "Fresh_Kit" in page.maps.index and not page.maps.busy, 10, "new program found")
assert page.maps.note_map("Other_Kit") is not None
print("ok  #7 one OFF in the Program menu; #33 a program made since shows up without Read again")

# ---- 37. MIDI file order, 36. Effect Sets onto OFF
root = tempfile.mkdtemp()
real_loc = QStandardPaths.writableLocation
QStandardPaths.writableLocation = staticmethod(lambda _w: root)
try:
    t0 = time.time() - 1000
    for k, rel in enumerate(["OLD/B.MID", "NEW/N2.MID", "OLD/A.MID", "NEW/N1.MID"]):
        f = os.path.join(root, "duncehatOS", rel)
        os.makedirs(os.path.dirname(f), exist_ok=True)
        open(f, "wb").close()
        os.utime(f, (t0 + k, t0 + k))
    assert list(page.midi_files()) == ["NEW/N1.MID", "NEW/N2.MID", "OLD/A.MID", "OLD/B.MID"], list(page.midi_files())
finally:
    QStandardPaths.writableLocation = real_loc
    shutil.rmtree(root, ignore_errors=True)
print("ok  #37 import list: newest folder first, by name inside a folder")
import seqtools as T                                     # noqa: E402
ran, asked = [], []
orig = T.read_midi, T.read_effect_sets, T.run, page._confirm
T.read_midi, T.read_effect_sets, T.run = lambda p: [], lambda p: [(0, 3)], lambda pg, plan: ran.append(plan)
page._confirm = lambda text, title="": (asked.append(text), False)[1]
page._pin_track(20)
wait(lambda: 20 in page.rows and idle(), 10, "track 20 listed")
page.import_midi_file(20, "x.mid")
assert asked and "OFF" in asked[0] and not ran, (asked, ran)
page.import_midi_file(1, "x.mid")
assert len(asked) == 1 and len(ran) == 1
T.read_midi, T.read_effect_sets, T.run, page._confirm = orig
print("ok  #36 Effect Sets onto a track with program OFF: asks first; with a program: just imports")

# ---- 24. double-click add near the next line
grid.snap, grid.swing = 24, 56
assert [grid.add_tick(t) for t in (240, 250, 255, 264, 266, 267, 270)] == [240, 240, 240, 267, 267, 267, 267], \
    [grid.add_tick(t) for t in (240, 250, 255, 264, 266, 267, 270)]
grid.swing = 50
assert [grid.add_tick(t) for t in (0, 12, 17, 18, 23, 24, 30)] == [0, 0, 0, 24, 24, 24, 24]
print("ok  #24 double-click 3 ticks before a (swung) line = that line; mid-cell = the cell you clicked")

# ---- 16. number boxes
for box, typed, want in ((SpinBox(), "60", 30), (SpinBox(), "12", 12), (DoubleSpinBox(), "999", 300.0),
                         (DoubleSpinBox(), "92.5", 92.5)):
    box.setRange(*((0, 30) if isinstance(box, SpinBox) else (20, 300)))
    box.setSuffix(" x")
    box.setKeyboardTracking(False)
    got = []
    box.valueChanged.connect(got.append)
    box.show()
    box.lineEdit().selectAll()
    QTest.keyClicks(box.lineEdit(), typed)
    assert box.lineEdit().text().startswith(typed), (typed, box.lineEdit().text())
    QTest.keyClick(box.lineEdit(), Qt.Key_Return)
    assert box.value() == want and got == [want], (typed, box.value(), got)
print("ok  #16 60 in a box up to 30 = 30 (one change, on Enter), normal numbers as typed")

# ---- 3. recording found: nothing goes out after that LED reading
kinds = []
real_req = L._req
L._req = lambda kind, args, tag=None, *a, **k: (kinds.append(tag), real_req(kind, args, tag, *a, **k))[1]
mpc.playing = mpc.rec = True
wait(lambda: L.recording, 5, "app sees REC")
settle(0.1)
kinds.clear()
settle(1.0)
assert "track" not in kinds and "nextseq" not in kinds, kinds
mpc.playing = mpc.rec = False
L.tap("STOP")
wait(lambda: not L.recording, 8, "REC off")
order = []
L._req = lambda kind, args, tag=None, *a, **k: (order.append(tag) if tag in ("leds", "track") else None,
                                                real_req(kind, args, tag, *a, **k))[1]
settle(1.6)
assert order[:1] == ["leds"] and all(b != a for a, b in zip(order, order[1:])), order     # leds, track, leds, …
L._req = real_req
print("ok  #3 the sequence / track read waits for the LED reading (REC on = it doesn't go out)")

# ---- 30-32. the MPC writes to the card and doesn't answer
from duncehat import MainWindow                          # noqa: E402
status = []
L.status.connect(lambda t, s: status.append((t, s)))
codes = lambda a, b: [ord(c) for c in a.ljust(16) + b.ljust(16)]
real_recv = mpc.receive
mpc.receive = lambda raw: None                            # deaf
real_tick, mpc.tick = mpc.tick, lambda: None
settle(0.3)
L._on_message({"type": "display", "codes": codes("Autoload folder", "exists! Replace?"), "cursor": -1})
wait(lambda: L.lost, 8, "link lost")
assert status[-1] == ("the MPC is saving to the card…", "wait"), status[-1]
sent = []
L.sent.connect(sent.append)
msgs.clear()
page.select_on_mpc(3)
page._mute_clicked(1, True)
page._seq_picked(2)
settle(0.3)
assert not sent and sum("saving to the card" in m for m in msgs) >= 3, (sent, msgs)
win = MainWindow(demo=True)
win.link.stop()
banner = lambda: win.wipe_banner.text()
win.link.lost, win.link.on_save_page = True, True
win._show_wipe_banner()
assert "saving to the card" in banner() and "Clear memory" not in banner() and "MIDISCR" not in banner()
win.link.on_save_page = False
win._show_wipe_banner()
assert "stopped answering" in banner()
win.link.lost = False
win._show_wipe_banner()
assert win.wipe_banner.isHidden()
mpc.receive, mpc.tick = real_recv, real_tick
wait(lambda: not L.lost, 8, "back")
assert status[-1][1] == "ok" and "link up" in status[-1][0], status[-1]
print("ok  #30-32 silent on a SAVE page: 'saving', clicks held back with the reason, 'link up' again afterwards")

win.close()
L.stop()
print("ALL OK")
