"""Split a selected audio stream with an external Demucs environment."""

import wave
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from .errors import NoteFlowError
from .media import MediaInfo, decode_original
from .process import check_cancelled, run_tool

MODEL = "htdemucs"
MODEL_6S = "htdemucs_6s"
DEMUCS_MODELS = (MODEL, MODEL_6S)
STEM_RATE = 44100
STEM_LABELS = {"vocals": "人声", "piano": "钢琴", "guitar": "吉他",
               "bass": "贝斯", "drums": "鼓", "other": "其他乐器", "accompaniment": "伴奏"}
FOUR_STEM_KEYS = frozenset({"vocals", "bass", "drums", "other", "accompaniment"})
SIX_STEM_KEYS = frozenset(STEM_LABELS)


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
             model: str = MODEL) -> Stems:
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
            check_cancelled(cancel)
            output.rename(destination)
        except (OSError, EOFError, ValueError, wave.Error) as exc:
            raise NoteFlowError("SEPARATION_FAILED", "separate", "分离结果不完整或音轨时长不一致，请重试。") from exc
    return Stems(**{name: destination / f"{file}.wav" for name, file in names.items()})
