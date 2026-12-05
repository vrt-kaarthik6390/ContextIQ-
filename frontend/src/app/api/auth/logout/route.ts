import { NextResponse } from "next/server";
import { TOKEN_COOKIE_NAME } from "@/lib/bff/server";

export async function POST() {
  const res = NextResponse.json({ ok: true });
  res.cookies.delete(TOKEN_COOKIE_NAME);
  return res;
}
