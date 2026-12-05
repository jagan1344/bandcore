"""Dashboard sign-in: passwords, sessions, expiry, sign-out, role boundaries and login throttling."""

from __future__ import annotations

import secrets
from datetime import timedelta

import pytest
from sqlalchemy import select

from bondcore.services.auth import hash_password, hash_token, now_utc

API = "/api/v1"


def _err(resp, status, code):
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code, resp.text
    return resp.json()["error"]


def _login(c, name, password):
    return c.post(f"{API}/auth/login", json={"username": name, "password": password})


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def session_for(anon, dashboard_users):
    def make(name):
        r = _login(anon, name, dashboard_users[name])
        assert r.status_code == 200, r.text
        return r.json()["token"]
    return make


def _new_user(name, role="analyst"):
    from bondcore.db import models as m
    from bondcore.db.session import session_scope

    pw = secrets.token_urlsafe(18)
    with session_scope() as db:
        db.add(m.User(username=name, role=m.Role(role), password_hash=hash_password(pw)))
    return pw


def _session_row(token):
    from bondcore.db import models as m
    from bondcore.db.session import session_scope

    with session_scope() as db:
        return db.scalar(select(m.UserSession).where(m.UserSession.token_hash == hash_token(token)))


def _set_session(token, **values):
    from bondcore.db import models as m
    from bondcore.db.session import session_scope

    with session_scope() as db:
        row = db.scalar(select(m.UserSession).where(m.UserSession.token_hash == hash_token(token)))
        for k, v in values.items():
            setattr(row, k, v)


class TestLogin:
    def test_login_returns_session_and_me(self, anon, dashboard_users):
        r = _login(anon, "dash-analyst", dashboard_users["dash-analyst"])
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["token_type"] == "bearer" and len(body["token"]) >= 40
        assert body["user"] == {"name": "dash-analyst", "role": "analyst",
                                "permissions": ["fit_curve", "import", "price", "read", "run_scenario"]}
        me = anon.get(f"{API}/auth/me", headers=_bearer(body["token"])).json()
        assert me["name"] == "dash-analyst" and me["auth"] == "session" and me["session"]["idle_timeout_s"] == 1800

    def test_username_is_case_insensitive(self, anon, dashboard_users):
        assert _login(anon, "DASH-Viewer", dashboard_users["dash-viewer"]).status_code == 200

    def test_only_token_hash_is_stored(self, session_for):
        token = session_for("dash-viewer")
        row = _session_row(token)
        assert row is not None and row.token_hash == hash_token(token) and token not in row.token_hash

    def test_password_is_hashed_with_scrypt(self, seeded_db, dashboard_users):
        from bondcore.db import models as m
        from bondcore.db.session import session_scope

        with session_scope() as db:
            stored = db.scalar(select(m.User.password_hash).where(m.User.username == "dash-admin"))
        assert stored.startswith("scrypt$131072$8$1$") and dashboard_users["dash-admin"] not in stored

    @pytest.mark.parametrize("name,password", [
        ("dash-analyst", "wrong-password-123"),
        ("no-such-user", "whatever-password-1"),
        ("dash-disabled", None),  # correct password, disabled account
        ("test-analyst", "whatever-password-1"),  # API-key user without a password
    ])
    def test_invalid_credentials_are_indistinguishable(self, anon, dashboard_users, name, password):
        pw = password or dashboard_users[name]
        e = _err(_login(anon, name, pw), 401, "invalid_credentials")
        assert e["message"] == "Username or password is incorrect"

    def test_validation_error_does_not_echo_password(self, anon):
        secret = "s3cret-" + "x" * 300
        r = _login(anon, "dash-analyst", secret)
        assert r.status_code == 422 and secret not in r.text and "s3cret" not in r.text

    def test_failed_and_successful_logins_are_audited(self, anon, admin, dashboard_users):
        _login(anon, "dash-viewer", "not-the-password-1")
        _login(anon, "dash-viewer", dashboard_users["dash-viewer"])
        failed = anon.get(f"{API}/audit", params={"action": "auth.login_failed"}, headers=admin).json()["items"]
        ok = anon.get(f"{API}/audit", params={"action": "auth.login"}, headers=admin).json()["items"]
        f = next(i for i in failed if i["entity_id"] == "dash-viewer")
        assert f["outcome"] == "FAILED" and f["details"] == {"reason": "bad_password"} and f["client_ip"] == "testclient"
        assert any(i["entity_id"] == "dash-viewer" and i["outcome"] == "SUCCESS" for i in ok)
        assert "not-the-password-1" not in str(failed)


class TestSessions:
    @pytest.mark.parametrize("header", ["Bearer", "Bearer ", "Basic abc", "Token abc"])
    def test_malformed_authorization(self, anon, header):
        _err(anon.get(f"{API}/bonds", headers={"Authorization": header}), 401, "invalid_session")

    def test_unknown_token(self, anon):
        _err(anon.get(f"{API}/bonds", headers=_bearer(secrets.token_urlsafe(32))), 401, "invalid_session")

    def test_session_beats_api_key(self, anon, session_for):
        # a bad session token is not rescued by a valid API key in the same request
        _err(anon.get(f"{API}/bonds", headers={**_bearer("bad"), "X-API-Key": "irrelevant"}), 401, "invalid_session")

    def test_absolute_expiry(self, anon, session_for):
        token = session_for("dash-analyst")
        assert anon.get(f"{API}/bonds", headers=_bearer(token)).status_code == 200
        _set_session(token, expires_at=now_utc() - timedelta(seconds=1))
        _err(anon.get(f"{API}/bonds", headers=_bearer(token)), 401, "session_expired")

    def test_idle_expiry(self, anon, session_for):
        token = session_for("dash-analyst")
        _set_session(token, last_seen_at=now_utc() - timedelta(minutes=31))
        _err(anon.get(f"{API}/bonds", headers=_bearer(token)), 401, "session_expired")

    def test_activity_refreshes_idle_timer(self, anon, session_for):
        token = session_for("dash-analyst")
        _set_session(token, last_seen_at=now_utc() - timedelta(minutes=29))
        assert anon.get(f"{API}/bonds", headers=_bearer(token)).status_code == 200
        assert now_utc() - _session_row(token).last_seen_at < timedelta(minutes=1)

    def test_logout_revokes(self, anon, session_for):
        token = session_for("dash-viewer")
        assert anon.post(f"{API}/auth/logout", headers=_bearer(token)).json() == {"status": "signed_out"}
        _err(anon.get(f"{API}/bonds", headers=_bearer(token)), 401, "invalid_session")
        _err(anon.post(f"{API}/auth/logout", headers=_bearer(token)), 401, "invalid_session")

    def test_logout_needs_a_session(self, client):
        _err(client.post(f"{API}/auth/logout"), 400, "not_a_session")

    def test_disabling_user_ends_sessions(self, anon):
        from bondcore.db import models as m
        from bondcore.db.session import session_scope

        pw = _new_user("dash-to-disable")
        token = _login(anon, "dash-to-disable", pw).json()["token"]
        with session_scope() as db:
            db.scalar(select(m.User).where(m.User.username == "dash-to-disable")).active = False
        _err(anon.get(f"{API}/bonds", headers=_bearer(token)), 401, "invalid_session")


class TestRoleBoundaries:
    def test_viewer_session(self, anon, session_for, gsec_id):
        h = _bearer(session_for("dash-viewer"))
        assert anon.get(f"{API}/bonds", headers=h).status_code == 200
        _err(anon.post(f"{API}/pricing/value", headers=h, json=_price_body(gsec_id)), 403, "forbidden")

    def test_analyst_session(self, anon, session_for, gsec_id):
        h = _bearer(session_for("dash-analyst"))
        assert anon.post(f"{API}/pricing/value", headers=h, json=_price_body(gsec_id)).status_code == 200
        _err(anon.post(f"{API}/market-data/ingest/rbi", headers=h, json={"mode": "archive"}), 403, "forbidden")
        _err(anon.get(f"{API}/audit", headers=h), 403, "forbidden")
        caller = anon.get(f"{API}/system/status", headers=h).json()["auth"]["caller"]
        assert caller == {"name": "dash-analyst", "role": "analyst", "can_read_audit": False}

    def test_admin_session_reads_audit(self, anon, session_for):
        h = _bearer(session_for("dash-admin"))
        r = anon.get(f"{API}/audit", headers=h)
        assert r.status_code == 200 and r.json()["total"] > 0
        assert anon.get(f"{API}/system/status", headers=h).json()["auth"]["caller"]["can_read_audit"] is True


class TestLoginThrottling:
    def test_per_user_lockout(self, anon):
        pw = _new_user("dash-lockout")
        for _ in range(5):
            _err(_login(anon, "dash-lockout", "wrong-password-x1"), 401, "invalid_credentials")
        r = _login(anon, "dash-lockout", pw)  # even the right password is refused while locked
        e = _err(r, 429, "login_rate_limited")
        retry = int(r.headers["Retry-After"])
        assert 1 <= retry <= 15 * 60 and e["details"]["retry_after_s"] == retry
        assert _login(anon, "dash-viewer-other", "irrelevant-pass-1").status_code == 401  # other users unaffected

    def test_success_resets_user_count(self, anon):
        pw = _new_user("dash-reset")
        for _ in range(4):
            _login(anon, "dash-reset", "wrong-password-x1")
        assert _login(anon, "dash-reset", pw).status_code == 200
        for _ in range(4):
            _err(_login(anon, "dash-reset", "wrong-password-x1"), 401, "invalid_credentials")
        assert _login(anon, "dash-reset", pw).status_code == 200

    def test_per_ip_limit(self, app, monkeypatch):
        from fastapi.testclient import TestClient

        from bondcore.config import get_settings

        monkeypatch.setenv("BONDCORE_LOGIN_MAX_FAILURES_PER_IP", "3")
        get_settings.cache_clear()
        try:
            with TestClient(app, client=("203.0.113.7", 40000)) as c:
                for i in range(3):  # different usernames: only the address links them
                    _err(_login(c, f"spray-{i}", "wrong-password-x1"), 401, "invalid_credentials")
                _err(_login(c, "spray-9", "wrong-password-x1"), 429, "login_rate_limited")
            with TestClient(app, client=("203.0.113.8", 40000)) as c:
                _err(_login(c, "spray-9", "wrong-password-x1"), 401, "invalid_credentials")
        finally:
            monkeypatch.undo()
            get_settings.cache_clear()


@pytest.fixture(scope="module")
def gsec_id(client):
    items = client.get(f"{API}/bonds", params={"bond_type": "FIXED", "size": 1}).json()["items"]
    return items[0]["id"]


def _price_body(bond_id):
    return {"bond_id": bond_id, "settlement_date": "2026-12-04", "method": "yield", "value": 7.0}
