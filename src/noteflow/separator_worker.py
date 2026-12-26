"""Standalone audio-separator entry point for an external Python environment."""

from __future__ import annotations

import argparse
import os
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory


MODELS = {
    "vocals": "vocals_mel_band_roformer.ckpt",
    "dereverb": "UVR-DeEcho-DeReverb.pth",
}


def _match_outputs(task: str, outputs: list[Path]) -> dict[str, Path]:
    wavs = [path for path in outputs if path.suffix.lower() == ".wav"]

    def match(*labels: str) -> Path | None:
        for label in labels:
            for path in wavs:
                if f"({label})" in path.name.lower():
                    return path
        return None

    if task == "vocals":
        vocals = match("vocals")
        accompaniment = match("instrumental", "other")
        if vocals is None or accompaniment is None:
            raise ValueError("Expected vocals and accompaniment stems")
        return {"vocals.wav": vocals, "accompaniment.wav": accompaniment}

    dry = match("no reverb", "dry")
    if dry is None:
        dry = next((path for path in wavs
                    if not any(label in path.name.lower() for label in ("(reverb)", "(echo)"))), None)
    if dry is None:
        raise ValueError("Expected a dry stem")
    return {"dry.wav": dry}


def _write_wav(source: Path, destination: Path, ffmpeg: str, *, stereo: bool) -> None:
    try:
        with wave.open(str(source), "rb") as wav:
            compatible = wav.getsampwidth() == 2 and (
                not stereo or (wav.getnchannels(), wav.getframerate()) == (2, 44100)
            )
    except (EOFError, wave.Error):
        compatible = False
    if compatible:
        if source != destination:
            source.replace(destination)
        return

    with TemporaryDirectory(prefix="pcm-", dir=destination.parent) as directory:
        converted = Path(directory) / destination.name
        subprocess.run([
            ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(source),
            *(("-ac", "2", "-ar", "44100") if stereo else ()),
            "-c:a", "pcm_s16le", str(converted),
        ], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        converted.replace(destination)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=MODELS)
    parser.add_argument("input_wav", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--model")
    args = parser.parse_args(argv)

    ffmpeg = args.ffmpeg
    if Path(ffmpeg).is_file():
        executable = Path(ffmpeg).resolve()
        ffmpeg = str(executable)
        os.environ["PATH"] = os.pathsep.join((str(executable.parent), os.environ.get("PATH", "")))

    from audio_separator.separator import Separator

    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    separator = Separator(model_file_dir=str(args.model_dir.resolve()),
                          output_dir=str(output_dir), output_format="WAV")
    separator.load_model(model_filename=args.model or MODELS[args.task])
    outputs = [output_dir / path for path in separator.separate(str(args.input_wav.resolve()))]
    for filename, source in _match_outputs(args.task, outputs).items():
        _write_wav(source, output_dir / filename, ffmpeg, stereo=args.task == "vocals")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
