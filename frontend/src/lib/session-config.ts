/**
 * Session cookie settings shared by the route guard (src/proxy.ts) and the server route handlers.
 * No secrets here: the session token itself is issued by the BondCore API.
 *
 * Cookies are Secure by default. Browsers treat http://localhost as a secure context, so this works
 * locally; set BONDCORE_COOKIE_SECURE=false only to test over plain HTTP on another host name.
 * With Secure on, the names carry the __Host- prefix, which browsers accept only from a secure
 * origin, with Path=/ and no Domain, so a sibling subdomain cannot plant or overwrite them.
 */
import { createHash, timingSafeEqual } from "node:crypto";

export const COOKIE_SECURE = process.env.BONDCORE_COOKIE_SECURE !== "false";
const prefix = COOKIE_SECURE ? "__Host-" : "";
export const SESSION_COOKIE = `${prefix}bc_session`;
export const CSRF_COOKIE = `${prefix}bc_csrf`;
export const CSRF_HEADER = "x-csrf-token";
/** Absolute lifetime enforced by the API (BONDCORE_SESSION_TTL_S, 8 h); the cookie never outlives it. */
export const SESSION_MAX_AGE_S = 8 * 3600;

export const API_URL = process.env.BONDCORE_API_URL ?? "http://127.0.0.1:8000";

/**
 * CSRF token bound to the session: SHA-256 of the session token with a fixed label. A page on another
 * site cannot compute it (the session cookie is HttpOnly) and cannot read the CSRF cookie (same-origin
 * policy), so it cannot forge the header.
 */
export function csrfFor(sessionToken: string): string {
  return createHash("sha256").update(`bondcore-csrf:${sessionToken}`).digest("base64url");
}

export function safeEqual(a: string, b: string): boolean {
  const x = Buffer.from(a);
  const y = Buffer.from(b);
  return x.length === y.length && timingSafeEqual(x, y);
}

export function sessionCookieOptions(maxAge: number) {
  return { httpOnly: true, secure: COOKIE_SECURE, sameSite: "strict" as const, path: "/", maxAge };
}

export function csrfCookieOptions(maxAge: number) {
  // readable by the dashboard's own scripts, which copy it into the X-CSRF-Token header
  return { httpOnly: false, secure: COOKIE_SECURE, sameSite: "strict" as const, path: "/", maxAge };
}

/**
 * State-changing requests must come from a page of this dashboard. Browsers always send Origin on
 * POST; Sec-Fetch-Site is checked too when present. The host is compared with the Host header the
 * browser used, so this works on localhost and behind a reverse proxy that keeps Host.
 */
export function sameOrigin(headers: Headers): boolean {
  const site = headers.get("sec-fetch-site");
  if (site && site !== "same-origin") return false;
  const origin = headers.get("origin");
  const host = headers.get("x-forwarded-host") ?? headers.get("host");
  if (!origin || !host) return false;
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}

export function apiError(status: number, code: string, message: string, extra?: HeadersInit) {
  const headers = new Headers(extra);
  headers.set("cache-control", "no-store");
  return Response.json({ error: { code, message, details: {}, request_id: null } }, { status, headers });
}

/** For state-changing requests: same origin and a CSRF header that matches the session. */
export function csrfFailure(headers: Headers, sessionToken: string): Response | null {
  if (!sameOrigin(headers)) return apiError(403, "bad_origin", "Request did not come from the dashboard");
  const sent = headers.get(CSRF_HEADER);
  if (!sent || !safeEqual(sent, csrfFor(sessionToken))) {
    return apiError(403, "csrf_failed", "Missing or invalid CSRF token; reload the page");
  }
  return null;
}

export function clearSessionCookies(res: { cookies: { set: (n: string, v: string, o: object) => unknown } }) {
  res.cookies.set(SESSION_COOKIE, "", sessionCookieOptions(0));
  res.cookies.set(CSRF_COOKIE, "", csrfCookieOptions(0));
}
