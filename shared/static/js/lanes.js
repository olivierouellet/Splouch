// @ts-check
/* The reader's lane order on the web boards (docs/app.md `L-26`).

   One script for the kiosk board (`/live`) and the phone pages (`/live-mobile`,
   `/results`, inside the `/mobile` shell or on their own). The order comes from,
   first to last:

   1. `?lanes=up` or `?lanes=down` in the page's address: a screen set up once
      for the stand it faces. A flip there lasts until the page reloads.
   2. The reader's own choice for this meet, kept in localStorage.
   3. The pool's: Settings → Phones (`lane_direction`) for the phone pages,
      Settings → Displays (`board_lane_direction`) for the kiosk board.

   The control is one button. In the shell it sits in the board's header, as the
   apps put it in their top bar. Anywhere else the page may be a scoreboard on a
   wall, so the button shows only while someone moves a mouse, touches the screen
   or presses a key, and goes again after a few seconds; so does the cursor.

   What turns is the order of the rows and nothing else: each row keeps its lane
   number, the stripes stay with the screen position, the header row stays on top.
   The screen reader's list (`#spoken_lanes`) turns with the rows. */
var SplouchLanes = (function () {
    var KEY = 'splouch_lanes:';
    var HIDE_MS = 3000;
    var SLIDE_MS = 350;

    var rows = [];
    var spoken = [];
    var dir = 'up';
    var enabled = true;
    var fromUrl = false;
    var key = '';
    var words = { label: 'Lane order', value: '{first} to {last}' };
    var firstLane = 1;
    var onMove = null;
    var btn = null;
    var hideTimer = null;

    function get(k) {
        try {
            return localStorage.getItem(k);
        } catch (e) {
            return null;
        }
    }
    function put(k, v) {
        try {
            localStorage.setItem(k, v);
        } catch (e) {}
    }
    function valid(d) {
        return d === 'up' || d === 'down';
    }
    function reducedMotion() {
        return !!(
            window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
        );
    }

    /* `?lanes=` from the address, or '' when it names neither order. */
    function urlChoice() {
        var m = /[?&]lanes=(up|down)(?:&|$)/.exec(location.search || '');
        return m ? m[1] : '';
    }

    /* Row elements top to bottom for an order: lane order, or its reverse. */
    function sequence(list, d) {
        var out = list.slice();
        return d === 'down' && enabled ? out.reverse() : out;
    }

    function tops() {
        return rows.map(function (r) {
            return r.getBoundingClientRect ? r.getBoundingClientRect().top : 0;
        });
    }

    /* Stripes follow the screen position, not the lane (`L-26`). */
    function restripe(ordered) {
        ordered.forEach(function (r, i) {
            r.classList.toggle('timing-row-odd', i % 2 === 0);
            r.classList.toggle('timing-row-even', i % 2 === 1);
        });
    }

    function reorder(list, d) {
        var parent = list.length ? list[0].parentNode : null;
        if (!parent) return [];
        var ordered = sequence(list, d);
        ordered.forEach(function (el) {
            parent.appendChild(el);
        });
        return ordered;
    }

    /* Each row slides from where it was to where it now is: measured before and
       after the move, then started at the old place and let go. */
    function place(animate) {
        var before = animate && !reducedMotion() ? tops() : null;
        var ordered = reorder(rows, dir);
        reorder(spoken, dir);
        if (!ordered.length) return;
        restripe(ordered);
        if (!before) {
            if (onMove) onMove();
            return;
        }
        var after = tops();
        rows.forEach(function (r, i) {
            r.style.transition = 'none';
            r.style.transform = 'translateY(' + (before[i] - after[i]) + 'px)';
        });
        ordered[0].getBoundingClientRect(); // lay out at the old places before letting go
        rows.forEach(function (r) {
            r.style.transition = 'transform ' + SLIDE_MS + 'ms ease';
            r.style.transform = '';
        });
        setTimeout(function () {
            rows.forEach(function (r) {
                r.style.transition = '';
            });
            if (onMove) onMove();
        }, SLIDE_MS + 50);
    }

    /* Arrows drawn, `Lane order, 1 to 8` heard: the order now on screen. */
    function label() {
        if (!btn) return;
        var first = firstLane;
        var last = firstLane + rows.length - 1;
        if (dir === 'down') {
            var t = first;
            first = last;
            last = t;
        }
        var heard = btn.querySelector('.lanes-btn-sr');
        if (heard)
            heard.textContent =
                words.label +
                ', ' +
                words.value.replace('{first}', String(first)).replace('{last}', String(last));
        btn.hidden = !enabled;
    }

    function set(d, animate) {
        if (!valid(d)) return;
        var moved = d !== dir;
        dir = d;
        if (moved && enabled) place(animate);
        label();
    }

    function flip() {
        var d = dir === 'down' ? 'up' : 'down';
        if (!fromUrl) put(KEY + key, d);
        set(d, true);
    }

    /* ── The button that comes and goes ─────────────────────────────────────── */
    var lastX = null;
    var lastY = null;

    function wake() {
        if (!btn) return;
        btn.classList.add('lanes-awake');
        document.body.classList.remove('lanes-idle');
        clearTimeout(hideTimer);
        hideTimer = setTimeout(sleep, HIDE_MS);
    }
    /* Not from under a pointer resting on it, nor from a keyboard user's focus. */
    function sleep() {
        var held = false;
        try {
            held = btn.matches(':hover') || btn.matches(':focus-visible');
        } catch (e) {}
        if (held) {
            hideTimer = setTimeout(sleep, HIDE_MS);
            return;
        }
        btn.classList.remove('lanes-awake');
        document.body.classList.add('lanes-idle');
    }
    /* A browser may send a `pointermove` without the mouse moving — on load, or
       when the page lays out again under a resting cursor. Only a change of
       position counts, and the first event seen is where the cursor already was. */
    function onPointerMove(e) {
        if (e.pointerType && e.pointerType !== 'mouse' && e.pointerType !== 'pen') return;
        var moved = lastX !== null && (e.screenX !== lastX || e.screenY !== lastY);
        lastX = e.screenX;
        lastY = e.screenY;
        if (moved) wake();
    }

    function makeButton(mode) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'lanes-btn lanes-' + mode;
        b.innerHTML =
            '<svg aria-hidden="true" viewBox="0 0 24 24" width="1em" height="1em" fill="none"' +
            ' stroke="currentColor" stroke-width="2" stroke-linecap="round"' +
            ' stroke-linejoin="round"><path d="M7 4v16M3 8l4-4 4 4M17 20V4M13 16l4 4 4-4"/></svg>' +
            '<span class="lanes-btn-sr"></span>';
        b.addEventListener('click', flip);
        return b;
    }

    /* opts: rows (count), pool ('up'|'down'), meet (key for the reader's choice),
       control ('hover' | 'fixed'), header (element the fixed button goes in),
       firstLane, words {label, value}, onMove (after the rows settle), enabled. */
    function start(opts) {
        var n = opts.rows || 0;
        for (var i = 1; i <= n; i++) {
            var r = document.getElementById('row' + i);
            if (r) rows.push(r);
            var s = document.getElementById('spoken_lane' + i);
            if (s) spoken.push(s);
        }
        firstLane = opts.firstLane === undefined ? 1 : opts.firstLane;
        if (opts.words) {
            if (opts.words.label) words.label = opts.words.label;
            if (opts.words.value) words.value = opts.words.value;
        }
        onMove = opts.onMove || null;
        enabled = opts.enabled !== false;
        key = opts.meet || '';

        var fromAddress = urlChoice();
        fromUrl = !!fromAddress;
        var mine = get(KEY + key);
        var initial = fromAddress || (valid(mine) ? mine : '') || opts.pool;
        dir = 'up';

        var mode = opts.control === 'fixed' && opts.header ? 'fixed' : 'hover';
        btn = makeButton(mode);
        if (mode === 'fixed') {
            opts.header.appendChild(btn);
        } else {
            document.body.appendChild(btn);
            document.body.classList.add('lanes-idle');
            document.addEventListener('pointermove', onPointerMove);
            document.addEventListener('pointerdown', wake);
            document.addEventListener('keydown', wake);
        }

        /* Another tab of the same shell flipped: the Scoreboard and Results tabs
           are one reader's one choice for this meet. */
        window.addEventListener('storage', function (e) {
            if (fromUrl || e.key !== KEY + key) return;
            set(e.newValue, true);
        });

        set(valid(initial) ? initial : 'up', false);
    }

    /* Results in place order is a ranking with no lane to turn around (`R-06`):
       the rows go back to their own order and the button goes, while the
       choice is kept for the next heat in lane order. */
    function enable(on) {
        on = !!on;
        if (on === enabled) return;
        enabled = on;
        reorder(rows, dir);
        reorder(spoken, dir);
        restripe(sequence(rows, dir));
        label();
    }

    /* The order the reader has chosen, shown or not. */
    function order() {
        return dir;
    }

    return { start: start, enable: enable, order: order };
})();
