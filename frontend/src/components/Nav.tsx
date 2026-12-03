"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const ITEMS = [
  { href: "/", key: "A", label: "Overview" },
  { href: "/bonds", key: "B", label: "Bond Explorer" },
  { href: "/pricing", key: "C", label: "Pricing Workbench" },
  { href: "/curves", key: "D", label: "Yield Curve Analytics" },
  { href: "/market-data", key: "E", label: "Market Data Centre" },
  { href: "/risk", key: "F", label: "Risk Analytics" },
  { href: "/scenarios", key: "G", label: "Scenario Lab" },
  { href: "/system", key: "H", label: "System & Audit" },
];

export function Nav() {
  const path = usePathname();
  return (
    <nav className="nav" aria-label="Main">
      {ITEMS.map((it) => {
        const active = it.href === "/" ? path === "/" : path.startsWith(it.href);
        return (
          <Link key={it.href} href={it.href} className={active ? "active" : ""} aria-current={active ? "page" : undefined}>
            <span className="key">{it.key}</span>
            {it.label}
          </Link>
        );
      })}
    </nav>
  );
}
