from dataclasses import replace

import mido
import pytest

from noteflow.export import export_score, write_midi
from noteflow.notes import NoteEvent
from noteflow.rhythm import from_beats
from noteflow.score import BAR, ScoreSettings, build_score, rekey, to_text


def note(index, start, end, midi, strength=0.5):
    return NoteEvent(str(index), start, end, midi, strength, 80)


def test_jianpu_renders_rest_and_cross_bar_tie():
    score = build_score((note(1, 0, 0.5, 60), note(2, 0.5, 0.75, 62),
                         note(3, 1, 1.25, 75), note(4, 1.75, 2.25, 67)), ScoreSettings())
    assert to_text(score) == "1=C  4/4  BPM=120\n1[1] 2[1/2] 0[1/2] ♭3^[1/2] 0[1] 5[1/2]~ | 5[1/2] 0[2] 0[1] 0[1/2]\n"
    assert all(sum(t.duration_tick for t in bar) == BAR for bar in score.measures)
    assert score.measures[0][-1].note_id == score.measures[1][0].note_id == "4"


def test_first_beat_shift_and_rekey_preserve_absolute_pitch():
    original = build_score((note(1, 0, 0.5, 60),), ScoreSettings(first_beat_s=0.3))
    changed = rekey(original, 2, revision=3)
    assert changed.grid is original.grid
    assert changed.grid.shift_ticks == BAR
    assert changed.grid.notes[0].start_tick == 1680
    assert changed.revision == 3
    assert "♭7v" in to_text(changed)


def test_deterministic_overlaps_and_grid_collision():
    events = (note(1, 0, 0.02, 60), note(2, 0.02, 0.03, 62, 0.8),
              note(3, 0, 0.019, 64, 0.4), note(4, 0.0625, 0.25, 60), note(5, 0.25, 0.5, 60))
    score = build_score(events, ScoreSettings())
    assert [(n.id, n.start_tick, n.duration_tick) for n in score.grid.notes] == [
        ("2", 0, 120), ("4", 120, 120), ("5", 240, 240),
    ]
    assert (score.grid.overlap_drops, score.grid.merged) == (1, 1)


def test_melody_keeps_connected_attacks_over_a_stronger_sustained_bass():
    notes = (note(1, 0, 1.2, 43, 0.95), note(2, 0, 0.35, 65),
             note(3, 0.3, 0.65, 67), note(4, 0.6, 0.95, 69), note(5, 0.9, 1.2, 67))
    score = build_score(notes, ScoreSettings())
    assert [n.midi for n in score.grid.notes] == [65, 67, 69, 67]
    assert [n.end_s for n in score.melody] == [0.3, 0.6, 0.9, 1.2]
    assert score.grid.overlap_drops == 1


def test_melody_preview_keeps_original_note_times_with_a_pickup(tmp_path):
    score = build_score((replace(note(1, 0.13, 0.42, 60), velocity=46),
                         replace(note(2, 0.49, 0.68, 64), velocity=109)),
                        ScoreSettings(bpm=100, first_beat_s=0.35))
    assert score.grid.shift_ticks == BAR
    path = tmp_path / "preview.mid"
    write_midi(score, 0, path)
    elapsed, times, pitches, velocities = 0, [], [], []
    for message in mido.MidiFile(path):
        elapsed += message.time
        if message.type in {"note_on", "note_off"}:
            times.append(elapsed)
            pitches.append(message.note)
        if message.type == "note_on":
            velocities.append(message.velocity)
    assert times == pytest.approx([0.13, 0.42, 0.49, 0.68], abs=0.001)
    assert pitches == [60, 60, 64, 64]
    assert velocities == [46, 109]


def test_notation_calibration_does_not_move_default_playback(tmp_path):
    notes = (note(1, .13, .47, 60), note(2, .51, .81, 60))
    timelines = []
    for index, settings in enumerate((ScoreSettings(), ScoreSettings(175, .2, 7))):
        path = tmp_path / f"variant-{index}.mid"
        write_midi(build_score(notes, settings), 0, path)
        time = 0
        timeline = []
        for event in mido.MidiFile(path):
            time += event.time
            if event.type in ("note_on", "note_off"):
                timeline.append(time)
        timelines.append(timeline)
    assert timelines[0] == pytest.approx(timelines[1], abs=.001)


def test_empty_score_and_unreliable_beat_use_safe_defaults():
    assert to_text(build_score((), ScoreSettings())) == "1=C  4/4  BPM=120\n0[4]\n"
    assert from_beats(80, (0, 0.75, 1.5)).bpm == 120
    estimate = from_beats(80, (0.1, 0.85, 1.6, 2.35))
    assert (estimate.reliable, estimate.bpm, estimate.first_beat_s) == (True, 80, 0.1)


def test_correct_double_time_halves_sparse_fast_bpm_and_preserves_dense_beats():
    from noteflow.rhythm import BeatEstimate, correct_double_time

    slow_doubled = BeatEstimate(161.5, 0.116, True)
    halved = correct_double_time(slow_doubled, onset_rate=1.0)
    assert (halved.reliable, halved.bpm, halved.first_beat_s) == (True, 80.8, 0.116)

    fast_dense = BeatEstimate(160.0, 0.1, True)
    assert correct_double_time(fast_dense, onset_rate=2.4) == fast_dense

    normal = BeatEstimate(129.2, 0.232, True)
    assert correct_double_time(normal, onset_rate=0.5) == normal


def test_midi_export_matches_score_and_can_replace_only_with_permission(tmp_path):
    score = build_score((note(1, 0, 0.5, 60), note(2, 0.5, 0.75, 60), note(3, 1.75, 2.25, 67)),
                        ScoreSettings(tonic_pc=2))
    midi_path, txt_path = tmp_path / "旋律.mid", tmp_path / "旋律.txt"
    export_score(score, 24, midi_path, midi=True, overwrite=False)
    export_score(score, 24, txt_path, midi=False, overwrite=False)
    assert txt_path.read_text(encoding="utf-8") == to_text(score)
    with pytest.raises(FileExistsError):
        export_score(score, 40, midi_path, midi=True, overwrite=False)
    midi = mido.MidiFile(midi_path)
    assert (midi.type, midi.ticks_per_beat) == (0, 480)
    track = midi.tracks[0]
    assert track[0].tempo == 500000
    assert (track[1].numerator, track[1].denominator) == (4, 4)
    assert (track[2].key, track[3].program) == ("D", 24)
    tick, events = 0, []
    for message in track:
        tick += message.time
        if message.type in {"note_on", "note_off"}:
            events.append((tick, message.type, message.note))
    assert events == [(0, "note_on", 60), (480, "note_off", 60), (480, "note_on", 60),
                      (720, "note_off", 60), (1680, "note_on", 67), (2160, "note_off", 67)]
    assert tick == 2160  # Performance export does not append quantized bar padding.
    export_score(score, 40, midi_path, midi=True, overwrite=True)
    assert mido.MidiFile(midi_path).tracks[0][3].program == 40
    assert set(tmp_path.iterdir()) == {midi_path, txt_path}


def test_polyphonic_score_keeps_performance_and_projects_readable_jianpu():
    lower = note(1, 0, 1, 60)
    upper = note(2, 0, .5, 64)
    next_note = note(3, .5, 1, 67)
    score = build_score((next_note, lower, upper), ScoreSettings(), polyphonic=True)
    assert score.playback_notes == score.performance == (upper, lower, next_note)
    assert score.melody == (upper, next_note)
    assert score.grid.overlap_drops == 0
    assert all(a.start_tick + a.duration_tick <= b.start_tick for a, b in zip(score.grid.notes, score.grid.notes[1:]))
    assert rekey(score, 2, 1).playback_notes is score.performance


def test_polyphonic_midi_preserves_programs_and_clips_retrigger(tmp_path):
    notes = tuple(replace(note(index, 0, 1, 60 + index), program=index) for index in range(10))
    notes += (replace(note(10, .5, 1.5, 60), program=0), note(11, 0, 1, 60))
    score = build_score(notes, ScoreSettings(), polyphonic=True)
    path = tmp_path / "polyphonic.mid"
    export_score(score, 42, path, midi=True, overwrite=False, preserve_programs=True)
    track = mido.MidiFile(path).tracks[0]
    channels = {msg.program: msg.channel for msg in track if msg.type == "program_change"}
    assert list(channels.values()) == [*range(9), 10, 11]
    assert set(channels) == {*range(10), 42}
    tick, piano, fallback = 0, [], []
    for message in track:
        tick += message.time
        if message.type in ("note_on", "note_off") and message.note == 60:
            (piano if message.channel == channels[0] else fallback).append((tick, message.type))
    assert piano == [(0, "note_on"), (480, "note_off"), (480, "note_on"), (1440, "note_off")]
    assert fallback == [(0, "note_on"), (960, "note_off")]


def test_polyphonic_preview_uses_gm_soundfont_with_multiple_programs(tmp_path, monkeypatch):
    import wave
    from threading import Event

    from noteflow import synthesis

    notes = (replace(note(1, 0, .5, 60), program=0), note(2, 0, .5, 67))
    score = build_score(notes, ScoreSettings(), polyphonic=True)
    soundfont = tmp_path / "gm.sf2"
    target = tmp_path / "preview.wav"

    def presets(path):
        assert path == soundfont
        return frozenset({0})

    def run_tool(command, stage, timeout, args, cancel):
        assert args[-2] == str(soundfont)
        track = mido.MidiFile(args[-1]).tracks[0]
        assert {msg.program for msg in track if msg.type == "program_change"} == {0, synthesis.GUZHENG_PROGRAM}
        with wave.open(str(target), "wb") as wav:
            wav.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00\x01\x00")

    monkeypatch.setattr(synthesis, "soundfont_programs", presets)
    monkeypatch.setattr(synthesis, "run_tool", run_tool)
    assert synthesis.render_preview(score, synthesis.GUZHENG_PROGRAM, soundfont, target, "fluidsynth",
                                    Event(), preserve_programs=True) == target
