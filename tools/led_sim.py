"""Preview the board on an LED wall before ordering the panels.

Draws the real Qt board (scoreboard/board.py) at the wall's resolution with a
finished heat, the way a TV Pi set to that screen area would, then writes:

* `<stem>_native.png`: the picture at the wall's pixels, what the Pi sends;
* `<stem>_leds.png`: each pixel drawn as a round LED, to look at on a screen;
* `<stem>_lane.pdf`: one lane row at real size, LED by LED at the pitch, tiled on
  Letter or A4 pages to print, trim, tape up across the pool and look at from the
  stands (see docs/led-walls.md → Choosing panels).

Needs the `scoreboard` extra (PySide6). Run from the repo root:

    uv run python tools/led_sim.py                                 # 4 x 2 cabinets of 128 px, P3.9
    uv run python tools/led_sim.py --cabinets 5x2 --cabinet-px 104 --pitch 4.81
    uv run python tools/led_sim.py --size 256x80 --pitch 10 --lanes 6   # P10 modules
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

FACES = ("silkscreen", "tiny5", "pixelify")
# Long, accented and hyphenated names, as a meet has them.
SAMPLE = [
    ("Julie Tremblay", "CAMO", "2:08.41", "1"),
    ("Marie-Ève Côté", "CNQ", "2:10.07", "3"),
    ("Léa Gagnon", "ROUGE", "2:09.55", "2"),
    ("Sophie Bouchard", "CAMO", "2:12.90", "5"),
    ("Anne-Marie Roy", "PCSC", "2:11.38", "4"),
    ("Chloé Pelletier", "CNTR", "2:14.02", "6"),
    ("Florence St-Pierre", "RIM", "2:13.47", "7"),
    ("Zoé Lévesque", "CNQ", "2:15.80", "8"),
    ("Olivia McKenzie-Laflamme", "PPO", "2:16.33", "9"),
    ("Mai Nguyen", "CSQ", "2:17.09", "10"),
]
PAPER = {"letter": (279.4, 215.9), "a4": (297.0, 210.0)}  # landscape, mm


def render_wall(width: int, height: int, lanes: int, face: str):
    """The board drawn on a `width` x `height` wall: its picture (a QImage), and
    what it chose (a dict). Needs a QApplication with the bundled fonts loaded."""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QFontMetrics
    from PySide6.QtWidgets import QApplication

    from scoreboard.board import BoardWindow
    from scoreboard.theme import Config

    board = BoardWindow(Config({"num_lanes": lanes}))
    board.resize(width, height)
    board.show()
    board.set_pixel_face(face)
    board.set_canvas((0, 0, width, height))
    update: dict[str, object] = {
        "event": "12",
        "heat": "3",
        "event_name": "Women 200 Free",
        "current_event": "12",
        "current_heat": "3",
    }
    for i, (name, club, time, place) in enumerate(SAMPLE[:lanes], start=1):
        update |= {
            f"lane_name{i}": name,
            f"lane_club{i}": club,
            f"lane_time{i}": time,
            f"lane_place{i}": place,
            f"lane_running{i}": False,
        }
    board.apply_update(update)
    board.set_columns_visible(True, animate=False)
    for _ in range(20):
        QApplication.processEvents()
    image = board.grab().toImage().copy(0, 0, width, height)
    rows = [(row.mapTo(board, QPoint(0, 0)).y(), row.height()) for row in board.rows]
    first = board.rows[0]
    info = {
        "pixel": board.pixel,
        "three": first.three,
        "rows": rows,
        "cap": QFontMetrics(first.name_label.font()).tightBoundingRect("H").height(),
    }
    board.stop_clock()
    board.close()
    return image, info


def leds(image, dot: int):
    """Each pixel of `image` as a round LED, `dot` pixels apart."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    w, h = image.width(), image.height()
    out = QImage(w * dot, h * dot, QImage.Format.Format_RGB32)
    out.fill(QColor(8, 8, 8))
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    r = dot * 0.42
    for y in range(h):
        for x in range(w):
            p.setBrush(QColor(image.pixel(x, y)))
            p.drawEllipse(QPointF(x * dot + dot / 2, y * dot + dot / 2), r, r)
    p.end()
    return out


def lane_pdf(lane, path: Path, pitch: float, paper: str, ink_saver: bool) -> int:
    """`lane` (a QImage of one row) at real size, one dot per LED `pitch` mm apart,
    tiled on landscape pages. Returns how many pages."""
    from PySide6.QtCore import QMarginsF, QPointF, QRectF, Qt
    from PySide6.QtGui import (
        QColor,
        QFont,
        QPageLayout,
        QPageSize,
        QPainter,
        QPdfWriter,
        QPen,
    )

    page_w, page_h = PAPER[paper]
    margin, top, bottom = 12.0, 30.0, 26.0
    tile_w, tile_h = page_w - 2 * margin, page_h - top - bottom
    w, h = lane.width(), lane.height()
    total_w, total_h = w * pitch, h * pitch
    across = int(-(-total_w // tile_w))
    down = int(-(-total_h // tile_h))
    dot = pitch * 0.6  # the lit part of an LED
    ground = QColor(lane.pixel(w - 1, h // 2))

    size = QPageSize(
        QPageSize.PageSizeId.Letter if paper == "letter" else QPageSize.PageSizeId.A4
    )
    writer = QPdfWriter(str(path))
    writer.setPageLayout(
        QPageLayout(
            size,
            QPageLayout.Orientation.Landscape,
            QMarginsF(0, 0, 0, 0),
            QPageLayout.Unit.Millimeter,
        )
    )
    writer.setResolution(720)
    writer.setTitle("Splouch: one lane row at real size")
    p = QPainter(writer)
    p.scale(720 / 25.4, 720 / 25.4)  # draw in millimetres
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    label = QFont("Helvetica")
    label.setPixelSize(3)  # 3 mm

    for n in range(across * down):
        if n:
            writer.newPage()
        col, line = n % across, n // across
        x0, y0 = col * tile_w, line * tile_h
        x1, y1 = min(total_w, x0 + tile_w), min(total_h, y0 + tile_h)
        p.setPen(Qt.PenStyle.NoPen)
        if not ink_saver:
            p.setBrush(QColor(10, 10, 10))
            p.drawRect(QRectF(margin, top, x1 - x0, y1 - y0))
        for y in range(h):
            cy = y * pitch + pitch / 2
            if not y0 <= cy < y1:
                continue
            for x in range(w):
                cx = x * pitch + pitch / 2
                if not x0 <= cx < x1:
                    continue
                c = QColor(lane.pixel(x, y))
                if ink_saver:
                    # Lit LEDs as ink on white: dark grey for white text, the hue
                    # for coloured text, fainter for a dimmer LED.
                    lit = max(
                        abs(c.red() - ground.red()),
                        abs(c.green() - ground.green()),
                        abs(c.blue() - ground.blue()),
                    )
                    if lit < 12:
                        continue
                    hue, sat = c.hueF(), c.saturationF()
                    c = QColor.fromHsvF(
                        max(hue, 0), sat, 0.6 if sat > 0.3 else 0.0, min(1, lit / 180)
                    )
                p.setBrush(c)
                p.drawEllipse(
                    QPointF(margin + cx - x0, top + cy - y0), dot / 2, dot / 2
                )
        # Trim marks at the tile's corners, outside the drawing.
        pen = QPen(QColor(200, 0, 0))
        pen.setWidthF(0.25)
        p.setPen(pen)
        right, low = margin + x1 - x0, top + y1 - y0
        for x in (margin, right):
            p.drawLine(QPointF(x, top - 7), QPointF(x, top - 2))
            p.drawLine(QPointF(x, low + 2), QPointF(x, low + 7))
        for y in (top, low):
            p.drawLine(QPointF(margin - 7, y), QPointF(margin - 2, y))
            p.drawLine(QPointF(right + 2, y), QPointF(right + 7, y))
        # A 100 mm bar, to check the print was not scaled.
        pen = QPen(Qt.GlobalColor.black)
        pen.setWidthF(0.4)
        p.setPen(pen)
        bar = page_h - bottom + 14
        p.drawLine(QPointF(margin, bar), QPointF(margin + 100, bar))
        for t in range(0, 101, 10):
            tick = 5 if t % 50 == 0 else 3
            p.drawLine(QPointF(margin + t, bar - tick), QPointF(margin + t, bar))
        p.setFont(label)
        p.drawText(
            QPointF(margin + 104, bar + 1),
            "This bar is 100 mm: measure it. Print at 100% (Actual size), no scaling.",
        )
        p.drawText(
            QPointF(margin, 10),
            f"One lane row at real size: {w} LEDs at {pitch:g} mm, "
            f"{total_w:.0f} x {total_h:.0f} mm.",
        )
        where = f"row {line + 1}, " if down > 1 else ""
        p.drawText(
            QPointF(margin, 15.5),
            f"Page {n + 1} of {across * down} ({where}{col + 1} of {across} "
            "from the left). Trim on the red marks and butt the pages edge to edge.",
        )
        if ink_saver:
            p.drawText(
                QPointF(margin, 21),
                "Ink saver: lit LEDs as dots on white. The letters' size and shape "
                "are true; their contrast is not.",
            )
    p.end()
    return across * down


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--cabinets", default="4x2", help="cabinets across x down (default 4x2)"
    )
    p.add_argument(
        "--cabinet-px",
        type=int,
        default=128,
        help="LEDs along a square cabinet's side (default 128: 500 mm at P3.9)",
    )
    p.add_argument("--size", help="the wall in pixels, WxH: instead of --cabinets")
    p.add_argument(
        "--pitch", type=float, default=500 / 128, help="mm between LEDs (default 3.9)"
    )
    p.add_argument("--lanes", type=int, default=6, choices=range(1, 11))
    p.add_argument(
        "--font", choices=FACES, default="silkscreen", help="the TV's LED font"
    )
    p.add_argument(
        "--lane", type=int, default=2, help="the lane row to print (default 2)"
    )
    p.add_argument("--paper", choices=tuple(PAPER), default="letter")
    p.add_argument(
        "--ink-saver", action="store_true", help="print dots on white, not a panel"
    )
    out = Path(tempfile.gettempdir()) / "led_sim"
    p.add_argument("--out", type=Path, default=out, help=f"folder (default {out})")
    a = p.parse_args()

    across, down = (int(n) for n in (a.size or a.cabinets).lower().split("x"))
    width, height = (
        (across, down) if a.size else (across * a.cabinet_px, down * a.cabinet_px)
    )
    if not 1 <= a.lane <= a.lanes:
        raise SystemExit(f"--lane must be between 1 and {a.lanes}")

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from scoreboard.fonts import load_app_fonts

    app = QApplication([])  # noqa: F841 — lives until main returns
    load_app_fonts()
    image, info = render_wall(width, height, a.lanes, a.font)

    a.out.mkdir(parents=True, exist_ok=True)
    stem = f"wall_{width}x{height}_{a.lanes}lanes_{a.font}"
    image.save(str(a.out / f"{stem}_native.png"))
    leds(image, max(2, 2400 // width)).save(str(a.out / f"{stem}_leds.png"))
    y, h = info["rows"][a.lane - 1]
    pages = lane_pdf(
        image.copy(0, y, width, h),
        a.out / f"{stem}_lane.pdf",
        a.pitch,
        a.paper,
        a.ink_saver,
    )

    mm = a.pitch
    face = (
        f"LED font ({a.font})" if info["pixel"] else "theme font (rows of 32 px and up)"
    )
    columns = (
        "three (the place shares the time cell)"
        if info["three"]
        else "six (lane, name, club, time, diff, place)"
    )
    row_px = round(sum(r[1] for r in info["rows"]) / len(info["rows"]))
    print(
        f"wall: {width} x {height} px, {width * mm / 1000:.2f} x {height * mm / 1000:.2f} m"
    )
    print(f"rows: {row_px} px; text: {face}; columns: {columns}")
    print(f"capitals: {info['cap']} LEDs = {info['cap'] * mm:.0f} mm")
    print(f"wrote {a.out / stem}_native.png, _leds.png and _lane.pdf ({pages} pages)")


if __name__ == "__main__":
    main()
