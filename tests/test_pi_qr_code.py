"""The QR code an operator downloads for a poster (`app.md` `P-16`).

**The code names the cloud, not this Pi**, and that is the single property worth
defending here, because the other answer is the tempting one. The useful server at
a pool *is* the Pi in the building — no internet dependency, an unthrottled race
clock (`P-11`) — so a code carrying `http://splouch.local:5000` looks obviously
right until you ask who reads a poster:

* a spectator on cellular, for whom a `.local` name resolves to nothing;
* a spectator on a guest network with client isolation, where mDNS is blocked even
  though they did join the wifi;
* and a spectator whose phone reaches it fine — the only one of the three it works
  for.

A poster cannot ask which of those it is being read by, so it names the address
that works from all three. The Pi is offered afterwards, by `P-12`'s browse, once
the reader is on the picker and their phone is on the venue's network.

The second thing that falls out of naming a cloud: a cloud session's launch screen
is the **meet list**, so the reader lands there rather than on a board — which is
where `P-06`'s unofficial-results disclaimer is. A Pi session skips the picker
(§0.2), so a code naming a Pi would have walked a first-time spectator straight
past a **must**.

**The file is the poster, not a picture of a code.** It is a download rather than a
page, so whatever it does not carry is lost for good — which is why the address is
drawn into the image and why the resolution is fixed to something printable rather
than to whatever a screen wanted.
"""

import io
import os
from pathlib import Path

import pytest
from PIL import Image

import splouch_links
import state
from routes import qr as qr_route
from routes.qr import invite, poster, route_poster_pdf, route_qr_png

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

QR_ROUTE = os.path.join(REPO, "server", "routes", "qr.py")
CLOUD_TAB = os.path.join(REPO, "server", "templates", "settings", "cloud.html")


@pytest.fixture
def cloud(monkeypatch):
    """Point this Pi at a cloud, restoring whatever the settings dict held."""

    def set_url(url):
        monkeypatch.setitem(state.settings, "cloud_relay_url", url)

    set_url("https://splouch.org")
    return set_url


def image(address=True):
    data = invite()
    return Image.open(
        io.BytesIO(poster(data["link"], data["origin"] if address else None))
    )


# ── what the code carries ──────────────────────────────────────────────────────


def test_the_code_names_the_cloud_this_pi_publishes_to(cloud):
    assert (
        invite()["link"] == "https://splouch.org/add?server=https%3A%2F%2Fsplouch.org"
    )


def test_no_local_address_is_ever_minted(cloud, monkeypatch):
    """The property this whole feature turns on.

    A `.local` name resolves only for a device already on the venue's wifi, and a
    poster cannot ask. Whatever the Pi's own hostname is, none of it may reach the
    code.
    """
    monkeypatch.setattr("socket.gethostname", lambda: "splouch")
    data = invite()
    assert ".local" not in data["link"]
    assert data["origin"] == "https://splouch.org"


def test_a_club_cloud_is_carried_under_the_apps_default_host(cloud):
    """The two halves come from different places, and only one is configurable.

    The authority must be the host the app verified; the `server=` value is the
    cloud this Pi publishes to. They are the same string in the canonical
    deployment and differ for a club running its own relay.
    """
    cloud("https://scores.myclub.ca")
    link = invite()["link"]
    assert link.startswith(f"{splouch_links.DEFAULT_APP_SERVER}/add?")
    assert link.endswith("server=https%3A%2F%2Fscores.myclub.ca")


def test_the_default_host_is_not_taken_from_the_pi_s_own_setting(cloud):
    """A Pi cannot be asked what the app on a stranger's phone was built against."""
    cloud("https://scores.myclub.ca")
    assert "scores.myclub.ca/add" not in invite()["link"]


def test_the_code_does_not_depend_on_how_the_panel_was_reached(cloud):
    """`invite()` takes no request, which is the structural form of this test.

    A poster minted from the operator's address bar would carry whatever they
    happened to type, and there is no way for that to leak in if the function
    cannot see it.
    """
    import inspect

    assert not inspect.signature(invite).parameters


def test_the_code_leads_to_a_meet_list_and_not_to_a_board(cloud):
    """`P-06`'s disclaimer lives on the picker, and a Pi session skips the picker.

    A cloud origin is what keeps the notice in the path of a spectator who arrived
    by camera — the reader who has most likely never seen it.
    """
    origin = invite()["origin"]
    assert origin.startswith("https://")
    assert not splouch_links.is_local_name(origin.split("://", 1)[1].split(":")[0])


# ── the file is the poster ─────────────────────────────────────────────────────


def test_the_image_is_big_enough_to_print(cloud):
    """~10 cm across at 300 dpi, the size a code wants to be read from a metre or two.

    Checked as a physical size rather than a pixel count, because the pixel count
    alone does not say how large anything prints.
    """
    sheet = image()
    # PNG stores density as whole pixels per *metre*, so 300 dpi comes back as
    # 299.9994 — the format cannot represent it exactly and the rounding is not
    # a bug to chase.
    dpi = sheet.info["dpi"][0]
    assert round(dpi) == 300, "without this a word processor lays it out at 96 dpi"
    cm = sheet.width / dpi * 2.54
    assert 9 <= cm <= 12, f"{cm:.1f} cm across"


def test_a_longer_address_does_not_make_a_bigger_poster(cloud):
    """The module count grows with the URL, so the scale is derived per symbol.

    Left as a constant, a club with a long domain would get a physically larger
    code than `splouch.org` from the same button.
    """
    short = image()
    cloud("https://scores.swimclub-montreal.ca")
    long = image()
    assert abs(short.width - long.width) < short.width * 0.1


def test_the_address_is_drawn_under_the_code(cloud):
    """A download carries no page around it, so what is not in the file is lost.

    A code alone fails completely the moment a camera will not focus on a wall,
    and it is also the only way anyone checks the poster says the right thing.
    """
    sheet = image()
    assert sheet.height > sheet.width, "no room was left under the code"
    strip = sheet.crop((0, sheet.width, sheet.width, sheet.height)).convert("L")
    assert strip.getextrema()[0] < 128, "the space under the code is blank"


def test_the_address_never_overflows_the_width(cloud):
    """The type is fitted to the code, so a long club domain cannot run off the edge."""
    cloud("https://scores.a-very-long-swimming-club-name-indeed.example.com")
    sheet = image()
    strip = sheet.crop((0, sheet.width, sheet.width, sheet.height)).convert("L")
    edges = [
        strip.crop((0, 0, 4, strip.height)),
        strip.crop((strip.width - 4, 0, strip.width, strip.height)),
    ]
    for edge in edges:
        assert edge.getextrema()[0] > 200, "ink is touching the edge of the sheet"


def test_the_code_is_drawn_crisp_and_not_scaled_up(cloud):
    """A QR is squares, and resampling softens the edges a camera looks for.

    Pure black and white with nothing in between is what says no interpolation
    happened on the way out.
    """
    code = image().crop((0, 0, image().width, image().width)).convert("L")
    greys = [
        value
        for value, count in enumerate(code.histogram())
        if count and 16 < value < 240
    ]
    assert not greys, f"intermediate greys in the code: {greys[:5]}"


# ── the download ───────────────────────────────────────────────────────────────


def test_the_code_only_variant_is_the_code_and_nothing_else(cloud):
    """For a layout that prints the address itself — a programme, a slide.

    A second copy underneath would be a duplicate to keep in sync with whatever
    the layout already says.
    """
    bare = image(address=False)
    assert bare.width == bare.height, "a text block was left under the code"
    assert bare.width == image().width, "the code itself changed size between the two"
    assert round(bare.info["dpi"][0]) == 300, (
        "the bare one has to print at the same size"
    )


def test_the_variant_with_the_address_is_the_default(cloud):
    """`P-16`: a code on a wall with no readable address has no fallback.

    The default is what an operator gets by not thinking about it, so it is the
    one that survives a camera that will not focus — and the one anyone can check
    the poster against.
    """
    import inspect

    assert inspect.signature(poster).parameters["origin"].default is None
    assert inspect.signature(route_qr_png).parameters["address"].default is True
    assert route_qr_png().body != route_qr_png(address=False).body


def test_the_two_variants_are_told_apart_in_a_downloads_folder(cloud):
    """They are made to be fetched side by side, and then found again later.

    Two files called `splouch-qr.png` and `splouch-qr (1).png` would be a coin
    toss at the point where it matters, which is after the operator has forgotten.
    """
    names = [
        route_qr_png(address=a).headers["content-disposition"] for a in (True, False)
    ]
    assert names[0] != names[1]
    assert "code-only" in names[1] and "code-only" not in names[0]


def test_the_panel_offers_the_poster_and_the_bare_code(cloud):
    tab = Path(CLOUD_TAB).read_text(encoding="utf-8")
    assert 'href="/poster.pdf" download' in tab
    assert 'href="/poster.pdf?paper=a4" download' in tab
    assert 'href="/qr.png?address=0" download' in tab


def test_the_download_is_a_png_attachment_named_for_the_server(cloud):
    response = route_qr_png()
    assert response.status_code == 200
    assert response.media_type == "image/png"
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="splouch-qr-splouch.org.png"'
    )


def test_no_cloud_configured_serves_no_image(cloud):
    """Rather than a poster-shaped picture saying "not configured".

    That is the one output worse than none, because it is the one that ends up on
    a wall.
    """
    cloud("")
    assert invite()["link"] is None and invite()["reason"] == "no_cloud"
    assert route_qr_png().status_code == 404


@pytest.mark.parametrize(
    "url",
    [
        "http://splouch.local",
        "http://localhost:5056",
        "http://192.168.1.50:5056",
        "http://10.0.2.2:5056",
        "https://192.168.1.50",
    ],
)
def test_a_cloud_on_the_local_network_mints_nothing(cloud, url):
    """The client accepts these, so `parse_origin` does — a poster may not.

    A reader on cellular reaches none of them, and private addresses joining
    `P-12`'s local set must not widen what a Pi prints.
    """
    cloud(url)
    assert invite()["link"] is None and invite()["reason"] == "no_cloud"


def test_a_cloud_url_the_app_would_refuse_is_the_same_answer(cloud):
    """Cleartext to a public name: refused as a server, so refused as a code."""
    cloud("http://scores.example.com")
    assert invite()["reason"] == "no_cloud"
    assert route_qr_png().status_code == 404


# ── where the operator finds it ────────────────────────────────────────────────


def test_the_button_lives_with_the_field_it_is_made_of():
    """The Cloud tab, because the code is built from the Server URL above it."""
    tab = Path(CLOUD_TAB).read_text(encoding="utf-8")
    assert 'href="/poster.pdf" download' in tab
    assert "cloud_relay_url" in tab


def test_the_button_is_hidden_rather_than_dead_without_a_cloud():
    """And the line in its place names the field to fill."""
    tab = Path(CLOUD_TAB).read_text(encoding="utf-8")
    assert "{% if qr_link %}" in tab
    assert "t.qr_no_cloud" in tab


def test_the_link_shape_is_the_shared_one():
    """The Pi and the cloud's `GET /add` must not drift, so neither owns the shape."""
    source = Path(QR_ROUTE).read_text(encoding="utf-8")
    assert "splouch_links" in source
    assert "/add?" not in source, "the link is built by the shared helper, not here"
    assert splouch_links.INVITE_PATH == "/add"


# ── the wall poster ────────────────────────────────────────────────────────────


def test_the_poster_is_a_pdf_attachment_named_for_the_server(cloud):
    response = route_poster_pdf()
    assert response.status_code == 200
    assert response.media_type == "application/pdf"
    assert response.body.startswith(b"%PDF-")
    assert response.body.rstrip().endswith(b"%%EOF")
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="splouch-poster-splouch.org.pdf"'
    )


def test_no_cloud_configured_serves_no_poster(cloud):
    cloud("")
    assert route_poster_pdf().status_code == 404


def test_the_poster_is_a_letter_page_at_print_resolution(cloud):
    """8.5 × 11 in at 300 dpi, and the PDF says so in points."""
    data = invite()
    page = qr_route.poster_page(data["link"], data["origin"], "en")
    assert page.size == (2550, 3300)
    assert b"/MediaBox [0 0 612.00 792.00]" in qr_route.pdf(page)


def test_the_code_on_the_poster_is_stored_lossless(cloud):
    """Pillow's PDF writer stores colour as JPEG; a code's edges are what a camera
    reads, so the page is Flate-compressed pixels and never DCT."""
    body = route_poster_pdf().body
    assert b"/FlateDecode" in body
    assert b"/DCTDecode" not in body


@pytest.mark.parametrize("lang", ["en", "fr", "es", "xx"])
def test_the_poster_renders_in_every_language_and_falls_back(cloud, lang):
    data = invite()
    page = qr_route.poster_page(data["link"], data["origin"], lang)
    assert page.size == (2550, 3300)


def test_the_poster_speaks_the_meet_s_language_unless_asked(cloud, monkeypatch):
    seen = []
    real = qr_route.poster_page
    monkeypatch.setattr(
        qr_route, "poster_page", lambda *a: seen.append(a[2]) or real(*a)
    )
    monkeypatch.setitem(state.settings, "locale", "fr")
    route_poster_pdf()
    route_poster_pdf(lang="es")
    assert seen == ["fr", "es"]


def test_every_badge_has_its_poster_art():
    """`tools/render_poster_art.py` turns each badge SVG into the PNG the Pi draws;
    a badge added without running it would vanish from the poster unnoticed."""
    img = Path(REPO, "shared", "static", "img")
    for svg in (img / "badges").glob("*.svg"):
        assert (img / "poster" / f"{svg.stem}.png").is_file(), svg.name
    assert (img / "poster" / "wordmark.png").is_file()


def test_every_language_has_the_poster_s_words():
    import tomllib

    base = Path(REPO, "shared", "locales")
    keys = set(tomllib.loads((base / "en.toml").read_text())["poster"])
    for path in base.glob("*.toml"):
        assert set(tomllib.loads(path.read_text())["poster"]) == keys, path.name


def test_the_poster_comes_on_a4_too(cloud):
    """210 × 297 mm at 300 dpi, named apart from the Letter one in a downloads
    folder; a paper it does not know is Letter rather than an error."""
    data = invite()
    page = qr_route.poster_page(data["link"], data["origin"], "fr", "a4")
    assert page.size == (2480, 3508)
    assert b"/MediaBox [0 0 595.20 841.92]" in qr_route.pdf(page)
    response = route_poster_pdf(paper="a4")
    assert response.headers["content-disposition"].endswith('-a4.pdf"')
    assert (
        route_poster_pdf(paper="tabloid")
        .headers["content-disposition"]
        .endswith('splouch.org.pdf"')
    )
