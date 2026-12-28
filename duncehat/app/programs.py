"""
programs.py - the PROGRAMS view of the SAMPLE + PROG page: one program in the MPC's memory, live.

Built 28 Dec 2026 (the last 1.0 feature, v1-plan-2026-12-28). SamplePage (sampleedit.py) puts a program list on the
left; picking a program there shows this view, "+ New from WAV…" shows the sample editor instead.

    SampleMap     walks the MPC's sample list (sample manager 0x8848ED30, load-sample-findings §3) and keeps, per
                  sample name: frames, mono / stereo, start, end. Read-only. Pads refer to samples BY NAME
                  (case-insensitive, 16 chars), so that's how a pad finds its sample's start / end
    find_copy     the app's own copy of a sample: Documents/duncehatOS/bounces/<PROGRAM>/<SAMPLE>.WAV, and the break
                  it was cut from when the bounce saved it (_duncehat/source.wav + cuts.json, bounces from 28 Dec on)
    card_copy     else a WAV copied from the MPC's card ("Get WAVs from card", sampleedit.fetch_card):
                  Documents/duncehatOS/card copies/<SAMPLE>.WAV. The card has what was SAVED, the memory what is
                  LOADED: a length that differs from the MPC's own is shown as a warning
    ProgramsView  12 big pads (MPC layout) + the 48-pad strip, the chosen pad's waveform (only with a copy: nothing
                  is read over MIDI for audio in 1.0), and the PAD panel's settings (progedit.PadPanel, no grid).
                  Pressing a pad plays it ON THE MPC (its own program, a MIDI note); a browsed program can't sound on
                  the MPC (its pads play the current program), so then the PC plays the app's copy if there is one

Start / end: shown, and TRIMMED from the app (28 Dec: Rufus wants fast sample editing before 1.0). Drag S / E on the
waveform or type them in the Start / End boxes; TrimWriter writes them into the sample's block, exactly where the MPC's
TRIM page writes (HW 28 Dec: Trim st 20000 -> 60000 on the MPC showed up in the block within 2 s). The blocks move
when the OS deletes or compacts samples, so each write first checks: lock (MGR+0x24) 0, the block at that address
still has this sample's name + length, then POKE start + end (8 bytes), then reads them back. Not the same sample
there any more = nothing written, the list is walked again. Like every edit in the MPC's memory: SAVE on the MPC.
Start / end belong to the SAMPLE (every pad / program that plays it hears the trim), so only the MPC's own program
can trim, with LIVE EDIT on.
"""
import json
import os
import struct
import time

import numpy as np
from PySide6.QtCore import Qt, QObject, QTimer, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox, QSpinBox

import wavio as W
from padviews import PadGrid, PadStrip, PadWave
from progedit import PadPanel, pad_label, PROG_IDX   # noqa: F401 (PROG_IDX: sampleedit's ● read)
from theme import C

SMP_MGR = 0x8848ED30                 # sample manager: +0 first block, +4 limit, +8 current sample, +0x24 lock counter
HDR = 0x28                           # block bytes we read: +0 size, +4 name (16), +0x18 frames, +0x1C R stride,
                                     # +0x20 start, +0x24 end
MAX_SAMPLES = 512                    # safety cap for the walk
WATCH_MS = 2000                      # re-read the chosen pad's sample header (TRIM on the MPC) this often ...
WATCH_MS_PLAYING = 6000              # ... less often while the MPC plays
SIDE = "_duncehat"                   # bounce sidecar folder (only in the local copy, never on the card)


class SampleMap(QObject):
    """Walks the sample list. A failed walk says why (self.why) and, while auto is on (the PROGRAMS view is shown),
    tries again after RETRY_MS, up to TRIES times. HW 28 Dec: the first walk failed once and was never retried,
    so the pads said "reading the MPC's sample list…" for ever."""
    ready = Signal()
    changed = Signal()                   # busy / why changed (the info line follows)
    RETRY_MS = 3000
    TRIES = 3

    def __init__(self, link, tag="seqsx"):
        super().__init__()
        self.link = link
        self.tag = tag                   # must start with "seq" (link.py only passes those replies on)
        self.samples = {}                # NAME (upper) -> {name, frames, stereo, start, end, addr}
        self.done = False                # a walk finished (maybe partial: see why)
        self.busy = False
        self.auto = False                # retry by itself after a failure
        self.why = ""                    # the last problem, for the info line ("" = none)
        self.when = 0.0                  # time of the last finished walk
        self.attempted = False           # a walk was sent at least once
        self._gen = 0
        self._one = None                 # refresh(): the sample whose header is being re-read
        self._one_n = 0
        self._tries = 0
        self._retry = QTimer(self, singleShot=True, interval=self.RETRY_MS)
        self._retry.timeout.connect(lambda: self.walk(again=True))
        link.peek_reply.connect(self._on_reply)

    def _dbg(self, text):
        if getattr(self.link, "seq_debug", False):
            print(f"[samples {time.strftime('%H:%M:%S')}] {text}", flush=True)

    def get(self, name):
        return self.samples.get((name or "").strip().upper())

    @property
    def waiting(self):
        """A retry is lined up."""
        return self._retry.isActive()

    def walk(self, again=False):
        L = self.link
        if not again:
            self._tries = 0
        if self.busy:
            return False
        if not L.connected or L.recording:
            self._fail("the MPC is " + ("recording" if L.recording else "not connected"), retry=L.connected)
            return False
        self.busy = True
        self.attempted = True
        self._retry.stop()
        self._gen += 1
        self._found, self._n, self._t0 = {}, 0, time.time()
        self._dbg(f"walk {self._gen} (try {self._tries + 1})")
        L.peek(SMP_MGR, HDR, f"{self.tag}:mgr{self._gen}")
        self.changed.emit()
        return True

    def refresh(self, name):
        """Read ONE sample's header again (start / end change when you trim on the MPC: HW 28 Dec, the app kept
        the values of the first walk). Not the sample at that address any more (deleted / moved) -> a full walk."""
        smp = self.get(name)
        L = self.link
        if not smp or self.busy or self._one or not L.connected or L.recording:
            return False
        self._one, self._one_buf = smp["name"].upper(), b""
        self._one_n += 1
        self._peek_one()
        return True

    def _peek_one(self):
        a = self.samples[self._one]["addr"] + len(self._one_buf)
        self.link.peek(a, min(self.link.peek_max, HDR - len(self._one_buf)), f"{self.tag}:one{self._one_n}")

    def _on_one(self, d):
        key = self._one
        if d.get("timeout") or key not in self.samples:
            self._one = None
            return
        self._one_buf += bytes(d.get("bytes") or [])
        if len(self._one_buf) < HDR:
            self._peek_one()
            return
        b, self._one = self._one_buf, None
        name = b[4:20].split(b"\0")[0].decode("latin-1").strip()
        size = struct.unpack_from("<I", b, 0)[0]
        if name.upper() != key or size < 0x100:
            self._dbg(f"refresh {key}: block now holds '{name}' (size 0x{size:X}): the list changed, walking again")
            self.walk()
            return
        frames, stride, start, end = struct.unpack_from("<IIII", b, 0x18)
        smp = self.samples[key]
        new = {"frames": frames, "stereo": bool(stride), "start": start, "end": end}
        if any(smp[k] != v for k, v in new.items()):
            self._dbg(f"refresh {key}: start {smp['start']} -> {start}, end {smp['end']} -> {end}, frames {frames}")
            smp.update(new)
            self.ready.emit()

    def _peek_hdr(self):
        a = self._blk + len(self._buf)
        self.link.peek(a, min(self.link.peek_max, HDR - len(self._buf)), f"{self.tag}:h{self._gen}")

    def _fail(self, why, retry=True):
        self.busy = False
        self.why = why
        self._dbg(f"walk failed: {why}")
        if retry and self.auto and self._tries < self.TRIES:
            self._tries += 1
            self._retry.start()
        self.changed.emit()

    def _finish(self, why=""):
        self.busy = False
        self.samples, self.done, self.when, self.why = self._found, True, time.time(), why
        self._dbg(f"walk done: {len(self._found)} samples in {time.time() - self._t0:.1f} s" + (f" ({why})" if why else ""))
        self.ready.emit()
        self.changed.emit()

    def _on_reply(self, tag, d):
        if not tag.startswith(self.tag + ":"):
            return
        what = tag[len(self.tag) + 1:]
        if what.startswith("one"):
            if self._one and what == f"one{self._one_n}":
                self._on_one(d)
            return
        if not self.busy:
            return
        if not what.endswith(str(self._gen)):
            return                                   # from an older walk
        if d.get("timeout"):
            self._fail(f"the MPC didn't answer the sample-list read ({'header' if what.startswith('mgr') else f'sample {self._n + 1}'})")
            return
        if self.link.recording:
            self._fail("the MPC started recording")
            return
        b = bytes(d.get("bytes") or [])
        if what.startswith("mgr"):
            if len(b) < HDR:
                self._fail(f"short reply from the MPC ({len(b)} of {HDR} bytes)")
                return
            first, self._limit = struct.unpack_from("<II", b, 0)
            lock = struct.unpack_from("<I", b, 0x24)[0]
            self._dbg(f"manager: first 0x{first:08X}, limit 0x{self._limit:08X}, lock {lock}")
            if lock and self._tries < self.TRIES:    # the OS may be moving blocks: wait a moment. After TRIES
                self._fail(f"the MPC was busy with its samples (lock {lock})")   # walk anyway: reads can't hurt,
                return                                                          # the block checks catch a mess
            if not 0x88000000 <= first < self._limit:
                self._fail(f"the sample list doesn't look right (first block 0x{first:08X}, limit "
                           f"0x{self._limit:08X})", retry=False)
                return
            self._blk, self._buf = first, b""
            self._peek_hdr()
        elif what.startswith("h"):
            self._buf += b
            if len(self._buf) < HDR:
                self._peek_hdr()
                return
            size = struct.unpack_from("<I", self._buf, 0)[0]
            if size == 0:
                self._finish()
                return
            if size < 0x100 or self._blk + size > self._limit or self._n >= MAX_SAMPLES:
                self._finish(f"stopped at sample {self._n + 1}: block size 0x{size:X} doesn't look right")
                return
            name = self._buf[4:20].split(b"\0")[0].decode("latin-1").strip()
            frames, stride, start, end = struct.unpack_from("<IIII", self._buf, 0x18)
            if name:
                self._found.setdefault(name.upper(), {"name": name, "frames": frames, "stereo": bool(stride),
                                                      "start": start, "end": end, "addr": self._blk})
            self._blk += size
            self._n += 1
            self._buf = b""
            self._peek_hdr()


class TrimWriter(QObject):
    """write(name, start, end): one guarded write of a sample's start + end (see the module text). While one is out,
    a new ask replaces the waiting one (a drag sends many: only the last matters)."""
    done = Signal(str, int, int)         # sample name, start, end: read back OK
    failed = Signal(str)                 # why (nothing or not all written)
    MIN = 16                             # frames: start stays this far before end

    def __init__(self, link, smap, tag="seqst"):
        super().__init__()
        self.link, self.smap, self.tag = link, smap, tag
        self.job = None
        self.next = None
        self._n = 0
        link.peek_reply.connect(self._on_reply)

    @property
    def busy(self):
        return self.job is not None or self.next is not None

    def write(self, name, start, end):
        self.next = (name, int(start), int(end))
        if self.job is None:
            self._start()

    def _start(self):
        if self.next is None:
            return
        name, start, end = self.next
        self.next = None
        smp = self.smap.get(name)
        if smp is None:
            self.failed.emit(f"{name}: not in the MPC's sample list (read it again?): nothing written")
            return
        end = min(end, smp["frames"] - 1)
        start = max(0, min(start, end - self.MIN))
        self._n += 1
        self.job = {"name": smp["name"], "key": smp["name"].upper(), "start": start, "end": end,
                    "addr": smp["addr"], "frames": smp["frames"], "buf": b""}
        self.link.peek(SMP_MGR + 0x24, 4, f"{self.tag}:lock{self._n}")

    def _fail(self, why):
        self.job = None
        self.next = None                 # (a newer ask after a failure would repeat it: let the user try again)
        self.failed.emit(why)

    def _on_reply(self, tag, d):
        if not tag.startswith(self.tag + ":") or not self.job:
            return
        what = tag[len(self.tag) + 1:]
        if not what.endswith(str(self._n)):
            return
        j = self.job
        if d.get("timeout"):
            self._fail(f"{j['name']}: the MPC didn't answer: trim maybe not changed (check on the MPC)"
                       if what.startswith(("set", "chk")) else f"{j['name']}: the MPC didn't answer: nothing written")
            return
        if self.link.recording:
            self._fail("The MPC is recording: no changes now")
            return
        b = bytes(d.get("bytes") or [])
        if what.startswith("lock"):
            if len(b) < 4 or struct.unpack("<I", b[:4])[0]:
                self._fail(f"{j['name']}: the MPC is busy with its samples right now: nothing written, try again")
                return
            self._peek_hdr()
        elif what.startswith("hdr"):
            j["buf"] += b
            if len(j["buf"]) < HDR:
                self._peek_hdr()
                return
            h = j["buf"]
            name = h[4:20].split(b"\0")[0].decode("latin-1").strip()
            frames = struct.unpack_from("<I", h, 0x18)[0]
            if name.upper() != j["key"] or frames != j["frames"] or struct.unpack_from("<I", h, 0)[0] < 0x100:
                self.smap.walk()
                self._fail(f"{j['name']} isn't where it was in the MPC's memory any more (samples loaded or "
                           f"deleted?): nothing written, reading the list again: try once more")
                return
            self.link.poke(j["addr"] + 0x20, list(struct.pack("<II", j["start"], j["end"])), f"{self.tag}:set{self._n}")
        elif what.startswith("set"):
            self.link.peek(j["addr"] + 0x20, 8, f"{self.tag}:chk{self._n}")
        elif what.startswith("chk"):
            self.job = None
            if b[:8] != struct.pack("<II", j["start"], j["end"]):
                self.next = None
                self.failed.emit(f"{j['name']}: the MPC did not keep the trim (read back {b[:8].hex()})")
                return
            smp = self.smap.samples.get(j["key"])
            if smp:
                smp["start"], smp["end"] = j["start"], j["end"]
            self.done.emit(j["name"], j["start"], j["end"])
            self._start()

    def _peek_hdr(self):
        j = self.job
        self.link.peek(j["addr"] + len(j["buf"]), min(self.link.peek_max, HDR - len(j["buf"])), f"{self.tag}:hdr{self._n}")


def _ci(folder, name):
    """Entry of folder whose name matches name, case-insensitive (the MPC ignores case), or None."""
    try:
        for e in os.listdir(folder):
            if e.lower() == name.lower():
                return os.path.join(folder, e)
    except OSError:
        pass
    return None


def find_copy(root, prog, sample):
    """The app's copy of a pad's sample -> {"wav", "folder", "source", "cuts"} (source / cuts None for older
    bounces), or None. Looks in bounces/<prog>/ first, then in every bounce folder (newest first)."""
    sample = (sample or "").strip()
    if not sample or not root or not os.path.isdir(root):
        return None
    folders = []
    own = _ci(root, (prog or "").strip()) if prog else None
    if own:
        folders.append(own)
    try:
        others = [os.path.join(root, e) for e in os.listdir(root)]
    except OSError:
        others = []
    others = sorted((f for f in others if os.path.isdir(f) and f != own), key=os.path.getmtime, reverse=True)
    for folder in folders + others:
        wav = _ci(folder, sample + ".WAV")
        if wav:
            side = os.path.join(folder, SIDE)
            src, cuts = os.path.join(side, "source.wav"), os.path.join(side, "cuts.json")
            ok = os.path.isfile(src) and os.path.isfile(cuts)
            return {"wav": wav, "folder": folder, "source": src if ok else None, "cuts": cuts if ok else None}
    return None


def card_copy(root, sample):
    """A WAV fetched from the MPC's card for this sample name, as find_copy's dict (no break), or None."""
    sample = (sample or "").strip()
    wav = _ci(root, sample + ".WAV") if sample and root and os.path.isdir(root) else None
    return {"wav": wav, "folder": root, "source": None, "cuts": None, "card": True} if wav else None


def wav_info(path):
    """(frames, channels, rate) from a WAV's chunk headers, without reading the audio (card files: slow USB)."""
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise W.WavError("not a WAV file")
        ch = rate = align = None
        while True:
            h = f.read(8)
            if len(h) < 8:
                break
            cid, n = h[:4], struct.unpack("<I", h[4:])[0]
            if cid == b"fmt ":
                body = f.read(n)
                _tag, ch, rate, _br, align = struct.unpack_from("<HHIIH", body, 0)
                f.seek(n & 1, 1)
            elif cid == b"data":
                if not align:
                    raise W.WavError("data before fmt")
                return n // align, ch, rate
            else:
                f.seek(n + (n & 1), 1)
    raise W.WavError("WAV without fmt or data chunk")


def sidecar(source, slices, src_name):
    """Files for bounces/<PROGRAM>/_duncehat/: the whole break + where each slice came from (sampleedit.bounce).
    slices = [(name, pad, start, end)] in frames of source."""
    cuts = {"source": src_name, "frames": int(len(source)),
            "slices": [{"name": n, "pad": int(p), "start": int(a), "end": int(b)} for n, p, a, b in slices]}
    return [(f"{SIDE}/source.wav", W.wav_bytes(source)), (f"{SIDE}/cuts.json", json.dumps(cuts, indent=1).encode())]


class ProgramsView(QWidget):
    message = Signal(str)
    fetch = Signal()                             # "Get WAVs from card" clicked (SamplePage runs it: it has the USB)
    logged = Signal(str)                         # history line (a trim)

    def __init__(self, link, parent=None):
        super().__init__(parent)
        self.link = link
        self.copies_dir = lambda: None           # set by SamplePage: the bounce folder
        self.card_dir = lambda: None             # set by SamplePage: where "Get WAVs from card" puts its copies
        self.play_audio = lambda data: None      # set by SamplePage: play float frames on the PC
        self.active = False
        self._audio = {}                         # path -> (mtime, float frames x ch)
        self._mpc_note = None                    # note sent to the MPC by a pad press (note off on release)
        self.smap = SampleMap(link)
        self.trim = TrimWriter(link, self.smap)
        self._k, self._a = 1.0, 0                # shown audio -> MPC frames: (shown - _a) / _k
        self._pending = None                     # (sample, start, end) waiting for the debounce
        self._trim_from = None                   # (sample, start, end) before this trim gesture (history line)
        self._trim_t = QTimer(self, singleShot=True, interval=80)
        self._trim_t.timeout.connect(self._flush_trim)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        head = QHBoxLayout()
        self.title = QLabel("—")
        self.title.setStyleSheet(f"font-size: 16px; font-weight: 900; color: {C['label']};")
        self.badge = QLabel("")
        head.addWidget(self.title)
        head.addSpacing(10)
        head.addWidget(self.badge)
        head.addStretch(1)
        self.card_btn = QPushButton("Get WAVs from card")
        self.card_btn.setToolTip("Copies the WAV of every sample in the MPC's memory that this PC doesn't have yet\n"
                                 "(Documents/duncehatOS/card copies): Card → PC, copy, Card → MPC. Then the pads show "
                                 "waveforms.\nAll here already = no card trip. Shift+click = look on the card anyway.\n"
                                 "The MPC can't play while its card is on the PC. Nothing is written to the card")
        self.card_btn.clicked.connect(self.fetch)
        self.card_state = QLabel("")                 # "295 / 295 WAVs": how many samples have a WAV on this PC
        self.card_state.setToolTip("Samples in the MPC's memory that have a WAV on this PC (bounce copies + card "
                                   "copies)\n(or that weren't on the card last time). Green = nothing to get")
        head.addWidget(self.card_state)
        head.addSpacing(6)
        head.addWidget(self.card_btn)
        head.addSpacing(8)
        self.live_btn = QPushButton("LIVE EDIT")
        self.live_btn.setCheckable(True)
        self.live_btn.setToolTip("The same switch as in SEQ + TRACK: on = pad changes go straight into the MPC's "
                                 "memory\n(not the card: SAVE on the MPC to keep them)")
        head.addWidget(self.live_btn)
        lay.addLayout(head)

        self.wave = PadWave()
        self.wave.setMinimumHeight(160)          # all the height the pads + settings don't need (Rufus 28 Dec: was
        lay.addWidget(self.wave, 1)              # capped at 190 px, half the page stayed empty)
        wrow = QHBoxLayout()
        self.info = QLabel("")
        self.info.setStyleSheet(f"color: {C['text_dim']};")
        self.info.setWordWrap(True)
        self.whole_cb = QCheckBox("Whole break")
        self.whole_cb.setToolTip("Show the break this slice was cut from (bounces made by this app since 28 Dec)")
        self.whole_cb.setChecked(True)
        self.whole_cb.setEnabled(False)
        self.whole_cb.toggled.connect(lambda _on: self.show_pad())
        wrow.addWidget(self.info, 1)
        self.start_sb, self.end_sb = QSpinBox(), QSpinBox()
        for lab, sb in (("Start", self.start_sb), ("End", self.end_sb)):
            sb.setRange(0, 0x7FFFFFFF)
            sb.setKeyboardTracking(False)            # (written on Enter / leaving the box, not per digit)
            sb.setMinimumWidth(96)
            sb.valueChanged.connect(self._spin_changed)
            wrow.addWidget(QLabel(lab))
            wrow.addWidget(sb)
        self.whole_btn = QPushButton("Whole")
        self.whole_btn.setToolTip("Trim back to the whole sample (start 0, end the last frame)")
        self.whole_btn.clicked.connect(self._whole)
        wrow.addWidget(self.whole_btn)
        wrow.addSpacing(10)
        self.fit_btn = QPushButton("Fit")
        self.fit_btn.setToolTip("Show it all (or double-click the wave). Ctrl+wheel = zoom at the mouse, wheel = scroll")
        self.fit_btn.clicked.connect(lambda: self.wave.fit())
        self.se_btn = QPushButton("S–E")
        self.se_btn.setToolTip("Zoom to the part between S and E")
        self.se_btn.clicked.connect(self._zoom_se)
        wrow.addWidget(self.fit_btn)
        wrow.addWidget(self.se_btn)
        wrow.addSpacing(10)
        self.stereo_cb = QCheckBox("Stereo view")
        self.stereo_cb.setToolTip("Left and right channel in their own lanes (stereo samples only)")
        self.stereo_cb.setEnabled(False)
        self.stereo_cb.toggled.connect(lambda on: self.wave.set_stereo(on))
        wrow.addWidget(self.stereo_cb)
        wrow.addWidget(self.whole_cb)
        lay.addLayout(wrow)

        bot = QHBoxLayout()
        left = QVBoxLayout()
        self.grid = PadGrid(pad_w=124, pad_h=62)
        self.strip = PadStrip()
        left.addWidget(self.grid)
        left.addWidget(self.strip)
        bot.addLayout(left)
        self.panel = PadPanel(link, tag="seqsp", grid=False)     # own tags ("seq…"); its program box stays hidden
        bot.addWidget(self.panel, 1)
        lay.addLayout(bot, 0)                    # (its own height only: the wave gets the rest)

        self.names = [""] * 48
        self._names_prog = None              # the program self.names belong to
        self.grid.hit.connect(self.press)
        self.grid.released.connect(self.release)
        self.grid.bank_changed.connect(lambda _b: self._sync_pads())
        self.strip.picked.connect(self.pick)
        live = self.panel.live
        live.names.connect(self._names)
        live.loaded.connect(lambda _p, _r: (self._sync_pads(), self.show_pad()))
        live.status.connect(lambda _t: self._head())
        for b in self.panel.layer_btns:
            b.clicked.connect(lambda _=False: self.show_pad())
        self.smap.ready.connect(self.show_pad)
        self.smap.changed.connect(self.show_pad)
        self.wave.trim_moved.connect(self._wave_moved)
        self.wave.trim_done.connect(self._flush_trim)
        self.trim.done.connect(self._trim_done)
        self.trim.failed.connect(self._trim_failed)
        link.state_changed.connect(self.show_pad)
        # the chosen pad's start / end follow edits on the MPC (its TRIM page): one header read every WATCH_MS
        self._watch_t = QTimer(self, interval=WATCH_MS)
        self._watch_t.timeout.connect(self._watch)
        self._last_watch = 0.0
        link.state_changed.connect(self._head)
        self._sync_pads()

    def set_fetching(self, on):
        self.card_btn.setEnabled(not on)
        self.card_btn.setText("Getting WAVs…" if on else "Get WAVs from card")
        if not on:
            self.show_pad()

    def flash_card_btn(self, text):
        """A short answer ON the button (the status line is easy to miss), back after 3 s."""
        self.card_btn.setText(text)
        QTimer.singleShot(3000, lambda: self.card_btn.isEnabled() and self.card_btn.setText("Get WAVs from card"))

    def set_card_state(self, have, total):
        if not total:
            self.card_state.setText("")
            return
        ok = have >= total
        self.card_state.setText(f"{'✓ ' if ok else ''}{have} / {total} WAVs")
        self.card_state.setStyleSheet(f"color: {C['accent'] if ok else C['text_dim']}; font-weight: bold;")

    def wanted(self):
        """Sample names to look for on the card: all samples in the MPC's memory (+ this program's pads)."""
        names = {s["name"].upper(): s["name"] for s in self.smap.samples.values()}
        for n in self.names:
            if n:
                names.setdefault(n.upper(), n)
        return names

    # ---- state
    @property
    def live(self):
        return self.panel.live

    def set_active(self, on):
        self.active = on
        self.smap.auto = on
        self._watch_t.start() if on else self._watch_t.stop()
        self.panel.set_active(on)
        if on:
            self.panel._enable()
            if not self.smap.done:
                self.smap.walk()
        elif self._mpc_note is not None:
            self.release(None)

    def program_list_changed(self):
        """SamplePage: the program list changed (a LOAD on the MPC): samples may have come or gone."""
        if self.active:
            self.smap.walk()

    def _head(self):
        live = self.live
        name = live.prog_name or (f"#{live.prog:02d}" if live.prog is not None else "—")
        self.title.setText(f"{name}")
        if live.prog is None:
            self.badge.setText("")
        elif live.browsing:
            self.badge.setText("read-only · the MPC plays another program")
            self.badge.setStyleSheet(f"color: {C['danger']}; font-weight: bold;")
        else:
            on = self.link.allow_writes
            self.badge.setText("● the MPC's program" + ("  ·  LIVE EDIT on" if on else ""))
            self.badge.setStyleSheet(f"color: {C['accent']}; font-weight: bold;")

    # ---- pads
    def _names(self, names):
        self.names = list(names)
        self._names_prog = self.live.prog
        self._sync_pads()
        self.show_pad()

    def _sync_pads(self):
        cur = self.live.pad
        names = self.names if self._names_prog == self.live.prog else [""] * 48   # (another program's names: not
        self.grid.set_names({p: n for p, n in enumerate(names) if n}, cur)       #  under this one's title)
        self.strip.set_state([bool(n) for n in names], self.grid.bank, cur)

    def pick(self, pad):
        """Choose a pad without playing it (strip click, list keys)."""
        if pad // 12 != self.grid.bank:
            self.grid.show_bank(pad // 12)
        self.panel.select_pad(pad)
        self._sync_pads()
        self.show_pad()
        self.smap.refresh(self._sample_name())          # its start / end as they are NOW

    def _watch(self):
        L = self.link
        now = time.time()
        if L.allow_writes != getattr(self, "_writes_seen", None):   # LIVE EDIT switched elsewhere (SEQ + TRACK,
            self._writes_seen = L.allow_writes                     # a skin): there's no signal for it
            self._head()
            self.show_pad()
        if not self.active or L.recording or (L.playing and now - self._last_watch < WATCH_MS_PLAYING / 1000):
            return
        w = getattr(L, "worker", None)
        if w is not None and len(getattr(w, "reqs", ())) > 2:
            return                                          # the link is busy (reads / writes): next time
        if self.wave.drag or self.trim.busy or self._pending:
            return                                          # we're trimming: don't pull the old values back in
        self._last_watch = now
        self.smap.refresh(self._sample_name())

    def press(self, pad):
        self.pick(pad)
        L = self.link
        if L.connected and not L.recording and not self.live.browsing:
            self.release(None)
            self._mpc_note = pad
            L.play_pad_note(pad, 100, True)          # the MPC plays its own pad (its own program = the one shown)
        else:
            data = self._load(self._copy(pad))
            if data is not None:
                self.play_audio(data)

    def release(self, _pad):
        if self._mpc_note is not None:
            self.link.play_pad_note(self._mpc_note, 0, False)
            self._mpc_note = None

    def key_pad(self, k):
        """Keys Z X C / A S D / Q W E / 1 2 3 (k = 0..11 in the bank on screen): play it, note off shortly after."""
        pad = self.grid.bank * 12 + k
        self.press(pad)
        if self._mpc_note is not None:
            QTimer.singleShot(180, lambda: self.release(pad))

    # ---- the chosen pad: copy, waveform, start / end
    def _sample_name(self, pad=None):
        rec = self.live.rec if (pad is None or pad == self.live.pad) else None
        if rec:
            return rec["names"][self.panel.layer]
        return self.names[pad if pad is not None else self.live.pad] if self.panel.layer == 0 else ""

    def _copy(self, pad=None):
        name = self._sample_name(pad)
        return find_copy(self.copies_dir(), self.live.prog_name, name) or card_copy(self.card_dir(), name)

    def _load(self, copy, which="wav"):
        path = copy and copy.get(which)
        if not path:
            return None
        try:
            mt = os.path.getmtime(path)
            hit = self._audio.get(path)
            if hit and hit[0] == mt:
                return hit[1]
            data, rate = W.read_wav(path)
            raw = len(data)
            data, _notes = W.for_mpc(data, rate)
        except (OSError, W.WavError):
            return None
        self._audio[path] = (mt, data, raw)
        return data

    def _raw_frames(self, path):
        hit = self._audio.get(path)
        return hit[2] if hit else None

    # ---- trim (start / end of the sample, written into the MPC)
    def can_trim(self, smp):
        L = self.link
        if smp is None:
            return False, "start / end not read from the MPC yet"
        if not L.connected:
            return False, "The MPC is not connected"
        if not L.allow_writes:
            return False, "LIVE EDIT is off: switch it on (top right) to trim on the MPC"
        if L.recording:
            return False, "The MPC is recording: no changes now"
        if self.live.browsing:
            return False, "Another program than the MPC's: read-only (pick the ● one in the list to trim)"
        return True, ""

    def _ask_trim(self, start, end):
        name = self._sample_name()
        smp = self.smap.get(name)
        ok, why = self.can_trim(smp)
        if not ok:
            self.message.emit(why)
            self.show_pad()                          # (put the old values back)
            return
        end = min(int(end), smp["frames"] - 1)
        start = max(0, min(int(start), end - TrimWriter.MIN))
        if self._trim_from is None or self._trim_from[0] != smp["name"]:
            self._trim_from = (smp["name"], smp["start"], smp["end"])
        self._pending = (smp["name"], start, end)
        self._trim_t.start()

    def _wave_moved(self, s, e):
        k = self._k or 1.0
        self._ask_trim(round(s / k), round(e / k) - 1)
        smp = self.smap.get(self._sample_name())
        if smp and self._pending:                    # the boxes + line follow the drag at once
            self._show_trim(smp, self._pending[1], self._pending[2])

    def _spin_changed(self, _v):
        if getattr(self, "_spin_quiet", False):
            return
        self._ask_trim(self.start_sb.value(), self.end_sb.value())

    def _zoom_se(self):
        w = self.wave
        if w.mono is not None and w.mpc:
            a = w.region[0]
            w.zoom_to(a + w.mpc[0], a + w.mpc[1])

    def _whole(self):
        smp = self.smap.get(self._sample_name())
        if smp:
            self._ask_trim(0, smp["frames"] - 1)
            self._flush_trim()

    def _flush_trim(self):
        self._trim_t.stop()
        if self._pending:
            name, s, e = self._pending
            self._pending = None
            self.trim.write(name, s, e)

    def _trim_done(self, name, s, e):
        if self.trim.busy or self.wave.drag or self._pending:
            return                                   # more on the way: one history line at the end
        f = self._trim_from
        self._trim_from = None
        if f and f[0] == name and (f[1], f[2]) != (s, e):
            parts = ([f"start {f[1]} → {s}"] if f[1] != s else []) + ([f"end {f[2]} → {e}"] if f[2] != e else [])
            self.logged.emit(f"Trim {name}: " + ", ".join(parts))
        self.show_pad()

    def _trim_failed(self, why):
        self._pending = self._trim_from = None
        self.message.emit(why)
        self.show_pad()

    def _show_trim(self, smp, start, end):
        """The Start / End boxes (without writing back what we show)."""
        self._spin_quiet = True
        for sb, v in ((self.start_sb, start), (self.end_sb, end)):
            sb.setMaximum(max(0, smp["frames"] - 1))
            if not sb.hasFocus() or self.wave.drag:
                sb.setValue(v)
        self._spin_quiet = False

    def show_pad(self):
        if self.wave.drag:
            return                                   # (the wave shows the drag; the rest catches up on release)
        pad = self.live.pad
        if self.live.rec is None:
            self.whole_cb.setEnabled(False)
            self.wave.clear(f"{pad_label(pad)} · reading the MPC…" if self.link.connected else "The MPC is not connected")
            self.info.setText("")
            return
        name = self._sample_name()
        if not name:
            self.whole_cb.setEnabled(False)
            self.wave.clear(f"{pad_label(pad)}: no sample" + (f" on layer {self.panel.layer + 1}" if self.panel.layer else ""))
            self.info.setText("")
            return
        smp = self.smap.get(name)
        if smp is None and self.smap.done and self.active and time.time() - self.smap.when > 10:
            self.smap.walk()                             # a sample we haven't seen: loaded since the last walk?
        bits = [f"{pad_label(pad)} · {name}"]
        mpc = None
        ok, why = self.can_trim(smp)
        busy = self.trim.busy or self._pending
        for w in (self.start_sb, self.end_sb, self.whole_btn):
            w.setEnabled(ok)
            w.setToolTip("" if ok else why)
        self.wave.editable = ok
        self.wave.setToolTip("Drag S / E to trim (written into the MPC: SAVE on the MPC to keep it)" if ok else why)
        if smp and not busy:
            self._show_trim(smp, smp["start"], smp["end"])
        self._k, self._a = 1.0, 0
        if smp:
            sec = smp["frames"] / W.MPC_RATE
            bits.append(f"{sec:.3f} s · {'stereo' if smp['stereo'] else 'mono'}")
            whole = smp["start"] == 0 and smp["end"] >= smp["frames"] - 1
            bits.append("start / end: the whole sample" if whole else
                        f"start {smp['start']} · end {smp['end']} (of {smp['frames']} frames)")
            mpc = (smp["start"], smp["end"] + 1)
        elif self.smap.busy:
            bits.append("start / end: reading the MPC's sample list…")
        elif not self.smap.done:
            if self.active and not self.smap.attempted and self.link.connected:
                self.smap.walk()                         # never started (opened before the link was up?)
            bits.append(f"start / end: not read ({self.smap.why or 'not yet'})"
                        + (" · trying again…" if self.smap.waiting else ""))
        else:
            bits.append("not in the MPC's sample list (the pad plays nothing)")
            if self.smap.why:
                bits.append(self.smap.why)
        copy = self._copy()
        cuts = None
        if copy and copy["cuts"]:
            try:
                with open(copy["cuts"], encoding="utf-8") as f:
                    cuts = json.load(f)
            except (OSError, ValueError):
                cuts = None
        mine = next((s for s in (cuts or {}).get("slices", []) if s["name"].upper() == name.upper()), None)
        self.whole_cb.setEnabled(bool(mine))
        if copy is None:
            self.wave.clear(f"No copy of {name} on this PC: bounce it from this app, or click \"Get WAVs from card\"")
        elif mine and self.whole_cb.isChecked() and self._load(copy, "source") is not None:
            src = self._load(copy, "source")
            region = (mine["start"], mine["end"])
            rel = (mpc[0], min(mpc[1], region[1] - region[0])) if mpc else None
            others = [s["start"] for s in cuts["slices"] if s is not mine]
            self.wave.set_audio(src, region, rel, others, key=(copy["source"], name))
            self._k, self._a = 1.0, region[0]
            bits.append(f"cut from {cuts.get('source', '?')}")
        else:
            data = self._load(copy)
            raw = self._raw_frames(copy["wav"]) if data is not None else None
            if data is None:
                self.wave.clear(f"Couldn't read {copy['wav']}")
            else:
                k = len(data) / raw if raw else 1.0          # (a 22 kHz file: shown at 44.1 kHz, start / end along)
                shown = (round(mpc[0] * k), round(mpc[1] * k)) if mpc else None
                self.wave.set_audio(data, None, shown, key=(copy["wav"], name))
                self._k = k
            if smp and raw is not None and raw != smp["frames"]:
                bits.append(f"⚠ this file is {raw} frames, the MPC's memory {smp['frames']}: "
                            f"changed on the MPC since it was saved?")
        self.stereo_cb.setEnabled(self.wave.chans is not None)
        if copy:
            bits.append("copy: from the card" if copy.get("card") else f"copy: {os.path.basename(copy['folder'])}")
        self.info.setText("  ·  ".join(bits))
