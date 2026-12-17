import { createContext, useContext } from "react";
import type { Claims } from "../api/jwt";

export interface AuthState {
  claims: Claims | null;
  login: (username: string, password: string) => Promise<void>;
  logout: (reason?: string) => void;
  notice: string | null;
}

export const AuthContext = createContext<AuthState | null>(null);

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
