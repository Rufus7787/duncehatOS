"""
pgmfile.py - MPC500 program files (.PGM).

The MPC500 writes the MPC1000's .PGM format: always 10756 bytes, 64 pads, even though the 500 only has 48 (checked on
every .PGM in Rufus' Autoload backup, 2026-12-23: pads 49-64 are always the same untouched default record).
The pad records are byte for byte the program layout in the MPC's RAM that we mapped with tools/prog_probe.py
(progedit.FIELDS: +0x11 level, +0x14 tune, +0x16 play mode, +0x62 voice, +0x63 mute group, ...). So one layout
covers both: what we POKE live and what we write to a file.

    0x0000  u16 file size (0x2A04 = 10756), u16 0, "MPC1000 PGM 1.00", 4 x 0   (the program's NAME is the file name)
    0x0018  64 pads x 0xA4 bytes: 4 layers x 0x18 (sample name 16, +0x11 level, +0x12/+0x13 velocity range,
            +0x14 tune s16, +0x16 play mode), then the pad settings
    0x2918  pad -> MIDI note (64), note -> pad (128, 0x30 = none), 44 bytes of slider / MIDI settings

Pads point at samples BY NAME (16 chars, not case sensitive). Loading a .PGM "With sample" on the MPC loads the
WAVs with those names from the same folder.
"""
import re
import struct

PGM_SIZE = 10756
FILE_PADS, MPC_PADS = 64, 48
HEAD, PAD_SIZE, LAYER_SIZE = 0x18, 0xA4, 0x18
TABLES = HEAD + FILE_PADS * PAD_SIZE                    # 0x2918
HEADER = struct.pack("<HH", PGM_SIZE, 0) + b"MPC1000 PGM 1.00" + bytes(4)
NAME_LEN = 16

# The MPC's own untouched pad (pads 49-64 of every .PGM in the backup): layer level 70 (0x46), velocity range
# 0-127, tune 0, one shot; pad: decay 5, velocity -> level 100, lowpass filter at 100, mixer level 100, pan 50.
DEFAULT_PAD = bytes.fromhex(
    "000000000000000000000000000000000046007f00000000000000000000000000000000000000000046007f0000000000000000000000"
    "0000000000000000000046007f00000000000000000000000000000000000000000046007f000000000000000000010005000000640000"
    "000000016400000000000000640000000000000000000000000000000000000000643200002100000000000000000000000000000000")
# The tables after the pads, from emptyprogram.PGM (the same pad <-> note tables in every file of the backup).
TAIL = bytes.fromhex(
    "25242a5228262e2c302f2d2b313733353645515041424c4d383e3f40494a472734393a3b3c3d434446484b4e4f232932535455565758"
    "595a5b5c5d5e5f60616230303030303030303030303030303030303030303030303030303030303030303030302d0100051f042e020b07"
    "0a0609080c2f0e200f100d182122232425191a1b1415262711281e291c1d2a16172b2c131203303132333435363738393a3b3c3d3e3f"
    "3030303030303030303030303030303030303030303030303030303030000000008878ce32007f006400640000008878ce32007f0064"
    "00640064000000000000000000000000000000")
assert len(DEFAULT_PAD) == PAD_SIZE and len(HEADER) + FILE_PADS * PAD_SIZE + len(TAIL) == PGM_SIZE

LEVEL_OFF = 0x11                                        # layer: sample level 0..100 (progedit.FIELDS "level")
PLAY_OFF = 0x16                                         # layer: 0 one shot, 1 note on


def pad_label(i):
    return f"{'ABCD'[i // 12]}{i % 12 + 1:02d}"


def clean_name(text, limit=NAME_LEN):
    """A name the MPC shows and finds: plain ASCII letters, digits, space, - _ ; at most `limit` characters."""
    s = re.sub(r"[^A-Za-z0-9 _\-]", "", text.replace(".", "_")).strip()
    return s[:limit]


def build(pads):
    """pads = {pad index 0..47: {"name": sample name, "level": 0..100 (opt.), "play": 0/1 (opt.)}} -> .PGM bytes.
    Every other pad gets the MPC's default record with no sample."""
    out = bytearray(HEADER)
    for p in range(FILE_PADS):
        rec = bytearray(DEFAULT_PAD)
        spec = pads.get(p)
        if spec:
            name = spec["name"].encode("ascii")[:NAME_LEN]
            rec[0:NAME_LEN] = name.ljust(NAME_LEN, b"\0")
            rec[LEVEL_OFF] = int(spec.get("level", 100))   # layer 1 at 100 (the MPC sets 100 when you assign one)
            rec[PLAY_OFF] = int(spec.get("play", 0))
        out += rec
    out += TAIL
    assert len(out) == PGM_SIZE
    return bytes(out)


def read(b):
    """.PGM bytes -> list of 48 pads, each a list of the 4 layer sample names ('' = empty)."""
    if len(b) != PGM_SIZE or b[4:20] != b"MPC1000 PGM 1.00":
        raise ValueError("not an MPC500/1000 program file")
    pads = []
    for p in range(MPC_PADS):
        o = HEAD + p * PAD_SIZE
        pads.append([b[o + k * LAYER_SIZE:o + k * LAYER_SIZE + NAME_LEN].split(b"\0")[0].decode("latin-1")
                     for k in range(4)])
    return pads
