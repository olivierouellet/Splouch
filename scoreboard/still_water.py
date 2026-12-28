"""An empty lane: still water (docs/app.md `L-25`).

The surface of water nobody is swimming in: one faint wave across the row after the
lane number, drifting a wavelength every ten seconds on the wall clock, so every
empty lane moves as one surface. Never over the lane number: that one pulses for
a lane waiting on its clock (`L-12`).

On a TV the wave is the browser board's, `scoreboard_base.html`: its path, its
proportions to the row's type, the fade at both ends, at 35% of the column titles'
colour. On an LED wall that wave would be a smear — a curve a pixel or two high,
antialiased across a few rows of LEDs, and a drift of a fraction of a pixel a frame
that shimmers on a panel. There it is drawn on whole pixels instead: one pixel
thick, its height and length in whole pixels, no fade, stepping one pixel at a time
— a step every 0.8 s on a short row. Its strength is the TV's all the same: the
colour is mixed with the row's own background beforehand, at the TV's 35%, and
drawn solid, so every LED of the wave is one colour and none is half lit.
"""

import math
import time

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygon,
)
from PySide6.QtWidgets import QWidget

# One wavelength's drift, as on the browser board and the phones.
PERIOD_MS = 10_000
# How often the shared timer looks for a new frame. A TV redraws when the wave has
# moved half a pixel, a wall when it has moved one: about 15 frames a second on a
# 1080p TV, under one a second on a wall.
TICK_MS = 66

# The browser's tile, in units of the row's type (`em`): `M0 4Q10 -1 20 4T40 4` in a
# 40 × 8 box drawn 2.6em × 0.52em. The curve rises half its control point's 5 units.
_WAVE_EM = 2.6
_AMPLITUDE_EM = 2.6 * 2.5 / 40
_STROKE_EM = 2.6 * 1.2 / 40
_OPACITY = 0.35
# Its end margin, a share of the row (`--still-right: 0.8vw`).
_RIGHT_MARGIN = 0.008
# On a wall: a wave a pixel high either way per this many pixels of row, and
# twelve times as long as it rises: the browser's is sixteen, which on a
# one-pixel rise flattens into steps.
_WALL_ROW_PER_AMPLITUDE = 10
_WALL_PERIOD_PER_AMPLITUDE = 12


class StillWater(QWidget):
    """Laid over a whole lane row; paints only right of the lane number."""

    def __init__(self, row):
        super().__init__(row)
        self.row = row
        # The row's type size, set by the row; and every lane's StillWater, set by
        # the board, so all of them draw the one surface at the smallest row's
        # scale: rows a pixel apart in height would otherwise drift apart.
        self.em = 1
        self.surface: list[StillWater] = [self]
        self._drawn = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()

    def _wall(self) -> bool:
        return bool(self.row.cfg.pixel)

    def _em(self) -> int:
        return min(water.em for water in self.surface)

    def _amplitude(self) -> int:
        """On a wall, how many pixels the wave rises and falls."""
        height = min(water.height() for water in self.surface)
        return max(1, height // _WALL_ROW_PER_AMPLITUDE)

    def _period(self) -> float:
        if self._wall():
            return self._amplitude() * _WALL_PERIOD_PER_AMPLITUDE
        return max(8.0, _WAVE_EM * self._em())

    @staticmethod
    def _phase(now: float | None = None) -> float:
        """Where in its drift every empty lane is, off the wall clock: 0 to 1."""
        ms = (time.time() if now is None else now) * 1000
        return (ms % PERIOD_MS) / PERIOD_MS

    def _frame(self) -> float:
        """The drift as drawn: whole pixels on a wall, half pixels on a TV."""
        offset = self._phase() * self._period()
        return float(int(offset)) if self._wall() else round(offset * 2) / 2

    def tick(self):
        """Redraw if the wave has moved since it was last drawn."""
        if self.isVisible() and self._frame() != self._drawn:
            self.update()

    def _span(self) -> tuple[int, int]:
        left = self.row.lane_label.geometry().right() + 1
        width = self.width()
        margin = 1 if self._wall() else round(width * _RIGHT_MARGIN)
        return left, width - margin

    def paintEvent(self, event):
        left, right = self._span()
        if right - left < 8 or self.height() < 3:
            return
        self._drawn = offset = self._frame()
        color = QColor(self.row.cfg.color("th_text"))
        painter = QPainter(self)
        painter.setClipRect(left, 0, right - left, self.height())
        if self._wall():
            self._paint_wall(painter, left, right, int(offset), color)
        else:
            self._paint_tv(painter, left, right, offset, color)
        painter.end()

    def _paint_wall(self, painter, left, right, offset, color):
        ground = QColor(self.row._base_bg)
        color = QColor(
            *(
                round(ground_part + (part - ground_part) * _OPACITY)
                for part, ground_part in (
                    (color.red(), ground.red()),
                    (color.green(), ground.green()),
                    (color.blue(), ground.blue()),
                )
            )
        )
        amplitude = self._amplitude()
        period = amplitude * _WALL_PERIOD_PER_AMPLITUDE
        middle = self.height() // 2
        points = QPolygon(
            [
                QPoint(
                    x,
                    middle
                    - round(
                        amplitude
                        * math.sin(2 * math.pi * (x - left - offset + 0.5) / period)
                    ),
                )
                for x in range(left, right)
            ]
        )
        painter.setPen(color)
        painter.drawPoints(points)

    def _paint_tv(self, painter, left, right, offset, color):
        wave = self._period()
        em = self._em()
        rise = 2 * _AMPLITUDE_EM * em  # the control point's, twice the curve's
        middle = self.height() / 2
        clear = QColor(color)
        clear.setAlpha(0)
        fade = QLinearGradient(QPointF(left, 0), QPointF(right, 0))
        fade.setColorAt(0.0, clear)
        fade.setColorAt(0.15, color)
        fade.setColorAt(0.85, color)
        fade.setColorAt(1.0, clear)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(_OPACITY)
        painter.setPen(QPen(QBrush(fade), max(1.0, _STROKE_EM * em)))
        x = left - wave + offset
        path = QPainterPath(QPointF(x, middle))
        while x < right:
            path.quadTo(x + wave / 4, middle - rise, x + wave / 2, middle)
            path.quadTo(x + 3 * wave / 4, middle + rise, x + wave, middle)
            x += wave
        painter.drawPath(path)
