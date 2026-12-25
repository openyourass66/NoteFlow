import json
from zipfile import ZipFile

import pytest

from noteflow.errors import NoteFlowError
from noteflow.project import load_project


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("has_stems", [False, True])
def test_project_preserves_performance_timing_and_reads_legacy_intent(tmp_path, version, has_stems):
    import io
    import wave
    data = {
        "version": version, "name": "test", "stems": has_stems, "instrument": "钢琴", "vocal_score": True,
        "notes": [{"id": "a", "start_s": .13, "end_s": .47, "midi": 69, "strength": .32, "velocity": 80}],
        "beat": {"bpm": 100, "first_beat_s": .05, "reliable": True},
        "settings": {"bpm": 100, "first_beat_s": .05, "tonic_pc": 2}, "edited_notes": None,
        "analysis_options": {"target": "vocal", "pitch_min": 48, "pitch_max": 84,
                             "source": "separated" if has_stems else "original"},
        "uncertain": [{"start_s": .13, "end_s": .47, "reason": "需要试听"}],
    }
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00" * 44100 * 4)
    path = tmp_path / "project.noteflow"
    with ZipFile(path, "w") as archive:
        archive.writestr("project.json", json.dumps(data))
        archive.writestr("audio/original.wav", audio.getvalue())
        if has_stems:
            archive.writestr("audio/vocals.wav", audio.getvalue())
            archive.writestr("audio/accompaniment.wav", audio.getvalue())
    output = tmp_path / "opened"
    output.mkdir()
    project = load_project(path, output)
    assert project.analysis.options.target == "vocal"
    assert (project.analysis.options.mode, project.analysis.options.engine) == ("melody", "auto")
    assert project.analysis.notes[0].program is None
    assert not project.score.polyphonic
    assert project.selected_track == ("vocals" if has_stems else "original")
    if has_stems:
        assert set(project.stems.tracks()) == {"vocals", "accompaniment"}
    assert [(n.start_s, n.end_s, n.midi) for n in project.score.melody] == [(.13, .47, 69)]
    if version == 2:
        assert project.analysis.options.pitch_min == 48
        assert project.analysis.uncertain[0].reason == "需要试听"


def test_project_rejects_unexpected_paths_without_extracting(tmp_path):
    path = tmp_path / "malicious.noteflow"
    destination = tmp_path / "opened"
    destination.mkdir()
    with ZipFile(path, "w") as archive:
        archive.writestr("project.json", json.dumps({"version": 1, "name": "test", "stems": False}))
        archive.writestr("audio/original.wav", b"invalid")
        archive.writestr("../escaped.txt", b"unexpected")
    with pytest.raises(NoteFlowError, match="项目无法打开"):
        load_project(path, destination)
    assert not (tmp_path / "escaped.txt").exists()
    assert list(destination.iterdir()) == []


def test_failed_save_preserves_existing_project(tmp_path, monkeypatch):
    from noteflow import project
    from noteflow.media import MediaInfo

    path = tmp_path / "existing.noteflow"
    path.write_bytes(b"previous saved project")
    snapshot = project.Project("source.wav", MediaInfo(tmp_path / "source.wav", 0, "pcm_s16le", "wav"),
                               None, None, None)

    def fail(*args, **kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr(project, "decode_original", fail)
    with pytest.raises(NoteFlowError) as error:
        project.save_project(snapshot, path, "ffmpeg")
    assert error.value.code == "SAVE_FAILED"
    assert path.read_bytes() == b"previous saved project"
    assert list(tmp_path.iterdir()) == [path]


def test_polyphonic_project_round_trip(tmp_path, monkeypatch):
    import wave

    from noteflow import project
    from noteflow.analysis import AnalysisResult
    from noteflow.media import MediaInfo
    from noteflow.notes import NoteEvent
    from noteflow.options import AnalysisOptions
    from noteflow.score import ScoreSettings, build_score

    def decode(media, target, ffmpeg, cancel):
        with wave.open(str(target), "wb") as wav:
            wav.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(44100 * 4))
        return target

    monkeypatch.setattr(project, "decode_original", decode)
    info = MediaInfo(tmp_path / "source.wav", 0, "pcm_s16le", "wav")
    notes = (NoteEvent("a", 0, .5, 60, .85, 80, 0), NoteEvent("b", 0, .6, 67, .85, 90, 40))
    options = AnalysisOptions(mode="polyphonic", engine="multi")
    result = AnalysisResult(info, 1, notes, options=options)
    score = build_score(notes, ScoreSettings(), polyphonic=True)
    path = tmp_path / "polyphonic.noteflow"
    project.save_project(project.Project("chord", info, result, score, None, edited_notes=notes), path, "ffmpeg")
    output = tmp_path / "opened"
    output.mkdir()
    restored = load_project(path, output)
    assert restored.analysis.options == options
    assert restored.analysis.notes == restored.edited_notes == notes
    assert restored.score.polyphonic
    assert restored.score.playback_notes == (notes[1], notes[0])
