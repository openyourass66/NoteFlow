import numpy as np
import pytest

from noteflow.melody import melody_events
from noteflow.options import AnalysisOptions
from noteflow.process import Cancelled
from threading import Event


def decode(frames, onsets=None, rms=None, *, isolated=True, **kwargs):
    return melody_events(frames, np.zeros_like(frames) if onsets is None else onsets,
                         np.full(len(frames), 0.2) if rms is None else rms,
                         np.arange(len(frames) + 1) * 0.01, 48,
                         isolated=isolated, cancel=None, **kwargs)


def phrase_frames(segments):
    frames = np.full((max(end for _, end, _ in segments), 25), .02)
    for start, end, pitch in segments:
        frames[start:end, pitch - 48] = .90
    return frames


def test_short_confidence_hole_is_joined_but_actual_silence_is_preserved():
    frames = np.full((100, 25), .03)
    frames[:, 12] = .8
    frames[40:44, 12] = .20
    assert len(decode(frames)) == 1
    frames[40:50, 12] = .02
    rms = np.full(100, .2)
    rms[40:50] = 0
    events = decode(frames, rms=rms)
    assert len(events) == 2
    assert events[0][1] <= .41 and events[1][0] >= .49


def test_model_reattacks_need_acoustic_evidence_when_available():
    frames = np.full((100, 25), .03)
    frames[:, 12] = .8
    onsets = np.zeros_like(frames)
    onsets[[20, 40, 60, 80], 12] = .95
    attacks = np.zeros(100)
    attacks[60] = 1
    events = decode(frames, onsets, attacks=attacks)
    assert [(s, e, p) for s, e, p, _ in events] == [(0, .6, 60), (.6, 1, 60)]


def test_bass_attack_does_not_retrigger_a_sustained_lead():
    from noteflow.transcription import _pitch_attacks

    sr, hop = 22050, 256
    t = np.arange(sr) / sr
    envelope = np.ones_like(t)
    envelope[(t >= .65) & (t < .72)] = 0
    lead = .2 * np.sin(2 * np.pi * 523.25 * t) * envelope
    bass = .5 * np.sin(2 * np.pi * 110 * t) * np.exp(-18 * np.maximum(t - .35, 0)) * (t >= .35)
    times = np.arange(100) * .01
    attacks = _pitch_attacks(lead + bass, sr, hop, times, 48, 25)
    assert attacks[32:40, 24].max() < .15
    assert attacks[70:78, 24].max() > .50

    frames = np.full((100, 25), .03)
    frames[:, 24] = .8
    onsets = np.zeros_like(frames)
    onsets[[35, 72], 24] = .95
    events = decode(frames, onsets, attacks=np.ones(100), pitch_attacks=attacks)
    assert [(s, e, p) for s, e, p, _ in events] == [(0, .72, 72), (.72, 1, 72)]


def test_short_strongly_attacked_note_and_real_octave_leap_survive():
    frames = np.full((100, 40), .03)
    frames[:40, 12] = .8
    frames[40:46, 14] = .9
    frames[46:, 26] = .8
    onsets = np.zeros_like(frames)
    onsets[40, 14] = .95
    onsets[46, 26] = .95
    assert [p for _, _, p, _ in decode(frames, onsets)] == [60, 62, 74]


def test_weak_reattack_requires_local_energy_recovery():
    frames = np.full((100, 25), .03)
    frames[:, 12] = .8
    onsets = np.zeros_like(frames)
    onsets[[30, 60], 12] = .25
    attacks = np.zeros(100)
    attacks[[30, 60]] = .55
    pitch_attacks = np.zeros_like(frames)
    pitch_attacks[[30, 60], 12] = .58
    rms = np.full(100, .2)
    rms[26:30] = .08
    events = decode(frames, onsets, rms, attacks=attacks, pitch_attacks=pitch_attacks)
    assert [(s, e, p) for s, e, p, _ in events] == [(0, .3, 60), (.3, 1, 60)]


def test_weak_short_note_survives_with_pitch_specific_attack():
    frames = np.full((100, 25), .03)
    frames[:45, 12] = .8
    frames[45:49, 14] = .95
    frames[49:, 12] = .8
    onsets = np.zeros_like(frames)
    onsets[45, 14] = .30
    pitch_attacks = np.zeros_like(frames)
    pitch_attacks[45, 14] = .6
    assert [p for _, _, p, _ in decode(frames, onsets, pitch_attacks=pitch_attacks)] == [60, 62, 60]
    assert 62 not in [p for _, _, p, _ in decode(frames, onsets)]


def test_vocal_reattacks_leave_at_least_75ms_between_boundaries():
    frames = phrase_frames([(0, 30, 60)])
    onsets = np.zeros_like(frames)
    onsets[[5, 14, 19, 25], 12] = [.90, .95, .90, .90]
    vocal = decode(frames, onsets)
    instrumental = decode(frames, onsets, isolated=False)

    assert [(s, e) for s, e, _, _ in vocal] == [(0, .14), (.14, .30)]
    assert len(instrumental) == 5


def test_vocal_slides_extend_the_main_note_but_do_not_bridge_a_longer_rest():
    frames = phrase_frames([(0, 8, 58), (10, 40, 60), (40, 48, 59), (52, 60, 58)])

    vocal = decode(frames)
    instrumental = decode(frames, isolated=False)

    assert [(s, e, p) for s, e, p, _ in vocal] == [(0, .48, 60), (.52, .60, 58)]
    assert [p for _, _, p, _ in instrumental] == [58, 60, 59, 58]


@pytest.mark.parametrize("attacked", [False, True])
def test_vocal_vibrato_absorbs_a_short_neighbor_only_without_a_strong_attack(attacked):
    frames = phrase_frames([(0, 20, 60), (20, 26, 61), (26, 50, 60)])
    onsets = np.zeros_like(frames)
    if attacked:
        onsets[20, 13] = .9

    events = decode(frames, onsets)

    if attacked:
        assert [p for _, _, p, _ in events] == [60, 61, 60]
    else:
        assert [(s, e, p) for s, e, p, _ in events] == [(0, .50, 60)]


def test_vocal_scale_cleanup_requires_duration_coverage_and_preserves_chromatic_notes():
    c_major = (60, 62, 64, 65, 67, 69, 71)
    anchors = [(30 * i, 30 * i + 25, pitch) for i, pitch in enumerate(c_major)]
    chromatic = [(210, 219, 61), (219, 250, 62), (260, 290, 66)]
    frames = phrase_frames(anchors + chromatic)

    assert [(s, e, p) for s, e, p, _ in decode(frames)[-2:]] == [
        (2.10, 2.50, 62), (2.60, 2.90, 66),
    ]
    assert [p for _, _, p, _ in decode(frames, isolated=False)[-3:]] == [61, 62, 66]

    local_change = phrase_frames(anchors + chromatic + [(300, 330, 61)])
    assert [p for _, _, p, _ in decode(local_change)[-4:]] == [61, 62, 66, 61]

    other_classes = [(300 + 30 * i, 325 + 30 * i, pitch)
                     for i, pitch in enumerate((61, 63, 66, 68, 70))]
    low_coverage = phrase_frames(other_classes + [
        (s + 500, e + 500, p) for s, e, p in anchors + chromatic
    ])
    assert [p for _, _, p, _ in decode(low_coverage)[-3:]] == [61, 62, 66]


def test_requested_range_cannot_fall_back_to_unwanted_polyphony():
    frames = np.full((100, 40), .03)
    frames[:, 2] = .9
    assert decode(frames, options=AnalysisOptions(pitch_min=60, pitch_max=84)) == []


def test_decoder_obeys_cancellation():
    cancel = Event()
    cancel.set()
    with pytest.raises(Cancelled):
        melody_events(np.ones((100, 25)), np.zeros((100, 25)), np.ones(100),
                      np.arange(101) * .01, 48, isolated=True, cancel=cancel)


def test_top_voice_mode_locks_onto_melody_over_louder_harmony_and_chords():
    # Lower accompaniment/harmony (MIDI 64 & 60) is louder than the top lead (MIDI 67 -> 69),
    # and only 3-4 semitones below. Top-voice mode must still extract the top melody.
    frames = np.full((120, 36), .02)
    frames[:60, 12] = .92   # MIDI 60 (louder chord root)
    frames[:60, 16] = .88   # MIDI 64 (louder 3rd below lead)
    frames[:60, 19] = .62   # MIDI 67 (actual top melody)
    frames[60:, 14] = .90   # MIDI 62 (louder harmony)
    frames[60:, 21] = .64   # MIDI 69 (actual top melody)
    # Default automatic mode (zero manual configuration) must detect polyphony and extract the top melody.
    auto_opts = AnalysisOptions()
    for isolated in (False, True):
        events = melody_events(frames, np.zeros_like(frames), np.full(120, 0.2),
                               np.arange(121) * 0.01, 48, isolated=isolated,
                               cancel=None, options=auto_opts)
        assert [p for _, _, p, _ in events] == [67, 69]


def test_center_focus_suppresses_hard_panned_accompaniment(tmp_path):
    import wave
    from noteflow.media import SAMPLE_RATE, _extract_center_wav

    t = np.arange(SAMPLE_RATE) / SAMPLE_RATE
    lead = 0.25 * np.sin(2 * np.pi * 523.25 * t)       # centered C5
    side_chord = 0.50 * np.sin(2 * np.pi * 220.0 * t)  # hard-panned A3 on left only
    left = lead + side_chord
    right = lead
    stereo = np.stack((left, right), axis=1)
    pcm = np.clip(np.round(stereo * 32767), -32768, 32767).astype("<i2")
    stereo_path = tmp_path / "stereo.wav"
    mono_path = tmp_path / "focused.wav"
    with wave.open(str(stereo_path), "wb") as wav:
        wav.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())

    duration, has_signal = _extract_center_wav(stereo_path, mono_path)
    assert has_signal and duration == pytest.approx(1.0, abs=0.01)
    with wave.open(str(mono_path), "rb") as wav:
        out = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(float) / 32768.0
    spectrum = np.abs(np.fft.rfft(out))
    freqs = np.fft.rfftfreq(len(out), 1 / SAMPLE_RATE)
    lead_energy = spectrum[np.argmin(np.abs(freqs - 523.25))]
    side_energy = spectrum[np.argmin(np.abs(freqs - 220.0))]
    assert lead_energy > side_energy * 2.5


def test_moderate_onset_ripples_without_strong_harmonic_attack_do_not_chop_sustained_note():
    frames = phrase_frames([(0, 120, 60)])
    onsets = np.full_like(frames, 0.25)
    onsets[[25, 55, 85], 12] = [0.68, 0.70, 0.66]
    attacks = np.full(120, 0.70)
    pitch_attacks = np.full_like(frames, 0.35)
    events = decode(frames, onsets, isolated=False, attacks=attacks, pitch_attacks=pitch_attacks)
    assert [(s, e, p) for s, e, p, _ in events] == [(0.0, 1.2, 60)]

    # A genuinely sharp repeated attack with strong pitch-specific onset still splits.
    onsets[60, 12] = 0.88
    pitch_attacks[60, 12] = 0.65
    events = decode(frames, onsets, isolated=False, attacks=attacks, pitch_attacks=pitch_attacks)
    assert [(s, e, p) for s, e, p, _ in events] == [(0.0, 0.6, 60), (0.6, 1.2, 60)]


def test_instrumental_weak_vibrato_blip_is_merged_but_strong_neighbor_survives():
    frames = np.full((60, 25), .02)
    frames[:20, 12] = .80
    frames[20:27, 13] = .55  # weak 70ms semitone vibrato blip
    frames[27:, 12] = .80
    events = decode(frames, isolated=False)
    assert [(s, e, p) for s, e, p, _ in events] == [(0.0, 0.6, 60)]

    frames[20:27, 13] = .90  # strong intentional neighbor note
    events = decode(frames, isolated=False)
    assert [p for _, _, p, _ in events] == [60, 61, 60]
