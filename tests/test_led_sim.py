"""`tools/led_sim.py`: the wall preview draws the real board, so what
docs/led-walls.md → Choosing panels says about a wall is what the board does on it.
Qt tests skip without PySide6.
"""

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def led_sim(qt_app):
    spec = importlib.util.spec_from_file_location(
        "led_sim", REPO / "tools" / "led_sim.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_wide_wall_keeps_the_place_column(led_sim):
    """4 x 2 cabinets of 128: rows past 32 px, the theme font, six columns."""
    image, info = led_sim.render_wall(512, 256, 6, "silkscreen")
    assert (image.width(), image.height()) == (512, 256)
    assert not info["pixel"]
    assert not info["three"]
    assert len(info["rows"]) == 6


@pytest.mark.parametrize(
    ("width", "three"), [(224, False), (223, True)], ids=["at", "under"]
)
def test_the_documented_width_for_the_place_column(led_sim, width, three):
    """The table's 224 px for Silkscreen at 8 px: one pixel less, three columns."""
    _, info = led_sim.render_wall(width, 80, 6, "silkscreen")
    assert info["pixel"]
    assert info["three"] is three


def test_an_led_font_capital_is_five_leds(led_sim):
    _, info = led_sim.render_wall(256, 80, 6, "silkscreen")
    assert info["cap"] == 5


def test_the_lane_prints_at_real_size(led_sim, tmp_path):
    """A 256-LED row at 10 mm is 2.56 m: 11 Letter pages of 255 mm across."""
    image, info = led_sim.render_wall(256, 80, 6, "silkscreen")
    y, h = info["rows"][1]
    pdf = tmp_path / "lane.pdf"
    pages = led_sim.lane_pdf(image.copy(0, y, 256, h), pdf, 10, "letter", False)
    assert pages == 11
    assert pdf.read_bytes().startswith(b"%PDF")
