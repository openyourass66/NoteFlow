"""Draw clean, publication-grade numbered notation on an ivory sheet."""

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .desktop_theme import COLORS
from .score import KEYS, Score, to_text


class ScoreView(QWidget):
    MARGIN = 44
    PAPER_INSET = 22
    PAPER_MAX_WIDTH = 1040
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
        self._empty_message = "将音频或视频拖到这里，自动生成简谱"
        self._reflow_timer = QTimer(self)
        self._reflow_timer.setSingleShot(True)
        self._reflow_timer.timeout.connect(self._reflow)
        self.setMouseTracking(True)
        self.setAccessibleName("数字简谱")
        self.setAccessibleDescription(self._empty_message)

    def set_media_available(self, available, *, track_selected=False, busy=False):
        if not available:
            self._empty_message = "将音频或视频拖到这里，自动生成简谱"
        elif busy:
            self._empty_message = "正在自动分析音频并生成简谱…"
        elif track_selected:
            self._empty_message = "正在准备简谱，或在右上角「微调」中重新生成"
        else:
            self._empty_message = "请在右上角「微调」中选择音轨并生成简谱"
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
        font.setPointSizeF(max(15, self.font().pointSizeF() * 1.5 * self._zoom))
        return font

    def _paper_rect(self, content_height: float | None = None):
        inset = max(self.PAPER_INSET, (self.width() - self.PAPER_MAX_WIDTH) / 2)
        available_h = max(240, self.height() - 2 * self.PAPER_INSET)
        if content_height is not None:
            height = max(320, min(available_h, content_height - self.PAPER_INSET))
            if content_height - self.PAPER_INSET > available_h:
                height = available_h
        else:
            height = available_h
        return QRectF(inset, self.PAPER_INSET, self.width() - 2 * inset, height)

    def _layout(self):
        metrics = QFontMetrics(self._notation_font())
        slot = max(26, metrics.horizontalAdvance("♭7") + round(10 * self._zoom))
        row_height = max(92, metrics.height() + round(60 * self._zoom))
        paper = self._paper_rect()
        margin = paper.left() + self.MARGIN
        limit = paper.right() - self.MARGIN
        x, y = margin, 142 if self._header_title else 120
        tokens, bars = [], []
        for index, measure in enumerate(self.score.measures, 1):
            width = sum(slot * (1 + {960: 1, 1920: 3}.get(token.duration_tick, 0)) for token in measure) + 16
            scale = min(1.0, max(0.5, (limit - margin) / width))
            if x > margin and x + width * scale > limit:
                x, y = margin, y + row_height
            start = x
            for token in measure:
                count = 1 + {960: 1, 1920: 3}.get(token.duration_tick, 0)
                tokens.append((token, x + slot * scale / 2, y, slot * scale, count))
                x += slot * scale * count
            bars.append((index, start, x + 5 * scale, y))
            x += 16 * scale
        return tokens, bars, y + row_height + self.PAPER_INSET + 12

    def _reflow(self):
        self.setMinimumHeight(round(self._layout()[2]) if self.score else 240)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._reflow_timer.start()

    @staticmethod
    def _draw_paper(painter: QPainter, paper: QRectF):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 55))
        painter.drawRoundedRect(paper.translated(0, 8), 14, 14)
        painter.setBrush(QColor(0, 0, 0, 30))
        painter.drawRoundedRect(paper.translated(0, 2), 14, 14)
        painter.setBrush(QColor("#fcfaf5"))
        painter.setPen(QPen(QColor("#e7e3d8"), 1))
        painter.drawRoundedRect(paper, 14, 14)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(event.rect(), QColor(COLORS["window"]))
        if not self.score:
            paper = self._paper_rect()
            self._draw_paper(painter, paper)
            center = paper.center()
            x, y = center.x(), center.y() - 26
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#eef2ff"))
            painter.drawRoundedRect(QRectF(x - 30, y - 36, 60, 60), 18, 18)
            painter.setPen(QPen(QColor("#4f6ef2"), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(x + 7, y - 22), QPointF(x + 7, y + 4))
            painter.drawLine(QPointF(x + 7, y - 22), QPointF(x + 19, y - 16))
            painter.setBrush(QColor("#4f6ef2"))
            painter.drawEllipse(QRectF(x - 6, y, 13, 9))
            font = QFont(self.font())
            font.setPixelSize(15)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(QColor("#364159"))
            painter.drawText(QRectF(paper.left() + 32, y + 36, paper.width() - 64, 30),
                             Qt.AlignmentFlag.AlignCenter, self._empty_message)
            return

        tokens, bars, content_bottom = self._layout()
        paper = self._paper_rect(content_bottom)
        self._draw_paper(painter, paper)
        ink = QColor("#1c2230")
        subtle = QColor("#636d82")

        settings = self.score.settings
        start = paper.left() + self.MARGIN
        right = paper.right() - self.MARGIN
        meta_y = 66
        if self._header_title:
            title_font = QFont(self.font())
            title_font.setBold(True)
            title_font.setPixelSize(20)
            painter.setFont(title_font)
            painter.setPen(ink)
            elided = QFontMetrics(title_font).elidedText(self._header_title, Qt.TextElideMode.ElideRight, int(right - start - 120))
            painter.drawText(QPointF(start, 62), elided)
            meta_y = 88

        # Metadata pills (key, time signature, BPM, source)
        meta_font = QFont(self.font())
        meta_font.setPixelSize(12)
        meta_font.setWeight(QFont.Weight.Medium)
        painter.setFont(meta_font)
        meta_parts = [f"1 = {KEYS[settings.tonic_pc]}", "4/4", f"♩= {settings.bpm:g}"]
        if self._header_source:
            meta_parts.append(f"来源：{self._header_source}")
        cursor_x = start
        fm = QFontMetrics(meta_font)
        for part in meta_parts:
            w = fm.horizontalAdvance(part) + 18
            pill = QRectF(cursor_x, meta_y - 16, w, 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#f1eee6"))
            painter.drawRoundedRect(pill, 11, 11)
            painter.setPen(subtle)
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, part)
            cursor_x += w + 8

        if self.score.polyphonic:
            poly_text = f"完整复调 · {len(self.score.playback_notes)} 音"
            pw = fm.horizontalAdvance(poly_text) + 18
            ppill = QRectF(cursor_x, meta_y - 16, pw, 22)
            painter.setPen(QPen(QColor("#c7d4fc"), 1))
            painter.setBrush(QColor("#eef2ff"))
            painter.drawRoundedRect(ppill, 11, 11)
            painter.setPen(QColor("#3955c6"))
            painter.drawText(ppill, Qt.AlignmentFlag.AlignCenter, poly_text)
            cursor_x += pw + 8

        if self._uncertain_notes:
            hint_text = f"琥珀标记：{len(self._uncertain_notes)} 处待复核"
            hw = fm.horizontalAdvance(hint_text) + 20
            hpill = QRectF(right - hw, meta_y - 16, hw, 22)
            painter.setPen(QPen(QColor("#edd29b"), 1))
            painter.setBrush(QColor("#fff6e0"))
            painter.drawRoundedRect(hpill, 11, 11)
            painter.setPen(QColor("#a66300"))
            painter.drawText(hpill, Qt.AlignmentFlag.AlignCenter, hint_text)

        divider_y = meta_y + 18
        painter.setPen(QPen(QColor("#e7e3d8"), 1))
        painter.drawLine(QPointF(start, divider_y), QPointF(right, divider_y))

        # Bar numbers and barlines
        bar_font = QFont(self.font())
        bar_font.setPixelSize(11)
        painter.setFont(bar_font)
        for index, bar_start, end, y in bars:
            painter.setPen(QColor("#8e96a8"))
            painter.drawText(QPointF(bar_start, y - 24), str(index))
            painter.setPen(QPen(QColor("#9aa2b2"), 1.2))
            painter.drawLine(QPointF(end, y - 14), QPointF(end, y + 30))

        # Notation tokens
        painter.setPen(ink)
        painter.setFont(self._notation_font())
        for index, (token, x, y, slot, count) in enumerate(tokens):
            is_active = bool(token.note_id and token.note_id == self.active_note)
            is_uncertain = bool(token.note_id and token.note_id in self._uncertain_notes)
            box = QRectF(x - slot / 2 + 1, y - 10, slot * count - 2, 54)
            if is_active:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#dde5ff"))
                painter.drawRoundedRect(box, 8, 8)
                painter.setBrush(QColor("#4f6ef2"))
                painter.drawRoundedRect(QRectF(box.left() + 4, box.bottom() - 3.5, box.width() - 8, 3), 1.5, 1.5)
                painter.setPen(QColor("#243b94"))
            elif is_uncertain:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#fff3d6"))
                painter.drawRoundedRect(box, 8, 8)
                painter.setPen(QPen(QColor("#e0992c"), 1.5, Qt.PenStyle.DotLine))
                painter.drawLine(QPointF(box.left() + 4, box.bottom() - 2.5),
                                 QPointF(box.right() - 4, box.bottom() - 2.5))
                painter.setPen(ink)
            else:
                painter.setPen(ink)

            symbol = f"{token.accidental}{token.degree}"
            painter.drawText(QRectF(x - slot / 2, y, slot, 28), Qt.AlignmentFlag.AlignCenter, symbol)
            for line in range(1, count):
                center = x + slot * line
                painter.drawLine(QPointF(center - 6, y + 15), QPointF(center + 6, y + 15))
            lines = {240: 1, 120: 2}.get(token.duration_tick, 0)
            for line in range(lines):
                baseline = y + 29 + line * 3.5
                painter.drawLine(QPointF(x - 7, baseline), QPointF(x + 7, baseline))
            for dot in range(abs(token.octave)):
                dot_y = y - 3.5 - dot * 4.2 if token.octave > 0 else y + 31.5 + lines * 3.5 + dot * 4.2
                painter.setBrush(painter.pen().color())
                painter.drawEllipse(QPointF(x, dot_y), 1.55, 1.55)
            if token.tie_out:
                _, next_x, next_y, next_slot, _ = tokens[index + 1]
                if next_y == y:
                    self._tie(painter, x + 5, next_x - 5, y - 12)
                else:
                    self._tie(painter, x + 5, x + slot * (count - 0.2), y - 12)
                    self._tie(painter, next_x - next_slot * 0.45, next_x - 4, next_y - 12)

    @staticmethod
    def _tie(painter, start, end, y):
        curve = QPainterPath(QPointF(start, y))
        curve.quadTo((start + end) / 2, y - 10, end, y)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(curve)
