/**
 * Server-side proxy to the BondCore API. The browser calls /api/bc/v1/...; this handler
 * forwards to BONDCORE_API_URL/api/v1/... and attaches the dashboard API key from the
 * server environment, so the key is never shipped to the client.
 */
import { NextRequest } from "next/server";

export const dynamic = "force-dynamic";

const API = process.env.BONDCORE_API_URL ?? "http://127.0.0.1:8000";
const KEY = process.env.BONDCORE_UI_API_KEY;
const ALLOWED_ROOTS = new Set(["v1", "health"]);
const MAX_BODY = 6 * 1024 * 1024;

type Ctx = { params: Promise<{ path: string[] }> };

function errorResponse(status: number, code: string, message: string) {
  return Response.json({ error: { code, message, details: {}, request_id: null } }, { status });
}

async function forward(req: NextRequest, ctx: Ctx) {
  const { path } = await ctx.params;
  if (!path.length || !ALLOWED_ROOTS.has(path[0]) || path.some((p) => p === ".." || p.includes("/"))) {
    return errorResponse(404, "not_found", "Unknown API path");
  }
  const target = `${API}/api/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;
  const headers = new Headers();
  const ct = req.headers.get("content-type");
  if (ct) headers.set("content-type", ct);
  const rid = req.headers.get("x-request-id");
  if (rid) headers.set("x-request-id", rid);
  if (KEY) headers.set("x-api-key", KEY);

  let body: ArrayBuffer | undefined;
  if (req.method === "POST") {
    body = await req.arrayBuffer();
    if (body.byteLength > MAX_BODY) return errorResponse(413, "payload_too_large", "Request body too large");
  }
  try {
    const res = await fetch(target, { method: req.method, headers, body, cache: "no-store", signal: AbortSignal.timeout(180_000) });
    const out = new Headers();
    for (const h of ["content-type", "x-request-id", "retry-after"]) {
      const v = res.headers.get(h);
      if (v) out.set(h, v);
    }
    out.set("cache-control", "no-store");
    return new Response(res.body, { status: res.status, headers: out });
  } catch (e) {
    const name = e instanceof Error ? e.name : "Error";
    return errorResponse(502, "api_unreachable", `BondCore API unreachable (${name}). Is the backend running?`);
  }
}

export const GET = forward;
export const POST = forward;
