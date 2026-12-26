"""Minimalist studio workspace, collapsible fine-tune drawer and transport bar."""

from math import exp, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence, QLinearGradient, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDoubleSpinBox, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QMenu, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSlider, QSpinBox, QStackedWidget, QTabBar, QTableWidget, QVBoxLayout, QWidget,
)

from .desktop_theme import COLORS, ICON_SIZE, ComboBox, apply_theme, icon
from .export import AUTO_INSTRUMENT, PROGRAMS
from .media import MAX_SECONDS, MEDIA_SUFFIXES
from .score import BPM_MAX, BPM_MIN, KEYS
from .score_view import ScoreView


def _button(layout, text, action=None, *, style="", height=34, glyph=None):
    button = QPushButton(text)
    button.setMinimumHeight(height)
    button.setObjectName(style)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if glyph:
        button.setIcon(icon(glyph, accent_ink=style in ("primary", "playCircle")))
        button.setIconSize(ICON_SIZE)
    if action is not None:
        button.clicked.connect(action)
    if layout is not None:
        layout.addWidget(button)
    return button


def _icon_button(layout, glyph, label, action=None, *, size=34, style="icon"):
    button = _button(layout, "", action, style=style, height=size, glyph=glyph)
    button.setFixedSize(size, size)
    button.setAccessibleName(label)
    button.setToolTip(label)
    return button


def set_transport_paused(button, paused, *, stopped=False):
    accent = button.objectName() == "playCircle"
    if stopped:
        label = "开始播放"
        button.setIcon(icon("play", accent_ink=accent))
        button.setAccessibleName(label)
        button.setToolTip("开始播放 · Space")
        return
    label = "继续播放" if paused else "暂停播放"
    button.setIcon(icon("play" if paused else "pause", accent_ink=accent))
    button.setAccessibleName(label)
    button.setToolTip(f"{label} · Space")


def _field(layout, text, widget):
    label = QLabel(text)
    label.setBuddy(widget)
    label.setObjectName("caption")
    widget.setMinimumHeight(34)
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
    w.open_project_action = _menu_action(w, menu, "打开项目…", w.choose_project, "Ctrl+Shift+O")
    w.recent_menu = menu.addMenu("最近项目")
    w.recent_menu.setToolTipsVisible(True)
    w.save_as_action = _menu_action(w, menu, "项目另存为…", lambda: w.save_project(save_as=True), "Ctrl+Shift+S")
    w.close_project_action = menu.addAction("关闭并返回首页", w.close_project)
    menu.addSeparator()
    w.settings_action = menu.addAction("工具与音源设置…", w.configure_tools)
    w.cloud_settings_action = menu.addAction("云端复核设置…", w.configure_review)
    w.review_report_action = menu.addAction("最近音频复核记录…", w.show_review_report)
    w.review_import_action = menu.addAction("导入复核记录…", w.choose_review_report)
    menu.addSeparator()
    menu.addAction("使用说明", w.show_help)
    _menu_action(w, menu, "退出", w.close, "Ctrl+Q")
    return menu


def _workflow_toolbar(w):
    bar = QFrame()
    bar.setObjectName("toolbar")
    bar.setFixedHeight(56)
    toolbar = QHBoxLayout(bar)
    toolbar.setContentsMargins(16, 8, 16, 8)
    toolbar.setSpacing(10)

    w.workflow_actions = QWidget()
    actions = QHBoxLayout(w.workflow_actions)
    actions.setContentsMargins(0, 0, 0, 0)
    actions.setSpacing(8)

    w.open_button = _button(actions, "导入", w.choose_source, style="quiet", height=34, glyph="import")
    w.open_button.setToolTip("导入新的音频或视频 · Ctrl+O")
    w.open_project_button = _icon_button(actions, "folder", "打开项目 · Ctrl+Shift+O", w.choose_project)
    w.save_button = _icon_button(actions, "save", "保存项目 · Ctrl+S", w.save_project)
    actions.addWidget(_divider(Qt.Orientation.Vertical))

    w.doc_title = QLabel("未打开文件")
    w.doc_title.setObjectName("docTitle")
    actions.addWidget(w.doc_title)

    w.source_pill = _button(actions, "自动", lambda: w.tune_toggle.setChecked(True), style="pill", height=26)
    w.source_pill.setToolTip("当前识别的声音来源；点击可在「微调」中切换")
    w.source_pill.hide()

    actions.addStretch(1)

    w.zoom_controls = QWidget()
    zoom_row = QHBoxLayout(w.zoom_controls)
    zoom_row.setContentsMargins(0, 0, 0, 0)
    zoom_row.setSpacing(2)
    w.zoom_out_button = _button(zoom_row, "−", lambda: w.score_view.set_zoom(w.score_view.zoom - 0.1), style="quiet", height=28)
    w.zoom_out_button.setFixedWidth(28)
    w.zoom_out_button.setToolTip("缩小简谱字号（Ctrl + 滚轮）")
    w.zoom_label = QLabel("100%")
    w.zoom_label.setObjectName("caption")
    w.zoom_label.setFixedWidth(40)
    w.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    zoom_row.addWidget(w.zoom_label)
    w.zoom_in_button = _button(zoom_row, "+", lambda: w.score_view.set_zoom(w.score_view.zoom + 0.1), style="quiet", height=28)
    w.zoom_in_button.setFixedWidth(28)
    w.zoom_in_button.setToolTip("放大简谱字号（Ctrl + 滚轮）")
    actions.addWidget(w.zoom_controls)

    w.tune_toggle = _button(actions, "微调", style="quiet", height=34, glyph="sliders")
    w.tune_toggle.setCheckable(True)
    w.tune_toggle.setToolTip("展开或收起音轨、节奏、调号与音符微调面板")

    w.export_button = _button(actions, "导出", style="export", height=34, glyph="export")
    export_menu = QMenu(w.export_button)
    w.txt_action = export_menu.addAction("导出数字简谱 (TXT)…", lambda: w.export(False))
    w.midi_action = export_menu.addAction("导出 MIDI 乐谱…", lambda: w.export(True))
    w.audio_export_action = export_menu.addAction("导出演奏 / 分轨音频 (WAV)…", w.export_audio)
    w.export_button.setMenu(export_menu)

    toolbar.addWidget(w.workflow_actions, 1)
    w.toolbar_spacer = QWidget()
    toolbar.addWidget(w.toolbar_spacer, 1)
    w.cancel_button = _button(toolbar, "取消任务", w.cancel_job, style="warning", height=32)
    more = _icon_button(toolbar, "more", "更多操作")
    more.setMenu(w.more_menu)
    w.top_bar = bar
    return bar


class _WelcomeWaveform(QWidget):
    """Layered acoustic waveform artwork for the start drop zone."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(104)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0, 0, -1, -1)
        center = rect.center().y()
        painter.setPen(QColor(COLORS["line"]))
        painter.drawLine(QPointF(24, center), QPointF(rect.right() - 24, center))

        gradient = QLinearGradient(rect.left(), 0, rect.right(), 0)
        gradient.setColorAt(0.0, QColor("#5b7cfa"))
        gradient.setColorAt(0.5, QColor("#8ea7ff"))
        gradient.setColorAt(1.0, QColor("#5cd6a0"))

        count = 64
        for index in range(count):
            ratio = index / (count - 1)
            x = 28 + (rect.width() - 56) * ratio
            envelope = (
                exp(-((ratio - 0.28) / 0.16) ** 2)
                + 0.85 * exp(-((ratio - 0.54) / 0.14) ** 2)
                + 0.65 * exp(-((ratio - 0.78) / 0.12) ** 2)
            )
            amplitude = 3 + 34 * envelope * (0.25 + 0.75 * abs(sin(index * 1.48)))
            pen = QPen(QBrush(gradient), 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setOpacity(0.32 + 0.68 * min(1.0, envelope))
            painter.drawLine(QPointF(x, center - amplitude), QPointF(x, center + amplitude))
        painter.setOpacity(1.0)


def _start_page(w):
    page = QWidget()
    page.setObjectName("startPage")
    layout = QVBoxLayout(page)
    layout.setContentsMargins(28, 18, 28, 24)

    top_bar = QHBoxLayout()
    brand_icon = QLabel()
    brand_icon.setPixmap(icon("music").pixmap(ICON_SIZE, page.devicePixelRatioF()))
    top_bar.addWidget(brand_icon)
    brand_title = QLabel("NoteFlow")
    brand_title.setObjectName("brandTitle")
    top_bar.addWidget(brand_title)
    brand_tag = QLabel("本地智能扒谱")
    brand_tag.setObjectName("brandTag")
    top_bar.addWidget(brand_tag)
    top_bar.addStretch()
    w.start_settings = _button(top_bar, "工具设置", w.configure_tools, style="quiet", height=32)
    w.start_more = _icon_button(top_bar, "more", "更多操作", size=32)
    w.start_more.setMenu(w.more_menu)
    layout.addLayout(top_bar)

    layout.addStretch(3)

    card = QFrame()
    card.setObjectName("startCard")
    card.setFixedWidth(640)
    content = QVBoxLayout(card)
    content.setContentsMargins(28, 28, 28, 28)
    content.setSpacing(18)

    w.drop_zone = QFrame()
    w.drop_zone.setObjectName("dropZone")
    drop_layout = QVBoxLayout(w.drop_zone)
    drop_layout.setContentsMargins(28, 24, 28, 26)
    drop_layout.setSpacing(10)
    drop_layout.addWidget(_WelcomeWaveform())

    title = QLabel("把音频拖进来，选轨生成简谱")
    title.setObjectName("startTitle")
    title.setAlignment(Qt.AlignmentFlag.AlignCenter)
    drop_layout.addWidget(title)

    hint = QLabel("无需任何音乐参数配置 · 自动提取主旋律并可直接演奏对照")
    hint.setObjectName("hint")
    hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
    drop_layout.addWidget(hint)
    drop_layout.addSpacing(8)

    actions = QHBoxLayout()
    actions.setSpacing(10)
    actions.addStretch()
    w.start_import = _button(actions, "选择音频或视频", w.choose_source, style="primary", height=44, glyph="import")
    w.start_import.setMinimumWidth(180)
    w.start_open_project = _button(actions, "打开项目", w.choose_project, height=44, glyph="folder")
    actions.addStretch()
    drop_layout.addLayout(actions)
    drop_layout.addSpacing(4)

    limit_label = f"{MAX_SECONDS // 60} 分钟" if MAX_SECONDS % 60 == 0 else f"{MAX_SECONDS} 秒"
    formats = QLabel(" · ".join(suffix[1:].upper() for suffix in MEDIA_SUFFIXES) + f"  ·  单文件最大 1 GB / {limit_label}")
    formats.setObjectName("caption")
    formats.setAlignment(Qt.AlignmentFlag.AlignCenter)
    drop_layout.addWidget(formats)

    content.addWidget(w.drop_zone)

    w.start_recent = QWidget()
    recent = QVBoxLayout(w.start_recent)
    recent.setContentsMargins(2, 0, 2, 0)
    recent.setSpacing(8)
    recent_header = QHBoxLayout()
    heading = QLabel("最近项目")
    heading.setObjectName("recentTitle")
    recent_header.addWidget(heading)
    recent_header.addStretch()
    w.clear_recent_button = _button(recent_header, "清空", w.clear_recent, style="quiet", height=26)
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
    layout.addStretch(4)
    return page


def _drawer_section(title: str) -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("drawerSection")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 14)
    layout.setSpacing(10)
    heading = QLabel(title)
    heading.setObjectName("sectionTitle")
    layout.addWidget(heading)
    return frame, layout


def _tune_drawer(w):
    drawer = QFrame()
    drawer.setObjectName("drawer")
    drawer.setFixedWidth(308)
    outer = QVBoxLayout(drawer)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)

    header = QHBoxLayout()
    header.setContentsMargins(16, 12, 12, 12)
    header.setSpacing(6)
    title = QLabel("识别与微调")
    title.setObjectName("sectionTitle")
    header.addWidget(title)
    header.addStretch()
    w.undo_button = _icon_button(header, "undo", "撤销 · Ctrl+Z", w.undo, size=30)
    w.redo_button = _icon_button(header, "redo", "重做 · Ctrl+Y", w.redo, size=30)
    close_btn = _icon_button(header, "close", "收起微调面板", lambda: w.tune_toggle.setChecked(False), size=30)
    close_btn.setObjectName("icon")
    outer.addLayout(header)
    outer.addWidget(_divider(Qt.Orientation.Horizontal))

    scroll = QScrollArea()
    scroll.setObjectName("drawerScroll")
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    body = QWidget()
    body.setStyleSheet("background: transparent;")
    sections = QVBoxLayout(body)
    sections.setContentsMargins(14, 14, 14, 16)
    sections.setSpacing(12)

    # Section 1: Track & re-transcription
    track_card, track_box = _drawer_section("选声音 & 生成简谱")
    track_hint = QLabel("最适合纯钢琴、人声/清唱与清晰单乐器独奏。先选一条想扒的声音（可点试听），其余保持「自动」即可；复杂多乐器混音仅供参考。")
    track_hint.setObjectName("caption")
    track_hint.setWordWrap(True)
    track_box.addWidget(track_hint)

    track_row = QHBoxLayout()
    track_row.setSpacing(6)
    w.analysis_input = ComboBox()
    w.analysis_input.setMinimumHeight(34)
    w.analysis_input.setAccessibleName("分析音轨")
    w.analysis_input.setToolTip("选择要识别的声音（比如原曲、单独的人声，或单独的伴奏）")
    w.analysis_input.currentIndexChanged.connect(w._track_changed)
    track_row.addWidget(w.analysis_input, 1)
    w.preview_track_button = _button(track_row, "试听", w.play_selected_track, height=34)
    w.preview_track_button.setToolTip("先听一下当前选中的声音，确认是不是你想扒的那一段")
    track_box.addLayout(track_row)

    w.output_mode = ComboBox()
    w.output_mode.setMinimumHeight(34)
    w.output_mode.addItem("只抓一条主旋律（跟唱 / 单手弹）", "melody")
    w.output_mode.addItem("保留全部和弦伴奏（钢琴 / 完整还原）", "polyphonic")
    w.output_mode.setAccessibleName("输出模式")
    w.output_mode.setToolTip("简谱页只显示清晰的主旋律；选第二项时，点击演奏和导出 MIDI 会保留左右手和弦与伴奏")
    w.output_mode.currentIndexChanged.connect(w._output_mode_changed)
    track_box.addWidget(w.output_mode)

    w.engine_picker = ComboBox()
    w.engine_picker.setMinimumHeight(34)
    w.engine_picker.addItem("自动选择模型（推荐，省心）", "auto")
    w.engine_picker.addItem("纯钢琴专用（钢琴独奏最准）", "piano")
    w.engine_picker.addItem("纯人声专用（唱歌 / 哼唱）", "vocal")
    w.engine_picker.addItem("多乐器通用（吉他 / 合奏等）", "multi")
    w.engine_picker.addItem("快速通用（速度快、兜底）", "basic")
    w.engine_picker.setAccessibleName("识别引擎")
    w.engine_picker.setToolTip("软件会自动挑选合适的 AI 模型；觉得不准时可以手动换一个对比试试")
    w.engine_picker.currentIndexChanged.connect(w._sync_controls)
    track_box.addWidget(w.engine_picker)

    w.pitch_range = ComboBox()
    w.pitch_range.setMinimumHeight(34)
    w.pitch_range.addItem("声音高低：自动（推荐）", (36, 96))
    w.pitch_range.addItem("只要高音（过滤低音鼓 / 伴奏）", (60, 96))
    w.pitch_range.addItem("只要低音（贝斯 / 低沉旋律）", (36, 72))
    w.pitch_range.setAccessibleName("主旋律音域")
    w.pitch_range.setToolTip("如果识别结果总混进低沉的伴奏或鼓声，改成「只要高音」再重新生成")
    w.pitch_range.currentIndexChanged.connect(w._pitch_range_changed)
    track_box.addWidget(w.pitch_range)

    w.dereverb_check = QCheckBox("消除回声和混响（古风/空灵/现场推荐）")
    w.dereverb_check.setAccessibleName("消除回声和混响")
    w.dereverb_check.setToolTip("识别前先去掉大厅回音和声音拖尾，让音符更干净清楚；普通干爽曲子不用勾选")
    w.dereverb_check.toggled.connect(w._sync_controls)
    track_box.addWidget(w.dereverb_check)

    action_row = QHBoxLayout()
    action_row.setSpacing(6)
    w.generate_button = _button(action_row, "生成简谱", w.generate, style="primary", height=34)
    w.generate_button.setToolTip("按所选声音识别主旋律 · Ctrl+G")
    w.separate_button = _button(action_row, "拆分人声和伴奏", w.separate_tracks, height=34)
    w.separate_button.setToolTip("把歌曲拆成人声、鼓、贝斯和其他乐器，方便单独挑出想扒的那一条")
    track_box.addLayout(action_row)
    sections.addWidget(track_card)

    # Section 2: View & Editing
    view_card, view_box = _drawer_section("查看与修改")
    w.tabs = QTabBar()
    w.tabs.setExpanding(True)
    w.tabs.setDrawBase(False)
    w.tabs.setAccessibleName("制谱视图")
    w.tabs.addTab("数字简谱")
    w.tabs.addTab("音符编辑")
    view_box.addWidget(w.tabs)

    w.calibration_toggle = _button(view_box, "调整曲子快慢与高低调", style="quiet", height=32)
    w.calibration_toggle.setAccessibleName("节奏与调号")
    w.calibration_toggle.setToolTip("手动微调简谱的快慢节拍和定调，不熟悉乐理可以不管它")
    w.calibration_toggle.setCheckable(True)

    w.review_button = _button(view_box, "AI 帮查错音…", w.review_audio, style="quiet", height=32)
    w.review_button.setAccessibleName("云端音频复核")
    w.review_button.setToolTip("实验功能：对照原曲和演奏，让云端模型帮你找出可能错的片段")
    sections.addWidget(view_card)

    sections.addStretch(1)
    scroll.setWidget(body)
    outer.addWidget(scroll, 1)

    drawer.hide()
    w.tune_toggle.toggled.connect(drawer.setVisible)
    w.tune_drawer = drawer
    return drawer


def _score_workspace(w):
    surface = QWidget()
    surface.setObjectName("workspace")
    workspace = QVBoxLayout(surface)
    workspace.setContentsMargins(0, 0, 0, 0)
    workspace.setSpacing(0)

    # Collapsible calibration strip (hidden unless user toggles it on)
    w.calibration_bar = QWidget()
    w.calibration_bar.setObjectName("calibration")
    cal_wrap = QVBoxLayout(w.calibration_bar)
    cal_wrap.setContentsMargins(0, 0, 0, 0)
    cal_wrap.setSpacing(0)
    cal_inner = QFrame()
    cal_inner.setObjectName("toolbar")
    controls = QHBoxLayout(cal_inner)
    controls.setContentsMargins(20, 8, 20, 8)
    controls.setSpacing(10)
    w.bpm = QDoubleSpinBox()
    w.bpm.setRange(BPM_MIN, BPM_MAX)
    w.bpm.setDecimals(1)
    w.bpm.setValue(120)
    w.offset = QDoubleSpinBox()
    w.offset.setDecimals(3)
    w.offset.setSingleStep(0.01)
    w.key = ComboBox()
    w.key.addItems(KEYS)
    w.bpm.setToolTip("曲子快慢（每分钟拍数）：慢歌约 60–85，流行歌约 100–130；只改简谱排版，不改变播放快慢")
    w.offset.setToolTip("第一拍从第几秒开始对齐，一般不用动")
    w.key.setToolTip("只改变简谱上显示的数字（如 1 2 3），不会改变听起来的声音")
    _field(controls, "曲子快慢 (BPM)", w.bpm)
    _field(controls, "第一拍起点 / 秒", w.offset)
    _field(controls, "简谱定调 1 =", w.key)
    w.apply_button = _button(controls, "应用调整", w.apply_calibration, style="primary", height=32)
    controls.addStretch()
    cal_wrap.addWidget(cal_inner)
    cal_wrap.addWidget(_divider(Qt.Orientation.Horizontal))
    w.calibration_bar.hide()
    w.bpm.valueChanged.connect(w._update_offset_limit)
    w._update_offset_limit()

    body = QHBoxLayout()
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(0)

    main_column = QVBoxLayout()
    main_column.setContentsMargins(0, 0, 0, 0)
    main_column.setSpacing(0)
    main_column.addWidget(w.calibration_bar)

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
    main_column.addWidget(pages, 1)

    body.addLayout(main_column, 1)
    body.addWidget(_tune_drawer(w))

    def tab_changed(index):
        pages.setCurrentIndex(index)
        w.zoom_controls.setVisible(index == 0)
        w._sync_calibration_visibility()

    w.tabs.currentChanged.connect(tab_changed)
    w.calibration_toggle.toggled.connect(w._sync_calibration_visibility)

    workspace.addLayout(body, 1)
    workspace.addWidget(_player(w))
    return surface


def _note_editor(w):
    editor = QWidget()
    edit_layout = QVBoxLayout(editor)
    edit_layout.setContentsMargins(20, 14, 20, 14)
    edit_layout.setSpacing(10)

    edit_actions = QHBoxLayout()
    edit_actions.setSpacing(6)
    back_btn = _button(edit_actions, "← 返回简谱", lambda: w.tabs.setCurrentIndex(0), style="quiet", height=32)
    back_btn.setToolTip("返回数字简谱视图 · Ctrl+Tab")
    edit_actions.addWidget(_divider(Qt.Orientation.Vertical))
    w.add_note_button = _button(edit_actions, "添加", w.add_note, height=32)
    w.delete_note_button = _button(edit_actions, "删除", w.delete_note, height=32)
    w.delete_note_button.setToolTip("删除选中音符（支持多选）· Delete")
    w.lower_button = _button(edit_actions, "低一点 (−半音)", lambda: w.transpose_note(-1), height=32)
    w.higher_button = _button(edit_actions, "高一点 (+半音)", lambda: w.transpose_note(1), height=32)
    w.down_octave_button = _button(edit_actions, "低八度", lambda: w.transpose_note(-12), height=32)
    w.up_octave_button = _button(edit_actions, "高八度", lambda: w.transpose_note(12), height=32)
    edit_actions.addWidget(_divider(Qt.Orientation.Vertical))
    w.play_from_note_button = _button(edit_actions, "从选中起播", w.play_from_selected_note, height=32, glyph="play")
    w.play_from_note_button.setToolTip("从当前选中音符的起始时间开始试听")
    w.next_uncertain_button = _button(edit_actions, "跳到拿不准的音", w.jump_next_uncertain, style="warning", height=32)
    w.next_uncertain_button.setToolTip("快速跳转到软件不太确定的音符，方便对照原曲听一下")
    w.next_uncertain_button.hide()
    edit_actions.addStretch()
    w.selection_hint = QLabel("听出不对可双击修改；按 Shift / Ctrl 多选可批量调高低或删除")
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
    w.note_table.verticalHeader().setDefaultSectionSize(36)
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
    player.setObjectName("playerBar")
    player.setFixedHeight(68)
    layout = QVBoxLayout(player)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    layout.addWidget(_divider(Qt.Orientation.Horizontal))

    transport = QHBoxLayout()
    transport.setContentsMargins(18, 10, 18, 10)
    transport.setSpacing(10)

    w.pause_button = _icon_button(transport, "play", "开始播放 · Space", w.toggle_pause, size=38, style="playCircle")
    w.stop_button = _icon_button(transport, "stop", "停止播放", w.stop_playback, size=32)

    track_group = QFrame()
    track_group.setObjectName("tracks")
    tracks = QHBoxLayout(track_group)
    tracks.setContentsMargins(3, 3, 3, 3)
    tracks.setSpacing(3)
    w.original_button = _button(tracks, "原曲", w.play_original, style="track", height=28)
    w.play_button = _button(tracks, "演奏", w.play, style="track", height=28)
    w.track_buttons = (w.original_button, w.play_button)
    for button in w.track_buttons:
        button.setCheckable(True)
        button.setAccessibleName(f"播放{button.text()}")
        button.setToolTip(button.accessibleName())
    w.play_button.setToolTip("按识别出的简谱与自然强弱进行演奏对照")
    transport.addWidget(track_group)

    w.playing_badge = QLabel()
    w.playing_badge.setObjectName("playingBadge")
    w.playing_badge.hide()
    transport.addWidget(w.playing_badge)

    w.timeline = QSlider(Qt.Orientation.Horizontal)
    w.timeline.setMinimumHeight(24)
    w.timeline.setCursor(Qt.CursorShape.PointingHandCursor)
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
    w.instrument.setToolTip("自动匹配最贴近原曲的音色，也可手动切换")
    _field(transport, "音色", w.instrument)
    w.instrument.currentIndexChanged.connect(w._change_instrument)

    w.rate = ComboBox()
    w.rate.addItems(("0.5×", "0.75×", "1.0×", "1.25×", "1.5×"))
    w.rate.setCurrentIndex(2)
    w.rate.currentIndexChanged.connect(w.change_rate)
    w.rate.setMinimumHeight(34)
    w.rate.setAccessibleName("播放速度")
    w.rate.setToolTip("播放速度")
    transport.addWidget(w.rate)

    volume_icon = QLabel()
    volume_icon.setPixmap(icon("volume").pixmap(ICON_SIZE, player.devicePixelRatioF()))
    transport.addWidget(volume_icon)
    w.volume = QSlider(Qt.Orientation.Horizontal)
    w.volume.setRange(0, 100)
    w.volume.setValue(65)
    w.volume.setFixedWidth(72)
    w.volume.setCursor(Qt.CursorShape.PointingHandCursor)
    w.volume.setAccessibleName("播放音量")
    w.volume.setToolTip("播放音量")
    w.volume.valueChanged.connect(lambda value: w._audio.setVolume(value / 100))
    volume_icon.setBuddy(w.volume)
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

    feedback_bar = QFrame()
    feedback_bar.setObjectName("toolbar")
    feedback = QHBoxLayout(feedback_bar)
    feedback.setContentsMargins(18, 5, 18, 6)
    feedback.setSpacing(10)
    w.status = QLabel()
    w.status.setTextFormat(Qt.TextFormat.PlainText)
    w.status.setWordWrap(True)
    w.status.setObjectName("status")
    w.status.setProperty("level", "info")
    w.status.setMinimumHeight(20)
    w.progress = QProgressBar()
    w.progress.setRange(0, 0)
    w.progress.setTextVisible(False)
    w.progress.setFixedSize(110, 6)
    w.progress.setAccessibleName("后台任务进度")
    w.source_label = QLabel()
    w.source_label.setObjectName("caption")
    w.source_label.hide()
    feedback.addWidget(w.status, 1)
    feedback.addWidget(w.progress)
    feedback.addWidget(w.source_label)
    layout.addWidget(feedback_bar)

    for shortcut, button in (
        ("Ctrl+O", w.open_button),
        ("Ctrl+S", w.save_button),
        ("Ctrl+G", w.generate_button),
        ("Ctrl+Z", w.undo_button),
        ("Ctrl+Y", w.redo_button),
        ("Escape", w.cancel_button),
    ):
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
