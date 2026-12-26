"""Decode a continuous lead with explicit silence and evidence-based boundaries."""

from threading import Event

import numpy as np
from scipy.ndimage import median_filter
from scipy.signal import find_peaks

from .options import AnalysisOptions
from .process import check_cancelled


def _pitch_path(frames, onsets, rest_scores, cancel, *, top_voice=False):
    count, rest = frames.shape
    distance = np.abs(np.arange(rest)[:, None] - np.arange(rest))
    costs = np.zeros((rest + 1, rest + 1), dtype=np.float32)
    leap_slope = 0.16 if top_voice else 0.12
    leap_cap = 2.4 if top_voice else 1.8
    costs[:rest, :rest] = (1.65 if top_voice else 1.5) + np.minimum(leap_slope * distance, leap_cap)
    costs[:rest, rest] = 1.2
    costs[rest, :rest] = 1.5
    states = np.arange(rest + 1)
    costs[states, states] = 0
    changed = states[:, None] != states
    emissions = np.log(np.maximum(np.column_stack((frames, rest_scores)), 0.001))
    attacks = np.column_stack((2.0 * np.maximum(onsets - 0.35, 0), np.zeros(count)))
    scores = np.full(rest + 1, -np.inf)
    scores[rest] = 0
    previous = np.empty((count, rest + 1), dtype=np.int16)
    for index, (emission, attack) in enumerate(zip(emissions, attacks)):
        if index % 256 == 0:
            check_cancelled(cancel)
        options = scores[:, None] - costs + changed * attack
        best = options.argmax(axis=0)
        previous[index] = best
        scores = options[best, states] + emission
    path = np.empty(count, dtype=np.int16)
    state = int(scores.argmax())
    for index in range(count - 1, -1, -1):
        path[index] = state
        state = previous[index, state]
    return path


def _runs(path):
    cuts = np.r_[0, np.flatnonzero(path[1:] != path[:-1]) + 1, len(path)]
    return list(zip(cuts[:-1], cuts[1:]))


def _reattacks(onsets, rms, dt, attacks, pitch_attacks, *, vocal_times=None):
    spacing = max(2, round(.035 / dt))
    radius = max(spacing + 1, round(.065 / dt))
    rms = median_filter(rms, size=3, mode="nearest")
    valleys, _ = find_peaks(-rms)
    peaks, _ = find_peaks(onsets, height=.14, prominence=.10)
    acoustic = np.array([], dtype=int)
    if pitch_attacks is not None:
        acoustic, _ = find_peaks(pitch_attacks, height=.48, prominence=.22)
    candidates = []
    for index in np.union1d(peaks, acoustic):
        if index < spacing or len(onsets) - index < spacing:
            continue
        first, last = max(0, index - radius), min(len(onsets), index + radius + 1)
        nearby = slice(max(0, index - spacing), min(len(onsets), index + spacing + 1))
        pa_max = float(pitch_attacks[nearby].max()) if pitch_attacks is not None else 0.0
        if pitch_attacks is not None and pa_max < .30:
            continue
        if attacks is not None and attacks[nearby].max() < .30:
            continue
        preceding = np.searchsorted(valleys, index, side="right")
        recovered = False
        if preceding and (valley := valleys[preceding - 1]) > first:
            before, after = rms[first:valley].max(), rms[index:last].max()
            recovered = min(before, after) > 1e-8 and rms[valley] <= .66 * min(before, after)
        local_floor = float(np.median(onsets[first:last]))
        onset = float(onsets[index])
        if pitch_attacks is not None:
            # With per-pitch harmonic evidence, require stronger onset prominence or
            # energy recovery so vibrato, reverb, and backing ripples do not chop sustained notes.
            strong = (onset >= max(.78, local_floor + .30) and pa_max >= .45) or (
                onset >= max(.65, local_floor + .25) and pa_max >= .62 and recovered
            )
            weak = onset >= max(.14, local_floor + .10) and pa_max >= .55
            acoustic_peak = float(pitch_attacks[index]) >= .58
        else:
            strong = onset >= max(.60, local_floor + .20)
            weak = False
            acoustic_peak = False
        if strong or (recovered and (weak or acoustic_peak)):
            candidates.append((strong, onset, index))

    splits = []
    blocked = np.zeros(len(onsets), dtype=bool)
    min_gap = max(spacing, round(.08 / dt)) if pitch_attacks is not None else spacing
    for _, onset, index in sorted(candidates, reverse=True):
        if vocal_times is not None and min(vocal_times[index] - vocal_times[0],
                                           vocal_times[-1] - vocal_times[index]) < .075 - 1e-9:
            continue
        if pitch_attacks is not None and vocal_times is None and onset < .82:
            if index < min_gap or len(onsets) - index < min_gap:
                continue
        if not blocked[index]:
            splits.append(index)
            if vocal_times is None:
                gap = spacing if onset >= .82 else min_gap
                blocked[max(0, index - gap + 1):index + gap] = True
            else:
                start, end = np.searchsorted(vocal_times, (
                    vocal_times[index] - .075 + 1e-9, vocal_times[index] + .075 - 1e-9,
                ))
                blocked[start:end] = True
    return np.asarray(sorted(splits), dtype=int)


def _duration(event):
    return event[1] - event[0]


def _touching(left, right):
    return right[0] - left[1] <= .025 + 1e-9


def _absorb_neighbors(events, can_absorb):
    events = list(events)
    kept = []
    for index, event in enumerate(events):
        left = kept[-1] if kept else None
        right = events[index + 1] if index + 1 < len(events) else None
        into_left = left is not None and _touching(left, event) and can_absorb(event, left, True)
        into_right = right is not None and _touching(event, right) and can_absorb(event, right, False)
        if into_left and (not into_right or _duration(left) >= _duration(right)):
            kept[-1] = (left[0], event[1], left[2], left[3])
        elif into_right:
            events[index + 1] = (event[0], right[1], right[2], right[3])
        else:
            kept.append(event)
    return kept


def _clean_instrumental_vibrato(events, strong_attacks):
    """Merge weak unattacked semitone vibrato blips sandwiched inside a sustained note."""
    cleaned = []
    for event in events:
        if len(cleaned) >= 2:
            first, middle = cleaned[-2:]
            if (first[2] == event[2] and abs(middle[2] - event[2]) == 1
                    and _duration(middle) <= .075 + 1e-9 and middle[3] < .65
                    and _touching(first, middle) and _touching(middle, event)
                    and middle[0] not in strong_attacks and event[0] not in strong_attacks):
                strength = ((_duration(first) * first[3] + _duration(event) * event[3])
                            / (_duration(first) + _duration(event)))
                cleaned[-2:] = [(first[0], event[1], event[2], strength)]
                continue
        cleaned.append(event)
    return cleaned


def _clean_vocal_events(events, strong_attacks, confirmed_attacks):
    sustained = []
    for event in events:
        if len(sustained) >= 2:
            first, middle = sustained[-2:]
            if (first[2] == event[2] and abs(middle[2] - event[2]) == 1
                    and _duration(middle) <= .09 + 1e-9
                    and _touching(first, middle) and _touching(middle, event)
                    and middle[0] not in strong_attacks and event[0] not in strong_attacks):
                strength = ((_duration(first) * first[3] + _duration(event) * event[3])
                            / (_duration(first) + _duration(event)))
                sustained[-2:] = [(first[0], event[1], event[2], strength)]
                continue
        sustained.append(event)

    def is_slide(short, main, trailing):
        interval = short[2] - main[2]
        return (short[0] not in strong_attacks and short[0] not in confirmed_attacks
                and 1 <= abs(interval) <= 2
                and (not trailing or interval < 0) and _duration(short) <= .085 + 1e-9
                and _duration(main) + 1e-9 >= max(.14, 2.2 * _duration(short)))

    events = _absorb_neighbors(sustained, is_slide)
    if not events:
        return events
    durations = np.zeros(12)
    for event in events:
        durations[event[2] % 12] += _duration(event)
    # Every natural minor has the same pitch classes as its relative major.
    scales = (np.arange(12)[:, None] + (0, 2, 4, 5, 7, 9, 11)) % 12
    coverage = durations[scales].sum(axis=1)
    best = coverage.max()
    if best < .82 * durations.sum():
        return events

    best_scales = [set(scale) for scale in scales[np.isclose(coverage, best, rtol=0, atol=1e-9)]]
    in_scale = set.intersection(*best_scales)
    out_of_scale = set(range(12)) - set.union(*best_scales)
    chromatic_anchors = [
        sorted((event[0], event[1]) for event in events
               if event[2] % 12 == pitch and _duration(event) > .095 + 1e-9)
        for pitch in range(12)
    ]
    anchor_starts = [[start for start, _ in anchors] for anchors in chromatic_anchors]

    def is_scale_glitch(short, main, _trailing):
        pitch = short[2] % 12
        if (short[0] in confirmed_attacks or _duration(short) > .095 + 1e-9
                or pitch not in out_of_scale or main[2] % 12 not in in_scale
                or abs(short[2] - main[2]) != 1):
            return False
        # A nearby sustained use of this pitch class can mark a local key change.
        index = np.searchsorted(anchor_starts[pitch], short[0])
        return all(start - short[1] > 1 or short[0] - end > 1
                   for start, end in chromatic_anchors[pitch][max(0, index - 1):index + 1])

    return _absorb_neighbors(events, is_scale_glitch)


def melody_events(frames, onsets, rms, times, midi_offset, *, isolated, cancel,
                  options: AnalysisOptions | None = None, attacks=None, pitch_attacks=None):
    if not len(frames):
        return []
    frames = np.nan_to_num(np.asarray(frames, dtype=float), nan=0, posinf=0, neginf=0)
    onsets = np.clip(np.nan_to_num(onsets, nan=0), 0, 1)
    frames = np.clip(frames, 0, 1)
    dt = float(np.median(np.diff(times)))
    if dt <= 0 or len(times) != len(frames) + 1 or len(rms) != len(frames):
        raise ValueError("Invalid analysis timebase")
    if options is not None:
        pitches = np.arange(frames.shape[1]) + midi_offset
        frames[:, (pitches < options.pitch_min) | (pitches > options.pitch_max)] = 0

    # Smooth only frame-sized glitches; leave onset evidence intact.
    support = median_filter(frames, size=(3, 1), mode="nearest")
    mode = options.lead_mode if options is not None else "balanced"
    top_voice = mode == "top"
    if mode == "auto" and frames.shape[1] > 12:
        active_bins = support >= 0.35
        active_frames = active_bins.any(axis=1)
        if np.any(active_frames):
            higher_any = np.maximum.accumulate(support[:, ::-1], axis=1)[:, ::-1]
            higher_3 = np.concatenate((higher_any[:, 3:], np.zeros((len(support), 3))), axis=1)
            poly_frames = (active_bins & (higher_3 >= 0.35)).any(axis=1)
            poly_ratio = float(np.count_nonzero(poly_frames)) / float(np.count_nonzero(active_frames))
            top_pitches = (frames.shape[1] - 1) - active_bins[poly_frames, ::-1].argmax(axis=1)
            # Only lock onto the top voice when there is a real moving upper melody (>= 2 distinct pitches),
            # never for a static bass overtone.
            top_voice = poly_ratio >= 0.18 and len(np.unique(top_pitches)) >= 2
    if top_voice and frames.shape[1] > 12:
        # Skyline top-voice preference: suppress inner harmonies and lower chords
        # (>= 3 semitones below an active higher melody) even when louder than the lead.
        higher_any = np.maximum.accumulate(support[:, ::-1], axis=1)[:, ::-1]
        higher_3 = np.concatenate((higher_any[:, 3:], np.zeros((len(support), 3))), axis=1)
        upper_strength = np.clip((higher_3 - 0.28) / 0.32, 0, 1)
        support = support * (1.0 - 0.74 * upper_strength)
        # Track the local register of the highest active voice (not the globally loudest bass/chord).
        active_top = frames >= 0.34
        has_top = active_top.any(axis=1)
        if np.any(has_top):
            top_bins = (frames.shape[1] - 1) - active_top[:, ::-1].argmax(axis=1).astype(float)
            indices = np.arange(len(support))
            top_bins = np.interp(indices, indices[has_top], top_bins[has_top])
            window = max(3, round(3.0 / dt) | 1)
            center = median_filter(top_bins, size=window, mode="nearest")
            below = np.maximum(center[:, None] - np.arange(frames.shape[1])[None, :], 0)
            above = np.maximum(np.arange(frames.shape[1])[None, :] - center[:, None], 0)
            support *= np.maximum(0.28, np.exp(-0.18 * np.maximum(below - 5, 0) - 0.08 * np.maximum(above - 12, 0)))
    elif not isolated and frames.shape[1] > 24:
        active = frames >= 0.30
        higher = np.maximum.accumulate(frames[:, ::-1], axis=1)[:, ::-1]
        higher = np.concatenate((higher[:, 7:], np.zeros((len(frames), 7))), axis=1)
        underneath = active & (higher > 0.45) & (frames + 0.04 < higher)
        backing = underneath.sum(axis=0) / (active.sum(axis=0) + 24)
        support *= 1 - 0.75 * backing
        # Follow the local register of the predominant line, not a permanent
        # penalty attached to a pitch class. This can move with a new phrase.
        strongest = support.argmax(axis=1).astype(float)
        reliable = support.max(axis=1) >= 0.45
        if np.any(reliable):
            indices = np.arange(len(support))
            strongest = np.interp(indices, indices[reliable], strongest[reliable])
            window = max(3, round(4.0 / dt) | 1)
            center = median_filter(strongest, size=window, mode="nearest")
            distance = np.abs(np.arange(frames.shape[1])[None, :] - center[:, None])
            support *= np.maximum(0.40, np.exp(-0.13 * np.maximum(distance - 9, 0)))
    quiet_level = max(1e-8, 0.035 * float(np.quantile(rms, 0.95)))
    quiet = np.clip(1 - rms / quiet_level, 0, 1)
    rest_scores = 0.30 + 0.60 * quiet
    path = _pitch_path(support, onsets, rest_scores, cancel, top_voice=top_voice)
    rest = frames.shape[1]

    # Bridge a short confidence hole only in the SAME pitch, with acoustic
    # support and no new attack. A genuine quiet gap remains a rest.
    runs = _runs(path)
    for index, (start, end) in enumerate(runs):
        if index == 0 or index == len(runs) - 1 or path[start] != rest:
            continue
        pitch = path[start - 1]
        if (pitch == path[end] and pitch != rest and times[end] - times[start] <= 0.065
                and np.min(rms[start:end]) >= quiet_level
                and np.mean(frames[start:end, pitch]) >= 0.16
                and np.max(onsets[max(0, start - 1):min(len(path), end + 2), pitch]) < 0.60):
            path[start:end] = pitch

    events = []
    provisional = set()
    strong_attacks = set()
    confirmed_attacks = set()
    for start, end in _runs(path):
        pitch = path[start]
        if pitch == rest:
            continue
        duration = times[end] - times[start]
        around_start = slice(max(0, start - 1), min(end, start + 3))
        attack = float(onsets[around_start, pitch].max())
        strength = float(frames[start:end, pitch].mean())
        acoustic_attack = pitch_attacks is not None and pitch_attacks[around_start, pitch].max() >= .40
        credible_short = strength >= .48 and (attack >= .55 or (attack >= .20 and acoustic_attack))
        too_short = duration < .065 and not credible_short
        if end - start < 2 or duration < .022 or (too_short and not isolated):
            continue
        splits = start + _reattacks(onsets[start:end, pitch], rms[start:end], dt,
                                   None if attacks is None else attacks[start:end],
                                   None if pitch_attacks is None else pitch_attacks[start:end, pitch],
                                   vocal_times=times[start:end + 1] if isolated else None)
        for first, last in zip(np.r_[start, splits], np.r_[splits, end]):
            strength = float(frames[first:last, pitch].mean())
            event = (float(times[first]), float(times[last]), int(pitch) + midi_offset, strength)
            events.append(event)
            boundary = slice(max(0, first - 1), min(last, first + 3))
            if onsets[boundary, pitch].max() >= .60:
                strong_attacks.add(event[0])
            if isolated:
                if too_short:
                    provisional.add(event)
                if (onsets[boundary, pitch].max() >= .20 and pitch_attacks is not None
                        and pitch_attacks[boundary, pitch].max() >= .40):
                    confirmed_attacks.add(event[0])
    if isolated:
        events = [event for event in _clean_vocal_events(events, strong_attacks, confirmed_attacks)
                  if event not in provisional]
    else:
        events = _clean_instrumental_vibrato(events, strong_attacks)
    check_cancelled(cancel)
    return events


def clean_vocal_notes(notes, audio_path, sample_rate: int = 22050):
    """Merge unattacked same-pitch splits and absorb short vocal slides/glitches."""
    if len(notes) < 2:
        return notes
    import librosa
    from dataclasses import replace

    hop = 256
    try:
        samples, _ = librosa.load(str(audio_path), sr=sample_rate, mono=True)
    except Exception:
        return notes
    if not len(samples):
        return notes
    rms = librosa.feature.rms(y=samples, frame_length=1024, hop_length=hop)[0]
    rms = median_filter(rms, size=3, mode="nearest")
    flux = librosa.onset.onset_strength(y=samples, sr=sample_rate, hop_length=hop)
    scale = max(1e-8, float(np.quantile(flux, 0.95)))
    attacks = np.clip(flux / scale, 0, 1)
    times = librosa.frames_to_time(np.arange(len(rms)), sr=sample_rate, hop_length=hop)
    valleys, _ = find_peaks(-rms)

    def has_reattack(boundary_s: float) -> bool:
        idx = int(np.searchsorted(times, boundary_s))
        lo_atk, hi_atk = max(0, idx - 3), min(len(attacks), idx + 4)
        if lo_atk < hi_atk and float(attacks[lo_atk:hi_atk].max()) >= 0.55:
            return True
        lo_rms, hi_rms = max(0, idx - 6), min(len(rms), idx + 7)
        if lo_rms < idx < hi_rms:
            preceding = np.searchsorted(valleys, idx, side="right")
            if preceding and (valley := valleys[preceding - 1]) > lo_rms:
                before = float(rms[lo_rms:valley].max()) if valley > lo_rms else 0.0
                after = float(rms[idx:hi_rms].max()) if hi_rms > idx else 0.0
                if min(before, after) > 1e-8 and rms[valley] <= 0.55 * min(before, after):
                    return True
        return False

    merged = [notes[0]]
    for note in notes[1:]:
        prev = merged[-1]
        if (note.midi == prev.midi and note.start_s - prev.end_s <= 0.03 + 1e-9
                and not has_reattack(note.start_s)):
            merged[-1] = replace(prev, end_s=max(prev.end_s, note.end_s),
                                 velocity=max(prev.velocity, note.velocity))
        else:
            merged.append(note)

    strong_attacks = set()
    confirmed_attacks = set()
    raw_events = []
    meta = {}
    for note in merged:
        strength = 0.85 if note.strength is None else note.strength
        event = (note.start_s, note.end_s, note.midi, strength)
        raw_events.append(event)
        meta[(note.start_s, note.midi)] = note
        idx = int(np.searchsorted(times, note.start_s))
        lo, hi = max(0, idx - 3), min(len(attacks), idx + 4)
        peak = float(attacks[lo:hi].max()) if lo < hi else 0.0
        if peak >= 0.65:
            strong_attacks.add(note.start_s)
        if peak >= 0.45:
            confirmed_attacks.add(note.start_s)

    cleaned = _clean_vocal_events(raw_events, strong_attacks, confirmed_attacks)
    result = []
    for index, (start_s, end_s, midi, strength) in enumerate(cleaned):
        base = meta.get((start_s, midi))
        if base is not None:
            result.append(replace(base, start_s=start_s, end_s=end_s, strength=strength))
        else:
            from .notes import NoteEvent
            result.append(NoteEvent(f"v{index}", start_s, end_s, midi, strength, 80))
    return tuple(result)
