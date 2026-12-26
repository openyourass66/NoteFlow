import json
import shutil
import subprocess
import wave
from types import SimpleNamespace
from threading import Event

import pytest

from noteflow import analysis, engines, media, transcription
from noteflow.__main__ import main
from noteflow.errors import NoteFlowError
from noteflow.options import AnalysisOptions
from noteflow.score import ScoreSettings, build_score
from poc.fixtures import melody, write_wave


@pytest.mark.parametrize("source", ["other", "accompaniment"])
def test_auto_routes_piano_from_other_tracks_and_expands_pitch_range(tmp_path, monkeypatch, source):
    info = media.MediaInfo(tmp_path / "mix.wav", 0, "pcm_s16le", "wav")
    piano_model = tmp_path / "piano.pth"
    monkeypatch.setattr(analysis, "find_model", lambda engine: piano_model if engine == "piano" else None)
    monkeypatch.setattr(analysis, "looks_like_solo_piano", lambda path: True)
    monkeypatch.setattr(analysis, "normalize", lambda *args, **kwargs: SimpleNamespace(
        path=tmp_path / "normalized.wav", duration_s=1))
    monkeypatch.setattr(analysis, "decode_mono", lambda *args, **kwargs: tmp_path / "engine.wav")
    captured = {}

    def transcribe(engine, path, duration_s, inference_python, options, **kwargs):
        captured.update(engine=engine, options=options)
        return ()

    monkeypatch.setattr(analysis, "transcribe_with_engine", transcribe)
    result = analysis.analyze_media(info, options=AnalysisOptions(source=source), inference_python="python")

    assert result.engine == captured["engine"] == "piano"
    assert (captured["options"].pitch_min, captured["options"].pitch_max) == (21, 108)


@pytest.mark.parametrize(("case", "expected"), [
    ("vocal", "vocals"), ("instrument", "piano"), ("empty", "original"),
])
def test_select_best_track(tmp_path, case, expected):
    from noteflow.separation import Stems, select_best_track

    vocals, piano, bass, drums = (tmp_path / f"{name}.wav" for name in ("vocals", "piano", "bass", "drums"))
    write_wave(drums, 2, [(0, 2, 69)])
    write_wave(vocals, 2, [(0, 2, 69)] if case == "vocal" else ())
    if case != "empty":
        write_wave(piano, 2, [(0, 1, 69)])
        write_wave(bass, 2, [(0, .35, 45)])
    stems = Stems(vocals, drums, bass=bass, drums=drums, piano=piano)
    assert select_best_track(stems) == expected


def test_select_best_track_prefers_original_for_pure_instrumental_other_stem(tmp_path):
    from noteflow.separation import Stems, select_best_track

    vocals, bass, drums, other = (tmp_path / f"{name}.wav" for name in ("vocals", "bass", "drums", "other"))
    for silent in (vocals, bass, drums):
        write_wave(silent, 2, ())
    write_wave(other, 2, [(0, 2, 69)])
    stems = Stems(vocals, other, bass=bass, drums=drums, other=other)
    assert select_best_track(stems) == "original"


@pytest.mark.parametrize(("source", "expected"), [("auto", "piano"), ("original", "original")])
def test_pipeline_uses_auto_stem_and_respects_explicit_original(tmp_path, monkeypatch, source, expected):
    from noteflow import pipeline
    from noteflow.options import AnalysisOptions
    from noteflow.separation import Stems

    piano = tmp_path / "piano.wav"
    write_wave(piano, 1, [(0, .9, 69)])
    stems = Stems(tmp_path / "vocals.wav", tmp_path / "accompaniment.wav", piano=piano)
    info = media.MediaInfo(tmp_path / "mix.wav", 0, "pcm_s16le", "wav")

    def analyze(source_media, **kwargs):
        assert source_media == info
        assert kwargs["vocals"] == (piano if expected == "piano" else None)
        return analysis.AnalysisResult(source_media, 1, (), options=kwargs["options"])

    monkeypatch.setattr(pipeline, "analyze_media", analyze)
    result = pipeline.run_pipeline(info, AnalysisOptions(source=source), stems=stems)
    assert result.analysis.options.track == expected


@pytest.fixture(scope="module")
def tools():
    tools = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe")}
    if not all(tools.values()):
        pytest.skip("FFmpeg and ffprobe must be on PATH")
    return tools


@pytest.fixture(scope="module")
def samples(tmp_path_factory, tools):
    root = tmp_path_factory.mktemp("中文 旋律")
    notes = melody()
    wav = root / "自制样本.wav"
    mp3 = wav.with_suffix(".mp3")
    mp4 = wav.with_suffix(".mp4")
    m4a = wav.with_suffix(".m4a")
    mislabeled = root / "实际为 AAC 的文件.mp3"
    video_only = root / "video-only.mp4"
    corrupt = root / "corrupt.wav"
    long_audio = root / "long.wav"
    boundary = root / "boundary.wav"
    silence = root / "silence.wav"

    def ffmpeg(*args):
        subprocess.run([tools["ffmpeg"], "-nostdin", "-v", "error", *args], check=True, timeout=30)

    write_wave(wav, 10, notes)
    write_wave(silence, 1)
    write_wave(long_audio, 121.25)
    write_wave(boundary, 120)
    corrupt.write_bytes(b"not a WAV file")
    ffmpeg("-i", str(wav), "-c:a", "libmp3lame", str(mp3))
    ffmpeg("-i", str(wav), "-c:a", "aac", str(m4a))
    shutil.copyfile(m4a, mislabeled)
    ffmpeg("-f", "lavfi", "-i", "color=s=160x90:r=10", "-i", str(wav), "-i", str(silence),
           "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "mpeg4", "-c:a", "aac",
           "-t", "10", str(mp4))
    ffmpeg("-f", "lavfi", "-i", "color=s=160x90:r=10", "-t", "1", "-c:v", "mpeg4", str(video_only))
    return {"wav": wav, "mp3": mp3, "mp4": mp4, "m4a": m4a, "aac_named_mp3": mislabeled,
            "no_audio": video_only, "corrupt": corrupt, "long": long_audio, "boundary": boundary, "silence": silence}


@pytest.mark.parametrize(("kind", "index", "codec"), [
    ("wav", 0, "pcm_s16le"), ("mp3", 0, "mp3"), ("mp4", 1, "aac"),
    ("m4a", 0, "aac"), ("aac_named_mp3", 0, "aac"),
])
def test_formats_transcribe_the_same_melody(samples, tools, kind, index, codec):
    result = analysis.analyze(samples[kind], **tools)
    assert result.media.stream_index == index
    assert result.media.codec == codec
    assert result.duration_s == pytest.approx(10, abs=0.05)
    assert [note.midi for note in result.notes] == [pitch for _, _, pitch in melody()]
    for note, (expected_start, _, _) in zip(result.notes, melody()):
        assert note.start_s == pytest.approx(expected_start, abs=0.05)


@pytest.mark.parametrize("kind", ["wav", "mp3", "mp4", "m4a", "aac_named_mp3"])
def test_original_playback_decodes_first_track(samples, tools, kind, tmp_path):
    source = samples[kind]
    info = media.probe(source, tools["ffprobe"])
    target = tmp_path / "original.wav"
    assert media.decode_original(info, target, tools["ffmpeg"], Event()) == target
    with wave.open(str(target), "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (2, 2, 48000)
        assert wav.getnframes() / wav.getframerate() == pytest.approx(10, abs=0.05)
        assert any(wav.readframes(48000))  # The second MP4 track is silent.


def test_transcribed_melody_survives_louder_sustained_accompaniment(tmp_path, tools):
    lead, bass, mixed = (tmp_path / name for name in ("lead.wav", "bass.wav", "mixed.wav"))
    expected = melody()
    write_wave(lead, 9, expected)
    write_wave(bass, 9, [(0, 9, 43)])
    subprocess.run([tools["ffmpeg"], "-nostdin", "-v", "error", "-i", str(lead), "-i", str(bass),
                    "-filter_complex", "amix=inputs=2:weights='0.85 1.15':normalize=0", str(mixed)],
                   check=True, timeout=30)
    analysis_result = analysis.analyze(mixed, **tools)
    assert any(n.midi == 43 for n in analysis_result.notes)
    score = build_score(analysis_result.notes, ScoreSettings(bpm=80))
    assert [n.midi for n in score.grid.notes] == [pitch for _, _, pitch in expected]
    assert [n.start_s for n in score.melody] == pytest.approx([start for start, _, _ in expected], abs=0.05)


@pytest.mark.parametrize("accompaniment", [False, True], ids=["fast-notes", "backing-during-rests"])
def test_melody_analysis_recovers_lead_from_basic_pitch_frames(tmp_path, tools, accompaniment):
    expected = melody()
    if not accompaniment:
        expected = [(i * 0.25, i * 0.25 + 0.09, pitch) for i, (_, _, pitch) in enumerate(expected)]
    wav = tmp_path / "melody.wav"
    write_wave(wav, 10, expected, accompaniment=accompaniment)
    info = media.probe(wav, tools["ffprobe"])

    result = analysis.analyze_media(info, ffmpeg=tools["ffmpeg"], melody_only=True, verify_pitch=True)

    assert [note.midi for note in result.notes] == [pitch for _, _, pitch in expected]
    assert [note.start_s for note in result.notes] == pytest.approx([start for start, _, _ in expected], abs=0.05)
    assert all(left.end_s <= right.start_s for left, right in zip(result.notes, result.notes[1:]))
    assert (result.candidate_overlap > analysis.HEAVY_OVERLAP) == accompaniment


@pytest.mark.parametrize(("kind", "code", "stage"), [
    ("no_audio", "NO_AUDIO", "probe"), ("corrupt", "DECODE_FAILED", "probe"),
    ("long", "INPUT_LIMIT", "probe"), ("silence", "NO_NOTES", "transcribe"),
])
def test_invalid_media_returns_specific_errors(samples, tools, monkeypatch, kind, code, stage):
    if kind == "long":
        monkeypatch.setattr(media, "MAX_SECONDS", 120)
    def load_model():
        pytest.fail("Invalid or silent media must be rejected before loading the model")

    monkeypatch.setattr(transcription, "_load_model", load_model)
    with pytest.raises(NoteFlowError) as error:
        analysis.analyze(samples[kind], **tools)
    assert (error.value.code, error.value.stage) == (code, stage)


def test_input_size_is_checked_before_probing(samples, monkeypatch):
    monkeypatch.setattr(media, "MAX_BYTES", 1)
    with pytest.raises(NoteFlowError) as error:
        media.probe(samples["wav"], ffprobe="missing-ffprobe")
    assert error.value.code == "INPUT_LIMIT"


def test_exact_length_limit(samples, tools, tmp_path, monkeypatch):
    assert media.MAX_SECONDS == 600
    monkeypatch.setattr(media, "MAX_SECONDS", 120)
    info = media.probe(samples["boundary"], tools["ffprobe"])
    asset = media.normalize(info, tmp_path, tools["ffmpeg"])
    assert asset.duration_s == 120


def test_decode_checks_length_when_probe_duration_was_unknown(samples, tools, tmp_path, monkeypatch):
    monkeypatch.setattr(media, "MAX_SECONDS", 120)
    info = media.MediaInfo(samples["long"], 0, "pcm_s16le", "wav")
    with pytest.raises(NoteFlowError) as error:
        media.normalize(info, tmp_path, tools["ffmpeg"])
    assert (error.value.code, error.value.stage) == ("INPUT_LIMIT", "decode")


def test_analysis_cleans_temporary_audio_on_cancellation(samples, tools, monkeypatch):
    seen = []

    def cancel(asset):
        assert asset.path.is_file()
        seen.append(asset.path.parent)
        raise KeyboardInterrupt

    monkeypatch.setattr(analysis, "transcribe", cancel)
    with pytest.raises(KeyboardInterrupt):
        analysis.analyze(samples["wav"], **tools)
    assert seen and not seen[0].exists()


def test_cli_stdout_is_json(samples, tools, capsys):
    exit_code = main([str(samples["wav"]), "--ffmpeg", tools["ffmpeg"], "--ffprobe", tools["ffprobe"]])
    assert exit_code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["media"]["name"] == samples["wav"].name
    assert len(result["notes"]) == len(melody())


@pytest.mark.parametrize("engine", ["piano", "multi"])
@pytest.mark.parametrize("mode", ["melody", "polyphonic"])
def test_pipeline_explicit_specialized_engine_uses_original(tmp_path, monkeypatch, engine, mode):
    from noteflow import pipeline
    from noteflow.notes import NoteEvent
    from types import SimpleNamespace

    info = media.MediaInfo(tmp_path / "mix.wav", 0, "pcm_s16le", "wav")
    options = AnalysisOptions(engine=engine, mode=mode)
    notes = (NoteEvent("a", 0, 1, 60, .85, 80, 0), NoteEvent("b", 0, .5, 67, .85, 90, 40))
    decoded = tmp_path / "decoded.wav"

    def unexpected(*args, **kwargs):
        pytest.fail("Specialized inference must bypass separation and single-note pitch verification")

    def normalize(source, *args, **kwargs):
        assert source == info
        assert not kwargs["auto_center"]
        assert not kwargs["center_focus"]
        return SimpleNamespace(duration_s=1)

    def decode(source, target, ffmpeg, cancel, *, sample_rate):
        assert source == info
        assert target.name == "engine.wav"
        assert sample_rate == engines.ENGINE_SAMPLE_RATES[engine]
        return decoded

    def transcribe(resolved, path, duration, python, actual_options, **kwargs):
        assert (resolved, path, duration, python, actual_options) == (engine, decoded, 1, "inference", options)
        return notes

    monkeypatch.setattr(pipeline, "separate", unexpected)
    monkeypatch.setattr(analysis, "normalize", normalize)
    monkeypatch.setattr(analysis, "decode_mono", decode)
    monkeypatch.setattr(analysis, "estimate", lambda audio: analysis.BeatEstimate())
    monkeypatch.setattr(analysis, "transcribe_with_engine", transcribe)
    monkeypatch.setattr(analysis, "refine_octaves", unexpected)
    result = pipeline.run_pipeline(info, options, demucs_python="demucs", pitch_python="pitch",
                                   inference_python="inference", destination=tmp_path / "stems").analysis
    assert result.notes == (notes if mode == "polyphonic" else notes[1:])


@pytest.mark.parametrize(("engine", "stream_index", "center_focus", "sample_rate"), [
    ("multi", 1, False, 16000),
    ("piano", 1, False, 16000),
    ("vocal", 1, False, 44100),
    ("multi", 2, False, 16000),
    ("vocal", 1, True, media.SAMPLE_RATE),
])
def test_specialized_engine_receives_selected_mp4_stream_as_pcm(
    samples, tools, tmp_path, monkeypatch, engine, stream_index, center_focus, sample_rate,
):
    monkeypatch.setenv("PATH", "")
    assert shutil.which("ffmpeg") is None
    info = next(track for track in media.probe_tracks(samples["mp4"], tools["ffprobe"])
                if track.stream_index == stream_index)
    paths = []

    def transcribe(resolved, path, duration, python, options, **kwargs):
        paths.append(path)
        assert resolved == engine
        assert path.name == ("analysis.wav" if center_focus else "engine.wav")
        assert path.parent.parent == tmp_path
        with wave.open(str(path), "rb") as wav:
            assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, sample_rate)
            frames = wav.getnframes()
            assert frames / sample_rate == pytest.approx(duration, abs=0.01)
            assert any(wav.readframes(frames)) == (stream_index == 1)
        return ()

    if center_focus:
        def unexpected_decode(*args, **kwargs):
            pytest.fail("Center focus must reuse the normalized audio")

        monkeypatch.setattr(analysis, "decode_mono", unexpected_decode)
    monkeypatch.setattr(analysis, "transcribe_with_engine", transcribe)
    analysis.analyze_media(info, ffmpeg=tools["ffmpeg"], workdir=tmp_path, inference_python="inference",
                           options=AnalysisOptions(engine=engine, center_focus=center_focus))
    assert len(paths) == 1
    assert not paths[0].parent.exists()


def test_basic_polyphony_filters_range_without_monophonic_refinement(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from noteflow.notes import NoteEvent

    info = media.MediaInfo(tmp_path / "mix.wav", 0, "pcm_s16le", "wav")
    notes = (NoteEvent("a", 0, 1, 60, .85, 80), NoteEvent("b", 0, .5, 67, .85, 90))

    def normalize(*args, **kwargs):
        assert not kwargs["auto_center"]
        assert kwargs["center_focus"]
        return SimpleNamespace(duration_s=1)

    def unexpected(*args, **kwargs):
        pytest.fail("Polyphonic inference must skip monophonic transcription and pitch verification")

    monkeypatch.setattr(analysis, "normalize", normalize)
    monkeypatch.setattr(analysis, "transcribe", lambda audio: (*notes, NoteEvent("c", 0, .5, 36, .85, 90)))
    monkeypatch.setattr(analysis, "transcribe_melody", unexpected)
    monkeypatch.setattr(analysis, "refine_octaves", unexpected)
    options = AnalysisOptions(mode="polyphonic", engine="basic", pitch_min=60, pitch_max=67, center_focus=True)
    assert analysis.analyze_media(info, options=options, melody_only=True, verify_pitch=True).notes == notes
    with pytest.raises(NoteFlowError) as error:
        analysis.analyze_media(info, options=AnalysisOptions(mode="polyphonic", engine="basic",
                                                            pitch_min=70, pitch_max=80, center_focus=True))
    assert error.value.code == "NO_NOTES"
