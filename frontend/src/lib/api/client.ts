import createClient, { type Middleware } from "openapi-fetch";
import type { paths } from "./schema";

export const UNAUTHORIZED_EVENT = "contextiq:unauthorized";

export class ApiError extends Error {
  status: number;
  detail: string;
  retryAfter?: string | null;

  constructor(status: number, detail: string, retryAfter?: string | null) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.retryAfter = retryAfter;
  }
}

let breakGlassHeaderEnabled = false;

export function setBreakGlassHeaderEnabled(enabled: boolean): void {
  breakGlassHeaderEnabled = enabled;
}

export function getBreakGlassHeaderEnabled(): boolean {
  return breakGlassHeaderEnabled;
}

const bffMiddleware: Middleware = {
  async onRequest({ request }) {
    if (breakGlassHeaderEnabled) {
      request.headers.set("X-Break-Glass-PII", "true");
    }
    return request;
  },
  async onResponse({ response }) {
    if (response.status === 401 && typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
    }
    return response;
  },
};

export const apiClient = createClient<paths>({
  baseUrl: "/api/bff",
});

apiClient.use(bffMiddleware);

export function unwrapResult<T>(result: {
  data?: T;
  error?: unknown;
  response: Response;
}): T {
  if (result.error !== undefined || !result.response.ok) {
    const errObj = result.error as { detail?: unknown } | undefined;
    let detail = `Request failed (${result.response.status})`;
    if (errObj && typeof errObj.detail === "string") {
      detail = errObj.detail;
    } else if (errObj && Array.isArray(errObj.detail)) {
      detail = errObj.detail
        .map((item) =>
          typeof item === "object" && item && "msg" in item
            ? String((item as { msg: unknown }).msg)
            : String(item)
        )
        .join("; ");
    }
    throw new ApiError(
      result.response.status,
      detail,
      result.response.headers.get("retry-after")
    );
  }
  return result.data as T;
}
