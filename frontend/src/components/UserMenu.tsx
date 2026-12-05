"use client";

import { useState } from "react";
import { csrfToken, useApi } from "@/lib/api";

type Me = { name: string; role: string; auth: string };

/** Signed-in user, role and sign-out. */
export function UserMenu() {
  const { data } = useApi<Me>("v1/auth/me");
  const [busy, setBusy] = useState(false);

  async function signOut() {
    setBusy(true);
    try {
      await fetch("/api/auth/logout", { method: "POST", headers: { "x-csrf-token": csrfToken() ?? "" }, cache: "no-store" });
    } finally {
      window.location.assign("/login");
    }
  }

  return (
    <div className="user-menu small">
      {data && (
        <span className="user-id" title={`Signed in as ${data.name} (${data.role})`}>
          <span className="user-name">{data.name}</span>
          <span className="role-tag">{data.role}</span>
        </span>
      )}
      <button type="button" className="btn ghost" onClick={signOut} disabled={busy}>
        {busy ? "Signing out…" : "Sign out"}
      </button>
    </div>
  );
}
