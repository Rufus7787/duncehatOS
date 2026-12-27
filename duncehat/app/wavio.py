"""
wavio.py - WAV files in and out, the way the MPC500 wants them.

Reading: any common WAV (8/16/24/32-bit PCM, 32/64-bit float, mono/stereo/more channels, any rate) becomes a numpy
array of floats in -1..1, shape (frames, channels). Floats make the editing maths simple: fades and gains are just
multiplications, and nothing clips until we write the file.

Writing: the MPC500 only loads 16-bit PCM (firmware: anything else = "Unknown file format"), and it does NOT
resample other rates, it detunes them instead (load-sample-findings 2026-12-23). So the app always writes
16-bit, 44100 Hz, mono or stereo, which is exactly what the MPC itself writes (its own WAVs: fmt + smpl + data).

numpy in two lines, for reading the code below:
    a[i:j]           a slice of the array (no copy)
    a * b, a + b     element by element, over the whole array at once (no Python loop: that's why it's fast)
"""
import struct

import numpy as np

MPC_RATE = 44100


class WavError(Exception):
    pass


def read_wav(path):
    """-> (data float32 (frames, channels), rate). Raises WavError with a readable reason."""
    with open(path, "rb") as f:
        b = f.read()
    if len(b) < 12 or b[:4] != b"RIFF" or b[8:12] != b"WAVE":
        raise WavError("not a WAV file (no RIFF/WAVE header)")
    fmt = None
    raw = None
    i = 12
    while i + 8 <= len(b):                                   # walk the chunks: id (4 bytes) + size (4) + data
        cid, n = b[i:i + 4], struct.unpack_from("<I", b, i + 4)[0]
        body = b[i + 8:i + 8 + n]
        if cid == b"fmt ":
            tag, ch, rate, _brate, align, bits = struct.unpack_from("<HHIIHH", body, 0)
            if tag == 0xFFFE and len(body) >= 26:            # WAVE_FORMAT_EXTENSIBLE: the real tag is in the GUID
                tag = struct.unpack_from("<H", body, 24)[0]
            fmt = (tag, ch, rate, align, bits)
        elif cid == b"data":
            raw = body
        i += 8 + n + (n & 1)                                 # chunks are padded to an even size
    if fmt is None or raw is None:
        raise WavError("WAV without fmt or data chunk")
    tag, ch, rate, align, bits = fmt
    if ch < 1 or align < 1:
        raise WavError("broken fmt chunk")
    frames = len(raw) // align
    raw = raw[:frames * align]
    if tag == 1 and bits == 8:                               # 8-bit WAV is unsigned (128 = silence)
        x = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128) / 128
    elif tag == 1 and bits == 16:
        x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
    elif tag == 1 and bits == 24:                            # 3 bytes per sample: put them in the top of an int32
        u = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        x = ((u[:, 0] << 8 | u[:, 1] << 16 | u[:, 2] << 24) >> 8).astype(np.float32) / 8388608
    elif tag == 1 and bits == 32:
        x = np.frombuffer(raw, "<i4").astype(np.float32) / 2147483648
    elif tag == 3 and bits in (32, 64):
        x = np.frombuffer(raw, "<f4" if bits == 32 else "<f8").astype(np.float32)
    else:
        raise WavError(f"unsupported WAV format (tag {tag}, {bits} bit)")
    return x.reshape(-1, ch), rate


def for_mpc(data, rate):
    """Make audio the MPC can load: at most 2 channels, 44100 Hz. -> (data, notes) notes = what was changed."""
    notes = []
    if data.shape[1] > 2:
        notes.append(f"kept the first 2 of {data.shape[1]} channels")
        data = data[:, :2]
    if rate != MPC_RATE:
        data = resample(data, rate, MPC_RATE)
        notes.append(f"resampled {rate} → {MPC_RATE} Hz")
    return data, notes


def resample(data, src, dst, half_taps=16):
    """Band-limited resampling (windowed sinc). Each output sample is a weighted sum of the 32 input samples around
    the spot it falls on; the weights are a sinc curve (the ideal low-pass) faded with a Hann window. When going
    down in rate the sinc is widened, so the highs that don't fit in the new rate are filtered out (no aliasing)."""
    if src == dst or len(data) == 0:
        return data
    ratio = src / dst                                        # input samples per output sample
    cut = min(1.0, dst / src)                                # low-pass cutoff, relative to the input's Nyquist
    n_out = int(round(len(data) / ratio))
    pad = np.pad(data, ((half_taps, half_taps + 1), (0, 0)))
    k = np.arange(-half_taps + 1, half_taps + 1)             # tap offsets around the spot
    out = np.empty((n_out, data.shape[1]), np.float32)
    step = 8192                                              # outputs per pass (keeps the temporary arrays small)
    for a in range(0, n_out, step):
        t = np.arange(a, min(a + step, n_out)) * ratio       # where each output falls in the input
        i0 = np.floor(t).astype(np.int64)
        d = (t - i0)[:, None] - k[None, :]                   # distance of each tap from the spot
        w = cut * np.sinc(cut * d) * (0.5 + 0.5 * np.cos(np.pi * d / half_taps))
        w /= w.sum(axis=1, keepdims=True)                    # gain 1 (no level change)
        idx = i0[:, None] + k[None, :] + half_taps
        out[a:a + len(t)] = np.einsum("nk,nkc->nc", w, pad[idx])
    return out


def to_int16(data):
    """float -1..1 -> int16, rounded and clipped (a clipped peak is better than a wrapped-around one)."""
    return np.clip(np.round(data * 32767), -32768, 32767).astype("<i2")


def wav_bytes(data, rate=MPC_RATE):
    """16-bit PCM WAV file contents, fmt + data (what the MPC's parser reads)."""
    pcm = to_int16(data).tobytes()
    ch = data.shape[1]
    fmt = struct.pack("<HHIIHH", 1, ch, rate, rate * ch * 2, ch * 2, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(pcm)) + pcm
    return b"RIFF" + struct.pack("<I", len(body)) + body


def write_wav(path, data, rate=MPC_RATE):
    with open(path, "wb") as f:
        f.write(wav_bytes(data, rate))
