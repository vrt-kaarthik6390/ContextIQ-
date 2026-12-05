import { cookies } from "next/headers";

export const TOKEN_COOKIE_NAME = "contextiq_token";

export function getBackendBaseUrl(): string {
  const raw =
    process.env.BACKEND_INTERNAL_URL ||
    process.env.NEXT_PUBLIC_API_URL ||
    "http://localhost:8000";
  return raw.replace(/\/+$/, "");
}

export async function getAuthTokenFromCookie(): Promise<string | null> {
  const store = await cookies();
  return store.get(TOKEN_COOKIE_NAME)?.value ?? null;
}
