"""Explicit musical intent, independent of the inference backend."""

from dataclasses import dataclass

from .media import native_track_index
from .separation import STEM_LABELS

MODES = ("melody", "polyphonic")
ENGINES = ("auto", "piano", "vocal", "multi", "basic")


@dataclass(frozen=True, slots=True)
class AnalysisOptions:
    target: str = "instrument"
    pitch_min: int = 36
    pitch_max: int = 96
    source: str = "auto"
    lead_mode: str = "auto"
    center_focus: bool = False
    mode: str = "melody"
    engine: str = "auto"
    dereverb: bool = False

    def __post_init__(self):
        if self.target not in ("instrument", "vocal"):
            raise ValueError("请选择乐器或人声主旋律。")
        if (self.source not in ("auto", "original", "separated", *STEM_LABELS)
                and native_track_index(self.source) is None):
            raise ValueError("请选择原曲或分离音轨。")
        if (type(self.pitch_min) is not int or type(self.pitch_max) is not int
                or not 21 <= self.pitch_min < self.pitch_max <= 108):
            raise ValueError("音域须在 MIDI 21–108 内，最低音应小于最高音。")
        if self.lead_mode not in ("auto", "balanced", "top"):
            raise ValueError("请选择有效的主旋律提取策略。")
        if type(self.center_focus) is not bool:
            raise ValueError("中置主旋律开关无效。")
        if self.mode not in MODES:
            raise ValueError("请选择有效的输出模式。")
        if self.engine not in ENGINES:
            raise ValueError("请选择有效的识别引擎。")
        if type(self.dereverb) is not bool:
            raise ValueError("消除混响开关无效。")

    @property
    def track(self) -> str:
        if self.source == "separated" or (self.source == "auto" and self.target == "vocal"):
            return "vocals" if self.target == "vocal" else "accompaniment"
        return "original" if self.source == "auto" else self.source


@dataclass(frozen=True, slots=True)
class UncertainRegion:
    start_s: float
    end_s: float
    reason: str
