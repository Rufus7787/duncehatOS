"""
chop.py - cutting a sample into slices: where the cuts go, and turning the cuts into separate samples.

On the MPC500 a pad plays a whole sample (trim points belong to the sample, and the 500 can't make Patched Phrases),
so 8 slices on 8 pads = 8 separate WAVs. The app cuts them on the PC: snap to zero crossings, small fade-out,
then each slice is its own WAV.

A slice list is just the list of START points (in frames, sorted, first one = 0). Slice i runs from starts[i] to
starts[i+1] (the last one to the end of the sample).
"""
import numpy as np

MAX_SLICES = 48                                          # one per pad (4 banks x 12)


def mono(data):
    """(frames, channels) -> one channel (the average), for finding cuts. The slices themselves keep stereo."""
    return data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]


# ------------------------------------------------------------------ where the cuts go
def equal(frames, slices):
    """`slices` slices of the same length."""
    slices = max(1, min(MAX_SLICES, int(slices)))
    return sorted({int(round(i * frames / slices)) for i in range(slices)})


def transients(data, rate, sensitivity=50, min_gap_ms=60):
    """Cuts at the hits (drum attacks, note starts).

    How: the sample is cut into short frames (512 samples, every 256). For each frame we take the energy of the
    *changes* in the signal (a first difference: that lifts the highs, where attacks live) in dB. A hit is a frame
    whose energy jumps by more than a threshold over the two frames before it. sensitivity 0..100: 100 = jumps of
    3 dB count (many cuts), 0 = only jumps of 18 dB (just the big hits). Quiet frames (45 dB under the loudest) are
    ignored, so noise and reverb tails don't get cut. Two cuts are at least min_gap_ms apart (the bigger jump wins).

    The same for the middle (everything above the kick, without lifting the highs): a snare under a ringing open hat
    hardly shows in the highs (3.5 dB), its body does (16 dB). The loudest hit of Rufus' Impeach break got no cut
    before this (2026-12-28).
    """
    x = mono(data)
    if len(x) < 1024:
        return [0]
    hop, win = 256, 512
    starts = np.arange(0, len(x) - win, hop)

    def jumps(band):
        """-> (jump in dB of every frame, is it loud enough to count)"""
        c = np.concatenate([[0.0], np.cumsum(band.astype(np.float64) ** 2)])   # running sum: any frame's energy in O(1)
        db = 10 * np.log10(c[starts + win] - c[starts] + 1e-12)
        r = np.zeros_like(db)
        r[2:] = db[2:] - np.maximum(db[1:-1], db[:-2])   # jump over the louder of the 2 frames before
        return r, db > db.max() - 45
    highs, loud_h = jumps(np.diff(x, prepend=x[0]))      # first difference = "how fast does it change"
    body, loud_b = jumps(x - _box(x, int(0.003 * rate)))
    rise = np.maximum(np.where(loud_h, highs, 0), np.where(loud_b, body, 0))
    thr = 3 + (100 - float(sensitivity)) / 100 * 15
    cand = np.flatnonzero(rise > thr)
    gap = int(min_gap_ms / 1000 * rate)
    picked = []                                          # (frame index, rise), strongest first, keep min_gap
    for j in sorted(cand, key=lambda j: -rise[j]):
        pos = _attack_start(x, int(starts[j]), hop, win)
        if all(abs(pos - p) >= gap for p, _ in picked):
            picked.append((pos, rise[j]))
        if len(picked) >= MAX_SLICES:
            break
    cuts = sorted(p for p, _ in picked if p >= gap)      # a hit right at the start = slice 0 anyway
    return [0] + cuts[:MAX_SLICES - 1]


def _attack_start(x, at, hop, win):
    """The frame tells roughly where the hit is (+- a frame). Find the first sample in that area that gets above
    a quarter of the area's peak, then back 1 ms: the cut lands just before the attack, not in it. When what rings
    before it is louder than that quarter (a snare under an open hat), the sound has to get above the ringing first."""
    a, b = max(0, at - hop), min(len(x), at + win)
    seg = np.abs(x[a:b])
    if not len(seg) or seg.max() <= 0:
        return at
    peak = seg.max()
    before = np.abs(x[max(0, a - hop):a])
    ring = float(before.max()) if len(before) else 0.0
    level = peak * 0.25 if ring < peak * 0.25 else min(ring + (peak - ring) * 0.25, peak * 0.9)
    first = int(np.argmax(seg > level))
    return max(0, a + first - 44)


# ------------------------------------------------------------------ notes: bass lines, melodies
def pitch_track(x, rate, step_ms=10):
    """-> (times in samples, MIDI note numbers with decimals; nan = no clear pitch), one value every step_ms.

    How (autocorrelation): a tone repeats itself every period. Take 60 ms, slide it along the sound and look at which
    shift it fits itself best: that shift is the period, and rate / period the pitch. Done on every 8th sample of a
    smoothed copy: more than enough for 35..500 Hz, and 60 times less work."""
    dec = 8
    y = _box(x, dec)[::dec]
    fs = rate / dec
    w, lo, hi = int(0.06 * fs), int(fs / 500), int(fs / 35)
    step = step_ms / 1000 * fs
    times, notes = [], []
    quiet = 0.01 * (np.sqrt((y * y).mean()) + 1e-9)
    for k in range(int(max(0, len(y) - w - hi - 1) / step)):
        a = int(k * step)
        times.append(a * dec)
        seg = y[a:a + w + hi]
        win = np.lib.stride_tricks.sliding_window_view(seg, w)[lo:]          # the 60 ms, shifted by lo, lo + 1, ...
        ref = seg[:w]
        fit = win @ ref / (np.sqrt((win * win).sum(axis=1) * (ref * ref).sum()) + 1e-12)     # 1 = fits exactly
        top = fit.max()
        if np.sqrt((ref * ref).mean()) < quiet or top < 0.85:
            notes.append(np.nan)
            continue
        i = int(np.argmax(fit > 0.95 * top))                 # the FIRST good fit: 2 periods fit just as well as 1
        while i + 1 < len(fit) and fit[i + 1] > fit[i]:
            i += 1
        notes.append(69 + 12 * np.log2(fs / (lo + i) / 440))
    return np.array(times, dtype=int), np.array(notes)


def notes(data, rate, sensitivity=50, min_gap_ms=90):
    """Cuts at the notes of a bass line or melody: where a string gets plucked again (also the same note twice), and
    where the pitch changes (also without a pluck: slides, legato). transients() finds nothing there: a bass note that
    follows a ringing one hardly gets louder.

    Plucks: the level of what lies above ~1.5 kHz (12 ms average): a ringing bass has little there, the finger or pick
    has. A rise of 14 dB (sensitivity 0) .. 3 dB (100) counts. Pitch: a new note that holds for 70 ms, at least 0.7
    semitone away; it always counts, but not next to a pluck (that is the same note, and the pluck is more exact)."""
    x = mono(data).astype(np.float64)
    if len(x) < rate // 5:
        return [0]
    hop, back = rate // 200, 6                               # 5 ms steps, compared with the 30 ms before
    n = max(2, rate // 1600)
    top = x - _box(_box(x, n), n)
    env = 20 * np.log10(np.sqrt(_box(top * top, int(0.012 * rate)))[::hop] + 1e-6)
    thr = 3 + (100 - float(sensitivity)) / 100 * 11
    found = []                                               # (position, how sure)
    for j in range(back, len(env) - 3):
        peak, floor = env[j:j + 3].max(), env[j - back:j].min()
        if peak - floor > thr and peak > env.max() - 30:
            start = j - back + int(np.flatnonzero(env[j - back:j + 3] <= floor + 0.25 * (peak - floor))[-1])
            found.append((start * hop, peak - floor))
    gap = int(min_gap_ms / 1000 * rate)
    picked = []
    for pos, _r in sorted(found, key=lambda f: -f[1]):       # strongest first, keep the gap
        if all(abs(pos - p) >= gap for p in picked):
            picked.append(pos)
    times, pitch = pitch_track(x, rate)
    held, now = 7, None                                      # 7 steps of 10 ms
    for k in range(len(pitch) - held + 1):
        part = pitch[k:k + held]
        if np.isnan(part).any() or part.max() - part.min() > 0.8:
            continue
        note = float(np.median(part))
        if now is not None and abs(note - now) >= 0.7 and all(abs(times[k] - p) >= gap for p in picked):
            picked.append(int(times[k]))
        now = note
    return [0] + sorted(p for p in picked if gap <= p < len(x) - gap // 2)[:MAX_SLICES - 1]


def zero_cross(data, pos, radius=441):
    """The zero crossing nearest to pos (within radius frames, 10 ms at 44.1 kHz): a cut there makes no click."""
    x = mono(data)
    a, b = max(0, pos - radius), min(len(x) - 1, pos + radius)
    if b - a < 2:
        return pos
    seg = x[a:b + 1]
    flips = np.flatnonzero(np.signbit(seg[:-1]) != np.signbit(seg[1:]))   # sign changes between k and k+1
    if not len(flips):
        return pos
    k = flips + (np.abs(seg[flips + 1]) < np.abs(seg[flips]))          # the side closer to 0
    best = k[np.argmin(np.abs(a + k - pos))]
    return int(a + best)


def snap_all(data, starts):
    out = [0] + [zero_cross(data, s) for s in starts[1:]]
    return sorted(set(out))


def bpm_fits(frames, rate):
    """If the sample is a loop of 1, 2, 4 or 8 bars in 4/4: every tempo between 70 and 180 BPM that fits, as
    [(bpm, bars)]. That can be two: 3 s = 1 bar at 80 or 2 bars at 160."""
    sec = frames / rate
    return [(round(bars * 240 / sec, 1), bars) for bars in (1, 2, 4, 8) if 70 <= bars * 240 / sec <= 180]


HITS_PER_BEAT = 2.6               # a normal break: eighths plus some sixteenths


def bpm_guess(frames, rate, hits=None):
    """The likeliest of bpm_fits() -> (bpm, bars), or (None, None).

    hits = how many hits / notes the loop has. With two tempos that fit, the one that gives the most normal number of
    hits per beat wins: Rufus' 3 s Impeach bar has 9 hits = 2.3 per beat at 80 BPM, but only 1.1 at 160 (nobody plays a
    break that empty). It can still be wrong (hip hop with sixteenth hats looks like drum and bass at double speed), so
    the editor also offers the other one. Without hits: 85-180 first, where most breaks live."""
    fits = bpm_fits(frames, rate)
    if not fits:
        return None, None
    if hits and hits >= 4:
        return min(fits, key=lambda f: abs(np.log(hits / (f[1] * 4) / HITS_PER_BEAT)))
    return next((f for f in fits if f[0] >= 85), fits[0])


def bpm_slices(frames, rate, bpm, per_beat=1, cap=True):
    """Cuts on the beat grid of a given tempo (per_beat 1 = every beat, 2 = eighths, 4 = sixteenths).
    cap=False gives every grid cut even past 48 (best_of() then picks which ones stay)."""
    step = rate * 60 / float(bpm) / per_beat
    n = max(1, int(round(frames / step)))
    if cap:
        n = min(MAX_SLICES, n)
    return sorted({int(round(i * step)) for i in range(n) if i * step < frames})


def _box(x, n):
    """Moving average over n samples (a cheap low-pass / envelope), same length as x."""
    c = np.concatenate([[0.0], np.cumsum(x, dtype=np.float64)])
    i = np.arange(len(x))
    a, b = np.maximum(0, i - n // 2), np.minimum(len(x), i + n // 2 + 1)
    return (c[b] - c[a]) / (b - a)


def onset_curve(data, rate):
    """How hard something STARTS at each sample: the rise of three envelopes added up.
    highs (first difference: cymbals, snare crack), mids (snare body) and lows (~3 ms moving average: the kick).
    Each envelope is normalised to its own peak, so a loud kick doesn't drown a snare. Only rises count."""
    x = mono(data).astype(np.float64)
    w = max(8, int(0.004 * rate))                       # 4 ms envelopes
    low = _box(x, int(0.003 * rate))                     # ~150 Hz and down
    hi = np.diff(x, prepend=x[0])                       # tilts towards the highs
    mid = x - low                                        # everything above the kick
    out = np.zeros(len(x))
    for band, k in ((hi, 1.0), (mid, 1.0), (low, 0.5)):
        e = np.sqrt(_box(band * band, w))
        e /= e.max() + 1e-12
        out += k * np.maximum(0.0, np.diff(e, prepend=e[0]))
    return _box(out, max(4, int(0.0015 * rate)))


def snap_to_hits(data, rate, starts, early_ms=10, late_ms=30, before_ms=2):
    """Grid cuts -> onto the real hits. A played break is never exactly on the grid: drummers sit a little behind
    the beat (the Amen 10-25 ms). For every cut, look from early_ms before to late_ms after it, find where the
    strongest attack starts and put the cut before_ms in front of it. The window leans late on purpose: looking
    far back would grab the hit before. Slice 0 stays at 0."""
    on = onset_curve(data, rate)
    a_n, l_n, b_n = int(early_ms / 1000 * rate), int(late_ms / 1000 * rate), int(before_ms / 1000 * rate)
    out = [0]
    for s in starts[1:]:
        a, b = max(1, s - a_n), min(len(on), s + l_n)
        if b - a < 4:
            out.append(s)
            continue
        out.append(max(out[-1] + 1, a + int(np.argmax(on[a:b])) - b_n))
    return sorted(set(out))


def best_of(data, rate, starts, n=MAX_SLICES, keep_every=2):
    """Too many cuts for the pads (4 bars of 16ths = 64, a program has 48): keep n of them.
    Every keep_every-th cut always stays (with 16ths and keep_every=2: all the 8ths, so the break still plays in
    order). Of the others, the ones with the strongest attack stay: a 16th with a ghost snare or a double kick on it
    beats a 16th that only has the ride ringing. Cuts come back sorted; each slice then runs to the next kept cut."""
    if len(starts) <= n:
        return list(starts)
    on = onset_curve(data, rate)
    w = int(0.008 * rate)
    fixed = [s for i, s in enumerate(starts) if i % keep_every == 0]
    rest = [s for i, s in enumerate(starts) if i % keep_every]
    room = max(0, n - len(fixed))
    score = [float(on[s:s + w].max()) if s < len(on) else 0.0 for s in rest]
    best = sorted(range(len(rest)), key=lambda k: -score[k])[:room]
    return sorted(fixed[:n] + [rest[k] for k in best])


# ------------------------------------------------------------------ cuts -> samples
def render(data, starts, fade_out_ms=3.0, rate=44100, normalize=False):
    """Slices as separate arrays. A short linear fade-out at the end of each slice: the next hit starts there, and
    a hard cut in the middle of a wave clicks. normalize = each slice's peak to -0.3 dB."""
    ends = list(starts[1:]) + [len(data)]
    fade = int(fade_out_ms / 1000 * rate)
    out = []
    for s, e in zip(starts, ends):
        sl = data[s:e].astype(np.float32).copy()
        n = min(fade, len(sl) // 2)
        if n > 1:
            sl[-n:] *= np.linspace(1.0, 0.0, n, dtype=np.float32)[:, None]
        if normalize:
            peak = float(np.abs(sl).max()) if len(sl) else 0.0
            if peak > 1e-6:
                sl *= 0.966 / peak                       # 0.966 = -0.3 dB
        out.append(sl)
    return out
