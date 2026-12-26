import builtins
import os
import wave
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from noteflow import analysis, media, separation, separator_worker
from noteflow.errors import NoteFlowError
from noteflow.options import AnalysisOptions
from noteflow.process import Cancelled


def _write_pcm(path, frames=1000, value=1):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, 2, 44100, frames, "NONE", "not compressed"))
        wav.writeframes(bytes((value, 0)) * 2 * frames)
    return path


def test_dereverb_option():
    assert AnalysisOptions().dereverb is False
    assert AnalysisOptions(dereverb=True).dereverb is True
    for value in (0, 1, "true", None):
        with pytest.raises(ValueError):
            AnalysisOptions(dereverb=value)


def test_dereverb_requires_python(tmp_path):
    with pytest.raises(NoteFlowError) as raised:
        separation.dereverb_audio(tmp_path / "input.wav", tmp_path / "dry.wav", python="")
    assert (raised.value.code, raised.value.stage) == ("TOOL_NOT_FOUND", "dereverb")


@pytest.mark.parametrize("valid", [True, False])
def test_dereverb_worker_call_and_output(tmp_path, monkeypatch, valid):
    monkeypatch.setenv("NOTEFLOW_MODELS_DIR", str(tmp_path / "models"))
    model_dir = separation.default_separator_model_dir()
    assert model_dir == tmp_path / "models" / "separator"
    model_dir.mkdir(parents=True)
    model = model_dir / "custom.pth"
    model.touch()
    assert separation.find_separator_model(model.name) == model
    source = _write_pcm(tmp_path / "source.wav")
    destination = tmp_path / "dry.wav"
    cancel = Event()
    outputs = []

    def run(command, stage, timeout, args, event):
        output = Path(args[4])
        assert (command, stage, timeout, event) == ("infer-python", "dereverb", 600, cancel)
        assert args == ("-I", str(Path(separator_worker.__file__)), "dereverb", str(source), str(output),
                        "--model-dir", str(model_dir), "--ffmpeg", "ffmpeg-custom", "--model", model.name)
        dry = _write_pcm(output / "dry.wav")
        if not valid:
            dry.write_bytes(dry.read_bytes()[:-4])
        outputs.append(dry)
        return b""

    monkeypatch.setattr(separation, "run_tool", run)
    kwargs = dict(python="infer-python", ffmpeg="ffmpeg-custom", cancel=cancel, model=model.name)
    if valid:
        assert separation.dereverb_audio(source, destination, **kwargs) == destination
        assert destination.read_bytes() == source.read_bytes()
    else:
        with pytest.raises(NoteFlowError) as raised:
            separation.dereverb_audio(source, destination, **kwargs)
        assert raised.value.stage == "dereverb"
        assert not destination.exists()
    assert len(outputs) == 1 and not outputs[0].exists()


def test_analysis_dereverb_requires_inference_python(tmp_path):
    info = media.MediaInfo(tmp_path / "video.mp4", 2, "aac", "mp4")
    with pytest.raises(NoteFlowError) as raised:
        analysis.analyze_media(info, options=AnalysisOptions(dereverb=True))
    assert (raised.value.code, raised.value.stage) == ("TOOL_NOT_FOUND", "dereverb")


def test_analysis_dereverbs_before_normalizing_and_decoding_mono(tmp_path, monkeypatch):
    info = media.MediaInfo(tmp_path / "video.mp4", 2, "aac", "mp4")
    vocals = tmp_path / "vocals.wav"
    cancel = Event()
    calls = []

    def decode_original(source, target, ffmpeg, event):
        calls.append("decode")
        assert source == media.MediaInfo(vocals, 0, "pcm_s16le", "wav")
        assert (ffmpeg, event) == ("ffmpeg-custom", cancel)
        return _write_pcm(target)

    def dereverb(source, target, **kwargs):
        calls.append("dereverb")
        assert source.is_file() and target.name == "dry.wav"
        assert kwargs == dict(python="infer-python", ffmpeg="ffmpeg-custom", cancel=cancel)
        return _write_pcm(target)

    def normalize(source, directory, *args, **kwargs):
        calls.append("normalize")
        assert source == media.MediaInfo(directory / "dry.wav", 0, "pcm_s16le", "wav")
        return media.AudioAsset(source.path, 1, True)

    def decode_mono(source, target, *args, **kwargs):
        calls.append("mono")
        assert source.path == target.with_name("dry.wav")
        return target

    monkeypatch.setattr(analysis, "decode_original", decode_original)
    monkeypatch.setattr(analysis, "dereverb_audio", dereverb)
    monkeypatch.setattr(analysis, "normalize", normalize)
    monkeypatch.setattr(analysis, "decode_mono", decode_mono)
    monkeypatch.setattr(analysis, "transcribe_with_engine", lambda *args, **kwargs: ())
    monkeypatch.setattr(analysis, "monophonic", lambda notes, **kwargs: notes)

    result = analysis.analyze_media(info, options=AnalysisOptions(engine="piano", dereverb=True),
                                    inference_python="infer-python", ffmpeg="ffmpeg-custom",
                                    cancel=cancel, workdir=tmp_path, vocals=vocals, progress=calls.append)
    assert calls.index("正在消除回声与混响…") < calls.index("decode")
    assert [call for call in calls if call in ("decode", "dereverb", "normalize", "mono")] == [
        "decode", "dereverb", "normalize", "mono",
    ]
    assert result.media == info


@pytest.mark.parametrize(("case", "worker_frames", "enhanced"), [
    ("missing", None, False), ("disabled", None, False), ("failure", None, False),
    ("cancelled", None, False), ("short", 998, True), ("long", 1002, True), ("misaligned", 1500, False),
])
def test_separation_roformer_upgrade(tmp_path, monkeypatch, case, worker_frames, enhanced):
    models = tmp_path / "models"
    monkeypatch.setenv("NOTEFLOW_MODELS_DIR", str(models))
    model = models / "separator" / separation.ROFORMER_VOCAL_MODEL
    if case != "missing":
        model.parent.mkdir(parents=True)
        model.touch()
    else:
        monkeypatch.setattr("noteflow.engines.model_directories", lambda: (models,))
    info = media.MediaInfo(tmp_path / "source.wav", 0, "pcm_s16le", "wav")
    cancel = Event()
    calls = []

    def decode_original(source, target, ffmpeg, event, *, sample_rate):
        assert (source, ffmpeg, event, sample_rate) == (info, "ffmpeg-custom", cancel, 44100)
        return _write_pcm(target)

    def run(command, stage, timeout, args, event):
        assert (command, stage, event) == ("demucs-python", "separate", cancel)
        if args[:3] == ("-I", "-m", "demucs.separate"):
            calls.append("demucs")
            output = Path(args[-2]) / separation.MODEL
            output.mkdir()
            _write_pcm(output / "vocals.wav")
            _write_pcm(output / "no_vocals.wav", value=2)
        else:
            calls.append("roformer")
            assert args[2] == "vocals" and Path(args[3]).name == "mix.wav"
            assert args[5:] == ("--model-dir", str(model.parent), "--ffmpeg", "ffmpeg-custom",
                                "--model", model.name)
            if case == "failure":
                raise NoteFlowError("SEPARATION_FAILED", stage, "audio-separator missing")
            if case == "cancelled":
                raise Cancelled
            _write_pcm(Path(args[4]) / "vocals.wav", worker_frames, value=3)
        return b""

    monkeypatch.setattr(separation, "decode_original", decode_original)
    monkeypatch.setattr(separation, "run_tool", run)
    destination = tmp_path / "stems"
    kwargs = dict(python="demucs-python", ffmpeg="ffmpeg-custom", cancel=cancel, device="cpu",
                  enhance_vocals=case != "disabled")
    if case == "cancelled":
        with pytest.raises(Cancelled):
            separation.separate(info, destination, **kwargs)
        assert not destination.exists()
    else:
        stems = separation.separate(info, destination, **kwargs)
        with wave.open(str(stems.vocals), "rb") as wav:
            assert (wav.getnframes(), wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (1000, 44100, 2, 2)
            pcm = wav.readframes(1000)
            assert pcm[:4] == (b"\x03\x00" if enhanced else b"\x01\x00") * 2
            if case == "short":
                assert pcm[-8:] == bytes(8)
        with wave.open(str(stems.accompaniment), "rb") as wav:
            assert wav.readframes(1) == b"\x02\x00" * 2
    assert calls == (["demucs"] if case in ("missing", "disabled") else ["demucs", "roformer"])


@pytest.mark.parametrize("instrumental", ["Instrumental", "other"])
def test_match_vocal_outputs(instrumental):
    vocals = Path("mix_(Vocals)_model.wav")
    accompaniment = Path(f"mix_({instrumental})_model.wav")
    assert separator_worker._match_outputs("vocals", [accompaniment, vocals]) == {
        "vocals.wav": vocals, "accompaniment.wav": accompaniment,
    }


@pytest.mark.parametrize("label", ["(No Reverb)", "(Dry)", "(No Echo)"])
def test_match_dereverb_outputs(label):
    dry = Path(f"mix_{label}_model.wav")
    outputs = [Path("mix_(Reverb)_model.wav"), Path("mix_(Echo)_model.wav"), dry]
    assert separator_worker._match_outputs("dereverb", outputs) == {"dry.wav": dry}
    with pytest.raises(ValueError):
        separator_worker._match_outputs("dereverb", outputs[:2])


def test_worker_prepends_ffmpeg_before_import(tmp_path, monkeypatch):
    ffmpeg = tmp_path / "tools" / "ffmpeg.exe"
    ffmpeg.parent.mkdir()
    ffmpeg.touch()
    source = _write_pcm(tmp_path / "input.wav")
    output = tmp_path / "stems"

    class Separator:
        def __init__(self, **kwargs):
            assert kwargs == dict(model_file_dir=str(tmp_path), output_dir=str(output), output_format="WAV")

        def load_model(self, *, model_filename):
            assert model_filename == separation.ROFORMER_VOCAL_MODEL

        def separate(self, path):
            assert path == str(source)
            return [_write_pcm(output / "mix_(Vocals).wav").name,
                    str(_write_pcm(output / "mix_(other).wav"))]

    original_import = builtins.__import__

    def import_module(name, *args, **kwargs):
        if name == "audio_separator.separator":
            assert os.environ["PATH"].split(os.pathsep)[0] == str(ffmpeg.parent)
            return SimpleNamespace(Separator=Separator)
        return original_import(name, *args, **kwargs)

    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setattr(builtins, "__import__", import_module)
    assert separator_worker.main(["vocals", str(source), str(output), "--model-dir", str(tmp_path),
                                  "--ffmpeg", str(ffmpeg)]) == 0
    assert {path.name for path in output.iterdir()} == {"vocals.wav", "accompaniment.wav"}
