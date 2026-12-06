"""End-to-end check of the identifier review page (phase 5) in a headless Edge/Chrome.

    python audit/e2e_identifier_review.py --web http://localhost:3001 --password-dir DIR [--admin NAME --analyst NAME]
                                          [--shots DIR]

Run it only against a dashboard whose API uses the TEST database seeded with synthetic IN999 claims: it verifies,
rejects and defers claims. Passwords are read from DIR/NAME.txt and never printed. Signs in through the dashboard's
/api/auth/login, hands the HttpOnly session cookie to the browser over the DevTools protocol, then works the page
the way a reviewer would (clicks, typing, confirmation). Writes audit/out/e2e_identifier_review.json and exits
non-zero if any check fails.
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
import e2e_auth_check  # noqa: E402
from capture_screenshots import CDP, find_browser, free_port  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "audit" / "out" / "e2e_identifier_review.json"
results: list[dict] = []

HELPERS = r"""
window.__e2e = {
  rows: (sel) => [...document.querySelectorAll(sel)],
  text: () => document.body.innerText,
  setValue: (el, v) => {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  },
  button: (label) => [...document.querySelectorAll('button:not([role=tab])')].find(b => b.textContent.trim().startsWith(label)),
  tab: (label) => [...document.querySelectorAll('[role=tab], .tabs button, button')].find(b => b.textContent.trim().startsWith(label)),
  waitFor: (fn, ms = 15000) => new Promise((ok, bad) => {
    const t0 = Date.now();
    const tick = () => { let v; try { v = fn(); } catch (e) {} if (v) return ok(typeof v === 'object' ? true : v); if (Date.now() - t0 > ms) return bad('timeout'); setTimeout(tick, 100); };
    tick();
  }),
};
"""


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  (' + detail + ')') if detail else ''}")


class Page:
    def __init__(self, cdp: CDP, web: str, shots: Path | None):
        self.cdp, self.web, self.shots = cdp, web, shots

    def js(self, expr: str):
        r = self.cdp.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"js failed: {expr[:80]}: {r['exceptionDetails'].get('text')} "
                               f"{r['exceptionDetails'].get('exception', {}).get('description', '')[:200]}")
        return r["result"].get("value")

    def open(self, path: str, signed_in_as: e2e_auth_check.Browser | None):
        self.cdp.call("Network.clearBrowserCookies")
        if signed_in_as:
            for k, v in signed_in_as.jar.items():
                self.cdp.call("Network.setCookie", name=k, value=v, url=self.web + "/", path="/", secure=True,
                              httpOnly=k.endswith("bc_session"), sameSite="Strict")
        self.cdp.events.clear()
        self.cdp.call("Page.navigate", url=self.web + path)
        self.cdp.wait_idle()
        self.js(HELPERS)

    def wait(self, cond: str, ms: int = 15000):
        return self.js(f"__e2e.waitFor(() => {cond}, {ms})")

    def shot(self, name: str):
        if self.shots:
            self.shots.mkdir(parents=True, exist_ok=True)
            data = self.cdp.call("Page.captureScreenshot", format="png", captureBeyondViewport=True)["data"]
            (self.shots / f"{name}.png").write_bytes(base64.b64decode(data))

    def console_errors(self) -> list[str]:
        out = [e["params"]["entry"]["text"] for e in self.cdp.events
               if e.get("method") == "Log.entryAdded" and e["params"]["entry"]["level"] == "error"]
        out += [str(e["params"]["args"][0].get("value", "")) for e in self.cdp.events
                if e.get("method") == "Runtime.consoleAPICalled" and e["params"]["type"] == "error"]
        return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default="http://localhost:3001")
    ap.add_argument("--password-dir", required=True)
    ap.add_argument("--admin", default="e2e-admin")
    ap.add_argument("--analyst", default="e2e-analyst")
    ap.add_argument("--shots", default=None, help="directory for screenshots (none if omitted)")
    a = ap.parse_args()
    pw_dir = Path(a.password_dir)
    e2e_auth_check.password = lambda user: (pw_dir / f"{user}.txt").read_text().strip()

    admin, analyst = e2e_auth_check.Browser(a.web), e2e_auth_check.Browser(a.web)
    for who, b in ((a.admin, admin), (a.analyst, analyst)):
        r = b.login(who)
        if r.status_code != 200:
            raise SystemExit(f"sign-in failed for {who}: {r.status_code}")

    port = free_port()
    profile = tempfile.mkdtemp(prefix="bc-e2e-")
    proc = subprocess.Popen([find_browser(), "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--hide-scrollbars",
                             "--window-size=1440,1300", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                page = next(t for t in httpx.get(f"http://127.0.0.1:{port}/json", timeout=2).json() if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        else:
            raise SystemExit("browser did not start")
        cdp = CDP(page["webSocketDebuggerUrl"])
        for d in ("Page", "Network", "Runtime", "Log"):
            cdp.call(f"{d}.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", width=1440, height=1300, deviceScaleFactor=1, mobile=False)
        p = Page(cdp, a.web, Path(a.shots) if a.shots else None)
        run(p, admin, analyst, a.admin)
        cdp.call("Network.clearBrowserCookies")
        cdp.ws.close()
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)
        for b in (admin, analyst):
            try:
                b.post("/api/auth/logout")
            except Exception:  # noqa: BLE001
                pass
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "web": a.web,
                               "checks": results}, indent=2))
    failed = [r for r in results if not r["ok"]]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


def run(p: Page, admin, analyst, admin_name: str) -> None:
    # ---- analyst: can read, cannot act, and the server refuses a forged request
    p.open("/identifiers", analyst)
    p.wait("document.querySelectorAll('tr[data-claim]').length > 0")
    check("analyst sees the page heading", p.js("document.querySelector('h1').textContent") == "Identifier review")
    check("analyst sees the candidate claims", p.js("__e2e.rows('tr[data-claim]').length") > 0)
    check("analyst gets no checkboxes or reject buttons",
          p.js("__e2e.rows('table input[type=checkbox]').length === 0 && !__e2e.button('Reject')"))
    check("analyst is told why", "verify_identifier permission" in p.js("__e2e.text()"))
    status = p.js("""(async () => {
        const csrf = (document.cookie.split('; ').find(c => c.includes('bc_csrf=')) || '').split('=')[1];
        const r = await fetch('/api/bc/v1/identifiers/claims/verify', {method: 'POST',
            headers: {'content-type': 'application/json', 'x-csrf-token': decodeURIComponent(csrf || '')},
            body: JSON.stringify({claim_ids: [1], note: 'forged from the analyst session'})});
        return r.status; })()""")
    check("a verify request from the analyst session is refused by the API", status == 403, f"HTTP {status}")
    p.shot("1-analyst-view")

    # ---- admin: select every HIGH candidate (one per bond), note, review, confirm
    p.open("/identifiers", admin)
    p.wait("__e2e.rows('table input[type=checkbox]').length > 0")
    n_rows = p.js("__e2e.rows('tr[data-claim]').length")
    p.js("document.querySelector('input[aria-label=\"Select all selectable claims\"]').click()")
    picked = p.js("__e2e.rows('tr[data-claim] input[type=checkbox]:checked').length")
    bonds = p.js("new Set(__e2e.rows('tr[data-claim] input[type=checkbox]:checked').map(i => i.closest('tr').querySelector('a').textContent)).size")
    check("select all picks one claim per bond", picked == bonds == 20, f"{picked} selected of {n_rows} rows, {bonds} bonds")
    check("review is disabled until a note is written", p.js("__e2e.button('Review ').disabled") is True)
    p.js("__e2e.setValue(document.querySelector('textarea[aria-label=\"Review note\"]'), 'e2e: compared each synthetic row with the bond terms')")
    p.wait("!__e2e.button('Review ').disabled")
    p.js("__e2e.button('Review ').click()")
    p.wait("!!__e2e.button('Confirm verification')")
    listed = p.js("document.querySelectorAll('.notice.warning li').length")
    check("confirmation lists every bond and ISIN", listed == 20, f"{listed} listed")
    p.shot("2-admin-confirm")
    p.js("__e2e.button('Confirm verification').click()")
    msg = p.wait("(__e2e.text().match(/Verified \\d+ ISINs?[^\\n]*/) || [null])[0] || (document.querySelector('.notice.error') || {}).innerText")
    check("verification succeeds", isinstance(msg, str) and msg.startswith("Verified 20 ISINs"), str(msg))
    check("issue dates filled for the bonds that had none", "issue date filled from the source for 8" in str(msg), str(msg))
    p.wait("__e2e.tab('Verified (20)')")
    p.shot("3-admin-verified")
    left = p.js("__e2e.rows('tr[data-claim] input[type=checkbox]:not(:disabled)').length")
    check("no candidate is selectable after verification", left == 0, f"{left} selectable")
    check("remaining duplicates say they are already verified",
          "already verified from another source" in p.js("__e2e.text()"))

    p.js("__e2e.tab('Verified').click()")
    p.wait("__e2e.rows('tr[data-claim]').length === 20")
    check("verified tab shows the reviewer", p.js("__e2e.text()").count(admin_name) >= 20)

    # ---- reject the conflicting claim from the conflicts tab
    p.js("__e2e.tab('Conflicts').click()")
    p.wait("__e2e.rows('tr[data-claim]').length === 1")
    p.js("__e2e.button('Reject').click()")
    p.wait("!!document.querySelector('textarea[aria-label^=\"Reason for rejecting\"]')")
    check("reject needs a reason", p.js("__e2e.button('Confirm reject').disabled") is True)
    p.js("__e2e.setValue(document.querySelector('textarea[aria-label^=\"Reason for rejecting\"]'), 'e2e: second ISIN for a bond that has one')")
    p.wait("!__e2e.button('Confirm reject').disabled")
    p.js("__e2e.button('Confirm reject').click()")
    msg = p.wait("(__e2e.text().match(/Claim \\d+ rejected\\./) || [null])[0]")
    check("conflicting claim rejected", bool(msg), str(msg))
    p.wait("__e2e.tab('Conflicts (0)')")

    # ---- defer the review that has no claim (coupon mismatch)
    p.js("__e2e.tab('Open reviews').click()")
    p.wait("__e2e.rows('table[aria-label=\"Open reviews\"] tbody tr').length === 1")
    check("one open review left after the reject", True)
    p.js("__e2e.button('Defer').click()")
    p.js("__e2e.setValue(document.querySelector('textarea[aria-label^=\"Reason for deferring\"]'), 'e2e: coupon mismatch to look at later')")
    p.wait("!__e2e.button('Confirm defer').disabled")
    p.js("__e2e.button('Confirm defer').click()")
    msg = p.wait("(__e2e.text().match(/Review \\d+ deferred\\./) || [null])[0]")
    check("review deferred", bool(msg), str(msg))
    p.wait("__e2e.tab('Open reviews (0)')")
    p.shot("4-admin-reviews-done")
    errs = p.console_errors()
    check("no console errors on the review page", errs == [], "; ".join(errs)[:300])

    # ---- the bond page shows the verified ISIN with its source
    bond = admin.get("/api/bc/v1/bonds", params={"q": "5.91% GS 2028", "size": 5}).json()["items"]
    bond = next(b for b in bond if b["security_code"] == "5.91% GS 2028")
    p.open(f"/bonds/{bond['id']}", admin)
    p.wait("__e2e.text().includes('verified by')")
    t = p.js("__e2e.text()")
    check("bond page shows the ISIN as verified", bond["isin"] and bond["isin"] in t and "VERIFIED" in t, bond["isin"] or "")
    check("bond page names the source and reviewer", "RBI list as on 01 Dec 2026" in t and f"verified by {admin_name}" in t,
          "the newest of the two sources")
    check("bond page shows the issue date taken from the source", "30 Jun 2025" in t)
    p.shot("5-bond-page")
    errs = p.console_errors()
    check("no console errors on the bond page", errs == [], "; ".join(errs)[:300])


if __name__ == "__main__":
    sys.exit(main())
