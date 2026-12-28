"""
fx.py - the MPC500's EFFECT mode (MODE + PAD 9), read and changed LIVE: the effect set, FX1, FX2 and the master
compressor / EQ. The EFFECTS tab (fxpage.py) shows it; the pad sends live in the pad panel (progedit.py).

Where it lives (firmware RE 28 Dec 2026, OS 1.31: claude/fx-findings-2026-12-28.md, CHECK ON THE MPC):
    u16 0x881D3B9E              the current effect set, 1..20 (the sequencer object + 0x986)
    0x881D3BBC + set x 268      one effect set ("record"): +18 FX1 type, +20 FX2 type, +22 FX1>FX2,
                                +26 FX1's 96 bytes, +122 FX2's 96 bytes (every effect type of a slot has its own
                                fixed spot in them), +218 master EQ, +240 master compressor
    pad block +0x92 / +0x93     Eff send (Off / FX1 / FX2) + send level, per pad, in the PROGRAM (progedit.py)

Reading = plain PEEKs (2 bytes + the 268-byte record). Writing is different from the rest of the app: the OS's setters
store the value AND update the DSP (EQ / compressor coefficients, a new effect wired in on a type change, the whole
set loaded on a set change). A POKE would change the number but not the sound. So writes go through MIDI Screen v20
PARAM_OP, which calls the OS's own parameter manager, exactly like turning the DATA wheel on the EFFECT page. The OS
clamps a value to its range and the reply says what it took; an FX type out of range would switch the slot OFF, so
write() clamps first.

Each setting = one Param: the parameter id (group 8), where its bytes are in the record, its range and how to show it.
"""
import time

from PySide6.QtCore import QObject, Signal

import protocol as P

CUR_SET = 0x881D3B9E
REC_BASE, REC_LEN, SETS = 0x881D3BBC, 268, 20
SLOT = (26, 122)                      # FX1 / FX2 area in the record
GROUP = 0x80000                       # parameter manager group 8 = EFFECT mode

FX1_TYPES = ["OFF", "Grunger", "EQ", "Comp.", "Phase", "Tremolo", "AutoPan", "Reverb"]
FX2_TYPES = ["OFF", "Chorus", "Flanger", "Grunger", "EQ", "Comp.", "Phase", "Tremolo", "AutoPan", "Reverb", "Delay"]
OFF_ON = ["OFF", "ON"]


def rec_addr(set_no):
    return REC_BASE + set_no * REC_LEN


class Param:
    """One EFFECT mode setting.
    pid     parameter id inside group 8 (the MPC's EFFECT page uses the same numbers)
    off     byte offset in the 268-byte record (None: the effect set number, a u16 of its own)
    lo, hi  the range the OS's setter clamps to; labels = a list (raw value = index), like the MPC's own list
    byte    True = 1 byte, else a signed 16-bit word
    bias    the OS's GET answers stored + bias (Delay pan: stored -50..50, GET 0..100)
    sync    key of the Seq sync setting that turns this one into beats (then the app only shows it)"""

    def __init__(self, key, label, pid, off, lo=0, hi=99, labels=None, byte=False, bias=0, suffix="", sync=None,
                 nonzero=False):
        self.key, self.label, self.pid, self.off = key, label, pid, off
        self.labels, self.byte, self.bias, self.suffix, self.sync, self.nonzero = \
            labels, byte, bias, suffix, sync, nonzero
        self.lo, self.hi = (0, len(labels) - 1) if labels else (lo, hi)

    def from_record(self, rec):
        if self.byte:
            v = rec[self.off]
        else:
            v = int.from_bytes(bytes(rec[self.off:self.off + 2]), "little", signed=True)
        return int(v != 0) if self.nonzero else v

    def to_bytes(self, v):
        return [v & 0xFF] if self.byte else list((v & 0xFFFF).to_bytes(2, "little"))

    def text(self, v):
        if v is None:
            return "—"
        if self.labels:
            return self.labels[v] if 0 <= v < len(self.labels) else f"? ({v})"
        if self.key.endswith("pan"):
            return "C" if v == 0 else (f"L{-v}" if v < 0 else f"R{v}")
        return f"{v}{self.suffix}"


def _eq(prefix, base, s):
    """4-band EQ of one slot (ids in the MPC's page order; the bytes are in another order)"""
    hz, db = " Hz", " dB"
    return [Param(prefix + "hi_freq", "Hi freq", base + 0, s + 32, 800, 20000, suffix=hz),
            Param(prefix + "hi_gain", "Hi gain", base + 1, s + 44, -12, 12, suffix=db),
            Param(prefix + "m1_freq", "M1 freq", base + 2, s + 30, 125, 10000, suffix=hz),
            Param(prefix + "m1_gain", "M1 gain", base + 3, s + 40, -12, 12, suffix=db),
            Param(prefix + "m1_q", "M1 Q", base + 4, s + 42, 5, 90),
            Param(prefix + "m2_freq", "M2 freq", base + 5, s + 28, 125, 10000, suffix=hz),
            Param(prefix + "m2_gain", "M2 gain", base + 6, s + 36, -12, 12, suffix=db),
            Param(prefix + "m2_q", "M2 Q", base + 7, s + 38, 5, 90),
            Param(prefix + "lo_freq", "Lo freq", base + 8, s + 26, 20, 1500, suffix=hz),
            Param(prefix + "lo_gain", "Lo gain", base + 9, s + 34, -12, 12, suffix=db)]


def _comp(prefix, ids, offs):
    """ids / offsets: threshold, gain, ratio, attack, release"""
    return [Param(prefix + "threshold", "Threshold", ids[0], offs[0], -60, 0, suffix=" dB"),
            Param(prefix + "gain", "Gain", ids[1], offs[1], -24, 24, suffix=" dB"),
            Param(prefix + "ratio", "Ratio", ids[2], offs[2], 1, 99, suffix=":1"),
            Param(prefix + "attack", "Attack", ids[3], offs[3]),
            Param(prefix + "release", "Release", ids[4], offs[4])]


def slot_effects(n):
    """n = 0 (FX1) or 1 (FX2) -> {type name: [Param]} for every type that slot can have."""
    s, p = SLOT[n], f"fx{n + 1}."
    k = lambda a, b: a if n == 0 else b                     # FX1 id / FX2 id
    out = {
        "Grunger": [Param(p + "grunger.depth", "Depth", k(0x05, 0x06), s + 24, 1, 8)],
        "EQ": _eq(p + "eq.", k(0x07, 0x11), s),
        "Comp.": _comp(p + "comp.", [k(0x1B, 0x20) + i for i in range(5)], [s + 46 + 2 * i for i in range(5)]),
        "Phase": [Param(p + "phase." + key, label, k(0x25, 0x2B) + i, s + 62 + 2 * i, labels=OFF_ON if i == 5 else None)
                  for i, (key, label) in enumerate((("rate", "Sweep rate"), ("width", "Sweep width"),
                                                    ("mid", "Mid point"), ("feedback", "Feedback"),
                                                    ("offset", "Offset L/R"), ("lr_sync", "L/R sync")))],
        "Tremolo": [Param(p + "trem.rate", "Rate", k(0x31, 0x35), s + 56, sync=p + "trem.sync"),
                    Param(p + "trem.depth", "Depth", k(0x32, 0x36), s + 58),
                    Param(p + "trem.invert", "Invert", k(0x33, 0x37), s + 60, labels=OFF_ON, byte=True),
                    Param(p + "trem.sync", "Seq sync", k(0x34, 0x38), s + 61, labels=OFF_ON, byte=True)],
        "AutoPan": [Param(p + "apan.rate", "Rate", k(0x39, 0x3E), s + 74, sync=p + "apan.sync"),
                    Param(p + "apan.width", "Width", k(0x3A, 0x3F), s + 76),
                    Param(p + "apan.sync", "Seq sync", k(0x3B, 0x40), s + 83, labels=OFF_ON, byte=True),
                    Param(p + "apan.curve", "Sweep curve", k(0x3C, 0x41), s + 80, labels=["Sine", "Tri", "P.Tri"]),
                    Param(p + "apan.panlaw", "Pan law", k(0x3D, 0x42), s + 82, labels=["Linear", "Rotate"],
                          byte=True)],
        "Reverb": [Param(p + "rev.filter", "Input filter", k(0x4F, 0x53), s + 84, 0, 30),
                   Param(p + "rev.time", "Time", k(0x50, 0x54), s + 86),
                   Param(p + "rev.damp", "HF damp", k(0x51, 0x55), s + 88, 0, 30),
                   Param(p + "rev.level", "Level", k(0x52, 0x56), s + 92)],
    }
    if n == 1:                                              # FX2 only (Delay keeps its bytes in FX1's area)
        def mod(name, base, o):
            return [Param(f"fx2.{name}.rate", "Sweep rate", base + 0, s + o),
                    Param(f"fx2.{name}.depth", "Sweep depth", base + 1, s + o + 2),
                    Param(f"fx2.{name}.vib_rate", "Vib rate", base + 2, s + o + 6),
                    Param(f"fx2.{name}.vib_depth", "Vib depth", base + 3, s + o + 8),
                    Param(f"fx2.{name}.feedback", "Feedback", base + 5, s + o + 10),
                    Param(f"fx2.{name}.lr_sync", "L/R sync", base + 4, s + o + 4, labels=OFF_ON)]
        d = SLOT[0]
        out["Chorus"] = mod("chorus", 0x43, 0)
        out["Flanger"] = mod("flanger", 0x49, 12)
        out["Delay"] = [Param("fx2.delay.time", "Time", 0x57, d + 0, 1, 999, suffix=" ms", sync="fx2.delay.sync"),
                        Param("fx2.delay.feedback", "Feedback", 0x58, d + 2),
                        Param("fx2.delay.damp", "HF damp", 0x59, d + 4),
                        Param("fx2.delay.sync", "Seq sync", 0x5A, d + 8, labels=OFF_ON, nonzero=True),
                        Param("fx2.delay.mode", "Mode", 0x5B, d + 10, labels=["Mono", "Pan"]),
                        Param("fx2.delay.width", "Width", 0x5C, d + 12),
                        Param("fx2.delay.pan", "Pan", 0x5D, d + 14, -50, 50, bias=50),
                        Param("fx2.delay.level", "Level", 0x5E, d + 6)]
    return out


SET = Param("set", "Effect set", 0x01, None, 1, SETS)
FX1_TYPE = Param("fx1.type", "FX1", 0x02, 18, labels=FX1_TYPES)
FX2_TYPE = Param("fx2.type", "FX2", 0x04, 20, labels=FX2_TYPES)
FX1_TO_FX2 = Param("fx1to2", "FX1 > FX2", 0x03, 22, labels=["NO", "YES"])
FX1, FX2 = slot_effects(0), slot_effects(1)
MASTER_COMP_ON = Param("master.comp.on", "Compressor", 0x5F, 240, labels=OFF_ON)
MASTER_COMP = _comp("master.comp.", [0x60, 0x61, 0x62, 0x63, 0x64], [242, 244, 250, 246, 248])
MASTER_EQ_ON = Param("master.eq.on", "4-band EQ", 0x65, 218, labels=OFF_ON)
MASTER_EQ = _eq("master.eq.", 0x66, 218 - 26 + 2)          # (same layout as a slot's EQ, 2 bytes after the ON word)
MASTER_EQ = [Param(q.key, q.label, q.pid, off, q.lo, q.hi, suffix=q.suffix) for q, off in
             zip(MASTER_EQ, (220, 222, 224, 226, 228, 230, 232, 234, 236, 238))]   # master: plain page order

ALL = [SET, FX1_TYPE, FX1_TO_FX2, FX2_TYPE, MASTER_COMP_ON, *MASTER_COMP, MASTER_EQ_ON, *MASTER_EQ]
for _d in (FX1, FX2):
    for _ps in _d.values():
        ALL += [q for q in _ps if q not in ALL]
BY_KEY = {q.key: q for q in ALL}


class FxLink(QObject):
    """Reads the current effect set (3 to 6 PEEKs) and writes one setting at a time (PARAM_OP SET)."""

    updated = Signal()                  # new values read (or a write landed)
    message = Signal(str)               # for the bottom bar
    logged = Signal(str)                # for HISTORY

    def __init__(self, link):
        super().__init__()
        self.link = link
        self.set_no = None              # current effect set 1..20, as last read
        self.rec = None                 # its 268 bytes, as last read
        self.read_at = None
        self._chunks = {}               # offset -> bytes while a read is in flight
        self._want = 0
        self._job = None                # the write in flight: {"p", "v", "say"}
        link.fx_reply.connect(self._on_reply)

    # ---- reading
    def known(self):
        return self.rec is not None and self.set_no is not None

    def value(self, key):
        p = BY_KEY[key]
        if p is SET:
            return self.set_no
        return p.from_record(self.rec) if self.rec is not None else None

    def slot_type(self, n):
        return self.value(("fx1.type", "fx2.type")[n])

    def reading(self):
        return bool(self._want)

    def refresh(self):
        L = self.link
        if self._want or self._job or not L.connected or L.recording:
            return False                # (while recording the app sends nothing: it would end up in the take)
        self._want = -1
        L.peek(CUR_SET, 2, "fx:r:cur")
        return True

    def _read_record(self):
        step = self.link.peek_max
        self._chunks = {}
        self._want = (REC_LEN + step - 1) // step
        base = rec_addr(self._reading_set)
        for off in range(0, REC_LEN, step):
            self.link.peek(base + off, min(step, REC_LEN - off), f"fx:r:{self._reading_set}:{off}")

    # ---- writing
    def why_not(self, p=None):
        L = self.link
        if not L.allow_writes:
            return "LIVE EDIT is off: switch it on (top bar) to change the MPC's effects"
        if L.recording:
            return "The MPC is recording: no changes now"
        if not L.param_ops:
            return ("Changing effects needs MIDI Screen v20 on the MPC (MIDISCR.WAV from duncehat/build): "
                    f"it runs v{L.version or '?'}")
        if not self.known():
            return "The MPC's effects aren't read yet"
        if self._job:
            return "Busy with the last change: try again in a moment"
        if p is not None and p.sync and self.value(p.sync):
            return f"{p.label} is in beats while Seq sync is ON: set it on the MPC (the app shows its raw value)"
        return None

    def write(self, key, v):
        p = BY_KEY[key]
        why = self.why_not(p)
        if why:
            return self._refuse(why)
        v = max(p.lo, min(p.hi, int(v)))
        old = self.value(key)
        if v == old:
            return True
        self._job = {"p": p, "v": v, "say": f"EFFECT · {self.where(p)}{p.label}: {p.text(old)} → {p.text(v)}"}
        self.link.param_op(P.POP_SET, GROUP | p.pid, v, "fx:w")
        return True

    def where(self, p):
        """'FX1 Reverb · ' etc. for messages and HISTORY"""
        if p.key.startswith("fx1.") and p is not FX1_TYPE:
            return f"FX1 {FX1_TYPES[self.slot_type(0) or 0]} · "
        if p.key.startswith("fx2.") and p is not FX2_TYPE:
            return f"FX2 {FX2_TYPES[self.slot_type(1) or 0]} · "
        if p.key.startswith("master."):
            return "Master · "
        return "" if p is SET else f"Set {self.set_no} · "

    def _refuse(self, why):
        self.message.emit(why)
        self.updated.emit()             # the controls go back to what the MPC has
        return False

    def _on_reply(self, tag, d):
        if tag == "fx:r:cur":
            b = d.get("bytes") or []
            if d.get("timeout") or len(b) < 2 or not 1 <= b[0] | b[1] << 8 <= SETS:
                self._want = 0
                if not d.get("timeout"):
                    self.message.emit("EFFECTS: the MPC's effect set number looks wrong, not read")
                return
            self._reading_set = b[0] | b[1] << 8
            self._read_record()
            return
        if tag.startswith("fx:r:"):
            _, _, s, off = tag.split(":")
            if int(s) != getattr(self, "_reading_set", None) or not self._want:
                return
            b = d.get("bytes") or []
            if d.get("timeout") or not b:
                self._want = 0
                return
            self._chunks[int(off)] = list(b)
            if len(self._chunks) == self._want:
                rec = []
                for o in sorted(self._chunks):
                    rec += self._chunks[o]
                self._want = 0
                self.set_no, self.rec = int(s), bytearray(rec[:REC_LEN])
                self.read_at = time.time()
                self.updated.emit()
            return
        j = self._job
        if tag != "fx:w" or j is None:
            return
        self._job = None
        p = j["p"]
        if d.get("timeout"):
            self.message.emit(f"{j['say']}: the MPC didn't answer, check its screen")
            self.refresh()
            return
        st = d.get("status", 3)
        if st != 0:
            self.message.emit(f"{j['say']}: {P.PARAM_STATUS.get(st, f'status {st}')}")
            self.refresh()
            return
        got = d.get("value", 0) - p.bias
        if p is SET:
            self.set_no = got
        else:
            self.rec[p.off:p.off + (1 if p.byte else 2)] = bytes(p.to_bytes(got))
        say = j["say"] if got == j["v"] else f"{j['say']} (the MPC took {p.text(got)})"
        self.message.emit(say + " · in the MPC's memory: SAVE on the MPC to keep it")
        self.logged.emit(say)
        self.updated.emit()
        if p is SET or p in (FX1_TYPE, FX2_TYPE):
            self.refresh()              # a new set = another record; a new type = show its settings fresh
