import { ApiError } from "@/lib/api/client";
import type { CurrentUser } from "./types";

export async function loginWithCredentials(
  username: string,
  password: string
): Promise<{ username: string; role: string; expires_in: number }> {
  const res = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
    cache: "no-store",
  });
  const body = (await res.json().catch(() => ({}))) as {
    username?: string;
    role?: string;
    expires_in?: number;
    detail?: string;
  };
  if (!res.ok) {
    throw new ApiError(res.status, body.detail || "Invalid credentials");
  }
  return {
    username: body.username || username,
    role: body.role || "viewer",
    expires_in: body.expires_in ?? 1800,
  };
}

export async function logoutSession(): Promise<void> {
  await fetch("/api/auth/logout", { method: "POST", cache: "no-store" });
}

export async function fetchCurrentUser(): Promise<CurrentUser | null> {
  const res = await fetch("/api/auth/me", { cache: "no-store" });
  if (res.status === 401) {
    return null;
  }
  if (!res.ok) {
    const body = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new ApiError(res.status, body.detail || "Unable to verify session");
  }
  const body = (await res.json()) as CurrentUser | { authenticated?: boolean };
  if ("authenticated" in body && body.authenticated === false) {
    return null;
  }
  return body as CurrentUser;
}
