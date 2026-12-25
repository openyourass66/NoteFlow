"""Probe local files and decode audio streams to PCM."""

import json
import math
import re
import wave
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .errors import NoteFlowError
from .process import check_cancelled, run_tool

SAMPLE_RATE = 22050
MAX_SECONDS = 600
MAX_BYTES = 1_000_000_000
FORMATS = {"wav": "pcm_", "mp3": "mp3", "mov": "aac"}
MEDIA_SUFFIXES = (".wav", ".mp3", ".mp4", ".m4a")


@dataclass(frozen=True, slots=True)
class MediaInfo:
    path: Path
    stream_index: int
    codec: str
    demuxer: str
    duration_s: float | None = None


@dataclass(frozen=True, slots=True)
class AudioAsset:
    path: Path
    duration_s: float
    has_signal: bool


def native_track_index(source: str) -> int | None:
    match = re.fullmatch(r"native-([1-9][0-9]{0,5})", source)
    return int(match[1]) - 2 if match and match[1] != "1" else None


def _check_duration(duration: float, stage: str) -> None:
    if duration > MAX_SECONDS:
        minutes = MAX_SECONDS // 60
        limit_text = f"{minutes} 分钟（{MAX_SECONDS} 秒）" if MAX_SECONDS % 60 == 0 else f"{MAX_SECONDS} 秒"
        raise NoteFlowError("INPUT_LIMIT", stage, f"音轨超过 {limit_text}，请截取片段后重试。")


def _known_duration(value) -> float | None:
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def probe(path: Path, ffprobe: str = "ffprobe", *, cancel: Event | None = None) -> MediaInfo:
    return _probe(path, ffprobe, cancel, all_tracks=False)[0]


def probe_tracks(path: Path, ffprobe: str = "ffprobe", *,
                 cancel: Event | None = None) -> tuple[MediaInfo, ...]:
    return _probe(path, ffprobe, cancel, all_tracks=True)


def _probe(path: Path, ffprobe: str, cancel: Event | None, *, all_tracks: bool) -> tuple[MediaInfo, ...]:
    check_cancelled(cancel)
    try:
        path = path.resolve(strict=True)
        with path.open("rb"):
            size = path.stat().st_size
    except (OSError, RuntimeError) as exc:
        raise NoteFlowError("INPUT_UNREADABLE", "probe", "无法打开输入文件。") from exc
    if path.suffix.lower() not in MEDIA_SUFFIXES:
        raise NoteFlowError("UNSUPPORTED_MEDIA", "probe", "请选择 PCM WAV、MP3 或含 AAC 音轨的 MP4 / M4A。")
    if size > MAX_BYTES:
        raise NoteFlowError("INPUT_LIMIT", "probe", "文件超过 1 GB，请截取片段后重试。")

    output = run_tool(ffprobe, "probe", 15, (
        "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", ",".join(FORMATS),
        "-show_entries", "stream=index,codec_type,codec_name,duration:format=format_name,duration",
        "-of", "json", "-i", str(path),
    ), cancel)
    try:
        metadata = json.loads(output)
        container = metadata["format"]
        names = container["format_name"].split(",")
        demuxer = next((name for name in names if name in FORMATS), None)
        if demuxer is None:
            raise NoteFlowError("UNSUPPORTED_MEDIA", "probe", "文件的实际容器格式不受支持。")
        tracks = [stream for stream in metadata.get("streams", ()) if stream.get("codec_type") == "audio"]
        if not tracks:
            raise NoteFlowError("NO_AUDIO", "probe", "文件没有音轨，请选择包含音频的文件。")
        playable = []
        first_error = None
        for track in tracks if all_tracks else tracks[:1]:
            index, codec = track["index"], track.get("codec_name", "")
            if not isinstance(index, int) or index < 0 or not isinstance(codec, str):
                raise ValueError("Invalid audio stream metadata")
            duration = _known_duration(track.get("duration"))
            if duration is None and demuxer != "mov":
                duration = _known_duration(container.get("duration"))
            try:
                expected_codec = FORMATS[demuxer]
                supported = codec.startswith(expected_codec) if demuxer == "wav" else codec == expected_codec
                if not supported:
                    message = "音轨编码不受支持。" if all_tracks else "首条音轨的编码不受支持。"
                    raise NoteFlowError("UNSUPPORTED_MEDIA", "probe", message)
                if duration is not None:
                    _check_duration(duration, "probe")
            except NoteFlowError as error:
                first_error = first_error or error
                continue
            playable.append(MediaInfo(path, index, codec, demuxer, duration))
        if not playable:
            raise first_error
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise NoteFlowError("DECODE_FAILED", "probe", "媒体探测返回了无效的音轨信息。") from exc

    return tuple(playable)


def _decode_pcm(info: MediaInfo, target: Path, ffmpeg: str, cancel: Event | None, *,
                channels: int, sample_rate: int) -> None:
    run_tool(ffmpeg, "decode", 180, (
        "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
        "-f", info.demuxer, "-i", str(info.path), "-map", f"0:{info.stream_index}", "-vn", "-sn", "-dn",
        "-ac", str(channels), "-ar", str(sample_rate), "-c:a", "pcm_s16le",
        "-t", str(MAX_SECONDS + 1), str(target),
    ), cancel)


def decode_mono(info: MediaInfo, target: Path, ffmpeg: str, cancel: Event | None = None, *,
                sample_rate: int = SAMPLE_RATE) -> Path:
    _decode_pcm(info, target, ffmpeg, cancel, channels=1, sample_rate=sample_rate)
    try:
        with wave.open(str(target), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, sample_rate):
                raise ValueError("Unexpected PCM format")
            frames = wav.getnframes()
            duration = frames / wav.getframerate()
            _check_duration(duration, "decode")
            if duration == 0:
                raise ValueError("Empty audio stream")
            wav.setpos(frames - 1)
            if len(wav.readframes(1)) != 2:
                raise ValueError("Truncated PCM data")
    except (OSError, EOFError, ValueError, wave.Error) as exc:
        raise NoteFlowError("DECODE_FAILED", "decode", "解码结果不是完整的 PCM 音频。") from exc
    return target


def decode_original(info: MediaInfo, target: Path, ffmpeg: str, cancel: Event | None, *,
                    sample_rate: int = 48000) -> Path:
    _decode_pcm(info, target, ffmpeg, cancel, channels=2, sample_rate=sample_rate)
    try:
        with wave.open(str(target), "rb") as wav:
            duration = wav.getnframes() / wav.getframerate()
            _check_duration(duration, "decode")
            if duration == 0:
                raise ValueError("Empty audio stream")
    except (OSError, EOFError, ValueError, wave.Error) as exc:
        raise NoteFlowError("DECODE_FAILED", "decode", "无法读取用于播放的原曲音轨。") from exc
    return target


def _extract_center_wav(stereo_path: Path, mono_path: Path, *, gentle: bool = False) -> tuple[float, bool]:
    """Suppress wide stereo accompaniment/harmonies via spectral Mid/Side masking."""
    import librosa
    import numpy as np

    with wave.open(str(stereo_path), "rb") as wav:
        frames = wav.getnframes()
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (2, 2, SAMPLE_RATE):
            raise ValueError("Unexpected stereo PCM format")
        duration = frames / SAMPLE_RATE
        _check_duration(duration, "decode")
        raw = wav.readframes(frames)
        if len(raw) != frames * 4:
            raise ValueError("Truncated stereo PCM data")
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32).reshape(-1, 2) / 32768.0
    left, right = samples[:, 0], samples[:, 1]
    mid = 0.5 * (left + right)
    side = 0.5 * (left - right)
    mid_rms = float(np.sqrt(np.mean(mid * mid)))
    side_rms = float(np.sqrt(np.mean(side * side)))
    should_mask = (
        len(mid) >= 2048
        and side_rms > (0.15 * mid_rms if gentle else 1e-4)
        and (not gentle or mid_rms >= 0.75 * side_rms)
    )
    if should_mask:
        stft_mid = librosa.stft(mid, n_fft=2048, hop_length=512)
        stft_side = librosa.stft(side, n_fft=2048, hop_length=512)
        mid_power = np.abs(stft_mid) ** 2
        side_power = np.abs(stft_side) ** 2
        weight = 1.6 if gentle else 2.5
        floor = 0.18 if gentle else 0.08
        mask = np.maximum(floor, mid_power / (mid_power + weight * side_power + 1e-10))
        focused = librosa.istft(stft_mid * mask, hop_length=512, length=len(mid))
    else:
        focused = mid
    pcm = np.clip(np.round(focused * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(mono_path), "wb") as out:
        out.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        out.writeframes(pcm.tobytes())
    return duration, bool(np.any(pcm))


def normalize(info: MediaInfo, workdir: Path, ffmpeg: str = "ffmpeg", *,
              cancel: Event | None = None, filename: str = "analysis.wav",
              center_focus: bool = False, auto_center: bool = False) -> AudioAsset:
    wav_path = workdir / filename
    if center_focus or auto_center:
        stereo_path = workdir / f"stereo-{filename}"
        _decode_pcm(info, stereo_path, ffmpeg, cancel, channels=2, sample_rate=SAMPLE_RATE)
        try:
            duration, has_signal = _extract_center_wav(stereo_path, wav_path, gentle=not center_focus)
        except (OSError, EOFError, ValueError, wave.Error) as exc:
            raise NoteFlowError("DECODE_FAILED", "decode", "无法提取居中主旋律音频。") from exc
        finally:
            stereo_path.unlink(missing_ok=True)
        return AudioAsset(wav_path, duration, has_signal)
    _decode_pcm(info, wav_path, ffmpeg, cancel, channels=1, sample_rate=SAMPLE_RATE)
    try:
        with wave.open(str(wav_path), "rb") as wav:
            frames = wav.getnframes()
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                raise ValueError("Unexpected PCM format")
            duration = frames / SAMPLE_RATE
            _check_duration(duration, "decode")
            has_signal = False
            while frames:
                check_cancelled(cancel)
                count = min(frames, 32768)
                block = wav.readframes(count)
                if len(block) != count * 2:
                    raise ValueError("Truncated PCM data")
                has_signal = has_signal or any(block)
                frames -= count
    except (OSError, EOFError, ValueError, wave.Error) as exc:
        raise NoteFlowError("DECODE_FAILED", "decode", "解码结果不是完整的 PCM 音频。") from exc
    return AudioAsset(wav_path, duration, has_signal)
