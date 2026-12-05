/**
 * Server-side proxy to the BondCore API. The browser calls /api/bc/v1/...; this handler forwards to
 * BONDCORE_API_URL/api/v1/... with the signed-in user's session token, taken from the HttpOnly
 * session cookie. There is no shared dashboard key: a request without a session gets 401, and the API
 * decides what the user's role may do. POST requests also need a same-origin Origin and a CSRF header.
 */
import { NextRequest, NextResponse } from "next/server";
import { API_URL, SESSION_COOKIE, apiError, clearSessionCookies, csrfFailure } from "@/lib/session-config";

export const dynamic = "force-dynamic";

const ALLOWED_ROOTS = new Set(["v1", "health"]);
const MAX_BODY = 6 * 1024 * 1024;

type Ctx = { params: Promise<{ path: string[] }> };

async function forward(req: NextRequest, ctx: Ctx) {
  const { path } = await ctx.params;
  if (!path.length || !ALLOWED_ROOTS.has(path[0]) || path.some((p) => p === ".." || p.includes("/"))) {
    return apiError(404, "not_found", "Unknown API path");
  }
  // sign-in and sign-out have their own routes that manage the cookies
  if (path[0] === "v1" && path[1] === "auth" && path[2] !== "me") {
    return apiError(404, "not_found", "Use /api/auth/login and /api/auth/logout");
  }
  const token = req.cookies.get(SESSION_COOKIE)?.value;
  if (!token) return apiError(401, "authentication_required", "Sign in to use the dashboard");
  if (req.method === "POST") {
    const bad = csrfFailure(req.headers, token);
    if (bad) return bad;
  }

  const target = `${API_URL}/api/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;
  const headers = new Headers({ authorization: `Bearer ${token}` });
  const ct = req.headers.get("content-type");
  if (ct) headers.set("content-type", ct);
  const rid = req.headers.get("x-request-id");
  if (rid) headers.set("x-request-id", rid);

  let body: ArrayBuffer | undefined;
  if (req.method === "POST") {
    body = await req.arrayBuffer();
    if (body.byteLength > MAX_BODY) return apiError(413, "payload_too_large", "Request body too large");
  }
  try {
    const res = await fetch(target, { method: req.method, headers, body, cache: "no-store", signal: AbortSignal.timeout(180_000) });
    const out = new Headers();
    for (const h of ["content-type", "x-request-id", "retry-after"]) {
      const v = res.headers.get(h);
      if (v) out.set(h, v);
    }
    out.set("cache-control", "no-store");
    const response = new NextResponse(res.body, { status: res.status, headers: out });
    if (res.status === 401) clearSessionCookies(response); // expired or revoked: the page sends the user to sign in
    return response;
  } catch (e) {
    const name = e instanceof Error ? e.name : "Error";
    return apiError(502, "api_unreachable", `BondCore API unreachable (${name}). Is the backend running?`);
  }
}

export const GET = forward;
export const POST = forward;
