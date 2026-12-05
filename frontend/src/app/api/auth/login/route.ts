/**
 * Sign in: the browser posts a username and password here; this server forwards them to the
 * BondCore API, and on success stores the session token in an HttpOnly cookie. The token never
 * reaches browser JavaScript. Failed-attempt limits are enforced by the API.
 */
import { NextRequest, NextResponse } from "next/server";
import {
  API_URL, CSRF_COOKIE, SESSION_COOKIE, SESSION_MAX_AGE_S, apiError, csrfCookieOptions, csrfFor, sameOrigin,
  sessionCookieOptions,
} from "@/lib/session-config";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) return apiError(403, "bad_origin", "Sign-in must come from the dashboard itself");
  let body: { username?: unknown; password?: unknown };
  try {
    body = await req.json();
  } catch {
    return apiError(400, "bad_request", "Expected a JSON body");
  }
  const { username, password } = body;
  if (typeof username !== "string" || typeof password !== "string" || !username || !password) {
    return apiError(400, "bad_request", "Username and password are required");
  }
  const headers = new Headers({ "content-type": "application/json" });
  const fwd = req.headers.get("x-forwarded-for");
  if (fwd) headers.set("x-forwarded-for", fwd);
  const ua = req.headers.get("user-agent");
  if (ua) headers.set("user-agent", ua.slice(0, 200));
  let res: Response;
  try {
    res = await fetch(`${API_URL}/api/v1/auth/login`, {
      method: "POST", headers, body: JSON.stringify({ username, password }), cache: "no-store",
      signal: AbortSignal.timeout(30_000),
    });
  } catch {
    return apiError(502, "api_unreachable", "BondCore API unreachable. Is the backend running?");
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const out = new Headers({ "cache-control": "no-store" });
    const retry = res.headers.get("retry-after");
    if (retry) out.set("retry-after", retry);
    return Response.json(data ?? { error: { code: "error", message: `Sign-in failed (${res.status})` } },
                         { status: res.status, headers: out });
  }
  const expires = Date.parse(data.expires_at);
  const maxAge = Math.max(60, Math.min(SESSION_MAX_AGE_S, Math.floor((expires - Date.now()) / 1000)));
  const response = NextResponse.json({ user: data.user, expires_at: data.expires_at, idle_timeout_s: data.idle_timeout_s },
                                     { headers: { "cache-control": "no-store" } });
  response.cookies.set(SESSION_COOKIE, data.token, sessionCookieOptions(maxAge));
  response.cookies.set(CSRF_COOKIE, csrfFor(data.token), csrfCookieOptions(maxAge));
  return response;
}
