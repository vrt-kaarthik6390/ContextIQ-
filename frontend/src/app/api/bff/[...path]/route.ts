import { NextRequest, NextResponse } from "next/server";
import {
  getAuthTokenFromCookie,
  getBackendBaseUrl,
  TOKEN_COOKIE_NAME,
} from "@/lib/bff/server";

async function proxyRequest(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const { path } = await context.params;
  const targetPath = path.join("/");
  const search = request.nextUrl.search || "";
  const upstreamUrl = `${getBackendBaseUrl()}/${targetPath}${search}`;

  const token = await getAuthTokenFromCookie();
  const headers = new Headers();

  const contentType = request.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  const accept = request.headers.get("accept");
  if (accept) headers.set("accept", accept);
  const reqId = request.headers.get("x-request-id");
  if (reqId) headers.set("x-request-id", reqId);
  const breakGlass = request.headers.get("x-break-glass-pii");
  if (breakGlass) headers.set("x-break-glass-pii", breakGlass);

  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const hasBody = !["GET", "HEAD"].includes(request.method.toUpperCase());
  const bodyBuffer = hasBody ? await request.arrayBuffer() : undefined;

  let upstream: Response;
  try {
    upstream = await fetch(upstreamUrl, {
      method: request.method,
      headers,
      body: bodyBuffer && bodyBuffer.byteLength > 0 ? bodyBuffer : undefined,
      cache: "no-store",
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : "Backend unavailable";
    return NextResponse.json({ detail: `Upstream unreachable: ${message}` }, { status: 502 });
  }

  const outHeaders = new Headers();
  const upType = upstream.headers.get("content-type");
  if (upType) outHeaders.set("content-type", upType);
  const upReqId = upstream.headers.get("x-request-id");
  if (upReqId) outHeaders.set("x-request-id", upReqId);
  const retryAfter = upstream.headers.get("retry-after");
  if (retryAfter) outHeaders.set("retry-after", retryAfter);

  if (upType?.includes("text/event-stream") && upstream.body) {
    outHeaders.set("cache-control", "no-cache, no-transform");
    outHeaders.set("connection", "keep-alive");
    return new NextResponse(upstream.body, {
      status: upstream.status,
      headers: outHeaders,
    });
  }

  if (upstream.status === 204) {
    return new NextResponse(null, { status: 204, headers: outHeaders });
  }

  const text = await upstream.text();
  const res = new NextResponse(text, {
    status: upstream.status,
    headers: outHeaders,
  });
  if (upstream.status === 401) {
    res.cookies.delete(TOKEN_COOKIE_NAME);
  }
  return res;
}

export async function GET(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxyRequest(req, ctx);
}
export async function POST(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxyRequest(req, ctx);
}
export async function PUT(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxyRequest(req, ctx);
}
export async function PATCH(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxyRequest(req, ctx);
}
export async function DELETE(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxyRequest(req, ctx);
}
