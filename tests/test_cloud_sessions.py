"""The cloud admin panel signs in once, at /login, and runs on a session from then on.

The password crosses the wire once, a sign-out ends the session on the server and
not only in the browser, and a changed password or a deleted user ends every
session of that login at once.
"""

import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "cloud"))

HTML = {"accept": "text/html,application/xhtml+xml"}


@pytest.fixture
def cloud(monkeypatch, tmp_path, pg):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADMIN_USER", "owner")
    monkeypatch.setenv("ADMIN_PASSWORD", "owner-pw")
    import cloud_auth

    monkeypatch.setattr(cloud_auth, "_admin_fails", {})
    cloud_auth.load_creds()  # seeds the owner, as on a new install
    cloud_auth.add_user("meetdesk", "m-pw", ["meets"])
    return cloud_auth


def _client():
    from starlette.testclient import TestClient

    import cloud_control

    # Not `with`: the lifespan would start the maintenance loop and test meets.
    return TestClient(
        cloud_control.app, base_url="https://splouch.org", follow_redirects=False
    )


def _sign_in(client, user, pw, nxt=""):
    data = {"username": user, "password": pw}
    if nxt:
        data["next"] = nxt
    return client.post("/login", data=data)


def _session_rows(pg):
    with pg.conn() as c:
        return c.execute("SELECT * FROM admin_sessions").fetchall()


def test_the_panel_sends_a_browser_to_the_sign_in_form(cloud):
    client = _client()
    r = client.get("/admin", headers=HTML)
    assert r.status_code == 303
    assert r.headers["location"] == "/login?next=%2Fadmin"
    # The panel's own fetches get a 401 they can show, not a page to follow.
    assert client.get("/admin/stats").status_code == 401
    # And nothing asks the browser for Basic credentials any more.
    assert "www-authenticate" not in client.get("/admin").headers
    assert client.get("/login").status_code == 200


def test_signing_in_opens_the_panel_with_a_locked_down_cookie(cloud):
    client = _client()
    r = _sign_in(client, "owner", "owner-pw")
    assert r.status_code == 303
    assert r.headers["location"] == "/admin"
    cookie = r.headers["set-cookie"].lower()
    assert cookie.startswith(cloud.SESSION_COOKIE + "=")
    for flag in ("httponly", "secure", "samesite=lax", "path=/"):
        assert flag in cookie
    assert client.get("/admin", headers=HTML).status_code == 200
    # Signed in already, the form sends you on.
    assert client.get("/login").headers["location"] == "/admin"


def test_a_wrong_password_or_unknown_name_gets_no_session(cloud, pg):
    client = _client()
    for user, pw in (("owner", "nope"), ("meetdesk", "owner-pw"), ("nobody", "x")):
        r = _sign_in(client, user, pw)
        assert r.status_code == 401
        assert "set-cookie" not in r.headers
    assert _session_rows(pg) == []


def test_the_table_keeps_no_token_a_copy_could_sign_in_with(cloud, pg):
    token = cloud.start_session("owner")
    (row,) = _session_rows(pg)
    assert token not in repr(row)
    assert cloud.session_user(token) == ("owner", set(cloud.CLOUD_ROLES))
    assert cloud.session_user(row["token_hash"]) is None


def test_signing_out_ends_the_session_on_the_server(cloud):
    client = _client()
    _sign_in(client, "owner", "owner-pw")
    token = client.cookies[cloud.SESSION_COOKIE]
    r = client.get("/logout")
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    # A copy of the cookie taken before signing out opens nothing after.
    replay = _client()
    replay.cookies.set(cloud.SESSION_COOKIE, token, domain="splouch.org")
    assert replay.get("/admin", headers=HTML).status_code == 303


def test_a_new_password_ends_every_session_of_that_login(cloud, pg):
    desk = cloud.start_session("meetdesk")
    owner = cloud.start_session("owner")
    cloud.update_user("meetdesk", password="new-pw")  # the Users tab
    assert cloud.session_user(desk) is None
    assert cloud.session_user(owner) is not None

    # A password changed without going through update_user — a restored backup,
    # the owner's row rewritten — ends them too: the session holds the old salt.
    creds = cloud.load_creds()
    pw_hash, salt = cloud.hash_password("other-pw")
    cloud.save_creds({**creds, "password_hash": pw_hash, "salt": salt})
    assert cloud.session_user(owner) is None
    assert _session_rows(pg) == []


def test_a_role_change_applies_to_a_session_at_once(cloud):
    token = cloud.start_session("meetdesk")
    assert cloud.session_user(token) == ("meetdesk", {"meets"})
    cloud.update_user("meetdesk", roles=["organizers"])
    assert cloud.session_user(token) == ("meetdesk", {"organizers"})


def test_a_deleted_user_is_signed_out_everywhere(cloud, pg):
    token = cloud.start_session("meetdesk")
    cloud.delete_user("meetdesk")
    assert cloud.session_user(token) is None
    assert _session_rows(pg) == []


def test_renaming_the_owner_ends_the_old_name_s_sessions(cloud):
    token = cloud.start_session("owner")
    cloud.save_creds({**cloud.load_creds(), "user": "Zoë"})
    assert cloud.session_user(token) is None


@pytest.mark.parametrize(
    "column, age, alive",
    [
        ("last_seen", "11 hours", True),
        ("last_seen", "13 hours", False),
        ("created", "6 days", True),
        ("created", "8 days", False),
    ],
)
def test_a_session_ends_when_idle_or_too_old(cloud, pg, column, age, alive):
    token = cloud.start_session("owner")
    with pg.conn() as c:
        c.execute(f"UPDATE admin_sessions SET {column} = now() - interval '{age}'")
    assert (cloud.session_user(token) is not None) is alive


def test_use_keeps_a_session_alive_without_a_write_per_request(cloud, pg):
    token = cloud.start_session("owner")
    with pg.conn() as c:
        c.execute("UPDATE admin_sessions SET last_seen = now() - interval '1 minute'")
    cloud.session_user(token)
    (row,) = _session_rows(pg)
    before = row["last_seen"]
    with pg.conn() as c:
        c.execute("UPDATE admin_sessions SET last_seen = now() - interval '10 hours'")
    assert cloud.session_user(token) is not None
    (row,) = _session_rows(pg)
    assert row["last_seen"] > before  # touched: 10 hours is past the 5-minute step


def test_the_maintenance_pass_forgets_dead_sessions(cloud, pg):
    cloud.start_session("owner")
    live = cloud.start_session("meetdesk")
    with pg.conn() as c:
        c.execute(
            "UPDATE admin_sessions SET last_seen = now() - interval '2 days' "
            "WHERE username = 'owner'"
        )
    cloud.prune_sessions()
    assert [r["username"] for r in _session_rows(pg)] == ["meetdesk"]
    assert cloud.session_user(live) is not None


def test_changing_your_own_password_keeps_you_and_only_you_signed_in(cloud):
    here, elsewhere = _client(), _client()
    _sign_in(here, "meetdesk", "m-pw")
    _sign_in(elsewhere, "meetdesk", "m-pw")
    r = here.post(
        "/admin",
        data={
            "action": "change_credentials",
            "current_password": "m-pw",
            "new_password": "new-pw",
            "new_password2": "new-pw",
        },
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/admin"
    assert here.get("/admin", headers=HTML).status_code == 200
    assert elsewhere.get("/admin", headers=HTML).status_code == 303
    assert cloud.verify_user("meetdesk", "new-pw") == {"meets"}


def test_the_owner_renamed_stays_signed_in_under_the_new_name(cloud):
    client = _client()
    _sign_in(client, "owner", "owner-pw")
    client.post(
        "/admin",
        data={
            "action": "change_credentials",
            "current_password": "owner-pw",
            "new_user": "Zoë",
            "new_password": "new-pw",
            "new_password2": "new-pw",
        },
    )
    token = client.cookies[cloud.SESSION_COOKIE]
    assert cloud.session_user(token) == ("Zoë", set(cloud.CLOUD_ROLES))


def test_signing_in_returns_to_the_page_asked_for(cloud):
    client = _client()
    r = _sign_in(client, "owner", "owner-pw", nxt="/admin/test")
    assert r.headers["location"] == "/admin/test"


@pytest.mark.parametrize(
    "target, lands",
    [
        ("/admin", "/admin"),
        ("/admin/test", "/admin/test"),
        ("/admin/backup/keys?full=1", "/admin/backup/keys"),
        ("/admin/no-such-page", "/admin"),
        ("/admin/diag/{job_id}", "/admin"),
        ("/admin/update", "/admin"),  # POST only
        ("", "/admin"),
        ("/", "/admin"),
        ("https://evil.example/admin", "/admin"),
        ("//evil.example", "/admin"),
        ("/admin\\@evil.example", "/admin"),
        ("/admin\t//evil.example", "/admin"),
    ],
)
def test_the_sign_in_form_is_no_open_redirect(target, lands):
    import cloud_control

    assert cloud_control._safe_next(target) == lands


def test_a_page_elsewhere_cannot_sign_the_browser_in(cloud, pg):
    """Signed in under an attacker's own account, the admin would type secrets
    into a panel whose every change the attacker can then read."""
    client = _client()
    for site in ("cross-site", "same-site"):
        r = client.post(
            "/login",
            data={"username": "meetdesk", "password": "m-pw"},
            headers={"sec-fetch-site": site},
        )
        assert r.status_code == 403
    assert _session_rows(pg) == []
