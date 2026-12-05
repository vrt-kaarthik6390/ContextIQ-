"use client";

import { useEffect, useState, type FormEvent } from "react";
import { ShieldAlert, Trash2 } from "lucide-react";
import { useAuth } from "@/components/providers/AuthProvider";
import { Badge, EmptyState, ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import {
  createAccessRule,
  deleteAccessRule,
  listAccessRules,
  listAuditEvents,
} from "@/services/audit";
import type { AuditLogRecord, SourceAccessRuleResponse } from "@/services/types";

export default function AdminAuditPage() {
  const { user, loading: authLoading } = useAuth();
  const [actorFilter, setActorFilter] = useState("");
  const [actionFilter, setActionFilter] = useState("");
  const [outcomeFilter, setOutcomeFilter] = useState("");

  const [events, setEvents] = useState<AuditLogRecord[]>([]);
  const [rules, setRules] = useState<SourceAccessRuleResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [subType, setSubType] = useState<"role" | "user">("role");
  const [subVal, setSubVal] = useState("viewer");
  const [schemaName, setSchemaName] = useState("core");
  const [tableName, setTableName] = useState("customers");
  const [effect, setEffect] = useState<"allow" | "deny">("deny");

  const loadData = async () => {
    setLoading(true);
    setError(null);
    try {
      const [ev, r] = await Promise.all([
        listAuditEvents({
          actor: actorFilter.trim() || undefined,
          action: actionFilter.trim() || undefined,
          outcome: outcomeFilter.trim() || undefined,
          limit: 100,
        }),
        listAccessRules(),
      ]);
      setEvents(ev);
      setRules(r);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load audit log");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (authLoading || user?.role !== "admin") return;
    let active = true;
    void Promise.all([
      listAuditEvents({ limit: 100 }),
      listAccessRules(),
    ])
      .then(([ev, r]) => {
        if (!active) return;
        setEvents(ev);
        setRules(r);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed to load audit log");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [authLoading, user]);

  if (!authLoading && user && user.role !== "admin") {
    return (
      <div className="mx-auto max-w-3xl p-8">
        <ErrorBanner message="Access denied (403): Audit Logs and Access Control Rules require the admin role." />
      </div>
    );
  }

  const handleFilter = (e: FormEvent) => {
    e.preventDefault();
    void loadData();
  };

  const handleAddRule = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await createAccessRule({
        subject_type: subType,
        subject_value: subVal.trim(),
        schema_name: schemaName.trim() || "*",
        table_name: tableName.trim() || "*",
        column_name: "*",
        effect,
        allow_pii: false,
      });
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create rule");
    }
  };

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6">
      <header className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-4">
        <div className="flex items-center gap-2.5">
          <ShieldAlert className="h-5 w-5 text-sky-500" aria-hidden="true" />
          <div>
            <h1 className="text-xl font-semibold">Audit Log & Source Access Rules</h1>
            <p className="text-xs text-[var(--text-muted)]">
              Append-only security trail protected by PostgreSQL trigger + dynamic RBAC rules.
            </p>
          </div>
        </div>
      </header>

      {error ? <ErrorBanner message={error} onRetry={() => void loadData()} /> : null}

      <form onSubmit={handleFilter} className="flex flex-wrap gap-2">
        <input
          placeholder="Filter actor (e.g. analyst)"
          value={actorFilter}
          onChange={(e) => setActorFilter(e.target.value)}
          className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs"
        />
        <input
          placeholder="Filter action (e.g. sql_blocked)"
          value={actionFilter}
          onChange={(e) => setActionFilter(e.target.value)}
          className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs"
        />
        <select
          value={outcomeFilter}
          onChange={(e) => setOutcomeFilter(e.target.value)}
          aria-label="Filter by outcome"
          className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs"
        >
          <option value="">All outcomes</option>
          <option value="allowed">allowed</option>
          <option value="success">success</option>
          <option value="denied">denied</option>
          <option value="error">error</option>
        </select>
        <button
          type="submit"
          className="rounded-lg bg-sky-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-sky-500"
        >
          Apply Filter
        </button>
      </form>

      {loading ? (
        <LoadingState label="Querying append-only audit log..." />
      ) : events.length === 0 ? (
        <EmptyState title="No matching audit events" description="Try widening your filter criteria." />
      ) : (
        <div className="overflow-x-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="bg-[var(--bg-elevated)] text-[var(--text-secondary)]">
              <tr>
                <th className="px-3 py-2.5">Timestamp</th>
                <th className="px-3 py-2.5">Actor</th>
                <th className="px-3 py-2.5">Role</th>
                <th className="px-3 py-2.5">Action</th>
                <th className="px-3 py-2.5">Resource</th>
                <th className="px-3 py-2.5">Outcome</th>
                <th className="px-3 py-2.5">Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {events.map((ev) => (
                <tr key={ev.id} className="hover:bg-[var(--bg-elevated)]/50">
                  <td className="whitespace-nowrap px-3 py-2 font-mono text-[11px] text-[var(--text-muted)]">
                    {new Date(ev.timestamp).toLocaleString()}
                  </td>
                  <td className="px-3 py-2 font-medium">{ev.actor}</td>
                  <td className="px-3 py-2">
                    <Badge tone="neutral">{ev.role}</Badge>
                  </td>
                  <td className="px-3 py-2 font-mono">{ev.action}</td>
                  <td className="max-w-xs truncate px-3 py-2 font-mono text-[11px]">
                    {ev.resource}
                  </td>
                  <td className="px-3 py-2">
                    <Badge
                      tone={
                        ev.outcome === "denied" || ev.outcome === "error"
                          ? "danger"
                          : "success"
                      }
                    >
                      {ev.outcome}
                    </Badge>
                  </td>
                  <td className="max-w-sm truncate px-3 py-2 font-mono text-[11px] text-[var(--text-muted)]">
                    {JSON.stringify(ev.details ?? {})}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* User Source Access Rules */}
      <section className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
        <h2 className="text-sm font-semibold">User & Role Source Access Rules ({rules.length})</h2>
        <form onSubmit={handleAddRule} className="flex flex-wrap gap-2">
          <select
            value={subType}
            onChange={(e) => setSubType(e.target.value as "role" | "user")}
            className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-2.5 py-1 text-xs"
          >
            <option value="role">role</option>
            <option value="user">user</option>
          </select>
          <input
            required
            value={subVal}
            onChange={(e) => setSubVal(e.target.value)}
            placeholder="Subject (e.g. viewer)"
            className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-2.5 py-1 text-xs"
          />
          <input
            value={schemaName}
            onChange={(e) => setSchemaName(e.target.value)}
            placeholder="Schema"
            className="w-28 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-2.5 py-1 text-xs"
          />
          <input
            value={tableName}
            onChange={(e) => setTableName(e.target.value)}
            placeholder="Table"
            className="w-32 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-2.5 py-1 text-xs"
          />
          <select
            value={effect}
            onChange={(e) => setEffect(e.target.value as "allow" | "deny")}
            className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-2.5 py-1 text-xs"
          >
            <option value="deny">deny</option>
            <option value="allow">allow</option>
          </select>
          <button
            type="submit"
            className="rounded-lg bg-sky-600 px-3 py-1 text-xs font-semibold text-white hover:bg-sky-500"
          >
            Add Rule
          </button>
        </form>

        <div className="divide-y divide-[var(--border-subtle)] text-xs">
          {rules.map((r) => (
            <div key={r.id} className="flex items-center justify-between gap-2 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={r.effect === "deny" ? "danger" : "success"}>{r.effect}</Badge>
                <span className="font-mono">
                  {r.subject_type}:{r.subject_value}
                </span>
                <span>→</span>
                <span className="font-mono">
                  {r.schema_name}.{r.table_name}.{r.column_name}
                </span>
              </div>
              <button
                type="button"
                onClick={() => void deleteAccessRule(r.id).then(() => loadData())}
                aria-label={`Delete access rule ${r.id}`}
                className="rounded p-1 text-rose-500 hover:bg-rose-500/10"
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
