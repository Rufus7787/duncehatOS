"""
protocol.py - the Open500 link (SysEx F0 7D ...), both directions. Pure Python, no MIDI, no GUI.

Source: Open500 docs/PROTOCOL.md + docs/o5link.js (reference receiver) + sdk/mpcmod.py (key codes, confirmed on HW).

decode(data)  data = SysEx body from mido (F0/F7 stripped)  -> dict or None
encode_*()    -> SysEx body for mido.Message('sysex', data=...)
"""

OPEN500 = 0x7D

# ---- legacy screen messages (MPC ->) ----
DISPLAY, WAVE, TRIM, CHOP, PLAYMSG = 0x01, 0x02, 0x03, 0x04, 0x05
# ---- request / reply (<->) ----
PING, PONG, PEEK, PEEK_R, POKE, POKE_R, EVENT, EVENT_R, CAPS, CAPS_R = range(0x10, 0x1A)
HELLO = 0x20
VIEW = 0x30
ACTION, ACTION_R = 0x40, 0x41
# ---- MIDI Screen v13 (duncehat): add / remove / move one event of the CURRENT sequence, only while the MPC is stopped.
# Requests carry the sequence address the app read and a chk; DEL / MOVE also carry the 16 bytes the app expects at
# that event (the MPC compares them before it touches anything). Reply: status + where the event is now (event number).
NOTE_ADD, NOTE_ADD_R, NOTE_DEL, NOTE_DEL_R, NOTE_MOVE, NOTE_MOVE_R = range(0x1A, 0x20)
NOTE_OK, NOTE_NOT_CURRENT, NOTE_FULL, NOTE_BAD, NOTE_CHANGED, NOTE_PLAYING = range(6)
NOTE_STATUS = {NOTE_OK: "ok", NOTE_NOT_CURRENT: "another sequence is selected on the MPC",
               NOTE_FULL: "the MPC's sequence memory is full", NOTE_BAD: "the MPC refused the request (bad request)",
               NOTE_CHANGED: "that note changed on the MPC", NOTE_PLAYING: "the MPC is playing (stop it first)"}
NOTES_VERSION = 13               # MIDI Screen version that knows NOTE_ADD / NOTE_DEL / NOTE_MOVE
# MIDI Screen v14: SEQ_OP = new / copy / delete a whole sequence with the OS's own routines (only while stopped).
#   request 7D 20 id op a b sel chk, reply 7D 21 id status cur chk (cur = the MPC's sequence afterwards).
SEQ_OP, SEQ_OP_R = 0x20, 0x21
OP_NEW, OP_COPY, OP_DELETE, OP_COPY_OVER = 1, 2, 3, 0x12      # COPY_OVER: the target may be in use (OS deletes it)
SEQ_USED, SEQ_EMPTY = 6, 7       # extra statuses (0 ok, 2 full, 3 bad, 5 playing as for the notes)
SEQ_STATUS = {NOTE_OK: "ok", NOTE_FULL: "the MPC's sequence memory is full", NOTE_BAD: "the MPC refused the request",
              NOTE_PLAYING: "the MPC is playing or recording (stop it first)",
              SEQ_USED: "that number is already in use", SEQ_EMPTY: "that sequence is empty (unused)"}
SEQOPS_VERSION = 14              # MIDI Screen version that knows SEQ_OP
SEQ_NEW_SIZE = 0x1C20            # a new (user-default) sequence block
SEQ_DUMMY = 0x881D51B8           # where the OS points for an unused number (its empty template)
# MIDI Screen v15: TRACK_OP = mute / solo one track with the OS's own setters (they keep the sequence's mute / solo
#   counters at +0x1F / +0x1E right), the MPC's solo switch, and a redraw of the MPC's current page (any page).
#   request 7D 22 id op track val chk, reply 7D 23 id status bits switch chk (bits = track +0x29 >> 6).
#   Allowed while playing. Firmware: trackmute-findings-2026-12-17 (solo part 2026-12-19).
TRACK_OP, TRACK_OP_R = 0x22, 0x23
TOP_MUTE, TOP_SOLO, TOP_SWITCH, TOP_REDRAW = 1, 2, 3, 4
TRACKOPS_VERSION = 15            # MIDI Screen version that knows TRACK_OP
# MIDI Screen v16: USB_OP = switch the LOAD page's USB mode on / off WITHOUT pulling the cable (the OS's own Type-field
#   handler: card to USB + USB start, or USB stop (soft disconnect) + card remount). Only on the LOAD page.
#   request 7D 24 id op chk, reply 7D 25 id status flags mode chk. Firmware: usb-findings-2026-12-23.
#   SAFETY: eject the drive in Windows BEFORE sending USB_EXIT (the card goes back to the MPC).
USB_OP, USB_OP_R = 0x24, 0x25
UOP_ENTER, UOP_EXIT, UOP_STATUS = 1, 2, 3
USB_NOT_LOAD_PAGE, USB_ALREADY = 8, 9            # extra statuses (0 ok, 3 bad)
USB_F_ON, USB_F_CABLE, USB_F_LOADPAGE = 1, 2, 4  # reply flags
USB_F_DOIT = 8                  # v21: the MPC's DO IT is armed to end USB mode (12 LEVELS blinks)
USB_STATUS = {0: "ok", 3: "the MPC refused the request", USB_NOT_LOAD_PAGE: "the MPC is not on the LOAD page",
              USB_ALREADY: "the MPC is already in / out of USB mode"}
USBOPS_VERSION = 17              # MIDI Screen version with a working USB_OP (v16: 2nd connect needed a replug)
# MIDI Screen v18: fast reads. PEEK7 = PEEK with the data packed7 (63 bytes per reply: 79 B on the wire instead of
#   32 bytes in 70 B), HASH = FNV-1a over the u32 words of a range (<= 4096 B), so the app can check a cached sequence
#   without reading it again. Both carry a chk both ways. Firmware: sdk/addons/wav_midiscreen.py fast_subs.
#   PEEK7 request 7D 28 id addr5x7 n chk, reply 7D 29 id n <packed7> chk (n = 7F: refused)
#   HASH  request 7D 2A id addr5x7 len2x7 chk, reply 7D 2B id status h5x7 chk (status 0 ok, 3 bad request)
PEEK7, PEEK7_R, HASH, HASH_R = 0x28, 0x29, 0x2A, 0x2B
PEEK7_MAX, PEEK7_REFUSED, HASH_MAX = 63, 0x7F, 4096
FAST_VERSION = 18                # MIDI Screen version that knows PEEK7 + HASH
# MIDI Screen v19: SEQ_DUMP = sequence events as byte differences: per event a u16 mask (bit j = byte j differs from
#   the event before) + only those bytes (~6-7 B per note instead of 16), packed7. Stateless: the event before is the
#   16 bytes at addr - 16 on the MPC (or 16 zeros with FIRST), so two requests can be in flight.
#   request 7D 2C id addr5x7 count2x7 flags chk, reply 7D 2D id status n <packed7 stream> chk (n events, in order)
SEQ_DUMP, SEQ_DUMP_R = 0x2C, 0x2D
DUMP_FIRST, DUMP_RAW, DUMP_COUNT_MAX = 1, 62, 16383
DUMP_VERSION = 19                # MIDI Screen version that knows SEQ_DUMP
# MIDI Screen v20: PARAM_OP = get / set one OS parameter with the OS's own parameter manager 0x884E5CD0 (the call the
#   MPC's pages make when the DATA wheel turns a field): group 8 = EFFECT mode (stores AND updates the DSP, which a POKE
#   of the effect-set record never does), group 1 = unit settings. The OS clamps values; an FX TYPE out of range turns
#   the slot OFF, so clamp types here first. Firmware: claude/fx-findings-2026-12-28.md, sdk/addons/wav_midiscreen.py.
#   request 7D 26 id op p3x7 v3x7 chk, reply 7D 27 id status v3x7 chk (21-bit two's complement, status 0 ok, 3 bad
#   request, 10 the OS did not take the id). After a SET the MPC redraws its page and the reply = the value read back.
PARAM_OP, PARAM_OP_R = 0x26, 0x27
POP_GET, POP_SET = 1, 2
PARAM_NOT_TAKEN = 10
PARAM_STATUS = {0: "ok", 3: "the MPC refused the request", 5: "the MPC is playing or recording (stop it first)", PARAM_NOT_TAKEN: "the MPC doesn't know that setting"}
PARAMOPS_VERSION = 20            # MIDI Screen version that knows PARAM_OP
# MIDI Screen v22: PARAM_OP also takes group 6 = SONG, ids 1 song, 3 step, 4 sequence of the step, 7 repeats (SET only
#   while stopped, else status 5). Selecting a song makes the OS build its bar tables again (song.py).
SONGOPS_VERSION = 22


def enc21(v):
    """signed value / id -> 3 x 7 bits (low first)"""
    v &= 0x1FFFFF
    return [v & 0x7F, (v >> 7) & 0x7F, (v >> 14) & 0x7F]


def dec21(b):
    v = b[0] | b[1] << 7 | b[2] << 14
    return v - 0x200000 if v & 0x100000 else v


LS_MODES = ["Load", "Save", "Delete", "USB", "Format"]     # LOAD page function, byte 0x881C3F5C
SOLO_SWITCH = 0x881D3B78         # u16: 1 = solo is on (only bit-6 tracks play, mutes ignored). The OS sets it when
                                 # TRACK MUTE opens in SOLO mode and clears it when the page is left.

# ---- OS event types and key codes (sdk/mpcmod.py EVCODE: "event code", not the matrix id) ----
EV_PRESS, EV_RELEASE, EV_WHEEL, EV_PAD = 2, 3, 6, 0x38
EV_SHIFT = 0x40          # OR-ed into a key code by the OS while SHIFT is held
KEY = {
    "CURSOR_DOWN": 0x01, "CURSOR_LEFT": 0x02, "CURSOR_RIGHT": 0x03, "CURSOR_UP": 0x04,
    "FULL_LEVEL": 0x05, "LEVELS_12": 0x06,
    "BANK_A": 0x07, "BANK_B": 0x08, "BANK_C": 0x09, "BANK_D": 0x0A,
    "TAP_TEMPO": 0x0B, "NOTE_REPEAT": 0x0C, "TRACK_MUTE": 0x0D, "STATUS": 0x0E,
    "MODE": 0x0F, "METRONOME": 0x10, "TIMING_CORRECT": 0x11, "NUMERIC": 0x12,
    "SEQUENCE": 0x13, "TRACK": 0x14, "PARAMS": 0x15, "ERASE": 0x16,
    "STEP_BACK": 0x17, "STEP_FWD": 0x18, "PLAY_START": 0x19,
    "REC": 0x1A, "OVERDUB": 0x1B, "STOP": 0x1C, "PLAY": 0x1D,
    "REC_PLAY": 0x1E, "OVERDUB_PLAY": 0x1F, "QLINK_AFTER": 0x20, "SHIFT": 0x40,
}
# Pads as buttons (found in the OS 2026-12-05, input object FUN @file 0x534E4 / 0x53A96): while MODE is on, the OS's own
# pad scanner does NOT post pad events but key events {2/3, 0x21 + pad}. The MODE screen only reacts to those.
# The MODE key itself toggles that state: 1st press posts {2, 0x0F} (screen opens), the next one posts {3, 0x0F}
# (screen closes); after a pad was used the OS sends {3, 0x0F} by itself.
PAD_KEY0 = 0x21                     # PAD 1 = 0x21 ... PAD 12 = 0x2C
# ---- the OS's button object (firmware RE 2026-12-12, functions 0x884E84CC FULL LEVEL / 0x884E8552 12 LEVELS) ----
# On the real MPC the 12 LEVELS / FULL LEVEL buttons do not reach a page as 0x06 / 0x05 when the page has DO IT / CANCEL
# switched on: the OS posts DO IT 0x2E / CANCEL 0x2D instead, on press AND release (same type 2/3). Flags are u32 in the
# button object. With ONESHOT set, a press of the enabled key also clears both CANCEL_ON and DO_IT_ON (and their LEDs).
# If only the OTHER one is on (e.g. 12 LEVELS on a CANCEL-only page), the OS posts nothing at all.
INPUT_OBJ = 0x88483FDC
IN_ONESHOT, IN_CANCEL_ON, IN_DOIT_ON, IN_LEVELS_ON = 0x94, 0x98, 0x9C, 0xA0
KEY_CANCEL, KEY_DOIT = 0x2D, 0x2E
# Panel LEDs live as bits in the same object: mask table at +0xB5 (3 bytes, index = led % 3), bytes at +0xB8 + led // 3
# (set by 0x884E7724) = LED ON, and at +0xBD + led // 3 (set by 0x884E77C8) = LED BLINKING (confirmed on HW 2026-12-12:
# DO IT / CANCEL pages make 12 LEVELS / FULL LEVEL blink, and only array B shows 7 / 10 there).
IN_LED_MASK, IN_LED_A, IN_LED_B = 0xB5, 0xB8, 0xBD
LED_COUNT = 15
LED_REC, LED_OVERDUB, LED_FULL_LEVEL, LED_PLAY, LED_12_LEVELS = 0, 3, 7, 9, 10   # confirmed on HW (--led-debug)


def led_bits(b):
    """b = 13 bytes PEEKed from INPUT_OBJ + 0xB5 -> (set of LEDs in array A, set in array B), or None if no masks."""
    if len(b) < 13 or not any(b[0:3]):
        return None
    m = b[0:3]
    a = {i for i in range(LED_COUNT) if b[3 + i // 3] & m[i % 3]}
    bb = {i for i in range(LED_COUNT) if b[8 + i // 3] & m[i % 3]}
    return a, bb


# NUMERIC held + pad: the OS posts {4 press / 5 release, character}: '1'..'9', PAD 10 = '0', PAD 11 = '-' / '+'
EV_CHAR_PRESS, EV_CHAR_RELEASE = 4, 5
NUMERIC_CHARS = "1234567890"
KEY_NAME = {v: k for k, v in KEY.items()}

# ---- system views (MIDI Screen v11, published while an app sends CAPS now and then) ----
VIEW_GRID, VIEW_MUTE, VIEW_PADS, VIEW_MIX, VIEW_MEM = 2, 4, 7, 10, 11

# ---- OS 1.31 addresses, read-only through PEEK (sdk/README.md) ----
PROG_BASE, PROG_IDX, PROG_STRIDE = 0x8837B5AC, 0x8847C0E2, 0x1F98
PAD_TO_NOTE = 0x1ED8     # program + this: 48 bytes, pad -> MIDI note
BANK_ADDR = 0x8849C98C
# u16: the MPC's current track, 1..48 (Track01 = 1). Found 2026-12-15 (firmware: the code that finds a track's record,
# track * 0x30 + sequence + 0xFD0, reads it here; tools/track_select_probe.py confirmed it on HW). The OS writes it
# only at 884DD856 / 884DD946 (copy of the MAIN screen's track field, kept between 1 and 48).
CUR_TRACK = 0x881D3B88
# The MPC's current SEQUENCE number: u16, 1..99, right before the track (firmware 884B7E5C = the OS's "select
# sequence": writes this, then looks the block up with 884B05CC, then sets the sequence pointer 0x8847CBC8).
# One 4-byte PEEK at CUR_SEQ reads both: [seq lo, seq hi, track lo, track hi].
CUR_SEQ = 0x881D3B86
# The queued "next sequence" (MPC playing, wheel on MAIN 'Sq:', manual ch. 3): u16 at sequencer 0x8847C10C + 0xAE4,
# 0 = nothing queued. Set by the OS's 884B8620 (skips empty sequences; 0 = cancel), used and cleared at the loop end
# by the sequencer (884B695C: calls the select-sequence function 884B7E5C with it).
NEXT_SEQ = 0x8847CBF0
# MPC Timing Correct + Swing (the [TIMING CORRECT] window; one global setting, not per sequence). Firmware RE
# 2026-12-19: OS parameter 0x10019 / 0x1001A, getter 0x884F1C22 -> settings object 0x884BF7B0() = 0x88483F88,
# u16 at +0x1A: bits 13-15 = TC index 0..6, bits 6-12 = swing 50..75 (setter 0x884F14D4 clamps to those).
TC_WORD = 0x88483FA2
TC_TICKS = [48, 32, 24, 16, 12, 8, 1]  # index -> ticks: 1/8, 1/8(3), 1/16, 1/16(3), 1/32, 1/32(3), OFF
SWING_TICKS = (48, 24, 12)            # swing only works with 1/8, 1/16, 1/32 (manual)


def tc_unpack(word):
    """(ticks, swing) of the TC word, or None when it doesn't look like one."""
    idx, swing = word >> 13, (word >> 6) & 0x7F
    return (TC_TICKS[idx], swing) if idx < len(TC_TICKS) and 50 <= swing <= 75 else None


def tc_pack(word, ticks, swing):
    """The TC word with another TC / swing; the other bits (0-5) as they were."""
    return (word & 0x003F) | (max(50, min(75, int(swing))) << 6) | (TC_TICKS.index(ticks) << 13)


# ------------------------------------------------------------------ number codecs
def num7(data, i, n):
    """n bytes of 7 bits, little-endian -> int"""
    v = 0
    for k in range(n - 1, -1, -1):
        v = v * 128 + data[i + k]
    return v


def enc7(x, n):
    """int -> n bytes of 7 bits, little-endian (negative numbers as 32-bit two's complement)"""
    x &= 0xFFFFFFFF if n >= 5 else (1 << (7 * n)) - 1
    out = []
    for _ in range(n):
        out.append(x & 0x7F)
        x >>= 7
    return out


def pack7(b):
    out = []
    for i in range(0, len(b), 7):
        g = b[i:i + 7]
        hi = 0
        for j, v in enumerate(g):
            if v & 0x80:
                hi |= 1 << j
        out.append(hi)
        out.extend(v & 0x7F for v in g)
    return out


def unpack7(b):
    out = []
    for i in range(0, len(b), 8):
        hi = b[i]
        for j in range(1, 8):
            if i + j >= len(b):
                break
            out.append(b[i + j] | (0x80 if (hi >> (j - 1)) & 1 else 0))
    return out


def chk(d, start, end):
    x = 0
    for v in d[start:end]:
        x ^= v
    return x & 0x7F


def fnv_hash(b):
    """The HASH command's hash: FNV-1a over little-endian u32 words (len(b) must be a multiple of 4)."""
    h = 0x811C9DC5
    for i in range(0, len(b) - 3, 4):
        h = ((h ^ (b[i] | b[i + 1] << 8 | b[i + 2] << 16 | b[i + 3] << 24)) * 0x01000193) & 0xFFFFFFFF
    return h


def dump_encode(mem, addr, count, first, raw_max=DUMP_RAW):
    """SEQ_DUMP's encoder (the virtual MPC; the same as dump_ref in sdk/addons/wav_midiscreen.py, which the firmware
    test checks against). mem(addr, n) -> bytes. -> (events encoded, stream bytes)."""
    prev = bytes(16) if first else bytes(mem(addr - 16, 16))
    out, n = bytearray(), 0
    for i in range(count):
        cur = bytes(mem(addr + 16 * i, 16))
        diff = [j for j in range(16) if cur[j] != prev[j]]
        if len(out) + 2 + len(diff) > raw_max:
            break
        mask = sum(1 << j for j in diff)
        out += bytes([mask & 0xFF, mask >> 8]) + bytes(cur[j] for j in diff)
        prev, n = cur, n + 1
    return n, bytes(out)


def dump_decode(stream, n, prev):
    """SEQ_DUMP stream -> n events of 16 bytes. prev = the 16 bytes of the event before (16 zeros for FIRST).
    Raises ValueError if the stream doesn't hold exactly n events."""
    out, p, prev = [], 0, bytes(prev)
    for _ in range(n):
        if p + 2 > len(stream):
            raise ValueError("SEQ_DUMP stream too short")
        mask = stream[p] | stream[p + 1] << 8
        p += 2
        cur = bytearray(prev)
        for j in range(16):
            if mask >> j & 1:
                if p >= len(stream):
                    raise ValueError("SEQ_DUMP stream too short")
                cur[j] = stream[p]
                p += 1
        prev = bytes(cur)
        out.append(prev)
    if p != len(stream):
        raise ValueError("SEQ_DUMP stream has bytes left over")
    return out


def u16(b, i):
    return b[i] | b[i + 1] << 8


def u32(b, i):
    return b[i] | b[i + 1] << 8 | b[i + 2] << 16 | b[i + 3] << 24


def cstr(b, i, n):
    s = ""
    for k in range(i, i + n):
        if k >= len(b) or not b[k]:
            break
        s += chr(b[k]) if 32 <= b[k] < 127 else "?"
    return s.rstrip()


# ------------------------------------------------------------------ decode (MPC ->)
def decode(data):
    """data = SysEx body (no F0/F7). Positions below are body positions = o5link positions - 1."""
    data = list(data)
    if len(data) < 2 or data[0] != OPEN500:
        return None
    cmd, n = data[1], len(data)

    if cmd == DISPLAY and n == 36:
        return {"type": "display", "seq": data[2], "cursor": data[3] - 1, "codes": data[4:36]}
    if cmd == WAVE and n == 36:
        return {"type": "wave", "sig": data[2], "chunk": data[3], "peaks": data[4:36]}
    if cmd == TRIM and n == 18:
        return {"type": "trim", "sig": data[2], "length": num7(data, 3, 5), "start": num7(data, 8, 5),
                "end": num7(data, 13, 5)}
    if cmd == PLAYMSG and n == 16:
        return {"type": "play", "sig": data[2], "on": bool(data[4]), "slice": data[5] - 1,
                "start": num7(data, 6, 5), "end": num7(data, 11, 5)}
    if cmd == HELLO and n >= 3:
        return {"type": "hello", "n": data[2]}
    if cmd == PONG and n >= 4:
        return {"type": "reply", "cmd": cmd, "id": data[2], "version": data[3]}
    if cmd == PEEK_R and n >= 4:
        cnt = data[3]
        out = [(data[4 + 2 * i] << 4) | data[5 + 2 * i] for i in range(cnt) if 5 + 2 * i < n]
        return {"type": "reply", "cmd": cmd, "id": data[2], "bytes": out}
    if cmd == PEEK7_R and n >= 5:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        if data[3] == PEEK7_REFUSED:
            return {"type": "reply", "cmd": cmd, "id": data[2], "bytes": [], "refused": True}
        return {"type": "reply", "cmd": cmd, "id": data[2], "bytes": unpack7(data[4:n - 1])[:data[3]]}
    if cmd == SEQ_DUMP_R and n >= 6:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        packed = data[5:n - 1]
        stream = unpack7(packed)[:len(packed) - (len(packed) + 7) // 8]
        return {"type": "reply", "cmd": cmd, "id": data[2], "status": data[3], "n": data[4], "stream": stream}
    if cmd == HASH_R and n >= 10:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        return {"type": "reply", "cmd": cmd, "id": data[2], "status": data[3], "hash": num7(data, 4, 5)}
    if cmd in (POKE_R, EVENT_R) and n >= 3:
        return {"type": "reply", "cmd": cmd, "id": data[2]}
    if cmd == CAPS_R and n >= 6:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        views = [{"view": data[5 + 2 * i], "ver": data[6 + 2 * i]} for i in range(data[4])]
        return {"type": "reply", "cmd": cmd, "id": data[2], "proto": data[3], "views": views}
    if cmd == ACTION_R and n >= 5:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        return {"type": "reply", "cmd": cmd, "id": data[2], "result": data[3]}
    if cmd == SEQ_OP_R and n >= 6:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        return {"type": "reply", "cmd": cmd, "id": data[2], "status": data[3], "cur": data[4]}
    if cmd == TRACK_OP_R and n >= 7:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        return {"type": "reply", "cmd": cmd, "id": data[2], "status": data[3], "bits": data[4], "switch": data[5]}
    if cmd == PARAM_OP_R and n >= 8:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        return {"type": "reply", "cmd": cmd, "id": data[2], "status": data[3], "value": dec21(data[4:7])}
    if cmd == USB_OP_R and n >= 7:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        return {"type": "reply", "cmd": cmd, "id": data[2], "status": data[3], "flags": data[4], "mode": data[5]}
    if cmd in (NOTE_ADD_R, NOTE_DEL_R, NOTE_MOVE_R) and n >= 8:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        return {"type": "reply", "cmd": cmd, "id": data[2], "status": data[3], "idx": num7(data, 4, 3)}
    if cmd == VIEW and n >= 9:
        if chk(data, 1, n - 1) != data[n - 1]:
            return {"type": "bad"}
        return {"type": "viewpart", "view": data[2], "ver": data[3], "seq": data[4], "part": data[5],
                "nparts": data[6], "data": unpack7(data[7:n - 1])}
    return None


class ViewAssembler:
    """Puts multi-part VIEW messages back together; returns a full view dict when complete."""

    def __init__(self):
        self.parts = {}

    def feed(self, p):
        key = (p["view"], p["seq"])
        e = self.parts.setdefault(key, {"n": p["nparts"], "parts": {}})
        e["parts"][p["part"]] = p["data"]
        if len(e["parts"]) < e["n"]:
            return None
        data = []
        for k in range(e["n"]):
            data += e["parts"].get(k, [])
        for k in [k for k in self.parts if k[0] == p["view"]]:
            del self.parts[k]
        return system_view({"view": p["view"], "ver": p["ver"], "seq": p["seq"], "data": data})


def system_view(v):
    d = v["data"]
    if v["view"] == VIEW_MIX and len(d) >= 51:
        return {"type": "mix", "program": u16(d, 0), "bank": d[2] & 3, "levels": d[3:51]}
    if v["view"] == VIEW_PADS and len(d) >= 2 + 48 * 16:
        return {"type": "pads", "program": u16(d, 0), "names": [cstr(d, 2 + 16 * i, 16) for i in range(48)]}
    if v["view"] == VIEW_MEM and len(d) >= 30:
        return {"type": "mem", "used": u32(d, 0), "total": u32(d, 4), "count": u16(d, 8), "frames": u32(d, 10),
                "name": cstr(d, 14, 16)}
    if v["view"] == VIEW_MUTE and len(d) >= 49:
        return {"type": "mute", "bank": d[0], "flags": d[1:49]}
    return {"type": "view", **v}


# ------------------------------------------------------------------ encode (-> MPC)
def encode_event(rid, ev_type, code, data=0):
    """EVENT 0x16: the OS posts {type, code, data} as if it came from the panel. Reply: 0x17 id."""
    return [OPEN500, EVENT, rid & 0x7F] + enc7(ev_type, 2) + enc7(code, 2) + enc7(data, 5)


def encode_ping(rid):
    return [OPEN500, PING, rid & 0x7F]


def encode_peek(rid, addr, n):
    return [OPEN500, PEEK, rid & 0x7F] + enc7(addr, 5) + [min(32, n)]


def encode_peek7(rid, addr, n):
    """PEEK7 0x28 (MIDI Screen v18): read 1..63 bytes, reply packed7 + chk."""
    body = [OPEN500, PEEK7, rid & 0x7F] + enc7(addr, 5) + [max(1, min(PEEK7_MAX, n))]
    return body + [chk(body, 1, len(body))]


def encode_dump(rid, addr, count, first):
    """SEQ_DUMP 0x2C (MIDI Screen v19): up to count events from addr (x4) as byte differences."""
    body = [OPEN500, SEQ_DUMP, rid & 0x7F] + enc7(addr, 5) + enc7(max(1, min(DUMP_COUNT_MAX, count)), 2) + \
        [DUMP_FIRST if first else 0]
    return body + [chk(body, 1, len(body))]


def encode_hash(rid, addr, length):
    """HASH 0x2A (MIDI Screen v18): FNV-1a (fnv_hash) of length bytes at addr; both multiples of 4, length <= 4096."""
    body = [OPEN500, HASH, rid & 0x7F] + enc7(addr, 5) + enc7(length, 2)
    return body + [chk(body, 1, len(body))]


def encode_poke(rid, addr, data):
    """POKE 0x14: write len(data) bytes (max 32) at addr, sent as nibbles, high nibble first. Reply: 0x15 id."""
    data = [int(x) & 0xFF for x in list(data)[:32]]
    nib = []
    for x in data:
        nib += [x >> 4, x & 0x0F]
    return [OPEN500, POKE, rid & 0x7F] + enc7(addr, 5) + [len(data)] + nib


def encode_caps(rid):
    body = [OPEN500, CAPS, rid & 0x7F]
    return body + [chk(body, 1, len(body))]


def encode_action(rid, view, action, arg):
    body = [OPEN500, ACTION, rid & 0x7F, view, action] + enc7(arg, 5)
    return body + [chk(body, 1, len(body))]


def _nibbles(ev):
    out = []
    for x in bytes(ev)[:16]:
        out += [x >> 4, x & 0x0F]
    return out


def encode_note_add(rid, seq, ev):
    """NOTE_ADD 0x1A: put the 16-byte event `ev` into sequence block `seq` (where its tick belongs)."""
    body = [OPEN500, NOTE_ADD, rid & 0x7F] + enc7(seq, 5) + _nibbles(ev)
    return body + [chk(body, 1, len(body))]


def encode_note_del(rid, seq, idx, expected):
    """NOTE_DEL 0x1C: remove event number idx, only if its 16 bytes are still `expected`."""
    body = [OPEN500, NOTE_DEL, rid & 0x7F] + enc7(seq, 5) + enc7(idx, 3) + _nibbles(expected)
    return body + [chk(body, 1, len(body))]


def encode_note_move(rid, seq, idx, expected, tick):
    """NOTE_MOVE 0x1E: give event idx (still `expected`) a new tick; the MPC puts it where that tick belongs."""
    body = [OPEN500, NOTE_MOVE, rid & 0x7F] + enc7(seq, 5) + enc7(idx, 3) + _nibbles(expected) + enc7(tick, 5)
    return body + [chk(body, 1, len(body))]


def encode_seq_op(rid, op, a, b, sel):
    """SEQ_OP 0x20 (MIDI Screen v14): op = OP_NEW / OP_COPY / OP_COPY_OVER / OP_DELETE on sequence a (copy: a -> b),
    then the MPC selects sequence sel. Every value is 1..99, so each fits in one 7-bit byte."""
    body = [OPEN500, SEQ_OP, rid & 0x7F, op & 0x7F, a & 0x7F, b & 0x7F, sel & 0x7F]
    return body + [chk(body, 1, len(body))]


def encode_track_op(rid, op, track, val):
    """TRACK_OP 0x22 (MIDI Screen v15): TOP_MUTE / TOP_SOLO track 1..48 val 0/1, TOP_SWITCH val (track 0),
    TOP_REDRAW (track 0, val 0)."""
    body = [OPEN500, TRACK_OP, rid & 0x7F, op & 0x7F, track & 0x7F, val & 0x7F]
    return body + [chk(body, 1, len(body))]


def encode_param_op(rid, op, pid, value=0):
    """PARAM_OP 0x26 (MIDI Screen v20): POP_GET / POP_SET of OS parameter pid (group << 16 | id)."""
    body = [OPEN500, PARAM_OP, rid & 0x7F, op & 0x7F] + enc21(pid) + enc21(value)
    return body + [chk(body, 1, len(body))]


def encode_usb_op(rid, op):
    """USB_OP 0x24 (MIDI Screen v16): UOP_ENTER / UOP_EXIT / UOP_STATUS."""
    body = [OPEN500, USB_OP, rid & 0x7F, op & 0x7F]
    return body + [chk(body, 1, len(body))]


def reply_for(cmd):
    return {PING: PONG, PEEK: PEEK_R, POKE: POKE_R, EVENT: EVENT_R, CAPS: CAPS_R, ACTION: ACTION_R,
            NOTE_ADD: NOTE_ADD_R, NOTE_DEL: NOTE_DEL_R, NOTE_MOVE: NOTE_MOVE_R, SEQ_OP: SEQ_OP_R,
            TRACK_OP: TRACK_OP_R, USB_OP: USB_OP_R, PARAM_OP: PARAM_OP_R, PEEK7: PEEK7_R, HASH: HASH_R, SEQ_DUMP: SEQ_DUMP_R}[cmd]


# ------------------------------------------------------------------ MPC500 default pad notes
# Used until the real map is read from the program (PEEK). Pads 1-12 per bank, same order as the MPC1000 default
# map that the MPC500 shares (pads seen on hardware: 36/38/42/46 in bank A).
DEFAULT_NOTES = [37, 36, 42, 82, 40, 38, 46, 44, 48, 47, 45, 43,
                 49, 55, 51, 53, 54, 69, 81, 80, 65, 66, 76, 77,
                 56, 62, 63, 64, 73, 74, 71, 39, 52, 57, 58, 59,
                 60, 61, 67, 68, 70, 72, 75, 78, 79, 35, 41, 50]


if __name__ == "__main__":
    # self-test against the vectors in Open500's own test (sdk/addons/wav_midiscreen.py)
    assert encode_event(8, EV_PRESS, KEY["PLAY"]) == [0x7D, 0x16, 8, 2, 0, 0x1D, 0, 0, 0, 0, 0, 0]
    assert enc7(-3, 5) == enc7(0xFFFFFFFD, 5)
    assert unpack7(pack7(list(range(256)))) == list(range(256))
    d = decode([0x7D, 0x01, 5, 3] + [ord(c) for c in "001.01 x:120.0 ASq:01-Sequence01"])
    assert d["cursor"] == 2 and len(d["codes"]) == 32
    # SEQ_OP: same bytes as the emulator test in sdk/addons/wav_midiscreen.py (copy 3 -> 30, sel 12, id 90)
    assert encode_seq_op(90, OP_COPY, 3, 30, 12) == [0x7D, 0x20, 90, 2, 3, 30, 12, 0x20 ^ 90 ^ 2 ^ 3 ^ 30 ^ 12]
    r = decode([0x7D, 0x21, 90, 0, 12, 0x21 ^ 90 ^ 0 ^ 12])
    assert r["status"] == 0 and r["cur"] == 12 and r["id"] == 90, r
    # TRACK_OP: same bytes as the emulator test (id 91, mute track 3 on)
    assert encode_track_op(91, TOP_MUTE, 3, 1) == [0x7D, 0x22, 91, 1, 3, 1, 0x22 ^ 91 ^ 1 ^ 3 ^ 1]
    r = decode([0x7D, 0x23, 91, 0, 2, 1, 0x23 ^ 91 ^ 0 ^ 2 ^ 1])
    assert (r["status"], r["bits"], r["switch"], r["id"]) == (0, 2, 1, 91), r
    # USB_OP: same bytes as the emulator test (id 92, exit)
    assert encode_usb_op(92, UOP_EXIT) == [0x7D, 0x24, 92, 2, 0x24 ^ 92 ^ 2]
    r = decode([0x7D, 0x25, 92, 0, 6, 0, 0x25 ^ 92 ^ 0 ^ 6 ^ 0])
    assert (r["status"], r["flags"], r["mode"], r["id"]) == (0, 6, 0, 92), r
    # PARAM_OP: same bytes as the emulator test (id 93, set master threshold 0x80060 = -30)
    b = encode_param_op(93, POP_SET, 0x80060, -30)
    assert b[:10] == [0x7D, 0x26, 93, 2, 0x60, 0x00, 0x20, (-30) & 0x7F, 0x7F, 0x7F], b
    x = 0
    for c in b[1:10]: x ^= c
    assert b[10] == x & 0x7F
    r = decode([0x7D, 0x27, 93, 0] + enc21(-30) + [chk([0x7D, 0x27, 93, 0] + enc21(-30), 1, 7)])
    assert (r["status"], r["value"], r["id"]) == (0, -30, 93), r
    # PEEK7 / HASH: same layout as the emulator test (pk7_req / hash_req in sdk/addons/wav_midiscreen.py)
    body = encode_peek7(50, 0x88E32000, 63)
    assert body[:3] == [0x7D, 0x28, 50] and body[8] == 63 and body[-1] == chk(body, 1, 9) and len(body) == 10
    data = [(i * 151 + 7) & 0xFF for i in range(63)]
    r = [0x7D, 0x29, 50, 63] + pack7(data)
    d = decode(r + [chk(r, 1, len(r))])
    assert d["bytes"] == data and d["id"] == 50 and len(r) + 3 == 79, d
    assert decode([0x7D, 0x29, 51, 0x7F, 0x29 ^ 51 ^ 0x7F])["refused"]
    assert decode(r + [chk(r, 1, len(r)) ^ 1])["type"] == "bad"
    assert len(encode_hash(70, 0x881DB59C, 4096)) == 11
    r = [0x7D, 0x2B, 70, 0] + enc7(0xDEADBEEF, 5)
    d = decode(r + [chk(r, 1, len(r))]); assert d["hash"] == 0xDEADBEEF and d["status"] == 0, d
    assert fnv_hash(b"") == 0x811C9DC5 and fnv_hash(bytes(4)) == (0x811C9DC5 * 0x01000193) & 0xFFFFFFFF
    # SEQ_DUMP: encode -> reply -> decode round trip, same layout as the emulator test (dump_req in wav_midiscreen.py)
    import struct as _st
    evs = b"".join(_st.pack("<IBBBBHBB4s", 24 * k, 1 + k % 3, 0x90, 36 + k % 5, 100, 12, 0, 0, bytes(4))
                   for k in range(20)) + _st.pack("<I12x", 0x7FFFFFFF)
    mem = lambda a, n: evs[a - 0x1000:a - 0x1000 + n]
    body = encode_dump(9, 0x1000, 21, True)
    assert body[:3] == [0x7D, 0x2C, 9] and body[10] == DUMP_FIRST and len(body) == 12 and body[-1] == chk(body, 1, 11)
    n, stream = dump_encode(mem, 0x1000, 21, True)
    r = [0x7D, 0x2D, 9, 0, n] + pack7(list(stream))
    d = decode(r + [chk(r, 1, len(r))])
    assert d["n"] == n and bytes(d["stream"]) == stream and 1 < n < 21, (n, d)
    got = dump_decode(bytes(d["stream"]), n, bytes(16))
    n2, s2 = dump_encode(mem, 0x1000 + 16 * n, 21 - n, False)
    got += dump_decode(s2, n2, got[-1])
    assert b"".join(got) == evs[:16 * (n + n2)] and len(stream) <= DUMP_RAW, (n, n2)
    print("protocol ok")
