"use client";

import type { ReactNode } from "react";
import { AlertCircle, Inbox, Loader2 } from "lucide-react";

export type BadgeTone =
  | "neutral"
  | "success"
  | "warning"
  | "danger"
  | "info"
  | "orange";

const TONE_MAP: Record<BadgeTone, string> = {
  neutral:
    "bg-slate-200/80 text-slate-800 border-slate-300 dark:bg-slate-800 dark:text-slate-200 dark:border-slate-700",
  success:
    "bg-emerald-500/15 text-emerald-700 border-emerald-500/30 dark:text-emerald-300",
  warning:
    "bg-amber-500/15 text-amber-800 border-amber-500/30 dark:text-amber-300",
  orange:
    "bg-orange-500/15 text-orange-800 border-orange-500/30 dark:text-orange-300",
  danger:
    "bg-rose-500/15 text-rose-700 border-rose-500/30 dark:text-rose-300",
  info: "bg-sky-500/15 text-sky-700 border-sky-500/30 dark:text-sky-300",
};

export function Badge({
  children,
  tone = "neutral",
  className = "",
}: {
  children: ReactNode;
  tone?: BadgeTone;
  className?: string;
}) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-medium ${TONE_MAP[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

export function LoadingState({ label = "Loading..." }: { label?: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex flex-col items-center justify-center gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-10 text-sm text-[var(--text-muted)]"
    >
      <Loader2 className="h-5 w-5 animate-spin text-[var(--accent)]" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-surface)] p-10 text-center">
      <Inbox className="h-7 w-7 text-[var(--text-muted)]" aria-hidden="true" />
      <h3 className="text-sm font-semibold text-[var(--text-primary)]">{title}</h3>
      <p className="max-w-md text-xs text-[var(--text-muted)]">{description}</p>
      {action ? <div className="mt-2">{action}</div> : null}
    </div>
  );
}

export function ErrorBanner({
  message,
  onRetry,
}: {
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div
      role="alert"
      className="flex items-center justify-between gap-3 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-700 dark:text-rose-200"
    >
      <div className="flex items-center gap-2">
        <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
        <span>{message}</span>
      </div>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="rounded-lg border border-rose-500/40 px-2.5 py-1 text-xs font-medium hover:bg-rose-500/20"
        >
          Retry
        </button>
      ) : null}
    </div>
  );
}
