"""Draw numbered notation on a centered sheet in the workspace."""

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .desktop_theme import COLORS
from .score import KEYS, Score, to_text


class ScoreView(QWidget):
    MARGIN = 36
    PAPER_INSET = 16
    PAPER_MAX_WIDTH = 1080
    ZOOM_MIN = 0.75
    ZOOM_MAX = 1.5
    note_clicked = Signal(str)
    zoom_changed = Signal(float)

    def __init__(self):
        super().__init__()
        self.score: Score | None = None
        self.active_note = None
        self._uncertain_notes: set[str] = set()
        self._header_title = ""
        self._header_source = ""
        self._zoom = 1.0
        self._empty_message = "将音频或视频拖到这里"
        self._reflow_timer = QTimer(self)
        self._reflow_timer.setSingleShot(True)
        self._reflow_timer.timeout.connect(self._reflow)
        self.setMouseTracking(True)
        self.setAccessibleName("数字简谱")
        self.setAccessibleDescription(self._empty_message)

    def set_media_available(self, available, *, track_selected=False):
        if not available:
            self._empty_message = "将音频或视频拖到这里"
        elif track_selected:
            self._empty_message = "点击上方「生成简谱」开始识别"
        else:
            self._empty_message = "请在上方选择音轨，再点击「生成简谱」"
        if self.score is None:
            self.setAccessibleDescription(self._empty_message)
            self.update()

    def set_header(self, title: str = "", source: str = ""):
        self._header_title = title
        self._header_source = source
        self.update()

    def set_uncertain_notes(self, note_ids):
        self._uncertain_notes = set(note_ids)
        self.update()

    def set_zoom(self, zoom: float):
        clamped = round(max(self.ZOOM_MIN, min(self.ZOOM_MAX, zoom)), 2)
        if clamped != self._zoom:
            self._zoom = clamped
            self._reflow_timer.start()
            self.update()
            self.zoom_changed.emit(clamped)

    @property
    def zoom(self) -> float:
        return self._zoom

    def set_score(self, score: Score | None):
        self.score = score
        self.setAccessibleDescription(to_text(score) if score else self._empty_message)
        self._reflow_timer.start()
        self.update()

    def set_active_note(self, note_id):
        if self.active_note != note_id:
            self.active_note = note_id
            self.update()

    def _hit_note(self, pos):
        if not self.score:
            return None
        for token, x, y, slot, count in self._layout()[0]:
            if token.note_id and QRectF(x - slot / 2, y - 15, slot * count, 60).contains(pos):
                return token.note_id
        return None

    def mouseMoveEvent(self, event):
        if self.score and self._hit_note(event.position()):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        note_id = self._hit_note(event.position())
        if note_id:
            self.note_clicked.emit(note_id)
        super().mousePressEvent(event)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            step = 0.1 if event.angleDelta().y() > 0 else -0.1
            self.set_zoom(self._zoom + step)
            event.accept()
            return
        super().wheelEvent(event)

    def _notation_font(self):
        font = QFont(self.font())
        font.setBold(True)
        font.setPointSizeF(max(14, self.font().pointSizeF() * 1.45 * self._zoom))
        return font

    def _paper_rect(self, content_height: float | None = None):
        inset = max(self.PAPER_INSET, (self.width() - self.PAPER_MAX_WIDTH) / 2)
        available_h = max(200, self.height() - 2 * self.PAPER_INSET)
        if content_height is not None:
            height = max(260, min(available_h, content_height - self.PAPER_INSET))
            if content_height - self.PAPER_INSET > available_h:
                height = available_h
        else:
            height = available_h
        return QRectF(inset, self.PAPER_INSET, self.width() - 2 * inset, height)

    def _layout(self):
        metrics = QFontMetrics(self._notation_font())
        slot = max(24, metrics.horizontalAdvance("♭7") + round(8 * self._zoom))
        row_height = max(84, metrics.height() + round(54 * self._zoom))
        paper = self._paper_rect()
        margin = paper.left() + self.MARGIN
        limit = paper.right() - self.MARGIN
        x, y = margin, 118 if self._header_title else 106
        tokens, bars = [], []
        for index, measure in enumerate(self.score.measures, 1):
            width = sum(slot * (1 + {960: 1, 1920: 3}.get(token.duration_tick, 0)) for token in measure) + 14
            # Fit a dense measure in a narrow window while retaining whole-bar wrapping.
            scale = min(1.0, max(0.5, (limit - margin) / width))
            if x > margin and x + width * scale > limit:
                x, y = margin, y + row_height
            start = x
            for token in measure:
                count = 1 + {960: 1, 1920: 3}.get(token.duration_tick, 0)
                tokens.append((token, x + slot * scale / 2, y, slot * scale, count))
                x += slot * scale * count
            bars.append((index, start, x + 4 * scale, y))
            x += 14 * scale
        return tokens, bars, y + row_height + self.PAPER_INSET

    def _reflow(self):
        self.setMinimumHeight(round(self._layout()[2]) if self.score else 200)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._reflow_timer.start()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(event.rect(), QColor(COLORS["window"]))
        if not self.score:
            paper = self._paper_rect()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#0f1116"))
            painter.drawRoundedRect(paper.translated(0, 3), 6, 6)
            painter.setBrush(QColor("#faf8f2"))
            painter.drawRoundedRect(paper, 6, 6)
            center = paper.center()
            x, y = center.x(), center.y() - 24
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#e5e8f7"))
            painter.drawRoundedRect(QRectF(x - 27, y - 35, 54, 54), 14, 14)
            painter.setPen(QPen(QColor("#5363a9"), 2.3))
            painter.drawLine(QPointF(x + 7, y - 24), QPointF(x + 7, y + 3))
            painter.drawLine(QPointF(x + 7, y - 24), QPointF(x + 18, y - 18))
            painter.setBrush(QColor("#5363a9"))
            painter.drawEllipse(QRectF(x - 6, y - 1, 13, 9))
            font = QFont(self.font())
            font.setPixelSize(15)
            painter.setFont(font)
            painter.setPen(QColor("#525b71"))
            painter.drawText(QRectF(paper.left() + 24, y + 32, paper.width() - 48, 28),
                             Qt.AlignmentFlag.AlignCenter, self._empty_message)
            return

        tokens, bars, content_bottom = self._layout()
        paper = self._paper_rect(content_bottom)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#0f1116"))
        painter.drawRoundedRect(paper.translated(0, 3), 6, 6)
        painter.setBrush(QColor("#faf8f2"))
        painter.drawRoundedRect(paper, 6, 6)
        text = QColor("#202638")

        settings = self.score.settings
        start = paper.left() + self.MARGIN
        right = paper.right() - self.MARGIN
        meta_y = 52
        if self._header_title:
            title_font = QFont(self.font())
            title_font.setBold(True)
            title_font.setPixelSize(16)
            painter.setFont(title_font)
            painter.setPen(text)
            label = f"{self._header_title} · {self._header_source}" if self._header_source else self._header_title
            elided = QFontMetrics(title_font).elidedText(label, Qt.TextElideMode.ElideRight, int(right - start))
            painter.drawText(QPointF(start, 46), elided)
            painter.setFont(self.font())
            meta_y = 66
        painter.setPen(QColor("#525b71"))
        meta = f"1={KEYS[settings.tonic_pc]}     4/4     BPM {settings.bpm:g}"
        painter.drawText(QPointF(start, meta_y), meta)
        if self._uncertain_notes:
            hint_text = f"橙色标记为待复核音符（{len(self._uncertain_notes)} 处）"
            painter.setPen(QColor("#b86b00"))
            painter.drawText(QRectF(start, meta_y - 16, right - start, 20),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, hint_text)
        divider_y = meta_y + 14
        painter.setPen(QColor("#dddde5"))
        painter.drawLine(QPointF(start, divider_y), QPointF(right, divider_y))

        for index, bar_start, end, y in bars:
            painter.setPen(QColor("#626b7c"))
            painter.drawText(QPointF(bar_start, y - 23), str(index))
            painter.setPen(QColor("#485064"))
            painter.drawLine(QPointF(end, y - 15), QPointF(end, y + 28))

        painter.setPen(text)
        painter.setFont(self._notation_font())
        for index, (token, x, y, slot, count) in enumerate(tokens):
            is_active = bool(token.note_id and token.note_id == self.active_note)
            is_uncertain = bool(token.note_id and token.note_id in self._uncertain_notes)
            box = QRectF(x - slot / 2, y - 9, slot * count, 51)
            if is_active:
                painter.fillRect(box, QColor("#dce3ff"))
            elif is_uncertain:
                painter.fillRect(box, QColor("#fff0cc"))
            if is_uncertain:
                painter.setPen(QPen(QColor("#d98a1f"), 1.6, Qt.PenStyle.DotLine))
                painter.drawLine(QPointF(box.left() + 3, box.bottom() - 2),
                                 QPointF(box.right() - 3, box.bottom() - 2))
                painter.setPen(text)
            symbol = f"{token.accidental}{token.degree}"
            painter.drawText(QRectF(x - slot / 2, y, slot, 28), Qt.AlignmentFlag.AlignCenter, symbol)
            for line in range(1, count):
                center = x + slot * line
                painter.drawLine(QPointF(center - 6, y + 15), QPointF(center + 6, y + 15))
            lines = {240: 1, 120: 2}.get(token.duration_tick, 0)
            for line in range(lines):
                baseline = y + 28 + line * 3
                painter.drawLine(QPointF(x - 7, baseline), QPointF(x + 7, baseline))
            for dot in range(abs(token.octave)):
                dot_y = y - 3 - dot * 4 if token.octave > 0 else y + 30 + lines * 3 + dot * 4
                painter.setBrush(text)
                painter.drawEllipse(QPointF(x, dot_y), 1.45, 1.45)
            if token.tie_out:
                _, next_x, next_y, next_slot, _ = tokens[index + 1]
                if next_y == y:
                    self._tie(painter, x + 5, next_x - 5, y - 11)
                else:
                    self._tie(painter, x + 5, x + slot * (count - 0.2), y - 11)
                    self._tie(painter, next_x - next_slot * 0.45, next_x - 4, next_y - 11)

    @staticmethod
    def _tie(painter, start, end, y):
        curve = QPainterPath(QPointF(start, y))
        curve.quadTo((start + end) / 2, y - 10, end, y)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(curve)
