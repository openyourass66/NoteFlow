import os
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from noteflow import desktop, pipeline
from noteflow.analysis import AnalysisResult
from noteflow.desktop_settings import _default_tools
from noteflow.errors import NoteFlowError
from noteflow.media import MediaInfo
from noteflow.notes import NoteEvent
from noteflow.process import check_cancelled
from noteflow.rhythm import BeatEstimate
from noteflow.score import to_text
from noteflow.separation import Stems
from poc.fixtures import melody, write_wave


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    return app


def wait_for(app, condition, timeout=100):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        sleep(0.01)
    pytest.fail("Desktop operation timed out")


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    import shutil

    tools = replace(_default_tools(), pitch_python="", demucs_python="")
    if not shutil.which(tools.ffmpeg) or not shutil.which(tools.ffprobe):
        pytest.skip("Desktop tests require FFmpeg and ffprobe")
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = desktop.MainWindow(tmp_path, settings=settings, tools=tools)
    monkeypatch.setattr(window, "_confirm_discard", lambda *args: True)
    window.show()
    yield window
    window.close()
    wait_for(app, lambda: window._thread is None and not window.isVisible())


def select_track(window, track):
    index = window.analysis_input.findData(track)
    assert index >= 0
    window.analysis_input.setCurrentIndex(index)


def test_toolbar_preserves_file_shortcuts_and_recent_projects(app, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    recent = tmp_path / "曲目 & 项目.noteflow"
    settings.setValue("projects/recent", [str(recent)])
    opened = []
    monkeypatch.setattr(desktop.MainWindow, "open_source", lambda self, path: opened.append(Path(path)))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **kw: (str(recent), ""))
    window = desktop.MainWindow(tmp_path, settings=settings, tools=replace(_default_tools(), demucs_python=""))
    window.show()
    window.activateWindow()
    app.processEvents()
    try:
        assert window.start_page.isVisible()
        assert not window.editor_page.isVisible()
        QTest.keyClick(window, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        assert opened == [recent]
        action, = window.recent_menu.actions()
        assert action.text() == "曲目 && 项目"
        action.trigger()
        window.recent_list.itemActivated.emit(window.recent_list.item(0))
        assert opened == [recent, recent, recent]
        window._imported((MediaInfo(tmp_path / "音轨.wav", 0, "pcm_s16le", "wav", 2),))
        window._sync_controls()
        assert window.editor_page.isVisible()
        assert not window.start_page.isVisible()
        QTest.keyClick(window, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
        assert window.note_table.isVisible()
    finally:
        window.close()


def test_audio_review_applies_checkpoint_and_can_undo_even_when_cancelled(app, window, tmp_path, monkeypatch):
    from noteflow.review import ReviewIssue, Verdict, run_review
    from noteflow.review_cloud import CloudConfig
    from noteflow.review_ui import ReviewRequest
    from noteflow.review import ReviewLimits
    from noteflow.score import build_score, ScoreSettings

    media = MediaInfo(tmp_path / "source.wav", 0, "pcm_s16le", "wav", 2)
    baseline = (NoteEvent("lead", .1, 1, 62, .7, 80),)
    fixed = (replace(baseline[0], midi=60),)
    window._imported((media,))
    analysis = AnalysisResult(media, 2, baseline)
    window._generated(desktop.GeneratedScore(analysis, build_score(baseline, ScoreSettings())))
    config = CloudConfig("https://dashscope.aliyuncs.com/compatible-mode/v1", api_key="test-key")
    class Dialog:
        request = ReviewRequest(config, ReviewLimits(), 0, 2)
        def __init__(self, *args):
            pass
        def exec(self):
            return 1
    monkeypatch.setattr(desktop, "ReviewDialog", Dialog)
    monkeypatch.setattr(window, "show_review_report", lambda: None)
    class Reviewer:
        def assess(self, *args):
            return Verdict("issues", (ReviewIssue(.1, 1, "pitch", "偏高"),))
        def compare(self, a, b, *args):
            return ("B" if b == fixed else "A"), "较好"
    def operation(*args, cancel, **kwargs):
        def checkpoint(result):
            if result.accepted:
                cancel.set()
        return run_review(baseline, 2, Reviewer(), lambda *args: fixed,
                          cancel=cancel, checkpoint=checkpoint)
    monkeypatch.setattr(desktop, "review_score", operation)
    window._sync_controls()
    assert window.review_button.isEnabled()
    window.review_button.click()
    wait_for(app, lambda: window._thread is None)
    assert window.score.melody == fixed
    assert window._review_result.status == "cancelled"
    assert window.review_report_action.isEnabled()
    assert "test-key" not in str(window.settings.allKeys())
    window.undo_button.click()
    assert window.score.melody == baseline
    window.redo_button.click()
    assert window.score.melody == fixed
    window._clear_session()
    window._sync_controls()
    assert not window.review_report_action.isEnabled()


@pytest.mark.skipif(os.name != "nt", reason="Local key protection uses Windows DPAPI")
def test_review_configuration_persists_key_encrypted_and_requires_valid_range(app, tmp_path):
    from noteflow.review_ui import ReviewDialog
    settings = QSettings(str(tmp_path / "review.ini"), QSettings.Format.IniFormat)
    dialog = ReviewDialog(None, settings, 60.1234)
    dialog.url.setText("https://workspace-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
    dialog.key.setText("test-secret-only")
    dialog.start.setValue(10)
    dialog.end.setValue(9)
    dialog.submit()
    assert dialog.request is None and dialog.error.text()
    dialog.end.setValue(60.1234)
    dialog.submit()
    assert dialog.request.end_s <= 60.1234
    assert dialog.request.config.api_key == "test-secret-only"
    settings.sync()
    assert "test-secret-only" not in (tmp_path / "review.ini").read_text(encoding="utf-8")
    dialog.close()

    reopened = ReviewDialog(None, QSettings(settings.fileName(), QSettings.Format.IniFormat))
    assert reopened.url.text() == dialog.url.text()
    assert reopened.key.text() == "test-secret-only"
    assert reopened.key.echoMode() == reopened.key.EchoMode.Password
    reopened.url.setText("https://gateway.example.com/v1")
    assert not reopened.key.text()
    reopened.model.setCurrentText("vendor/custom-audio")
    reopened.save()
    assert reopened.request is None
    saved = ReviewDialog(None, QSettings(settings.fileName(), QSettings.Format.IniFormat), 5)
    assert saved.url.text() == "https://gateway.example.com/v1"
    assert saved.model.currentText() == "vendor/custom-audio"
    assert not saved.key.text()


def test_auto_timbre_is_used_by_playback_and_export_with_manual_override(app, window, tmp_path, monkeypatch):
    import mido
    from noteflow.score import ScoreSettings, build_score

    media = MediaInfo(tmp_path / "source.wav", 0, "pcm_s16le", "wav", 2)
    notes = (NoteEvent("lead", .1, 1, 62, .7, 80),)
    window._imported((media,))
    window._generated(desktop.GeneratedScore(AnalysisResult(media, 2, notes), build_score(notes, ScoreSettings())))
    window.tools = replace(window.tools, soundfont=str(tmp_path / "test.sf2"))
    detected, rendered = [], []
    monkeypatch.setattr(desktop, "choose_program", lambda *args: (detected.append(args[0]) or 65, True))

    def render(score, program, soundfont, target, *args, **kwargs):
        rendered.append(program)
        return target

    monkeypatch.setattr(desktop, "render_preview", render)
    monkeypatch.setattr(window, "_play_rendered", lambda *args, **kwargs: kwargs)
    assert window.instrument.currentText() == "自动"
    window.play()
    wait_for(app, lambda: window._thread is None)
    assert detected == [media] and rendered == [65]

    target = tmp_path / "auto.mid"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(target), ""))
    window.export(True)
    wait_for(app, lambda: window._thread is None)
    program = next(message.program for message in mido.MidiFile(target).tracks[0] if message.type == "program_change")
    assert detected == [media] and program == 65

    window.instrument.setCurrentText("钢琴")
    window.play()
    wait_for(app, lambda: window._thread is None)
    assert detected == [media] and rendered == [65, 0]


def test_review_button_keeps_candidates_only_until_app_exit(app, window, tmp_path, monkeypatch):
    import json
    from noteflow.review import RepairCandidate, ReviewIssue, ReviewLimits, Verdict, fingerprint, run_review
    from noteflow.review_cloud import CloudConfig
    from noteflow.review_ui import ReviewRequest
    from noteflow.score import ScoreSettings, build_score

    source = tmp_path / "music.wav"
    write_wave(source, 2)
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    baseline = (NoteEvent("lead", .1, 1, 62, .7, 80),)
    revised = (replace(baseline[0], midi=60),)
    analysis = AnalysisResult(window.media, 2, baseline)
    window._generated(desktop.GeneratedScore(analysis, build_score(baseline, ScoreSettings())))
    window._sync_controls()
    config = CloudConfig("https://dashscope.aliyuncs.com/compatible-mode/v1", api_key="session-only-key")
    confirmations, calls = [], []

    class ConfirmReview:
        request = ReviewRequest(config, ReviewLimits(), 0, 2)
        def __init__(self, *args):
            pass
        def exec(self):
            confirmations.append(True)
            return 1

    class Reviewer:
        def assess(self, *args):
            return Verdict("issues", (ReviewIssue(.1, 1, "pitch", "偏高"),))
        def compare(self, *args):
            return "tie", "需要人工试听"

    def review_score(analysis, score, tools, config, folder, **kwargs):
        calls.append(True)
        if len(calls) > 1:
            class FailedReviewer:
                def assess(self, *args):
                    raise NoteFlowError("AUTH", "review", "认证失败。")
            reviewer = FailedReviewer()
        else:
            reviewer = Reviewer()
        result = run_review(score.melody, analysis.duration_s, reviewer, lambda *args: revised)
        return replace(result, model=config.model, usage={"total_tokens": 11})

    monkeypatch.setattr(desktop, "ReviewDialog", ConfirmReview)
    monkeypatch.setattr(desktop, "review_score", review_score)
    window.review_button.click()
    wait_for(app, lambda: window._review_dialog is not None)
    candidate = RepairCandidate(revised, fingerprint(baseline), 0, 2, "局部微调")
    assert window._review_dialog.candidate == candidate
    assert not list(window.workdir.rglob("*.json"))
    assert not (tmp_path / "review-records").exists()

    window._review_dialog.close_button.click()
    window.review_button.click()
    assert window._review_dialog.candidate == candidate and len(confirmations) == len(calls) == 1
    window._review_dialog.restart.click()
    wait_for(app, lambda: window._review_dialog is not None and window._thread is None)
    assert len(confirmations) == len(calls) == 2 and window._review_dialog.candidate == candidate
    assert "已保留上次复核记录" in window._review_dialog.status.text()

    exported = tmp_path / "exported.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(exported), ""))
    window._review_dialog.details_toggle.click()
    window._review_dialog.export_button.click()
    payload = exported.read_text(encoding="utf-8")
    assert "session-only-key" not in payload
    assert json.loads(payload)["usage"] == {"total_tokens": 11}
    window._review_dialog.close_button.click()

    project = tmp_path / "score.noteflow"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(project), ""))
    window.save_project()
    wait_for(app, lambda: window._thread is None)
    assert project.is_file() and not list(window.workdir.rglob("*.json"))
    window.review_button.click()
    assert window._review_dialog.candidate == candidate
    session_dir = window.workdir
    window.close()
    assert window._review_result is None and not session_dir.exists()

    reopened = desktop.MainWindow(tmp_path, settings=window.settings, tools=window.tools)
    monkeypatch.setattr(reopened, "_confirm_discard", lambda *args: True)
    reopened.show()
    try:
        reopened.open_source(project)
        wait_for(app, lambda: reopened._thread is None)
        assert reopened._review_result is None and reopened.score.melody == baseline
        assert not reopened.review_report_action.isEnabled()
        assert len(confirmations) == len(calls) == 2
    finally:
        reopened.close()


def test_review_results_rebuild_audition_apply_undo_and_import(app, window, tmp_path, monkeypatch):
    from noteflow.review import RepairCandidate, RepairPlan, ReviewResult, fingerprint, save_report
    from noteflow.score import build_score, ScoreSettings
    media = MediaInfo(tmp_path / "source.wav", 0, "pcm_s16le", "wav", 2)
    baseline = (NoteEvent("lead", .1, 1, 62, .7, 80),)
    fixed = (replace(baseline[0], midi=60),)
    candidate = RepairCandidate(fixed, fingerprint(baseline), .1, 1, "局部重建")
    events = ({"stage": "assess", "round": 1, "start_s": 0, "end_s": 2,
               "status": "issues", "summary": "音高疑点", "issues": [
                   {"start_s": .1, "end_s": 1, "kind": "pitch", "explanation": "偏高"}]},)
    result = ReviewResult(baseline, baseline, "unsupported", 1, 1, 0, events, 0, 2)
    path = tmp_path / "saved-review.json"
    save_report(result, path)
    original_file = path.read_bytes()
    window._imported((media,))
    window._generated(desktop.GeneratedScore(AnalysisResult(media, 2, baseline), build_score(baseline, ScoreSettings())))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    window.choose_review_report()
    assert window._review_result.notes == baseline and window.review_report_action.isEnabled()
    result_dialog = window._review_dialog
    assert result_dialog.prepare.isVisible() and not result_dialog.apply.isVisible()
    assert not result_dialog.details.isVisible()
    result_dialog.details_toggle.click()
    result_dialog.locate.click()
    assert window.tabs.currentIndex() == 1 and window.note_table.currentRow() == 0
    calls = []
    def prepare(*args, **kwargs):
        calls.append(args[4])
        return RepairPlan((candidate,), ({"start_s": .1, "end_s": 1, "summary": "已重建"},))
    monkeypatch.setattr(desktop, "prepare_repairs", prepare)
    window.show_review_report()
    result_dialog = window._review_dialog
    result_dialog.prepare.click()
    wait_for(app, lambda: window._thread is None)
    assert calls and window._review_result.candidates == (candidate,)
    assert window.score.melody == baseline and window._review_result.calls == 1
    assert window._review_dialog is result_dialog and result_dialog.candidate == candidate
    assert result_dialog.apply.isEnabled() and not result_dialog.prepare.isVisible()

    def failed_audition(*args, **kwargs):
        raise NoteFlowError("RENDER", "render", "试听素材不可用")
    monkeypatch.setattr(desktop, "prepare_audition", failed_audition)
    result_dialog.track_buttons[2].click()
    assert result_dialog.busy and not result_dialog.apply.isEnabled()
    wait_for(app, lambda: window._thread is None)
    assert window._review_dialog is result_dialog and result_dialog.apply.isEnabled()
    assert result_dialog.status.text() == "试听素材不可用"

    source = tmp_path / "audition.wav"
    write_wave(source, 2, ())
    monkeypatch.setattr(desktop, "prepare_audition", lambda *a, **k: ((source, source, source), 0, 2))
    result_dialog.track_buttons[2].click()
    wait_for(app, lambda: window._thread is None)
    assert window._review_dialog is result_dialog and result_dialog.paths == (source, source, source)
    result_dialog.reject()
    assert window.score.melody == baseline and not window._undo

    window.show_review_report()
    window._review_dialog.apply.click()
    assert window._review_dialog is None
    assert window.score.melody == fixed and window._edited_notes == fixed and window._dirty
    assert window._review_result.status == "manual" and window._review_result.accepted == 0
    window.undo_button.click()
    assert window.score.melody == baseline
    window.redo_button.click()
    assert window.score.melody == fixed
    window._apply_review_candidate(candidate)
    assert "乐谱已变化" in window.status.text() and len(window._undo) == 1
    window._review_result = replace(result, candidates=(candidate,))
    window.show_review_report()
    stale = window._review_dialog
    assert not stale.candidate_panel.isVisible() and not stale.apply.isVisible() and stale.prepare.isVisible()
    assert path.read_bytes() == original_file
    stale.close()


def test_desktop_generates_calibrates_and_exports(app, window, tmp_path, monkeypatch):
    source = tmp_path / "旋律 样本.wav"
    write_wave(source, 10, melody())
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    assert window.generate_button.isEnabled() and window.score is None
    window.generate_button.click()
    wait_for(app, lambda: window._thread is None)
    assert window.score is not None, window.status.text()
    assert len(window.score.grid.notes) == 12
    assert window.score_view.score is window.score

    analysis, previous = window.analysis, window.score
    window.bpm.setValue(120)
    window.offset.setValue(0)
    window.key.setCurrentIndex(2)
    window.apply_button.click()
    wait_for(app, lambda: window._thread is None)
    assert window.analysis is analysis
    assert window.score.revision > previous.revision
    assert window.score.settings.tonic_pc == 2

    import mido

    for action, path in ((window.txt_action, tmp_path / "导出.txt"), (window.midi_action, tmp_path / "导出.mid")):
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(path), ""))
        assert action.isEnabled()
        action.trigger()
        wait_for(app, lambda: window._thread is None)
        assert path.is_file(), window.status.text()
    assert (tmp_path / "导出.txt").read_text(encoding="utf-8") == to_text(window.score)
    assert mido.MidiFile(tmp_path / "导出.mid").tracks[0][2].key == "D"

    import shutil

    if QMediaDevices.audioOutputs() and shutil.which(window.tools.fluidsynth) and Path(window.tools.soundfont).is_file():
        window.play_button.click()
        wait_for(app, lambda: window._thread is None)
        assert window._player is not None, window.status.text()
        wait_for(app, lambda: window._player and window._player.position() >= 150, timeout=10)
        for index in (1, 2):
            previous_path = window._preview_path
            window.instrument.setCurrentIndex(index)
            wait_for(app, lambda: window._thread is None)
            assert window._player is not None, window.status.text()
            wait_for(app, lambda: window._player and window._player.position() >= 150, timeout=10)
            assert not previous_path.exists()
        window.play_button.click()
        wait_for(app, lambda: window._thread is None)
        assert window._playing == "演奏", window.status.text()
        wait_for(app, lambda: window._player and window._player.position() >= 150, timeout=10)
        final_path = window._preview_path
        window.stop_button.click()
        assert window._player is None
        wait_for(app, lambda: not final_path.exists(), timeout=2)


def test_original_is_available_before_generation_without_soundfont(app, window, tmp_path):
    if not QMediaDevices.audioOutputs():
        pytest.skip("Original playback requires an audio device")
    window.tools = replace(window.tools, soundfont="")
    source = tmp_path / "试听 原曲.wav"
    write_wave(source, 10, melody())
    assert not window.original_button.isEnabled()
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    assert window.original_button.isEnabled()
    window.original_button.click()
    wait_for(app, lambda: window._thread is None)
    assert window._playing == "原曲", window.status.text()
    assert window.original_button.isChecked()
    wait_for(app, lambda: window._player and window._player.position() >= 150, timeout=10)
    original_path = window._preview_path
    window.pause_button.click()
    assert window._player.playbackState() == desktop.QMediaPlayer.PlaybackState.PausedState
    assert window.pause_button.accessibleName() == "继续播放"
    window.timeline.setValue(1500)
    window.seek()
    assert window._player.position() == 1500
    # Loading another track resumes only once; subsequent seeks stay put.
    window.original_button.click()
    wait_for(app, lambda: window._thread is None and window._player and window._player.position() >= 1500)
    window.pause_button.click()
    assert 1500 <= window._player.position() < 2300
    window.timeline.setValue(2500)
    window.seek()
    assert window._player.position() == 2500
    window.pause_button.click()
    assert window._player.playbackState() == desktop.QMediaPlayer.PlaybackState.PlayingState
    window.stop_button.click()
    wait_for(app, lambda: not original_path.exists(), timeout=2)
    assert window._player is None and source.is_file()
    assert not window.original_button.isChecked()


def test_desktop_can_preview_stems_and_transcribe_only_vocals(app, window, tmp_path, monkeypatch):
    source = tmp_path / "mixed.wav"
    expected = melody()
    write_wave(source, 10, [(0, 9, 43)])
    window.tools = replace(window.tools, demucs_python="test-python")

    def separate(media, destination, *, full, **_):
        assert media.path == source
        assert full
        destination.mkdir()
        tracks = {name: destination / f"{name}.wav" for name in desktop.STEM_LABELS}
        for name, path in tracks.items():
            write_wave(path, 10, expected if name in ("vocals", "other") else [(0, 9, 43)])
        return Stems(**tracks)

    monkeypatch.setattr(desktop, "separate", separate)
    played = []
    monkeypatch.setattr(window, "_play_rendered", lambda path, label: played.append((path, label)))
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    assert window.stems is not None, window.status.text()
    assert window.score is None and window.tune_drawer.isVisible()
    assert window.generate_button.isEnabled() and window.preview_track_button.isEnabled()
    stems = window.stems
    for track in stems.tracks():
        select_track(window, track)
        window.preview_track_button.click()
    assert played == [(path, desktop.STEM_LABELS[name]) for name, path in stems.tracks().items()]

    select_track(window, "vocals")
    window.generate_button.click()
    wait_for(app, lambda: window._thread is None)
    assert window.score is not None, window.status.text()
    assert [n.midi for n in window.score.melody] == [midi for _, _, midi in expected]

    from PySide6.QtWidgets import QInputDialog
    import wave

    exported = tmp_path / "exported-vocals.wav"
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **kw: ("人声", True))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(exported), ""))
    window.export_audio()
    wait_for(app, lambda: window._thread is None)
    assert exported.read_bytes() == stems.vocals.read_bytes()
    project = tmp_path / "stems.noteflow"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(project), ""))
    # Real separation writes aligned stereo PCM stems.
    for path in stems.tracks().values():
        with wave.open(str(path), "rb") as wav:
            samples = wav.readframes(wav.getnframes())
        import numpy as np
        mono = np.frombuffer(samples, dtype="<i2")
        stereo = np.repeat(mono[:, None], 2, axis=1)
        # Preserve the fixture's 22050 Hz signal while matching the stem format.
        stereo = np.repeat(stereo, 2, axis=0)
        with wave.open(str(path), "wb") as wav:
            wav.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            wav.writeframes(stereo.tobytes())
    window.save_project()
    wait_for(app, lambda: window._thread is None)
    window.open_source(project)
    wait_for(app, lambda: window._thread is None)
    assert window.stems is not None and window.stems.vocals.exists(), window.status.text()
    assert window._analysis_vocals and window.analysis_input.currentData() == "vocals"
    assert window.analysis.options.source == "vocals" and window._review_stem() == window.stems.vocals
    assert window.stems.tracks().keys() == stems.tracks().keys()
    assert window.pitch_range.count() == 3 and window.pitch_range.currentIndex() == 0
    restored = window.stems
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    assert window.stems is not None and not restored.vocals.exists()


@pytest.mark.parametrize("mode", ["original", "bass", "no_demucs", "failed", "cancelled"])
def test_transcription_auto_generates_and_supports_manual_override(app, window, tmp_path, monkeypatch, mode):
    source = tmp_path / "mixed.wav"
    write_wave(source, 3, [(0, 2.5, 40)])
    window.tools = replace(window.tools, demucs_python="" if mode == "no_demucs" else "test-python")
    lead = tuple(NoteEvent(f"v{i}", i * 0.5, i * 0.5 + 0.45, pitch, 0.5, 80)
                 for i, pitch in enumerate((69, 67, 64, 62)))
    beat = BeatEstimate(100, 0.12, True)
    analyzed, separated = [], []

    def analyze(media, *, vocals, find_beats, melody_only, options, **_):
        assert melody_only and find_beats
        analyzed.append((vocals, options))
        return AnalysisResult(media, 3, lead, beat, candidate_overlap=0.8, options=options)

    def separate(media, destination, *, cancel, **_):
        separated.append(destination)
        if mode == "failed":
            raise NoteFlowError("SEPARATION_FAILED", "separate", "测试分离失败。")
        if mode == "cancelled" and len(separated) == 1:
            cancel.wait(timeout=10)
            check_cancelled(cancel)
        destination.mkdir()
        return Stems(**{name: destination / f"{name}.wav" for name in desktop.STEM_LABELS})

    monkeypatch.setattr(pipeline, "analyze_media", analyze)
    monkeypatch.setattr(desktop, "separate", separate)
    window.open_source(source)
    if mode == "cancelled":
        wait_for(app, lambda: bool(separated))
        assert not window.generate_button.isEnabled()
        window.cancel_button.click()
    wait_for(app, lambda: window._thread is None)
    if mode == "cancelled":
        assert window.analysis_input.currentData() is None and not window.generate_button.isEnabled()
        assert analyzed == []
        assert window._stem_workspace is None and window.separate_button.isEnabled()
        window.separate_button.click()
        wait_for(app, lambda: window._thread is None)
        assert len(separated) == 2 and window.stems is not None
        assert window.tune_drawer.isVisible() and window.score is None
    else:
        assert analyzed == []
        assert window.score is None
        if mode == "failed":
            assert window._stem_workspace is None and window.separate_button.isEnabled()
        elif mode == "no_demucs":
            assert window._stem_workspace is None and window.separate_button.isEnabled()
            assert window.tune_drawer.isVisible() and window.analysis_input.currentData() == "original"
        else:
            assert window.stems is not None and window.tune_drawer.isVisible()
            assert window.generate_button.text() == "生成简谱"
    analyzed.clear()
    selected = "bass" if mode == "bass" else "original"
    select_track(window, selected)
    window.generate_button.click()
    wait_for(app, lambda: window._thread is None)
    (path, options), = analyzed
    assert options.source == selected and window.score.melody == lead and not window._analysis_vocals
    if mode == "bass":
        assert path == window.stems.bass and options.pitch_min == 21
        window.generate_button.click()
        wait_for(app, lambda: window._thread is None)
        assert len(separated) == 1
    else:
        assert path is None


def test_native_tracks_are_selected_and_preserved_in_portable_projects(app, window, tmp_path, monkeypatch):
    import subprocess
    import wave

    source, project = tmp_path / "two-tracks.mp4", tmp_path / "portable.noteflow"
    first, second = tmp_path / "first.wav", tmp_path / "second.wav"
    write_wave(first, 2, [(0, 1.8, 43)])
    write_wave(second, 10, melody())
    subprocess.run([window.tools.ffmpeg, "-nostdin", "-v", "error", "-i", str(first), "-i", str(second),
                    "-map", "0:a", "-map", "1:a", "-c:a", "aac", str(source)], check=True, timeout=30)
    window.tools = replace(window.tools, demucs_python="must-not-run")
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    assert len(window.native_tracks) == 1 and window.stems is None
    assert not window.separate_button.isVisible() and window.generate_button.isEnabled()
    assert window.score is None and window.tune_drawer.isVisible()
    select_track(window, "native-2")
    auditioned = []

    def audition(path, label):
        with wave.open(str(path), "rb") as wav:
            auditioned.append((label, wav.getnframes() / wav.getframerate()))

    monkeypatch.setattr(window, "_play_rendered", audition)
    window.preview_track_button.click()
    wait_for(app, lambda: window._thread is None)
    (label, duration), = auditioned
    assert label == "音轨 2" and duration == pytest.approx(10, abs=0.05)
    window.generate()
    wait_for(app, lambda: window._thread is None)
    assert window.analysis.media.stream_index == 1
    assert [note.midi for note in window.score.melody] == [pitch for _, _, pitch in melody()]
    select_track(window, "original")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(project), ""))
    window.save_project()
    wait_for(app, lambda: window._thread is None)
    assert project.exists(), window.status.text()
    source.unlink()
    window.open_source(project)
    wait_for(app, lambda: window._thread is None)
    assert window.analysis_input.currentData() == "original"
    assert window.analysis.options.source == "native-2"
    assert window.analysis.media == window.native_tracks[0]
    assert window.analysis.duration_s == pytest.approx(10, abs=0.05)
    assert window.media.duration_s == pytest.approx(2, abs=0.05)


def test_desktop_cancellation_and_source_changes_discard_late_results(app, window, tmp_path, monkeypatch):
    sources = [tmp_path / f"source-{index}.wav" for index in range(3)]
    for source in sources:
        write_wave(source, 1)
    entered = []

    def slow_analyze(*_args, cancel, **_kwargs):
        entered.append(True)
        cancel.wait(timeout=10)
        check_cancelled(cancel)
        pytest.fail("Expected the task to be cancelled")

    monkeypatch.setattr(pipeline, "analyze_media", slow_analyze)
    window.open_source(sources[0])
    wait_for(app, lambda: window._thread is None)
    window.generate_button.click()
    wait_for(app, lambda: len(entered) == 1)
    window.cancel_button.click()
    wait_for(app, lambda: window._thread is None)
    assert window.score is None and window.generate_button.isEnabled()

    window.generate_button.click()
    wait_for(app, lambda: len(entered) == 2)
    window.open_source(sources[1])
    window.open_source(sources[2])
    wait_for(app, lambda: window._thread is None and window.media is not None and window.media.path == sources[2].resolve())
    assert window.score is None and window.media.path == sources[2].resolve()

    window.generate_button.click()
    wait_for(app, lambda: len(entered) == 3)
    workspace = window.workdir
    window.close()
    wait_for(app, lambda: window._thread is None and not window.isVisible())
    assert not workspace.exists()


def test_project_restores_edited_notes_and_audio_after_original_is_removed(app, window, tmp_path, monkeypatch):
    source, project = tmp_path / "original.wav", tmp_path / "portable.noteflow"
    write_wave(source, 10, melody())
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    select_track(window, "original")
    window.generate()
    wait_for(app, lambda: window._thread is None)
    original = window.score.melody
    from PySide6.QtCore import QItemSelectionModel

    window.note_table.selectionModel().select(
        window.note_table.model().index(0, 2),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    assert window.note_table.currentRow() == -1
    window.transpose_note(12)
    assert window.score.melody[0].midi == original[0].midi + 12
    window.undo()
    assert window.score.melody == original
    window.redo()
    edited = window.score.melody
    assert edited[0].midi == original[0].midi + 12
    window.note_table.item(0, 0).setText("-1")
    assert window.score.melody == edited
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(project), ""))
    window.save_project()
    wait_for(app, lambda: window._thread is None)
    assert project.is_file() and not window._dirty, window.status.text()
    source.unlink()
    window.open_source(project)
    wait_for(app, lambda: window._thread is None)
    assert window.project_path == project and window.media.path.is_file(), window.status.text()
    assert window.score.melody == edited and not window._dirty
    assert len(window.recent_menu.actions()) == 1
    window.bpm.setValue(100)
    window.apply_calibration()
    wait_for(app, lambda: window._thread is None)
    assert window.score.melody == edited
    assert window.score.settings.bpm == 100


def test_broken_project_preserves_current_work(app, window, tmp_path):
    source = tmp_path / "existing.wav"
    write_wave(source, 1, [(0, .5, 60)])
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    previous = window.media
    broken = tmp_path / "broken.noteflow"
    broken.write_bytes(b"broken")
    window.open_source(broken)
    wait_for(app, lambda: window._thread is None)
    assert window.media is previous and window._loading_workspace is None


def test_save_then_close_waits_for_project_write(app, window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    source, project = tmp_path / "save.wav", tmp_path / "saved.noteflow"
    write_wave(source, 1, [(0, .5, 60)])
    window.open_source(source)
    wait_for(app, lambda: window._thread is None)
    window._mark_dirty()
    monkeypatch.setattr(window, "_confirm_discard", desktop.MainWindow._confirm_discard.__get__(window))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.Cancel)
    window.close()
    assert window.isVisible() and window.media
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.Save)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(project), ""))
    window.close()
    wait_for(app, lambda: window._thread is None and not window.isVisible())
    assert project.is_file()


def test_ux_batch_edit_playhead_uncertain_and_calibration_visibility(app, window, tmp_path):
    from PySide6.QtCore import QItemSelectionModel
    from noteflow.options import AnalysisOptions, UncertainRegion
    from noteflow.score import ScoreSettings, build_score

    media = MediaInfo(tmp_path / "ux.wav", 0, "pcm_s16le", "wav", 10.0)
    window._imported((media,))
    window._sync_controls()
    assert window.tune_drawer.isVisible()
    assert "微调" in window.score_view._empty_message
    window.tune_toggle.setChecked(False)
    assert not window.tune_drawer.isVisible()
    window.tune_toggle.setChecked(True)
    assert window.tune_drawer.isVisible()
    window.tune_toggle.setChecked(False)
    assert not window.tune_drawer.isVisible()

    notes = (
        NoteEvent("n1", 0.0, 0.45, 60, 0.9, 80),
        NoteEvent("n2", 0.5, 0.95, 62, 0.3, 80),
        NoteEvent("n3", 1.0, 1.45, 64, 0.9, 80),
        NoteEvent("n4", 1.5, 1.95, 65, 0.25, 80),
    )
    uncertain = (UncertainRegion(0.5, 0.95, "弱"), UncertainRegion(1.5, 1.95, "弱"))
    analysis = AnalysisResult(media, 10.0, notes, BeatEstimate(120, 0, True), 0.0,
                              AnalysisOptions("instrument", 36, 96, "original"), uncertain)
    window._generated(desktop.GeneratedScore(analysis, build_score(notes, ScoreSettings(120, 0, 0), 1)))
    window._sync_controls()

    assert window.score_view._uncertain_notes == {"n2", "n4"}
    assert not window.next_uncertain_button.isHidden()

    # Clicking a note while stopped sets playhead.
    window._score_clicked("n3")
    assert window._playhead_ms == 1000

    # Calibration bar hides on Note Editor tab and returns on Score tab.
    window.calibration_toggle.setChecked(True)
    assert window.calibration_bar.isVisible()
    window.tabs.setCurrentIndex(1)
    assert not window.calibration_bar.isVisible()
    assert window.next_uncertain_button.isVisible()
    window.tabs.setCurrentIndex(0)
    assert window.calibration_bar.isVisible()

    # Jump uncertain cycles through weak-evidence notes.
    window.tabs.setCurrentIndex(1)
    window.note_table.clearSelection()
    window.jump_next_uncertain()
    assert window._selected_row() == 1
    window.jump_next_uncertain()
    assert window._selected_row() == 3

    # Multi-select batch transpose and batch delete with single undo.
    window.note_table.clearSelection()
    sel = window.note_table.selectionModel()
    for row in (0, 1, 2, 3):
        sel.select(window.note_table.model().index(row, 0),
                   QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    window.transpose_note(12)
    assert [n.midi for n in window.score.melody] == [72, 74, 76, 77]
    window.undo()
    assert [n.midi for n in window.score.melody] == [60, 62, 64, 65]

    window.note_table.clearSelection()
    for row in (0, 1):
        sel.select(window.note_table.model().index(row, 0),
                   QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    window.delete_note()
    assert len(window.score.melody) == 2
    window.undo()
    assert len(window.score.melody) == 4

    # Overlap error reports conflicting note row.
    window.note_table.item(0, 1).setText("0.800")
    assert "第 2 行" in window.status.text()
    assert window.status.property("level") == "error"

    # Clear recent works cleanly.
    window.settings.setValue("projects/recent", [str(tmp_path / "a.noteflow")])
    window._load_recent()
    assert window.recent_list.count() == 1
    window.clear_recent()
    assert window.recent_list.count() == 0

    # Opening a missing project removes it from recent and shows a clear error.
    missing = tmp_path / "deleted.noteflow"
    window.settings.setValue("projects/recent", [str(missing)])
    window._load_recent()
    window._open_project(missing)
    assert "找不到项目文件" in window.status.text()
    assert window.status.property("level") == "error"
    assert window.recent_list.count() == 0

    # Drag-and-drop rejects directories and unsupported files, accepts supported files.
    from PySide6.QtCore import QMimeData, QPoint, QUrl
    from PySide6.QtGui import QDragEnterEvent

    def try_drag(path: Path) -> bool:
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path))])
        event = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, mime,
                                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        window.dragEnterEvent(event)
        return event.isAccepted()

    flac = tmp_path / "unsupported.flac"
    flac.write_bytes(b"fLaC")
    wav_file = tmp_path / "ok.wav"
    wav_file.write_bytes(b"RIFF")
    proj_file = tmp_path / "ok.noteflow"
    proj_file.write_bytes(b"PK")
    assert not try_drag(tmp_path)
    assert not try_drag(flac)
    assert try_drag(wav_file)
    assert try_drag(proj_file)

    # Close project returns cleanly to the start page.
    window.close_project()
    assert window.start_page.isVisible() and window.media is None


def test_desktop_polyphonic_mode_engine_selection_and_project_roundtrip(app, window, tmp_path, monkeypatch):
    from noteflow.options import AnalysisOptions
    from noteflow.score import ScoreSettings, build_score

    source = tmp_path / "chord.wav"
    write_wave(source, 2, [(0, 1, 60)])
    media = MediaInfo(source, 0, "pcm_s16le", "wav", 2.0)
    chords = (
        NoteEvent("c1", 0.0, 1.0, 60, 0.9, 90, 0),
        NoteEvent("c2", 0.0, 1.0, 64, 0.9, 88, 0),
        NoteEvent("c3", 0.0, 1.0, 67, 0.9, 86, 48),
    )
    captured = {}

    def fake_pipeline(media_arg, options, **kwargs):
        captured["options"] = options
        captured["inference_python"] = kwargs.get("inference_python")
        analysis = AnalysisResult(media_arg, 2.0, chords, BeatEstimate(120, 0, True), options=options)
        return pipeline.PipelineResult(analysis, None)

    monkeypatch.setattr(desktop, "run_pipeline", fake_pipeline)
    window._imported((media,))
    select_track(window, "original")
    window.output_mode.setCurrentIndex(window.output_mode.findData("polyphonic"))
    window.engine_picker.setCurrentIndex(window.engine_picker.findData("piano"))
    window.dereverb_check.setChecked(True)
    window._sync_controls()
    assert "钢琴专用" in window.source_pill.text()
    assert "复调" in window.source_pill.text()
    assert "去混响" in window.source_pill.text()

    window.generate()
    wait_for(app, lambda: window._thread is None and window.score is not None)
    assert captured["options"] == AnalysisOptions("instrument", 21, 108, "original", mode="polyphonic", engine="piano", dereverb=True)
    assert window.score.polyphonic is True
    assert len(window.score.playback_notes) == 3
    assert window.note_table.rowCount() == 3
    assert "弦乐合奏" in window.note_table.item(0, 3).text() or "钢琴" in window.note_table.item(0, 3).text()
    assert window._preserve_programs() is True

    # Polyphonic mode allows overlapping note edits and adding stacked chord notes.
    window.note_table.item(1, 0).setText("0.000")
    window.note_table.item(1, 1).setText("1.200")
    assert window.status.property("level") != "error"
    assert len(window.score.playback_notes) == 3
    assert window.score.playback_notes[1].end_s == pytest.approx(1.2)
    window._select_note(window.score.playback_notes[0].id)
    window.add_note()
    assert len(window.score.playback_notes) == 4
    window.undo()
    assert len(window.score.playback_notes) == 3

    # Save and reopen preserves polyphonic mode, engine, and note programs.
    project_file = tmp_path / "poly.noteflow"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(project_file), ""))
    window.save_project()
    wait_for(app, lambda: window._thread is None and project_file.is_file())
    window.close_project()
    assert window.output_mode.currentData() == "melody"
    assert window.engine_picker.currentData() == "auto"

    window._open_project(project_file)
    wait_for(app, lambda: window._thread is None and window.score is not None)
    assert window.output_mode.currentData() == "polyphonic"
    assert window.engine_picker.currentData() == "piano"
    assert window.score.polyphonic is True
    assert len(window.score.playback_notes) == 3
    assert any(n.program == 48 for n in window.score.playback_notes)
    assert window.pitch_range.currentData() == (36, 96)


def test_polyphonic_mode_resets_conflicting_pitch_range(app, window, tmp_path):
    wav = tmp_path / "piano.wav"
    write_wave(wav, 2, [(0, 1, 60)])
    window._imported((MediaInfo(wav, 0, "pcm_s16le", "wav", 2.0),))
    select_track(window, "original")

    window.pitch_range.setCurrentIndex(1)  # 只要高音 (60, 96)
    assert window.pitch_range.currentData() == (60, 96)

    window.output_mode.setCurrentIndex(window.output_mode.findData("polyphonic"))
    assert window.pitch_range.currentData() == (36, 96)
    assert "自动恢复" in window.status.text()

    window.pitch_range.setCurrentIndex(1)
    assert window.pitch_range.currentData() == (60, 96)
    assert "可能" in window.status.text()
