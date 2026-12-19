"""Render the wall poster's artwork to PNG (`server/routes/qr.py`, `poster_pdf`).

The Pi draws the poster with Pillow, which cannot read SVG, and the one library
that can (resvg) is a dev dependency rather than something every Pi installs. So
the SVGs are rasterised here, once, at the size the poster prints them, and the
PNGs are committed beside the badges in `shared/static/img/poster/`.

Run it after changing the wordmark or adding a badge:

    uv run python tools/render_poster_art.py

`tests/test_pi_qr_code.py` fails while a badge has no PNG, so a forgotten run is
caught before it reaches a wall.
"""

import os
import sys

import resvg_py

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG = os.path.join(REPO, "shared", "static", "img")
OUT = os.path.join(IMG, "poster")

# In poster pixels (300 dpi): the wordmark spans the page between the margins, and
# a badge is drawn this tall. Rendered at the size it is used, so the Pi never
# resamples either.
WORDMARK_WIDTH = 2250
BADGE_HEIGHT = 150


def render(src, dest, **size):
    with open(dest, "wb") as f:
        f.write(bytes(resvg_py.svg_to_bytes(svg_path=src, **size)))
    print(os.path.relpath(dest, REPO))


def main():
    os.makedirs(OUT, exist_ok=True)
    render(
        os.path.join(IMG, "splouch-wordmark.svg"),
        os.path.join(OUT, "wordmark.png"),
        width=WORDMARK_WIDTH,
    )
    badges = os.path.join(IMG, "badges")
    for name in sorted(os.listdir(badges)):
        stem, ext = os.path.splitext(name)
        if ext == ".svg":
            render(
                os.path.join(badges, name),
                os.path.join(OUT, stem + ".png"),
                height=BADGE_HEIGHT,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
