import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, TOKEN_KEY, UNAUTHORIZED_EVENT } from "../api/client";
import { decodeJwt, isExpired, type Claims } from "../api/jwt";
import { AuthContext, type AuthState } from "./context";

function loadClaims(): Claims | null {
  const t = sessionStorage.getItem(TOKEN_KEY);
  if (!t) return null;
  const c = decodeJwt(t);
  if (!c || isExpired(c)) {
    sessionStorage.removeItem(TOKEN_KEY);
    return null;
  }
  return c;
}

interface LoginResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [claims, setClaims] = useState<Claims | null>(loadClaims);
  const [notice, setNotice] = useState<string | null>(null);

  const logout = useCallback((reason?: string) => {
    sessionStorage.removeItem(TOKEN_KEY);
    setClaims(null);
    setNotice(reason ?? null);
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    const res = await api<LoginResponse>("identity", "/v1/auth/login", {
      method: "POST",
      body: { username, password },
    });
    const c = decodeJwt(res.access_token);
    if (!c) throw new Error("Received an unreadable token.");
    sessionStorage.setItem(TOKEN_KEY, res.access_token);
    setNotice(null);
    setClaims(c);
  }, []);

  // Auto-logout at token expiry (30 min, no refresh tokens — ADR-007).
  useEffect(() => {
    if (!claims) return;
    const ms = claims.exp * 1000 - Date.now();
    const id = window.setTimeout(() => logout("Your session expired. Please sign in again."), Math.max(ms, 0));
    return () => window.clearTimeout(id);
  }, [claims, logout]);

  useEffect(() => {
    const onUnauthorized = () => logout("Your session is no longer valid. Please sign in again.");
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [logout]);

  const value = useMemo<AuthState>(() => ({ claims, login, logout, notice }), [claims, login, logout, notice]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
