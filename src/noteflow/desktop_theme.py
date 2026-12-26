"""Shared studio color tokens, QSS theme, custom widgets and vector icons."""

from string import Template

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QComboBox


COLORS = {
    "window": "#0f1117",
    "surface": "#161922",
    "elevated": "#1d212c",
    "control": "#232836",
    "hover": "#2c3345",
    "pressed": "#363f55",
    "line": "#262c3b",
    "line_strong": "#374056",
    "text": "#f3f5fa",
    "muted": "#9aa4ba",
    "disabled": "#5b6478",
    "accent": "#5b7cfa",
    "accent_hover": "#7290ff",
    "accent_pressed": "#4767e3",
    "accent_soft": "#1e2745",
    "accent_text": "#c4d1ff",
    "accent_ink": "#ffffff",
    "focus": "#7a97ff",
    "warning": "#f5be58",
    "warning_bg": "#2e2514",
    "warning_border": "#5e471e",
    "error": "#f27c7c",
    "error_bg": "#311b20",
    "error_border": "#68333d",
    "success": "#5cd6a0",
    "success_bg": "#142e24",
    "success_border": "#245a44",
}


STYLE = Template("""
QWidget {
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
    color: ${text};
}
QMainWindow, QDialog, QWidget#workspace, QWidget#startPage {
    background: ${window};
    color: ${text};
}

/* Top bar, player bar and drawers */
QFrame#toolbar, QFrame#playerBar {
    background: ${surface};
}
QFrame#drawer {
    background: ${surface};
    border-left: 1px solid ${line};
}
QFrame#drawerSection {
    background: ${elevated};
    border: 1px solid ${line};
    border-radius: 12px;
}
QWidget#editorTools, QWidget#calibration {
    background: transparent;
}
QFrame#divider {
    background: ${line};
}

/* Start page hero & drop zone */
QFrame#startCard {
    background: ${surface};
    border: 1px solid ${line};
    border-radius: 22px;
}
QFrame#dropZone {
    background: ${elevated};
    border: 1.5px dashed ${line_strong};
    border-radius: 16px;
}
QFrame#dropZone[dragging="true"] {
    background: ${accent_soft};
    border: 1.5px dashed ${accent};
}
QFrame#tracks {
    background: ${window};
    border: 1px solid ${line};
    border-radius: 10px;
}
QListWidget#recent {
    background: ${elevated};
    border: 1px solid ${line};
    border-radius: 12px;
    padding: 4px;
    outline: 0;
}
QListWidget#recent::item {
    color: ${text};
    padding: 0 12px;
    border-radius: 8px;
}
QListWidget#recent::item:hover {
    background: ${hover};
}
QListWidget#recent::item:selected {
    background: ${accent_soft};
    color: ${accent_text};
}

/* Typography */
QLabel#brandTitle {
    color: ${text};
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.4px;
}
QLabel#brandTag {
    color: ${muted};
    font-size: 12px;
}
QLabel#docTitle {
    color: ${text};
    font-size: 15px;
    font-weight: 700;
}
QLabel#startTitle {
    color: ${text};
    font-size: 26px;
    font-weight: 700;
}
QLabel#sectionTitle {
    color: ${text};
    font-size: 13px;
    font-weight: 700;
}
QLabel#recentTitle {
    color: ${muted};
    font-size: 12px;
    font-weight: 700;
}
QLabel#caption {
    color: ${muted};
    font-size: 12px;
}
QLabel#hint {
    color: ${muted};
    font-size: 13px;
}
QLabel#time {
    color: ${muted};
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 12px;
}
QLabel#status {
    color: ${muted};
    font-size: 12px;
    padding: 2px 8px;
    border-radius: 6px;
}
QLabel#status[level="warning"] {
    color: ${warning};
    background: ${warning_bg};
    border: 1px solid ${warning_border};
}
QLabel#status[level="error"] {
    color: ${error};
    background: ${error_bg};
    border: 1px solid ${error_border};
}
QLabel#status[level="success"] {
    color: ${success};
    background: ${success_bg};
    border: 1px solid ${success_border};
}
QLabel#playingBadge {
    color: ${accent_text};
    background: ${accent_soft};
    border: 1px solid ${line_strong};
    border-radius: 999px;
    padding: 3px 10px;
    font-size: 12px;
}
QLabel#errorLabel {
    color: ${error};
    font-size: 12px;
}

/* GroupBox & Inputs */
QGroupBox {
    color: ${muted};
    font-weight: 700;
    border: 1px solid ${line};
    border-radius: 10px;
    margin-top: 10px;
    padding: 14px 12px 10px 12px;
    background: ${elevated};
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 6px;
    color: ${muted};
}
QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    color: ${text};
    background: ${control};
    border: 1px solid ${line};
    border-radius: 8px;
    padding: 4px 10px;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {
    border-color: ${focus};
}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QPlainTextEdit:disabled {
    color: ${disabled};
    background: ${surface};
}
QCheckBox {
    color: ${text};
    spacing: 8px;
    font-size: 12px;
    padding: 4px 2px;
}
QCheckBox:disabled {
    color: ${disabled};
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid ${line_strong};
    background: ${control};
}
QCheckBox::indicator:hover {
    border-color: ${accent};
}
QCheckBox::indicator:checked {
    background: ${accent};
    border-color: ${accent};
}
QCheckBox::indicator:disabled {
    background: ${surface};
    border-color: ${line};
}

/* Buttons */
QPushButton {
    color: ${text};
    background: ${control};
    border: 1px solid ${line};
    border-radius: 8px;
    padding: 0 13px;
    font-weight: 500;
}
QPushButton:hover {
    background: ${hover};
    border-color: ${line_strong};
}
QPushButton:pressed {
    background: ${pressed};
}
QPushButton#quiet, QPushButton#icon, QPushButton#track {
    background: transparent;
    border-color: transparent;
}
QPushButton#icon {
    padding: 0;
    border-radius: 8px;
}
QPushButton#quiet:hover, QPushButton#icon:hover, QPushButton#track:hover {
    background: ${hover};
}
QPushButton#quiet:pressed, QPushButton#icon:pressed, QPushButton#track:pressed {
    background: ${pressed};
}
QPushButton#pill {
    color: ${accent_text};
    background: ${accent_soft};
    border: 1px solid ${line_strong};
    border-radius: 13px;
    padding: 0 11px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#pill:hover {
    background: ${hover};
    border-color: ${accent};
}
QPushButton#track {
    padding: 0 14px;
    color: ${muted};
    border-radius: 7px;
    font-weight: 600;
}
QPushButton#track:checked {
    color: ${accent_ink};
    background: ${accent};
}
QPushButton#quiet:checked {
    color: ${accent_text};
    background: ${accent_soft};
    border: 1px solid ${accent};
}
QPushButton#quiet[hasReview="true"] {
    color: ${accent_text};
    background: ${accent_soft};
    border: 1px solid ${accent};
}
QPushButton#playCircle {
    color: ${accent_ink};
    background: ${accent};
    border: none;
    border-radius: 19px;
    padding: 0;
}
QPushButton#playCircle:hover {
    background: ${accent_hover};
}
QPushButton#playCircle:pressed {
    background: ${accent_pressed};
}
QPushButton#playCircle:disabled {
    background: ${control};
    color: ${disabled};
}
QPushButton#warning {
    color: ${warning};
    background: ${warning_bg};
    border: 1px solid ${warning_border};
}
QPushButton#warning:hover {
    background: #3d311a;
}
QPushButton#primary {
    color: ${accent_ink};
    background: ${accent};
    border: 1px solid ${accent};
    border-radius: 10px;
    padding: 0 18px;
    font-weight: 700;
}
QPushButton#primary:hover {
    background: ${accent_hover};
    border-color: ${accent_hover};
}
QPushButton#primary:pressed {
    background: ${accent_pressed};
    border-color: ${accent_pressed};
}
QPushButton:disabled {
    color: ${disabled};
}
QPushButton#primary:disabled {
    color: ${disabled};
    background: ${control};
    border-color: ${line};
}
QPushButton#icon::menu-indicator {
    image: none;
    width: 0;
}
QPushButton#export {
    padding-right: 28px;
}
QPushButton#export::menu-indicator {
    subcontrol-position: right center;
    right: 10px;
}

/* ComboBox */
QComboBox {
    color: ${text};
    background: ${control};
    border: 1px solid ${line};
    border-radius: 8px;
    padding: 0 26px 0 10px;
}
QComboBox[prompt="true"] {
    border: 1px solid ${accent};
}
QComboBox:hover {
    background: ${hover};
    border-color: ${line_strong};
}
QComboBox:disabled {
    color: ${disabled};
}
QComboBox::drop-down {
    width: 24px;
    border: none;
    background: transparent;
}
QComboBox QAbstractItemView {
    background: ${elevated};
    border: 1px solid ${line_strong};
    border-radius: 8px;
    padding: 4px;
    outline: 0;
}
QComboBox QAbstractItemView::item {
    min-height: 30px;
    padding-left: 8px;
    border-radius: 6px;
}
QComboBox QAbstractItemView::item:selected {
    background: ${accent_soft};
    color: ${accent_text};
}

/* Focus rings */
QPushButton:focus, QPushButton#icon:focus, QPushButton#quiet:focus,
QPushButton#track:focus, QComboBox:focus, QListWidget#recent:focus, QTableWidget:focus {
    border-color: ${focus};
}
QPushButton#primary:focus, QPushButton#playCircle:focus {
    border: 2px solid ${accent_text};
}

/* Tabs */
QTabBar::tab {
    color: ${muted};
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 0 14px;
    min-height: 30px;
    font-weight: 600;
}
QTabBar::tab:hover {
    color: ${text};
    background: ${hover};
}
QTabBar::tab:selected {
    color: ${accent_text};
    background: ${accent_soft};
    border-color: ${line_strong};
}
QTabBar::tab:focus {
    border-color: ${focus};
}

/* Scroll & Table */
QScrollArea {
    border: 0;
    background: ${window};
}
QScrollArea#drawerScroll {
    border: 0;
    background: ${surface};
}
QScrollArea#scoreScroll {
    border: 0;
}
QTableWidget {
    color: ${text};
    background: ${surface};
    alternate-background-color: ${elevated};
    selection-background-color: ${accent_soft};
    selection-color: ${text};
    border: 1px solid ${line};
    border-radius: 10px;
}
QHeaderView::section {
    background: ${elevated};
    color: ${muted};
    border: 0;
    border-bottom: 1px solid ${line};
    padding: 9px 8px;
    font-weight: 600;
}
QTableWidget::item {
    padding: 4px 8px;
}

/* Sliders & Progress */
QSlider::groove:horizontal {
    height: 5px;
    background: ${control};
    border-radius: 2.5px;
}
QSlider::sub-page:horizontal {
    background: ${accent};
    border-radius: 2.5px;
}
QSlider::handle:horizontal {
    width: 14px;
    height: 14px;
    margin: -4.5px 0;
    background: #ffffff;
    border: 2px solid ${accent};
    border-radius: 7px;
}
QSlider::handle:horizontal:hover {
    background: ${accent_text};
}
QSlider::handle:horizontal:focus {
    border: 2px solid #ffffff;
}
QSlider::sub-page:horizontal:disabled, QSlider::handle:horizontal:disabled {
    background: ${disabled};
    border-color: ${disabled};
}
QProgressBar {
    background: ${control};
    border: 0;
    border-radius: 3px;
}
QProgressBar::chunk {
    background: ${accent};
    border-radius: 3px;
}

/* Menus & Scrollbars */
QMenu {
    background: ${elevated};
    padding: 6px;
    border: 1px solid ${line_strong};
    border-radius: 10px;
}
QMenu::item {
    color: ${text};
    padding: 8px 24px 8px 14px;
    border-radius: 6px;
}
QMenu::item:selected {
    background: ${accent_soft};
    color: ${accent_text};
}
QMenu::item:disabled {
    color: ${disabled};
}
QMenu::separator {
    background: ${line};
    height: 1px;
    margin: 5px 8px;
}
QScrollBar:vertical {
    width: 8px;
    background: transparent;
    margin: 4px 2px;
}
QScrollBar::handle:vertical {
    background: #3a4256;
    min-height: 36px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #55607c;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QToolTip {
    background: ${elevated};
    color: ${text};
    border: 1px solid ${line_strong};
    border-radius: 6px;
    padding: 6px 8px;
}
""").substitute(COLORS)


def apply_theme(window):
    palette = window.palette()
    roles = QPalette.ColorRole
    for role, color in (
        (roles.Window, "window"), (roles.Base, "surface"), (roles.AlternateBase, "elevated"),
        (roles.Button, "control"), (roles.WindowText, "text"), (roles.Text, "text"),
        (roles.ButtonText, "text"), (roles.PlaceholderText, "muted"),
        (roles.Highlight, "accent_soft"), (roles.HighlightedText, "text"),
        (roles.Mid, "line"), (roles.Dark, "window"), (roles.Light, "hover"),
    ):
        palette.setColor(role, QColor(COLORS[color]))
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(COLORS["disabled"]))
    QApplication.setPalette(palette)
    window.setStyleSheet(STYLE)


def repolish(widget):
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


class ComboBox(QComboBox):
    def __init__(self):
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = COLORS["muted" if self.isEnabled() else "disabled"]
        painter.setPen(QPen(QBrush(QColor(color)), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x, y = self.width() - 12, self.height() / 2
        painter.drawLine(QPointF(x - 3.2, y - 1.5), QPointF(x, y + 1.8))
        painter.drawLine(QPointF(x, y + 1.8), QPointF(x + 3.2, y - 1.5))


# Icon coordinates share a 20 × 20 canvas and consistent rounded strokes.
_ICON_LINES = {
    "import": (((10, 3.5), (10, 13)), ((6.2, 9.2), (10, 13), (13.8, 9.2)), ((3.5, 13.5), (3.5, 16.5), (16.5, 16.5), (16.5, 13.5))),
    "folder": (((2.5, 5), (8, 5), (10, 7), (17.5, 7), (17.5, 16), (2.5, 16), (2.5, 5)),),
    "save": (((3.5, 3.5), (14, 3.5), (16.5, 6), (16.5, 16.5), (3.5, 16.5), (3.5, 3.5)),
             ((6.5, 3.5), (6.5, 8), (13, 8), (13, 3.5)), ((6.5, 16.5), (6.5, 12), (13.5, 12), (13.5, 16.5))),
    "undo": (((7, 5.5), (3.2, 9.2), (7, 13)), ((3.2, 9.2), (12.5, 9.2), (15.2, 10.2), (16.8, 12.5), (16.8, 15))),
    "redo": (((13, 5.5), (16.8, 9.2), (13, 13)), ((16.8, 9.2), (7.5, 9.2), (4.8, 10.2), (3.2, 12.5), (3.2, 15))),
    "pause": (((7, 5), (7, 15)), ((13, 5), (13, 15))),
    "play": (((7, 4.2), (15.5, 10), (7, 15.8), (7, 4.2)),),
    "stop": (((5.5, 5.5), (14.5, 5.5), (14.5, 14.5), (5.5, 14.5), (5.5, 5.5)),),
    "volume": (((3, 8), (6, 8), (10, 5), (10, 15), (6, 12), (3, 12), (3, 8)),
               ((13, 7.2), (14.5, 10), (13, 12.8)), ((15.2, 5.2), (17.5, 10), (15.2, 14.8))),
    "close": (((6, 6), (14, 14)), ((14, 6), (6, 14))),
    "sliders": (
        ((3.5, 6), (8, 6)), ((11, 6), (16.5, 6)),
        ((3.5, 10), (12.5, 10)), ((15.5, 10), (16.5, 10)),
        ((3.5, 14), (6, 14)), ((9, 14), (16.5, 14)),
    ),
    "export": (((10, 13), (10, 3.5)), ((6.2, 7.2), (10, 3.5), (13.8, 7.2)), ((3.5, 13.5), (3.5, 16.5), (16.5, 16.5), (16.5, 13.5))),
    "music": (((8, 14.5), (8, 5.5), (15.5, 4), (15.5, 12.5)),),
}


def icon(name, *, accent_ink=False):
    result = QIcon()
    for mode, color in ((QIcon.Mode.Normal, "accent_ink" if accent_ink else "text"),
                        (QIcon.Mode.Disabled, "disabled")):
        for scale in (1, 2):
            pixmap = QPixmap(20 * scale, 20 * scale)
            pixmap.setDevicePixelRatio(scale)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            ink = QColor(COLORS[color])
            if name == "more":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(ink)
                for x in (5, 10, 15):
                    painter.drawEllipse(QPointF(x, 10), 1.3, 1.3)
            else:
                painter.setPen(QPen(QBrush(ink), 1.6, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                for line in _ICON_LINES[name]:
                    path = QPainterPath(QPointF(*line[0]))
                    for point in line[1:]:
                        path.lineTo(QPointF(*point))
                    painter.drawPath(path)
                if name == "sliders":
                    painter.setBrush(QColor(COLORS["surface"]))
                    for cx, cy in ((9.5, 6), (14, 10), (7.5, 14)):
                        painter.drawEllipse(QPointF(cx, cy), 1.7, 1.7)
                elif name == "music":
                    painter.setBrush(ink)
                    painter.drawEllipse(QRectF(4.8, 12.8, 3.6, 2.8))
                    painter.drawEllipse(QRectF(12.3, 11.1, 3.6, 2.8))
            painter.end()
            result.addPixmap(pixmap, mode)
    return result


ICON_SIZE = QSize(17, 17)
