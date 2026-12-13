"""The reader's lane order on the web boards (docs/app.md `L-26`, `lanes.js`).

Runs `shared/static/js/lanes.js` against a small DOM that keeps real parent/child
order, which the page harness's stub (`tests/jsc.py`) does not: what is checked here
is which row ends up where, and that needs `appendChild` to move things.
"""

import json
import os
import subprocess

import pytest

from jsc import HAS_JS_ENGINE, js_argv

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

pytestmark = pytest.mark.skipif(
    not HAS_JS_ENGINE, reason="needs a JavaScript engine (osascript or node)"
)

with open(
    os.path.join(REPO, "shared", "static", "js", "lanes.js"), encoding="utf-8"
) as f:
    _LANES = f.read()

# A fresh page per scenario: new elements, new globals, and lanes.js evaluated again,
# so no scenario sees another's state. localStorage is passed in, to stand for what an
# earlier visit left behind.
_DOM = r"""
function El(id) {
    var me = this;
    this.id = id; this.parentNode = null; this.children = []; this.cls = {};
    this.style = {}; this.hidden = false; this.textContent = ''; this.innerHTML = '';
    this.q = {}; this.on = {}; this.offsetHeight = 40;
    this.classList = {
        add: function (c) { me.cls[c] = true; },
        remove: function (c) { delete me.cls[c]; },
        toggle: function (c, on) { if (on) me.cls[c] = true; else delete me.cls[c]; },
        contains: function (c) { return !!me.cls[c]; }
    };
}
El.prototype.appendChild = function (c) {
    if (c.parentNode) {
        var a = c.parentNode.children;
        a.splice(a.indexOf(c), 1);
    }
    c.parentNode = this;
    this.children.push(c);
    return c;
};
El.prototype.querySelector = function (sel) {
    return this.q[sel] || (this.q[sel] = new El(sel));
};
El.prototype.addEventListener = function (t, f) { this.on[t] = f; };
El.prototype.matches = function () { return false; };
El.prototype.getBoundingClientRect = function () {
    return { top: this.parentNode ? this.parentNode.children.indexOf(this) * 40 : 0 };
};

var document, window, location, localStorage, byId;
function setTimeout() { return 0; }
function clearTimeout() {}

function page(n, storage, search) {
    byId = {};
    var tbody = new El('tbody'), list = new El('spoken_lanes');
    for (var i = 1; i <= n; i++) {
        tbody.appendChild(byId['row' + i] = new El('row' + i));
        byId['row' + i].classList.add(i % 2 ? 'timing-row-odd' : 'timing-row-even');
        list.appendChild(byId['spoken_lane' + i] = new El('spoken_lane' + i));
    }
    var store = storage || {};
    localStorage = {
        getItem: function (k) { return k in store ? store[k] : null; },
        setItem: function (k, v) { store[k] = String(v); }
    };
    location = { search: search || '' };
    document = {
        body: new El('body'), on: {},
        getElementById: function (id) { return byId[id] || null; },
        createElement: function (t) { return new El(t); },
        addEventListener: function (t, f) { this.on[t] = f; }
    };
    window = {
        on: {},
        matchMedia: function () { return { matches: false }; },
        addEventListener: function (t, f) { this.on[t] = f; }
    };
    (0, eval)(SRC);
    return { tbody: tbody, list: list, store: store, header: new El('header') };
}

function ids(parent) { return parent.children.map(function (c) { return c.id; }).join(' '); }
function stripes(p) {
    return p.tbody.children.map(function (r) {
        return r.cls['timing-row-odd'] ? 'o' : r.cls['timing-row-even'] ? 'e' : '?';
    }).join('');
}
function button(p) {
    var b = document.body.children[0] || p.header.children[0];
    return {
        heard: b.q['.lanes-btn-sr'].textContent,
        hidden: b.hidden,
        cls: b.className,
        click: b.on.click
    };
}
"""


def _run(tmp_path, body):
    path = tmp_path / "lanes.js"
    path.write_text(
        "var SRC = " + json.dumps(_LANES) + ";\n" + _DOM + "\n" + body,
        encoding="utf-8",
    )
    res = subprocess.run(
        js_argv(str(path)), capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _start(**opts):
    base = {"rows": 4, "pool": "up", "meet": "m1"}
    return "SplouchLanes.start(" + json.dumps({**base, **opts}) + ");"


def test_the_pool_order_is_where_a_reader_starts(tmp_path):
    out = _run(
        tmp_path,
        "var p = page(4);"
        + _start(pool="down")
        + """
        JSON.stringify([ids(p.tbody), ids(p.list), stripes(p), button(p).heard])""",
    )
    assert out == [
        "row4 row3 row2 row1",
        "spoken_lane4 spoken_lane3 spoken_lane2 spoken_lane1",
        # The stripes stay with the screen position, not the lane.
        "oeoe",
        "Lane order, 4 to 1",
    ]


def test_a_readers_own_choice_outranks_the_pool(tmp_path):
    out = _run(
        tmp_path,
        "var p = page(4, {'splouch_lanes:m1': 'up'});"
        + _start(pool="down")
        + """
        JSON.stringify(ids(p.tbody))""",
    )
    assert out == "row1 row2 row3 row4"


def test_a_flip_is_kept_for_that_meet_only(tmp_path):
    out = _run(
        tmp_path,
        "var p = page(4);"
        + _start()
        + """
        button(p).click();
        var first = [ids(p.tbody), p.store['splouch_lanes:m1'], button(p).heard];
        var q = page(4, p.store);"""
        + _start(meet="m2")
        + """
        JSON.stringify(first.concat([ids(q.tbody)]))""",
    )
    assert out == [
        "row4 row3 row2 row1",
        "down",
        "Lane order, 4 to 1",
        "row1 row2 row3 row4",
    ]


def test_the_address_outranks_everything_and_a_flip_there_is_not_kept(tmp_path):
    out = _run(
        tmp_path,
        "var p = page(4, {'splouch_lanes:m1': 'up'}, '?nosplash&lanes=down');"
        + _start()
        + """
        var before = ids(p.tbody);
        button(p).click();
        JSON.stringify([before, ids(p.tbody), p.store['splouch_lanes:m1']])""",
    )
    assert out == ["row4 row3 row2 row1", "row1 row2 row3 row4", "up"]


def test_results_in_place_order_turn_nothing_and_keep_the_choice(tmp_path):
    out = _run(
        tmp_path,
        "var p = page(4, {'splouch_lanes:m1': 'down'});"
        + _start(enabled=False)
        + """
        var r = [ids(p.tbody), button(p).hidden];
        SplouchLanes.enable(true);
        r.push(ids(p.tbody), stripes(p), button(p).hidden);
        SplouchLanes.enable(false);
        r.push(ids(p.tbody), stripes(p), button(p).hidden, SplouchLanes.order());
        JSON.stringify(r)""",
    )
    assert out == [
        "row1 row2 row3 row4",
        True,
        "row4 row3 row2 row1",
        "oeoe",
        False,
        "row1 row2 row3 row4",
        "oeoe",
        True,
        "down",
    ]


def test_another_tab_flipping_turns_this_one(tmp_path):
    out = _run(
        tmp_path,
        "var p = page(4);"
        + _start()
        + """
        window.on.storage({key: 'splouch_lanes:other', newValue: 'down'});
        var a = ids(p.tbody);
        window.on.storage({key: 'splouch_lanes:m1', newValue: 'down'});
        JSON.stringify([a, ids(p.tbody)])""",
    )
    assert out == ["row1 row2 row3 row4", "row4 row3 row2 row1"]


def test_a_pool_numbered_from_lane_zero(tmp_path):
    out = _run(
        tmp_path,
        "var p = page(4);"
        + _start(firstLane=0, pool="down")
        + """
        JSON.stringify(button(p).heard)""",
    )
    assert out == "Lane order, 3 to 0"


def test_in_the_shell_the_button_stays_in_the_header(tmp_path):
    """The `/mobile` shell's tab: a fixed button in the header bar, no hiding."""
    out = _run(
        tmp_path,
        "var p = page(4);"
        "SplouchLanes.start({rows: 4, pool: 'up', meet: 'm1', control: 'fixed',"
        " header: p.header});"
        """
        JSON.stringify([p.header.children.length, document.body.children.length,
                        button(p).cls, !!document.body.cls['lanes-idle'],
                        !!document.on.pointermove])""",
    )
    assert out == [1, 0, "lanes-btn lanes-fixed", False, False]


def test_on_its_own_the_button_waits_for_a_real_mouse_move(tmp_path):
    """A board on a wall: hidden, cursor too, until the mouse actually moves."""
    out = _run(
        tmp_path,
        "var p = page(4);"
        + _start(control="hover")
        + """
        var b = document.body.children[0], r = [b.className, !!document.body.cls['lanes-idle']];
        // The first event is where the cursor already was; the same place again
        // is a browser re-sending it, not a person.
        document.on.pointermove({pointerType: 'mouse', screenX: 10, screenY: 10});
        document.on.pointermove({pointerType: 'mouse', screenX: 10, screenY: 10});
        r.push(!!b.cls['lanes-awake']);
        document.on.pointermove({pointerType: 'mouse', screenX: 12, screenY: 10});
        r.push(!!b.cls['lanes-awake'], !!document.body.cls['lanes-idle']);
        JSON.stringify(r)""",
    )
    assert out == ["lanes-btn lanes-hover", True, False, True, False]
