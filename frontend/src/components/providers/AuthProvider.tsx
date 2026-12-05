"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import { usePathname, useRouter } from "next/navigation";
import {
  setBreakGlassHeaderEnabled,
  UNAUTHORIZED_EVENT,
} from "@/lib/api/client";
import {
  fetchCurrentUser,
  loginWithCredentials,
  logoutSession,
} from "@/services/auth";
import type { CurrentUser } from "@/services/types";

interface AuthContextValue {
  user: CurrentUser | null;
  loading: boolean;
  breakGlassPii: boolean;
  setBreakGlassPii: (enabled: boolean) => void;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [breakGlassPii, setBreakGlassState] = useState(false);
  const router = useRouter();
  const pathname = usePathname();

  const setBreakGlassPii = useCallback((enabled: boolean) => {
    setBreakGlassState(enabled);
    setBreakGlassHeaderEnabled(enabled);
  }, []);

  const refreshUser = useCallback(async () => {
    setLoading(true);
    try {
      const current = await fetchCurrentUser();
      setUser(current);
      if (!current || current.role !== "admin") {
        setBreakGlassPii(false);
      }
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, [setBreakGlassPii]);

  useEffect(() => {
    let active = true;
    void fetchCurrentUser()
      .then((current) => {
        if (!active) return;
        setUser(current);
        if (!current || current.role !== "admin") {
          setBreakGlassPii(false);
        }
      })
      .catch(() => {
        if (active) setUser(null);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [setBreakGlassPii]);

  useEffect(() => {
    const onUnauthorized = () => {
      setUser(null);
      setBreakGlassPii(false);
      if (pathname !== "/login") {
        router.replace("/login");
      }
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [pathname, router, setBreakGlassPii]);

  useEffect(() => {
    if (!loading && !user && pathname !== "/login" && pathname !== "/") {
      router.replace("/login");
    }
  }, [loading, pathname, router, user]);

  const login = async (username: string, password: string) => {
    await loginWithCredentials(username, password);
    await refreshUser();
    router.push("/chat");
  };

  const logout = async () => {
    await logoutSession();
    setUser(null);
    setBreakGlassPii(false);
    router.push("/login");
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        breakGlassPii,
        setBreakGlassPii,
        login,
        logout,
        refreshUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
