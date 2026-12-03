import type { Metadata } from "next";
import "./globals.css";
import { Nav } from "@/components/Nav";
import { DataStatus } from "@/components/DataStatus";

export const metadata: Metadata = {
  title: "BondCore — Bond Pricing & Market Analytics",
  description: "High-precision bond pricing engine and Indian G-Sec market analytics",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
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
            </header>
            <main className="content">{children}</main>
          </div>
        </div>
      </body>
    </html>
  );
}
