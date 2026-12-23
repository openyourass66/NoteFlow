"""Native desktop workspace, editor and transport controls."""

from math import exp, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence, QLinearGradient, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QDoubleSpinBox, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QMenu, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSlider, QSpinBox, QStackedWidget, QTabBar, QTableWidget, QVBoxLayout, QWidget,
)

from .desktop_theme import COLORS, ICON_SIZE, ComboBox, apply_theme, icon
from .export import AUTO_INSTRUMENT, PROGRAMS
from .media import MAX_SECONDS, MEDIA_SUFFIXES
from .score import BPM_MAX, BPM_MIN, KEYS
from .score_view import ScoreView


def _button(layout, text, action=None, *, style="", height=32, glyph=None):
    button = QPushButton(text)
    button.setMinimumHeight(height)
    button.setObjectName(style)
    if glyph:
        button.setIcon(icon(glyph, accent_ink=style == "primary"))
        button.setIconSize(ICON_SIZE)
    if action is not None:
        button.clicked.connect(action)
    layout.addWidget(button)
    return button


def _icon_button(layout, glyph, label, action=None):
    button = _button(layout, "", action, style="icon", glyph=glyph)
    button.setFixedWidth(32)
    button.setAccessibleName(label)
    button.setToolTip(label)
    return button


def set_transport_paused(button, paused, *, stopped=False):
    if stopped:
        label = "开始播放"
        button.setIcon(icon("play"))
        button.setAccessibleName(label)
        button.setToolTip("开始播放 · Space")
        return
    label = "继续播放" if paused else "暂停播放"
    button.setIcon(icon("play" if paused else "pause"))
    button.setAccessibleName(label)
    button.setToolTip(f"{label} · Space")


def _field(layout, text, widget):
    label = QLabel(text)
    label.setBuddy(widget)
    label.setObjectName("caption")
    widget.setMinimumHeight(32)
    widget.setAccessibleName(text)
    layout.addWidget(label)
    layout.addWidget(widget)


def _divider(orientation):
    line = QFrame()
    line.setObjectName("divider")
    if orientation == Qt.Orientation.Horizontal:
        line.setFixedHeight(1)
    else:
        line.setFixedSize(1, 18)
    return line


def _menu_action(w, menu, title, action, shortcut):
    item = QAction(title, w)
    item.setShortcut(QKeySequence(shortcut))
    item.triggered.connect(action)
    w.addAction(item)
    menu.addAction(item)
    return item


class RecentListWidget(QListWidget):
    """Single-click recent projects list that also works with keyboard activation."""

    def __init__(self):
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.position().toPoint())
            if item is not None:
                self.itemActivated.emit(item)

    def mouseDoubleClickEvent(self, event):
        event.accept()


def _more_menu(w):
    menu = QMenu(w)
    w.recent_menu = menu.addMenu("最近项目")
    w.recent_menu.setToolTipsVisible(True)
    w.save_as_action = _menu_action(w, menu, "项目另存为…", lambda: w.save_project(save_as=True), "Ctrl+Shift+S")
    w.close_project_action = menu.addAction("关闭并返回启动页", w.close_project)
    menu.addSeparator()
    w.settings_action = menu.addAction("工具设置…", w.configure_tools)
    w.cloud_settings_action = menu.addAction("云端模型设置…", w.configure_review)
    w.review_report_action = menu.addAction("最近音频复核记录…", w.show_review_report)
    w.review_import_action = menu.addAction("导入复核记录…", w.choose_review_report)
    menu.addAction("使用说明", w.show_help)
    _menu_action(w, menu, "退出", w.close, "Ctrl+Q")
    return menu


def _workflow_toolbar(w):
    bar = QFrame()
    bar.setObjectName("toolbar")
    toolbar = QHBoxLayout(bar)
    toolbar.setContentsMargins(12, 6, 12, 6)
    toolbar.setSpacing(6)
    w.workflow_actions = QWidget()
    actions = QHBoxLayout(w.workflow_actions)
    actions.setContentsMargins(0, 0, 0, 0)
    actions.setSpacing(5)
    w.open_button = _button(actions, "导入音频", w.choose_source, style="quiet", glyph="import")
    w.open_button.setToolTip("导入或更换音频/视频 · Ctrl+O")
    w.open_project_button = _button(actions, "打开项目", w.choose_project, style="quiet", glyph="folder")
    w.open_project_button.setToolTip("打开 .noteflow 项目 · Ctrl+Shift+O")
    w.save_button = _button(actions, "保存", w.save_project, style="quiet", glyph="save")
    w.save_button.setToolTip("保存项目 · Ctrl+S")
    actions.addStretch()
    w.separate_button = _button(actions, "识别分轨", w.separate_tracks)
    w.separate_button.setToolTip("使用 Demucs 将单轨音频拆分为人声、贝斯、鼓和其他乐器")
    w.analysis_input = ComboBox()
    w.analysis_input.setMinimumContentsLength(8)
    w.analysis_input.setAccessibleName("分析音轨")
    w.analysis_input.setToolTip("步骤 1：选择要识别主旋律的音轨")
    w.analysis_input.currentIndexChanged.connect(w._track_changed)
    actions.addWidget(w.analysis_input)
    w.preview_track_button = _button(actions, "试听选轨", w.play_selected_track)
    w.preview_track_button.setToolTip("先听一下所选音轨是否包含清晰主旋律")
    w.pitch_range = ComboBox()
    w.pitch_range.addItem("默认音域", (36, 96))
    w.pitch_range.addItem("较高声部", (60, 96))
    w.pitch_range.addItem("中音主旋律", (55, 79))
    w.pitch_range.addItem("较低声部", (36, 72))
    w.pitch_range.addItem("自定义音域…", "custom")
    w.pitch_range.setAccessibleName("主旋律音域")
    w.pitch_range.setToolTip("识别到错误声部时，可限定音域或自定义最低/最高音后重新生成。")
    w.pitch_range.activated.connect(w._pitch_range_activated)
    actions.addWidget(w.pitch_range)
    w.lead_mode = ComboBox()
    w.lead_mode.addItem("均衡提取", ("balanced", False))
    w.lead_mode.addItem("高声部优先", ("top", False))
    w.lead_mode.addItem("高声部+居中", ("top", True))
    w.lead_mode.setAccessibleName("主旋律提取策略")
    w.lead_mode.setToolTip(
        "多声部干扰严重时：\n"
        "• 高声部优先：抑制下方和弦与内声部和声，适合钢琴/古筝/吉他独奏及多乐器合奏\n"
        "• 高声部+居中：额外抑制左右声道伴奏与和声，适合立体声流行歌/BGM"
    )
    actions.addWidget(w.lead_mode)
    w.generate_button = _button(actions, "生成简谱", w.generate, style="primary")
    w.generate_button.setToolTip("步骤 2：根据所选音轨识别主旋律 · Ctrl+G")
    toolbar.addWidget(w.workflow_actions, 1)
    w.toolbar_spacer = QWidget()
    toolbar.addWidget(w.toolbar_spacer, 1)
    w.cancel_button = _button(toolbar, "取消任务", w.cancel_job, style="quiet")
    more = _icon_button(toolbar, "more", "更多操作")
    more.setMenu(w.more_menu)
    w.top_bar = bar
    return bar


class _WelcomeWaveform(QWidget):
    """Decorative waveform for the media import card."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(118)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0, 0, -1, -1)
        tint = QLinearGradient(rect.topLeft(), rect.bottomRight())
        tint.setColorAt(0, QColor("#222943"))
        tint.setColorAt(1, QColor("#28243a"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRoundedRect(rect, 9, 9)
        center = rect.center().y()
        painter.setPen(QColor("#3a4260"))
        painter.drawLine(QPointF(16, center), QPointF(rect.right() - 16, center))
        count = 75
        for index in range(count):
            ratio = index / (count - 1)
            x = 18 + (rect.width() - 36) * ratio
            envelope = exp(-((ratio - .30) / .17) ** 2) + .70 * exp(-((ratio - .70) / .12) ** 2)
            amplitude = 2 + 38 * envelope * (.22 + .78 * abs(sin(index * 1.63)))
            color = QColor(COLORS["accent"])
            color.setAlpha(65 + int(140 * min(1, envelope)))
            painter.setPen(QPen(QBrush(color), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(x, center - amplitude), QPointF(x, center + amplitude))


def _start_page(w):
    page = QWidget()
    page.setObjectName("startPage")
    layout = QVBoxLayout(page)
    layout.setContentsMargins(20, 12, 20, 20)
    corner = QHBoxLayout()
    corner.addStretch()
    w.start_settings = _button(corner, "工具设置…", w.configure_tools, style="quiet", height=30)
    w.start_more = _icon_button(corner, "more", "更多操作")
    w.start_more.setMenu(w.more_menu)
    layout.addLayout(corner)
    layout.addStretch(4)
    card = QFrame()
    card.setObjectName("startCard")
    card.setFixedWidth(536)
    content = QVBoxLayout(card)
    content.setContentsMargins(24, 24, 24, 24)
    content.setSpacing(8)
    content.addWidget(_WelcomeWaveform())
    content.addSpacing(8)
    title = QLabel("从音频生成简谱")
    title.setObjectName("startTitle")
    content.addWidget(title)
    hint = QLabel("将音频、视频或 .noteflow 项目拖入窗口，或从本地选择文件")
    hint.setObjectName("hint")
    content.addWidget(hint)
    content.addSpacing(7)
    actions = QHBoxLayout()
    actions.setSpacing(8)
    w.start_import = _button(actions, "导入媒体", w.choose_source, style="primary", height=38, glyph="import")
    w.start_open_project = _button(actions, "打开项目", w.choose_project, height=38, glyph="folder")
    actions.addStretch()
    content.addLayout(actions)
    limit_label = f"{MAX_SECONDS // 60} 分钟" if MAX_SECONDS % 60 == 0 else f"{MAX_SECONDS} 秒"
    formats = QLabel(" · ".join(suffix[1:].upper() for suffix in MEDIA_SUFFIXES) + f"  |  最大 1 GB · {limit_label}")
    formats.setObjectName("caption")
    content.addWidget(formats)

    w.start_recent = QWidget()
    recent = QVBoxLayout(w.start_recent)
    recent.setContentsMargins(0, 10, 0, 0)
    recent.setSpacing(6)
    recent_header = QHBoxLayout()
    heading = QLabel("最近项目")
    heading.setObjectName("recentTitle")
    recent_header.addWidget(heading)
    recent_header.addStretch()
    w.clear_recent_button = _button(recent_header, "清空", w.clear_recent, style="quiet", height=24)
    w.clear_recent_button.setToolTip("清空最近项目列表（不会删除本地文件）")
    recent.addLayout(recent_header)
    w.recent_list = RecentListWidget()
    w.recent_list.setObjectName("recent")
    w.recent_list.setAccessibleName("最近项目")
    w.recent_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    w.recent_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    w.recent_list.itemActivated.connect(lambda item: w.open_source(item.data(Qt.ItemDataRole.UserRole)))
    recent.addWidget(w.recent_list)
    content.addWidget(w.start_recent)
    layout.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
    layout.addStretch(5)
    return page


def _score_workspace(w):
    surface = QWidget()
    surface.setObjectName("workspace")
    workspace = QVBoxLayout(surface)
    workspace.setContentsMargins(0, 0, 0, 0)
    workspace.setSpacing(0)
    toolbar = QWidget()
    toolbar.setObjectName("editorTools")
    tools = QHBoxLayout(toolbar)
    tools.setContentsMargins(12, 5, 12, 5)
    tools.setSpacing(6)
    w.tabs = QTabBar()
    w.tabs.setExpanding(False)
    w.tabs.setDrawBase(False)
    w.tabs.setAccessibleName("制谱视图")
    w.tabs.addTab("数字简谱")
    w.tabs.addTab("音符编辑")
    tools.addWidget(w.tabs)
    tools.addWidget(_divider(Qt.Orientation.Vertical))
    w.undo_button = _icon_button(tools, "undo", "撤销 · Ctrl+Z", w.undo)
    w.redo_button = _icon_button(tools, "redo", "重做 · Ctrl+Y", w.redo)
    tools.addStretch()

    w.zoom_controls = QWidget()
    zoom_row = QHBoxLayout(w.zoom_controls)
    zoom_row.setContentsMargins(0, 0, 0, 0)
    zoom_row.setSpacing(2)
    w.zoom_out_button = _button(zoom_row, "−", lambda: w.score_view.set_zoom(w.score_view.zoom - 0.1), style="quiet", height=28)
    w.zoom_out_button.setFixedWidth(28)
    w.zoom_out_button.setToolTip("缩小简谱字号（Ctrl + 滚轮）")
    w.zoom_label = QLabel("100%")
    w.zoom_label.setObjectName("caption")
    w.zoom_label.setFixedWidth(38)
    w.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    zoom_row.addWidget(w.zoom_label)
    w.zoom_in_button = _button(zoom_row, "+", lambda: w.score_view.set_zoom(w.score_view.zoom + 0.1), style="quiet", height=28)
    w.zoom_in_button.setFixedWidth(28)
    w.zoom_in_button.setToolTip("放大简谱字号（Ctrl + 滚轮）")
    tools.addWidget(w.zoom_controls)
    tools.addWidget(_divider(Qt.Orientation.Vertical))

    w.review_button = _button(tools, "音频复核…", w.review_audio, style="quiet")
    w.review_button.setAccessibleName("云端音频复核")
    w.review_button.setToolTip("实验功能：对照原曲和演奏进行有上限的云端复核，开始前设置范围与接口")
    w.calibration_toggle = _button(tools, "节奏与调号", style="quiet")
    w.calibration_toggle.setAccessibleName("节奏与调号")
    w.calibration_toggle.setCheckable(True)
    w.export_button = _button(tools, "导出", style="export")
    menu = QMenu(w.export_button)
    w.txt_action = menu.addAction("导出 TXT…", lambda: w.export(False))
    w.midi_action = menu.addAction("导出 MIDI…", lambda: w.export(True))
    w.audio_export_action = menu.addAction("导出音频…", w.export_audio)
    w.export_button.setMenu(menu)
    workspace.addWidget(toolbar)
    workspace.addWidget(_divider(Qt.Orientation.Horizontal))

    w.calibration_bar = QWidget()
    w.calibration_bar.setObjectName("calibration")
    controls = QHBoxLayout(w.calibration_bar)
    controls.setContentsMargins(16, 8, 16, 8)
    controls.setSpacing(8)
    w.bpm = QDoubleSpinBox()
    w.bpm.setRange(BPM_MIN, BPM_MAX)
    w.bpm.setDecimals(1)
    w.bpm.setValue(120)
    w.offset = QDoubleSpinBox()
    w.offset.setDecimals(3)
    w.offset.setSingleStep(0.01)
    w.key = ComboBox()
    w.key.addItems(KEYS)
    _field(controls, "BPM", w.bpm)
    _field(controls, "首拍 / 秒", w.offset)
    _field(controls, "主音", w.key)
    w.apply_button = _button(controls, "应用校准", w.apply_calibration, height=32)
    controls.addStretch()
    w.calibration_bar.hide()
    w.bpm.valueChanged.connect(w._update_offset_limit)
    w._update_offset_limit()
    w.calibration_toggle.toggled.connect(w._sync_calibration_visibility)
    workspace.addWidget(w.calibration_bar)

    w.score_view = ScoreView()
    w.score_view.zoom_changed.connect(lambda z: w.zoom_label.setText(f"{round(z * 100)}%"))
    w.score_scroll = QScrollArea()
    w.score_scroll.setObjectName("scoreScroll")
    w.score_scroll.setAccessibleName("简谱视图")
    w.score_scroll.setWidgetResizable(True)
    w.score_scroll.setWidget(w.score_view)
    w.score_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    pages = QStackedWidget()
    pages.addWidget(w.score_scroll)
    pages.addWidget(_note_editor(w))
    def tab_changed(index):
        pages.setCurrentIndex(index)
        w.zoom_controls.setVisible(index == 0)
        w._sync_calibration_visibility()
    w.tabs.currentChanged.connect(tab_changed)
    workspace.addWidget(pages, 1)
    workspace.addWidget(_player(w))
    return surface


def _note_editor(w):
    editor = QWidget()
    edit_layout = QVBoxLayout(editor)
    edit_layout.setContentsMargins(12, 10, 12, 10)
    edit_layout.setSpacing(8)
    edit_actions = QHBoxLayout()
    edit_actions.setSpacing(6)
    w.add_note_button = _button(edit_actions, "添加", w.add_note)
    w.delete_note_button = _button(edit_actions, "删除", w.delete_note)
    w.delete_note_button.setToolTip("删除选中音符（支持多选）· Delete")
    w.lower_button = _button(edit_actions, "− 半音", lambda: w.transpose_note(-1))
    w.higher_button = _button(edit_actions, "+ 半音", lambda: w.transpose_note(1))
    w.down_octave_button = _button(edit_actions, "− 八度", lambda: w.transpose_note(-12))
    w.up_octave_button = _button(edit_actions, "+ 八度", lambda: w.transpose_note(12))
    edit_actions.addWidget(_divider(Qt.Orientation.Vertical))
    w.play_from_note_button = _button(edit_actions, "从选中起播", w.play_from_selected_note, glyph="play")
    w.play_from_note_button.setToolTip("从当前选中音符的起始时间开始试听")
    w.next_uncertain_button = _button(edit_actions, "下一个待复核", w.jump_next_uncertain, style="warning")
    w.next_uncertain_button.setToolTip("快速跳转到下一个音高证据偏弱的音符")
    w.next_uncertain_button.hide()
    edit_actions.addStretch()
    w.selection_hint = QLabel("支持 Shift / Ctrl 多选批量移调或删除")
    w.selection_hint.setObjectName("caption")
    edit_actions.addWidget(w.selection_hint)
    edit_layout.addLayout(edit_actions)

    w.note_table = QTableWidget(0, 5)
    w.note_table.setHorizontalHeaderLabels(("开始 / 秒", "结束 / 秒", "音高 / MIDI", "音名 / 状态", "力度"))
    header = w.note_table.horizontalHeader()
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
    header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
    w.note_table.setColumnWidth(0, 120)
    w.note_table.setColumnWidth(1, 120)
    w.note_table.setColumnWidth(2, 110)
    w.note_table.setColumnWidth(4, 90)
    w.note_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    w.note_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    w.note_table.setAlternatingRowColors(True)
    w.note_table.setShowGrid(False)
    w.note_table.verticalHeader().setDefaultSectionSize(34)
    w.note_table.verticalHeader().setVisible(False)
    w.note_table.setMinimumHeight(120)
    w.note_table.setToolTip("双击单元格修改音符；可多选行批量移调或按 Delete 删除。")
    w.note_table.setAccessibleName("旋律音符编辑")
    w.note_table.cellChanged.connect(w.edit_note)
    w.note_table.itemSelectionChanged.connect(w._note_selected)
    edit_layout.addWidget(w.note_table)
    delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), w.note_table, w.delete_note)
    delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    return editor


def _player(w):
    player = QFrame()
    player.setObjectName("toolbar")
    layout = QVBoxLayout(player)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    layout.addWidget(_divider(Qt.Orientation.Horizontal))
    transport = QHBoxLayout()
    transport.setContentsMargins(12, 7, 12, 7)
    transport.setSpacing(7)
    w.pause_button = _icon_button(transport, "play", "开始播放 · Space", w.toggle_pause)
    w.stop_button = _icon_button(transport, "stop", "停止播放", w.stop_playback)

    track_group = QFrame()
    track_group.setObjectName("tracks")
    tracks = QHBoxLayout(track_group)
    tracks.setContentsMargins(3, 3, 3, 3)
    tracks.setSpacing(2)
    w.original_button = _button(tracks, "原曲", w.play_original, style="track", height=26)
    tracks.addWidget(_divider(Qt.Orientation.Vertical))
    w.play_button = _button(tracks, "演奏", w.play, style="track", height=26)
    w.track_buttons = (w.original_button, w.play_button)
    for button in w.track_buttons:
        button.setCheckable(True)
        button.setAccessibleName(f"播放{button.text()}")
        button.setToolTip(button.accessibleName())
    w.play_button.setToolTip("用当前音色演奏主旋律，保留原始节奏和停顿")
    transport.addWidget(track_group)

    w.playing_badge = QLabel()
    w.playing_badge.setObjectName("playingBadge")
    w.playing_badge.hide()
    transport.addWidget(w.playing_badge)

    w.timeline = QSlider(Qt.Orientation.Horizontal)
    w.timeline.setMinimumHeight(24)
    w.timeline.setAccessibleName("播放进度")
    w.timeline.sliderReleased.connect(w.seek)
    transport.addWidget(w.timeline, 1)
    w.time_label = QLabel("00:00 / 00:00")
    w.time_label.setObjectName("time")
    transport.addWidget(w.time_label)
    transport.addWidget(_divider(Qt.Orientation.Vertical))
    w.instrument = ComboBox()
    w.instrument.addItems((AUTO_INSTRUMENT, *PROGRAMS))
    w.instrument.setAccessibleName("演奏音色")
    w.instrument.setToolTip("自动匹配原曲主旋律的音色，也可手动选择。")
    _field(transport, "音色", w.instrument)
    w.instrument.currentIndexChanged.connect(w._change_instrument)
    w.rate = ComboBox()
    w.rate.addItems(("0.5×", "0.75×", "1.0×", "1.25×", "1.5×"))
    w.rate.setCurrentIndex(2)
    w.rate.currentIndexChanged.connect(w.change_rate)
    w.rate.setMinimumHeight(32)
    w.rate.setAccessibleName("播放速度")
    w.rate.setToolTip("播放速度")
    transport.addWidget(w.rate)
    transport.addWidget(_divider(Qt.Orientation.Vertical))
    w.volume = QSlider(Qt.Orientation.Horizontal)
    w.volume.setRange(0, 100)
    w.volume.setValue(65)
    w.volume.setFixedWidth(64)
    w.volume.setAccessibleName("播放音量")
    w.volume.setToolTip("播放音量")
    w.volume.valueChanged.connect(lambda value: w._audio.setVolume(value / 100))
    volume_icon = QLabel()
    volume_icon.setPixmap(icon("volume").pixmap(ICON_SIZE, player.devicePixelRatioF()))
    volume_icon.setBuddy(w.volume)
    transport.addWidget(volume_icon)
    transport.addWidget(w.volume)
    layout.addLayout(transport)
    return player


def build_interface(w):
    apply_theme(w)
    central = QWidget()
    w.setCentralWidget(central)
    layout = QVBoxLayout(central)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    w.more_menu = _more_menu(w)
    layout.addWidget(_workflow_toolbar(w))
    w.top_divider = _divider(Qt.Orientation.Horizontal)
    layout.addWidget(w.top_divider)
    w.pages = QStackedWidget()
    w.start_page = _start_page(w)
    w.editor_page = _score_workspace(w)
    w.pages.addWidget(w.start_page)
    w.pages.addWidget(w.editor_page)
    layout.addWidget(w.pages, 1)

    feedback = QHBoxLayout()
    feedback.setContentsMargins(12, 4, 12, 5)
    feedback.setSpacing(8)
    w.status = QLabel()
    w.status.setTextFormat(Qt.TextFormat.PlainText)
    w.status.setWordWrap(True)
    w.status.setObjectName("status")
    w.status.setProperty("level", "info")
    w.status.setMinimumHeight(20)
    w.progress = QProgressBar()
    w.progress.setRange(0, 0)
    w.progress.setTextVisible(False)
    w.progress.setFixedSize(96, 6)
    w.progress.setAccessibleName("后台任务进度")
    w.source_label = QLabel()
    w.source_label.setObjectName("caption")
    w.source_label.hide()
    feedback.addWidget(w.status, 1)
    feedback.addWidget(w.progress)
    feedback.addWidget(w.source_label)
    layout.addLayout(feedback)

    for shortcut, button in (("Ctrl+O", w.open_button), ("Ctrl+Shift+O", w.open_project_button),
                             ("Ctrl+S", w.save_button), ("Ctrl+G", w.generate_button),
                             ("Ctrl+Z", w.undo_button), ("Ctrl+Y", w.redo_button), ("Escape", w.cancel_button)):
        QShortcut(QKeySequence(shortcut), w, button.click)
        if not button.toolTip():
            button.setToolTip(shortcut)

    def switch_editor_tab():
        if w.editor_page.isVisible():
            w.tabs.setCurrentIndex(1 - w.tabs.currentIndex())

    for shortcut in ("Ctrl+Tab", "Ctrl+Shift+Tab"):
        QShortcut(QKeySequence(shortcut), w, switch_editor_tab)

    def space_playback():
        if not w.editor_page.isVisible():
            return
        focused = w.focusWidget()
        if isinstance(focused, (QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox)):
            return
        if w.pause_button.isEnabled():
            w.toggle_pause()

    QShortcut(QKeySequence(Qt.Key.Key_Space), w, space_playback)
    w.start_import.setFocus()
