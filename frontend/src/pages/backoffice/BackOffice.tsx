import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { client, must, signOut } from "../../lib/api";
import { display, parse } from "../../lib/money";
import { navigate, useClaims } from "../../lib/store";

// Back office: online-only, read-only reports. Every amount arrives as a decimal string and is shown through
// parse()/display() (bigint), never Number(): the same money rules as the register.
const TABS = ["Sales", "Stock", "Books", "Credit"] as const;
type Tab = (typeof TABS)[number];
const PERIODS = ["today", "yesterday", "this_week", "last_week", "this_month", "last_month"] as const;
const money = (s: string) => display(parse(s));
const th = "p-2 text-xs uppercase text-slate-500";

export function BackOffice() {
  const [tab, setTab] = useState<Tab>("Sales");
  const claims = useClaims();
  return (
    <div className="mx-auto max-w-6xl space-y-4 p-4">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Back office <span className="text-sm font-normal text-slate-500">{claims?.role}</span></h1>
        <div className="flex gap-2">
          <button className="rounded border px-3 py-1" onClick={() => navigate("/pos")}>Register</button>
          <button className="rounded border px-3 py-1" onClick={() => void signOut()}>Sign out</button>
        </div>
      </header>
      <nav className="flex gap-1 border-b" aria-label="Back office sections">
        {TABS.map((t) => (
          <button key={t} onClick={() => setTab(t)} aria-current={tab === t}
            className={`px-4 py-2 text-sm ${tab === t ? "border-b-2 border-slate-900 font-semibold" : "text-slate-500"}`}>{t}</button>
        ))}
      </nav>
      {tab === "Sales" && <Sales />}
      {tab === "Stock" && <Stock />}
      {tab === "Books" && <Books />}
      {tab === "Credit" && <Credit />}
    </div>
  );
}

/** Shared loading/error wrapper. A 403 (role or plan without this report) is shown as the server's own message. */
function Panel({ q, children }: { q: { isLoading: boolean; error: Error | null }; children: ReactNode }) {
  if (q.isLoading) return <p className="text-slate-500">Loading...</p>;
  if (q.error) return <p role="alert" className="rounded bg-amber-50 p-3 text-amber-900">{q.error.message}</p>;
  return <>{children}</>;
}

const Card = ({ k, v, warn }: { k: string; v: ReactNode; warn?: boolean }) => (
  <div className={`rounded p-3 shadow-sm ${warn ? "bg-red-50 text-red-800" : "bg-white"}`}>
    <div className="text-xs text-slate-500">{k}</div><div className="text-lg font-semibold">{v}</div>
  </div>
);

const Table = ({ head, empty, rows }: { head: string[]; empty: string; rows: ReactNode[][] }) => (
  <div className="overflow-x-auto rounded bg-white shadow-sm">
    <table className="w-full text-left text-sm">
      <thead className="bg-slate-50"><tr>{head.map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={i} className="border-t">{r.map((c, j) => <td key={j} className="p-2">{c}</td>)}</tr>)}</tbody>
    </table>
    {rows.length === 0 && <p className="p-3 text-slate-500">{empty}</p>}
  </div>
);

function Sales() {
  const [period, setPeriod] = useState<(typeof PERIODS)[number]>("today");
  const sales = useQuery({ queryKey: ["bo-sales", period], queryFn: () => must(client.GET("/api/v1/reports/sales", { params: { query: { period, group_by: "payment_method" } } })) });
  const top = useQuery({ queryKey: ["bo-top", period], queryFn: () => must(client.GET("/api/v1/reports/top-products", { params: { query: { period, limit: 10 } } })) });
  const t = sales.data?.totals;
  return (
    <div className="space-y-4">
      <select aria-label="Period" className="rounded border px-2 py-1" value={period} onChange={(e) => setPeriod(e.target.value as typeof period)}>
        {PERIODS.map((p) => <option key={p} value={p}>{p.replace("_", " ")}</option>)}
      </select>
      <Panel q={sales}>
        {t && (
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Card k="Sales" v={t.sales_count} /><Card k="Revenue" v={money(t.revenue)} /><Card k="Tax" v={money(t.tax)} />
            {t.gross_profit != null && <Card k="Gross profit" v={`${money(t.gross_profit)} (${Number(t.margin_pct).toFixed(1)}%)`} />}
          </div>
        )}
        <h2 className="mt-4 font-semibold">By payment method</h2>
        <Table head={["Method", "Sales", "Revenue"]} empty="No sales in this period"
          rows={(sales.data?.groups ?? []).map((g) => [g.key ?? "-", g.sales_count, money(g.revenue)])} />
      </Panel>
      <h2 className="font-semibold">Top products</h2>
      <Panel q={top}>
        <Table head={["Product", "Qty", "Net revenue"]} empty="No sales in this period"
          rows={(top.data ?? []).map((p) => [p.name ?? "-", display(parse(p.quantity), 2), money(p.revenue)])} />
      </Panel>
    </div>
  );
}

function Stock() {
  const [days, setDays] = useState(30);
  const low = useQuery({ queryKey: ["bo-low"], queryFn: () => must(client.GET("/api/v1/reports/low-stock")) });
  const exp = useQuery({ queryKey: ["bo-exp", days], queryFn: () => must(client.GET("/api/v1/reports/expiry", { params: { query: { within_days: days } } })) });
  const val = useQuery({ queryKey: ["bo-val"], queryFn: () => must(client.GET("/api/v1/reports/stock-valuation")) });
  return (
    <div className="space-y-4">
      <Panel q={val}>
        {val.data && (
          <div className="grid grid-cols-3 gap-3">
            <Card k="Stock valuation" v={money(val.data.stock_valuation)} /><Card k="Inventory account" v={money(val.data.inventory_asset_account)} />
            <Card k="Reconciled" v={val.data.reconciled ? "Yes" : "NO: investigate"} warn={!val.data.reconciled} />
          </div>
        )}
      </Panel>
      <h2 className="font-semibold">Low stock</h2>
      <Panel q={low}>
        <Table head={["Product", "On hand", "Reorder at", "Days of cover"]} empty="Nothing is below its reorder level"
          rows={(low.data ?? []).map((r) => [r.name, display(parse(r.on_hand), 2), display(parse(r.reorder_level), 2), r.days_of_cover ? Number(r.days_of_cover).toFixed(1) : "-"])} />
      </Panel>
      <div className="flex items-center gap-2">
        <h2 className="font-semibold">Expiring within</h2>
        <select aria-label="Expiry window" className="rounded border px-2 py-1" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          {[30, 60, 90].map((d) => <option key={d} value={d}>{d} days</option>)}
        </select>
      </div>
      <Panel q={exp}>
        <Table head={["Product", "Batch", "Expires", "Days left", "On hand", "Cost value", "Action"]} empty="No batches expiring in this window"
          rows={(exp.data ?? []).map((r) => [r.product, r.batch_number ?? "-", r.expiry_date, r.days_left, display(parse(r.on_hand), 2), money(r.cost_value), r.suggested_action])} />
      </Panel>
    </div>
  );
}

function Books() {
  const tb = useQuery({ queryKey: ["bo-tb"], queryFn: () => must(client.GET("/api/v1/reports/trial-balance")) });
  return (
    <Panel q={tb}>
      {tb.data && (
        <div className="space-y-4">
          <div className="grid grid-cols-3 gap-3">
            <Card k="Debits" v={money(tb.data.debit)} /><Card k="Credits" v={money(tb.data.credit)} />
            <Card k="Books" v={parse(tb.data.difference) === 0n ? "Balanced" : `OUT OF BALANCE by ${money(tb.data.difference)}`} warn={parse(tb.data.difference) !== 0n} />
          </div>
          <Table head={["Account", "Balance"]} empty="No postings yet"
            rows={Object.entries(tb.data.balances).sort(([a], [b]) => a.localeCompare(b)).filter(([, v]) => parse(v) !== 0n).map(([code, v]) => [code, money(v)])} />
        </div>
      )}
    </Panel>
  );
}

function Credit() {
  const [open, setOpen] = useState<number | null>(null);
  const bal = useQuery({ queryKey: ["bo-credit"], queryFn: () => must(client.GET("/api/v1/reports/customer-balances")) });
  return (
    <div className="space-y-4">
      <Panel q={bal}>
        <Table head={["Customer", "Owes", "Limit", "Oldest", "Ageing", ""]} empty="No customer owes anything"
          rows={(bal.data ?? []).map((r) => [r.name, money(r.balance), money(r.credit_limit), `${r.oldest_entry_days} d`, r.aging_bucket,
            <button key="s" className="rounded border px-2 py-0.5" onClick={() => setOpen(open === r.customer_id ? null : r.customer_id)}>Statement</button>])} />
      </Panel>
      {open !== null && <Statement id={open} />}
    </div>
  );
}

function Statement({ id }: { id: number }) {
  const st = useQuery({ queryKey: ["bo-statement", id], queryFn: () => must(client.GET("/api/v1/customers/{customer_id}/statement", { params: { path: { customer_id: id } } })) });
  return (
    <Panel q={st}>
      {st.data && (
        <Table head={["Date", "Type", "Reference", "Amount", "Balance"]} empty="No entries"
          rows={st.data.lines.map((l) => [l.date.slice(0, 10), l.type, l.reference ?? (l.sale_id ? `Sale #${l.sale_id}` : "-"), money(l.amount), money(l.balance)])} />
      )}
    </Panel>
  );
}
