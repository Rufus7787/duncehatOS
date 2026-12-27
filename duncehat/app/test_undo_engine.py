"""
test_undo_engine.py - undo.LiveUndo (undo / redo of live edits) against the VIRTUAL MPC (no hardware, no window).

    python test_undo_engine.py

Every check makes a change through LiveSeq's own writers, builds the journal entry by hand from the virtual MPC's
memory before / after (the record format of patches/CONTRACT.md), then undoes it, redoes it and undoes it again,
comparing the MPC's sequence memory byte for byte with the original each time (and the app's copy with a fresh read):
    1. velocity   2. length   3. add a note   4. remove a note with odd 'unknown' bytes (they come back exactly)
    5. a move past other events   6. a 3-note remove on three tracks   7. tempo (header bytes)
    8. a track rename (track record: the app's track name follows)   9. mute   10. solo + solo switch
    11. Timing Correct   12. Fix Tempo style write in ANOTHER sequence's header (write_abs)
    13. refused: another sequence selected, LIVE EDIT off, recording, playing (add / remove / move) -- but a
        velocity undo works while the MPC plays
    14. a note changed behind the app's back: stops, nothing more written; not found at all: stops with a clear text;
        a second step that fails after the first one wrote: done(False, ..., changed=True)
    15. two identical stacked notes: remove both, undo -> both back, redo -> both gone
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
import link as LK
import protocol as P
import seqread as S

app = QApplication(sys.argv)

made = []                                   # keep a handle on the virtual MPC the link creates in its worker thread
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport

from seqtrack import LiveSeq                 # noqa: E402
from undo import LiveUndo                    # noqa: E402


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
live = LiveSeq(L)                            # the engine alone (active = False: no watch, the test reads by hand)
msgs = []
live.message.connect(msgs.append)
L.start()
wait(lambda: made and L.connected, what="link up")
mpc = made[0]
wait(lambda: L.version, 10, "MIDI Screen version")
assert L.track_ops, L.version


def read():
    gen = live.reader.gen
    live.read()
    wait(lambda: live.reader.gen != gen and not live.reader.busy, 20, "sequence read")
    settle(0.05)


read()
L.peek(P.TC_WORD, 2, "seqw:tc")             # what the watch does every few seconds
wait(lambda: live.tc_word is not None, 5, "Timing Correct read")
L.allow_writes = True
undo = LiveUndo(live)


def blk():
    return bytes(mpc.seq_blk)


def ev(idx):
    o = S.EV_OFF + S.EV_SIZE * idx
    return bytes(mpc.seq_blk[o:o + S.EV_SIZE])


def note(**kw):
    return next(n for n in live.seq["notes"] if all(n[k] == v for k, v in kw.items()))


def cur():
    return {"num": live.seq["head_raw"][S.NUM_OFF], "name": live.seq["name"]}


def entry(label, *recs, seq=True):
    return {"label": label, "seq": cur() if seq else None, "recs": list(recs), "partial": False}


def in_sync(what):
    """The app's copy of the sequence = what a fresh parse of the MPC's memory gives."""
    b = blk()
    notes, _ = S.parse_events(b[S.EV_OFF:])
    keys = ("tick", "track", "note", "vel", "len", "level", "idx")
    mine = sorted(({k: n[k] for k in keys} for n in live.seq["notes"]), key=lambda n: n["idx"])
    assert mine == [{k: n[k] for k in keys} for n in notes], (what, len(mine), len(notes))
    assert live.seq["ticks"] == S.event_ticks(b[S.EV_OFF:]), what
    assert live.seq["head_raw"][:4] == b[:4], (what, "block size")


def job(start, what):
    """Start a LiveSeq write (start(done) -> bool), wait until it's over. Returns the done() arguments."""
    res = []
    assert start(lambda *a: res.append(a)), what
    wait(lambda: res and not live._busy_writing(), 10, what)
    settle(0.05)
    return res[0]


def run(e, direction):
    """Undo / redo e, wait for done. -> (ok, text, changed); done is called exactly once."""
    res = []
    assert undo.why_not(e, direction) is None, undo.why_not(e, direction)
    assert undo.run(e, direction, lambda *a: res.append(a))
    assert undo.busy()          # (live.replaying is only True while a step STARTS its LiveSeq job: undo._write)
    wait(lambda: res, 15, f"{direction} {e['label']}")
    settle(0.1)
    assert len(res) == 1, res
    assert not undo.busy() and not getattr(live, "replaying", False)
    assert not live._busy_writing() and not live.reader.busy
    return res[0]


def round_trip(e, orig, changed, what, extra=None):
    """undo -> orig, redo -> changed, undo again -> orig (bytes of the sequence block; extra() checks more)."""
    for direction, want in (("undo", orig), ("redo", changed), ("undo", orig)):
        ok, text, ch = run(e, direction)
        assert ok and ch, (what, direction, text)
        b = blk()
        assert b == want, (what, direction, [k for k in range(min(len(b), len(want))) if b[k] != want[k]][:8],
                           len(b), len(want))
        in_sync(f"{what} {direction}")
        if extra:
            extra(direction)


# ---- 1. velocity
orig = blk()
n = note(track=4)
i = n["idx"]
b0 = ev(i)
job(lambda d: live.write_notes([(i, {"vel": 40})], "vel", done=d), "velocity")
e_vel = entry("Velocity 100 -> 40", {"k": "ev", "before": b0, "after": ev(i)})
assert ev(i)[7] == 40
round_trip(e_vel, orig, blk(), "velocity")
print("ok  velocity: undo / redo / undo, the block is byte for byte as before each time")

# ---- 2. length
orig = blk()
i = note(tick=51, track=2)["idx"]
b0 = ev(i)
job(lambda d: live.write_notes([(i, {"len": 30})], "len", done=d), "length")
e = entry("Length 18 -> 30", {"k": "ev", "before": b0, "after": ev(i)})
round_trip(e, orig, blk(), "length")
print("ok  length: undo / redo / undo")

# ---- 3. add a note
orig = blk()
ok_ops, failed = job(lambda d: live.edit_structure(
    [{"op": "add", "tick": 700, "track": 2, "note": 42, "vel": 99, "len": 24}], "add", done=d), "add")
assert ok_ops and not failed
after = ev(ok_ops[0]["n"]["idx"])
e = entry("Add", {"k": "add", "after": after})
round_trip(e, orig, blk(), "add")
print("ok  add: undo removes it, redo adds the same 16 bytes again")

# ---- 4. remove a note whose 'unknown' bytes aren't 0: undo puts back exactly those 16 bytes
n = note(tick=147, track=2)
o = S.EV_OFF + S.EV_SIZE * n["idx"]
mpc.seq_blk[o + 0x0A] = 0x03                          # the 'extra' byte
mpc.seq_blk[o + 0x0D:o + 0x10] = b"\x5A\x01\x02"      # unknown bytes after the OCTNOTES octave
orig = blk()
b0 = ev(n["idx"])
ok_ops, failed = job(lambda d: live.edit_structure([{"op": "del", "n": n}], "del", done=d), "del")
assert ok_ops and not failed
e = entry("Remove", {"k": "del", "before": b0})
round_trip(e, orig, blk(), "remove")
assert ev(note(tick=147, track=2)["idx"]) == b0
mpc.seq_blk[o + 0x0A] = 0
mpc.seq_blk[o + 0x0D:o + 0x10] = bytes(3)
print("ok  remove: undo adds back the exact 16 bytes (extra + unknown bytes too, via op['raw']), redo removes it")

# ---- 5. a move past other events (NOTE_MOVE), tuned note (level kept)
orig = blk()
n = note(tick=32, track=3)
assert n["level"]
b0 = ev(n["idx"])
ok_ops, failed = job(lambda d: live.edit_structure([{"op": "move", "n": n, "tick": 500, "note": n["note"]}],
                                                   "move", done=d), "move")
assert ok_ops and not failed and n["tick"] == 500
e = entry("Move", {"k": "move", "before": b0, "after": ev(n["idx"])})
round_trip(e, orig, blk(), "move")
print("ok  move past other events: undo moves it back to its old spot in memory, redo moves it again")

# ---- 5b. a move to another pad + another tick (note byte POKEd, then NOTE_MOVE)
orig = blk()
n = note(tick=128, track=3)
b0 = ev(n["idx"])
ok_ops, failed = job(lambda d: live.edit_structure([{"op": "move", "n": n, "tick": 600, "note": 50}],
                                                   "move", done=d), "move 2")
assert ok_ops and not failed
e = entry("Move", {"k": "move", "before": b0, "after": ev(n["idx"])})
round_trip(e, orig, blk(), "move with pad")
print("ok  move to another pad and tick: undo puts back pad and tick")

# ---- 6. remove 3 notes on 3 tracks in one job (selection order, not memory order)
orig = blk()
ns = [note(tick=672, track=2), note(tick=224, track=3), note(tick=288, track=4)]
bs = [ev(m["idx"]) for m in ns]
ok_ops, failed = job(lambda d: live.edit_structure([{"op": "del", "n": m} for m in ns], "del3", done=d), "del 3")
assert len(ok_ops) == 3 and not failed
e = entry("Remove 3 notes on the MPC", *({"k": "del", "before": b} for b in bs))
round_trip(e, orig, blk(), "remove 3")
print("ok  remove 3 notes (tracks 2, 3, 4): undo puts all 3 back, redo removes them again")

# ---- 7. tempo (header)
orig = blk()
t0 = orig[S.TEMPO_OFF:S.TEMPO_OFF + 2]
bpm0 = live.seq["tempo"]
assert live.set_tempo(123.4)
wait(lambda: not live._busy_writing(), 5, "tempo")
e = entry("tempo", {"k": "blk", "off": S.TEMPO_OFF, "before": t0, "after": blk()[S.TEMPO_OFF:S.TEMPO_OFF + 2]})


def tempo_shown(direction):
    assert live.seq["tempo"] == (bpm0 if direction == "undo" else 123.4), live.seq["tempo"]


round_trip(e, orig, blk(), "tempo", tempo_shown)
print("ok  tempo: undo / redo, the app's tempo follows")

# ---- 7b. sequence rename: the entry names the sequence as it was after the job; redo starts from the old name
orig = blk()
name0 = live.seq["name"]
nb0 = orig[S.NAME_OFF:S.NAME_OFF + S.SNAME_LEN]
assert live.rename_seq("Undone")
wait(lambda: not live._busy_writing(), 5, "rename seq")
e = entry("rename seq", {"k": "blk", "off": S.NAME_OFF, "before": nb0,
                         "after": blk()[S.NAME_OFF:S.NAME_OFF + S.SNAME_LEN]})
assert e["seq"]["name"] == "Undone"


def seq_name_shown(direction):
    assert live.seq["name"] == (name0 if direction == "undo" else "Undone")


round_trip(e, orig, blk(), "rename seq", seq_name_shown)
print(f"ok  sequence rename: undo / redo / undo ('{name0}' <-> 'Undone': the name check knows the rename)")

# ---- 7c. a tick nudge in place can't go back past a note that moved in between: stops, nothing written
orig = blk()
a_, b_ = note(tick=51, track=2), note(tick=32, track=3)
ba = ev(a_["idx"])
job(lambda d: live.write_notes([(a_["idx"], {"tick": 60})], "nudge", done=d), "nudge")
e = entry("nudge", {"k": "ev", "before": ba, "after": ev(a_["idx"])})
job(lambda d: live.write_notes([(b_["idx"], {"tick": 55})], "nudge 2", done=d), "nudge 2")
now = blk()
ok, text, ch = run(e, "undo")
assert not ok and not ch and blk() == now and "in place any more" in text, text
refused = text
job(lambda d: live.write_notes([(b_["idx"], {"tick": 32})], "nudge 2 back", done=d), "nudge 2 back")
ok, text, ch = run(e, "undo")
assert ok and blk() == orig, text
print(f"ok  tick nudge: '{refused}'; fine once that note is back")

# ---- 8. track rename (a track record)
read()                                                 # track records (raw names) in the app's copy
orig = blk()
T = 2
off = S.TRACK_OFF + S.TRACK_SIZE * T
old_name = live.seq["tracks"][T]["name"]
nb0 = orig[off:off + S.TNAME_LEN]
assert live.rename_track(T, "UndoMe")
wait(lambda: not live._busy_writing(), 5, "rename")
assert live.seq["tracks"][T]["name"] == "UndoMe"
e = entry("rename", {"k": "blk", "off": off, "before": nb0, "after": blk()[off:off + S.TNAME_LEN]})


def name_shown(direction):
    tr = live.seq["tracks"][T]
    want = old_name if direction == "undo" else "UndoMe"
    assert tr["name"] == want and tr["raw_name"] == blk()[off:off + S.TNAME_LEN], (tr["name"], want)
    assert tr["raw"] == blk()[off:off + S.TRACK_SIZE]


gen = live.reader.gen
round_trip(e, orig, blk(), "rename", name_shown)
assert live.reader.gen == gen, "read again"
print(f"ok  track rename: undo / redo, the app's track name follows ('{old_name}' <-> 'UndoMe'), no re-read")

# ---- 9. mute (v15 TRACK_OP: the header's mute counter comes back too)
orig = blk()
M = next(t for t in (1, 2, 3, 4) if not live.seq["tracks"][t]["muted"])
job(lambda d: live.set_mutes({M: True}, done=d), "mute")
assert blk() != orig
e = entry(f"Track {M:02d} muted", {"k": "mute", "t": M, "before": False, "after": True})


def muted_shown(direction):
    assert live.seq["tracks"][M]["muted"] == (direction == "redo")


round_trip(e, orig, blk(), "mute", muted_shown)
print("ok  mute: undo unmutes, redo mutes (header counter byte back too)")

# ---- 10. solo + solo switch
orig, sw0 = blk(), mpc.solo_switch
assert sw0 == 0
job(lambda d: live.set_solo({4: True}, True, done=d), "solo")
assert mpc.solo_switch == 1
e = entry("Solo track 04", {"k": "solo", "t": 4, "before": False, "after": True},
          {"k": "soloswitch", "before": False, "after": True})


def solo_shown(direction):
    assert mpc.solo_switch == (direction == "redo") and live.solo_switch == (direction == "redo")


round_trip(e, orig, blk(), "solo", solo_shown)
print("ok  solo: undo clears the solo bit and the switch, redo sets them again")

# ---- 11. Timing Correct (global, entry not bound to a sequence)
w0 = mpc.tc_word
assert live.set_tc(ticks=12)
wait(lambda: live._tcw is None, 5, "tc")
w1 = mpc.tc_word
assert w1 != w0 and live.tc_word == w1
e = entry("MPC Timing Correct → 1/32", {"k": "tc", "before": w0, "after": w1}, seq=False)
for direction, want in (("undo", w0), ("redo", w1), ("undo", w0)):
    ok, text, ch = run(e, direction)
    assert ok and ch and mpc.tc_word == want == live.tc_word, (direction, text, mpc.tc_word, want)
print("ok  Timing Correct: undo / redo / undo")

# ---- 12. write_abs into ANOTHER sequence's header (Fix Tempo)
arena0 = mpc.arena_bytes()
verse = S.ARENA_LO                                     # the first block of the chain (Verse, number 3)
assert arena0[S.NUM_OFF] == 3
a = verse + S.TEMPO_OFF
t_old = arena0[S.TEMPO_OFF:S.TEMPO_OFF + 2]
t_new = S.tempo_bytes(92.5)
res = job(lambda d: live.write_abs([(a, t_old, t_new)], "fix tempo", done=d), "abs")
assert res == (True, 1), res
arena1 = mpc.arena_bytes()
e = entry("Fix tempo", {"k": "abs", "addr": a, "before": t_old, "after": t_new}, seq=False)
for direction, want in (("undo", arena0), ("redo", arena1), ("undo", arena0)):
    ok, text, ch = run(e, direction)
    assert ok and ch and mpc.arena_bytes() == want, (direction, text)
print("ok  write_abs (another sequence's tempo): undo / redo / undo, every block byte for byte")

# ---- 13. refusals
read()
orig = blk()
n = note(tick=0, track=1)
b0 = ev(n["idx"])
job(lambda d: live.write_notes([(n["idx"], {"vel": 77})], "vel", done=d), "velocity for refusals")
e_v = entry("Velocity", {"k": "ev", "before": b0, "after": ev(n["idx"])})
e_add = entry("Add", {"k": "add", "after": S.event_bytes(10, 5, 40, 100, 24)})
mpc._select(3)                                         # Verse: another sequence on the MPC
read()
called = []
why = undo.why_not(e_v, "undo")
assert why == "Undo needs Sequence 01 'DemoSeq01' on the MPC (it shows 03 now): select it first", why
assert not undo.run(e_v, "undo", lambda *a: called.append(a))
mpc._select(1)
read()
L.allow_writes = False
assert "LIVE EDIT is off" in undo.why_not(e_v, "redo")
assert not undo.run(e_v, "undo", lambda *a: called.append(a))
L.allow_writes = True
L.rec = True
assert "recording" in undo.why_not(e_v, "undo")
L.rec = False
L.playing = mpc.playing = True
why = undo.why_not(e_add, "undo")
assert why and why.startswith("Stop the MPC first"), why
assert undo.why_not(e_add, "redo").startswith("Stop the MPC first")
settle(0.1)
assert not called and blk() != orig
ok, text, ch = run(e_v, "undo")                       # in place: fine while playing (like a velocity drag)
assert ok and ch and blk() == orig, text
L.playing = mpc.playing = False
assert undo.why_not({"label": "x", "seq": cur(), "recs": [], "partial": False}, "undo")
print("ok  refused (run() False, done not called): another sequence ('Undo needs Sequence 01 ... it shows 03'), "
      "LIVE EDIT off, recording, add while playing; a velocity undo works while playing")

# ---- 14. changed behind the app's back
orig = blk()
n = note(tick=96, track=2)
b0 = ev(n["idx"])
job(lambda d: live.write_notes([(n["idx"], {"vel": 33})], "vel", done=d), "velocity behind")
e = entry("Velocity", {"k": "ev", "before": b0, "after": ev(n["idx"])})
o = S.EV_OFF + S.EV_SIZE * n["idx"]
mpc.seq_blk[o + 7] = 34                               # step edit on the MPC: the app doesn't know
behind = blk()
ok, text, ch = run(e, "undo")
assert not ok and not ch and blk() == behind, (ok, text, ch)
assert text.startswith("Undo stopped: The sequence changed on the MPC") and "part of it" not in text, text
print(f"ok  changed on the MPC behind the app's back: nothing written · '{text}'")
wait(lambda: not live.reader.busy, 20, "re-read after the stop")
read()
in_sync("after the stop")

# not in the app's copy at all (the app saw the change: e.g. ↻ pressed)
ok, text, ch = run(e, "undo")
assert not ok and not ch and blk() == behind
assert text == ("Undo stopped: Track 02 pad A03 at 1.2.00 isn't on the MPC as the app left it (changed on the "
                "MPC?), nothing changed"), text
print(f"ok  note not found by its content: '{text}'")

# two steps: the tempo goes back first (written), then the note isn't there -> changed = True
t0 = blk()[S.TEMPO_OFF:S.TEMPO_OFF + 2]
assert live.set_tempo(140.0)
wait(lambda: not live._busy_writing(), 5, "tempo 2")
e2 = entry("two steps", e["recs"][0], {"k": "blk", "off": S.TEMPO_OFF, "before": t0,
                                       "after": blk()[S.TEMPO_OFF:S.TEMPO_OFF + 2]})
ok, text, ch = run(e2, "undo")
assert not ok and ch and blk()[S.TEMPO_OFF:S.TEMPO_OFF + 2] == t0, (ok, text, ch)
assert "part of it is done" in text, text
mpc.seq_blk[o + 7] = b0[7]                            # put the velocity back for the rest
read()
print("ok  stopped after a step that wrote: done(False, text, changed=True)")

# ---- 15. two identical stacked notes: remove both, undo -> both back
twin = {"op": "add", "tick": 400, "track": 5, "note": 40, "vel": 90, "len": 24}
ok_ops, failed = job(lambda d: live.edit_structure([dict(twin), dict(twin)], "twins", done=d), "twins")
assert len(ok_ops) == 2
both = blk()
pair = [m for m in live.seq["notes"] if m["tick"] == 400 and m["track"] == 5]
assert len(pair) == 2
bs = [ev(m["idx"]) for m in pair]
assert bs[0] == bs[1]
ok_ops, failed = job(lambda d: live.edit_structure([{"op": "del", "n": m} for m in pair], "del twins", done=d),
                     "del twins")
assert len(ok_ops) == 2
e = entry("Remove 2 notes on the MPC", *({"k": "del", "before": b} for b in bs))
round_trip(e, both, blk(), "twins")
print("ok  two identical stacked notes: undo puts both back, redo removes both (never the same one twice)")

# redo of the twins' add needs two different events: with only one there, it stops (nothing removed twice)
e_add2 = entry("Add 2", *({"k": "add", "after": b} for b in bs))
ok_ops, failed = job(lambda d: live.edit_structure([{"op": "del", "n": pair_n}
                                                    for pair_n in [m for m in live.seq["notes"]
                                                                   if m["tick"] == 400 and m["track"] == 5][:1]],
                                                   "del one", done=d), "del one")
one = blk()
ok, text, ch = run(e_add2, "undo")
assert not ok and not ch and blk() == one and "isn't on the MPC" in text, text
print("ok  undo of an add of 2 identical notes with only 1 left: stops before removing anything")

print("ALL OK")
L.stop()
