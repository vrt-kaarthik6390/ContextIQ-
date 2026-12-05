import {
  ApiError,
  apiClient,
  getBreakGlassHeaderEnabled,
  UNAUTHORIZED_EVENT,
  unwrapResult,
} from "@/lib/api/client";
import type {
  ChatRequest,
  ChatResponse,
  ChatSessionDetail,
  ChatSessionSummary,
  ResponseProvenanceDetail,
  TraceStep,
} from "./types";

export async function listChatSessions(): Promise<ChatSessionSummary[]> {
  return unwrapResult(await apiClient.GET("/api/v1/chat/sessions", { params: { query: { limit: 50 } } }));
}

export async function getChatSession(sessionId: string): Promise<ChatSessionDetail> {
  return unwrapResult(
    await apiClient.GET("/api/v1/chat/sessions/{session_id}", {
      params: { path: { session_id: sessionId } },
    })
  );
}

export async function sendChatTurn(payload: ChatRequest): Promise<ChatResponse> {
  return unwrapResult(await apiClient.POST("/api/v1/chat", { body: payload }));
}

export async function getResponseProvenance(
  responseId: string
): Promise<ResponseProvenanceDetail> {
  return unwrapResult(
    await apiClient.GET("/api/v1/responses/{response_id}/provenance", {
      params: { path: { response_id: responseId } },
    })
  );
}

export interface StreamHandlers {
  onNodeComplete?: (node: string, trace: TraceStep | null) => void;
  onFinal?: (response: ChatResponse) => void;
  signal?: AbortSignal;
}

export async function streamChatTurn(
  payload: ChatRequest,
  handlers: StreamHandlers
): Promise<ChatResponse | null> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  if (getBreakGlassHeaderEnabled()) {
    headers["X-Break-Glass-PII"] = "true";
  }

  const res = await fetch("/api/bff/api/v1/chat/stream", {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
    signal: handlers.signal,
    cache: "no-store",
  });

  if (!res.ok) {
    if (res.status === 401 && typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
    }
    const errBody = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new ApiError(
      res.status,
      errBody.detail || `Chat stream failed (${res.status})`,
      res.headers.get("retry-after")
    );
  }

  if (!res.body) {
    throw new ApiError(500, "Empty response stream from server");
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let finalResponse: ChatResponse | null = null;

  const processBlock = (block: string) => {
    const lines = block.split(/\r?\n/);
    let eventName = "message";
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length === 0) return;
    const rawData = dataLines.join("\n");
    const parsed = JSON.parse(rawData) as Record<string, unknown>;
    if (eventName === "node_complete") {
      handlers.onNodeComplete?.(
        String(parsed.node || ""),
        (parsed.trace as TraceStep | null) ?? null
      );
    } else if (eventName === "final") {
      finalResponse = parsed as unknown as ChatResponse;
      handlers.onFinal?.(finalResponse);
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sepIdx = buffer.indexOf("\n\n");
    while (sepIdx !== -1) {
      const block = buffer.slice(0, sepIdx).trim();
      buffer = buffer.slice(sepIdx + 2);
      if (block) processBlock(block);
      sepIdx = buffer.indexOf("\n\n");
    }
  }
  if (buffer.trim()) {
    processBlock(buffer.trim());
  }

  return finalResponse;
}
