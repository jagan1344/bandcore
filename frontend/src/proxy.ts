/**
 * Route guard. Requests without a session cookie are sent to /login (pages) or get 401 (API proxy).
 * This is only the first check: the cookie's token is validated by the BondCore API on every data
 * request, so a forged or expired cookie gets no data. Static assets and the sign-in routes are open.
 */
import { NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE } from "@/lib/session-config";

export function proxy(req: NextRequest) {
  const { pathname, search } = req.nextUrl;
  if (req.cookies.get(SESSION_COOKIE)?.value) return NextResponse.next();
  if (pathname.startsWith("/api/")) {
    return NextResponse.json(
      { error: { code: "authentication_required", message: "Sign in to use the dashboard", details: {}, request_id: null } },
      { status: 401, headers: { "cache-control": "no-store" } },
    );
  }
  const url = req.nextUrl.clone();
  url.pathname = "/login";
  url.search = "";
  if (pathname !== "/") url.searchParams.set("next", pathname + search);
  return NextResponse.redirect(url);
}

export const config = {
  // everything except the sign-in page and routes, Next.js internals and static files
  matcher: ["/((?!login|api/auth/|_next/static|_next/image|favicon\\.ico|.*\\.(?:png|svg|ico|jpg|webp)$).*)"],
};
