// Auth + routing state (UI state lives in Zustand; server state in TanStack Query; offline data in Dexie).
import { create } from "zustand";
import { persist } from "zustand/middleware";

export interface Claims {
  sub: string;
  tid: number | null;
  bid?: number;
  role: string;
  btype?: string;
  dev?: string | null;
  exp: number;
  act?: { sub: string; imp: string; mode: string };
}

export function decodeClaims(token: string): Claims | null {
  try {
    const body = token.split(".")[1]!.replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(body.padEnd(body.length + ((4 - (body.length % 4)) % 4), "="))) as Claims;
  } catch {
    return null;
  }
}

interface AuthState {
  access: string | null;
  refresh: string | null;
  stash: { access: string | null; refresh: string | null } | null; // the platform admin's own tokens while supporting a tenant
  setTokens: (access: string, refresh: string | null) => void;
  startSupport: (supportToken: string) => void;
  endSupport: () => void;
  logout: () => void;
}

export const useAuth = create<AuthState>()(
  persist(
    (set, get) => ({
      access: null, refresh: null, stash: null,
      setTokens: (access, refresh) => set({ access, refresh }),
      startSupport: (token) => set({ stash: { access: get().access, refresh: get().refresh }, access: token, refresh: null }),
      endSupport: () => { const s = get().stash; set({ access: s?.access ?? null, refresh: s?.refresh ?? null, stash: null }); },
      logout: () => set({ access: null, refresh: null, stash: null }),
    }),
    { name: "omnibiz-auth" },
  ),
);

export const useClaims = (): Claims | null => decodeClaims(useAuth((s) => s.access) ?? "");

// A two-route app does not need a router dependency.
export function navigate(path: string): void {
  history.pushState({}, "", path);
  window.dispatchEvent(new PopStateEvent("popstate"));
}
