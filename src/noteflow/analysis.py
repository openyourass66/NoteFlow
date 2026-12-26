"""Run the local transcription pipeline and own its temporary files."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from .engines import ENGINE_LABELS, ENGINE_SAMPLE_RATES, find_model, looks_like_solo_piano, resolve_engine, transcribe_with_engine
from .errors import NoteFlowError
from .media import MediaInfo, decode_mono, decode_original, normalize, probe
from .notes import NoteEvent
from .options import AnalysisOptions, UncertainRegion
from .process import check_cancelled
from .rhythm import BeatEstimate, estimate
from .score import monophonic
from .separation import Stems, dereverb_audio, separate
from .transcription import refine_octaves, transcribe, transcribe_melody
from .melody import clean_vocal_notes


HEAVY_OVERLAP = 0.3


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    media: MediaInfo
    duration_s: float
    notes: tuple[NoteEvent, ...]
    beat: BeatEstimate = BeatEstimate()
    candidate_overlap: float | None = None
    options: AnalysisOptions = AnalysisOptions()
    uncertain: tuple[UncertainRegion, ...] = ()
    engine: str = ""


def analyze(path: Path, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
            demucs_python: str | None = None) -> AnalysisResult:
    media = probe(path, ffprobe)
    if demucs_python is None:
        return analyze_media(media, ffmpeg=ffmpeg)
    with TemporaryDirectory(prefix="noteflow-stems-") as directory:
        stems = separate(media, Path(directory) / "stems", python=demucs_python, ffmpeg=ffmpeg)
        return analyze_media(media, ffmpeg=ffmpeg, vocals=stems.vocals)


def analyze_media(
    media: MediaInfo, *, ffmpeg: str = "ffmpeg", find_beats: bool = False,
    workdir: Path | None = None, cancel: Event | None = None,
    progress: Callable[[str], None] | None = None, vocals: Path | None = None,
    verify_pitch: bool = False, melody_only: bool = False,
    options: AnalysisOptions | None = None, pitch_python: str = "",
    accompaniment_stems: Stems | None = None, inference_python: str = "",
) -> AnalysisResult:
    inf_py = inference_python or pitch_python
    effective_options = options or AnalysisOptions()
    if effective_options.dereverb and not inf_py:
        raise NoteFlowError("TOOL_NOT_FOUND", "dereverb", "开启消除混响需要先在工具设置中配置 GPU 推理环境 Python。")
    polyphonic = effective_options.mode == "polyphonic"
    resolved = resolve_engine(effective_options, inference_python=inf_py)
    basic_melody = resolved == "basic" and melody_only and not polyphonic
    with TemporaryDirectory(prefix="noteflow-", dir=workdir) as directory:
        directory = Path(directory)
        source = MediaInfo(vocals, 0, "pcm_s16le", "wav") if vocals is not None else media
        if effective_options.dereverb:
            if progress:
                progress("正在消除回声与混响…")
            decoded = decode_original(source, directory / "dereverb-input.wav", ffmpeg, cancel)
            dry = dereverb_audio(decoded, directory / "dry.wav", python=inf_py, ffmpeg=ffmpeg, cancel=cancel)
            source = MediaInfo(dry, 0, "pcm_s16le", "wav")
        if progress:
            progress("正在解码音轨…")
        center_focus = effective_options.center_focus
        auto_center = (melody_only and not polyphonic and resolved not in ("piano", "multi")
                       and effective_options.lead_mode == "auto")
        audio = normalize(source, directory, ffmpeg, cancel=cancel,
                          center_focus=center_focus, auto_center=auto_center)
        check_cancelled(cancel)
        if (effective_options.engine == "auto" and inf_py
                and effective_options.target == "instrument"
                and effective_options.track in ("original", "other", "accompaniment")
                and resolved != "piano" and find_model("piano") is not None
                and looks_like_solo_piano(audio.path)):
            resolved = "piano"
            basic_melody = False
            if (effective_options.pitch_min, effective_options.pitch_max) == (36, 96):
                effective_options = replace(effective_options, pitch_min=21, pitch_max=108)
        candidate_overlap = None
        isolated = (options.target == "vocal") if options else vocals is not None
        if progress:
            progress("正在识别音高…" if resolved == "basic" else f"正在使用{ENGINE_LABELS[resolved]}模型识别…")
        if resolved != "basic":
            engine_path = audio.path if center_focus else decode_mono(
                source, directory / "engine.wav", ffmpeg, cancel, sample_rate=ENGINE_SAMPLE_RATES[resolved],
            )
            notes = transcribe_with_engine(resolved, engine_path, audio.duration_s, inf_py,
                                           effective_options, cancel=cancel, progress=progress)
            if not polyphonic and resolved == "vocal":
                notes = clean_vocal_notes(notes, audio.path)
            elif not polyphonic and resolved in ("piano", "multi"):
                notes = monophonic(notes, exclude_bass=effective_options.track != "bass")
        elif basic_melody:
            guides = None
            if accompaniment_stems and accompaniment_stems.bass and accompaniment_stems.other:
                guides = tuple(
                    normalize(MediaInfo(path, 0, "pcm_s16le", "wav"), directory, ffmpeg,
                              cancel=cancel, filename=f"{name}.wav")
                    for name, path in (("bass", accompaniment_stems.bass), ("other", accompaniment_stems.other))
                )
            notes, candidate_overlap = transcribe_melody(audio, cancel, isolated=isolated,
                                                       options=options, pitch_python=pitch_python,
                                                       accompaniment_guides=guides)
        else:
            notes = transcribe(audio)
            if polyphonic:
                notes = tuple(note for note in notes if effective_options.pitch_min <= note.midi <= effective_options.pitch_max)
                if not notes:
                    raise NoteFlowError("NO_NOTES", "transcribe", "未识别到符合音域的音符。")
        check_cancelled(cancel)
        # In a crowded mix pYIN can follow the bass instead of the lead.
        if basic_melody and not pitch_python and (isolated or (verify_pitch and (candidate_overlap or 0) <= HEAVY_OVERLAP)):
            if progress:
                progress("正在复核八度…")
            notes = refine_octaves(audio, notes, cancel, isolated=isolated, options=options)
        beat = BeatEstimate()
        if find_beats:
            if progress:
                progress("正在估计节奏…")
            mix = normalize(media, directory, ffmpeg, cancel=cancel, filename="mix.wav") if vocals else audio
            beat = estimate(mix)
        check_cancelled(cancel)
        uncertain = tuple(UncertainRegion(n.start_s, n.end_s, "音高证据偏弱，请对照原声")
                          for n in notes if n.strength is not None and n.strength < 0.40)
        return AnalysisResult(media, audio.duration_s, notes, beat, candidate_overlap,
                              effective_options, uncertain, resolved)
