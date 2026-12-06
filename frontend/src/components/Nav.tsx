"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";

const ITEMS = [
  { href: "/", key: "A", label: "Overview" },
  { href: "/bonds", key: "B", label: "Bond Explorer" },
  { href: "/pricing", key: "C", label: "Pricing Workbench" },
  { href: "/curves", key: "D", label: "Yield Curve Analytics" },
  { href: "/market-data", key: "E", label: "Market Data Centre" },
  { href: "/risk", key: "F", label: "Risk Analytics" },
  { href: "/scenarios", key: "G", label: "Scenario Lab" },
  { href: "/system", key: "H", label: "System & Audit" },
  { href: "/identifiers", key: "I", label: "Identifier Review" },
];

export function Nav() {
  const path = usePathname();
  const ref = useRef<HTMLElement>(null);
  // on narrow screens the nav is one horizontal row: keep the current page's link in view
  useEffect(() => {
    ref.current?.querySelector<HTMLElement>('a[aria-current="page"]')?.scrollIntoView({ block: "nearest", inline: "center" });
  }, [path]);
  return (
    <nav className="nav" aria-label="Main" ref={ref}>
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
