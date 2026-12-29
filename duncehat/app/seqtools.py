"""
seqtools.py - SEQ EDIT tools (MPC manual ch. 4) on a selection of notes, for the SEQ + TRACK page.

Every tool works in two steps, so a dialog can show "why not" BEFORE anything is sent:

    plan_xxx(live, notes, ...)  ->  a plan (dict) or a refusal (str: why nothing will happen)
    run(page, plan)             ->  None = started, or a refusal (str)

A plan is ONE job for one of LiveSeq's existing guarded writers, so it becomes exactly one HISTORY row and the undo
journal (which lives in LiveSeq) makes it undoable by itself. This module never talks to the MPC on its own:

    {"writer": "notes",  "edits": [(note dict, {field: value})], ...}   ->  LiveSeq.write_notes (in place: POKE)
    {"writer": "struct", "ops": [op dict, ...], ...}                     ->  LiveSeq.edit_structure (via the page's
                                                                            _structure: NOTE_ADD / NOTE_DEL / NOTE_MOVE)

"notes" = LiveSeq's own note dicts (live.seq["notes"], see selection()), not the grid's Note objects: their "idx" (event
number) is kept up to date by LiveSeq while notes come and go, so a plan stays valid until the sequence is read again.

The tools:
    plan_velocity   add / subtract / x percent / set (1..127)
    plan_length     add / subtract / x percent / set (>= 1, not past the sequence end, like the length edge)
    plan_shift      timing shift +-N ticks (in place when every note stays between its neighbours, else NOTE_MOVE)
    plan_transpose  the notes of pad X -> pad Y (note byte from each track's own program, like a pad move)
    plan_fill       a note every step on one pad row of one track, between two ticks (skips spots that have one)
    plan_stretch    double / halve the selection's timing (and lengths) around its first note
    plan_erase      erase by pad / track / time range (or just the selection)
SysEx ("Ex") events can't be erased yet: see the note at the end of this file.
"""
import seqread as S
from grid import pad_label, SNAPS

VEL_MIN, VEL_MAX = 1, 127
LEN_MAX = 0xFFFF                       # u16 in the MPC's event
SHIFT_MAX = 96                         # the manual's TIMING SHIFT range: +-96 pulses (one beat)
MINUS = "\u2212"                       # the same minus sign as the tune labels (seqread.tune_label)
BUSY = "Busy with the MPC (reading or writing): try again in a moment"


# ------------------------------------------------------------------ small helpers
def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def pos(tick):
    """Bar.beat.tick like the MPC shows it (4/4): 0 -> '1.1.00'."""
    return f"{tick // S.BAR_TICKS + 1}.{tick % S.BAR_TICKS // 96 + 1}.{tick % 96:02d}"


def signed(v):
    """+10 / −10 (the label's sign)."""
    return f"+{v}" if v >= 0 else f"{MINUS}{-v}"


def step_name(step):
    """24 -> '1/16' (the grid's names), else '24 ticks'."""
    return next((n for n, v in SNAPS if v == step and v > 1), f"{step} ticks")


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def apply_mode(old, mode, value):
    """One number through a tool: 'add' (value may be negative = subtract), 'sub', 'mul' (value = percent), 'set'."""
    if mode == "add":
        return old + value
    if mode == "sub":
        return old - value
    if mode == "mul":
        return int(round(old * value / 100.0))
    if mode == "set":
        return value
    raise ValueError(mode)


def mode_text(mode, value):
    """The label's middle part: '+10', '−10', '×150%', '= 100'."""
    if mode == "add":
        return signed(value)
    if mode == "sub":
        return signed(-value)
    if mode == "mul":
        return f"\u00d7{value}%"
    return f"= {value}"


def live_notes(live, notes):
    """Only the notes that are still in the app's copy (and before the end: the grid doesn't show the others),
    each once, in memory order."""
    if not live.seq:
        return []
    seen, out = set(), []
    for n in notes or ():
        if n is not None and id(n) not in seen and live.note_event(n["idx"]) is n and n["tick"] < live.length:
            seen.add(id(n))
            out.append(n)
    return sorted(out, key=lambda n: n["idx"])


def _where(n, pad_of):
    p = pad_of(n) if pad_of else None
    what = f"pad {pad_label(p)}" if p is not None else f"note {n['note']}"
    return f"Track {n['track']:02d} {what} at {pos(n['tick'])}"


def _plan(writer, label, notes, **kw):
    return dict(writer=writer, label=label, notes=list(notes), **kw)


def _in_place(live, notes, new):
    """new = {id(note dict): new tick} (dicts can't be dict keys, their id can). True when every note stays between
    the events next to it in the MPC's memory that don't move along: then a POKE of the tick keeps the order. Else
    the MPC has to reorder them (NOTE_MOVE, only while stopped). Same test as the page's _needs_reorder."""
    bounds = live.move_bounds({n["idx"] for n in notes})
    return all(bounds[n["idx"]][0] <= new[id(n)] <= bounds[n["idx"]][1] for n in notes)


# ------------------------------------------------------------------ 1. velocity
def plan_velocity(live, notes, mode, value):
    """Velocity of the notes: mode 'add' / 'sub' / 'mul' (percent) / 'set', clamped 1..127. In place (works while
    the MPC plays)."""
    notes = live_notes(live, notes)
    if not notes:
        return "No notes selected: select the notes first"
    edits = []
    for n in notes:
        v = clamp(apply_mode(n["vel"], mode, value), VEL_MIN, VEL_MAX)
        if v != n["vel"]:
            edits.append((n, {"vel": v}))
    if not edits:
        return f"Velocity {mode_text(mode, value)}: nothing changes (the notes are already there, 1..127)"
    return _plan("notes", f"Velocity {mode_text(mode, value)} · {plural(len(edits), 'note')} on the MPC",
                 [n for n, _ in edits], edits=edits)


# ------------------------------------------------------------------ 2. length (duration)
def plan_length(live, notes, mode, value):
    """Length in ticks: same modes. Clamped like the grid's length edge: at least 1, not past the sequence end
    (unless the note already was), at most 65535."""
    notes = live_notes(live, notes)
    if not notes:
        return "No notes selected: select the notes first"
    end, edits = live.length, []
    for n in notes:
        old = n["len"]
        hi = max(old, end - n["tick"])               # (same rule as LiveGrid._len_drag)
        ln = clamp(apply_mode(old, mode, value), 1, min(hi, LEN_MAX))
        if ln != old:
            edits.append((n, {"len": ln}))
    if not edits:
        return f"Length {mode_text(mode, value)}: nothing changes (at least 1 tick, not past the end)"
    return _plan("notes", f"Length {mode_text(mode, value)} · {plural(len(edits), 'note')} on the MPC",
                 [n for n, _ in edits], edits=edits)


# ------------------------------------------------------------------ 3. timing shift
def plan_shift(live, notes, ticks):
    """Move the notes `ticks` earlier (< 0) or later (> 0), at most +-96 (the manual's range). Refused when a note
    would leave the sequence. In place when the order in memory stays (works while playing), else NOTE_MOVE (MPC
    stopped), exactly like the grid's move."""
    notes = live_notes(live, notes)
    if not notes:
        return "No notes selected: select the notes first"
    if not ticks:
        return "Shift by 0 ticks: nothing changes"
    if abs(ticks) > SHIFT_MAX:
        return f"Shift at most {SHIFT_MAX} ticks (one beat) at a time"
    end = live.length
    out = [n for n in notes if not 0 <= n["tick"] + ticks < end]
    if out:
        return (f"Shift {signed(ticks)}: {plural(len(out), 'note')} would go "
                f"{'before the start' if ticks < 0 else 'past the end'} of the sequence: nothing written")
    label = f"Shift {signed(ticks)} ticks · {plural(len(notes), 'note')} on the MPC"
    new = {id(n): n["tick"] + ticks for n in notes}
    # Write the note furthest in the direction of the shift first: then no note passes one that hasn't moved yet,
    # so the MPC's memory stays sorted between the single POKEs too.
    order = sorted(notes, key=lambda n: n["idx"], reverse=ticks > 0)
    if _in_place(live, notes, new):
        return _plan("notes", label, order, edits=[(n, {"tick": new[id(n)]}) for n in order])
    return _plan("struct", label, order,
                 ops=[{"op": "move", "n": n, "tick": new[id(n)], "note": n["note"], "level": None} for n in order])


# ------------------------------------------------------------------ 4. transpose pad -> pad
def plan_transpose(live, notes, src, dst, note_for, pad_of):
    """The notes on pad `src` (0..47; None = every given note) go to pad `dst`: the note byte becomes the note number
    of pad dst in each note's OWN track's program (note_for(track, pad), the page's _note_for), like dragging a note
    to another pad row. Tune (12 LEVELS) and octave stay. Only the note byte changes: in place, also while playing."""
    notes = live_notes(live, notes)
    if src is not None:
        notes = [n for n in notes if pad_of(n) == src]
    if not notes:
        return f"No selected notes on pad {pad_label(src)}" if src is not None else "No notes selected"
    if not 0 <= dst < 48:
        return "Pick a pad A01..D12"
    edits = []
    for n in notes:
        nn = note_for(n["track"], dst)
        if nn != n["note"]:
            edits.append((n, {"note": nn}))
    if not edits:
        return f"The notes are on pad {pad_label(dst)} already"
    frm = pad_label(src) if src is not None else "…"
    return _plan("notes", f"Pad {frm} → {pad_label(dst)} · {plural(len(edits), 'note')} on the MPC",
                 [n for n, _ in edits], edits=edits)


# ------------------------------------------------------------------ 5. fill
def plan_fill(live, track, pad, first, last, step, vel, length, note_for):
    """A note every `step` ticks (12 = 1/32, 24 = 1/16, 48 = 1/8, 96 = 1/4, or the grid's snap) on pad `pad` of
    track `track`, from tick `first` up to (not including) tick `last` (clamped to the sequence end). Flat velocity,
    `length` ticks each (shortened at the sequence end). Spots that already have a note of this pad on this track at
    exactly that tick are skipped. One NOTE_ADD job (MPC stopped). The track must have notes or a read record (the
    page reads an empty track first, like a double-click add does)."""
    seq = live.seq
    if not seq:
        return "No sequence read yet"
    if track not in seq["tracks"]:
        return f"Track {track:02d} has no notes yet: pick it in the track list first (the app reads its program)"
    if not 0 <= pad < 48:
        return "Pick a pad A01..D12"
    if step < 1:
        return "Pick a step (1/32, 1/16, 1/8, 1/4)"
    end = min(last, live.length)
    first = max(0, first)
    if first >= end:
        return "Fill: the range is empty (start must be before the end, inside the sequence)"
    vel, length = clamp(vel, VEL_MIN, VEL_MAX), clamp(length, 1, LEN_MAX)
    note = note_for(track, pad)
    taken = {n["tick"] for n in seq["notes"] if n["track"] == track and n["note"] == note}
    ops, skipped = [], 0
    for t in range(first, end, step):
        if t in taken:
            skipped += 1
            continue
        ops.append({"op": "add", "tick": t, "track": track, "note": note, "vel": vel,
                    "len": max(1, min(length, live.length - t)), "level": 0})
    if not ops:
        return f"Fill {step_name(step)}: every spot there has a note already, nothing to add"
    label = f"Fill {step_name(step)} · Track {track:02d} pad {pad_label(pad)} · {plural(len(ops), 'note')}"
    return _plan("struct", label, [], ops=ops, track=track, skipped=skipped)


# ------------------------------------------------------------------ 5b. import a MIDI file
def read_midi(path, ppq=96):
    """A Standard MIDI File -> list of hits (tick at the MPC's 96 PPQ, MIDI note, velocity, length in ticks, pitch in
    semitones), sorted. All tracks and channels are merged (it is meant for one drum part). Tempo and length are left
    to the sequence. A note-on without a note-off gets 1/16.
    Pitch = the channel's pitch bend at the note-on, but ONLY after the file set a bend range on that channel (RPN 0:
    CC101 = 0, CC100 = 0, CC6 = semitones). Without a range the bend is ignored (pitch 0), as before."""
    import mido
    mf = mido.MidiFile(path)
    k = ppq / mf.ticks_per_beat
    hits, open_ = [], {}
    for track in mf.tracks:
        t, rpn, rng, bend = 0, {}, {}, {}                # per channel: chosen RPN, bend range, bend now (-1..+1)
        for msg in track:
            t += msg.time
            if msg.type == "control_change":
                if msg.control in (100, 101):
                    rpn.setdefault(msg.channel, {})[msg.control] = msg.value
                elif msg.control == 6 and rpn.get(msg.channel) == {100: 0, 101: 0}:
                    rng[msg.channel] = msg.value
            elif msg.type == "pitchwheel":
                bend[msg.channel] = msg.pitch / 8192
            elif msg.type == "note_on" and msg.velocity > 0:
                semis = round(rng.get(msg.channel, 0) * bend.get(msg.channel, 0), 1)    # the MPC's step = 0.1
                open_.setdefault(msg.note, []).append((t, msg.velocity, semis))
            elif msg.type in ("note_off", "note_on") and open_.get(msg.note):
                t0, vel, semis = open_[msg.note].pop(0)
                hits.append((int(round(t0 * k)), msg.note, vel, max(1, int(round((t - t0) * k))), semis))
    for note, left in open_.items():
        hits += [(int(round(t0 * k)), note, vel, ppq // 4, semis) for t0, vel, semis in left]
    return sorted(hits)


def read_effect_sets(path, ppq=96):
    """The markers "Effect set N" of a MIDI file -> [(tick, N)], sorted: they become Effect Set events on import."""
    import mido
    mf = mido.MidiFile(path)
    k, out = ppq / mf.ticks_per_beat, []
    for track in mf.tracks:
        t = 0
        for msg in track:
            t += msg.time
            if msg.type == "marker":
                word, _, num = msg.text.strip().rpartition(" ")
                if word.lower() == "effect set" and num.isdigit():
                    out.append((int(round(t * k)), int(num)))
    return sorted(out)


def plan_import(live, track, hits, name="MIDI file", sets=()):
    """Add these hits (from read_midi) to track `track` in ONE NOTE_ADD job (MPC stopped). The MIDI notes are written
    as they are: the track's program maps them onto its pads, like the MPC's own LOAD of a .MID. Hits past the end of
    the sequence are left out, so are exact copies of a note already there (same tick + note on this track).
    A hit's pitch goes into the note's own tune (like the piano roll), kept within what the MPC can play now: +-12,
    or +-36 with the OCTNOTES add-on.
    sets = [(tick, effect set 1..20)]: Effect Set events on this track. They can't be undone from the app (undo finds
    notes only): delete them in STEP EDIT on the MPC."""
    seq = live.seq
    if not seq:
        return "No sequence read yet"
    if track not in seq["tracks"]:
        return f"Track {track:02d} has no notes yet: pick it in the track list first (the app reads its program)"
    if not hits and not sets:
        return f"{name}: no notes in it"
    bad = [n for _t, n in sets if not 1 <= n <= S.EFFECT_SETS]
    if bad:
        return f"{name}: effect set {bad[0]} doesn't exist (1..{S.EFFECT_SETS}): nothing written"
    taken = {(n["tick"], n["note"]) for n in seq["notes"] if n["track"] == track}
    ops, past, dup = [], 0, 0
    for tick, note, vel, length, semis in hits:
        if tick >= live.length:
            past += 1
            continue
        if (tick, note) in taken:
            dup += 1
            continue
        taken.add((tick, note))
        ops.append({"op": "add", "tick": tick, "track": track, "note": note, "vel": clamp(vel, VEL_MIN, VEL_MAX),
                    "len": max(1, min(length, LEN_MAX, live.length - tick)),
                    "level": S.tune_byte(clamp(semis, S.tune_min(), S.tune_max()))})
    notes = len(ops)
    ops += [{"op": "add", "tick": t, "track": track, "raw": S.effect_set_bytes(t, track, n)}
            for t, n in sets if t < live.length]
    if not ops:
        return f"{name}: nothing to add ({past} past the end, {dup} already there)"
    label = f"Import {name} · Track {track:02d} · {plural(notes, 'note')}"
    if len(ops) > notes:
        label += f" + {plural(len(ops) - notes, 'Effect Set event')}"
    return _plan("struct", label, [], ops=ops, track=track, skipped=past + dup)


# ------------------------------------------------------------------ 6. double / halve
def plan_stretch(live, notes, factor, pad_of=None):
    """Double (factor 2) or halve (0.5) the selection's timing around its earliest note: every tick's distance to
    it x2 / x0.5 (halving rounds down), and each length too (at least 1; doubling: not past the sequence end).
    Refused, nothing written, when a note would land past the end or exactly on another note (same track, pad and
    tick; also two selected notes onto one spot when halving).
    In place when nothing passes another event in memory; otherwise each note is removed and added again at its
    new place (one NOTE_DEL + NOTE_ADD pair per note, in ONE job): a NOTE_MOVE can't change the length, and the undo
    replays a move only when the length stayed (undo.py _do_struct). The re-added event is built from the fields
    the app knows (seqread.event_bytes): the unknown bytes (+0x0A, +0x0D..+0x0F, always 0 in Rufus' backups) are 0."""
    notes = live_notes(live, notes)
    if not notes:
        return "No notes selected: select the notes first"
    if factor not in (2, 0.5):
        raise ValueError(factor)
    word = "Double" if factor == 2 else "Halve"
    a, end = min(n["tick"] for n in notes), live.length
    new = {}
    for n in notes:
        t = a + (n["tick"] - a) * 2 if factor == 2 else a + (n["tick"] - a) // 2
        if factor == 2:
            ln = clamp(n["len"] * 2, 1, min(LEN_MAX, max(n["len"], end - t)))
        else:
            ln = max(1, n["len"] // 2)
        new[id(n)] = (t, ln)
    out = [n for n in notes if new[id(n)][0] >= end]
    if out:
        return (f"{word}: {plural(len(out), 'note')} would land past the end of the sequence (bar "
                f"{end // S.BAR_TICKS}): nothing written")
    # exact collisions: same track + same note byte (= same pad) + same tick
    mine = {id(n) for n in notes}
    spots = {(m["track"], m["note"], m["tick"]): m for m in live.seq["notes"] if id(m) not in mine}
    for n in notes:
        k = (n["track"], n["note"], new[id(n)][0])
        if k in spots:
            return (f"{word}: {_where(n, pad_of)} would land exactly on another note ({pos(k[2])}): "
                    "nothing written")
        spots[k] = n
    changed = [n for n in notes if new[id(n)] != (n["tick"], n["len"])]
    if not changed:
        return f"{word}: nothing changes"
    label = f"{word} · {plural(len(changed), 'note')} on the MPC"
    order = sorted(changed, key=lambda n: n["idx"], reverse=factor == 2)    # (see plan_shift: furthest first)
    if _in_place(live, changed, {k: v[0] for k, v in new.items()}):
        edits = [(n, {f: v for f, v in (("tick", new[id(n)][0]), ("len", new[id(n)][1])) if n[f] != v})
                 for n in order]
        return _plan("notes", label, order, edits=edits)
    ops = []
    for n in order:
        t, ln = new[id(n)]
        ops.append({"op": "del", "n": n})
        ops.append({"op": "add", "tick": t, "track": n["track"], "note": n["note"], "vel": n["vel"], "len": ln,
                    "level": n.get("level", 0)})
    return _plan("struct", label, order, ops=ops)


# ------------------------------------------------------------------ 7. erase
def plan_erase(live, notes=None, track=None, pad=None, first=None, last=None, pad_of=None):
    """Erase notes: the given ones (the selection), or with notes=None every note of the sequence, narrowed by
    track, pad (needs pad_of) and / or a time range first..last (ticks, both included). One NOTE_DEL job (MPC
    stopped). Notes only: SysEx / other events stay (see the end of this file)."""
    base = live_notes(live, notes if notes is not None else (live.seq or {}).get("notes", []))
    if notes is not None and not base:
        return "No notes selected: select the notes first"
    pick = [n for n in base
            if (track is None or n["track"] == track) and (pad is None or pad_of(n) == pad)
            and (first is None or n["tick"] >= first) and (last is None or n["tick"] <= last)]
    who = " ".join(([f"Track {track:02d}"] if track is not None else []) +
                   ([f"pad {pad_label(pad)}"] if pad is not None else []))           # 'Track 02 pad A03'
    when = (f"{pos(first or 0)}–{pos(last if last is not None else live.length - 1)}"
            if first is not None or last is not None else "")                       # '2.1.00–2.4.95'
    where = " · ".join(w for w in (who, when) if w)
    if not pick:
        return f"Erase: no notes {('on ' + where) if where else 'there'}"
    label = f"Erase · {where + ' · ' if where else ''}{plural(len(pick), 'note')}"
    return _plan("struct", label, pick, ops=[{"op": "del", "n": n} for n in pick])


# ------------------------------------------------------------------ running a plan on the page
def why_not(live, writer):
    """None when the writer can start now, else the reason (the same words as LiveSeq's own refusals)."""
    if writer == "struct":
        return live.can_edit_structure()
    L = live.link
    if not L.allow_writes:
        return "LIVE EDIT is off: switch it on (top bar) to change notes on the MPC"
    if L.recording:
        return "The MPC is recording: no changes now"
    if live.hold():
        return live.hold()
    if not live.seq or live._busy_writing() or live.reader.busy:
        return BUSY
    return None


def run(page, plan):
    """Start a plan on the SEQ + TRACK page. Returns None when the job started (it shows up in HISTORY when the MPC
    has it), else the reason (also shown in the status line). A refusal from plan_xxx can be passed straight in."""
    if isinstance(plan, str):
        page.message.emit(plan)
        return plan
    live = page.live
    why = why_not(live, plan["writer"]) or (BUSY if page.grid.busy else None)
    if not why and any(live.note_event(n["idx"]) is not n for n in plan["notes"]):
        why = "The sequence changed since the tool was set up (read again?): nothing written, try again"
    if not why and plan.get("track") is not None and page._prog_waiting(plan["track"]):
        why = f"Reading track {plan['track']:02d}'s program first: try again in a moment"
    if why:
        page.message.emit(why)
        return why
    label = plan["label"]
    if plan["writer"] == "struct":
        # the page's own path for add / del / move: busy flag, re-draw, 'recorded on' mark of a new track (folded
        # into this job's HISTORY row), the new / moved notes come selected
        if not page._structure(plan["ops"], label, select=True):
            return "The MPC can't take that change now"
        return None
    mine = list(plan["notes"])

    def done(ok, failed):
        page.grid.busy = False
        page._refresh({n["idx"] for n in mine})          # the app's copy was updated by LiveSeq: draw it again
        again = page._retry_hint()                       # a Del refused meanwhile: "… press Del again now" (once)
        if not failed:                                   # when something failed, LiveSeq already said why (its abort
            page.message.emit(f"{label}: done{again}")   # reason is more use than "did not keep": don't overwrite it)
        elif again:
            page.message.emit(again.lstrip(" ·"))
    if not live.write_notes([(n["idx"], dict(ch)) for n, ch in plan["edits"]], label, done=done):
        return "The MPC can't take that change now"
    page.grid.busy = True
    page.message.emit(f"{label} · writing to the MPC…")
    return None


# ------------------------------------------------------------------ the page's side (what a dialog needs)
def selection(page):
    """LiveSeq's note dicts of the notes selected in the grid."""
    live = page.live
    return live_notes(live, [live.note_event(n.ev) for n in page.grid.selected() if n.ev is not None])


def pad_of_for(page):
    """note dict -> pad 0..47 through its own track's program (None = not on a pad), like build_pattern."""
    from seqtrack import note_map_for           # (here: seqtrack may import this module)

    def pad_of(n):
        m = note_map_for(n["track"], page.live.seq, page.link, page.maps)
        return m.index(n["note"]) if n["note"] in m else None
    return pad_of


# ------------------------------------------------------------------ SysEx ("Ex") events: not erasable yet
# What's needed (lane B, 2026-12-25): the MIDI Screen command NOTE_DEL removes event number idx if its 16 bytes are
# still `expected`, whatever its type (virtual_mpc.note_cmd, "same checks as the real add-on"), so the MPC side is
# there. The app side isn't: LiveSeq.edit_structure's "del" only takes note dicts (_sw_next looks the event up in
# seq["notes"], _sw_step compares it with _expected(), which wants type 0x90), the app doesn't keep the bytes or the
# type of each non-note event after a read, and the undo finds events by their note fields (undo._find refuses
# other types; re-adding one would put it into the app's copy as a note). See B.md for the hooks.
