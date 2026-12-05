"use client";

import { FormEvent, useState } from "react";
import { Notice } from "@/components/ui";

/** Only same-site paths are accepted as the post-sign-in destination (no open redirect). */
function nextPath(): string {
  const n = new URLSearchParams(window.location.search).get("next");
  return n && n.startsWith("/") && !n.startsWith("//") && !n.startsWith("/\\") && !n.startsWith("/login") ? n : "/";
}

export default function LoginPage() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST", headers: { "content-type": "application/json" }, cache: "no-store",
        body: JSON.stringify({ username: username.trim(), password }),
      });
      if (res.ok) {
        window.location.assign(nextPath());
        return;
      }
      const body = await res.json().catch(() => null);
      if (res.status === 429) {
        const s = Number(res.headers.get("retry-after") ?? body?.error?.details?.retry_after_s ?? 0);
        setError(`Too many failed attempts. Try again in ${Math.max(1, Math.ceil(s / 60))} min.`);
      } else if (res.status === 401) {
        setError("Username or password is incorrect.");
      } else {
        setError(body?.error?.message ?? `Sign-in failed (${res.status}).`);
      }
      setPassword("");
    } catch {
      setError("Dashboard server unreachable.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-wrap">
      <form className="card login-card" onSubmit={submit} aria-labelledby="login-title">
        <div className="brand">
          <div className="brand-mark">B</div>
          <div>
            <div className="brand-name">BondCore</div>
            <div className="brand-sub">Pricing &amp; market analytics</div>
          </div>
        </div>
        <h1 id="login-title">Sign in</h1>
        <label className="f">
          Username
          <input name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} required
                 value={username} onChange={(e) => setUsername(e.target.value)} autoFocus />
        </label>
        <label className="f">
          Password
          <input name="password" type="password" autoComplete="current-password" required maxLength={256}
                 value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {error && <Notice kind="error">{error}</Notice>}
        <button className="btn primary" type="submit" disabled={busy || !username || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
        <p className="muted small">
          Accounts are created by an administrator with <code>bondcore set-password</code>. Sessions end after
          30 minutes without activity and after 8 hours in any case.
        </p>
      </form>
    </div>
  );
}
