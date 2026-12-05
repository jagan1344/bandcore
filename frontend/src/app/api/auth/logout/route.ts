/** Sign out: revoke the session at the API and clear the cookies, even if the API is unreachable. */
import { NextRequest, NextResponse } from "next/server";
import { API_URL, SESSION_COOKIE, clearSessionCookies, csrfFailure } from "@/lib/session-config";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  const token = req.cookies.get(SESSION_COOKIE)?.value;
  if (token) {
    const bad = csrfFailure(req.headers, token);
    if (bad) return bad;
    try {
      await fetch(`${API_URL}/api/v1/auth/logout`, {
        method: "POST", headers: { authorization: `Bearer ${token}` }, cache: "no-store",
        signal: AbortSignal.timeout(10_000),
      });
    } catch {
      // the cookie is cleared below; the server-side session then ends at its idle timeout
    }
  }
  const res = NextResponse.json({ status: "signed_out" }, { headers: { "cache-control": "no-store" } });
  clearSessionCookies(res);
  return res;
}
