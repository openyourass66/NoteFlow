import json
from pathlib import Path

import mido
import numpy as np
import pytest

from noteflow import engines
from noteflow.engine_worker import decode_some_segments, parse_midi_notes, split_audio_for_some
from noteflow.errors import NoteFlowError
from noteflow.options import AnalysisOptions


@pytest.mark.parametrize(("options", "python", "installed", "expected"), [
    ({"engine": "multi"}, "", (), "multi"),
    ({"engine": "basic", "mode": "polyphonic"}, "python", ("multi",), "basic"),
    ({"mode": "polyphonic"}, "", ("multi",), "basic"),
    ({"source": "piano", "mode": "polyphonic"}, "python", ("piano", "multi"), "piano"),
    ({"target": "vocal", "mode": "polyphonic"}, "python", ("vocal", "multi"), "multi"),
    ({"source": "vocals"}, "python", ("vocal",), "basic"),
    ({"engine": "vocal", "source": "vocals"}, "python", ("vocal",), "vocal"),
    ({"mode": "polyphonic"}, "python", ("piano", "multi"), "multi"),
    ({"mode": "polyphonic"}, "python", ("piano",), "piano"),
    ({"mode": "polyphonic"}, "python", (), "basic"),
    ({}, "python", ("piano", "vocal", "multi"), "basic"),
])
def test_resolve_engine(tmp_path, monkeypatch, options, python, installed, expected):
    monkeypatch.setattr(engines, "model_directories", lambda: (tmp_path,))
    for engine in installed:
        model = tmp_path / engines.MODEL_PATHS[engine]
        model.parent.mkdir(parents=True, exist_ok=True)
        model.touch()
    assert engines.resolve_engine(AnalysisOptions(**options), inference_python=python) == expected


def engine_note(**fields):
    return dict(dict(start_s=0, end_s=1, midi=60, velocity=80, strength=0.85, program=None), **fields)


def test_parse_engine_notes_sorts_clamps_and_preserves_programs():
    payload = {"engine": "multi", "notes": [
        engine_note(start_s=1, end_s=3, program=127),
        engine_note(start_s=-0.1, midi=72, program=0),
        engine_note(start_s=0, midi=67, strength=None),
        engine_note(start_s=3, end_s=4),
    ]}
    notes = engines.parse_engine_notes(payload, "multi", 2)
    assert [(n.id, n.start_s, n.end_s, n.midi, n.program) for n in notes] == [
        ("m0", 0, 1, 72, 0), ("m1", 0, 1, 67, None), ("m2", 1, 2, 60, 127),
    ]
    assert notes[1].strength is None


@pytest.mark.parametrize("fields", [
    {"start_s": float("nan")}, {"end_s": "0.5"}, {"midi": 128}, {"midi": 60.0},
    {"velocity": 0}, {"strength": float("inf")}, {"strength": -0.1}, {"program": True}, {"program": 128},
])
def test_parse_engine_notes_rejects_invalid_fields(fields):
    with pytest.raises(ValueError):
        engines.parse_engine_notes({"engine": "piano", "notes": [engine_note(**fields)]}, "piano", 2)


def test_split_audio_for_some_skips_silence():
    sr = 1000
    samples = np.zeros(2500, dtype=np.float32)
    samples[300:900] = 0.2
    samples[1200:2000] = 0.1
    assert split_audio_for_some(samples, sr) == [(300, 900), (1200, 2000)]
    assert split_audio_for_some(np.zeros_like(samples), sr) == []


def test_split_audio_for_some_cuts_long_passage_at_lowest_energy():
    sr = 1000
    samples = np.full(53000, 0.2, dtype=np.float32)
    samples[23100:23110] = 0.02
    segments = split_audio_for_some(samples, sr)
    assert segments[0] == (0, 23100)
    assert segments[-1][1] == len(samples)
    assert all(end - start <= 25 * sr for start, end in segments)
    assert all(left[1] == right[0] for left, right in zip(segments, segments[1:]))


def test_decode_some_segments_counts_rests_and_rejected_notes_in_timing():
    notes = decode_some_segments([
        (2.0, 0.5, [[69.3, 0, 66, 90, 72.7]], [[False, True, False, False, False]],
         np.array([[0.1, 0.2, 0.01, 0.1, 0.03]], dtype=np.float32)),
        (5.0, 0.0, [[60]], [[False]], [[0.5]]),
    ], 60, 80)
    assert [note["midi"] for note in notes] == [69, 73, 60]
    assert [note["start_s"] for note in notes] == pytest.approx([2, 2.41, 5])
    assert [note["end_s"] for note in notes] == pytest.approx([2.1, 2.44, 5.5])
    assert [note["velocity"] for note in notes] == [80, 80, 48]


def test_parse_midi_notes_uses_shared_tempo_and_track_local_programs():
    midi = mido.MidiFile(ticks_per_beat=480)
    tempo = midi.add_track()
    tempo.append(mido.MetaMessage("set_tempo", tempo=500000))
    tempo.append(mido.MetaMessage("set_tempo", tempo=1000000, time=480))
    piano = midi.add_track()
    piano.append(mido.Message("program_change", program=1))
    piano.append(mido.Message("note_on", note=60, velocity=72))
    piano.append(mido.Message("program_change", program=10, time=240))
    piano.append(mido.Message("note_on", note=60, velocity=0, time=480))
    piano.append(mido.Message("note_on", note=65, time=240))
    other = midi.add_track()
    other.append(mido.Message("program_change", program=40))
    other.append(mido.Message("note_on", note=67))
    other.append(mido.Message("note_on", note=70, channel=9))
    other.append(mido.Message("note_off", note=70, channel=9, time=240))
    other.append(mido.Message("note_off", note=67, time=240))
    other.append(mido.Message("note_on", note=10))
    other.append(mido.Message("note_on", note=68))
    other.append(mido.Message("note_off", note=68, time=1))
    notes = parse_midi_notes(midi, 2)
    assert [(n["start_s"], n["end_s"], n["midi"], n["program"]) for n in notes] == [
        (0, .5, 67, 40), (0, 1, 60, 1), (1.5, 2, 65, 10),
    ]
    assert notes[1]["velocity"] == 72


def test_parse_midi_notes_deduplicates_stacks_and_collapses_repetition_loops():
    midi = mido.MidiFile(ticks_per_beat=480)
    tempo = midi.add_track()
    tempo.append(mido.MetaMessage("set_tempo", tempo=500000))  # 1 beat = 0.5s, 96 ticks = 0.1s
    # Two tracks emitting identical stacked A4 notes + a 4-repeat 0.1s hallucination loop on A5.
    for _ in range(2):
        track = midi.add_track()
        track.append(mido.Message("program_change", program=48))
        track.append(mido.Message("note_on", note=69, velocity=90))
        track.append(mido.Message("note_off", note=69, time=480))
    loop = midi.add_track()
    loop.append(mido.Message("program_change", program=48))
    for _ in range(4):
        loop.append(mido.Message("note_on", note=81, velocity=100))
        loop.append(mido.Message("note_off", note=81, time=96))
    notes = parse_midi_notes(midi, 2)
    assert [(round(n["start_s"], 2), round(n["end_s"], 2), n["midi"]) for n in notes] == [
        (0.0, 0.4, 81), (0.0, 0.5, 69),
    ]


def test_transcribe_with_engine_requires_an_interpreter(tmp_path):
    with pytest.raises(NoteFlowError) as error:
        engines.transcribe_with_engine("piano", tmp_path / "original.wav", 1, "", AnalysisOptions())
    assert (error.value.code, error.value.stage) == ("TOOL_NOT_FOUND", "transcribe")


def test_transcribe_with_engine_preserves_stderr_summary(tmp_path, monkeypatch):
    detail = "audioread.exceptions.NoBackendError"

    def run(*args):
        raise NoteFlowError("DECODE_FAILED", "transcribe", "Worker failed", detail=detail)

    monkeypatch.setattr(engines, "run_tool", run)
    with pytest.raises(NoteFlowError) as error:
        engines.transcribe_with_engine("vocal", tmp_path / "engine.wav", 1, "inference-python", AnalysisOptions())
    assert (error.value.code, error.value.stage, error.value.detail) == ("INFERENCE_FAILED", "transcribe", detail)
    assert str(error.value) == f"歌声专用模型识别失败，请检查推理环境和模型权重。（{detail}）"


def test_transcribe_with_engine_runs_isolated_and_cleans_output(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "model_directories", lambda: (tmp_path,))
    source = tmp_path / "original.wav"
    output = None

    def run(python, stage, timeout, args, cancel):
        nonlocal output
        assert (python, stage, timeout) == ("inference-python", "transcribe", 1200)
        assert args[:4] == ("-I", str(Path(engines.__file__).with_name("engine_worker.py")), "vocal", str(source))
        assert args[5:] == ("--model-path", str(tmp_path / engines.SOME_MODEL_REL),
                            "--pitch-min", "36", "--pitch-max", "96", "--auto-download")
        output = Path(args[4])
        output.write_text(json.dumps({"engine": "vocal", "device": "cpu", "notes": [engine_note()]}), encoding="utf-8")

    monkeypatch.setattr(engines, "run_tool", run)
    assert engines.transcribe_with_engine("vocal", source, 1, "inference-python", AnalysisOptions())[0].midi == 60
    assert not output.exists()
