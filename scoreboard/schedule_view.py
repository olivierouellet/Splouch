"""The Schedule view's widget: paints the lines `schedule.layout` gives it.

Painted rather than built from labels: the set of rows changes with every heat,
and a fixed grid of text lines (`schedule.lines_for` the pool) is all there is to it. Each heat
sits on its own stripe, as the Schedule page's cards alternate; the title line
reads like the page's card header — EVENT and HEAT words in `schedule_event`,
their numbers and the swimmers in `schedule_name`, the start time in
`schedule_time` — and each swimmer's line carries lane, name, club and seed time.
"""

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QWidget

from . import schedule
from .theme import Config
from .widgets import cut_to

# Shares of a swimmer's line: lane, name, club, seed time.
_W_LANE, _W_NAME, _W_CLUB, _W_SEED = 0.07, 0.48, 0.27, 0.18
# Text height as a share of a line, and the side padding as a share of the width.
_FONT = 0.64
_PAD = 0.012


class ScheduleView(QWidget):
    def __init__(self, cfg: Config, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.heats: list = []
        self.lane_direction = "up"

    def set_heats(self, heats: list):
        """Show *heats*, the first being the next to swim; only the whole ones
        that fit are drawn (`schedule.fit`)."""
        self.heats = schedule.fit(heats, self.line_count())
        self.update()

    def set_lane_direction(self, direction: str):
        self.lane_direction = "down" if direction == "down" else "up"
        self.update()

    def line_count(self) -> int:
        """How many lines the screen is cut into. On a wall, as many as the pixel
        face's smallest step fits — the TV's 20 would be 4-pixel lines on a
        96-pixel wall — and never fewer than one whole heat."""
        if self.cfg.pixel:
            from PySide6.QtGui import QFontMetrics

            font = self.cfg.sized(QFont(self.cfg.family), 1, 0)
            fits = int(self.height() / max(1, QFontMetrics(font).height()))
            return max(self.cfg.num_lanes + 1, fits)
        return schedule.lines_for(self.cfg.num_lanes)

    def lines(self) -> list:
        return schedule.layout(self.heats, self.lane_direction)

    def paintEvent(self, event):
        cfg = self.cfg
        painter = QPainter(self)
        # Smoothed on a TV; on a wall the pixel face lights whole LEDs or none.
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, not cfg.pixel)
        painter.fillRect(self.rect(), QColor(cfg.color("bg")))
        line_h = self.height() / self.line_count()
        pad = int(self.width() * _PAD)
        px = max(1, int(line_h * _FONT))
        text_font = cfg.sized(QFont(cfg.family), px, line_h)
        time_font = cfg.sized(QFont(cfg.timing_family), px, line_h)
        small = cfg.sized(QFont(cfg.family), max(1, int(px * 0.85)), line_h)
        top = 0.0
        for kind, item, index in self.lines():
            rect = QRect(0, int(top), self.width(), int(top + line_h) - int(top))
            stripe = cfg.color("row_even" if index % 2 == 0 else "row_odd")
            painter.fillRect(rect, QColor(stripe))
            inner = rect.adjusted(pad, 0, -pad, 0)
            if kind == "title":
                self._paint_title(painter, inner, item, text_font, time_font)
                painter.setPen(QColor(cfg.color("header_border")))
                painter.drawLine(rect.bottomLeft(), rect.bottomRight())
            else:
                self._paint_lane(painter, inner, item, text_font, small, time_font)
            top += line_h
        painter.end()

    def _text(self, painter, rect, text, font, colour, align, elide=True, cut=False):
        painter.setFont(font)
        painter.setPen(QColor(colour))
        if cut:  # a club on a wall: cut at the edge, no `…` — see widgets.cut_to
            text = cut_to(text, QFontMetrics(font), max(0, rect.width()))
        elif elide:
            text = QFontMetrics(font).elidedText(
                text, Qt.TextElideMode.ElideRight, max(0, rect.width())
            )
        painter.drawText(rect, int(align | Qt.AlignmentFlag.AlignVCenter), text)

    def _paint_title(self, painter, rect, heat, font, time_font):
        cfg = self.cfg
        left = Qt.AlignmentFlag.AlignLeft
        x = rect.left()
        metrics = QFontMetrics(font)
        # EVENT 3  HEAT 1 — words and numbers in their own colours, as the page does.
        for word, value in (
            (cfg.labels.get("event", "EV"), str(heat.get("event", ""))),
            (cfg.labels.get("heat", "HT"), str(heat.get("heat", ""))),
        ):
            for text, colour in (
                (word + " ", "schedule_event"),
                (value + "   ", "schedule_name"),
            ):
                width = metrics.horizontalAdvance(text)
                self._text(
                    painter,
                    QRect(x, rect.top(), width, rect.height()),
                    text,
                    font,
                    cfg.color(colour),
                    left,
                    elide=False,
                )
                x += width
        start = str(heat.get("time") or "")
        time_w = QFontMetrics(time_font).horizontalAdvance(start + " ") if start else 0
        if start:
            self._text(
                painter,
                QRect(rect.right() - time_w, rect.top(), time_w, rect.height()),
                start,
                time_font,
                cfg.color("schedule_time"),
                Qt.AlignmentFlag.AlignRight,
                elide=False,
            )
        name_rect = QRect(
            x, rect.top(), max(0, rect.right() - time_w - x), rect.height()
        )
        self._text(
            painter,
            name_rect,
            str(heat.get("event_name") or ""),
            font,
            cfg.color("schedule_event"),
            left,
        )

    def _pixel_widths(self, width, font, small, time_font):
        """On a wall, (lane, name, club, seed) in pixels: the lane, club and seed
        as wide as `00`, `0000` and `00:00.00` with a gap, the name the rest — the
        TV's shares cut a 192-pixel wall's seed times to `01:0…`. None on a TV."""
        if not self.cfg.pixel:
            return None
        gap = max(2, font.pixelSize() // 2)
        lane = QFontMetrics(font).horizontalAdvance("00") + gap
        club = QFontMetrics(small).horizontalAdvance("0000") + gap
        seed = QFontMetrics(time_font).horizontalAdvance("00:00.00") + gap
        return lane, max(1, width - lane - club - seed), club, seed

    def _paint_lane(self, painter, rect, lane, font, small, time_font):
        cfg = self.cfg
        width = rect.width()
        x = rect.left()
        cells = (
            (
                str(lane.get("lane", "")),
                font,
                "th_text",
                Qt.AlignmentFlag.AlignCenter,
                _W_LANE,
            ),
            (
                str(lane.get("name") or ""),
                font,
                "schedule_name",
                Qt.AlignmentFlag.AlignLeft,
                _W_NAME,
            ),
            (
                str(lane.get("club") or ""),
                small,
                "schedule_club",
                Qt.AlignmentFlag.AlignLeft,
                _W_CLUB,
            ),
            (
                schedule.display_time(lane.get("seed_time")),
                time_font,
                "schedule_seed",
                Qt.AlignmentFlag.AlignRight,
                _W_SEED,
            ),
        )
        widths = self._pixel_widths(width, font, small, time_font)
        for index, (text, cell_font, colour, align, share) in enumerate(cells):
            cell_w = widths[index] if widths else int(width * share)
            self._text(
                painter,
                QRect(x, rect.top(), cell_w, rect.height()),
                text,
                cell_font,
                cfg.color(colour),
                align,
                cut=cfg.pixel and colour == "schedule_club",
            )
            x += cell_w
