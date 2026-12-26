"""Standalone inference entry point for a model-specific Python environment."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
from bisect import bisect_right
from collections import defaultdict, deque
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.request import urlopen

import numpy as np

if TYPE_CHECKING:
    import mido

PIANO_URL = ("https://zenodo.org/record/4034264/files/"
             "CRNN_note_F1%3D0.9677_pedal_F1%3D0.9186.pth?download=1")
SOME_URL = "https://huggingface.co/kickvn/some-onnx/resolve/main/some_0918_3spk_fixmel.onnx"
SOME_SHA256 = "a8c742e153239d09fc1550c8d89866d8c1522d89fbe9735e5a0d60e7e50b9362"


def split_audio_for_some(
    samples: np.ndarray, sr: int = 44100, *, frame_s: float = 0.01,
    silence_db: float = -40, min_silence_s: float = 0.3, max_segment_s: float = 25,
) -> list[tuple[int, int]]:
    """Return sample ranges separated by sustained silence or a quiet frame near the limit."""
    if not len(samples):
        return []
    frame_size = max(1, round(sr * frame_s))
    full_frames, tail_size = divmod(len(samples), frame_size)
    frames = samples[:full_frames * frame_size].reshape(-1, frame_size)
    energy = np.mean(np.square(frames, dtype=np.float64), axis=1)
    if tail_size:
        energy = np.append(energy, np.mean(np.square(samples[-tail_size:], dtype=np.float64)))
    active = np.flatnonzero(energy > 10 ** (silence_db / 10))
    if not active.size:
        return []
    quiet_frames = max(1, math.ceil(min_silence_s * sr / frame_size))
    max_frames = max(1, int(max_segment_s * sr / frame_size))
    search_frames = max(1, round(5 * sr / frame_size))
    groups = np.split(active, np.flatnonzero(np.diff(active) > quiet_frames) + 1)
    segments = []
    for group in groups:
        start, stop = int(group[0]), int(group[-1]) + 1
        while stop - start > max_frames:
            latest = start + max_frames
            earliest = max(start + 1, latest - search_frames)
            cut = earliest + int(np.argmin(energy[earliest:latest + 1]))
            segments.append((start * frame_size, cut * frame_size))
            start = cut
        segments.append((start * frame_size, min(len(samples), stop * frame_size)))
    return segments


def decode_some_segments(segments, pitch_min: int = 21, pitch_max: int = 108) -> list[dict]:
    """Decode (offset in seconds, segment RMS, MIDI, rest, duration) outputs."""
    notes = []
    for offset, rms, pitches, rests, durations in segments:
        velocity = round(48 + 64 * min(1.0, max(0.0, rms)))
        start = offset
        for pitch, rest, duration in zip(np.ravel(pitches), np.ravel(rests), np.ravel(durations), strict=True):
            duration = float(duration)
            if not math.isfinite(duration) or duration < 0:
                raise ValueError("Invalid SOME note duration")
            end = start + duration
            if not rest and duration >= float(np.float32(0.03)) and math.isfinite(pitch):
                midi = round(float(pitch))
                if pitch_min <= midi <= pitch_max:
                    notes.append(dict(start_s=start, end_s=end, midi=midi, velocity=velocity,
                                      strength=0.85, program=None))
            start = end
    return notes


def parse_midi_notes(midi: mido.MidiFile, duration_s: float, pitch_min: int = 21, pitch_max: int = 108) -> list[dict]:
    """Read a shared tempo map while keeping each track's channel state independent."""
    import mido

    tracks = []
    tempos = {0: 500000}
    for track in midi.tracks:
        tick = 0
        events = []
        for message in track:
            tick += message.time
            if message.type == "set_tempo":
                tempos[tick] = message.tempo
            elif message.type in ("program_change", "note_on", "note_off") and message.channel != 9:
                events.append((tick, message))
        tracks.append((tick, events))

    tempo_ticks = sorted(tempos)
    elapsed = [0.0]
    for left, right in zip(tempo_ticks, tempo_ticks[1:]):
        elapsed.append(elapsed[-1] + mido.tick2second(right - left, midi.ticks_per_beat, tempos[left]))

    def seconds(tick: int) -> float:
        index = bisect_right(tempo_ticks, tick) - 1
        base = tempo_ticks[index]
        return elapsed[index] + mido.tick2second(tick - base, midi.ticks_per_beat, tempos[base])

    notes = []

    def append_note(pitch, onset, end):
        start, velocity, program = onset
        if end - start >= 0.03 - 1e-9:
            notes.append(dict(start_s=start, end_s=end, midi=pitch, velocity=velocity,
                              strength=0.85, program=program))

    file_end = seconds(max((tick for tick, _ in tracks), default=0))
    final_end = duration_s if duration_s > 0 else file_end
    for _, events in tracks:
        programs = defaultdict(int)
        pending = defaultdict(deque)
        for tick, message in events:
            channel = message.channel
            if message.type == "program_change":
                programs[channel] = message.program
            elif pitch_min <= message.note <= pitch_max:
                key = channel, message.note
                if message.type == "note_on" and message.velocity > 0:
                    pending[key].append((seconds(tick), message.velocity, programs[channel]))
                elif pending[key]:
                    append_note(message.note, pending[key].popleft(), seconds(tick))
        for (_, pitch), onsets in pending.items():
            for onset in onsets:
                append_note(pitch, onset, final_end)
    return _clean_midi_notes(notes)


def _clean_midi_notes(notes: list[dict]) -> list[dict]:
    """Remove cross-track duplicate stacks and collapse autoregressive repetition loops."""
    if not notes:
        return []
    ordered = sorted(notes, key=lambda n: (n["start_s"], -n["midi"], -n["velocity"]))
    deduped: list[dict] = []
    for note in ordered:
        duplicate = False
        for prev in reversed(deduped):
            if note["start_s"] - prev["start_s"] > 0.03 + 1e-9:
                break
            if prev["midi"] == note["midi"]:
                same_prog = prev["program"] == note["program"]
                near_same_end = abs(prev["end_s"] - note["end_s"]) <= 0.05 + 1e-9
                if same_prog or (note["start_s"] - prev["start_s"] <= 0.02 + 1e-9 and near_same_end):
                    prev["end_s"] = max(prev["end_s"], note["end_s"])
                    prev["velocity"] = max(prev["velocity"], note["velocity"])
                    duplicate = True
                    break
        if not duplicate:
            deduped.append(note)

    # Collapse rapid zero-gap same-(midi, program) repetition loops (>=3 short notes <=0.135s)
    # produced when autoregressive decoders stall on sustained reverb/pad passages.
    by_key: dict[tuple[int, int | None], list[dict]] = defaultdict(list)
    for note in deduped:
        by_key[note["midi"], note["program"]].append(note)

    cleaned: list[dict] = []
    for group in by_key.values():
        group.sort(key=lambda n: n["start_s"])
        i = 0
        while i < len(group):
            j = i + 1
            while (j < len(group)
                   and group[j]["start_s"] - group[j - 1]["end_s"] <= 0.025 + 1e-9
                   and group[j - 1]["end_s"] - group[j - 1]["start_s"] <= 0.135 + 1e-9
                   and group[j]["end_s"] - group[j]["start_s"] <= 0.135 + 1e-9):
                j += 1
            if j - i >= 3:
                head = dict(group[i])
                head["end_s"] = max(n["end_s"] for n in group[i:j])
                head["velocity"] = max(n["velocity"] for n in group[i:j])
                cleaned.append(head)
            else:
                cleaned.extend(group[i:j])
            i = j
    return sorted(cleaned, key=lambda n: (n["start_s"], -n["midi"]))


def _atomic_write(path: Path, write) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            write(stream)
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def _download(path: Path, url: str, sha256: str | None = None) -> None:
    def write(stream):
        with urlopen(url, timeout=60) as response:
            if sha256 is None:
                shutil.copyfileobj(response, stream)
                return
            digest = hashlib.sha256()
            while block := response.read(1024 * 1024):
                digest.update(block)
                stream.write(block)
            if digest.hexdigest() != sha256:
                raise ValueError("Model checksum mismatch")

    _atomic_write(path, write)


@contextmanager
def _piano_checkpoint_loading(torch, model_path: Path):
    load = torch.load

    def load_checkpoint(f, *args, **kwargs):
        if isinstance(f, (str, Path)) and Path(f).resolve() == model_path:
            kwargs.setdefault("weights_only", False)
        return load(f, *args, **kwargs)

    torch.load = load_checkpoint
    try:
        yield
    finally:
        torch.load = load


def _torch_device(requested: str, torch) -> str:
    if requested == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    return requested


def _piano(args):
    import librosa
    import torch
    from piano_transcription_inference import PianoTranscription

    device = _torch_device(args.device, torch)
    audio, _ = librosa.load(args.audio_path, sr=16000, mono=True)
    with _piano_checkpoint_loading(torch, args.model_path):
        model = PianoTranscription(device=device, checkpoint_path=str(args.model_path))
    with TemporaryDirectory(prefix="noteflow-piano-") as directory:
        result = model.transcribe(audio, str(Path(directory) / "piano.mid"))
    notes = []
    for note in result["est_note_events"]:
        start, end, pitch = float(note["onset_time"]), float(note["offset_time"]), int(note["midi_note"])
        if args.pitch_min <= pitch <= args.pitch_max and end > start:
            notes.append(dict(start_s=start, end_s=end, midi=pitch,
                              velocity=max(1, min(127, int(note["velocity"]))), strength=0.9, program=None))
    return device, notes


def _vocal(args):
    import librosa
    import onnxruntime as ort

    audio, sr = librosa.load(args.audio_path, sr=44100, mono=True)
    providers = ["CPUExecutionProvider"]
    if args.device == "cuda" and "CUDAExecutionProvider" in ort.get_available_providers():
        providers.insert(0, "CUDAExecutionProvider")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(str(args.model_path), sess_options=options, providers=providers)

    def segments():
        for start, end in split_audio_for_some(audio, sr):
            samples = np.asarray(audio[start:end], dtype=np.float32)
            rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
            outputs = session.run(["note_midi", "note_rest", "note_dur"], {"waveform": samples[None, :]})
            yield start / sr, rms, *outputs

    device = "cuda" if session.get_providers()[0] == "CUDAExecutionProvider" else "cpu"
    return device, decode_some_segments(segments(), args.pitch_min, args.pitch_max)


def _multi(args):
    import librosa
    import mt3_infer
    import torch

    device = _torch_device(args.device, torch)
    audio, sr = librosa.load(args.audio_path, sr=16000, mono=True)
    model = mt3_infer.load_model("yourmt3", checkpoint_path=str(args.model_path), device=device)
    midi = model.transcribe(audio, sr=sr)
    return device, parse_midi_notes(midi, len(audio) / sr, args.pitch_min, args.pitch_max)


def main(argv=None) -> int:
    engines = {"piano": _piano, "vocal": _vocal, "multi": _multi}
    parser = argparse.ArgumentParser()
    parser.add_argument("engine", choices=engines)
    parser.add_argument("audio_path", type=Path)
    parser.add_argument("output_json", type=Path)
    parser.add_argument("--model-path", type=Path, required=True)
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--pitch-min", type=int, default=21)
    parser.add_argument("--pitch-max", type=int, default=108)
    parser.add_argument("--auto-download", action="store_true")
    args = parser.parse_args(argv)
    if not 0 <= args.pitch_min <= args.pitch_max <= 127:
        parser.error("Invalid MIDI pitch range")
    args.model_path = args.model_path.resolve()
    if not args.model_path.is_file():
        if args.auto_download and args.engine == "piano":
            _download(args.model_path, PIANO_URL)
        elif args.auto_download and args.engine == "vocal":
            _download(args.model_path, SOME_URL, SOME_SHA256)
        elif not args.auto_download:
            parser.error(f"Model checkpoint not found: {args.model_path}")
    device, notes = engines[args.engine](args)
    payload = json.dumps(dict(engine=args.engine, device=device, notes=notes), allow_nan=False).encode("utf-8")
    _atomic_write(args.output_json, lambda stream: stream.write(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
