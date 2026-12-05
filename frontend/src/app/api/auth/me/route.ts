import { NextResponse } from "next/server";
import {
  getAuthTokenFromCookie,
  getBackendBaseUrl,
  TOKEN_COOKIE_NAME,
} from "@/lib/bff/server";

export async function GET() {
  const token = await getAuthTokenFromCookie();
  if (!token) {
    return NextResponse.json({ authenticated: false, user: null }, { status: 200 });
  }

  const upstream = await fetch(`${getBackendBaseUrl()}/api/v1/auth/me`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });

  if (!upstream.ok) {
    const err = await upstream.json().catch(() => ({ detail: "Session expired" }));
    const res = NextResponse.json(err, { status: upstream.status });
    if (upstream.status === 401) {
      res.cookies.delete(TOKEN_COOKIE_NAME);
    }
    return res;
  }

  const user = await upstream.json();
  return NextResponse.json(user);
}
