"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";
import {
  Activity,
  Compass,
  Database,
  LogIn,
  LogOut,
  Menu,
  MessageSquareText,
  Moon,
  Scale,
  ShieldAlert,
  ShieldCheck,
  Sun,
  X,
} from "lucide-react";
import { useAuth } from "@/components/providers/AuthProvider";
import { useTheme } from "@/components/providers/ThemeProvider";
import { Badge } from "@/components/ui/StateViews";

interface NavItem {
  href: string;
  label: string;
  icon: typeof MessageSquareText;
  roles?: string[];
}

const NAV_ITEMS: NavItem[] = [
  { href: "/chat", label: "Intelligence Chat", icon: MessageSquareText },
  { href: "/explore", label: "Catalog Explorer", icon: Compass },
  { href: "/connections", label: "Connections", icon: Database },
  { href: "/governance", label: "Governance", icon: Scale },
  { href: "/admin/audit", label: "Audit & Access", icon: ShieldAlert, roles: ["admin"] },
  { href: "/", label: "Platform Status", icon: Activity },
];

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const { user, logout, breakGlassPii, setBreakGlassPii } = useAuth();
  const { theme, toggleTheme } = useTheme();
  const [mobileOpen, setMobileOpen] = useState(false);

  if (pathname === "/login") {
    return <>{children}</>;
  }

  const visibleNav = NAV_ITEMS.filter(
    (item) => !item.roles || (user && item.roles.includes(user.role))
  );

  const sidebarContent = (
    <div className="flex h-full flex-col justify-between p-4">
      <div className="space-y-6">
        <Link
          href="/chat"
          className="flex items-center gap-2.5 rounded-lg px-2 py-1 focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
          onClick={() => setMobileOpen(false)}
        >
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-600 text-sm font-bold text-white">
            CQ
          </span>
          <div>
            <span className="block text-sm font-semibold text-[var(--text-primary)]">
              ContextIQ
            </span>
            <span className="block text-[11px] text-[var(--text-muted)]">
              Enterprise Intelligence
            </span>
          </div>
        </Link>

        <nav aria-label="Main navigation" className="space-y-1">
          {visibleNav.map((item) => {
            const active =
              item.href === "/"
                ? pathname === "/"
                : pathname === item.href || pathname.startsWith(`${item.href}/`);
            const Icon = item.icon;
            return (
              <Link
                key={item.href}
                href={item.href}
                onClick={() => setMobileOpen(false)}
                aria-current={active ? "page" : undefined}
                className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition focus:outline-none focus:ring-2 focus:ring-[var(--accent)] ${
                  active
                    ? "bg-[var(--accent-soft)] text-[var(--accent)]"
                    : "text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)] hover:text-[var(--text-primary)]"
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>
      </div>

      <div className="space-y-3 border-t border-[var(--border-subtle)] pt-4">
        {user ? (
          <div className="rounded-lg bg-[var(--bg-elevated)] p-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate font-semibold text-[var(--text-primary)]">
                {user.username}
              </span>
              <Badge tone={user.role === "admin" ? "info" : user.role === "analyst" ? "success" : "neutral"}>
                {user.role}
              </Badge>
            </div>
            {user.role === "admin" ? (
              <label className="mt-2.5 flex cursor-pointer items-center justify-between gap-2 text-[11px] text-[var(--text-muted)]">
                <span className="flex items-center gap-1">
                  <ShieldCheck className="h-3.5 w-3.5 text-amber-500" aria-hidden="true" />
                  Break-glass PII
                </span>
                <input
                  type="checkbox"
                  checked={breakGlassPii}
                  onChange={(e) => setBreakGlassPii(e.target.checked)}
                  aria-label="Enable admin break-glass PII header"
                  className="h-3.5 w-3.5 accent-amber-500"
                />
              </label>
            ) : null}
          </div>
        ) : (
          <Link
            href="/login"
            className="flex items-center justify-center gap-2 rounded-lg bg-sky-600 px-3 py-2 text-xs font-semibold text-white hover:bg-sky-500"
          >
            <LogIn className="h-3.5 w-3.5" aria-hidden="true" />
            Sign In
          </Link>
        )}

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={toggleTheme}
            aria-label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            className="flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)]"
          >
            {theme === "dark" ? (
              <>
                <Sun className="h-3.5 w-3.5" aria-hidden="true" /> Light
              </>
            ) : (
              <>
                <Moon className="h-3.5 w-3.5" aria-hidden="true" /> Dark
              </>
            )}
          </button>
          {user ? (
            <button
              type="button"
              onClick={() => void logout()}
              aria-label="Sign out"
              className="flex items-center justify-center gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-secondary)] hover:bg-rose-500/10 hover:text-rose-500"
            >
              <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
              Out
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-[var(--bg-app)] text-[var(--text-primary)]">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-sky-600 focus:px-3 focus:py-2 focus:text-xs focus:font-semibold focus:text-white"
      >
        Skip to content
      </a>

      {/* Desktop Sidebar */}
      <aside className="hidden w-64 shrink-0 border-r border-[var(--border-subtle)] bg-[var(--bg-surface)] md:block">
        {sidebarContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen ? (
        <div className="fixed inset-0 z-40 flex md:hidden" role="dialog" aria-modal="true">
          <div
            className="fixed inset-0 bg-black/50"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-10 w-64 border-r border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            <button
              type="button"
              onClick={() => setMobileOpen(false)}
              aria-label="Close navigation menu"
              className="absolute right-3 top-3 rounded-lg p-1 text-[var(--text-muted)] hover:bg-[var(--bg-elevated)]"
            >
              <X className="h-4 w-4" />
            </button>
            {sidebarContent}
          </aside>
        </div>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-2.5 md:hidden">
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            aria-label="Open navigation menu"
            className="rounded-lg border border-[var(--border-subtle)] p-1.5 text-[var(--text-secondary)]"
          >
            <Menu className="h-4 w-4" />
          </button>
          <span className="text-sm font-semibold">ContextIQ</span>
          <button
            type="button"
            onClick={toggleTheme}
            aria-label="Toggle theme"
            className="rounded-lg border border-[var(--border-subtle)] p-1.5 text-[var(--text-secondary)]"
          >
            {theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </button>
        </header>

        <main id="main-content" className="min-w-0 flex-1">
          {children}
        </main>
      </div>
    </div>
  );
}
