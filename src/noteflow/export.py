"""Serialize the same score for MIDI playback and user exports."""

import os
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

import mido

from .score import BAR, KEYS, PPQ, Score, to_text

AUTO_INSTRUMENT = "自动"
GUZHENG_PROGRAM = 107
PROGRAMS = {
    "钢琴": 0, "电钢琴": 4, "羽管键琴": 6, "钟琴": 9, "颤音琴": 11, "马林巴": 12,
    "木琴": 13, "风琴": 19, "手风琴": 21, "尼龙吉他": 24, "钢弦吉他": 25,
    "清音电吉他": 27, "原声贝斯": 32, "电贝斯": 33, "小提琴": 40, "中提琴": 41,
    "大提琴": 42, "竖琴": 46, "弦乐合奏": 48, "人声哼唱": 53, "小号": 56,
    "长号": 57, "圆号": 60, "中音萨克斯": 65, "双簧管": 68, "单簧管": 71, "长笛": 73,
    "古筝": GUZHENG_PROGRAM,
}
PROGRAM_NAMES = {program: name for name, program in PROGRAMS.items()}


def note_programs(score: Score, program: int, *, original_timing: bool, preserve_programs: bool) -> dict[str, int]:
    if not preserve_programs:
        return {}
    notes = score.playback_notes if original_timing else score.melody
    if not original_timing:
        grid_ids = {note.id for note in score.grid.notes}
        notes = tuple(note for note in notes if note.id in grid_ids)
    return {note.id: program if note.program is None else note.program for note in notes}


def write_midi(
    score: Score, program: int, path: Path, *, original_timing: bool = True, preserve_programs: bool = False,
) -> None:
    midi = mido.MidiFile(type=0, ticks_per_beat=PPQ)
    track = midi.add_track()
    track.append(mido.MetaMessage("set_tempo", tempo=score.settings.tempo_us))
    track.append(mido.MetaMessage("time_signature", numerator=4, denominator=4))
    track.append(mido.MetaMessage("key_signature", key=KEYS[score.settings.tonic_pc]))
    programs = note_programs(score, program, original_timing=original_timing, preserve_programs=preserve_programs)
    channels = (0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15)
    program_channels = {}
    for index, preset in enumerate(dict.fromkeys(programs.values() or (program,))):
        channel = channels[min(index, len(channels) - 1)]
        program_channels[preset] = channel
        if index < len(channels):
            track.append(mido.Message("program_change", channel=channel, program=preset))
    if original_timing:
        tempo = score.settings.tempo_us
        notes = ((mido.second2tick(note.start_s, PPQ, tempo),
                  mido.second2tick(note.end_s, PPQ, tempo), note.midi, note.velocity, note.id)
                 for note in score.playback_notes)
    else:
        notes = ((note.start_tick, note.start_tick + note.duration_tick, note.midi, note.velocity, note.id)
                 for note in score.grid.notes)

    by_key = defaultdict(list)
    for start, end, pitch, velocity, note_id in notes:
        channel = program_channels[programs.get(note_id, program)]
        by_key[channel, pitch].append((round(start), round(end), velocity))
    events = []
    for (channel, pitch), intervals in by_key.items():
        starts = []
        for start, end, velocity in sorted(intervals, key=lambda interval: interval[0]):
            # A MIDI key can only be retriggered after its previous note-off.
            if starts and starts[-1][0] >= start:
                start = starts[-1][0] + 1
            starts.append((start, max(start + 1, end), velocity))
        for index, (start, end, velocity) in enumerate(starts):
            if index + 1 < len(starts):
                end = min(end, starts[index + 1][0])
            events.append((start, 1, pitch, channel, velocity))
            events.append((end, 0, pitch, channel, 0))
    previous = 0
    for tick, on, pitch, channel, velocity in sorted(events):
        track.append(mido.Message("note_on" if on else "note_off", channel=channel,
                                  note=pitch, velocity=velocity, time=tick - previous))
        previous = tick
    padding = 0 if original_timing else max(0, len(score.measures) * BAR - previous)
    track.append(mido.MetaMessage("end_of_track", time=padding))
    midi.save(path)


def export_score(
    score: Score, program: int, path: Path, *, midi: bool, overwrite: bool, preserve_programs: bool = False,
) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=".noteflow-", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        if midi:
            write_midi(score, program, temporary, preserve_programs=preserve_programs)
        else:
            temporary.write_text(to_text(score), encoding="utf-8", newline="\n")
        if overwrite:
            os.replace(temporary, path)
        elif os.name == "nt":
            os.rename(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
