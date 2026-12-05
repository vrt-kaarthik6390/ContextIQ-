import { NextRequest, NextResponse } from "next/server";
import { getBackendBaseUrl, TOKEN_COOKIE_NAME } from "@/lib/bff/server";

export async function POST(request: NextRequest) {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ detail: "Invalid JSON body" }, { status: 400 });
  }

  const upstream = await fetch(`${getBackendBaseUrl()}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    cache: "no-store",
  });

  const data = (await upstream.json().catch(() => ({}))) as {
    access_token?: string;
    expires_in?: number;
    username?: string;
    role?: string;
    detail?: string;
  };

  if (!upstream.ok || !data.access_token) {
    return NextResponse.json(
      { detail: data.detail || "Authentication failed" },
      { status: upstream.status }
    );
  }

  const res = NextResponse.json({
    username: data.username,
    role: data.role,
    expires_in: data.expires_in ?? 1800,
  });
  res.cookies.set(TOKEN_COOKIE_NAME, data.access_token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: data.expires_in ?? 1800,
  });
  return res;
}
