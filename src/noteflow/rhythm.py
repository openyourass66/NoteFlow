"""Estimate a tempo and first-beat offset from the decoded audio."""

import math
from dataclasses import dataclass
from statistics import median

from .media import AudioAsset, SAMPLE_RATE
from .score import BPM_MAX, BPM_MIN, ScoreSettings


@dataclass(frozen=True, slots=True)
class BeatEstimate:
    bpm: float = 120
    first_beat_s: float = 0
    reliable: bool = False


def from_beats(bpm: float, beats: tuple[float, ...]) -> BeatEstimate:
    if not BPM_MIN <= bpm <= BPM_MAX or len(beats) < 4 or not all(map(math.isfinite, beats)):
        return BeatEstimate()
    intervals = [right - left for left, right in zip(beats, beats[1:])]
    interval = median(intervals)
    if min(intervals) <= 0 or median(abs(value - interval) for value in intervals) / interval > 0.12:
        return BeatEstimate()
    bpm = round(bpm, 1)
    beat_s = ScoreSettings(bpm).tempo_us / 1_000_000
    offset = math.floor((beats[0] % beat_s) * 1000) / 1000
    return BeatEstimate(bpm, offset, True)


def correct_double_time(estimate: BeatEstimate, onset_rate: float) -> BeatEstimate:
    """Halve overly fast BPM estimates on sparse lyrical/ambient passages."""
    if not estimate.reliable or estimate.bpm < 148.0:
        return estimate
    beat_rate = estimate.bpm / 60.0
    if beat_rate <= 0 or onset_rate / beat_rate >= 0.60:
        return estimate
    half_bpm = round(estimate.bpm / 2.0, 1)
    if half_bpm < BPM_MIN:
        return estimate
    beat_s = ScoreSettings(half_bpm).tempo_us / 1_000_000
    offset = math.floor((estimate.first_beat_s % beat_s) * 1000) / 1000
    return BeatEstimate(half_bpm, offset, True)


def estimate(audio: AudioAsset) -> BeatEstimate:
    import librosa
    import numpy as np

    try:
        samples, _ = librosa.load(str(audio.path), sr=SAMPLE_RATE, mono=True)
        onset_env = librosa.onset.onset_strength(y=samples, sr=SAMPLE_RATE)
        tempo, frames = librosa.beat.beat_track(onset_envelope=onset_env, sr=SAMPLE_RATE, trim=False)
        bpm = np.asarray(tempo).reshape(-1)
        times = librosa.frames_to_time(frames, sr=SAMPLE_RATE)
        result = from_beats(float(bpm[0]), tuple(map(float, times))) if len(bpm) else BeatEstimate()
        if result.reliable and result.bpm >= 148.0 and len(samples):
            onsets = librosa.onset.onset_detect(onset_envelope=onset_env, sr=SAMPLE_RATE, delta=0.15, wait=4)
            onset_rate = len(onsets) / (len(samples) / SAMPLE_RATE)
            result = correct_double_time(result, onset_rate)
        return result
    except Exception:
        return BeatEstimate()
