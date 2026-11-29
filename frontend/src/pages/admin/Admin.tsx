import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { components } from "../../api-types";
import { apiError, client } from "../../lib/api";
import { navigate, useAuth } from "../../lib/store";

type Tenant = components["schemas"]["TenantRow"];
const TYPES = ["RETAIL", "RESTAURANT", "PHARMACY", "WHOLESALE", "SERVICE"] as const;
const input = "rounded border border-slate-300 px-2 py-1";

async function must<T>(p: Promise<{ data?: T; error?: unknown }>): Promise<T> {
  const { data, error } = await p;
  if (data === undefined) throw new Error(apiError(error));
  return data;
}

export function Admin() {
  const qc = useQueryClient();
  const logout = useAuth((s) => s.logout);
  const refetchAll = () => qc.invalidateQueries();
  const tenants = useQuery({ queryKey: ["tenants"], queryFn: () => must(client.GET("/api/v1/admin/tenants")) });
  const plans = useQuery({ queryKey: ["plans"], queryFn: () => must(client.GET("/api/v1/admin/plans")) });
  const stats = useQuery({ queryKey: ["analytics"], queryFn: () => must(client.GET("/api/v1/admin/analytics")) });
  const usage = useQuery({ queryKey: ["ai-usage"], queryFn: () => must(client.GET("/api/v1/admin/ai-usage")) });

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-4">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Platform console</h1>
        <button className="rounded border px-3 py-1" onClick={() => { logout(); navigate("/"); }}>Sign out</button>
      </header>

      <section aria-label="Platform analytics" className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {stats.data && ([
          ["Businesses", stats.data.tenants], ["Active", stats.data.active_tenants], ["Sales", stats.data.sales_count],
          ["GMV", Number(stats.data.gmv).toLocaleString()], ["Active devices", stats.data.active_devices],
        ] as const).map(([k, v]) => <div key={k} className="rounded bg-white p-3 shadow-sm"><div className="text-xs text-slate-500">{k}</div><div className="text-lg font-semibold">{v}</div></div>)}
      </section>

      <NewTenant plans={plans.data?.map((p) => p.code) ?? ["STARTER"]} onDone={refetchAll} />

      <section>
        <h2 className="mb-2 font-semibold">Businesses</h2>
        <div className="overflow-x-auto rounded bg-white shadow-sm">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 text-xs uppercase text-slate-500"><tr>
              <th className="p-2">Name</th><th>Type</th><th>Plan</th><th>Status</th><th>AI</th><th>Last sync</th><th className="p-2">Actions</th></tr></thead>
            <tbody>
              {tenants.data?.map((t) => <TenantRow key={t.id} t={t} plans={plans.data?.map((p) => p.code) ?? []} onDone={refetchAll} />)}
            </tbody>
          </table>
          {tenants.isLoading && <p className="p-3 text-slate-500">Loading...</p>}
        </div>
      </section>

      <section>
        <h2 className="mb-2 font-semibold">AI usage this month</h2>
        <table className="w-full rounded bg-white text-left text-sm shadow-sm">
          <thead className="bg-slate-50 text-xs uppercase text-slate-500"><tr><th className="p-2">Business</th><th>Used</th><th>Limit</th><th>By model</th></tr></thead>
          <tbody>
            {usage.data?.map((u) => (
              <tr key={u.tenant_id} className="border-t">
                <td className="p-2">{u.name}</td>
                <td>{u.credits_used.toLocaleString()}</td><td>{u.credits_limit.toLocaleString()}</td>
                <td>{Object.entries(u.by_model).map(([m, c]) => `${m}: ${c}`).join(", ") || "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}

function NewTenant({ plans, onDone }: { plans: string[]; onDone: () => void }) {
  const [f, setF] = useState({ slug: "", name: "", business_type: "RETAIL", plan_code: "STARTER", owner_username: "owner", owner_password: "", country: "TZ", currency: "TZS", timezone: "Africa/Dar_es_Salaam" });
  const create = useMutation({
    mutationFn: () => must(client.POST("/api/v1/admin/tenants", { body: f })),
    onSuccess: () => { setF({ ...f, slug: "", name: "", owner_password: "" }); onDone(); },
  });
  return (
    <form className="rounded bg-white p-3 shadow-sm" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
      <h2 className="mb-2 font-semibold">Onboard a business</h2>
      <div className="grid gap-2 md:grid-cols-4">
        <input className={input} placeholder="code (a-z, 0-9, -)" value={f.slug} onChange={(e) => setF({ ...f, slug: e.target.value })} required pattern="[a-z0-9][a-z0-9\-]{2,40}" aria-label="Business code" />
        <input className={input} placeholder="Business name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required aria-label="Business name" />
        <select className={input} value={f.business_type} onChange={(e) => setF({ ...f, business_type: e.target.value })} aria-label="Business type (applies the preset)">
          {TYPES.map((t) => <option key={t}>{t}</option>)}
        </select>
        <select className={input} value={f.plan_code} onChange={(e) => setF({ ...f, plan_code: e.target.value })} aria-label="Plan">{plans.map((p) => <option key={p}>{p}</option>)}</select>
        <input className={input} placeholder="Owner username" value={f.owner_username} onChange={(e) => setF({ ...f, owner_username: e.target.value })} required aria-label="Owner username" />
        <input className={input} type="password" placeholder="Owner password (8+)" minLength={8} value={f.owner_password} onChange={(e) => setF({ ...f, owner_password: e.target.value })} required aria-label="Owner password" />
        <input className={input} placeholder="Country (TZ)" maxLength={2} value={f.country} onChange={(e) => setF({ ...f, country: e.target.value.toUpperCase() })} required aria-label="Country code" />
        <input className={input} placeholder="Currency (TZS)" maxLength={3} value={f.currency} onChange={(e) => setF({ ...f, currency: e.target.value.toUpperCase() })} required aria-label="Currency code" />
        <input className={input} placeholder="Timezone" value={f.timezone} onChange={(e) => setF({ ...f, timezone: e.target.value })} required aria-label="Timezone" />
        <button disabled={create.isPending} className="rounded bg-teal-700 px-3 py-1 text-white disabled:opacity-50">Create</button>
      </div>
      {create.isError && <p role="alert" className="mt-2 text-sm text-red-600">{create.error.message}</p>}
    </form>
  );
}

function TenantRow({ t, plans, onDone }: { t: Tenant; plans: string[]; onDone: () => void }) {
  const startSupport = useAuth((s) => s.startSupport);
  const [open, setOpen] = useState<null | "ai" | "support">(null);
  const [credits, setCredits] = useState("");
  const [sup, setSup] = useState({ reason: "", ticket: "", minutes: 30, write: false, confirm: false });
  const act = useMutation({ mutationFn: (fn: () => Promise<unknown>) => fn(), onSuccess: onDone });
  const suspended = t.status !== "ACTIVE";

  const support = useMutation({
    mutationFn: () => must(client.POST("/api/v1/admin/impersonations", { body: { tenant_id: t.id, reason: sup.reason, ticket_ref: sup.ticket, minutes: sup.minutes, write: sup.write } })),
    onSuccess: (r) => { startSupport(r.access_token); navigate("/pos"); },
  });

  return (
    <>
      <tr className="border-t align-top">
        <td className="p-2"><b>{t.name}</b><div className="text-xs text-slate-500">{t.slug}</div></td>
        <td>{t.business_type}</td>
        <td>
          <select aria-label={`Plan for ${t.name}`} className={input} value={t.plan ?? ""} onChange={(e) => act.mutate(() => must(client.POST("/api/v1/admin/tenants/{tenant_id}/plan", { params: { path: { tenant_id: t.id } }, body: { plan_code: e.target.value } })))}>
            {plans.map((p) => <option key={p}>{p}</option>)}
          </select>
        </td>
        <td className={suspended ? "text-red-700" : "text-emerald-700"}>{t.status}</td>
        <td>{t.ai_enabled ? "on" : "off"}</td>
        <td>{t.last_sync ? new Date(t.last_sync + "Z").toLocaleString() : "never"}</td>
        <td className="space-x-1 p-2">
          <button className="rounded border px-2" onClick={() => act.mutate(() => must(client.POST("/api/v1/admin/tenants/{tenant_id}/status", { params: { path: { tenant_id: t.id } }, body: { status: suspended ? "ACTIVE" : "SUSPENDED" } })))}>{suspended ? "Reactivate" : "Suspend"}</button>
          <button className="rounded border px-2" onClick={() => setOpen(open === "ai" ? null : "ai")}>AI quota</button>
          <button className="rounded border px-2" onClick={() => setOpen(open === "support" ? null : "support")}>Support access</button>
        </td>
      </tr>
      {open === "ai" && (
        <tr className="bg-slate-50"><td colSpan={7} className="space-x-2 p-2">
          <input className={`${input} w-32`} inputMode="numeric" placeholder="Monthly credits" value={credits} onChange={(e) => setCredits(e.target.value)} aria-label="Monthly AI credits" />
          <button className="rounded bg-teal-700 px-2 text-white" onClick={() => act.mutate(() => must(client.POST("/api/v1/admin/tenants/{tenant_id}/ai-quota", { params: { path: { tenant_id: t.id } }, body: { credits_limit: credits ? Number(credits) : null } })))}>Set limit</button>
          <button className="rounded border px-2" onClick={() => act.mutate(() => must(client.POST("/api/v1/admin/tenants/{tenant_id}/ai-quota", { params: { path: { tenant_id: t.id } }, body: { ai_enabled: !t.ai_enabled } })))}>{t.ai_enabled ? "Switch AI off (kill switch)" : "Switch AI on"}</button>
        </td></tr>
      )}
      {open === "support" && (
        <tr className="bg-slate-50"><td colSpan={7} className="space-y-2 p-2">
          <p className="text-xs text-slate-600">You can see a business's data only through an audited, time-boxed support session (read-only unless you allow changes).</p>
          <div className="flex flex-wrap gap-2">
            <input className={`${input} w-72`} placeholder="Reason (10+ characters)" value={sup.reason} onChange={(e) => setSup({ ...sup, reason: e.target.value })} aria-label="Reason" />
            <input className={`${input} w-32`} placeholder="Ticket ref" value={sup.ticket} onChange={(e) => setSup({ ...sup, ticket: e.target.value })} aria-label="Ticket reference" />
            <input className={`${input} w-20`} type="number" min={1} max={60} value={sup.minutes} onChange={(e) => setSup({ ...sup, minutes: Number(e.target.value) })} aria-label="Minutes (max 60)" />
            <label className="flex items-center gap-1 text-sm"><input type="checkbox" checked={sup.write} onChange={(e) => setSup({ ...sup, write: e.target.checked, confirm: false })} />Allow changes</label>
            {sup.write && <label className="flex items-center gap-1 text-sm text-red-700"><input type="checkbox" checked={sup.confirm} onChange={(e) => setSup({ ...sup, confirm: e.target.checked })} />I understand every change is logged against this ticket</label>}
            <button className="rounded bg-red-700 px-3 text-white disabled:opacity-40" disabled={sup.reason.length < 10 || !sup.ticket || (sup.write && !sup.confirm) || support.isPending} onClick={() => support.mutate()}>Start session</button>
          </div>
          {support.isError && <p role="alert" className="text-sm text-red-600">{support.error.message}</p>}
        </td></tr>
      )}
      {act.isError && <tr><td colSpan={7} role="alert" className="p-2 text-sm text-red-600">{act.error.message}</td></tr>}
    </>
  );
}
