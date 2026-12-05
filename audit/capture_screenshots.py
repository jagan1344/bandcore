"""Capture the dashboard screenshots in docs/screenshots/ from a running, signed-in dashboard.

    python audit/capture_screenshots.py [--web http://localhost:3000] [--user admin] [--width 1440 --height 1300]
    python audit/capture_screenshots.py --mobile          # 390 x 844 set in docs/screenshots/mobile/

Signs in through the dashboard's own /api/auth/login (password from .secrets/dashboard-USER.txt, never
printed), passes the resulting HttpOnly session cookie to a headless Edge/Chrome over the DevTools
protocol, then loads each page and saves a PNG. Also records, per page, the document width against
the viewport width (horizontal overflow check) and any console errors.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import websocket

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))
from e2e_auth_check import Browser  # noqa: E402

BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe", "msedge", "google-chrome", "chromium"]


def find_browser() -> str:
    for b in BROWSERS:
        if Path(b).exists() or shutil.which(b):
            return b
    raise SystemExit("no Edge or Chrome found")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CDP:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=60, suppress_origin=True)
        self.n = 0
        self.events: list[dict] = []

    def call(self, method: str, **params):
        self.n += 1
        my = self.n
        self.ws.send(json.dumps({"id": my, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == my:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            self.events.append(msg)

    def wait_idle(self, quiet_s: float = 1.5, timeout_s: float = 90) -> None:
        """Wait until the page has loaded and no network request has finished for `quiet_s`."""
        deadline = time.time() + timeout_s
        last = time.time()
        inflight: set[str] = set()
        loaded = False
        self.ws.settimeout(0.25)
        while time.time() < deadline:
            try:
                msg = json.loads(self.ws.recv())
            except websocket.WebSocketTimeoutException:
                if loaded and not inflight and time.time() - last >= quiet_s:
                    break
                continue
            self.events.append(msg)
            m = msg.get("method")
            if m == "Page.loadEventFired":
                loaded, last = True, time.time()
            elif m == "Network.requestWillBeSent":
                inflight.add(msg["params"]["requestId"])
                last = time.time()
            elif m in ("Network.loadingFinished", "Network.loadingFailed"):
                inflight.discard(msg["params"]["requestId"])
                last = time.time()
        self.ws.settimeout(60)


PAGES = [
    ("login", "/login", False),
    ("a-overview", "/", True),
    ("b-bond-explorer", "/bonds", True),
    ("b-bond-detail", None, True),  # first fixed-coupon bond, resolved at run time
    ("c-pricing", "/pricing", True),
    ("d-yield-curves", "/curves", True),
    ("e-market-data", "/market-data", True),
    ("f-risk", "/risk", True),
    ("g-scenario-lab", "/scenarios", True),
    ("h-system", "/system", True),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default="http://localhost:3000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--width", type=int, default=1440)
    ap.add_argument("--height", type=int, default=1300)
    ap.add_argument("--mobile", action="store_true", help="390 x 844, touch, saved under docs/screenshots/mobile/")
    a = ap.parse_args()
    if a.mobile:
        a.width, a.height = 390, 844
    out_dir = ROOT / "docs" / "screenshots" / ("mobile" if a.mobile else "")
    out_dir.mkdir(parents=True, exist_ok=True)

    b = Browser(a.web)
    r = b.login(a.user)
    if r.status_code != 200:
        raise SystemExit(f"sign-in failed: {r.status_code}")
    bond = b.get("/api/bc/v1/bonds", params={"bond_type": "FIXED", "size": 1, "sort": "maturity"}).json()["items"][0]

    port = free_port()
    profile = tempfile.mkdtemp(prefix="bc-shot-")
    proc = subprocess.Popen([find_browser(), "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--hide-scrollbars",
                             f"--window-size={a.width},{a.height}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    report = {"web": a.web, "user_role": r.json()["user"]["role"], "viewport": [a.width, a.height], "pages": []}
    try:
        for _ in range(60):
            try:
                targets = httpx.get(f"http://127.0.0.1:{port}/json", timeout=2).json()
                page = next(t for t in targets if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        else:
            raise SystemExit("browser did not start")
        cdp = CDP(page["webSocketDebuggerUrl"])
        cdp.call("Page.enable")
        cdp.call("Network.enable")
        cdp.call("Runtime.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", width=a.width, height=a.height, deviceScaleFactor=1, mobile=a.mobile)
        if a.mobile:
            cdp.call("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)
        for name, path, signed_in in PAGES:
            cdp.call("Network.clearBrowserCookies")
            if signed_in:
                for k, v in b.jar.items():
                    cdp.call("Network.setCookie", name=k, value=v, url=a.web + "/", path="/", secure=True,
                             httpOnly=k.endswith("bc_session"), sameSite="Strict")
            path = path or f"/bonds/{bond['id']}"
            cdp.events.clear()
            cdp.call("Page.navigate", url=a.web + path)
            cdp.wait_idle()
            time.sleep(0.8)  # chart transitions
            m = cdp.call("Runtime.evaluate", returnByValue=True, expression=(
                "({url: location.pathname, docWidth: document.documentElement.scrollWidth, viewport: innerWidth,"
                " h1: (document.querySelector('h1')||{}).textContent || null})"))["result"]["value"]
            errors = [e["params"]["entry"]["text"] for e in cdp.events
                      if e.get("method") == "Log.entryAdded" and e["params"]["entry"]["level"] == "error"]
            errors += [e["params"]["args"][0].get("value", "") for e in cdp.events
                       if e.get("method") == "Runtime.consoleAPICalled" and e["params"]["type"] == "error"]
            shot = cdp.call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
            (out_dir / f"{name}.png").write_bytes(base64.b64decode(shot["data"]))
            entry = {"page": name, "path": path, "landed_on": m["url"], "heading": m["h1"], "doc_width": m["docWidth"],
                     "viewport": m["viewport"], "overflow_px": max(0, m["docWidth"] - m["viewport"]), "console_errors": errors}
            report["pages"].append(entry)
            print(json.dumps(entry))
        cdp.call("Network.clearBrowserCookies")
        cdp.ws.close()
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)
    # sign the capture session out so its token does not linger
    b.post("/api/auth/logout", headers={"x-csrf-token": b.csrf()})
    rep = ROOT / "audit" / "out" / f"screenshots_{'mobile' if a.mobile else 'desktop'}.json"
    rep.write_text(json.dumps(report, indent=2))
    bad = [p for p in report["pages"] if p["overflow_px"] or p["console_errors"]]
    print(f"{len(report['pages'])} pages captured to {out_dir.relative_to(ROOT)}; issues on {len(bad)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
