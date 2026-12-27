"""
test_journal.py - the undo journal of LiveSeq (seqtrack.py) against the VIRTUAL MPC (no hardware, no window).

    python test_journal.py

Every guarded write that sticks keeps the bytes before and after as a small record; one finished job = ONE journal
entry (LiveSeq.journaled), in place of its logged line. Per record kind the test does the edit and checks the
record's bytes against the virtual MPC's own memory before and after:
    1. ev        velocity of 2 notes (in order); an event that is already like that = no record (logged as before)
    2. add       NOTE_ADD: the record = the 16 bytes that now sit in memory
    3. del       NOTE_DEL: the record = the 16 bytes that were in memory
    4. move      NOTE_MOVE far (other pad too) + a pad-only move: before = before ANY change, after = final event
    5. blk       tempo + track rename (header / track record bytes)
    6. mute      MIDI Screen v15 TRACK_OP and the old POKE path (v14); unchanged tracks = no record
    7. solo      v15 solo bit + the solo switch, solo off = the switch only
    8. abs       Fix Tempo style write in another sequence's header (seq None)
    9. tc        Timing Correct word (seq None)
    10. partial  a job that stops part way: the records that did happen, partial=True
    11. replaying=True: the writes happen, but neither journaled nor logged
After every job: never both a journal entry and a logged line for it.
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

made = []                                            # the virtual MPC the link makes in its worker thread
_orig_vt = LK.VirtualTransport


class SpyTransport(_orig_vt):
    def __init__(self):
        super().__init__()
        made.append(self.mpc)


LK.VirtualTransport = SpyTransport
from seqtrack import LiveSeq                         # noqa: E402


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
live = LiveSeq(L)                                    # not active: no watch traffic, the test drives everything
ents, logs, msgs = [], [], []
live.journaled.connect(ents.append)
live.logged.connect(logs.append)
live.message.connect(msgs.append)
L.start()
wait(lambda: made and L.connected and L.version, 10, "link up")
mpc = made[0]
live.read()
wait(lambda: live.seq is not None and not live.reader.busy, 20, "sequence read")
L.allow_writes = True
SEQ = {"num": live.seq["head_raw"][S.NUM_OFF], "name": live.seq["name"]}
assert SEQ["num"] == 1, SEQ


def blk():
    return bytes(mpc.seq_blk)


def ev_at(b, idx):
    o = S.EV_OFF + S.EV_SIZE * idx
    return b[o:o + S.EV_SIZE]


def events(b):
    """All 16-byte events of a block (without the end marker)."""
    return [b[o:o + 16] for o in range(S.EV_OFF, len(b) - 16, 16)]


def idle():
    return not (live._busy_writing() or live._tcw or live.reader.busy)


def job(start, what):
    """Run one job, wait until it's over -> its ONE journal entry (or None) and the logged lines it made."""
    e0, l0 = len(ents), len(logs)
    assert start() is not False, f"{what}: refused ({msgs[-1:]})"
    wait(idle, 15, what)
    settle(0.05)
    new_e, new_l = ents[e0:], logs[l0:]
    assert len(new_e) <= 1, (what, new_e)
    if new_e:
        assert not new_l, f"{what}: journaled AND logged {new_l}"     # never the history line twice
        e = new_e[0]
        assert set(e) == {"label", "seq", "recs", "partial"} and isinstance(e["label"], str) and e["label"], e
        return e, new_l
    return None, new_l


def notes():
    return sorted(live.seq["notes"], key=lambda n: n["idx"])


# ---- 1. ev: velocity of 2 notes
a, b2 = notes()[0], notes()[3]
m0 = blk()
e, _ = job(lambda: live.write_notes([(a["idx"], {"vel": 33}), (b2["idx"], {"vel": 44, "len": 50})], "Velocity 2"),
           "ev")
m1 = blk()
assert e["label"] == "Velocity 2" and e["seq"] == SEQ and not e["partial"], e
assert [r["k"] for r in e["recs"]] == ["ev", "ev"]
for r, n in zip(e["recs"], (a, b2)):
    assert r["before"] == ev_at(m0, n["idx"]) and r["after"] == ev_at(m1, n["idx"]), r
    assert isinstance(r["before"], bytes) and isinstance(r["after"], bytes) and len(r["after"]) == 16
assert e["recs"][1]["after"][S.EV_FIELDS["vel"][0]] == 44
e, ln = job(lambda: live.write_notes([(a["idx"], {"vel": 33})], "Velocity same"), "ev same")
assert e is None and ln == ["Velocity same"], (e, ln)
print("ok  1. ev: 2 velocity edits = 1 entry, 2 records in order, bytes = the MPC's memory before / after; "
      "already like that = no record, the plain logged line as before")

# ---- 2. add
src = notes()[2]
tick = src["tick"] + 7
m0 = blk()
e, _ = job(lambda: live.edit_structure([{"op": "add", "tick": tick, "track": src["track"], "note": src["note"],
                                         "vel": 99, "len": 20}], "Add 1"), "add")
m1 = blk()
r, = e["recs"]
assert r["k"] == "add" and set(r) == {"k", "after"} and e["seq"] == SEQ and not e["partial"], e
nw = next(n for n in live.seq["notes"] if n["tick"] == tick and n["vel"] == 99)
assert ev_at(m1, nw["idx"]) == r["after"], (r, ev_at(m1, nw["idx"]))
ev0, ev1 = events(m0), events(m1)
assert ev1[:nw["idx"]] + ev1[nw["idx"] + 1:] == ev0 and len(m1) == len(m0) + 16
print(f"ok  2. add: record = the 16 bytes now at event {nw['idx']}, the rest of memory as before")

# ---- 3. del (the note we just added)
m0 = blk()
i = nw["idx"]
e, _ = job(lambda: live.edit_structure([{"op": "del", "n": nw}], "Remove 1"), "del")
m1 = blk()
r, = e["recs"]
assert r["k"] == "del" and set(r) == {"k", "before"} and r["before"] == ev_at(m0, i), r
assert events(m0)[:i] + events(m0)[i + 1:] == events(m1)
print(f"ok  3. del: record = the 16 bytes that were at event {i}")

# ---- 4. move: far (past other events) with another pad; then a pad-only move
mv = notes()[1]
i0 = mv["idx"]
m0 = blk()
far = max(n["tick"] for n in live.seq["notes"]) - 1
other = next(n["note"] for n in live.seq["notes"] if n["note"] != mv["note"])
e, _ = job(lambda: live.edit_structure([{"op": "move", "n": mv, "tick": far, "note": other}], "Move 1"), "move")
m1 = blk()
r, = e["recs"]
assert r["k"] == "move" and r["before"] == ev_at(m0, i0) and r["after"] == ev_at(m1, mv["idx"]), r
assert mv["idx"] != i0 and live._get(r["after"], "tick") == far and live._get(r["after"], "note") == other
assert live._get(r["before"], "note") != other              # before = before the pad POKE, not after it
m0 = blk()
pad2 = next(n["note"] for n in live.seq["notes"] if n["note"] not in (other, mv["note"]))
e, _ = job(lambda: live.edit_structure([{"op": "move", "n": mv, "tick": mv["tick"], "note": pad2}], "Move pad"),
           "move pad")
m1 = blk()
r, = e["recs"]
assert r["k"] == "move" and r["before"] == ev_at(m0, mv["idx"]) and r["after"] == ev_at(m1, mv["idx"])
assert r["before"] != r["after"] and r["before"][:4] == r["after"][:4]     # same tick, other pad
print(f"ok  4. move: event {i0} -> {mv['idx']} with another pad: before = the event before ANY change, after = the "
      "event in memory now (new tick + pad); a pad-only move too")

# ---- 5. blk: tempo, track rename
m0 = blk()
e, _ = job(lambda: live.set_tempo(123.4), "tempo")
m1 = blk()
r, = e["recs"]
assert r == {"k": "blk", "off": S.TEMPO_OFF, "before": m0[S.TEMPO_OFF:S.TEMPO_OFF + 2],
             "after": m1[S.TEMPO_OFF:S.TEMPO_OFF + 2]} and r["before"] != r["after"], r
assert e["seq"] == SEQ and e["label"].endswith("tempo 123.4 BPM on the MPC"), e
t = notes()[0]["track"]
off = S.TRACK_OFF + S.TRACK_SIZE * t
m0 = blk()
e, _ = job(lambda: live.rename_track(t, "Kick2"), "rename track")
m1 = blk()
r, = e["recs"]
assert r == {"k": "blk", "off": off, "before": m0[off:off + S.TNAME_LEN], "after": m1[off:off + S.TNAME_LEN]}, r
assert r["after"].startswith(b"Kick2\0") and "renamed to 'Kick2'" in e["label"]
m0 = blk()
e, _ = job(lambda: live.set_length(live.seq["bars"] + 1), "length")       # 2 check-only items + 1 real one
r, = e["recs"]
assert r["off"] == S.BARS_OFF and r["before"] == m0[S.BARS_OFF:S.BARS_OFF + 2], e
assert job(lambda: live.set_length(live.seq["bars"] - 1), "length back")[0]
print("ok  5. blk: tempo (+0x20) and a track rename (record +0x00): before / after = memory; set_length's "
      "check-only items are not recorded")

# ---- 6. mute: v15 TRACK_OP, then the old POKE path
assert L.track_ops
tracks = sorted(live.seq["tracks"])
t1, t2 = tracks[0], tracks[1]
mb = S.TRACK_OFF + 0x29


def muted(t):
    return bool(mpc.seq_blk[mb + S.TRACK_SIZE * t] & S.MUTE_BIT)


was = muted(t1)
e, _ = job(lambda: live.set_mutes({t1: not was, t2: muted(t2)}, "Mute test"), "mute v15")
r, = e["recs"]                                                     # t2 didn't change: no record
assert r == {"k": "mute", "t": t1, "before": was, "after": not was} and muted(t1) == (not was) and e["seq"] == SEQ
e, _ = job(lambda: live.set_mute(t1, was), "unmute v15")
assert e["recs"] == [{"k": "mute", "t": t1, "before": not was, "after": was}] and muted(t1) == was
assert e["label"] == f"Track {t1:02d} {'muted' if was else 'unmuted'} on the MPC", e
e, ln = job(lambda: live.set_mute(t1, was), "mute same v15")
assert e is None and ln == [f"Track {t1:02d} {'muted' if was else 'unmuted'} on the MPC"], (e, ln)
L.version = mpc.ms_version = 14                                    # the old way: guarded POKE of the mute byte
assert not L.track_ops
e, _ = job(lambda: live.set_mutes({t1: not was, t2: muted(t2)}, "Mute poke"), "mute poke")
assert e["recs"] == [{"k": "mute", "t": t1, "before": was, "after": not was}] and muted(t1) == (not was), e
e, _ = job(lambda: live.set_mute(t1, was), "unmute poke")
assert e["recs"] == [{"k": "mute", "t": t1, "before": not was, "after": was}] and muted(t1) == was, e
L.version = mpc.ms_version = P.DUMP_VERSION
print("ok  6. mute: v15 TRACK_OP and the v14 POKE path, before / after = the MPC's mute bit; unchanged tracks and a "
      "mute that was already so = no record")

# ---- 7. solo (v15): bit 6 + the switch
live.solo_switch = bool(mpc.solo_switch)                           # (the watch reads it; it's off in this test)
sb = lambda t: bool(mpc.seq_blk[mb + S.TRACK_SIZE * t] & S.SOLO_BIT)
assert not sb(t2) and not live.solo_switch
e, _ = job(lambda: live.set_solo({t2: True}, True, f"Solo track {t2:02d}"), "solo")
assert e["recs"] == [{"k": "solo", "t": t2, "before": False, "after": True},
                     {"k": "soloswitch", "before": False, "after": True}], e
assert sb(t2) and mpc.solo_switch == 1
e, _ = job(lambda: live.set_solo({}, False, "Solo off"), "solo off")
assert e["recs"] == [{"k": "soloswitch", "before": True, "after": False}] and mpc.solo_switch == 0, e
e, _ = job(lambda: live.set_solo({t2: False}, None, "Solo bit off"), "solo bit off")
assert e["recs"] == [{"k": "solo", "t": t2, "before": True, "after": False}] and not sb(t2), e
print("ok  7. solo (v15): bit 6 and the solo switch as records in MPC order (bits first when switching on)")

# ---- 8. abs: another sequence's tempo (Fix Tempo writes these)
pre = mpc._split(mpc.arena_pre)
assert pre, "demo: sequences before the open one"
addr, num = S.ARENA_LO, pre[0][S.NUM_OFF]
a0 = mpc.arena_bytes()
told = a0[S.TEMPO_OFF:S.TEMPO_OFF + 2]
tnew = S.tempo_bytes(133.3)
assert told != tnew
e, _ = job(lambda: live.write_abs([(addr + S.NUM_OFF, bytes([num]), bytes([num])), (addr + S.TEMPO_OFF, told, tnew)],
                                  "Fix tempo: 1 sequence(s) → 133.3 BPM on the MPC"), "abs")
a1 = mpc.arena_bytes()
assert e["seq"] is None and e["recs"] == [{"k": "abs", "addr": addr + S.TEMPO_OFF, "before": told,
                                            "after": a1[S.TEMPO_OFF:S.TEMPO_OFF + 2],
                                            "check": (addr + S.NUM_OFF, bytes([num]))}], e   # (its check kept with it)
assert a1[S.TEMPO_OFF:S.TEMPO_OFF + 2] == tnew and a1[S.TEMPO_OFF + 2:] == a0[S.TEMPO_OFF + 2:]
print("ok  8. abs: only the real write (its check item kept with it, not a record of its own), address + bytes = "
      "the arena before / after, seq None")

# ---- 9. tc
live.tc_word = mpc.tc_word
w0 = mpc.tc_word
t0, s0 = P.tc_unpack(w0)
e, _ = job(lambda: live.set_tc(ticks=12 if t0 != 12 else 24), "tc")
assert e["seq"] is None and e["recs"] == [{"k": "tc", "before": w0, "after": mpc.tc_word}] and mpc.tc_word != w0, e
assert e["label"].startswith("MPC Timing Correct → ")
print(f"ok  9. tc: the 16-bit word 0x{w0:04X} -> 0x{mpc.tc_word:04X}, seq None")

# ---- 10. partial: write_fields stops at its 2nd item, write_notes at its 2nd event
m0 = blk()
oldn = m0[S.NAME_OFF:S.NAME_OFF + S.SNAME_LEN]
bad = bytes([oldn[0] ^ 1]) + oldn[1:]                          # what the app 'expects' there: wrong on purpose
e, _ = job(lambda: live.write_fields([(S.TEMPO_OFF, m0[32:34], S.tempo_bytes(99.0)),
                                      (S.NAME_OFF, bad, S.name_bytes("Xx", S.SNAME_LEN))], "Two fields"), "bw partial")
assert e["partial"] and e["label"] == "Two fields · stopped part way", e
assert e["recs"] == [{"k": "blk", "off": S.TEMPO_OFF, "before": m0[32:34], "after": blk()[32:34]}], e
assert blk()[S.NAME_OFF:S.NAME_OFF + S.SNAME_LEN] == oldn
wait(idle, 20, "re-read")
n1, n2 = notes()[0], notes()[2]
mpc.seq_blk[S.EV_OFF + 16 * n2["idx"] + S.EV_FIELDS["vel"][0]] ^= 1      # changed 'on the MPC' behind the app's back
m0 = blk()
e, _ = job(lambda: live.write_notes([(n1["idx"], {"vel": 77}), (n2["idx"], {"vel": 78})], "Velocity 2"), "ew partial")
assert e["partial"] and e["label"] == "Velocity 2 (1 failed)", e
assert e["recs"] == [{"k": "ev", "before": ev_at(m0, n1["idx"]), "after": ev_at(blk(), n1["idx"])}], e
wait(idle, 20, "re-read")
lbl = e["label"]
mv = notes()[1]                                           # a move whose NOTE_MOVE is refused after its pad POKE
m0 = blk()
pad3 = next(n["note"] for n in live.seq["notes"] if n["note"] != mv["note"])
mpc.playing = True                                        # (the app doesn't know yet: the MPC refuses the move)
e, _ = job(lambda: live.edit_structure([{"op": "move", "n": mv, "tick": far, "note": pad3}], "Move 1"), "half move")
mpc.playing = False
m1 = blk()
assert e["partial"] and e["label"] == "Move 1 (1 not done)", e
r, = e["recs"]
assert r["k"] == "move" and r["before"] == ev_at(m0, mv["idx"]) and r["after"] == ev_at(m1, mv["idx"]), r
assert live._get(r["after"], "note") == pad3 and r["after"][:4] == r["before"][:4]
wait(lambda: idle() and not L.playing, 20, "stopped again")
print("ok  10. partial: the records that did happen, partial=True, the job's own wording "
      f"('{lbl}'); a move refused after its pad POKE = a move record with the old tick")

# ---- 11. replaying: the writes happen, nothing journaled or logged
live.replaying = True
e0, l0 = len(ents), len(logs)
n1 = notes()[0]
m0 = blk()
assert job(lambda: live.write_notes([(n1["idx"], {"vel": 5})], "Velocity replay"), "replay ev") == (None, [])
assert ev_at(blk(), n1["idx"]) != ev_at(m0, n1["idx"])
assert job(lambda: live.set_mute(t1, not was), "replay mute") == (None, []) and muted(t1) == (not was)
assert job(lambda: live.set_mute(t1, was), "replay mute back") == (None, [])
assert job(lambda: live.edit_structure([{"op": "del", "n": n1}], "Remove replay"), "replay del") == (None, [])
assert job(lambda: live.set_tc(ticks=24), "replay tc") == (None, [])
assert len(ents) == e0 and len(logs) == l0
live.replaying = False
assert job(lambda: live.set_mute(t1, not was), "after replay")[0]["recs"]
print("ok  11. replaying=True: ev / mute / del / tc written, no journaled and no logged; off again = entries again")

L.stop()
print("ALL OK")
