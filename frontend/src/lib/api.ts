// Typed API client, generated from the backend's OpenAPI (npm run gen:api). Never hand-write request/response types.
import createClient from "openapi-fetch";
import type { paths } from "../api-types";
import { applyPull, type SyncApi } from "./sync";
import { db, scrub } from "./db";
import { decodeClaims, navigate, useAuth } from "./store";

export const client = createClient<paths>({ baseUrl: "" });

let refreshing: Promise<boolean> | null = null;

/** Exchange the refresh token for new tokens. Resolves false (never throws) when offline or the session is dead. */
function refreshTokens(): Promise<boolean> {
  const { refresh, setTokens } = useAuth.getState();
  if (!refresh) return Promise.resolve(false);
  refreshing ??= (async () => {
    const { data } = await client.POST("/api/v1/auth/refresh", { body: { refresh_token: refresh } });
    if (!data) return false;
    setTokens(data.access_token, data.refresh_token);
    return true;
  })().catch(() => false).finally(() => { refreshing = null; });
  return refreshing;
}

/** Refresh shortly BEFORE expiry so a till that was offline for hours does not start with a dead token. */
async function ensureFresh(): Promise<void> {
  const { access } = useAuth.getState();
  const exp = access ? decodeClaims(access)?.exp : undefined;
  if (exp && exp - Date.now() / 1000 < 60) await refreshTokens();
}

const originals = new WeakMap<Request, Request>();

client.use({
  async onRequest({ request, schemaPath }) {
    if (!schemaPath.startsWith("/api/v1/auth/")) {
      await ensureFresh();
      const token = useAuth.getState().access;
      if (token) request.headers.set("Authorization", `Bearer ${token}`);
      originals.set(request, request.clone()); // a Request body can be read once; keep a copy to retry with
    }
    return request;
  },
  // A 401 with a token that LOOKS valid means the server no longer accepts it (key rotated, session revoked):
  // refresh once and retry, so queued sales are never stuck behind a stale token.
  async onResponse({ request, response, schemaPath }) {
    if (response.status !== 401 || schemaPath.startsWith("/api/v1/auth/")) return undefined;
    const original = originals.get(request);
    if (!original || !(await refreshTokens())) return undefined;
    const retry = original.clone();
    retry.headers.set("Authorization", `Bearer ${useAuth.getState().access}`);
    return fetch(retry);
  },
});

export const apiError = (e: unknown): string => {
  const err = e as { error?: { message?: string }; detail?: unknown } | undefined;
  return err?.error?.message ?? (typeof err?.detail === "string" ? err.detail : "Something went wrong");
};

export const syncApi: SyncApi = {
  async postSales(body) {
    const { data, error } = await client.POST("/api/v1/sales/sync", { body });
    if (!data) throw new Error(apiError(error));
    return data;
  },
};

export async function pullNow(): Promise<void> {
  const { data, error } = await client.GET("/api/v1/sync/pull");
  if (!data) throw new Error(apiError(error));
  await applyPull(db, data);
}

/** Sign out for real: revoke the refresh token on the server, scrub personal data from this device, then forget tokens. */
export async function signOut(): Promise<void> {
  const { refresh } = useAuth.getState();
  if (refresh) await client.POST("/api/v1/auth/logout", { body: { refresh_token: refresh } }).catch(() => undefined);
  await scrub(db).catch(() => undefined);
  useAuth.getState().logout();
  navigate("/");
}

/** End a support session: delete the tenant data it cached here, restore the admin's own tokens, close the session server-side. */
export async function endSupportSession(): Promise<void> {
  const imp = decodeClaims(useAuth.getState().access ?? "")?.act?.imp; // "imp_<id>"
  await db.delete().catch(() => undefined); // never leave a business's data on the platform admin's machine
  useAuth.getState().endSupport();
  if (imp) await client.POST("/api/v1/admin/impersonations/{imp_id}/end", { params: { path: { imp_id: Number(imp.split("_")[1]) } } }).catch(() => undefined);
  navigate("/admin");
}

/** Unwrap an openapi-fetch result: the data, or an Error carrying the server's own message (403s included). */
export async function must<T>(p: Promise<{ data?: T; error?: unknown }>): Promise<T> {
  const { data, error } = await p;
  if (data === undefined) throw new Error(apiError(error));
  return data;
}
