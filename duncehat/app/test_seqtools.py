"""
test_seqtools.py - the SEQ EDIT tools (seqtools.py) end to end: the real main window (--demo, virtual MPC, offscreen),
LIVE EDIT on. For every tool: plan -> run on the SEQ + TRACK page ->

    - the virtual MPC's whole sequence block, byte for byte, = the block before with ONLY the plan's change applied
      (worked out here from the bytes, independently of LiveSeq: in-place field changes, or NOTE_DEL / NOTE_ADD /
      NOTE_MOVE with the MPC's own rule 'a new tick goes after the events with the same tick')
    - what the tool should do (velocities, lengths, ticks, pads, how many notes) checked on the parsed result
    - exactly ONE journal entry (LiveSeq.journaled) and ONE new live row in HISTORY
    - Ctrl+Z = the bytes from before, Ctrl+Y = after (and one more Ctrl+Z, so every tool starts from the demo)
Refusals write nothing and say why: empty selection, LIVE EDIT off, recording, playing (add / del / move tools),
past the end, a collision, nothing to change, a plan gone stale.

    QT_QPA_PLATFORM=offscreen python3 test_seqtools.py
"""
import os
import struct
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
import link as LK
import seqread as S

app = QApplication(sys.argv)
made = []                                   # the virtual MPC the link creates in its worker thread
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport

from duncehat import MainWindow             # noqa: E402  (after the spy)
from theme import STYLESHEET                # noqa: E402
import seqtools as T                        # noqa: E402


def wait(cond, secs=15.0, what=""):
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


app.setStyleSheet(STYLESHEET)
win = MainWindow(demo=True)
win.resize(1600, 1000)
win.show()
win.set_mode(1)
page, hist = win.seqpage, win.project.history
live, grid, L = page.live, page.grid, win.link
wait(lambda: made and L.connected and live.seq is not None, 20, "sequence read")
mpc = made[-1]
wait(lambda: L.version >= 13, 15, "MIDI Screen version")
page._set_live(True)
said, journal = [], []
hist.message.connect(said.append)
page.message.connect(said.append)
live.journaled.connect(journal.append)
settle(0.5)
note_for, pad_of = page._note_for, T.pad_of_for(page)


# ---------------------------------------------------------------- helpers
def idle():
    return (not hist.busy and not grid.busy and not live._busy_writing() and not live.reader.busy
            and live.seq is not None)


def quiet(secs=0.2):
    wait(idle, 20, "idle")
    settle(secs)
    wait(idle, 20, "idle again")


def blk():
    return bytes(mpc.seq_blk)


def events(b):
    n = (len(b) - S.EV_OFF) // S.EV_SIZE
    return [bytes(b[S.EV_OFF + S.EV_SIZE * i:S.EV_OFF + S.EV_SIZE * (i + 1)]) for i in range(n)]


def tick_of(e):
    return struct.unpack_from("<I", e)[0]


def put(e, field, v):
    off, size = S.EV_FIELDS[field]
    e = bytearray(e)
    e[off:off + size] = int(v).to_bytes(size, "little")
    return bytes(e)


def expected(b0, plan):
    """The block the MPC should hold after `plan`, from the bytes before (b0) and the plan alone."""
    evs = events(b0)
    head = bytearray(b0[:S.EV_OFF])
    if plan["writer"] == "notes":
        for n, ch in plan["edits"]:
            for f, v in ch.items():
                evs[n["idx"]] = put(evs[n["idx"]], f, v)
        return bytes(head) + b"".join(evs)
    # NOTE_DEL / NOTE_ADD / NOTE_MOVE, in the plan's order. Notes are followed by their idx at plan time: keep a
    # tag per event so the shifting numbers don't matter
    tagged = [(i, e) for i, e in enumerate(evs)]
    end_ev = tagged.pop()                                   # the 0x7FFFFFFF end marker stays last

    def place(t):
        j = 0
        while j < len(tagged) and tick_of(tagged[j][1]) <= t:
            j += 1
        return j

    def find(n):
        return next(k for k, (i, _e) in enumerate(tagged) if i == n["idx"])
    for op in plan["ops"]:
        if op["op"] == "add":
            e = S.event_bytes(op["tick"], op["track"], op["note"], op["vel"], op["len"], op.get("level", 0))
            tagged.insert(place(op["tick"]), (None, e))
        elif op["op"] == "del":
            tagged.pop(find(op["n"]))
        else:
            i, e = tagged.pop(find(op["n"]))
            if op.get("note") is not None:
                e = put(e, "note", op["note"])
            tagged.insert(place(op["tick"]), (i, put(e, "tick", op["tick"])))
    out = bytes(head) + b"".join(e for _i, e in tagged) + end_ev[1]
    out = bytearray(out)
    struct.pack_into("<I", out, 0, len(out))                # block size
    return bytes(out)


def parsed(b=None):
    return S.parse_events((b or blk())[S.EV_OFF:])[0]


def rows():
    return [e for e in hist.entries if e.kind == "live"]


def notes(track=None, pad=None, lo=None, hi=None):
    """LiveSeq's note dicts (the tools' input)."""
    return [n for n in live.seq["notes"] if (track is None or n["track"] == track)
            and (pad is None or pad_of(n) == pad) and (lo is None or n["tick"] >= lo) and (hi is None or n["tick"] <= hi)]


def in_sync(what):
    keys = ("tick", "track", "note", "vel", "len", "idx")
    mine = sorted(({k: n[k] for k in keys} for n in live.seq["notes"]), key=lambda n: n["idx"])
    fresh = [{k: n[k] for k in keys} for n in parsed()]
    assert mine == fresh, (what, [(a, c) for a, c in zip(mine, fresh) if a != c][:3], len(mine), len(fresh))


def key(k, mods=Qt.ControlModifier):
    grid.setFocus()
    QTest.keyClick(grid, k, mods)


def same_but_order(a, b):
    """Equal except events with the very same tick in another order (an undo that puts notes back with NOTE_ADD:
    the MPC puts them after the others at that tick, see test_undo_e2e)."""
    if a[:S.EV_OFF] != b[:S.EV_OFF] or len(a) != len(b):
        return False
    ea, eb = events(a), events(b)
    return [tick_of(e) for e in ea] == [tick_of(e) for e in eb] and sorted(ea) == sorted(eb)


ORDER_ONLY = []


def tool(what, make, check=None, expect_label=None):
    """Plan (right now, from the current copy), run, compare the bytes, one journal entry + one row, undo / redo /
    undo. make() -> plan. check(before notes, after notes, plan) = the tool's own meaning."""
    quiet()
    plan = make()
    assert isinstance(plan, dict), (what, plan)
    b0, n0, old, j0 = blk(), parsed(), set(map(id, rows())), len(journal)
    alive = rows()      # keep the old rows referenced: an undone row dropped by this new edit must not hand its id()
    #                     to the new row (the 'new row' check below goes by id; Claude 2026-12-27, seen with import)
    want = expected(b0, plan)
    assert T.run(page, plan) is None, (what, said[-1:])
    wait(lambda: sum(id(x) not in old for x in rows()) == 1, 15, f"{what}: row in HISTORY")
    quiet()
    b1 = blk()
    assert b1 == want, (what, "bytes", [(i, a.hex(), c.hex()) for i, (a, c) in enumerate(zip(events(b1),
                                                                                             events(want))) if a != c][:4])
    assert len(journal) - j0 == 1, (what, [j["label"] for j in journal[j0:]])
    e = rows()[-1]
    assert sum(id(x) not in old for x in rows()) == 1 and e.applied and not e.broken, what
    assert e.label == plan["label"], (e.label, plan["label"])
    if expect_label:
        assert e.label == expect_label, (what, e.label)
    in_sync(what)
    if check:
        check(n0, parsed(), plan)
    # undo / redo / undo again (back to the start for the next tool)
    order = ""
    for k, goal, word in ((Qt.Key_Z, b0, "undo"), (Qt.Key_Y, b1, "redo"), (Qt.Key_Z, b0, "undo")):
        key(k)
        wait(lambda: e.applied == (word == "redo") and not hist.busy, 20, f"{what}: {word}")
        quiet()
        now = blk()
        if now != goal:
            assert same_but_order(now, goal), (what, word, said[-3:])
            order = " (same-tick order differs after the undo's NOTE_ADD)"
            if what not in ORDER_ONLY:
                ORDER_ONLY.append(what)
        in_sync(f"{what} ({word})")
    assert len(journal) - j0 == 1, (what, "undo / redo journaled", [j["label"] for j in journal[j0:]])
    print(f"ok  {what}: {e.label!r} · only the intended bytes · 1 journal entry · Ctrl+Z / Ctrl+Y / Ctrl+Z{order}")
    return plan


def refused(what, make, word):
    """A refusal: from the plan (a str) or from run; nothing written, no row, no journal entry, and it says why."""
    quiet()
    b0, r0, j0 = blk(), len(rows()), len(journal)
    plan = make()
    why = plan if isinstance(plan, str) else T.run(page, plan)
    assert isinstance(why, str) and word.lower() in why.lower(), (what, why)
    settle(0.3)
    assert blk() == b0 and len(rows()) == r0 and len(journal) == j0, what
    print(f"ok  refused: {what}: {why!r}")


def by_key(ns):
    return {(n["track"], n["note"], n["tick"]): n for n in ns}


# ---------------------------------------------------------------- 1. velocity
hats = lambda: notes(2)


def vel_check(mode, value):
    def check(n0, n1, plan):
        old = {(n["track"], n["tick"]): n["vel"] for n in n0 if n["track"] == 2}
        for n in n1:
            if n["track"] == 2:
                assert n["vel"] == max(1, min(127, T.apply_mode(old[(2, n["tick"])], mode, value))), n
        assert sum(n["track"] == 2 for n in n1) == 16
    return check


tool("velocity +20 (clamped at 127)", lambda: T.plan_velocity(live, hats(), "add", 20), vel_check("add", 20),
     "Velocity +20 · 16 notes on the MPC")
tool("velocity −100 (clamped at 1)", lambda: T.plan_velocity(live, hats(), "sub", 100), vel_check("sub", 100))
tool("velocity ×50%", lambda: T.plan_velocity(live, hats(), "mul", 50), vel_check("mul", 50))
tool("velocity = 99", lambda: T.plan_velocity(live, notes(1), "set", 99),
     lambda n0, n1, p: all(n["vel"] == 99 for n in n1 if n["track"] == 1) or 1 / 0)

# ---------------------------------------------------------------- 2. length
tool("length +10", lambda: T.plan_length(live, notes(1), "add", 10),
     lambda n0, n1, p: all(n["len"] == 50 for n in n1 if n["track"] == 1) or 1 / 0, "Length +10 · 8 notes on the MPC")
tool("length ×50%", lambda: T.plan_length(live, hats(), "mul", 50),
     lambda n0, n1, p: all(n["len"] == 9 for n in n1 if n["track"] == 2) or 1 / 0)
# track 4: one long note at 288; set 1000 -> not past the end of the 2 bars (768 - 288 = 480)
tool("length = 1000 (clamped to the end)", lambda: T.plan_length(live, notes(4), "set", 1000),
     lambda n0, n1, p: [n["len"] for n in n1 if n["track"] == 4] == [768 - 288] or 1 / 0)
tool("length −500 (at least 1)", lambda: T.plan_length(live, notes(4), "sub", 500),
     lambda n0, n1, p: [n["len"] for n in n1 if n["track"] == 4] == [1] or 1 / 0)

# ---------------------------------------------------------------- 3. timing shift
# one tune note of track 3 at tick 32: between its neighbours (0 and 51) -> in place (POKE of the tick)
p = tool("shift +12, in place", lambda: T.plan_shift(live, notes(3, lo=32, hi=32), 12),
         lambda n0, n1, p: any(n["track"] == 3 and n["tick"] == 44 for n in n1) or 1 / 0)
assert p["writer"] == "notes", p["writer"]


def shift_check(d):
    def check(n0, n1, p):
        a = sorted(n["tick"] + d for n in n0 if n["track"] == 1)
        assert sorted(n["tick"] for n in n1 if n["track"] == 1) == a
        assert sorted((n["tick"], n["note"], n["vel"]) for n in n1 if n["track"] != 1) == \
            sorted((n["tick"], n["note"], n["vel"]) for n in n0 if n["track"] != 1)
    return check


# all of track 1 +12: the kick at 0 passes the hat at 0 -> NOTE_MOVE (the MPC reorders)
p = tool("shift +12, past other events (NOTE_MOVE)", lambda: T.plan_shift(live, notes(1), 12), shift_check(12),
         "Shift +12 ticks · 8 notes on the MPC")
assert p["writer"] == "struct" and {o["op"] for o in p["ops"]} == {"move"}
tool("shift −5 (NOTE_MOVE)", lambda: T.plan_shift(live, notes(1, lo=96), -5), lambda n0, n1, p: None)

# ---------------------------------------------------------------- 4. transpose pad -> pad
p = tool("transpose pad A03 -> A05", lambda: T.plan_transpose(live, notes(2), 2, 4, note_for, pad_of),
         lambda n0, n1, p: (all(pad_of(n) == 4 for n in n1 if n["track"] == 2)
                            and sorted(n["tick"] for n in n1 if n["track"] == 2) ==
                            sorted(n["tick"] for n in n0 if n["track"] == 2)) or 1 / 0,
         "Pad A03 → A05 · 16 notes on the MPC")
assert p["writer"] == "notes"

# ---------------------------------------------------------------- 5. fill
# track 2 pad A03 bar 1, every 1/16: 16 spots, the hats at 0, 96, 192, 288 are there already -> 12 new notes
p = tool("fill 1/16", lambda: T.plan_fill(live, 2, 2, 0, 384, 24, 77, 12, note_for),
         lambda n0, n1, p: (sorted(n["tick"] for n in n1 if n["track"] == 2 and n["tick"] < 384 and n["vel"] == 77)
                            == [t for t in range(0, 384, 24) if t % 96] and len(n1) == len(n0) + 12) or 1 / 0,
         "Fill 1/16 · Track 02 pad A03 · 12 notes")
assert p["skipped"] == 4
# a 1/4 fill on track 4 (one long note at 288, pad A11) over the whole sequence, length 200: shortened at the end
tool("fill 1/4 (lengths cut at the end)", lambda: T.plan_fill(live, 4, 10, 0, 10 ** 6, 96, 100, 200, note_for),
     lambda n0, n1, p: ([n["len"] for n in n1 if n["track"] == 4 and n["tick"] == 672] == [96]
                        and sum(n["track"] == 4 for n in n1) == 8) or 1 / 0)

# ---------------------------------------------------------------- 5b. import a MIDI file
# a file at 480 PPQ (-> the MPC's 96): 20 32nds in bar 1 on track 2 over 4 pads, plus one note past the end and one
# exact copy of the hat already at tick 0 on track 2 -> 20 new notes, 2 left out; velocities kept
import tempfile
import mido
mid_path = os.path.join(tempfile.mkdtemp(), "BRK.MID")
mf = mido.MidiFile(ticks_per_beat=480)
mt = mido.MidiTrack()
mf.tracks.append(mt)
want_hits = [(1 + k) * 60 for k in range(20)]           # ticks at 480 PPQ: 60 = a 32nd (12 at 96)
evs_ = [(t, note_for(2, k % 4), 30 + k * 4) for k, t in enumerate(want_hits)]
evs_ += [(0, note_for(2, 2), 77), (10 ** 6, note_for(2, 0), 100)]
msgs_ = sorted([(t, 1, mido.Message("note_on", note=n, velocity=v)) for t, n, v in evs_] +
               [(t + 30, 0, mido.Message("note_off", note=n, velocity=0)) for t, n, v in evs_], key=lambda m: (m[0], m[1]))
now_ = 0
for t, _, m in msgs_:
    mt.append(m.copy(time=t - now_))
    now_ = t
mf.save(mid_path)
hits_ = T.read_midi(mid_path)
assert [h[0] for h in hits_ if h[0] < 10 ** 5][:3] == [0, 12, 24] and hits_[1][3] == 6, hits_[:3]
p = tool("import MIDI (480 PPQ -> 96)", lambda: T.plan_import(live, 2, hits_, "BRK.MID"),
         lambda n0, n1, p: (len(n1) == len(n0) + 20 and
                            sorted(set((n["track"], n["tick"], n["vel"]) for n in n1) -
                                   set((n["track"], n["tick"], n["vel"]) for n in n0))
                            == [(2, 12 * (k + 1), 30 + k * 4) for k in range(20)]) or 1 / 0,
         "Import BRK.MID · Track 02 · 20 notes")
assert p["skipped"] == 2
# pitch: bend range 48 set on channel 0 -> bends become the notes' tune; channel 1 bends without a range -> ignored
mf = mido.MidiFile(ticks_per_beat=96)
mt = mido.MidiTrack()
mf.tracks.append(mt)
for c_, v_ in ((101, 0), (100, 0), (6, 48)):
    mt.append(mido.Message("control_change", control=c_, value=v_))
want_st = [0, -3, -7.5, 5, -12]
for st_ in want_st:
    mt.append(mido.Message("pitchwheel", pitch=int(round(st_ / 48 * 8192))))
    mt.append(mido.Message("note_on", note=note_for(2, 1), velocity=90))
    mt.append(mido.Message("note_off", note=note_for(2, 1), velocity=0, time=6))
mt.append(mido.Message("pitchwheel", channel=1, pitch=4000))
mt.append(mido.Message("note_on", channel=1, note=note_for(2, 1), velocity=90))
mt.append(mido.Message("note_off", channel=1, note=note_for(2, 1), velocity=0, time=6))
bend_path = os.path.join(os.path.dirname(mid_path), "BEND.MID")
mf.save(bend_path)
bent_ = T.read_midi(bend_path)
assert [h[4] for h in bent_] == want_st + [0], bent_
pl_ = T.plan_import(live, 2, [(h[0] + 3,) + h[1:] for h in bent_], "BEND.MID")
assert isinstance(pl_, dict) and [S.tune_of(o["level"]) for o in pl_["ops"]] == want_st + [0], pl_
print("ok  import MIDI: pitch bend with a range = the note's tune, without one = ignored")
# Effect Set events: markers "Effect set N" -> type 0x82 events with the set number, no notes in the app's list
mf = mido.MidiFile(ticks_per_beat=96)
mt = mido.MidiTrack()
mf.tracks.append(mt)
for dt_, text_ in ((0, "Effect set 3"), (90, "Effect set 20"), (6, "verse")):
    mt.append(mido.MetaMessage("marker", text=text_, time=dt_))
sets_path = os.path.join(os.path.dirname(mid_path), "SETS.MID")
mf.save(sets_path)
sets_ = T.read_effect_sets(sets_path)
assert sets_ == [(0, 3), (90, 20)] and T.read_midi(sets_path) == [], sets_
pl_ = T.plan_import(live, 2, [], "SETS.MID", sets_)
assert [o["raw"].hex() for o in pl_["ops"]] == ["000000000282" + "03" + "00" * 9, "5a0000000282" + "14" + "00" * 9], pl_
assert "2 Effect Set events" in pl_["label"], pl_["label"]
assert "doesn't exist" in T.plan_import(live, 2, [], "SETS.MID", [(0, 37)])
ref_ = [S.effect_set_bytes(5, 32, 7).hex()]
assert ref_ == ["050000002082" + "07" + "00" * 9], ref_
print("ok  import MIDI: markers 'Effect set N' = Effect Set events (0x82, 1..20 only)")
refused("import onto a track without notes", lambda: T.plan_import(live, 40, hits_, "BRK.MID"), "no notes yet")
refused("import an empty file", lambda: T.plan_import(live, 2, [], "EMPTY.MID"), "no notes in it")

# ---------------------------------------------------------------- 6. double / halve
# kick 0 + snare 96 of track 1 -> 0 and 192 (passes events: NOTE_DEL + NOTE_ADD pairs), lengths 40 -> 80
p = tool("double (2 notes, reorder)", lambda: T.plan_stretch(live, notes(1, hi=96), 2, pad_of),
         lambda n0, n1, p: sorted((n["tick"], n["len"]) for n in n1 if n["track"] == 1 and n["len"] == 80)
         == [(0, 80), (192, 80)] or 1 / 0, "Double · 2 notes on the MPC")
assert [o["op"] for o in p["ops"]] == ["del", "add", "del", "add"], p["ops"]
# track 4's single note: only its length halves (in place)
p = tool("halve (1 note: length only, in place)", lambda: T.plan_stretch(live, notes(4), 0.5, pad_of),
         lambda n0, n1, p: [n["len"] for n in n1 if n["track"] == 4] == [150] or 1 / 0)
assert p["writer"] == "notes"
# tune notes of track 3 at 32, 64, 96 -> 32, 48, 64 (lengths 24 -> 12)
tool("halve (3 notes, reorder)", lambda: T.plan_stretch(live, notes(3, lo=32, hi=96), 0.5, pad_of),
     lambda n0, n1, p: sorted((n["tick"], n["len"], n["level"]) for n in n1 if n["track"] == 3 and n["len"] == 12)
     == sorted((t, 12, lv) for t, lv in zip((32, 48, 64), sorted(m["level"] for m in n0 if m["track"] == 3
                                                                   and 32 <= m["tick"] <= 96))) or 1 / 0)

# ---------------------------------------------------------------- 7. erase
tool("erase by pad (A01 on track 1)", lambda: T.plan_erase(live, track=1, pad=0, pad_of=pad_of),
     lambda n0, n1, p: (not any(n["track"] == 1 and pad_of(n) == 0 for n in n1) and len(n1) == len(n0) - 4) or 1 / 0,
     "Erase · Track 01 pad A01 · 4 notes")
tool("erase by track (03)", lambda: T.plan_erase(live, track=3),
     lambda n0, n1, p: (not any(n["track"] == 3 for n in n1) and len(n1) == len(n0) - 12) or 1 / 0,
     "Erase · Track 03 · 12 notes")
tool("erase a time range (bar 2)", lambda: T.plan_erase(live, first=384, last=767),
     lambda n0, n1, p: (all(n["tick"] < 384 for n in n1) and len(n1) == sum(n["tick"] < 384 for n in n0)) or 1 / 0,
     "Erase · 2.1.00–2.4.95 · 12 notes")
# the grid's selection (seqtools.selection) -> erase just those
quiet()
page._focus(None)                                   # (a Fill highlights its track: pick from all)
sel = [n for n in grid.pat.notes.values() if n.track == 2 and grid.pickable(n)][:3]
assert len(sel) == 3, "3 pickable notes on track 2"
grid.sel = {n.id for n in sel}
assert sorted(n["idx"] for n in T.selection(page)) == sorted(n.ev for n in sel)
tool("erase the selection", lambda: T.plan_erase(live, T.selection(page)),
     lambda n0, n1, p: len(n1) == len(n0) - 3 or 1 / 0, "Erase · 3 notes")
grid.sel = set()

# ---------------------------------------------------------------- refusals: nothing written, a reason
refused("empty selection (velocity)", lambda: T.plan_velocity(live, [], "add", 10), "no notes selected")
refused("empty selection (shift)", lambda: T.plan_shift(live, [], 5), "no notes selected")
refused("empty selection (double)", lambda: T.plan_stretch(live, [], 2), "no notes selected")
refused("nothing changes (velocity = what it is)", lambda: T.plan_velocity(live, notes(1, lo=0, hi=0), "set",
                                                                           notes(1, lo=0, hi=0)[0]["vel"]), "nothing")
refused("shift past the end", lambda: T.plan_shift(live, notes(2), 90), "past the end")
refused("shift before the start", lambda: T.plan_shift(live, notes(1), -1), "before the start")
refused("shift more than 96", lambda: T.plan_shift(live, notes(1, lo=96), 97), "at most 96")
refused("double past the end", lambda: T.plan_stretch(live, notes(1), 2, pad_of), "past the end")
# kick 0, snare 96, kick 192 doubled: the kick at 192 lands on bar 2's kick at 384
refused("double onto another note", lambda: T.plan_stretch(live, notes(1, hi=192), 2, pad_of), "exactly on")
refused("fill where every spot has a note", lambda: T.plan_fill(live, 1, 0, 0, 384, 192, 90, 10, note_for),
        "nothing to add")
refused("fill on a track without notes", lambda: T.plan_fill(live, 40, 0, 0, 384, 24, 90, 10, note_for),
        "no notes yet")
refused("erase: nothing there", lambda: T.plan_erase(live, track=1, first=700, last=767), "no notes on Track 01 · 2.4.28")
refused("transpose: no notes on that pad", lambda: T.plan_transpose(live, notes(1), 5, 6, note_for, pad_of),
        "no selected notes on pad A06")

page._set_live(False)
refused("LIVE EDIT off (velocity)", lambda: T.plan_velocity(live, notes(1), "add", 5), "LIVE EDIT is off")
refused("LIVE EDIT off (erase)", lambda: T.plan_erase(live, track=1), "LIVE EDIT is off")
page._set_live(True)


def recording(make):
    """L.rec set right before the run (the LED poll puts it back while refused() waits for a quiet link)."""
    def go():
        L.rec = True
        return make()
    return go


refused("recording (length)", recording(lambda: T.plan_length(live, notes(1), "add", 5)), "recording")
L.rec = False
refused("recording (fill)", recording(lambda: T.plan_fill(live, 2, 2, 0, 384, 24, 77, 12, note_for)), "recording")
L.rec = False
L.playing = mpc.playing = True                     # (both: the LED poll would otherwise put it back)
refused("playing (erase)", lambda: T.plan_erase(live, track=3), "stop the MPC")
refused("playing (fill)", lambda: T.plan_fill(live, 2, 2, 0, 384, 24, 77, 12, note_for), "stop the MPC")
refused("playing (shift past others)", lambda: T.plan_shift(live, notes(1), 12), "stop the MPC")
L.playing = mpc.playing = False

# a plan whose notes went away meanwhile (made before another edit removed one of them): refused, nothing written
quiet()
stale = T.plan_velocity(live, notes(3), "sub", 1)
plan = T.plan_erase(live, notes(3, lo=0, hi=0))
assert T.run(page, plan) is None
wait(lambda: rows() and rows()[-1].label == plan["label"], 15, "erase for the stale test")
refused("plan gone stale", lambda: stale, "changed since")
key(Qt.Key_Z)
wait(lambda: not rows()[-1].applied and not hist.busy, 20, "undo of the stale test's erase")
quiet()

# busy: a second run while the first one writes
quiet()
b0 = blk()
p1, p2 = T.plan_velocity(live, notes(1), "add", 3), T.plan_length(live, notes(2), "add", 3)
assert T.run(page, p1) is None
why = T.run(page, p2)
assert isinstance(why, str) and "busy" in why.lower(), why
wait(lambda: rows()[-1].label == p1["label"], 15, "first job")
quiet()
assert all(n["len"] == 18 for n in parsed() if n["track"] == 2)        # the second one never wrote
print(f"ok  refused: a second tool while the first writes: {why!r}")

# the note menu's Tools submenu (wiring in seqtrack.py): the tools are there, greyed with the reason when they can't
# run, and a click on one runs it (dialogs answered by stand-ins)
from PySide6.QtWidgets import QInputDialog
quiet()
shown = []
grid._popup = lambda m, at: shown.append(m)


def tools_menu():
    gn = next(n for n in grid.visible_notes() if n.ev is not None and grid.pickable(n))
    grid.note_menu([gn], None)
    return next(a.menu() for a in shown[-1].actions() if a.menu() and a.text() == "Tools")


page._focus(1)
settle(0.2)
tm = tools_menu()
items = {a.text(): a for a in tm.actions() if a.text()}
for word in ("Velocity of", "Length of", "Shift timing", "to another pad", "Double the timing", "Halve the timing",
             "Fill pad", "Erase"):
    assert any(word in t for t in items), (word, list(items))
assert all(a.isEnabled() for a in items.values()), [t for t, a in items.items() if not a.isEnabled()]
page._set_live(False)
settle(0.1)
tm = tools_menu()
assert not any(a.isEnabled() for a in tm.actions() if a.text()), "LIVE EDIT off: every tool greyed"
page._set_live(True)
settle(0.1)
real_item, real_int = QInputDialog.getItem, QInputDialog.getInt
QInputDialog.getItem = staticmethod(lambda parent, title, label, opts, cur=0, ed=False: (opts[0], True))  # "+ add"
QInputDialog.getInt = staticmethod(lambda parent, title, label, start=0, lo=0, hi=0, *a: (10, True))
try:
    quiet()
    old_rows = set(map(id, rows()))
    tm = tools_menu()
    next(a for a in tm.actions() if a.text().startswith("Velocity of")).trigger()
    wait(lambda: any(id(x) not in old_rows for x in rows()), 15, "Tools > Velocity row")
    new_row = rows()[-1]
    assert new_row.label.startswith("Velocity +10"), new_row.label
    quiet()
    key(Qt.Key_Z)
    wait(lambda: not new_row.applied and not hist.busy, 20, "undo of the menu's velocity")
    # the MPC switches sequence while a Tools dialog is open: nothing written, it says why (review 2026-12-25)
    quiet()
    b_before, j_before = blk(), len(journal)
    tm = tools_menu()

    def switch_then_pick(parent, title, label, opts, cur=0, ed=False):
        page.live.seq = dict(page.live.seq)              # stands in for the read of another sequence (new dict)
        return opts[2], True                             # "every note of track …"
    QInputDialog.getItem = staticmethod(switch_then_pick)
    next(a for a in tm.actions() if a.text() == "Erase…").trigger()
    settle(0.3)
    assert blk() == b_before and len(journal) == j_before, "erased on another sequence"
    assert any("sequence changed while the dialog was open" in m for m in said[-3:]), said[-3:]
    live.read()                                          # back to the real copy
    wait(lambda: idle(), 20, "read again")
finally:
    QInputDialog.getItem, QInputDialog.getInt = real_item, real_int
print(f"ok  note menu > Tools: {len(items)} tools, all greyed with LIVE EDIT off, a click runs one "
      f"({new_row.label!r}, undone); a sequence switch during the dialog = nothing written")

print(f"\nsame-tick order differed after an undo (accepted, see test_undo_e2e): {ORDER_ONLY or 'never'}")
win.close()                                          # stops the link thread (else Windows crashes on exit)
settle(0.2)
print("\nALL OK")
