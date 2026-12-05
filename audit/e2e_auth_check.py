"""End-to-end sign-in checks against a running dashboard (Next.js) and API.

    python audit/e2e_auth_check.py [--web http://localhost:3000] [--api http://127.0.0.1:8000]

Uses the local users created with `bondcore set-password NAME --generate-to .secrets/dashboard-NAME.txt`
(admin, analyst, viewer). Passwords and session tokens are read and sent, never printed or written to
the report. Cookies are handled by hand because the session cookie is Secure and these requests use
plain http on localhost (browsers allow that; Python's cookie jar does not).

Writes audit/out/e2e_auth.json and exits non-zero if any check fails. Note: makes 26 failed sign-in
attempts for a non-existent user named e2e-nobody-HHMMSS (new each run), which locks that name for
15 minutes and counts toward the per-address limit (20 per 15 minutes by default).
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "audit" / "out" / "e2e_auth.json"
results: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  (' + detail + ')') if detail else ''}")


def password(user: str) -> str:
    return (ROOT / ".secrets" / f"dashboard-{user}.txt").read_text().strip()


def set_cookies(resp: httpx.Response) -> dict[str, dict]:
    """name -> {value, attrs} for every Set-Cookie header."""
    out = {}
    for raw in resp.headers.get_list("set-cookie"):
        parts = [p.strip() for p in raw.split(";")]
        name, _, value = parts[0].partition("=")
        attrs = {}
        for p in parts[1:]:
            k, _, v = p.partition("=")
            attrs[k.lower()] = v or True
        out[name] = {"value": value, "attrs": attrs}
    return out


class Browser:
    """Minimal same-origin browser: keeps cookies, sends Origin on POST like a real browser does."""

    def __init__(self, web: str, client_ip: str | None = None):
        self.web = web.rstrip("/")
        self.c = httpx.Client(base_url=self.web, follow_redirects=False, timeout=60)
        self.jar: dict[str, str] = {}
        # each simulated browser can present its own address; the dashboard
        # passes X-Forwarded-For on to the API, which uses it for the per-address sign-in limit
        self.client_ip = client_ip

    def _headers(self, extra=None, origin=True):
        h = {}
        if self.jar:
            h["cookie"] = "; ".join(f"{k}={v}" for k, v in self.jar.items())
        if origin:
            h["origin"] = self.web
        if self.client_ip:
            h["x-forwarded-for"] = self.client_ip
        h.update(extra or {})
        return h

    def _keep(self, r):
        for k, v in set_cookies(r).items():
            if v["value"] == "" or v["attrs"].get("max-age") == "0":
                self.jar.pop(k, None)
            else:
                self.jar[k] = v["value"]
        return r

    def get(self, path, **kw):
        return self._keep(self.c.get(path, headers=self._headers(kw.pop("headers", None), origin=False), **kw))

    def post(self, path, origin=True, **kw):
        return self._keep(self.c.post(path, headers=self._headers(kw.pop("headers", None), origin=origin), **kw))

    def csrf(self):
        return next((v for k, v in self.jar.items() if k.endswith("bc_csrf")), None)

    def session(self):
        return next((v for k, v in self.jar.items() if k.endswith("bc_session")), None)

    def login(self, user, pw=None):
        return self.post("/api/auth/login", json={"username": user, "password": pw or password(user)})


def code(r: httpx.Response) -> str | None:
    try:
        return r.json()["error"]["code"]
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default="http://localhost:3000")
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    a = ap.parse_args()
    api = httpx.Client(base_url=a.api, timeout=60)
    # fresh random addresses (RFC 2544 benchmarking range, 131k addresses) so earlier runs' failures do not count
    addrs = [f"198.{18 + secrets.randbelow(2)}.{secrets.randbelow(256)}.{1 + secrets.randbelow(254)}" for _ in range(5)]
    ip = addrs.__getitem__

    # --- unauthenticated ---
    b = Browser(a.web, ip(0))
    for page in ("/", "/bonds", "/pricing", "/system"):
        r = b.get(page)
        check(f"unauthenticated {page} redirects to sign-in", r.status_code == 307 and "/login" in r.headers.get("location", ""),
              f"{r.status_code} {r.headers.get('location', '')}")
    r = b.get("/login")
    check("sign-in page is public", r.status_code == 200)
    r = b.get("/api/bc/v1/bonds")
    check("proxy without session returns 401", r.status_code == 401 and code(r) == "authentication_required")
    r = b.post("/api/bc/v1/pricing/value", json={})
    check("proxy POST without session returns 401", r.status_code == 401)
    r = api.get("/api/v1/bonds")
    check("direct API without credentials returns 401", r.status_code == 401 and code(r) == "authentication_required")
    r = api.get("/api/health")
    check("API liveness probe stays open", r.status_code == 200)

    # --- sign-in failures ---
    r = b.login("analyst", "definitely-not-the-password")
    check("wrong password rejected with generic message", r.status_code == 401 and code(r) == "invalid_credentials"
          and not set_cookies(r), f"{r.status_code}")
    r = b.login(f"nobody-{secrets.token_hex(4)}", "whatever-password-1")
    check("unknown user gets the same response", r.status_code == 401 and code(r) == "invalid_credentials")
    r = b.post("/api/auth/login", origin=False, json={"username": "analyst", "password": password("analyst")})
    check("sign-in without Origin refused", r.status_code == 403 and code(r) == "bad_origin" and not set_cookies(r))
    r = b.post("/api/auth/login", origin=False, headers={"origin": "https://evil.example"},
               json={"username": "analyst", "password": password("analyst")})
    check("cross-site sign-in refused", r.status_code == 403 and code(r) == "bad_origin")
    r = b.post("/api/bc/v1/auth/login", json={"username": "analyst", "password": "x"})
    check("API sign-in is not reachable through the data proxy", r.status_code in (401, 404))

    # --- analyst session ---
    analyst = Browser(a.web, ip(1))
    r = analyst.login("analyst")
    ck = set_cookies(r)
    sess = next((v for k, v in ck.items() if k.endswith("bc_session")), None)
    csrf = next((v for k, v in ck.items() if k.endswith("bc_csrf")), None)
    check("analyst signs in", r.status_code == 200 and r.json()["user"]["role"] == "analyst")
    check("response body carries no session token", "token" not in r.json())
    check("session cookie is HttpOnly, Secure, SameSite=Strict, Path=/, __Host- prefixed",
          bool(sess) and sess["attrs"].get("httponly") is True and sess["attrs"].get("secure") is True
          and str(sess["attrs"].get("samesite")).lower() == "strict" and sess["attrs"].get("path") == "/"
          and any(k.startswith("__Host-") and k.endswith("bc_session") for k in ck),
          ", ".join(sorted(k for k in (sess or {}).get("attrs", {}))))
    check("session cookie lifetime is at most 8 hours", bool(sess) and 0 < int(sess["attrs"].get("max-age", 0)) <= 8 * 3600,
          f"max-age={sess['attrs'].get('max-age') if sess else None}")
    check("CSRF cookie is readable by page scripts but Secure and Strict",
          bool(csrf) and "httponly" not in csrf["attrs"] and csrf["attrs"].get("secure") is True)

    for page in ("/", "/bonds", "/system"):
        r = analyst.get(page)
        check(f"signed-in {page} renders", r.status_code == 200)
    r = analyst.get("/api/bc/v1/auth/me")
    check("me reports analyst via session", r.status_code == 200 and r.json()["role"] == "analyst" and r.json()["auth"] == "session")
    bonds = analyst.get("/api/bc/v1/bonds", params={"bond_type": "FIXED", "size": 1}).json()["items"]
    body = {"bond_id": bonds[0]["id"], "settlement_date": "2026-12-04", "method": "yield", "value": 7.0}
    r = analyst.post("/api/bc/v1/pricing/value", json=body)
    check("POST without CSRF header refused", r.status_code == 403 and code(r) == "csrf_failed")
    r = analyst.post("/api/bc/v1/pricing/value", json=body, headers={"x-csrf-token": "forged"})
    check("POST with wrong CSRF token refused", r.status_code == 403 and code(r) == "csrf_failed")
    r = analyst.post("/api/bc/v1/pricing/value", json=body, origin=False,
                     headers={"x-csrf-token": analyst.csrf(), "origin": "https://evil.example"})
    check("POST from another origin refused even with the token", r.status_code == 403 and code(r) == "bad_origin")
    r = analyst.post("/api/bc/v1/pricing/value", json=body, headers={"x-csrf-token": analyst.csrf()})
    check("analyst prices a bond with a valid CSRF token", r.status_code == 200 and r.json().get("status") in ("OK", "OK_STALE_INPUT"),
          f"{r.status_code} {r.json().get('status') if r.status_code == 200 else code(r)}")
    r = analyst.post("/api/bc/v1/market-data/ingest/rbi", json={"mode": "archive"}, headers={"x-csrf-token": analyst.csrf()})
    check("analyst cannot ingest", r.status_code == 403 and code(r) == "forbidden")
    r = analyst.get("/api/bc/v1/audit")
    check("analyst cannot read the audit log", r.status_code == 403 and code(r) == "forbidden")
    caller = analyst.get("/api/bc/v1/system/status").json()["auth"]["caller"]
    check("system status tells the page the analyst lacks read_audit", caller == {"name": "analyst", "role": "analyst", "can_read_audit": False})

    # --- viewer and admin ---
    viewer = Browser(a.web, ip(1))
    viewer.login("viewer")
    r = viewer.post("/api/bc/v1/pricing/value", json=body, headers={"x-csrf-token": viewer.csrf()})
    check("viewer cannot price", r.status_code == 403 and code(r) == "forbidden", f"{r.status_code} {code(r)}")
    admin = Browser(a.web, ip(1))
    admin.login("admin")
    r = admin.get("/api/bc/v1/audit", params={"action": "auth.login_failed"})
    items = r.json().get("items", []) if r.status_code == 200 else []
    check("admin reads the audit log", r.status_code == 200 and r.json()["total"] > 0)
    leaked = any(p in json.dumps(items) for p in (password("analyst"), "definitely-not-the-password"))
    check("failed sign-ins are audited without the attempted password", bool(items) and not leaked)

    # --- forged and stolen tokens ---
    forged = Browser(a.web)
    forged.jar = {"__Host-bc_session": "forged-token-value", "__Host-bc_csrf": "x"}
    r = forged.get("/api/bc/v1/bonds")
    check("forged session cookie gets 401 from the API and the cookie is cleared",
          r.status_code == 401 and code(r) == "invalid_session" and not forged.session())
    r = api.get("/api/v1/bonds", headers={"X-API-Key": analyst.session()})
    check("session token is not accepted as an API key", r.status_code == 401)
    r = api.get("/api/v1/bonds", headers={"Authorization": f"Bearer {analyst.session()}"})
    check("session token works directly against the API (bearer)", r.status_code == 200)

    # --- sign-out ---
    old_token = analyst.session()
    r = analyst.post("/api/auth/logout", headers={"x-csrf-token": "forged"})
    check("sign-out with a forged CSRF token refused", r.status_code == 403 and analyst.session() == old_token)
    r = analyst.post("/api/auth/logout", headers={"x-csrf-token": analyst.csrf()})
    check("sign-out succeeds and clears both cookies", r.status_code == 200 and not analyst.jar)
    r = api.get("/api/v1/bonds", headers={"Authorization": f"Bearer {old_token}"})
    check("signed-out token is revoked at the API", r.status_code == 401 and code(r) == "invalid_session")
    r = analyst.get("/system")
    check("after sign-out pages redirect to sign-in", r.status_code == 307)

    # --- throttling through the dashboard ---
    t = Browser(a.web, ip(2))
    nobody = f"e2e-nobody-{datetime.now(timezone.utc):%H%M%S}"
    codes = [t.login(nobody, "wrong-password-x1").status_code for _ in range(5)]
    r = t.login(nobody, "wrong-password-x1")
    check("sixth failed attempt for one user is throttled with Retry-After",
          codes == [401] * 5 and r.status_code == 429 and int(r.headers.get("retry-after", "0")) > 0,
          f"{codes} then {r.status_code} retry-after={r.headers.get('retry-after')}")

    spray = Browser(a.web, ip(3))
    codes = [spray.login(f"{nobody}-{i}", "wrong-password-x1").status_code for i in range(20)]
    r = spray.login("analyst")
    check("after 20 failures from one address, sign-in from it is throttled even for a valid user",
          codes == [401] * 20 and r.status_code == 429, f"{codes.count(401)} x 401 then {r.status_code}")
    r = Browser(a.web, ip(4)).login("analyst")
    check("another address is unaffected", r.status_code == 200)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    report = {"run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "web": a.web, "api": a.api,
              "passed": sum(r["ok"] for r in results), "failed": sum(not r["ok"] for r in results), "checks": results}
    OUT.write_text(json.dumps(report, indent=2))
    print(f"\n{report['passed']} passed, {report['failed']} failed -> {OUT.relative_to(ROOT)}")
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
