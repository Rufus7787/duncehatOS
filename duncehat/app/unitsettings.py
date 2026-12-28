"""
unitsettings.py - the MPC500's OWN global settings (MIDI/SYNC, OTHER, metronome, Timing Correct, step edit options,
pad sensitivity), read and written live over MIDI. The Options window shows them in its "MPC unit" section.

Where they live (firmware RE 28 Dec 2026, OS 1.31, static only: CHECK ON THE MPC):
    The OS keeps its global settings in one object, G = 0x88483F88 (getter 0x884BF7B0; the same object as the
    Timing Correct word in timing-correct-findings). The parameter manager's group 1 (getter 0x884F1C22, setter
    0x884F14D4, a jump table on the parameter id) reads and writes bit fields of G. The setters only clamp and
    store: no other code runs, so a checked POKE does exactly what turning the DATA wheel on the MPC does.
    Pad sensitivity / curve sit in the pad input object 0x88483FDC + 0x44 / + 0x50 (setter 0x884E7624: clamp 0..15
    and store).

    id    field                              setting (page builder next to the id / clamp in the setter)
    0x07  G+0x13 bits 5-7                    OTHER  Master level (0 .. 7 = 0 dB .. -42 dB)
    0x08  G+0x13 bit 4                       OTHER  Sus.pedal record
    0x09  G+0x13 bits 2-3                    OTHER  Truncate dura. (0..2)
    0x0A  G+0x1A bits 3-5                    OTHER  Tap average (2..4)
    0x03  u16 G+0x1E                         OTHER  Low Bat. Warning (500..850 = 5.00 .. 8.50 V)
    0x0B  0x88484020 + pad (0..15)           OTHER  Pad Sensitivity (shown 1..16)
    0x0C  0x8848402C + pad (0..3)            OTHER  Curve A..D
    0x0D  G+0x17 bits 3-7                    MIDI/SYNC  Receive channel (0 = ALL, 1..16)
    0x10  G+0x17 bits 1-2                    MIDI/SYNC  Sync (0..2)            (HW 28 Dec: these two are
    0x0F  G+0x16 bit 6                       MIDI/SYNC  Pad to sampler           swapped vs. the page order)
    0x0E  u16 G+0x16 bits 7-8                MIDI/SYNC  Soft thru (0..2)
    0x14  G+0x19 bits 6-7                    METRONOME  Count in (0..2)
    0x15  G+0x19 bit 2                       METRONOME  In play
    0x16  G+0x19 bit 1                       METRONOME  In record
    0x17  G+0x19 bits 3-5                    METRONOME  Rate (0..7)
    0x18  G+0x19 bit 0                       METRONOME  Sound
    0x19  u16 G+0x1A bits 13-15              TIMING CORRECT  note value (P.TC_WORD)
    0x1A  u16 G+0x1A bits 6-12               TIMING CORRECT  swing 50..75
    0x1B  G+0x1D bit 7  (u16 G+0x1C bit 15)  STEP EDIT  Incr (Auto step increment)
    0x1C  G+0x1D bit 6  (u16 G+0x1C bit 14)  STEP EDIT  Dura (duration of recorded notes)
    0x1D  u16 G+0x1C bits 7-13               STEP EDIT  TC% (1..100)

Not yet in here: Default assign (48 pad notes at G+0x20, id 0x11), Owner's name (id 0x01), id 0x13 (G+0x15 bit 6,
unknown setting), Autoload, Q-Link slider.

Which raw value is which label: checked on the MPC (HW 28 Dec, the app reading the LCD over MIDI Screen): every
row showed what the LCD showed, after two fixes: Soft thru / Sync swapped, Incr 0 = Manual, 1 = Auto.

Every write is checked like the app's other writes: PEEK the bytes (must still be what we read, else the MPC changed
them meanwhile: the MPC wins), POKE only the bits of that one setting, PEEK back. Only with LIVE EDIT on, never while
recording. RAM only: the MPC itself stores these to its internal flash when it is switched off (as it does when you
change them on the MPC; the app never writes flash).
"""
from PySide6.QtCore import QObject, QTimer, Signal

import protocol as P

G = 0x88483F88                          # the OS's global settings object
G_READ = (G + 0x10, 16)                 # one PEEK covers every field below (G+0x13 .. G+0x1F)
PADS = 0x88484020                       # pad input object + 0x44: 12 x sensitivity (0..15), then 12 x curve (0..3)
PADS_READ = (PADS, 24)

PAGES = [("MIDI/SYNC", "MODE + PAD 7"), ("OTHER", "MODE + PAD 8"), ("METRONOME", "[METRONOME]"),
         ("TIMING CORRECT", "[TIMING CORRECT]"), ("STEP EDIT", "STEP EDIT mode, Parameter: Incr / Dura")]
CURVES = ["A", "B", "C", "D"]


class Field:
    """One setting = a bit field of `width` bytes at addr (little-endian), bits shift .. shift+bits-1.
    labels: raw value = index into the list (like the MPC's own list). Else a number lo..hi (shown raw * scale)."""

    def __init__(self, key, page, label, help, addr, width, shift, bits, labels=None, lo=None, hi=None,
                 scale=1, suffix=""):
        self.key, self.page, self.label, self.help = key, page, label, help
        self.addr, self.width, self.shift, self.bits = addr, width, shift, bits
        self.mask = (1 << bits) - 1
        self.labels, self.scale, self.suffix = labels, scale, suffix
        self.lo, self.hi = (0, len(labels) - 1) if labels else (lo, hi)

    def get(self, mem):
        """Raw value from the bytes read (mem: address -> byte), or None when not read yet."""
        try:
            word = int.from_bytes(bytes(mem[self.addr + i] for i in range(self.width)), "little")
        except KeyError:
            return None
        return word >> self.shift & self.mask

    def put(self, old_bytes, raw):
        """The field's bytes with raw in its bits, every other bit as it was."""
        word = int.from_bytes(bytes(old_bytes), "little")
        word = word & ~(self.mask << self.shift) | (raw & self.mask) << self.shift
        return list(word.to_bytes(self.width, "little"))

    def text(self, raw):
        if raw is None:
            return "—"
        if self.labels:
            return self.labels[raw] if raw < len(self.labels) else f"? ({raw})"
        v = raw * self.scale
        return (f"{v:.2f}" if self.scale != 1 else f"{v}") + self.suffix


FIELDS = [
    Field("unit.rx_channel", "MIDI/SYNC", "Receive channel", "Which MIDI channel the MPC listens to (ALL = every one).",
          G + 0x17, 1, 3, 5, ["ALL"] + [str(c) for c in range(1, 17)]),
    Field("unit.soft_thru", "MIDI/SYNC", "Soft thru", "What the MPC does with MIDI coming in: pass it on, or not.",
          G + 0x16, 2, 7, 2, ["OFF", "ON", "As track"]),
    Field("unit.pad_to_sampler", "MIDI/SYNC", "Pad to sampler",
          "OFF = the pads only send MIDI (local off); the samples still play from MIDI in.",
          G + 0x16, 1, 6, 1, ["OFF", "ON"]),
    Field("unit.sync", "MIDI/SYNC", "Sync", "MIDI clock: the MPC sends it (Master), follows it (Slave), or neither.",
          G + 0x17, 1, 1, 2, ["OFF", "Master", "Slave"]),
    Field("unit.master_level", "OTHER", "Master level", "The MPC's main output level.",
          G + 0x13, 1, 5, 3, ["0 dB", "-6 dB", "-12 dB", "-18 dB", "-24 dB", "-30 dB", "-36 dB", "-42 dB"]),
    Field("unit.sus_pedal", "OTHER", "Sustain pedal record",
          "As duration = the pedal makes the recorded notes longer; As sus.pedal = recorded as pedal events.",
          G + 0x13, 1, 4, 1, ["As duration", "As sus.pedal"]),
    Field("unit.truncate", "OTHER", "Truncate duration", "Where a recorded note that runs on gets cut.",
          G + 0x13, 1, 2, 2, ["Sequence end", "Sequence length", "As played"]),
    Field("unit.tap_average", "OTHER", "Tap average", "How many TAP TEMPO taps the tempo is averaged over.",
          G + 0x1A, 1, 3, 3, lo=2, hi=4, suffix=" taps"),
    Field("unit.low_bat", "OTHER", "Low battery warning", "Battery voltage where the MPC starts warning.",
          G + 0x1E, 2, 0, 16, lo=500, hi=850, scale=0.01, suffix=" V"),
    Field("unit.count_in", "METRONOME", "Count in", "A bar of clicks before recording (and playing).",
          G + 0x19, 1, 6, 2, ["OFF", "REC ONLY", "REC+PLAY"]),
    Field("unit.click_play", "METRONOME", "In play", "Click while playing.", G + 0x19, 1, 2, 1, ["NO", "YES"]),
    Field("unit.click_rec", "METRONOME", "In record", "Click while recording.", G + 0x19, 1, 1, 1, ["NO", "YES"]),
    Field("unit.click_rate", "METRONOME", "Rate", "How often it clicks.",
          G + 0x19, 1, 3, 3, ["1/4", "1/4(3)", "1/8", "1/8(3)", "1/16", "1/16(3)", "1/32", "1/32(3)"]),
    Field("unit.click_sound", "METRONOME", "Sound", "Which click.", G + 0x19, 1, 0, 1, ["MPC TICK", "CLICK"]),
    Field("unit.tc", "TIMING CORRECT", "Note value",
          "Quantize while recording, note repeat rate. Also the Grid box in SEQ + TRACK.",
          P.TC_WORD, 2, 13, 3, ["1/8", "1/8(3)", "1/16", "1/16(3)", "1/32", "1/32(3)", "OFF"]),
    Field("unit.swing", "TIMING CORRECT", "Swing", "Every 2nd note later (1/8, 1/16 and 1/32 only).",
          P.TC_WORD, 2, 6, 7, lo=50, hi=75, suffix=" %"),
    Field("unit.step_incr", "STEP EDIT", "Auto step increment",
          "Auto = after a pad in step edit, the time moves on by the Timing Correct value.",
          G + 0x1C, 2, 15, 1, ["Manual", "Auto"]),          # (HW: 0 = Manual, unlike the MPC's list order)
    Field("unit.step_dura", "STEP EDIT", "Duration of recorded notes",
          "As played, or a percentage of the Timing Correct value.", G + 0x1C, 2, 14, 1, ["As play", "TC%"]),
    Field("unit.step_tcpct", "STEP EDIT", "TC% duration", "Used when the duration is TC%.",
          G + 0x1C, 2, 7, 7, lo=1, hi=100, suffix=" %"),
]
BY_KEY = {f.key: f for f in FIELDS}


class UnitLink(QObject):
    """Reads the fields (two PEEKs) and writes one at a time (PEEK check, POKE, PEEK back)."""

    updated = Signal()                  # new values read (or a write landed)
    message = Signal(str)               # for the bottom bar
    logged = Signal(str)                # for HISTORY

    def __init__(self, link):
        super().__init__()
        self.link = link
        self.mem = {}                   # address -> byte, as last read
        self.read_at = None             # time.time() of the last full read
        self._reading = set()
        self._job = None                # the write in progress: {"what", "addr", "old", "new", "say"}
        link.unit_reply.connect(self._on_reply)

    # ---- reading
    def known(self):
        return bool(self.mem)

    def value(self, key):
        return BY_KEY[key].get(self.mem)

    def pad(self, kind, pad):
        """kind "sens" (0..15, the MPC shows 1..16) or "curve" (0..3) of pad 0..11, None when not read."""
        return self.mem.get(PADS + (0 if kind == "sens" else 12) + pad)

    def refresh(self):
        L = self.link
        if self._reading or self._job or not L.connected or L.recording:
            return False                # (while recording the app sends nothing: it would end up in the take)
        for addr, n in (G_READ, PADS_READ):
            self._reading.add(addr)
            L.peek(addr, n, f"unit:r:{addr:X}")
        return True

    # ---- writing
    def why_not(self):
        L = self.link
        if not L.allow_writes:
            return "LIVE EDIT is off: switch it on (top bar) to change the MPC's settings"
        if L.recording:
            return "The MPC is recording: no changes now"
        if not self.known():
            return "The MPC's settings aren't read yet"
        if self._job:
            return "Busy with the last change: try again in a moment"
        return None

    def write(self, key, raw):
        f = BY_KEY[key]
        raw = max(f.lo, min(f.hi, int(raw)))
        old = [self.mem[f.addr + i] for i in range(f.width)]
        return self._start(f.addr, old, f.put(old, raw), f"{f.page} · {f.label}: {f.text(f.get(self.mem))} → "
                                                         f"{f.text(raw)}")

    def write_pad(self, kind, pad, raw):
        addr = PADS + (0 if kind == "sens" else 12) + pad
        raw = max(0, min(15 if kind == "sens" else 3, int(raw)))
        old = self.mem.get(addr)
        if old is None:
            return self._refuse("The MPC's settings aren't read yet")
        show = (lambda v: str(v + 1)) if kind == "sens" else (lambda v: CURVES[v] if v < 4 else f"? ({v})")
        what = "Pad sensitivity" if kind == "sens" else "Velocity curve"
        return self._start(addr, [old], [raw], f"OTHER · {what} PAD{pad + 1}: {show(old)} → {show(raw)}")

    def _refuse(self, why):
        self.message.emit(why)
        self.updated.emit()             # the controls go back to what the MPC has
        return False

    def _start(self, addr, old, new, say):
        why = self.why_not()
        if why:
            return self._refuse(why)
        if new == old:
            return True
        self._job = {"addr": addr, "old": old, "new": new, "say": say}
        self.link.peek(addr, len(old), "unit:w:chk")
        return True

    def _on_reply(self, tag, d):
        b = list(d.get("bytes") or [])
        if tag.startswith("unit:r:"):
            addr = int(tag[7:], 16)
            self._reading.discard(addr)
            if not d.get("timeout") and b:
                for i, v in enumerate(b):
                    self.mem[addr + i] = v
                if not self._reading:
                    import time
                    self.read_at = time.time()
                    self.updated.emit()
            return
        j = self._job
        if j is None or not tag.startswith("unit:w:"):
            return
        if d.get("timeout"):
            self._job = None
            self.message.emit(f"{j['say']}: the MPC didn't answer, check its screen")
            self.refresh()
            return
        what = tag[7:]
        if what == "chk":
            if b[:len(j["old"])] != j["old"]:               # changed on the MPC since we read it: the MPC wins
                self._job = None
                for i, v in enumerate(b):
                    self.mem[j["addr"] + i] = v
                self.message.emit("That setting was just changed on the MPC: kept the MPC's")
                self.updated.emit()
                return
            self.link.poke(j["addr"], j["new"], "unit:w:poke")
        elif what == "poke":
            self.link.peek(j["addr"], len(j["new"]), "unit:w:back")
        elif what == "back":
            self._job = None
            for i, v in enumerate(b):
                self.mem[j["addr"] + i] = v
            if b[:len(j["new"])] == j["new"]:
                self.message.emit(j["say"] + " (on the MPC: in its memory; it keeps it when switched off)")
                self.logged.emit(j["say"])
                if self.link.track_ops:
                    self.link.track_op(P.TOP_REDRAW, 0, 0, None)    # the MPC's screen shows the new value
            else:
                self.message.emit(f"{j['say']}: the MPC has something else now, check its screen")
            self.updated.emit()


class Poller(QObject):
    """Reads the MPC's settings every few seconds while someone looks (the Options window)."""

    def __init__(self, unit, every_ms=3000):
        super().__init__(unit)
        self.unit = unit
        self.timer = QTimer(self)
        self.timer.setInterval(every_ms)
        self.timer.timeout.connect(unit.refresh)

    def watch(self, on):
        if on:
            self.unit.refresh()
            self.timer.start()
        else:
            self.timer.stop()
