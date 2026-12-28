"""Languages, labels, themes and event names — the parts that only need a code.

Split out of ``state`` because none of it depends on this server's runtime: give a
function a language code and it answers the same way on any machine. That is also
why the signatures take a code rather than reading ``settings`` — ``state`` keeps
the settings-aware wrappers (``load_locale()``, ``display_strings()`` …) that the
routes and templates already call, and supplies the default from ``settings``
there.

What both servers agree on — the label-style rule, the locale file readers, the
`GET /i18n/{lang}` body, the shipped palette — now lives once in
``shared/py/splouch_i18n.py`` and is re-exported below. What stays here is what
only a Pi does: reading themes off this machine, and decomposing an event name
into the parts a client renders (the relay forwards those parts, it never parses
them). See docs/architecture/cloud-parity.md.

Not to be confused with ``routes/i18n.py``, which is the HTTP endpoint that serves
:func:`i18n_bundle` to clients.
"""

import glob
import os
import re
import tomllib

import paths
import splouch_i18n

# The half both servers share, re-exported so `state` and the routes keep reaching
# for `i18n.X` as they always have. The readers below bind this server's locales
# directory; the relay's copy binds its own.
from splouch_i18n import (
    _FALLBACK_LABELS,
    DEFAULT_THEME_COLORS,
    DEFAULT_THEME_FONTS,
    STYLED_LABEL_KEYS as STYLED_LABEL_KEYS,
    compose_event_name,
    excludes_nobody,
    heat_name_parts as heat_name_parts,
    heat_round as heat_round,
    resolve_labels,
)


def available_locales():
    """``(code, display name)`` for every language this server serves."""
    return splouch_i18n.available_locales(paths.LOCALES_DIR)


def locale_section(code, section):
    """One section of a served language file, as shipped."""
    return splouch_i18n.locale_section(paths.LOCALES_DIR, code, section)


def panel_section(code, section):
    """One section of a language's operator-panel file, English-merged per key."""
    return splouch_i18n.panel_section(paths.PANEL_LOCALES_DIR, code, section)


def i18n_bundle(code):
    """`GET /i18n/{lang}` (api.md §5.9) for this server's locale files.

    Read fresh, not cached: an operator editing a locale file on this Pi sees the
    change on the next request. The relay caches instead — it serves one fixed set
    of files to many phones — which is why the reader is the caller's to supply.
    """
    return splouch_i18n.i18n_bundle(
        code,
        read_section=locale_section,
        available=dict(available_locales()),
    )


_STROKE_ALIASES = [
    ("individual medley", "medley"),
    ("breaststroke", "breaststroke"),
    ("backstroke", "backstroke"),
    ("butterfly", "butterfly"),
    ("freestyle", "freestyle"),
    ("medley", "medley"),
    ("breast", "breaststroke"),
    ("back", "backstroke"),
    ("free", "freestyle"),
    ("fly", "butterfly"),
    ("im", "medley"),
]

_GENDER_PATTERNS = [
    (r"\bwomen(?:'s)?\b", "women"),
    (r"\bgirls?(?:'s)?\b", "girls"),
    (r"\bmen(?:'s)?\b", "men"),
    (r"\bboys?(?:'s)?\b", "boys"),
    (r"\bmixed\b", "mixed"),
]


def labels_for(code, style):
    """Column headers for one language, in one label style.

    Falls back to the built-in English table when the language ships no `[labels]`
    section at all — a board with blank headers is worse than an untranslated one.
    """
    labels = locale_section(code, "labels")
    if not labels:
        return dict(_FALLBACK_LABELS)
    return resolve_labels(labels, style)


def display_strings(code):
    """Status strings for a native display, English-merged.

    An untranslated key falls back to English rather than rendering blank on a TV
    at the far end of the pool.
    """
    base = locale_section("en", "display")
    return base if code == "en" else {**base, **locale_section(code, "display")}


def panel_strings(code, *sections):
    """Operator-panel strings, later sections winning on a clash.

    `[chrome]` underneath `[settings]` is the case this exists for: the sidebar is
    the same markup here and in the cloud's /admin, so its words live in one
    section both pages read, while a page-specific override stays possible.
    """
    out = {}
    for section in sections:
        out.update(panel_section(code, section))
    return out


def event_translations(code, short=False):
    """The `[event_name]` vocabulary a parsed event name is rendered against, or
    `[event_name_short]`, the Schedule cards' (docs/app.md `S-01`)."""
    return locale_section(code, "event_name_short" if short else "event_name")


def _read_locale_name(path, fallback):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f).get("meta", {}).get("name", fallback)
    except Exception:
        return fallback


def list_locales():
    result = []
    for path in sorted(glob.glob(os.path.join(paths.LOCALES_DIR, "*.toml"))):
        code = os.path.splitext(os.path.basename(path))[0]
        result.append((code, _read_locale_name(path, code)))
    return result


def _read_theme_name(path, fallback):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f).get("name", fallback)
    except Exception:
        return fallback


def list_builtin_themes():
    return [
        (
            os.path.splitext(os.path.basename(p))[0],
            _read_theme_name(p, os.path.splitext(os.path.basename(p))[0]),
        )
        for p in sorted(glob.glob(os.path.join(paths.THEME_FOLDER, "*.toml")))
    ]


def list_custom_themes():
    return [
        (
            os.path.splitext(os.path.basename(p))[0],
            _read_theme_name(p, os.path.splitext(os.path.basename(p))[0]),
        )
        for p in sorted(glob.glob(os.path.join(paths.CUSTOM_THEME_FOLDER, "*.toml")))
    ]


def load_theme(code):
    path = os.path.join(paths.CUSTOM_THEME_FOLDER, code + ".toml")
    if not os.path.exists(path):
        path = os.path.join(paths.THEME_FOLDER, code + ".toml")
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        colors = {**DEFAULT_THEME_COLORS, **data.get("colors", {})}
        fonts = {**DEFAULT_THEME_FONTS, **data.get("fonts", {})}
        return colors, fonts
    except Exception:
        return dict(DEFAULT_THEME_COLORS), dict(DEFAULT_THEME_FONTS)


# Distances, with and without a unit. Metric only: nothing in this project renders
# yards, and matching `50y` here would print it as "50 m" — a wrong distance reads
# worse than a missing one.
_UNITS = r"(?:metres|meters|metre|meter|m)"
_DIST_WITH_UNIT = re.compile(
    r"\b(\d+\s*[xX]\s*\d+|\d+)\s*" + _UNITS + r"\b", re.IGNORECASE
)
_DIST_BARE = re.compile(r"\b(\d+\s*[xX]\s*\d+|\d+)\b")


def parse_event_name(raw, round_key="", as_is=False):
    """Decompose a raw event name into language-neutral parts.

    Keys, not words: ``stroke``, ``gender`` and ``age_key`` name entries in a
    locale's ``[event_name]`` table, so one parse renders in every language the
    server ships. That is what lets a spectator reading in Spanish at a French meet
    get a Spanish event name (docs/app.md `T-04`, `T-06`) — the alternative is three
    client repos re-implementing the regexes below and drifting.

    ``age`` carries a numeric band verbatim (``≤12``, ``12-13``) because a number
    needs no translation; ``age_key`` carries ``open`` / ``senior``, which do.

    ``round`` (``final`` / ``semifinal``) is not in the name at all: it comes from
    the Lenex EVENT and is passed in, so the parts carry everything a composer needs.

    ``as_is`` skips the parse: every part is empty but ``raw`` and ``round``, so
    every composer falls back to the name as the meet file has it. That is for a
    meet whose names are not swimming's (artistic swimming: `Duet Free Routine`
    would otherwise read as "Freestyle"), chosen per meet in Settings → Meet.
    """
    if not raw:
        return None
    if as_is:
        return {
            "raw": raw,
            "dist": "",
            "stroke": "",
            "relay": False,
            "gender": "",
            "age": "",
            "age_key": "",
            "round": round_key,
        }
    s = raw.strip()

    gender = ""
    for pat, key in _GENDER_PATTERNS:
        if re.search(pat, s, re.IGNORECASE):
            gender = key
            break

    age, age_key = "", ""
    s_rest = s
    age_m = re.search(
        r"\b(\d+)\s*(?:[Uu](?:nder)?|&\s*[Uu]nder|[Aa]nd\s+[Uu]nder)\b"
        r"|\b[Uu](\d+)\b",
        s,
    )
    if age_m:
        num = age_m.group(1) or age_m.group(2)
        age = "≤" + num
        s_rest = s[: age_m.start()] + s[age_m.end() :]
    else:
        # `13 & Over`, `13 and over`, `13+`: written `13+`, as `age_band` writes a
        # Lenex AGEGROUP with no upper limit. Before this the band was dropped,
        # and in a name with no distance unit its `13` was read as the distance.
        over_m = re.search(
            r"\b(\d{1,2})\s*(?:(?:&|and)\s*[Oo]ver\b|\+)", s, re.IGNORECASE
        )
        range_m = re.search(r"\b(\d{1,2})-(\d{1,2})\b", s)
        if over_m:
            age = over_m.group(1) + "+"
            s_rest = s[: over_m.start()] + s[over_m.end() :]
        elif range_m:
            lo, hi = range_m.groups()
            # One age, `8-8`, reads as `age_band` writes it: `8`.
            age = lo if lo == hi else f"{lo}-{hi}"
            s_rest = s[: range_m.start()] + s[range_m.end() :]
        elif re.search(r"\bopen\b", s, re.IGNORECASE):
            age_key = "open"
            s_rest = re.sub(r"\bopen\b", "", s, flags=re.IGNORECASE)
        elif re.search(r"\bsenior\b", s, re.IGNORECASE):
            age_key = "senior"
            s_rest = re.sub(r"\bsenior\b", "", s, flags=re.IGNORECASE)
    # A band that leaves nobody out (`84 & Under`, `0-99`) is taken out of the
    # name all the same, so its number is never read as the distance, but not
    # written: it says nothing (`excludes_nobody`).
    if age:
        ages = [int(n) for n in re.findall(r"\d+", age)]
        lo = None if age.startswith("≤") else ages[0]
        hi = None if age.endswith("+") else ages[-1]
        if excludes_nobody(lo, hi):
            age = ""

    is_relay = bool(re.search(r"\brelay\b", s_rest, re.IGNORECASE))

    # A distance with its unit attached first — `100m`, `4x50 m`, `200 metres` —
    # then a bare number as the fallback.
    #
    # The unit pass is not a nicety. `\b(\d+)\b` cannot match `100` in `100m`:
    # there is no word boundary between a digit and a letter, so the whole distance
    # vanished and `100m Freestyle` rendered as just "Freestyle" ("libre" in
    # French). Splash and Hy-Tek both export the glued form, so this was every
    # event at a real meet, not an edge case.
    #
    # Trying the unit first also settles which number is the distance when a name
    # carries more than one: `Mixed 13 & Over 4x50m Freestyle Relay` used to take
    # the `13` from the age band and call it the distance.
    dist = ""
    dist_m = _DIST_WITH_UNIT.search(s_rest) or _DIST_BARE.search(s_rest)
    if dist_m:
        dist = re.sub(r"\s+", "", dist_m.group(1))

    stroke = ""
    for alias, key in _STROKE_ALIASES:
        if re.search(r"\b" + re.escape(alias) + r"\b", s_rest, re.IGNORECASE):
            stroke = key
            break

    return {
        "raw": raw,
        "dist": dist,
        "stroke": stroke,
        "relay": is_relay,
        "gender": gender,
        "age": age,
        "age_key": age_key,
        "round": round_key,
    }


def translate_event_name(raw, ev, round_key="", as_is=False):
    """One raw name rendered in one locale — ``compose(parse(raw))``."""
    if not ev or not raw:
        return raw
    return compose_event_name(parse_event_name(raw, round_key, as_is), ev)
