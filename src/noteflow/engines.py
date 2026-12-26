"""Select local models and run specialized inference outside the host process."""

import json
import math
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .errors import NoteFlowError
from .notes import NoteEvent
from .options import AnalysisOptions
from .process import check_cancelled, run_tool

PIANO_MODEL_REL = "piano/note_F1=0.9677_pedal_F1=0.9186.pth"
SOME_MODEL_REL = "some/some_0918_3spk_fixmel.onnx"
YOURMT3_MODEL_REL = "mt3/yourmt3/mc13_256_g4_all_v7_mt3f_sqr_rms_moe_wf4_n8k2_silu_rope_rp_b36_nops/last.ckpt"
ENGINE_LABELS = {"auto": "自动", "piano": "钢琴专用", "vocal": "歌声专用", "multi": "多乐器", "basic": "轻量通用"}
ENGINE_SAMPLE_RATES = {"piano": 16000, "vocal": 44100, "multi": 16000}
MODEL_PATHS = {"piano": PIANO_MODEL_REL, "vocal": SOME_MODEL_REL, "multi": YOURMT3_MODEL_REL}


def _frozen_repositories() -> tuple[Path, ...]:
    executable = Path(sys.executable).resolve()
    return tuple(parent for parent in executable.parents if (parent / "packaging" / "noteflow.spec").is_file())


def model_directories() -> tuple[Path, ...]:
    configured = os.environ.get("NOTEFLOW_MODELS_DIR")
    directories = [Path(configured).expanduser().resolve()] if configured else []
    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).resolve().parent
        directories.append(executable_dir / "tools" / "models")
        directories.extend(parent / ".tools" / "models" for parent in _frozen_repositories())
    else:
        directories.append(Path(__file__).resolve().parents[2] / ".tools" / "models")
    return tuple(dict.fromkeys(directories))


def find_model(engine: str) -> Path | None:
    relative = MODEL_PATHS.get(engine)
    if relative is None:
        return None
    return next((path for directory in model_directories() if (path := directory / relative).is_file()), None)


def default_model_path(engine: str) -> Path:
    return model_directories()[0] / MODEL_PATHS[engine]


def looks_like_solo_piano(audio_path: Path) -> bool:
    """Conservatively detect solo acoustic piano to auto-route to the piano model."""
    import librosa
    import numpy as np

    try:
        y, sr = librosa.load(str(audio_path), sr=22050, mono=True, duration=30.0)
        if len(y) < sr:
            return False
        power = float(np.mean(y ** 2))
        if power < 1e-7:
            return False
        y_harm, _ = librosa.effects.hpss(y)
        harm_ratio = float(np.mean(y_harm ** 2)) / power
        if harm_ratio < 0.88:
            return False
        flatness = float(np.median(librosa.feature.spectral_flatness(y=y)))
        if flatness > 0.00015:
            return False
        centroid = float(np.median(librosa.feature.spectral_centroid(y=y, sr=sr)))
        rolloff = float(np.median(librosa.feature.spectral_rolloff(y=y, sr=sr, roll_percent=0.85)))
        if centroid > 1150.0 or rolloff > 2000.0:
            return False
        onset_env = librosa.onset.onset_strength(y=y, sr=sr)
        positive = onset_env[onset_env > 1e-6]
        if not len(positive):
            return False
        crest = float(np.quantile(positive, 0.95) / max(1e-6, float(np.median(positive))))
        if crest < 6.5:
            return False
        spectrum = np.abs(librosa.stft(y, n_fft=2048)) ** 2
        total = float(spectrum.sum())
        if total <= 1e-12:
            return False
        freqs = librosa.fft_frequencies(sr=sr, n_fft=2048)
        sub_ratio = float(spectrum[freqs < 85].sum()) / total
        high_ratio = float(spectrum[freqs > 3500].sum()) / total
        return sub_ratio <= 0.04 and high_ratio <= 0.008
    except Exception:
        return False


def resolve_engine(options: AnalysisOptions, *, inference_python: str) -> str:
    if options.engine != "auto":
        return options.engine
    if not inference_python:
        return "basic"
    if options.track == "piano" and find_model("piano"):
        return "piano"
    if options.mode == "polyphonic":
        for engine in ("multi", "piano"):
            if find_model(engine):
                return engine
    return "basic"


def _finite_number(value) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("识别结果包含无效数值。")
    return float(value)


def _integer(value, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("识别结果包含无效整数。")
    return value


def parse_engine_notes(payload: dict, engine: str, duration_s: float) -> tuple[NoteEvent, ...]:
    duration_s = _finite_number(duration_s)
    if (duration_s < 0 or not isinstance(payload, dict) or payload.get("engine") != engine
            or not isinstance(payload.get("notes"), list)):
        raise ValueError("识别结果格式无效。")
    notes = []
    for item in payload["notes"]:
        if not isinstance(item, dict):
            raise ValueError("识别结果包含无效音符。")
        start = min(duration_s, max(0.0, _finite_number(item.get("start_s"))))
        end = min(duration_s, max(0.0, _finite_number(item.get("end_s"))))
        midi = _integer(item.get("midi"), 0, 127)
        velocity = _integer(item.get("velocity"), 1, 127)
        strength = item.get("strength")
        if strength is not None:
            strength = _finite_number(strength)
            if not 0 <= strength <= 1:
                raise ValueError("识别结果包含无效音符置信度。")
        program = item.get("program")
        if program is not None:
            program = _integer(program, 0, 127)
        if end > start:
            notes.append((start, end, midi, strength, velocity, program))
    notes.sort(key=lambda note: (note[0], -note[2]))
    return tuple(NoteEvent(f"{engine[0]}{index}", *note) for index, note in enumerate(notes))


def transcribe_with_engine(engine, source_path, duration_s, python, options, cancel=None, progress=None):
    if not python:
        raise NoteFlowError("TOOL_NOT_FOUND", "transcribe", "请先在工具设置中配置 GPU 推理环境 Python。")
    check_cancelled(cancel)
    model_path = find_model(engine)
    download = model_path is None
    if download:
        model_path = default_model_path(engine)
        if progress:
            progress(f"正在加载{ENGINE_LABELS[engine]}模型权重…")
    with TemporaryDirectory(prefix="noteflow-inference-") as directory:
        output_json = Path(directory) / "notes.json"
        worker = Path(__file__).with_name("engine_worker.py")
        if getattr(sys, "frozen", False) and not worker.is_file():
            candidates = (repo / "src" / "noteflow" / worker.name for repo in _frozen_repositories())
            worker = next((path for path in candidates if path.is_file()), worker)
            if not worker.is_file():
                raise NoteFlowError("TOOL_NOT_FOUND", "transcribe", "找不到独立推理脚本，请检查程序目录是否完整。")
        args = (
            "-I", str(worker), engine, str(source_path), str(output_json),
            "--model-path", str(model_path), "--pitch-min", str(options.pitch_min),
            "--pitch-max", str(options.pitch_max),
        )
        if download:
            args += ("--auto-download",)
        try:
            run_tool(python, "transcribe", 1200, args, cancel)
        except NoteFlowError as exc:
            if exc.code == "TOOL_NOT_FOUND":
                raise
            message = f"{ENGINE_LABELS[engine]}模型识别失败，请检查推理环境和模型权重。"
            if exc.detail:
                message += f"（{exc.detail}）"
            raise NoteFlowError("INFERENCE_FAILED", "transcribe", message, detail=exc.detail) from exc
        try:
            notes = parse_engine_notes(json.loads(output_json.read_text(encoding="utf-8")), engine, duration_s)
        except (OSError, ValueError, OverflowError) as exc:
            raise NoteFlowError("INFERENCE_FAILED", "transcribe", "无法读取有效的模型识别结果。") from exc
    check_cancelled(cancel)
    if not notes:
        raise NoteFlowError("NO_NOTES", "transcribe", "未识别到符合音域的音符。")
    return notes
