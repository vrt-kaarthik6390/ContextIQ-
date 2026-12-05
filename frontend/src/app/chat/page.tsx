"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { Loader2, MessageSquarePlus, Send } from "lucide-react";
import { AnswerCard } from "@/components/chat/AnswerCard";
import { useAuth } from "@/components/providers/AuthProvider";
import { EmptyState, ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import { getChatSession, listChatSessions, streamChatTurn } from "@/services/chat";
import type { ChatResponse, ChatSessionSummary } from "@/services/types";

interface DisplayTurn {
  id: string;
  question: string;
  response: ChatResponse | null;
}

const NODE_LABELS: Record<string, string> = {
  classify_intent: "Classifying intent...",
  plan_retrieval: "Planning retrieval...",
  retrieve_metadata: "Retrieving metadata & lineage...",
  discover_schema: "Inspecting authorized schemas...",
  retrieve_documents: "Searching documents...",
  normalize_context: "Normalizing evidence...",
  resolve_conflicts: "Checking governance conflicts...",
  validate_evidence: "Validating evidence...",
  generate_sql: "Generating dialect SQL...",
  validate_sql: "Validating SQL AST & permissions...",
  execute_query: "Executing read-only query...",
  generate_response: "Synthesizing grounded answer...",
};

const QUICK_PROMPTS = [
  "What is Monthly Active Users?",
  "What is an active user?",
  "Show monthly order count and net revenue",
  "List customer emails from analytics.dim_customers.",
];

export default function ChatPage() {
  const { user } = useAuth();
  const [sessions, setSessions] = useState<ChatSessionSummary[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [turns, setTurns] = useState<DisplayTurn[]>([]);
  const [question, setQuestion] = useState("");
  const [dialect, setDialect] = useState<string>("postgres");
  const [streaming, setStreaming] = useState(false);
  const [progressSteps, setProgressSteps] = useState<string[]>([]);
  const [loadingSessions, setLoadingSessions] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const turnSeqRef = useRef(0);

  const loadSessions = async () => {
    setLoadingSessions(true);
    try {
      const list = await listChatSessions();
      setSessions(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load sessions");
    } finally {
      setLoadingSessions(false);
    }
  };

  useEffect(() => {
    if (!user) return;
    let active = true;
    void listChatSessions()
      .then((list) => {
        if (active) setSessions(list);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load sessions");
      })
      .finally(() => {
        if (active) setLoadingSessions(false);
      });
    return () => {
      active = false;
    };
  }, [user]);

  const openSession = async (sessionId: string) => {
    setError(null);
    setActiveSessionId(sessionId);
    try {
      const detail = await getChatSession(sessionId);
      const msgs = detail.messages ?? [];
      const built: DisplayTurn[] = [];
      for (let i = 0; i < msgs.length; i += 1) {
        if (msgs[i].role === "user") {
          const next = msgs[i + 1];
          const structured =
            next && next.role === "assistant" && next.structured_response
              ? (next.structured_response as unknown as ChatResponse)
              : null;
          built.push({
            id: msgs[i].id,
            question: msgs[i].content,
            response: structured
              ? {
                  ...structured,
                  session_id: detail.id,
                  message_id: next?.id || msgs[i].id,
                  intent: structured.intent || "metric_definition",
                  decision: structured.decision || "answer",
                  trace: (next?.trace as ChatResponse["trace"]) ?? [],
                }
              : null,
          });
        }
      }
      setTurns(built);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load conversation");
    }
  };

  const startNewChat = () => {
    setActiveSessionId(null);
    setTurns([]);
    setError(null);
    setProgressSteps([]);
  };

  const submitQuestion = async (promptText: string) => {
    const trimmed = promptText.trim();
    if (!trimmed || streaming) return;
    setError(null);
    setStreaming(true);
    setProgressSteps(["Starting agent workflow..."]);
    setQuestion("");

    turnSeqRef.current += 1;
    const tempId = `turn-${turnSeqRef.current}`;
    setTurns((prev) => [...prev, { id: tempId, question: trimmed, response: null }]);

    try {
      const finalResp = await streamChatTurn(
        {
          question: trimmed,
          session_id: activeSessionId,
          dialect: dialect || null,
        },
        {
          onNodeComplete: (node) => {
            const label = NODE_LABELS[node] || `Running ${node}...`;
            setProgressSteps((prev) => [...prev, label]);
          },
          onFinal: (resp) => {
            setActiveSessionId(resp.session_id);
            setTurns((prev) =>
              prev.map((t) => (t.id === tempId ? { ...t, response: resp } : t))
            );
          },
        }
      );
      if (finalResp) {
        await loadSessions();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to stream answer");
      setTurns((prev) => prev.filter((t) => t.id !== tempId));
    } finally {
      setStreaming(false);
    }
  };

  const handleFormSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submitQuestion(question);
  };

  return (
    <div className="flex h-[calc(100vh-3.25rem)] md:h-screen">
      {/* Session List Sidebar */}
      <aside className="hidden w-64 shrink-0 flex-col border-r border-[var(--border-subtle)] bg-[var(--bg-surface)] lg:flex">
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] p-4">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            Sessions
          </h2>
          <button
            type="button"
            onClick={startNewChat}
            className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-sky-500"
          >
            <MessageSquarePlus className="h-3.5 w-3.5" aria-hidden="true" />
            New
          </button>
        </div>

        <div className="flex-1 space-y-1 overflow-y-auto p-2">
          {loadingSessions ? (
            <LoadingState label="Loading history..." />
          ) : sessions.length === 0 ? (
            <div className="p-4 text-xs text-[var(--text-muted)]">No previous sessions yet.</div>
          ) : (
            sessions.map((s) => (
              <button
                key={s.id}
                type="button"
                onClick={() => void openSession(s.id)}
                className={`w-full truncate rounded-lg px-3 py-2 text-left text-xs transition ${
                  activeSessionId === s.id
                    ? "bg-[var(--accent-soft)] font-semibold text-[var(--accent)]"
                    : "text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)]"
                }`}
              >
                {s.title}
              </button>
            ))
          )}
        </div>
      </aside>

      {/* Main Conversation Column */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-5 py-3">
          <div>
            <h1 className="text-base font-semibold">Enterprise Intelligence Chat</h1>
            <p className="text-xs text-[var(--text-muted)]">
              LangGraph streaming • Evidence-grounded • RBAC & PII enforced
            </p>
          </div>
          <div className="flex items-center gap-2">
            <label className="inline-flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
              <span>SQL Dialect:</span>
              <select
                value={dialect}
                onChange={(e) => setDialect(e.target.value)}
                aria-label="Preferred SQL dialect"
                className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] px-2.5 py-1 text-xs text-[var(--text-primary)]"
              >
                <option value="postgres">PostgreSQL</option>
                <option value="mysql">MySQL 8.4</option>
                <option value="">Auto</option>
              </select>
            </label>
          </div>
        </header>

        <div className="flex-1 space-y-5 overflow-y-auto p-5">
          {error ? <ErrorBanner message={error} /> : null}

          {turns.length === 0 ? (
            <div className="mx-auto max-w-2xl space-y-4 py-8">
              <EmptyState
                title="Ask a governed business, metric, lineage, or SQL question"
                description="Every answer shows verified sources, deterministic confidence breakdown, dialect SQL, and audit provenance."
              />
              <div className="flex flex-wrap justify-center gap-2">
                {QUICK_PROMPTS.map((q) => (
                  <button
                    key={q}
                    type="button"
                    onClick={() => void submitQuestion(q)}
                    className="rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:border-[var(--accent)] hover:text-[var(--accent)]"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="mx-auto max-w-4xl space-y-6">
              {turns.map((turn) => (
                <div key={turn.id} className="space-y-3">
                  <div className="flex justify-end">
                    <div className="max-w-2xl rounded-2xl bg-sky-600 px-4 py-2.5 text-sm text-white shadow-sm">
                      {turn.question}
                    </div>
                  </div>
                  {turn.response ? (
                    <AnswerCard response={turn.response} />
                  ) : (
                    <div
                      role="status"
                      aria-live="polite"
                      className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs"
                    >
                      <div className="flex items-center gap-2 font-medium text-[var(--accent)]">
                        <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                        <span>{progressSteps[progressSteps.length - 1] || "Processing..."}</span>
                      </div>
                      <ul className="mt-2 space-y-1 pl-6 text-[11px] text-[var(--text-muted)]">
                        {progressSteps.map((step, i) => (
                          <li key={i} className="list-disc">
                            {step}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        <form
          onSubmit={handleFormSubmit}
          className="border-t border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4"
        >
          <div className="mx-auto flex max-w-4xl items-center gap-2">
            <input
              type="text"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Ask about a metric definition, lineage, dataset, or run a safe analytical query..."
              aria-label="Ask a question"
              disabled={streaming}
              className="flex-1 rounded-xl border border-[var(--border-strong)] bg-[var(--bg-app)] px-4 py-2.5 text-sm text-[var(--text-primary)] focus:border-[var(--accent)] focus:outline-none disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={streaming || !question.trim()}
              aria-label="Send question"
              className="inline-flex items-center gap-1.5 rounded-xl bg-sky-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
            >
              <Send className="h-4 w-4" aria-hidden="true" />
              Ask
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
