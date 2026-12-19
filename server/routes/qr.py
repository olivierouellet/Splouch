"""The QR code an operator downloads to put on a poster (`app.md` `P-16`).

**The code names the cloud, not this Pi.** That is the whole of the design and it
is worth stating plainly, because the opposite is the tempting answer: the useful
server at a pool *is* the Pi in the building (`P-11`) — no internet dependency, an
unthrottled race clock — so why not print its address?

Because a poster is read by whoever walks past it, and a `.local` name resolves
only for a device already joined to the venue's wifi. A spectator on cellular gets
nothing; a guest network with client isolation blocks mDNS even for one that did
join; and `splouch.local` is fragile enough on a multihomed Pi to have its own
troubleshooting page. A printed code cannot ask which network the reader is on, so
it has to name the address that works from anywhere.

So the code carries the cloud this Pi publishes to, and the reader lands on its
**picker** — which is also where `P-06`'s unofficial-results disclaimer lives, so
a spectator arriving by camera passes the notice rather than being dropped onto a
live board. Getting to the Pi itself stays `P-11`–`P-13`'s job: the mDNS browse
offers it to a phone that is already on the right network, which is exactly the
phone the offer makes sense to.

Two halves of the link, from two different places:

* the **authority** is the app's default server (`splouch_links.DEFAULT_APP_SERVER`),
  because an App Link is verified per host and the app matches that one host. It is
  a property of the published app, not of any server here.
* the **`server=` value** is `cloud_relay_url`, the cloud this Pi actually
  publishes to. For the canonical deployment the two are the same string and the
  reader is simply taken to the picker they would have reached anyway; for a club
  running its own cloud they differ, and the code adds that cloud before opening
  its picker. With no cloud configured there is no meet to point anyone at and the
  Settings panel says which field to fill instead of offering the download.

**The address is drawn into the image, under the code.** A file that is only a
code is a poster that fails completely the moment a camera will not focus on a
wall — a cracked lens, a low phone, a reader who would rather type. It is also the
only way anyone checks that the poster on the wall is the right one. Drawing it in
is what lets this be a download rather than a page: the operator drops one file
into whatever they are making and nothing is lost on the way.
"""

import io
import os
import zlib
from urllib.parse import urlsplit

import segno
from fastapi import APIRouter
from fastapi.responses import Response
from PIL import Image, ImageDraw, ImageFont

import i18n
import paths
import splouch_links
import state

router = APIRouter(tags=["Invite"])

# Monospace, the same choice the admin panel makes for an address: a host is read
# character by character, and `l`/`1` and `0`/`O` are the characters an operator
# will be asked about over the phone. Bundled rather than a system face, so the
# file a Pi produces does not depend on what the Pi happens to have installed.
FONT_FILE = "RobotoMono[wght].ttf"

# Across the code, in pixels. 1200 px is ~10 cm at 300 dpi, which is the size a
# code wants on a poster to be read from one or two metres. The PNG carries that
# dpi in its header, so a word processor places it at 10 cm rather than at the
# 31 cm that 1200 px at the default 96 dpi would give.
TARGET_PX = 1200
PRINT_DPI = 300


def _font_path():
    return os.path.join(paths.STATIC_DIR, "fonts", FONT_FILE)


def invite():
    """The link the code carries, or the reason there is none.

    One helper rather than logic in the route, so the reason a code is missing is
    decided in the same place the code is.

    It reads no request: the link says nothing about how the panel was reached,
    which is the point. A poster minted from the operator's address bar would
    carry whatever they happened to type.
    """
    cloud = (state.settings.get("cloud_relay_url") or "").strip()
    origin = splouch_links.parse_origin(cloud)
    # A cloud is what a poster names, and a cloud is `https` to a public host.
    # `parse_origin` mirrors the client, which takes cleartext to the local network
    # — a `.local` name, a loopback, a private or link-local address — and every
    # one of those is a dead end for a reader on cellular. So none is minted,
    # whatever the field holds.
    if origin and splouch_links.is_local_name(urlsplit(origin).hostname):
        origin = None
    link = (
        splouch_links.invite_link(splouch_links.DEFAULT_APP_SERVER, origin)
        if origin
        else None
    )
    # One reason, because there is one field. A cloud URL that will not parse —
    # cleartext to a public name, most likely — or that names the local network is
    # the same answer as a missing one: the fix is the same box in Settings → Cloud.
    return {
        "link": link,
        "origin": origin,
        "cloud": cloud,
        "reason": "" if link else "no_cloud",
    }


def poster(link, origin=None):
    """A print-resolution PNG of *link*, with *origin* written underneath.

    *origin* may be ``None`` for the code alone. That version is for an operator
    dropping the code into a layout they are already writing the address into —
    a programme, a slide, a printed heat sheet — where a second copy underneath
    would be a duplicate to keep in sync. The one with the address is the default
    because a code taped to a wall on its own has no fallback for a camera that
    will not focus, and no way for anyone to check the poster is the right one.

    `error='m'` — 15% recovery. A poster on a pool deck gets splashed, taped over
    a corner and photographed at an angle; `l` is the smallest code and the one
    that stops scanning first, and `h` buys robustness this link is too long to
    spend modules on.

    The code is rendered straight to its final pixel size rather than drawn small
    and scaled up: a QR is squares, and any resampling softens the edges a camera
    is looking for. The module count changes with the length of the URL, so the
    scale is derived per symbol — which keeps the output about the same physical
    size whichever cloud is named, instead of making a club's longer address
    produce a bigger poster.
    """
    code = segno.make(link, error="m")
    # `symbol_size` counts the quiet zone, so the border is already in the width
    # every measurement below is taken from.
    modules = code.symbol_size(border=4)[0]
    buf = io.BytesIO()
    code.save(buf, kind="png", scale=max(1, round(TARGET_PX / modules)), border=4)
    buf.seek(0)
    drawn = Image.open(buf).convert("RGB")
    width, height = drawn.size
    if not origin:
        out = io.BytesIO()
        drawn.save(out, format="PNG", dpi=(PRINT_DPI, PRINT_DPI))
        return out.getvalue()

    # Fit the address to the code's width. Sized to fill rather than to a constant,
    # so a long club address and a short one read with the same weight instead of
    # the long one shrinking into a caption — and so neither can overflow.
    size = min(int(width * 0.085), 200)
    while size > 8:
        font = ImageFont.truetype(_font_path(), size)
        if font.getbbox(origin)[2] <= width * 0.86:
            break
        size -= 2
    font = ImageFont.truetype(_font_path(), size)
    # `getbbox` measures in float units, so the canvas height is rounded rather
    # than handed to Pillow as a fraction of a pixel.
    left, top, right, bottom = font.getbbox(origin)
    pad = int(size * 0.55)

    sheet = Image.new("RGB", (width, round(height + (bottom - top) + pad * 2)), "white")
    sheet.paste(drawn, (0, 0))
    # `- top` because getbbox measures from the baseline origin, not the glyph top.
    ImageDraw.Draw(sheet).text(
        ((width - (right - left)) / 2, height + pad - top),
        origin,
        font=font,
        fill="black",
    )
    out = io.BytesIO()
    sheet.save(out, format="PNG", dpi=(PRINT_DPI, PRINT_DPI))
    return out.getvalue()


@router.get("/qr.png")
def route_qr_png(address: bool = True):
    """The download itself. `?address=0` for the code without it.

    404 when no cloud is configured, rather than a placeholder image: the Settings
    panel already hides the buttons in that case, so a request arriving here is a
    stale page or a typed URL, and a poster-shaped image saying "not configured"
    is the one thing worse than no file — it is the file that ends up on a wall.

    The two variants differ by filename as well as by content. They are made to be
    downloaded side by side and then found again in a downloads folder, where two
    files called `splouch-qr.png` and `splouch-qr (1).png` would be a coin toss.
    """
    data = invite()
    if not data["link"]:
        return Response(status_code=404)
    host = (data["origin"] or "").split("://")[-1].replace(":", "-").replace("/", "-")
    name = f"splouch-qr-{host}{'' if address else '-code-only'}.png"
    return Response(
        content=poster(data["link"], data["origin"] if address else None),
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-cache",
        },
    )


# ── The wall poster ────────────────────────────────────────────────────────────
# A page to tape up at the pool, made to be noticed from across the deck and to
# sell the app in the time it takes to walk past: the scoreboard wordmark, one
# headline, the code, three steps and the store badges. The code is the same link
# as the PNG's, so a phone with the app opens the meet list and one without lands
# on the cloud's `/add`, which offers the store.
#
# Drawn by Pillow at 300 dpi and wrapped in a one-page PDF written here rather
# than by Pillow's PDF writer, which stores colour as JPEG: a code's edges are the
# thing a camera reads, and they are drawn lossless. The artwork is PNGs
# pre-rendered from the SVGs by `tools/render_poster_art.py`, since the Pi has no
# SVG renderer.

# Two papers: US Letter, what North American pools print on, and A4 for the rest
# of the world. The layout is drawn for Letter; A4 is a little narrower, which the
# fitted text absorbs, and taller, which goes into the breathing room.
PAPERS = {
    "letter": (round(8.5 * PRINT_DPI), round(11 * PRINT_DPI)),
    "a4": (round(210 / 25.4 * PRINT_DPI), round(297 / 25.4 * PRINT_DPI)),
}
MARGIN = 150  # half an inch: inside what any office printer leaves blank

NAVY = "#06223B"
DEEP = "#093B86"
BLUE = "#1379CE"
YELLOW = "#FFC22E"
INK = "#1d2733"


def _art(name):
    return os.path.join(paths.STATIC_DIR, "img", "poster", name)


def _poster_strings(lang):
    """`[poster]` in *lang*, English underneath per key, and the language used."""
    codes = {code for code, _ in i18n.available_locales()}
    lang = lang if lang in codes else "en"
    base = i18n.locale_section("en", "poster")
    return lang, base if lang == "en" else {
        **base,
        **i18n.locale_section(lang, "poster"),
    }


def _badge(key, lang):
    """The store's pre-rendered badge in *lang*, else English, else ``None``."""
    for code in dict.fromkeys((lang, "en")):
        path = _art(f"{key}-{code}.png")
        if os.path.isfile(path):
            return Image.open(path).convert("RGBA")
    return None


def _face(file, size, weight):
    font = ImageFont.truetype(os.path.join(paths.STATIC_DIR, "fonts", file), size)
    font.set_variation_by_axes([weight])
    return font


def _display(size):
    return _face("Orbitron[wght].ttf", size, 900)


def _body(size, weight=500):
    return _face(FONT_FILE, size, weight)


def _width(font, text):
    left, _, right, _ = font.getbbox(text)
    return right - left


def _fit(make, texts, width, start):
    """The largest size up to *start* at which every one of *texts* fits *width*."""
    size = start
    while size > 20 and any(_width(make(size), t) > width for t in texts):
        size -= 4
    return make(size)


def _wrap(font, text, width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and _width(font, trial) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return [*lines, line] if line else lines


def _centred(draw, page_w, y, text, font, fill):
    """Draw *text* centred on the page with its glyph top at *y*; its bottom."""
    left, top, right, bottom = font.getbbox(text)
    draw.text(
        ((page_w - (right - left)) / 2 - left, y - top), text, font=font, fill=fill
    )
    return y + bottom - top


def _rounded(image, radius):
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, *image.size), radius, fill=255)
    return mask


def poster_page(link, origin, lang, paper="letter"):
    """The poster as a 300 dpi RGB image of a *paper* page (`PAPERS`)."""
    size = PAPERS[paper]
    # What a taller sheet has over Letter, shared between the two gaps either side
    # of the headline rather than left as a blank band at the bottom.
    spare = max(0, size[1] - PAPERS["letter"][1]) // 2
    lang, t = _poster_strings(lang)
    page = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(page)
    inner = size[0] - 2 * MARGIN

    # The scoreboard itself, edge to edge: the thing that says "swim meet" before a
    # word is read.
    mark = Image.open(_art("wordmark.png")).convert("RGBA")
    if mark.width != inner:
        mark = mark.resize((inner, round(mark.height * inner / mark.width)))
    page.paste(mark, (MARGIN, MARGIN), _rounded(mark, 70))
    y = MARGIN + mark.height + 90 + spare

    # One headline, both lines at the size the longer one allows, so a long
    # translation shrinks the pair rather than one line of it.
    lines = (t["headline_1"].upper(), t["headline_2"].upper())
    font = _fit(_display, lines, inner, 210)
    y = _centred(draw, size[0], y, lines[0], font, DEEP) + font.size // 4
    y = _centred(draw, size[0], y, lines[1], font, BLUE) + 70
    tagline = _fit(_body, [t["tagline"]], inner, 68)
    y = _centred(draw, size[0], y, t["tagline"], tagline, INK) + 110 + spare

    # The bottom line: where to go without the app, or without a camera. The host
    # only — what a reader would type — and drawn first so the row above knows how
    # much room it has.
    host = origin.split("://", 1)[-1] if origin else ""
    small = _body(46, 400)
    strong = _body(46, 700)
    rule_y = size[1] - MARGIN - 110
    draw.line((MARGIN, rule_y, size[0] - MARGIN, rule_y), fill="#d5dbe3", width=4)
    label = t["browser"] + " "
    total = _width(small, label) + _width(strong, host)
    x = (size[0] - total) / 2
    base = rule_y + 50
    draw.text((x, base), label, font=small, fill=INK, anchor="ls")
    draw.text(
        (x + _width(small, label), base), host, font=strong, fill=DEEP, anchor="ls"
    )
    bottom = rule_y - 70

    # The code, in a yellow frame with its call to action on the frame: as large as
    # the room left allows, up to ~3.4 in, which reads from three or four metres.
    card = min(1020, bottom - y - 40)
    top = y + 40
    border = 22
    draw.rounded_rectangle((MARGIN, top, MARGIN + card, top + card), 56, fill=YELLOW)
    draw.rounded_rectangle(
        (MARGIN + border, top + border, MARGIN + card - border, top + card - border),
        40,
        fill="white",
    )
    code = segno.make(link, error="m")
    modules = code.symbol_size(border=2)[0]
    room = card - 2 * border - 40
    buf = io.BytesIO()
    code.save(buf, kind="png", scale=max(1, room // modules), border=2, dark=NAVY)
    buf.seek(0)
    qr = Image.open(buf).convert("RGB")
    page.paste(qr, (MARGIN + (card - qr.width) // 2, top + (card - qr.height) // 2))

    pill = _display(60)
    word = t["scan"].upper()
    pw, ph = _width(pill, word) + 110, 120
    px = MARGIN + (card - pw) // 2
    draw.rounded_rectangle(
        (px, top - ph // 2, px + pw, top + ph // 2), ph // 2, fill=NAVY
    )
    draw.text((px + pw / 2, top), word, font=pill, fill=YELLOW, anchor="mm")

    # Beside it: three steps, then the badges, centred on the frame.
    col_x = MARGIN + card + 100
    col_w = size[0] - MARGIN - col_x
    dot = 120
    text_x = col_x + dot + 40
    text_w = size[0] - MARGIN - text_x
    body = _body(58, 500)
    steps = [_wrap(body, t[f"step_{n}"], text_w) for n in (1, 2, 3)]
    line_h = round(body.size * 1.3)
    gap = 60
    badges = [b for b in (_badge("ios", lang), _badge("android", lang)) if b]
    badge_gap = 40
    in_a_row = sum(b.width for b in badges) + badge_gap * (len(badges) - 1) <= col_w
    badge_h = (
        (
            max(b.height for b in badges)
            if in_a_row
            else sum(b.height + badge_gap for b in badges) - badge_gap
        )
        if badges
        else 0
    )
    heights = [max(dot, len(lines) * line_h) for lines in steps]
    block = sum(heights) + gap * 2 + (gap + 20 + badge_h if badges else 0)
    sy = top + max(0, (card - block) // 2)
    number = _display(64)
    for n, (lines, h) in enumerate(zip(steps, heights, strict=True), start=1):
        draw.ellipse((col_x, sy, col_x + dot, sy + dot), fill=BLUE)
        draw.text(
            (col_x + dot / 2, sy + dot / 2),
            str(n),
            font=number,
            fill="white",
            anchor="mm",
        )
        ty = sy + max(0, (dot - len(lines) * line_h) // 2)
        for line in lines:
            draw.text(
                (text_x, ty + line_h / 2), line, font=body, fill=NAVY, anchor="lm"
            )
            ty += line_h
        sy += h + gap
    sy += 20
    bx = col_x
    for b in badges:
        page.paste(b, (bx, sy), b)
        if in_a_row:
            bx += b.width + badge_gap
        else:
            sy += b.height + badge_gap
    return page


def pdf(image, dpi=PRINT_DPI):
    """A one-page PDF of an RGB *image*, stored lossless (Flate), at *dpi*."""
    width, height = image.size
    pts = (width * 72 / dpi, height * 72 / dpi)
    pixels = zlib.compress(image.convert("RGB").tobytes(), 6)
    content = f"q {pts[0]:.2f} 0 0 {pts[1]:.2f} 0 0 cm /Im0 Do Q".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {pts[0]:.2f} {pts[1]:.2f}] "
            "/Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>"
        ).encode(),
        (
            f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} "
            "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
            f"/Length {len(pixels)} >>\nstream\n"
        ).encode()
        + pixels
        + b"\nendstream",
        f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


@router.get("/poster.pdf")
def route_poster_pdf(lang: str = "", paper: str = "letter"):
    """The wall poster, in the meet's language unless `?lang=` names another, on
    US Letter unless `?paper=a4`.

    404 without a cloud, for the reason `/qr.png` gives: the panel hides the button
    then, and a poster with nothing to scan is the one that ends up on a wall.
    """
    data = invite()
    if not data["link"]:
        return Response(status_code=404)
    paper = paper if paper in PAPERS else "letter"
    host = (data["origin"] or "").split("://")[-1].replace(":", "-").replace("/", "-")
    page = poster_page(
        data["link"],
        data["origin"],
        lang or state.settings.get("locale", "en"),
        paper,
    )
    return Response(
        content=pdf(page),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="splouch-poster-{host}{"" if paper == "letter" else "-a4"}.pdf"',
            "Cache-Control": "no-cache",
        },
    )
