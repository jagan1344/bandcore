"use client";

import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { DataStatus } from "./DataStatus";
import { Nav } from "./Nav";
import { UserMenu } from "./UserMenu";

/** Dashboard frame. The sign-in page renders on its own, without navigation or data requests. */
export function AppShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  if (path === "/login") return <>{children}</>;
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">B</div>
          <div>
            <div className="brand-name">BondCore</div>
            <div className="brand-sub">Pricing &amp; market analytics</div>
          </div>
        </div>
        <Nav />
        <div className="sidebar-foot">
          Market data: RBI primary-auction results (public, historical). No live feed configured.
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <DataStatus />
          <UserMenu />
        </header>
        <main className="content">{children}</main>
      </div>
    </div>
  );
}
