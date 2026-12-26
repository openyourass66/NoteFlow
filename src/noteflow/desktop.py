"""NoteFlow desktop window and its single background job."""

import logging
import math
import os
import shutil
import sys
from dataclasses import dataclass, replace
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from threading import Event
from time import perf_counter
from uuid import uuid4

from PySide6.QtCore import QObject, QSettings, QSize, QStandardPaths, QThread, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QBrush, QColor
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QInputDialog, QListWidgetItem, QMainWindow, QMessageBox, QTableWidgetItem,
)

from .analysis import HEAVY_OVERLAP, AnalysisResult
from .options import AnalysisOptions
from .pipeline import run_pipeline
from .desktop_settings import Tools, edit_tools, load_tools
from .desktop_theme import COLORS, repolish
from .desktop_ui import build_interface, set_transport_paused
from .engines import ENGINE_LABELS
from .errors import NoteFlowError
from .export import AUTO_INSTRUMENT, GUZHENG_PROGRAM, PROGRAM_NAMES, PROGRAMS, export_score
from .instruments import choose_program
from .media import MAX_SECONDS, MEDIA_SUFFIXES, MediaInfo, decode_original, native_track_index, probe_tracks
from .process import Cancelled, check_cancelled
from .project import Project, load_project, save_project
from .notes import NoteEvent
from .score import Score, ScoreSettings, build_score, rekey
from .separation import MODEL_6S, ROFORMER_VOCAL_MODEL, STEM_LABELS, Stems, find_separator_model, select_best_track, separate
from .synthesis import render_preview
from .review import STATUS_TEXT
from .review_edit import apply_manual, load_report
from .review_service import prepare_audition, prepare_repairs, review_score
from .review_results_ui import ReviewReportDialog
from .review_ui import ReviewDialog, show_calibration
from .review_calibration import check_reviewer

LOG = logging.getLogger("noteflow")


@dataclass(frozen=True, slots=True)
class GeneratedScore:
    analysis: AnalysisResult
    score: Score
    from_vocals: bool = False
    notice: str = ""

    @property
    def overlap_fraction(self) -> float:
        overlap = self.analysis.candidate_overlap
        return _overlap_fraction(self.score) if overlap is None else overlap


def _overlap_fraction(score: Score) -> float:
    dropped = score.grid.overlap_drops
    return dropped / max(1, dropped + len(score.melody))


class Job(QObject):
    progress = Signal(str)
    finished = Signal()

    def __init__(self, operation, cancel):
        super().__init__()
        self.operation, self.cancel = operation, cancel
        self.outcome = None
        self.keep_cancelled_result = False

    @Slot()
    def run(self):
        start = perf_counter()
        try:
            result = self.operation(self.cancel, self.progress.emit)
            if not self.keep_cancelled_result:
                check_cancelled(self.cancel)
            outcome = (result, None)
        except (Cancelled, NoteFlowError) as error:
            outcome = (None, error)
        except Exception as error:
            LOG.error("Unexpected worker error: %s", type(error).__name__)
            outcome = (None, NoteFlowError("UNEXPECTED", "worker", "任务失败，请重试。"))
        LOG.info("Worker finished in %.2f s", perf_counter() - start)
        self.outcome = outcome
        self.finished.emit()


def cache_directory() -> Path:
    default = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
    location = Path(os.environ.get("NOTEFLOW_CACHE_DIR") or default or Path(gettempdir()) / "NoteFlow")
    location.mkdir(parents=True, exist_ok=True)
    return location.resolve()


class MainWindow(QMainWindow):
    def __init__(self, cache: Path, *, settings: QSettings | None = None, tools: Tools | None = None):
        super().__init__()
        self.settings = settings if settings is not None else QSettings()
        self.tools = tools or load_tools(self.settings)
        self.workspace = TemporaryDirectory(prefix="session-", dir=cache, ignore_cleanup_errors=True)
        self.workdir = Path(self.workspace.name)
        self.media = self.analysis = self.score = None
        self.stems: Stems | None = None
        self._stem_workspace = None
        self.native_tracks = ()
        self._project_workspace = self._loading_workspace = None
        self.project_path = None
        self.source_name = ""
        self._dirty = False
        self._edited_notes = None
        self._uncertain_rows: list[int] = []
        self._undo, self._redo = [], []
        self._analysis_vocals = False
        self._review_result = None
        self._review_dialog = None
        self._revision = 0
        self._thread = self._worker = self._cancel = self._callback = None
        self._pending_source = None
        self._auto_generate_after_split = False
        self._closing = False
        self._preview_path = self._player = self._playing = None
        self._auto_program = None
        self._playhead_ms = 0
        self._audio = QAudioOutput(self)
        self._audio.setVolume(0.65)
        self.setWindowTitle("NoteFlow")
        self.setAcceptDrops(True)
        self.resize(1220, 820)
        self.setMinimumSize(1000, 680)
        self._build_interface()
        self.score_view.note_clicked.connect(self._score_clicked)
        geometry = self.settings.value("window/geometry")
        if geometry:
            self.restoreGeometry(geometry)
        self.volume.setValue(self.settings.value("playback/volume", 65, int))
        self._load_recent()
        self._sync_controls()

    def _build_interface(self):
        build_interface(self)

    def _update_offset_limit(self):
        limit_ms = math.ceil(ScoreSettings(self.bpm.value()).tempo_us / 1000) - 1
        self.offset.setMaximum(limit_ms / 1000)

    def _sync_calibration_visibility(self):
        self.calibration_bar.setVisible(self.calibration_toggle.isChecked() and self.tabs.currentIndex() == 0)

    def _score_notes(self, score: Score | None = None) -> tuple[NoteEvent, ...]:
        target = self.score if score is None else score
        return target.playback_notes if target else ()

    def _preserve_programs(self, score: Score | None = None) -> bool:
        target = self.score if score is None else score
        return bool(
            target and target.polyphonic
            and self.instrument.currentText() == AUTO_INSTRUMENT
            and any(note.program is not None for note in target.playback_notes)
        )

    def _can_play_score(self):
        if not self._score_notes():
            return False
        return bool(self.tools.soundfont) or PROGRAMS.get(self.instrument.currentText()) == GUZHENG_PROGRAM

    def _sync_controls(self):
        busy, ready = self._thread is not None, self.score is not None
        has_media = self.media is not None
        media_ready = not busy and has_media
        export_ready = not busy and (ready or self.stems is not None or bool(self.native_tracks))
        self.pages.setCurrentWidget(self.editor_page if has_media else self.start_page)
        show_top = has_media or busy
        self.top_bar.setVisible(show_top)
        self.top_divider.setVisible(show_top)
        self.workflow_actions.setVisible(has_media)
        self.toolbar_spacer.setVisible(not has_media)
        self.start_import.setEnabled(not self._closing)
        self.start_open_project.setEnabled(not self._closing)
        self.start_settings.setEnabled(not busy)
        self.recent_list.setEnabled(not self._closing)
        self.open_button.setEnabled(not self._closing)
        self.settings_action.setEnabled(not busy)
        self.cloud_settings_action.setEnabled(not busy)
        has_review = self._review_result is not None
        self.review_button.setEnabled(ready and (bool(self.score.melody) or has_review) and not busy)
        self.review_button.setText("AI 帮查错音 · 有结果" if has_review else "AI 帮查错音…")
        self.review_button.setProperty("hasReview", has_review)
        repolish(self.review_button)
        self.review_button.setToolTip("继续查看上次 AI 查错结果" if has_review else "对照原曲和演奏，让云端模型帮你找出可能错的片段")
        self.review_report_action.setEnabled(self._review_result is not None and not busy)
        self.review_import_action.setEnabled(ready and not busy)
        selected = self.analysis_input.currentData()
        self.analysis_input.setProperty("prompt", media_ready and selected is None)
        repolish(self.analysis_input)
        self.score_view.set_media_available(has_media, track_selected=selected is not None, busy=busy)
        if has_media and selected is not None:
            pill = self.analysis_input.currentText()
            mode = self.output_mode.currentData()
            engine = self.engine_picker.currentData()
            tags = []
            if engine and engine != "auto":
                tags.append(ENGINE_LABELS.get(engine, engine))
            if mode == "polyphonic":
                tags.append("复调")
            if self.dereverb_check.isChecked():
                tags.append("去混响")
            if tags:
                pill += " · " + " / ".join(tags)
            self.source_pill.setText(pill)
            self.source_pill.show()
        else:
            self.source_pill.hide()
        self.source_pill.setEnabled(media_ready)
        self.tune_toggle.setEnabled(has_media)
        self.generate_button.setText("重新生成简谱" if ready else "生成简谱")
        self.generate_button.setToolTip(
            "按所选声音重新识别主旋律 · Ctrl+G" if ready else "按所选声音识别主旋律 · Ctrl+G"
        )
        self.generate_button.setEnabled(media_ready and selected is not None)
        self.preview_track_button.setEnabled(media_ready and selected is not None)
        self.open_project_button.setEnabled(not self._closing)
        self.save_button.setEnabled(media_ready)
        self.save_as_action.setEnabled(media_ready)
        self.close_project_action.setEnabled(media_ready)
        self.analysis_input.setEnabled(media_ready)
        self.output_mode.setEnabled(media_ready)
        self.engine_picker.setEnabled(media_ready)
        self.pitch_range.setEnabled(media_ready)
        self.dereverb_check.setEnabled(media_ready)
        self.recent_menu.menuAction().setEnabled(not self._closing)
        self.note_table.setEnabled(ready and not busy)
        has_selection = bool(self._selected_rows())
        self.add_note_button.setEnabled(ready and not busy)
        for control in (self.delete_note_button, self.lower_button, self.higher_button,
                        self.down_octave_button, self.up_octave_button, self.play_from_note_button):
            control.setEnabled(ready and not busy and has_selection)
        has_uncertain = bool(self._uncertain_rows)
        self.next_uncertain_button.setVisible(ready and has_uncertain)
        self.next_uncertain_button.setEnabled(ready and not busy and has_uncertain)
        self.undo_button.setEnabled(bool(self._undo) and not busy)
        self.redo_button.setEnabled(bool(self._redo) and not busy)
        self.export_button.setEnabled(export_ready)
        self.audio_export_action.setEnabled(export_ready)
        self.original_button.setEnabled(not busy and self.media is not None)
        needs_split = not self.native_tracks and (self.stems is None or self.stems.other is None)
        self.separate_button.setEnabled(media_ready and needs_split)
        self.separate_button.setVisible(needs_split)
        self.cancel_button.setEnabled(busy and not self._cancel.is_set())
        self.cancel_button.setVisible(busy)
        for control in (self.bpm, self.offset, self.key, self.calibration_toggle, self.apply_button,
                        self.instrument, self.play_button, self.txt_action, self.midi_action,
                        self.zoom_in_button, self.zoom_out_button):
            control.setEnabled(ready and not busy)
        self.stop_button.setEnabled(self._player is not None)
        self.pause_button.setEnabled(self._player is not None or media_ready)
        if self._player is None:
            set_transport_paused(self.pause_button, False, stopped=True)
        self.timeline.setEnabled(self._player is not None)
        for button in self.track_buttons:
            button.setChecked(button.text() == self._playing)
        custom_playing = self._player is not None and self._playing not in (self.original_button.text(), "演奏", None)
        self.playing_badge.setVisible(custom_playing)
        if custom_playing:
            self.playing_badge.setText(f"试听：{self._playing}")
        if ready and not self._score_notes():
            self.play_button.setEnabled(False)
        self.progress.setVisible(busy)
        self._sync_calibration_visibility()

    def _status(self, text, *, level="info"):
        self.status.setText(text)
        if self.status.property("level") != level:
            self.status.setProperty("level", level)
            repolish(self.status)
        if self._review_dialog is not None:
            self._review_dialog.set_status(text)

    @Slot(str)
    def _job_progress(self, text):
        if self._cancel and not self._cancel.is_set():
            self._status(text)

    def _start(self, label, operation, callback, *, keep_cancelled=False):
        if self._thread is not None:
            return
        self._cancel = Event()
        self._callback = callback
        self._thread = QThread(self)
        self._worker = Job(operation, self._cancel)
        self._worker.keep_cancelled_result = keep_cancelled
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._job_progress)
        self._worker.finished.connect(self._thread.quit)
        self._thread.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._finish_job)
        LOG.info("%s", label)
        self._status(label)
        self._sync_controls()
        self._thread.start()

    @Slot()
    def _finish_job(self):
        # QThread emits finished before its native thread-local cleanup is complete.
        self._thread.wait()
        cancelled = self._cancel.is_set()
        callback = self._callback
        keep_cancelled = self._worker.keep_cancelled_result
        value, error = self._worker.outcome or (None, NoteFlowError("UNEXPECTED", "worker", "后台任务中断。"))
        self._thread.deleteLater()
        self._thread = self._worker = self._cancel = self._callback = None
        if self._review_dialog is not None:
            self._review_dialog.set_busy(False)
            if self._closing or self._pending_source is not None:
                self._review_dialog.reject()
        if (cancelled or error or self._pending_source is not None or self._closing) and self._loading_workspace:
            self._loading_workspace.cleanup()
            self._loading_workspace = None
        if self.stems is None and (cancelled or error):
            self._clear_stems()
        if self._closing:
            self.close()
            return
        if self._pending_source is not None:
            path, self._pending_source = self._pending_source, None
            self.open_source(path)
            return
        if (cancelled and not (keep_cancelled and value is not None)) or isinstance(error, Cancelled):
            self._auto_generate_after_split = False
            self._remove_preview()
            self._status("分轨已取消，可在「微调」中选原曲或重试。" if callback == self._tracks_ready
                         else "任务已取消，可以重试。", level="warning")
        elif error:
            auto_fallback = self._auto_generate_after_split and callback == self._tracks_ready
            self._auto_generate_after_split = False
            self._remove_preview()
            LOG.warning("%s %s", error.stage, error.code)
            if auto_fallback:
                self._select_track("original")
                self._status(f"{error} 已自动改用原曲生成简谱…", level="warning")
                self.generate()
                return
            self._status(f"{error} 可在「微调」中选原曲或重试。" if callback == self._tracks_ready else str(error), level="error")
        else:
            callback(value)
        self._sync_controls()

    def cancel_job(self):
        if self._cancel is not None:
            self._cancel.set()
            self._status("正在取消，等待当前阶段结束…")
            self._sync_controls()

    def configure_tools(self):
        tools = edit_tools(self, self.settings, self.tools)
        if tools != self.tools:
            self.tools = tools
            self._auto_program = None

    def configure_review(self):
        if ReviewDialog(self, self.settings).exec():
            self._status("云端模型配置已保存到本机。")

    def review_audio(self):
        if self._review_result is not None:
            self.show_review_report()
        else:
            self._start_audio_review()

    def _start_audio_review(self):
        if self.score is None or not self.score.melody or self.analysis is None or self._thread is not None:
            return
        dialog = ReviewDialog(self._review_dialog or self, self.settings, self.analysis.duration_s)
        if not dialog.exec():
            return
        request = dialog.request
        if request is None:
            self._status("云端模型配置已保存到本机。")
            return
        if self._review_dialog is not None:
            self._review_dialog.reject()
        self._stop_player()
        analysis, score, tools = self.analysis, self.score, self.tools
        folder = self.workdir / f"review-{uuid4().hex}"
        if request.calibration:
            def calibrate(cancel, progress):
                return check_reviewer(tools, request.config, folder, send=True, retain_artifacts=False,
                                      cancel=cancel, progress=progress)
            def calibrated(report):
                label = {"passed": "通过", "failed": "未通过", "cancelled": "已取消", "error": "出错"}.get(report["status"], "未完成")
                self._status(f"复核能力检查结束，共请求 {report['calls']} 次；结果：{label}。")
                show_calibration(self, report)
            self._start("正在准备已知旋律检查…", calibrate, calibrated, keep_cancelled=True)
            return
        stem = self._review_stem()

        def operation(cancel, progress):
            return review_score(analysis, score, tools, request.config, folder, limits=request.limits,
                                start_s=request.start_s, end_s=request.end_s, stem=stem,
                                cancel=cancel, progress=progress)

        def finished(result):
            has_feedback = any(e["stage"] == "assess" for e in result.events)
            if not has_feedback and self._review_result is not None:
                self.show_review_report()
                failure = next((e["summary"] for e in reversed(result.events) if e["stage"] == "error"),
                               STATUS_TEXT[result.status])
                self._status(f"{failure} 已保留上次复核记录。")
                return
            self._review_result = result
            if result.notes != score.melody:
                self._apply_notes(result.notes)
            self._status(f"{STATUS_TEXT[result.status]}；请求 {result.calls} 次，采用 {result.accepted} 轮修改。")
            self._sync_controls()
            self.show_review_report()

        self._start("正在准备音频复核…", operation, finished, keep_cancelled=True)

    def show_review_report(self):
        if (self._review_result is None or self.score is None or self._thread is not None
                or self._review_dialog is not None or self._closing):
            return
        self._stop_player()
        self._sync_controls()
        dialog = ReviewReportDialog(self, self._review_result, self.score.melody)
        self._review_dialog = dialog
        dialog.output.setVolume(self._audio.volume())
        dialog.prepare_requested.connect(self._prepare_review_candidates)
        dialog.audition_requested.connect(self._preview_review_candidate)
        dialog.apply_requested.connect(self._apply_review_candidate)
        dialog.locate_requested.connect(self._locate_review_issue)
        dialog.cancel_requested.connect(self.cancel_job)
        dialog.restart_requested.connect(self._start_audio_review)

        def closed():
            self._review_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(closed)
        dialog.open()

    def _locate_review_issue(self, issue):
        self._review_dialog.accept()
        self.tabs.setCurrentIndex(1)
        notes = self.score.melody
        if notes:
            note = next((n for n in notes if n.end_s > issue.start_s and n.start_s < issue.end_s),
                        min(notes, key=lambda n: abs(n.start_s - issue.start_s)))
            self._select_note(note.id)
            self.note_table.scrollToItem(self.note_table.item(self.note_table.currentRow(), 0))
        self._status(f"已定位 {issue.start_s:.2f}–{issue.end_s:.2f} 秒。")

    def _review_stem(self):
        return self.stems.tracks().get(self.analysis.options.track) if self.stems else None

    def _default_dir(self, key: str, fallback: Path | None = None) -> str:
        saved = self.settings.value(f"paths/{key}", "", str)
        if saved and Path(saved).is_dir():
            return saved
        if fallback is not None and fallback.is_dir():
            return str(fallback)
        return ""

    def _remember_dir(self, key: str, path: Path) -> None:
        folder = path if path.is_dir() else path.parent
        if folder.is_dir():
            self.settings.setValue(f"paths/{key}", str(folder.resolve()))

    def choose_review_report(self):
        if self.score is None or self._thread is not None:
            return
        selected, _ = QFileDialog.getOpenFileName(
            self, "导入对应乐谱的复核记录", self._default_dir("report"), "JSON (*.json)"
        )
        if not selected:
            return
        self._remember_dir("report", Path(selected))
        try:
            self._review_result = load_report(Path(selected), self.score.melody, self.analysis.duration_s)
        except ValueError as error:
            self._status(str(error), level="error")
            return
        self._sync_controls()
        self.show_review_report()

    def _prepare_review_candidates(self):
        dialog = self._review_dialog
        if not dialog.issues or self._thread is not None:
            return
        issues = dialog.issues
        analysis, score, tools, result = self.analysis, self.score, self.tools, self._review_result
        stem = self._review_stem()
        folder = self.workdir / f"repair-{uuid4().hex}"
        def operation(cancel, progress):
            return prepare_repairs(analysis, score, tools, folder, issues, start_s=result.start_s,
                                   end_s=result.end_s, stem=stem, cancel=cancel, progress=progress)
        def finished(plan):
            events = tuple({"round": result.rounds, "stage": "repair", **item} for item in plan.diagnostics)
            updated = replace(result, notes=score.melody, candidates=plan.candidates,
                              status="candidates" if plan.candidates else "unsupported", events=(*result.events, *events))
            self._review_result = updated
            dialog.set_result(updated)
            if not plan.candidates:
                self._status("未找到有音频证据的候选，可在详情中定位音符。")
        dialog.set_busy(True)
        self._start("正在重建复核疑点片段…", operation, finished)

    def _preview_review_candidate(self, candidate, track):
        dialog = self._review_dialog
        if self._thread is not None:
            return
        analysis, score, tools = self.analysis, self.score, self.tools
        folder = self.workdir / f"audition-{uuid4().hex}"
        def operation(cancel, progress):
            return prepare_audition(analysis, score, candidate, tools, folder, cancel=cancel)
        dialog.set_busy(True)
        self._start("正在准备对照试听…", operation, lambda value: dialog.play_audition(value, track))

    def _apply_review_candidate(self, candidate):
        try:
            updated = apply_manual(self._review_result, candidate, self.score.melody, self.analysis.duration_s)
        except ValueError as error:
            self._status(str(error))
            return
        self._apply_notes(updated.notes)
        self._review_result = updated
        if self._review_dialog is not None:
            self._review_dialog.accept()
        self._status("候选已应用，可用 Ctrl+Z 撤销。")

    def choose_source(self):
        patterns = " ".join(f"*{suffix}" for suffix in MEDIA_SUFFIXES)
        selected, _ = QFileDialog.getOpenFileName(
            self, "选择本地媒体", self._default_dir("media"), f"媒体文件 ({patterns})"
        )
        if selected:
            chosen = Path(selected)
            self._remember_dir("media", chosen)
            self.open_source(chosen)

    def _set_drop_highlight(self, active: bool):
        if hasattr(self, "drop_zone") and self.drop_zone.property("dragging") != active:
            self.drop_zone.setProperty("dragging", active)
            repolish(self.drop_zone)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and not self._closing:
            path = Path(urls[0].toLocalFile())
            if path.is_file() and path.suffix.lower() in (*MEDIA_SUFFIXES, ".noteflow"):
                self._set_drop_highlight(True)
                event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._set_drop_highlight(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drop_highlight(False)
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and not self._closing:
            event.acceptProposedAction()
            self.open_source(Path(urls[0].toLocalFile()))

    def open_source(self, source: Path):
        source = Path(source)
        if self._thread is not None:
            if not self._confirm_discard():
                return
            self._pending_source = source
            self.cancel_job()
            return
        if not self._confirm_discard(lambda: self.open_source(source)):
            return
        if source.suffix.lower() == ".noteflow":
            self._open_project(source)
            return
        self._stop_player()
        ffprobe = self.tools.ffprobe
        self._start(
            "正在读取音频…",
            lambda cancel, _: probe_tracks(source, ffprobe, cancel=cancel),
            lambda tracks: self._imported(tracks, auto_generate=False),
        )

    def _select_track(self, track_key: str):
        index = self.analysis_input.findData(track_key)
        if index >= 0:
            self.analysis_input.blockSignals(True)
            self.analysis_input.setCurrentIndex(index)
            self.analysis_input.blockSignals(False)

    def _imported(self, tracks, *, auto_generate=False):
        self._clear_session()
        self.media, *native_tracks = tracks
        self.native_tracks = tuple(native_tracks)
        self.source_name = self.media.path.name
        self._update_title()
        self._show_media(self.media.duration_s)
        self._refresh_tracks()
        if self.native_tracks:
            self._select_track("original")
            if auto_generate:
                self._status(f"发现 {len(tracks)} 条音轨，正在自动为音轨 1 生成简谱…")
                self.generate()
            else:
                self.tune_toggle.setChecked(True)
                self._status(f"发现 {len(tracks)} 条音轨，请在右侧选择音轨并点击「生成简谱」。")
        elif self.tools.demucs_python:
            self.separate_tracks(auto_generate=auto_generate)
        else:
            self._select_track("original")
            if auto_generate:
                self._status("正在自动识别主旋律并生成简谱…")
                self.generate()
            else:
                self.tune_toggle.setChecked(True)
                self._status("已导入原曲，请在右侧确认音轨后点击「生成简谱」。")

    def _refresh_tracks(self, selected=None):
        picker = self.analysis_input
        picker.blockSignals(True)
        picker.clear()
        picker.addItem("选择音轨")
        original_label = "音轨 1" if self.native_tracks else "原曲"
        self.original_button.setText(original_label)
        self.original_button.setAccessibleName(f"播放{original_label}")
        self.original_button.setToolTip(self.original_button.accessibleName())
        picker.addItem(original_label, "original")
        for index, track in enumerate(self.native_tracks, 2):
            picker.addItem(f"音轨 {index}", f"native-{index}")
            detail = f"{track.duration_s:.2f} 秒" if track.duration_s is not None else "时长待确认"
            picker.setItemData(picker.count() - 1, detail, Qt.ItemDataRole.ToolTipRole)
        for name in self.stems.tracks() if self.stems else ():
            picker.addItem(STEM_LABELS[name], name)
        picker.setCurrentIndex(max(0, picker.findData(selected)))
        picker.blockSignals(False)

    def _track_changed(self):
        if self.project_path is not None:
            self._mark_dirty()
        self._sync_controls()

    def _output_mode_changed(self):
        if self.output_mode.currentData() == "polyphonic" and self.pitch_range.currentData() != (36, 96):
            self.pitch_range.blockSignals(True)
            self.pitch_range.setCurrentIndex(0)
            self.pitch_range.blockSignals(False)
            if self.media is not None:
                self._status("已切换为完整和弦伴奏，声音高低已自动恢复为「自动」以保留低音声部。")
        self._sync_controls()

    def _pitch_range_changed(self):
        if (self.media is not None and self.output_mode.currentData() == "polyphonic"
                and self.pitch_range.currentData() != (36, 96)):
            self._status("当前为完整和弦伴奏模式，过滤音域可能会裁掉部分和弦或低音。")
        self._sync_controls()

    def _show_media(self, duration):
        length = f"{duration:.2f} 秒" if duration is not None else "时长待解码确认"
        self.source_label.setText(f"源音轨 · {length}")
        self.source_label.setToolTip(self.source_name)
        self.source_label.show()
        self.score_view.set_media_available(True)

    def generate(self):
        selected = self.analysis_input.currentData()
        if self.media is None or self._thread is not None or selected is None:
            return
        self._stop_player()
        if self._edited_notes is not None and QMessageBox.question(
            self, "重新识别", "重新识别将替换手动修正的音符，继续？"
        ) != QMessageBox.StandardButton.Yes:
            return
        media, tools, workdir, existing_stems = self.media, self.tools, self.workdir, self.stems
        native_tracks = self.native_tracks
        mode = self.output_mode.currentData() or "melody"
        engine = self.engine_picker.currentData() or "auto"
        minimum, maximum = self.pitch_range.currentData()
        if selected == "bass" and minimum == 36:
            minimum = 21
        if engine == "piano" and (minimum, maximum) == (36, 96):
            minimum, maximum = 21, 108
        if engine == "vocal":
            vocal = True
        elif engine in ("piano", "multi"):
            vocal = False
        else:
            vocal = selected == "vocals" or (selected == "original" and self.analysis is not None
                                             and self._analysis_vocals and self._review_stem() is None)
        options = AnalysisOptions("vocal" if vocal else "instrument", minimum, maximum, selected,
                                  mode=mode, engine=engine, dereverb=self.dereverb_check.isChecked())
        self._revision += 1
        revision = self._revision
        inference_python = tools.pitch_python

        def generate(cancel, progress):
            result = run_pipeline(media, options, ffmpeg=tools.ffmpeg, native_tracks=native_tracks,
                                  pitch_python=tools.pitch_python, inference_python=inference_python,
                                  stems=existing_stems, workdir=workdir, cancel=cancel, progress=progress)
            analysis = result.analysis
            progress("正在生成简谱…")
            score = build_score(analysis.notes, ScoreSettings(analysis.beat.bpm, analysis.beat.first_beat_s),
                                revision, polyphonic=options.mode == "polyphonic")
            notice = f" 有 {len(analysis.uncertain)} 处软件不太确定，可在「音符编辑」里点「跳到拿不准的音」对照听一下。" if analysis.uncertain else ""
            return GeneratedScore(analysis, score, options.target == "vocal", notice)

        self._start("正在生成简谱…", generate, self._generated)

    def _generated(self, result: GeneratedScore):
        self._review_result = None
        self._auto_program = None
        self.analysis = result.analysis
        self._edited_notes = None
        self._undo.clear()
        self._redo.clear()
        self._analysis_vocals = result.from_vocals
        self._show_media(self.analysis.duration_s)
        self._publish_score(result.score, calibrated=self.analysis.beat.reliable, notice=result.notice,
                            overlap=result.overlap_fraction)
        self._mark_dirty()

    def _publish_score(self, score, *, calibrated=True, notice="", overlap=None):
        if self.score is None or self.score.playback_notes != score.playback_notes:
            self._auto_program = None
        self.score = score
        index = self.analysis_input.findData(self.analysis.options.track) if self.analysis else -1
        source = self.analysis_input.itemText(index) if index >= 0 else "原曲"
        title = self.project_path.stem if self.project_path else Path(self.source_name).stem
        self.score_view.set_header(title, source)
        self.score_view.set_score(score)
        self._refresh_editor()
        self.bpm.setValue(score.settings.bpm)
        self.offset.setValue(score.settings.first_beat_s)
        self.key.setCurrentIndex(score.settings.tonic_pc)
        engine_tag = ""
        if self.analysis and self.analysis.engine:
            engine_tag = f"（{ENGINE_LABELS.get(self.analysis.engine, self.analysis.engine)}）"
        if score.polyphonic:
            message = f"{source}复调{engine_tag}，简谱 {len(score.measures)} 小节（演奏保留 {len(score.playback_notes)} 个音符）。"
        else:
            message = f"{source}简谱{engine_tag}，{len(score.measures)} 小节，{len(score.grid.notes)} 个音符。"
        warn = False
        if not calibrated:
            message += " 没太听清节拍，暂时按中等速度（120）排谱，不影响播放。"
            warn = True
        if not score.polyphonic and (_overlap_fraction(score) if overlap is None else overlap) > HEAVY_OVERLAP:
            message += " 同时响的声音较多，可能混进了伴奏；可在右侧试着选「只要高音」或换一条音轨。"
            warn = True
        if notice:
            warn = True
        self._status(message + notice, level="warning" if warn else "success")

    def apply_calibration(self):
        if self.score is None or self._thread is not None:
            return
        self._stop_player()
        previous = self.score
        notes = self.analysis.notes if self._edited_notes is None else self._edited_notes
        settings = ScoreSettings(self.bpm.value(), self.offset.value(), self.key.currentIndex())
        polyphonic = previous.polyphonic
        self._revision += 1
        revision = self._revision

        def rebuild(_cancel, _progress):
            if (settings.bpm, settings.first_beat_s) == (previous.settings.bpm, previous.settings.first_beat_s):
                return rekey(previous, settings.tonic_pc, revision)
            return build_score(notes, settings, revision, polyphonic=polyphonic)

        self._start("正在应用校准…", rebuild, self._calibrated)

    def play_original(self):
        if self.media is None or self._thread is not None:
            return
        self._play_media(self.media, self.original_button.text())

    def _play_media(self, media, label):
        self._stop_player(keep_playhead_ui=True)
        ffmpeg = self.tools.ffmpeg
        target = self.workdir / f"original-{uuid4().hex}.wav"
        self._preview_path = target
        self._start(f"正在准备{label}…", lambda cancel, _: decode_original(media, target, ffmpeg, cancel),
                    lambda path: self._play_rendered(path, label))

    def separate_tracks(self, _checked=False, *, auto_generate=False):
        if (self.media is None or self.native_tracks or self._thread is not None
                or (self.stems is not None and self.stems.other is not None)):
            return
        if not self.tools.demucs_python:
            self._status("请先在工具设置中选择已安装 Demucs 的 Python。")
            return
        destination = self._prepare_stems()
        if destination is None:
            self._status("无法创建分轨工作目录，请检查缓存目录和磁盘空间。")
            return
        self._stop_player()
        self._auto_generate_after_split = auto_generate
        media, tools = self.media, self.tools
        suffix = "，完成后自动生成简谱…" if auto_generate else "…"
        roformer = find_separator_model(ROFORMER_VOCAL_MODEL) is not None
        if tools.demucs_model == MODEL_6S:
            label = f"正在高精度分离人声与乐器（6 轨）{suffix}" if roformer else f"正在智能分离人声与乐器（6 轨）{suffix}"
        else:
            label = f"正在高精度分离人声与伴奏{suffix}" if roformer else f"正在智能分离人声与伴奏{suffix}"
        self._start(label,
                    lambda cancel, _: separate(media, destination, python=tools.demucs_python,
                                               ffmpeg=tools.ffmpeg, cancel=cancel, full=True,
                                               model=tools.demucs_model),
                    self._tracks_ready)

    def _prepare_stems(self) -> Path | None:
        try:
            if self._stem_workspace is None:
                self._stem_workspace = TemporaryDirectory(prefix="tracks-", dir=self.workdir, ignore_cleanup_errors=True)
        except OSError:
            return None
        return Path(self._stem_workspace.name) / f"stems-{uuid4().hex}"

    def _tracks_ready(self, stems):
        auto_generate = self._auto_generate_after_split
        self._auto_generate_after_split = False
        if self.stems is not None:
            stems = replace(stems, vocals=self.stems.vocals, accompaniment=self.stems.accompaniment)
        self.stems = stems
        best = select_best_track(stems)
        current = self.analysis_input.currentData()
        chosen = best if auto_generate or current is None else current
        self._refresh_tracks(chosen)
        self._mark_dirty()
        if auto_generate:
            label = STEM_LABELS.get(chosen, "原曲")
            self._status(f"已自动选定「{label}」作为主旋律，正在生成简谱…")
            self.generate()
        else:
            self.tune_toggle.setChecked(True)
            self._status("分轨已就绪，请先试听并选择音轨，再点击「生成简谱」。", level="success")

    def _clear_stems(self):
        self.stems = None
        if self._stem_workspace is not None:
            self._stem_workspace.cleanup()
            self._stem_workspace = None

    def play_selected_track(self):
        selected = self.analysis_input.currentData()
        if selected is None or self._thread is not None:
            return
        if selected == "original":
            self.play_original()
            return
        label = self.analysis_input.currentText()
        native_index = native_track_index(selected)
        if native_index is not None:
            self._play_media(self.native_tracks[native_index], label)
            return
        self._stop_player(keep_playhead_ui=True)
        self._play_rendered(self.stems.tracks()[selected], label)
        self._sync_controls()

    def _instrument_task(self):
        name = self.instrument.currentText()
        preserve = self._preserve_programs(self.score)
        selected = (0, True) if preserve else (self._auto_program if name == AUTO_INSTRUMENT else (PROGRAMS[name], True))
        score, tools, workdir = self.score, self.tools, self.workdir
        media = self.analysis.media if self.analysis is not None else self.media
        stem = self._review_stem() if self.analysis is not None else None
        if stem is not None:
            media = MediaInfo(stem, 0, "pcm_s16le", "wav")

        def resolve(cancel, progress):
            if selected is not None:
                return selected
            if not tools.soundfont or score is None or not score.playback_notes:
                return 0, False
            progress("正在匹配旋律音色…")
            return choose_program(media, score.playback_notes, Path(tools.soundfont).resolve(),
                                  tools.ffmpeg, tools.fluidsynth, workdir, cancel)

        return resolve

    def _remember_auto_program(self, choice):
        if self.instrument.currentText() == AUTO_INSTRUMENT and self.tools.soundfont and not self._preserve_programs():
            self._auto_program = choice

    def play(self, *, original_timing=True):
        if self.score is None or self._thread is not None:
            return
        self._stop_player(keep_playhead_ui=True)
        if not self.tools.soundfont and PROGRAMS.get(self.instrument.currentText()) != GUZHENG_PROGRAM:
            self._status("请在工具设置中选择包含所需乐器的 SF2 音源。", level="warning")
            self._sync_controls()
            return
        preserve = self._preserve_programs(self.score)
        score, resolve = self.score, self._instrument_task()
        synth, soundfont = self.tools.fluidsynth, Path(self.tools.soundfont).resolve()
        target = self.workdir / f"preview-{uuid4().hex}.wav"
        self._preview_path = target
        def render(cancel, progress):
            choice = resolve(cancel, progress)
            progress("正在渲染演奏…")
            return render_preview(score, choice[0], soundfont, target, synth, cancel,
                                  original_timing=original_timing, preserve_programs=preserve), choice

        def play_render(value):
            path, choice = value
            self._remember_auto_program(choice)
            program, matched = choice
            if preserve:
                distinct = len({n.program for n in score.playback_notes if n.program is not None})
                name = "多乐器（保留原音色）" if distinct > 1 else PROGRAM_NAMES.get(
                    next((n.program for n in score.playback_notes if n.program is not None), program),
                    f"MIDI {program}",
                )
            else:
                name = PROGRAM_NAMES.get(program, f"MIDI {program}")
                if self.instrument.currentText() == AUTO_INSTRUMENT:
                    name += "（自动匹配）" if matched else "（默认音色）"
            self._play_rendered(path, "演奏", detail=f" · {name}")

        self._start("正在准备演奏…", render, play_render)

    def _play_rendered(self, path, label, *, detail=""):
        player = QMediaPlayer(self)
        self._player = player
        self._playing = label
        player.setAudioOutput(self._audio)
        player.setPlaybackRate((0.5, 0.75, 1, 1.25, 1.5)[self.rate.currentIndex()])
        player.durationChanged.connect(lambda duration: self.timeline.setRange(0, duration) if self._player is player else None)
        resume_at = self._playhead_ms
        resumed = False
        def resume(state):
            nonlocal resumed
            if not resumed and self._player is player and state == QMediaPlayer.MediaStatus.LoadedMedia:
                resumed = True
                player.setPosition(min(resume_at, max(0, player.duration() - 1)))
        player.mediaStatusChanged.connect(resume)
        player.positionChanged.connect(lambda position: self._position_changed(position) if self._player is player else None)
        player.playbackStateChanged.connect(lambda state: set_transport_paused(
            self.pause_button, state == QMediaPlayer.PlaybackState.PausedState) if self._player is player else None)
        player.errorOccurred.connect(lambda _code, _detail: self._playback_done(player, failed=True))
        player.mediaStatusChanged.connect(lambda state: self._playback_done(player) if state == QMediaPlayer.MediaStatus.EndOfMedia else None)
        self._status(f"正在播放{label}{detail}…")
        player.setSource(QUrl.fromLocalFile(str(path)))
        if self._player is player:
            player.play()

    def _playback_done(self, player, *, failed=False):
        if self._player is not player:
            return
        self._stop_player()
        self._playhead_ms = 0
        self._status("播放失败，请检查系统音频输出后重试。" if failed else "播放结束。")
        self._sync_controls()

    def stop_playback(self):
        self._stop_player()
        self._playhead_ms = 0
        self._status("已停止播放。")
        self._sync_controls()

    def _change_instrument(self):
        if self.media is not None:
            self._mark_dirty()
        if self._playing == "演奏":
            self.play()

    def _stop_player(self, *, keep_playhead_ui=False):
        player, self._player = self._player, None
        self._playing = None
        if not keep_playhead_ui:
            self.timeline.setValue(0)
            self.time_label.setText("00:00 / 00:00")
        set_transport_paused(self.pause_button, False, stopped=True)
        self.score_view.set_active_note(None)
        if player is not None:
            player.stop()
            player.setSource(QUrl())
            player.setAudioOutput(None)
            player.deleteLater()
        self._remove_preview()

    def _remove_preview(self):
        path, self._preview_path = self._preview_path, None
        if path is not None:
            self._delete_preview(path)

    @staticmethod
    def _delete_preview(path, attempts=2):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            if attempts:
                QTimer.singleShot(150, lambda: MainWindow._delete_preview(path, attempts - 1))

    def export(self, midi):
        if self.score is None or self._thread is not None:
            return
        suffix = ".mid" if midi else ".txt"
        default_dir = self._default_dir("export", self.project_path.parent if self.project_path else self.media.path.parent)
        default_name = str(Path(default_dir) / (Path(self.source_name).stem + suffix)) if default_dir else (Path(self.source_name).stem + suffix)
        destination, _ = QFileDialog.getSaveFileName(
            self, "导出 MIDI" if midi else "导出简谱文本", default_name,
            "MIDI (*.mid *.midi)" if midi else "文本 (*.txt)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not destination:
            return
        self._remember_dir("export", Path(destination))
        path = Path(destination)
        extensions = {".mid", ".midi"} if midi else {".txt"}
        if path.suffix.lower() not in extensions:
            path = Path(str(path) + suffix)
        overwrite = path.exists()
        if overwrite and QMessageBox.question(self, "覆盖文件", f"覆盖 {path.name}？") != QMessageBox.StandardButton.Yes:
            return
        preserve = self._preserve_programs(self.score)
        score, resolve = self.score, self._instrument_task()

        def write(cancel, progress):
            choice = resolve(cancel, progress) if midi else None
            check_cancelled(cancel)
            try:
                export_score(score, choice[0] if choice else 0, path, midi=midi, overwrite=overwrite,
                             preserve_programs=preserve)
            except OSError as exc:
                raise NoteFlowError("EXPORT_FAILED", "export", "导出失败，请检查写入权限或选择新的文件名。") from exc
            return choice

        def written(choice):
            if choice is not None:
                self._remember_auto_program(choice)
            self._status(f"已导出 {path.name}。")

        if midi:
            self._start("正在导出 MIDI…", write, written)
        else:
            try:
                write(None, None)
            except NoteFlowError as error:
                self._status(str(error))
            else:
                written(None)

    def _update_title(self):
        stem = self.project_path.stem if self.project_path else Path(self.source_name).stem
        if hasattr(self, "doc_title"):
            self.doc_title.setText((stem + (" · 未保存" if self._dirty else "")) if stem else "未打开文件")
        title = (stem + (" · 未保存" if self._dirty else "") + " — ") if stem else ""
        self.setWindowTitle(title + "NoteFlow")

    def _mark_dirty(self):
        self._dirty = True
        self._update_title()

    def _confirm_discard(self, continuation=None):
        if self._thread is not None:
            return QMessageBox.question(
                self, "中断当前任务", "后台任务正在运行，打开新文件将取消当前任务，继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) == QMessageBox.StandardButton.Yes
        if not self._dirty:
            return True
        answer = QMessageBox.question(
            self, "保存项目", "当前项目有未保存的内容。是否保存后继续？",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Save:
            self.save_project(after=continuation)
        return answer == QMessageBox.StandardButton.Discard

    def _clear_session(self):
        if self._review_dialog is not None:
            self._review_dialog.reject()
        self._stop_player()
        self._playhead_ms = 0
        self._clear_stems()
        if self._project_workspace:
            self._project_workspace.cleanup()
            self._project_workspace = None
        self.media = self.analysis = self.score = self.project_path = None
        self.native_tracks = ()
        self._auto_program = None
        self.instrument.setCurrentText(AUTO_INSTRUMENT)
        self._review_result = None
        self._edited_notes = None
        self._undo.clear()
        self._redo.clear()
        self._dirty = self._analysis_vocals = False
        self._refresh_tracks()
        self.output_mode.setCurrentIndex(0)
        self.engine_picker.setCurrentIndex(0)
        self.dereverb_check.setChecked(False)
        while self.pitch_range.count() > 3:
            self.pitch_range.removeItem(3)
        self.pitch_range.setCurrentIndex(0)
        self.source_label.hide()
        self.calibration_toggle.setChecked(False)
        self.tune_toggle.setChecked(False)
        self.tabs.setCurrentIndex(0)
        self.score_view.set_header("", "")
        self.score_view.set_uncertain_notes(())
        self.score_view.set_media_available(False)
        self.score_view.set_score(None)
        self._refresh_editor()

    def close_project(self):
        if self.media is None or self._thread is not None:
            return
        if not self._confirm_discard(self.close_project):
            return
        self._clear_session()
        self.source_name = ""
        self._update_title()
        self._status("")
        self._sync_controls()

    def clear_recent(self):
        self.settings.setValue("projects/recent", [])
        self._load_recent()

    def _load_recent(self):
        paths = self.settings.value("projects/recent", [], list)
        menu = self.recent_menu
        menu.clear()
        metrics = menu.fontMetrics()
        self.recent_list.clear()
        for recent in map(Path, paths[:8]):
            exists = recent.exists()
            name = metrics.elidedText(recent.stem, Qt.TextElideMode.ElideMiddle, 360).replace("&", "&&")
            action = menu.addAction(name, lambda _checked=False, path=recent: self.open_source(path))
            action.setToolTip(str(recent) if exists else f"文件不存在：{recent}")
            if self.recent_list.count() < 3:
                label = recent.stem if exists else f"{recent.stem}（文件已移动或删除）"
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, str(recent))
                item.setToolTip(str(recent) if exists else f"文件不存在：{recent}")
                if not exists:
                    item.setForeground(QBrush(QColor(COLORS["disabled"])))
                item.setSizeHint(QSize(0, 32))
                self.recent_list.addItem(item)
        self.recent_list.setFixedHeight(self.recent_list.count() * 32 + 8)
        self.start_recent.setVisible(bool(paths))
        menu.menuAction().setVisible(bool(paths))

    def _remember_project(self, path):
        paths = self.settings.value("projects/recent", [], list)
        path = str(path.resolve())
        self.settings.setValue("projects/recent", [path] + [p for p in paths if p != path][:7])
        self._load_recent()

    def _forget_recent(self, path: Path):
        paths = self.settings.value("projects/recent", [], list)
        target = str(path.resolve()) if path.exists() else str(path)
        cleaned = [p for p in paths if p != target and p != str(path)]
        if len(cleaned) != len(paths):
            self.settings.setValue("projects/recent", cleaned)
            self._load_recent()

    def choose_project(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "打开项目", self._default_dir("project"), "NoteFlow 项目 (*.noteflow)"
        )
        if path:
            chosen = Path(path)
            self._remember_dir("project", chosen)
            self.open_source(chosen)

    def _open_project(self, path):
        if not path.is_file():
            self._forget_recent(path)
            self._status(f"找不到项目文件「{path.name}」（可能已移动或删除），已从最近项目中移除。", level="error")
            return
        try:
            self._loading_workspace = TemporaryDirectory(prefix="project-", dir=self.workdir, ignore_cleanup_errors=True)
        except OSError:
            self._status("无法创建项目工作目录，请检查磁盘空间。", level="error")
            return
        directory = Path(self._loading_workspace.name)

        def loaded(project):
            self._clear_session()
            self._project_workspace, self._loading_workspace = self._loading_workspace, None
            self.media, self.analysis, self.stems = project.media, project.analysis, project.stems
            self.native_tracks = project.native_tracks
            self.source_name = project.name
            self.project_path = path.resolve()
            self._edited_notes = project.edited_notes
            self._analysis_vocals = project.vocal_score
            self.instrument.blockSignals(True)
            self.instrument.setCurrentText(project.instrument)
            self.instrument.blockSignals(False)
            options = project.analysis.options if project.analysis else AnalysisOptions()
            self._refresh_tracks(project.selected_track)
            for control in (self.output_mode, self.engine_picker, self.pitch_range):
                control.blockSignals(True)
            try:
                self.output_mode.setCurrentIndex(max(0, self.output_mode.findData(options.mode)))
                self.engine_picker.setCurrentIndex(max(0, self.engine_picker.findData(options.engine)))
                self.dereverb_check.setChecked(options.dereverb)
                pitch_range = (options.pitch_min, options.pitch_max)
                if options.track == "bass" and pitch_range in ((21, 96), (21, 72)):
                    pitch_range = (36, options.pitch_max)
                if options.engine == "piano" and pitch_range == (21, 108):
                    pitch_range = (36, 96)
                index = next((i for i in range(self.pitch_range.count())
                              if tuple(self.pitch_range.itemData(i)) == pitch_range), -1)
                if index < 0:
                    self.pitch_range.addItem(f"MIDI {options.pitch_min}–{options.pitch_max}", pitch_range)
                    index = self.pitch_range.count() - 1
                self.pitch_range.setCurrentIndex(index)
            finally:
                for control in (self.output_mode, self.engine_picker, self.pitch_range):
                    control.blockSignals(False)
            if project.score:
                self._publish_score(project.score)
            self._dirty = False
            self._show_media(self.analysis.duration_s if self.analysis else self.media.duration_s)
            self._update_title()
            self._remember_dir("project", path)
            self._remember_project(path)
            self._status("项目已恢复，可以继续编辑和试听。", level="success")

        self._start("正在打开项目…", lambda cancel, _: load_project(path, directory, cancel), loaded)

    def save_project(self, _checked=False, *, save_as=False, after=None):
        if self.media is None or self._thread is not None:
            return
        path = self.project_path
        if path is None or save_as:
            default_dir = self._default_dir("project", self.media.path.parent)
            default_file = Path(self.source_name).with_suffix(".noteflow").name
            initial = str(path) if path is not None else (str(Path(default_dir) / default_file) if default_dir else default_file)
            chosen, _ = QFileDialog.getSaveFileName(
                self, "保存项目", initial,
                "NoteFlow 项目 (*.noteflow)",
                options=QFileDialog.Option.DontConfirmOverwrite,
            )
            if not chosen:
                return
            path = Path(chosen)
            if path.suffix.lower() != ".noteflow":
                path = Path(str(path) + ".noteflow")
            if path.exists() and QMessageBox.question(self, "覆盖项目", f"覆盖 {path.name}？") != QMessageBox.StandardButton.Yes:
                return
        project = Project(self.source_name, self.media, self.analysis, self.score, self.stems,
                          self._edited_notes, self.instrument.currentText(), self._analysis_vocals,
                          self.native_tracks, self.analysis_input.currentData())

        def saved(_):
            self.project_path = path.resolve()
            self._dirty = False
            self._update_title()
            self._remember_dir("project", path)
            self._remember_project(path)
            self._status(f"项目已保存到 {path.name}，原曲、分轨和音符已一起写入。", level="success")
            if after:
                after()

        self._start("正在保存项目…",
                    lambda cancel, progress: save_project(project, path, self.tools.ffmpeg, cancel, progress),
                    saved)

    def _duration_s(self) -> float:
        if self.analysis is not None:
            return self.analysis.duration_s
        if self.media is not None and self.media.duration_s is not None:
            return self.media.duration_s
        notes = self._score_notes()
        if notes:
            return max(note.end_s for note in notes)
        return 0.0

    def _refresh_editor(self):
        self.note_table.blockSignals(True)
        notes = self._score_notes()
        polyphonic = bool(self.score and self.score.polyphonic)
        self.note_table.setRowCount(len(notes))
        names = ("C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B")
        self._uncertain_rows = []
        uncertain_ids = set()
        for row, note in enumerate(notes):
            uncertain = self.analysis is not None and any(
                r.start_s < note.end_s and r.end_s > note.start_s for r in self.analysis.uncertain)
            if uncertain:
                self._uncertain_rows.append(row)
                uncertain_ids.add(note.id)
            label = f"{names[note.midi % 12]}{note.midi // 12 - 1}"
            if polyphonic and note.program is not None:
                label += f" · {PROGRAM_NAMES.get(note.program, f'GM {note.program}')}"
            if uncertain:
                label += "  ·  待复核"
            values = (f"{note.start_s:.3f}", f"{note.end_s:.3f}", str(note.midi), label, str(note.velocity))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setData(Qt.ItemDataRole.UserRole, note.id)
                if uncertain:
                    item.setToolTip("音高证据偏弱，请对照原声确认；这不是准确率。")
                    item.setBackground(QBrush(QColor(COLORS["warning_bg"])))
                    if column == 3:
                        item.setForeground(QBrush(QColor(COLORS["warning"])))
                if column == 3:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.note_table.setItem(row, column, item)
        self.note_table.blockSignals(False)
        self.score_view.set_uncertain_notes(uncertain_ids)

    def _record_change(self):
        self._undo.append((self.score, self._edited_notes))
        self._undo = self._undo[-100:]
        self._redo.clear()
        self._stop_player()

    def _calibrated(self, score):
        self._record_change()
        self._publish_score(score)
        self._mark_dirty()

    def _apply_notes(self, notes):
        polyphonic = self.score.polyphonic
        self._record_change()
        self._revision += 1
        key = (lambda n: (n.start_s, -n.midi)) if polyphonic else (lambda n: n.start_s)
        self._edited_notes = tuple(sorted(notes, key=key))
        self._publish_score(build_score(self._edited_notes, self.score.settings, self._revision,
                                        polyphonic=polyphonic))
        self._mark_dirty()
        self._sync_controls()

    def edit_note(self, row, column):
        if self.score is None or self._thread is not None or column == 3:
            return
        notes = list(self._score_notes())
        previous = notes[row]
        fields = {0: "start_s", 1: "end_s", 2: "midi", 4: "velocity"}
        duration_s = self._duration_s()
        try:
            value = float(self.note_table.item(row, column).text()) if column < 2 else int(self.note_table.item(row, column).text())
            note = replace(previous, **{fields[column]: value})
            if (not all(map(math.isfinite, (note.start_s, note.end_s)))
                    or not 0 <= note.start_s < note.end_s <= duration_s
                    or not 0 <= note.midi <= 127 or not 1 <= note.velocity <= 127):
                raise ValueError(f"输入超出范围：时间须在 0–{duration_s:.3f} 秒内且开始 < 结束，MIDI 为 0–127，力度为 1–127。")
            if not self.score.polyphonic:
                conflict = next((
                    (idx + 1, other) for idx, other in enumerate(notes)
                    if other.id != note.id and min(other.end_s, note.end_s) - max(other.start_s, note.start_s) > 0.0001
                ), None)
                if conflict is not None:
                    c_row, other = conflict
                    raise ValueError(f"时间冲突：与第 {c_row} 行音符（{other.start_s:.3f}–{other.end_s:.3f} 秒）重叠。")
        except ValueError as error:
            self._refresh_editor()
            msg = str(error) or "请输入有效数字。MIDI 音高为 0–127，力度为 1–127。"
            if "could not convert" in msg or "invalid literal" in msg:
                msg = "请输入有效数字。时间须为秒数，MIDI 为 0–127，力度为 1–127。"
            self._status(msg, level="error")
            return
        notes[row] = note
        self._apply_notes(notes)
        self._select_notes((note.id,))

    def _select_note(self, note_id):
        self._select_notes((note_id,))

    def _select_notes(self, note_ids):
        if not self.score:
            return
        targets = set(note_ids)
        self.note_table.clearSelection()
        from PySide6.QtCore import QItemSelectionModel
        selection = self.note_table.selectionModel()
        first_row = -1
        for row, note in enumerate(self._score_notes()):
            if note.id in targets:
                if first_row < 0:
                    first_row = row
                selection.select(
                    self.note_table.model().index(row, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )
        if first_row >= 0:
            self.note_table.setCurrentCell(first_row, 0, QItemSelectionModel.SelectionFlag.NoUpdate)

    def _score_clicked(self, note_id):
        self._select_note(note_id)
        if self.score:
            start_s = self._note_times()[note_id][0]
            self._playhead_ms = round(start_s * 1000)
            if self._player:
                self._player.setPosition(self._playhead_ms)
            else:
                duration_ms = round(self._duration_s() * 1000)
                self.time_label.setText(
                    f"{self._playhead_ms // 60000:02d}:{self._playhead_ms // 1000 % 60:02d} / "
                    f"{duration_ms // 60000:02d}:{duration_ms // 1000 % 60:02d}"
                )
                self._status(f"已定位到 {start_s:.2f} 秒，按 Space 或点击播放可从此起播。")

    def _note_selected(self):
        rows = self._selected_rows()
        notes = self._score_notes()
        if self.score and rows and 0 <= rows[0] < len(notes):
            self.score_view.set_active_note(notes[rows[0]].id)
        if len(rows) > 1:
            self.selection_hint.setText(f"已选中 {len(rows)} 个音符，可批量移调或按 Delete 删除")
        else:
            self.selection_hint.setText("支持 Shift / Ctrl 多选批量移调或删除")
        self._sync_controls()

    def _selected_rows(self):
        return sorted({item.row() for item in self.note_table.selectedItems()})

    def _selected_row(self):
        rows = self._selected_rows()
        return rows[0] if rows else -1

    def transpose_note(self, amount):
        notes = list(self._score_notes())
        rows = [r for r in self._selected_rows() if 0 <= r < len(notes)]
        if self.score is None or self._thread is not None or not rows:
            return
        changed = []
        for row in rows:
            note = notes[row]
            target_midi = note.midi + amount
            if 0 <= target_midi <= 127:
                notes[row] = replace(note, midi=target_midi)
                changed.append(note.id)
        if not changed:
            self._status("所选音符已达到 MIDI 音高边界（0–127）。", level="warning")
            return
        self._apply_notes(notes)
        self._select_notes(changed)

    def delete_note(self):
        current = self._score_notes()
        rows = [r for r in self._selected_rows() if 0 <= r < len(current)]
        if self.score and self._thread is None and rows:
            row_set = set(rows)
            notes = [note for idx, note in enumerate(current) if idx not in row_set]
            self._apply_notes(notes)
            if notes:
                next_row = min(rows[0], len(notes) - 1)
                self._select_note(notes[next_row].id)

    def add_note(self):
        if self.score is None or self._thread is not None:
            return
        duration_s = self._duration_s()
        score_notes = self._score_notes()
        anchor = 0.0
        selected_row = self._selected_row()
        if 0 <= selected_row < len(score_notes):
            anchor = score_notes[selected_row].start_s if self.score.polyphonic else score_notes[selected_row].end_s
        elif self._playhead_ms > 0:
            anchor = self._playhead_ms / 1000.0

        if self.score.polyphonic:
            cursor = min(max(0.0, anchor), max(0.0, duration_s - 0.05)) if duration_s >= 0.05 else 0.0
            end = min(cursor + 0.25, duration_s)
            if end - cursor < 0.05:
                self._status("音轨过短，无法添加新音符。", level="warning")
                return
            pitch = score_notes[selected_row].midi if 0 <= selected_row < len(score_notes) else 60
            program = score_notes[selected_row].program if 0 <= selected_row < len(score_notes) else None
            note = NoteEvent(uuid4().hex, cursor, end, pitch, 1.0, 80, program)
            self._apply_notes((*score_notes, note))
            self._select_note(note.id)
            row = self._selected_row()
            if row >= 0:
                self.note_table.scrollToItem(self.note_table.item(row, 0))
            return

        def find_gap(start_from: float):
            cursor = start_from
            for note in score_notes:
                if note.end_s <= cursor:
                    continue
                if note.start_s - cursor >= 0.05:
                    return cursor, min(cursor + 0.25, note.start_s, duration_s)
                cursor = max(cursor, note.end_s)
            if duration_s - cursor >= 0.05:
                return cursor, min(cursor + 0.25, duration_s)
            return None

        gap = find_gap(anchor) or (find_gap(0.0) if anchor > 0 else None)
        if gap is None:
            self._status("音轨中没有可插入的空隙，请先调整相邻音符的时间。", level="warning")
            return
        cursor, end = gap
        pitch = score_notes[selected_row].midi if 0 <= selected_row < len(score_notes) else 60
        note = NoteEvent(uuid4().hex, cursor, end, pitch, 1.0, 80)
        self._apply_notes((*score_notes, note))
        self._select_note(note.id)
        row = self._selected_row()
        if row >= 0:
            self.note_table.scrollToItem(self.note_table.item(row, 0))

    def play_from_selected_note(self):
        row = self._selected_row()
        notes = self._score_notes()
        if self.score is None or self._thread is not None or not 0 <= row < len(notes):
            return
        self._playhead_ms = round(notes[row].start_s * 1000)
        if self._can_play_score():
            self.play()
        else:
            self.play_original()

    def jump_next_uncertain(self):
        if not self._uncertain_rows or self.score is None:
            return
        notes = self._score_notes()
        current = self._selected_row()
        target = next((r for r in self._uncertain_rows if r > current), self._uncertain_rows[0])
        self._select_note(notes[target].id)
        item = self.note_table.item(target, 0)
        if item is not None:
            self.note_table.scrollToItem(item)
        note = notes[target]
        self._playhead_ms = round(note.start_s * 1000)
        self._status(f"待复核音符（第 {target + 1} 行，{note.start_s:.2f}–{note.end_s:.2f} 秒），可点击「从选中起播」对照试听。",
                     level="warning")

    def undo(self):
        if self._thread is None and self._undo:
            self._redo.append((self.score, self._edited_notes))
            score, self._edited_notes = self._undo.pop()
            self._stop_player()
            self._publish_score(score)
            self._mark_dirty()
            self._sync_controls()

    def redo(self):
        if self._thread is None and self._redo:
            self._undo.append((self.score, self._edited_notes))
            score, self._edited_notes = self._redo.pop()
            self._stop_player()
            self._publish_score(score)
            self._mark_dirty()
            self._sync_controls()

    def _note_times(self):
        return {n.id: (n.start_s, n.end_s) for n in self._score_notes()}

    def _position_changed(self, position):
        self._playhead_ms = position
        if not self.timeline.isSliderDown():
            self.timeline.setValue(position)
        duration = self._player.duration() if self._player else 0
        self.time_label.setText(f"{position // 60000:02d}:{position // 1000 % 60:02d} / {duration // 60000:02d}:{duration // 1000 % 60:02d}")
        if self.score:
            note_id = next((key for key, (start, end) in self._note_times().items() if start <= position / 1000 < end), None)
            self.score_view.set_active_note(note_id)

    def toggle_pause(self):
        if self._player:
            if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._player.pause()
            else:
                self._player.play()
        elif self.media is not None and self._thread is None:
            if self._can_play_score():
                self.play()
            else:
                self.play_original()

    def seek(self):
        if self._player:
            self._player.setPosition(self.timeline.value())

    def change_rate(self):
        if self._player:
            self._player.setPlaybackRate((0.5, 0.75, 1, 1.25, 1.5)[self.rate.currentIndex()])

    def export_audio(self):
        if self._thread is not None:
            return
        stems = {STEM_LABELS[name]: path for name, path in self.stems.tracks().items()} if self.stems else {}
        native = ({f"音轨 {index}": media for index, media in enumerate((self.media, *self.native_tracks), 1)}
                  if self.native_tracks else {})
        choices = [*stems, *native]
        if self._score_notes():
            choices.append("演奏")
        if not choices:
            return
        kind, accepted = QInputDialog.getItem(self, "导出音频", "选择音轨", choices, editable=False)
        if not accepted:
            return
        default_dir = self._default_dir("export", self.project_path.parent if self.project_path else self.media.path.parent)
        default_name = Path(self.source_name).stem + f"-{kind}.wav"
        chosen, _ = QFileDialog.getSaveFileName(
            self, "导出 WAV", str(Path(default_dir) / default_name) if default_dir else default_name, "WAV (*.wav)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not chosen:
            return
        self._remember_dir("export", Path(chosen))
        path = Path(chosen)
        if path.suffix.lower() != ".wav":
            path = Path(str(path) + ".wav")
        if path.exists() and QMessageBox.question(self, "覆盖文件", f"覆盖 {path.name}？") != QMessageBox.StandardButton.Yes:
            return
        preserve = self._preserve_programs(self.score)
        score, tools = self.score, self.tools
        resolve = self._instrument_task() if kind == "演奏" else None

        def write(cancel, progress):
            choice = resolve(cancel, progress) if resolve else None
            with TemporaryDirectory(prefix="export-", dir=path.parent) as directory:
                target = Path(directory) / "audio.wav"
                if kind in stems:
                    shutil.copyfile(stems[kind], target)
                elif kind in native:
                    decode_original(native[kind], target, tools.ffmpeg, cancel)
                else:
                    render_preview(score, choice[0], Path(tools.soundfont), target, tools.fluidsynth,
                                   cancel, original_timing=True, preserve_programs=preserve)
                check_cancelled(cancel)
                os.replace(target, path)
            return choice

        def written(choice):
            if choice is not None:
                self._remember_auto_program(choice)
            self._status(f"已导出 {path.name}。")

        self._start("正在导出音频…", write, written)

    def show_help(self):
        QMessageBox.information(self, "使用说明",
            "最适合纯钢琴独奏、流行人声/清唱与清晰单乐器独奏；复杂多乐器厚混音仅供参考。\n\n"
            "不懂乐理也能直接用，按这 4 步来就行：\n\n"
            "1. 拖进音频或视频：软件会自动把人声和伴奏拆开。在右侧挑一条你想扒的声音（可先点「试听」），其余保持「自动」，点「生成简谱」。\n"
            "2. 对照试听：在底部点「原曲」或「演奏」来回切换听效果，按空格键随时开始/暂停；直接点简谱里的数字就能从那个位置开始播。\n"
            "3. 效果不太满意时：古风、空灵或现场录音回音重的，勾选「消除回声和混响」再重新生成；人声碎音较多时可切换「纯人声专用」；纯钢琴曲可以试试「保留全部和弦伴奏」；主旋律模式混进低音咚咚声时，把声音高低改成「只要高音」。\n"
            "4. 保存和导出：右上角「导出」可保存简谱文字（TXT）、MIDI 或演奏音频（WAV）；按 Ctrl+S 可保存项目以后接着改。\n\n"
            f"单文件最大 1 GB，最长支持 {MAX_SECONDS // 60} 分钟（{MAX_SECONDS} 秒）。")

    def closeEvent(self, event):
        if self._thread is not None:
            event.ignore()
            self._closing = True
            self._pending_source = None
            self.cancel_job()
            return
        if self._review_dialog is not None:
            self._review_dialog.reject()
        if not self._confirm_discard(self.close):
            self._closing = False
            event.ignore()
            self._sync_controls()
            return
        self._stop_player()
        self._clear_stems()
        if self._project_workspace:
            self._project_workspace.cleanup()
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("playback/volume", self.volume.value())
        self._review_result = None
        self.workspace.cleanup()
        event.accept()


def main(source: Path | None = None) -> int:
    app = QApplication(["NoteFlow"])
    if app.platformName() == "windows":
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setStyle("Fusion")
    app.setApplicationName("NoteFlow")
    app.setOrganizationName("NoteFlow")
    try:
        cache = cache_directory()
        os.environ.setdefault("NUMBA_CACHE_DIR", str(cache / "numba"))
        handler = RotatingFileHandler(cache / "noteflow.log", maxBytes=262144, backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOG.addHandler(handler)
        LOG.setLevel(logging.INFO)
        window = MainWindow(cache)
    except OSError:
        QMessageBox.critical(None, "NoteFlow", "无法创建本地缓存，请检查应用数据目录的写入权限。")
        return 1
    window.show()
    if source is not None:
        window.open_source(source)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]) if len(sys.argv) == 2 else None))
