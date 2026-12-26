"""Split and clean selected audio streams with external inference environments."""

import sys
import wave
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from .errors import NoteFlowError
from .media import MediaInfo, decode_original
from .process import Cancelled, check_cancelled, run_tool

MODEL = "htdemucs"
MODEL_6S = "htdemucs_6s"
DEMUCS_MODELS = (MODEL, MODEL_6S)
ROFORMER_VOCAL_MODEL = "vocals_mel_band_roformer.ckpt"
DEREVERB_MODEL = "UVR-DeEcho-DeReverb.pth"
STEM_RATE = 44100
STEM_LABELS = {"vocals": "人声", "piano": "钢琴", "guitar": "吉他",
               "bass": "贝斯", "drums": "鼓", "other": "其他乐器", "accompaniment": "伴奏"}
FOUR_STEM_KEYS = frozenset({"vocals", "bass", "drums", "other", "accompaniment"})
SIX_STEM_KEYS = frozenset(STEM_LABELS)


def find_separator_model(filename: str) -> Path | None:
    from .engines import model_directories

    return next((path for directory in model_directories()
                 if (path := directory / "separator" / filename).is_file()), None)


def default_separator_model_dir() -> Path:
    from .engines import model_directories

    return model_directories()[0] / "separator"


def _run_separator(python: str, task: str, source: Path, output: Path, model_dir: Path,
                   model: str, ffmpeg: str, cancel: Event | None) -> None:
    worker = Path(__file__).with_name("separator_worker.py")
    if getattr(sys, "frozen", False) and not worker.is_file():
        from .engines import _frozen_repositories

        candidates = (repo / "src" / "noteflow" / worker.name for repo in _frozen_repositories())
        worker = next((path for path in candidates if path.is_file()), worker)
    stage = "dereverb" if task == "dereverb" else "separate"
    if not worker.is_file():
        raise NoteFlowError("TOOL_NOT_FOUND", stage, "找不到独立音频处理脚本，请检查程序目录是否完整。")
    run_tool(python, stage, 600, (
        "-I", str(worker), task, str(source), str(output),
        "--model-dir", str(model_dir), "--ffmpeg", ffmpeg, "--model", model,
    ), cancel)


def dereverb_audio(source: Path, destination: Path, *, python: str, ffmpeg: str = "ffmpeg",
                   cancel: Event | None = None, model: str = DEREVERB_MODEL) -> Path:
    if not python:
        raise NoteFlowError("TOOL_NOT_FOUND", "dereverb", "开启消除混响需要先在工具设置中配置 GPU 推理环境 Python。")
    checkpoint = find_separator_model(model)
    model_dir = checkpoint.parent if checkpoint is not None else default_separator_model_dir()
    with TemporaryDirectory(prefix="dereverb-", dir=destination.parent) as directory:
        output = Path(directory)
        _run_separator(python, "dereverb", source, output, model_dir, model, ffmpeg, cancel)
        dry = output / "dry.wav"
        try:
            with wave.open(str(dry), "rb") as wav:
                frames = wav.getnframes()
                if (wav.getsampwidth() != 2 or frames <= 0 or wav.getframerate() <= 0
                        or len(wav.readframes(frames)) != frames * wav.getnchannels() * 2):
                    raise ValueError("Incomplete or invalid dry audio")
            check_cancelled(cancel)
            dry.replace(destination)
        except (OSError, EOFError, ValueError, wave.Error) as exc:
            raise NoteFlowError("DECODE_FAILED", "dereverb", "无法读取或保存消除混响后的音轨。") from exc
    return destination


def _enhance_vocals(mix: Path, vocals: Path, frames: int, work: Path,
                    python: str, ffmpeg: str, cancel: Event | None) -> None:
    try:
        model = find_separator_model(ROFORMER_VOCAL_MODEL)
        if model is None:
            return
        output = work / "roformer"
        output.mkdir()
        _run_separator(python, "vocals", mix, output, model.parent, model.name, ffmpeg, cancel)
        candidate = output / "vocals.wav"
        with wave.open(str(candidate), "rb") as wav:
            count = wav.getnframes()
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (2, 2, STEM_RATE):
                raise ValueError("Unexpected RoFormer PCM format")
            # Correct up to 10 ms of trailing padding or truncation.
            if count <= 0 or abs(count - frames) > STEM_RATE // 100:
                raise ValueError("Misaligned RoFormer vocals")
            pcm = wav.readframes(count)
            if len(pcm) != count * 4:
                raise ValueError("Incomplete RoFormer vocals")
        if count != frames:
            with wave.open(str(candidate), "wb") as wav:
                wav.setparams((2, 2, STEM_RATE, frames, "NONE", "not compressed"))
                wav.writeframes(pcm[:frames * 4].ljust(frames * 4, b"\0"))
        check_cancelled(cancel)
        candidate.replace(vocals)
    except Cancelled:
        raise
    except Exception:
        # Demucs already produced a validated vocal stem.
        pass


@dataclass(frozen=True, slots=True)
class Stems:
    vocals: Path
    accompaniment: Path
    bass: Path | None = None
    drums: Path | None = None
    other: Path | None = None
    guitar: Path | None = None
    piano: Path | None = None

    def tracks(self) -> dict[str, Path]:
        return {name: path for name in STEM_LABELS if (path := getattr(self, name)) is not None}


def _track_evidence(path: Path) -> tuple[float, float]:
    import numpy as np

    try:
        with wave.open(str(path), "rb") as stream:
            count, rate, channels = stream.getnframes(), stream.getframerate(), stream.getnchannels()
            if stream.getsampwidth() != 2 or not count or not rate:
                return 0.0, 0.0
            size = min(count, max(1, round(rate * .08)))
            starts = np.linspace(0, count - size, min(720, max(1, count // size)), dtype=int)
            window = np.hanning(size)
            frequencies = np.fft.rfftfreq(size, 1 / rate)
            band = (frequencies >= 40) & (frequencies <= 3000)
            if not band.any():
                return 0.0, 0.0
            energies, clarity, pitches = [], [], []
            for start in starts:
                stream.setpos(int(start))
                pcm = np.frombuffer(stream.readframes(size), dtype="<i2")
                if len(pcm) != size * channels:
                    return 0.0, 0.0
                pcm = pcm.reshape(size, channels).astype(float) / 32768
                pcm -= pcm.mean(axis=0)
                levels = np.mean(pcm ** 2, axis=0)
                energy = float(levels.mean())
                energies.append(energy)
                if energy < 1e-6:
                    continue
                power = np.abs(np.fft.rfft(pcm[:, levels.argmax()] * window)) ** 2
                peak = int(np.argmax(np.where(band, power, 0)))
                concentration = power[max(0, peak - 1):peak + 2].sum() / max(power.sum(), 1e-12)
                clarity.append(float(concentration))
                pitches.append(69 + 12 * np.log2(frequencies[peak] / 440))
    except (OSError, EOFError, ValueError, wave.Error):
        return 0.0, 0.0
    if not clarity:
        return 0.0, 0.0
    motion = min(1.0, float(np.ptp(np.quantile(pitches, (.15, .85)))) / 5)
    return float(np.mean(energies)), float(np.median(clarity)) * (.55 + .45 * motion)


def select_best_track(stems: Stems) -> str:
    """Rank usable melodic stems by energy share and pitched salience."""
    evidence = {}
    all_energies = {}
    for name in ("vocals", "piano", "guitar", "other", "bass", "drums"):
        path = getattr(stems, name)
        if path is not None:
            energy, salience = _track_evidence(path)
            all_energies[name] = energy
            if name != "drums" and energy >= 1e-6 and salience >= .12:
                evidence[name] = energy, salience
    if not evidence:
        return "original"
    total = sum(energy for energy, _ in evidence.values())
    scores = {name: (energy / total) ** .35 * salience
              for name, (energy, salience) in evidence.items()}
    if "vocals" in scores and evidence["vocals"][0] / total >= .55:
        if scores["vocals"] >= max(scores.values()) * .9:
            return "vocals"
    instruments = {name: score for name, score in scores.items() if name != "vocals"}
    if not instruments:
        return "original"
    best = max(instruments, key=instruments.get)
    # On pure instrumental/solo tracks without drums or vocals, 4-stem separation puts almost
    # all energy into "other" while adding artifacts; prefer the untouched original audio.
    if best == "other":
        all_total = sum(all_energies.values())
        if all_total > 0 and all_energies.get("other", 0.0) / all_total >= .85:
            return "original"
    return best


def separate(media: MediaInfo, destination: Path, *, python: str, ffmpeg: str = "ffmpeg",
             cancel: Event | None = None, device: str = "auto", full: bool = False,
             model: str = MODEL, enhance_vocals: bool = True) -> Stems:
    """Publish the validated stems together into a new directory owned by the caller."""
    if not python:
        raise NoteFlowError("TOOL_NOT_FOUND", "separate", "请在工具设置中选择已安装 Demucs 的 Python。")
    if model not in DEMUCS_MODELS:
        model = MODEL
    destination = destination.resolve()
    with TemporaryDirectory(prefix="split-", dir=destination.parent) as directory:
        work = Path(directory)
        mix = decode_original(media, work / "mix.wav", ffmpeg, cancel, sample_rate=STEM_RATE)
        if device not in ("auto", "cpu", "cuda"):
            raise ValueError("Unknown device")
        if device == "auto":
            available = run_tool(python, "separate", 30,
                                 ("-I", "-c", "import torch; print('cuda' if torch.cuda.is_available() else 'cpu')"), cancel)
            device = available.decode().strip()
        run_tool(python, "separate", 900, (
            "-I", "-m", "demucs.separate", "-n", model, "-d", device, "--shifts", "0",
            *(() if full else ("--two-stems", "vocals")),
            "--filename", "{stem}.{ext}", "-o", str(work), str(mix),
        ), cancel)
        output = work / model
        names = {"vocals": "vocals", "accompaniment": "no_vocals"}
        if full:
            mix_stems = ["bass", "drums", "other"]
            if model == MODEL_6S:
                mix_stems.extend(("guitar", "piano"))
            for stem_name in mix_stems:
                names[stem_name] = stem_name
            mix_inputs = []
            for stem_name in mix_stems:
                mix_inputs.extend(("-i", str(output / f"{stem_name}.wav")))
            run_tool(ffmpeg, "separate", 180, (
                "-nostdin", "-v", "error", "-xerror",
                *mix_inputs,
                "-filter_complex", f"amix=inputs={len(mix_stems)}:normalize=0,alimiter=limit=0.99:level=false:latency=true",
                "-c:a", "pcm_s16le", str(output / "no_vocals.wav"),
            ), cancel)
        try:
            with wave.open(str(mix), "rb") as wav:
                frames = wav.getnframes()
            for name in names.values():
                with wave.open(str(output / f"{name}.wav"), "rb") as wav:
                    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()) != (
                        2, 2, STEM_RATE, frames
                    ) or len(wav.readframes(frames)) != frames * 4:
                        raise ValueError("Incomplete or misaligned stem")
            if enhance_vocals:
                _enhance_vocals(mix, output / "vocals.wav", frames, work, python, ffmpeg, cancel)
            check_cancelled(cancel)
            output.rename(destination)
        except (OSError, EOFError, ValueError, wave.Error) as exc:
            raise NoteFlowError("SEPARATION_FAILED", "separate", "分离结果不完整或音轨时长不一致，请重试。") from exc
    return Stems(**{name: destination / f"{file}.wav" for name, file in names.items()})
