import { useState } from "react";
import { apiError, client } from "../lib/api";
import { decodeClaims, navigate, useAuth } from "../lib/store";

export function Login() {
  const setTokens = useAuth((s) => s.setTokens);
  const [form, setForm] = useState({ tenant_slug: "", username: "", password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const { data, error: err } = await client.POST("/api/v1/auth/login", {
      body: { username: form.username, password: form.password, tenant_slug: form.tenant_slug.trim() || null },
    });
    setBusy(false);
    if (!data) return setError(apiError(err));
    setTokens(data.access_token, data.refresh_token);
    navigate(decodeClaims(data.access_token)?.tid === null ? "/admin" : "/pos");
  }

  const input = "w-full rounded border border-slate-300 px-3 py-2";
  return (
    <main className="mx-auto mt-24 max-w-sm rounded-lg bg-white p-6 shadow">
      <h1 className="mb-1 text-xl font-semibold">OmniBiz</h1>
      <p className="mb-4 text-sm text-slate-500">Leave the business code empty to sign in as platform admin.</p>
      <form onSubmit={submit} className="space-y-3">
        <label className="block text-sm">Business code
          <input className={input} value={form.tenant_slug} onChange={(e) => setForm({ ...form, tenant_slug: e.target.value })} autoComplete="organization" />
        </label>
        <label className="block text-sm">Username
          <input className={input} value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} autoComplete="username" required />
        </label>
        <label className="block text-sm">Password
          <input className={input} type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} autoComplete="current-password" required />
        </label>
        {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
        <button disabled={busy} className="w-full rounded bg-teal-700 py-2 font-medium text-white disabled:opacity-50">{busy ? "Signing in..." : "Sign in"}</button>
      </form>
    </main>
  );
}
