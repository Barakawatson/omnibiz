import { useLiveQuery } from "dexie-react-hooks";
import { useEffect, useMemo, useRef, useState } from "react";
import { apiError, client, endSupportSession, pullNow, signOut, syncApi } from "../../lib/api";
import { computeTotals, priceFor, settle, type CartLine, type Tender } from "../../lib/cart";
import { db, type Variant } from "../../lib/db";
import { display, fmt, parse, ZERO } from "../../lib/money";
import { navigate, useClaims } from "../../lib/store";
import { checkout, deviceTag, flushOutbox, startSyncWorker } from "../../lib/sync";
import { AiDrawer } from "./AiDrawer";
import { chooseLayout } from "./layouts";

const amountOf = (s: string): bigint => { try { return s.trim() ? parse(s) : ZERO; } catch { return ZERO; } };

// Roles whose permissions include at least one back-office report; the server still enforces each report.
const BACK_OFFICE_ROLES = new Set(["OWNER", "MANAGER", "ACCOUNTANT", "STOREKEEPER"]);

export function Pos() {
  const claims = useClaims();
  const [online, setOnline] = useState(navigator.onLine);
  const [syncError, setSyncError] = useState<string | undefined>();
  const [aiOpen, setAiOpen] = useState(false);
  const [q, setQ] = useState("");
  const [cart, setCart] = useState<CartLine[]>([]);
  const [msg, setMsg] = useState("");
  const [cash, setCash] = useState("");
  const [mobile, setMobile] = useState("");
  const [mobileRef, setMobileRef] = useState("");
  const [account, setAccount] = useState("");
  const [discount, setDiscount] = useState("");
  const [tableId, setTableId] = useState<number | null>(null);
  const [customerId, setCustomerId] = useState<number | null>(null);
  const [staffId, setStaffId] = useState<number | null>(null);
  const [rx, setRx] = useState({ patient: "", prescriber: "", number: "" });
  const search = useRef<HTMLInputElement>(null);

  const meta = useLiveQuery(() => db.meta.get("pull"), []);
  const pulled = meta?.value as { modules: string[]; identity: { branch_id: number; device_id: number } } | undefined;
  const layout = useMemo(() => chooseLayout(pulled?.modules ?? []), [pulled]);
  const pending = useLiveQuery(() => db.outbox.count(), [], 0);
  const taxes = useLiveQuery(() => db.taxClasses.toArray(), [], []);
  const customers = useLiveQuery(() => db.customers.orderBy("name").toArray(), [], []);
  const tables = useLiveQuery(() => db.diningTables.toArray(), [], []);
  const staff = useLiveQuery(() => db.staff.where("role").equals("STYLIST").toArray().catch(() => []), [], []);
  const recent = useLiveQuery(() => db.sales.orderBy("createdAt").reverse().limit(6).toArray(), [], []);
  const rejected = useLiveQuery(() => db.outbox.filter((o) => !!o.rejected).toArray(), [], []);
  const results = useLiveQuery(async () => {
    const t = q.trim().toLowerCase();
    return db.variants.filter((v) => !t || (v.name ?? "").toLowerCase().includes(t) || (v.sku ?? "").toLowerCase().includes(t)).limit(30).toArray();
  }, [q], []);

  // Sync: pull the catalogue when online, push the outbox in the background. The register itself never waits on either.
  useEffect(() => {
    const stop = startSyncWorker(db, syncApi, (s) => { setOnline(s.online); setSyncError(s.lastError); });
    pullNow().catch(() => undefined);
    const off = () => setOnline(false);
    window.addEventListener("offline", off);
    return () => { stop(); window.removeEventListener("offline", off); };
  }, []);

  const taxFor = (v: Variant) => {
    const t = taxes.find((x) => x.id === v.tax_class_id);
    return { rate: t ? parse(t.rate) : ZERO, inclusive: t?.inclusive ?? true };
  };

  async function add(v: Variant, uomId: number | null = null, factor = 10_000n, qty = 10_000n) {
    const key = `${v.id}:${uomId ?? 0}`;
    const { rate, inclusive } = taxFor(v);
    setCart((c) => {
      const hit = c.find((l) => l.key === key && !l.seatNo);
      if (hit) return c.map((l) => (l === hit ? { ...l, qty: l.qty + qty } : l));
      return [...c, { key, variantId: v.id, name: v.name ?? v.sku ?? `#${v.id}`, uomId, factor, qty,
        unitPrice: priceFor(v.price, v.promo_price, v.promo_active, factor), lineDiscount: ZERO, taxRate: rate, taxInclusive: inclusive,
        staffId: layout.staff ? staffId ?? undefined : undefined }];
    });
  }

  async function scan(e: React.SyntheticEvent) {
    e.preventDefault();
    const code = q.trim();
    if (!code) return;
    const uom = await db.variantUoms.where("barcode").equals(code).first();
    const v = uom ? await db.variants.get(uom.variant_id) : (await db.variants.where("barcode").equals(code).first()) ?? (await db.variants.where("sku").equals(code).first());
    if (!v) return setMsg(`No product matches "${code}"`);
    await add(v, uom?.uom_id ?? null, uom ? parse(uom.factor) : 10_000n);
    setQ(""); setMsg("");
  }

  const totals = computeTotals(cart, amountOf(discount));
  const tenders: Tender[] = [
    ...(amountOf(cash) > 0n ? [{ method: "CASH" as const, amount: amountOf(cash) }] : []),
    ...(amountOf(mobile) > 0n ? [{ method: "MOBILE_MONEY" as const, amount: amountOf(mobile), reference: mobileRef || undefined, provider: "MPESA", pending: !online }] : []),
    ...(amountOf(account) > 0n ? [{ method: "ON_ACCOUNT" as const, amount: amountOf(account) }] : []),
  ];
  const s = settle(totals.total, tenders);

  async function pay() {
    if (!s.ok || !pulled) return setMsg(s.ok ? "Catalogue not loaded yet" : s.error);
    let lines = cart;
    const needsRx = layout.rx && cart.some((l) => { const v = results.find((r) => r.id === l.variantId); return v?.requires_prescription || v?.is_controlled; });
    if (needsRx) {
      if (!online) return setMsg("A prescription must be recorded online. Reconnect, or remove the prescription-only items.");
      if (!rx.patient || !rx.prescriber) return setMsg("Enter the patient and prescriber for prescription-only items");
      const { data, error } = await client.POST("/api/v1/pharmacy/prescriptions", { body: { patient_name: rx.patient, prescriber_name: rx.prescriber, rx_number: rx.number || null } });
      if (!data) return setMsg(apiError(error));
      const rxId = (data as { id: number }).id;
      lines = cart.map((l) => { const v = results.find((r) => r.id === l.variantId); return v?.requires_prescription || v?.is_controlled ? { ...l, prescriptionId: rxId } : l; });
    }
    try {
      const rec = await checkout(db, { branchId: pulled.identity.branch_id, deviceId: await deviceTag(db, pulled.identity.device_id), lines, tenders,
        orderDiscount: amountOf(discount), customerId, tableId, orderType: layout.table ? "DINE_IN" : "COUNTER" });
      setMsg(`Sale ${rec.receiptNumber} saved${online ? "" : " (offline: it will upload when you reconnect)"}`);
      void flushOutbox(db, syncApi).catch(() => undefined); // best effort, AFTER the sale is safely stored
      setCart([]); setCash(""); setMobile(""); setMobileRef(""); setAccount(""); setDiscount("");
      search.current?.focus();
    } catch (e) { setMsg(e instanceof Error ? e.message : "Could not save the sale"); }
  }

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "F2") { e.preventDefault(); search.current?.focus(); }
      if (e.key === "F9") { e.preventDefault(); void pay(); }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });

  const money = (m: bigint) => display(m);
  const box = "rounded border border-slate-300 px-2 py-1";
  return (
    <div className="flex min-h-screen flex-col">
      {claims?.act && (
        <div className="flex items-center justify-between bg-red-700 px-4 py-1 text-sm text-white" role="status">
          Support session ({claims.act.mode.toLowerCase()}): you are viewing this business as the platform team.
          <button className="underline" onClick={() => void endSupportSession()}>End session</button>
        </div>
      )}
      <header className="flex flex-wrap items-center gap-3 bg-teal-800 px-4 py-2 text-white">
        <b>{layout.title}</b>
        <span className={`rounded px-2 text-xs ${online ? "bg-emerald-600" : "bg-amber-500 text-black"}`}>{online ? "Online" : "Offline"}</span>
        <span className="text-xs" title="Sales waiting to upload">{pending} waiting to sync</span>
        <span className="ml-auto text-xs opacity-80">F2 search · F9 pay</span>
        {BACK_OFFICE_ROLES.has(claims?.role ?? "") && <button className="rounded bg-white/20 px-3 py-1" onClick={() => navigate("/app")}>Back office</button>}
        <button className="rounded bg-white/20 px-3 py-1" onClick={() => setAiOpen(true)}>AI Store Manager</button>
        <button className="rounded bg-white/20 px-3 py-1" onClick={() => void signOut()}>Sign out</button>
      </header>

      <main className="grid flex-1 gap-4 p-4 lg:grid-cols-[1fr_28rem]">
        <section>
          <form onSubmit={scan} className="mb-3 flex gap-2">
            <input ref={search} autoFocus value={q} onChange={(e) => setQ(e.target.value)} className={`${box} flex-1`} placeholder="Scan a barcode or type a name, then Enter" aria-label="Scan or search" />
          </form>
          {syncError && pending > 0 && (
            <p role="status" className="mb-3 rounded border border-amber-300 bg-amber-50 p-2 text-sm">
              {pending} sale(s) are saved on this till and waiting to upload ({syncError}). Nothing is lost; they upload automatically when the connection or sign-in recovers.
            </p>
          )}
          {msg && <p role="status" className="mb-3 rounded bg-white p-2 text-sm shadow-sm">{msg}</p>}
          {rejected.length > 0 && (
            <div role="alert" className="mb-3 rounded border border-red-300 bg-red-50 p-2 text-sm">
              <b>{rejected.length} sale(s) need attention</b> (the server refused them; they are kept, not lost):
              <ul className="list-disc pl-5">{rejected.map((r) => <li key={r.clientReceiptId}>{r.payload.receipt_number}: {r.error}</li>)}</ul>
            </div>
          )}
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
            {results.map((v) => (
              <button key={v.id} onClick={() => add(v)} className="rounded bg-white p-3 text-left shadow-sm hover:bg-teal-50">
                <div className="font-medium">{v.name}</div>
                <div className="text-sm text-slate-500">{money(priceFor(v.price, v.promo_price, v.promo_active, 10_000n))}</div>
                {(v.requires_prescription || v.is_controlled) && <span className="text-xs text-red-700">Rx</span>}
              </button>
            ))}
            {results.length === 0 && <p className="col-span-full text-slate-500">{pulled ? "No matching products" : "Loading the catalogue (needs one online visit first)..."}</p>}
          </div>
          <h3 className="mb-1 mt-6 font-semibold">Recent sales</h3>
          <ul className="space-y-1 text-sm">
            {recent.map((r) => (
              <li key={r.clientReceiptId} className="flex justify-between rounded bg-white px-2 py-1">
                <span>{r.receiptNumber}</span><span>{money(parse(r.total))}</span>
                <span className={r.status === "SYNCED" ? "text-emerald-700" : r.status === "REJECTED" ? "text-red-700" : "text-amber-700"}>{r.status.toLowerCase()}</span>
              </li>
            ))}
          </ul>
        </section>

        <section className="space-y-3 rounded-lg bg-white p-3 shadow">
          {layout.table && (
            <label className="block text-sm">Table
              <select className={`${box} w-full`} value={tableId ?? ""} onChange={(e) => setTableId(e.target.value ? Number(e.target.value) : null)}>
                <option value="">No table (counter)</option>
                {tables.map((t) => <option key={t.id} value={t.id}>{t.name} ({t.seats} seats, {t.status.toLowerCase()})</option>)}
              </select>
            </label>
          )}
          {(layout.customer || layout.key === "scan") && (
            <label className="block text-sm">Customer
              <select className={`${box} w-full`} value={customerId ?? ""} onChange={(e) => setCustomerId(e.target.value ? Number(e.target.value) : null)}>
                <option value="">Walk-in</option>
                {customers.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </label>
          )}
          {layout.staff && (
            <label className="block text-sm">Served by
              <select className={`${box} w-full`} value={staffId ?? ""} onChange={(e) => setStaffId(e.target.value ? Number(e.target.value) : null)}>
                <option value="">Select stylist</option>
                {staff.map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}
              </select>
            </label>
          )}
          {layout.rx && (
            <fieldset className="space-y-1 rounded border p-2 text-sm">
              <legend className="px-1">Prescription (needed for Rx items)</legend>
              <input className={`${box} w-full`} placeholder="Patient name" value={rx.patient} onChange={(e) => setRx({ ...rx, patient: e.target.value })} />
              <input className={`${box} w-full`} placeholder="Prescriber" value={rx.prescriber} onChange={(e) => setRx({ ...rx, prescriber: e.target.value })} />
              <input className={`${box} w-full`} placeholder="Rx number" value={rx.number} onChange={(e) => setRx({ ...rx, number: e.target.value })} />
            </fieldset>
          )}

          <ul className="divide-y">
            {cart.map((l) => (
              <CartRow key={l.key + (l.seatNo ?? "")} line={l} layout={layout} money={money}
                onChange={(n) => setCart((c) => c.map((x) => (x === l ? n : x)))} onRemove={() => setCart((c) => c.filter((x) => x !== l))} />
            ))}
            {cart.length === 0 && <li className="py-6 text-center text-slate-400">Cart is empty</li>}
          </ul>

          <div className="space-y-1 border-t pt-2 text-sm">
            <Row k="Subtotal" v={money(totals.subtotal)} />
            <label className="flex items-center justify-between">Discount<input className={`${box} w-28 text-right`} inputMode="decimal" value={discount} onChange={(e) => setDiscount(e.target.value)} /></label>
            <Row k="Tax included" v={money(totals.tax)} />
            <div className="flex justify-between text-xl font-bold"><span>Total</span><span>{money(totals.total)}</span></div>
          </div>

          <div className="grid grid-cols-2 gap-2 text-sm">
            <label>Cash<input className={`${box} w-full text-right`} inputMode="decimal" value={cash} onChange={(e) => setCash(e.target.value)} /></label>
            <label>Mobile money<input className={`${box} w-full text-right`} inputMode="decimal" value={mobile} onChange={(e) => setMobile(e.target.value)} /></label>
            <label className="col-span-2">M-Pesa confirmation code{!online && " (will be matched after sync)"}
              <input className={`${box} w-full`} value={mobileRef} onChange={(e) => setMobileRef(e.target.value)} /></label>
            {customerId && <label className="col-span-2">On account<input className={`${box} w-full text-right`} inputMode="decimal" value={account} onChange={(e) => setAccount(e.target.value)} /></label>}
          </div>
          <div className="flex gap-2">
            <button className="rounded border px-3 py-2 text-sm" onClick={() => setCash(fmt(totals.total))} disabled={cart.length === 0}>Exact cash</button>
            <button onClick={pay} disabled={cart.length === 0 || !s.ok} className="flex-1 rounded bg-teal-700 py-2 font-semibold text-white disabled:opacity-40">
              Pay {s.ok && s.change > 0n ? `(change ${money(s.change)})` : ""}
            </button>
          </div>
          {!s.ok && cart.length > 0 && <p className="text-xs text-slate-500">{s.error}</p>}
        </section>
      </main>
      {aiOpen && <AiDrawer online={online} onClose={() => setAiOpen(false)} />}
    </div>
  );
}

const Row = ({ k, v }: { k: string; v: string }) => <div className="flex justify-between"><span>{k}</span><span>{v}</span></div>;

function CartRow({ line, layout, money, onChange, onRemove }: {
  line: CartLine; layout: ReturnType<typeof chooseLayout>; money: (m: bigint) => string; onChange: (l: CartLine) => void; onRemove: () => void;
}) {
  const uoms = useLiveQuery(() => db.variantUoms.where("variantId").equals(line.variantId).toArray(), [line.variantId], []);
  const names = useLiveQuery(() => db.uoms.toArray(), [], []);
  const v = useLiveQuery(() => db.variants.get(line.variantId), [line.variantId]);
  const total = computeTotals([line]).total;
  return (
    <li className="space-y-1 py-2 text-sm">
      <div className="flex items-center justify-between">
        <span className="font-medium">{line.name}</span><span>{money(total)}</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <button aria-label="Fewer" className="rounded border px-2" onClick={() => line.qty > 10_000n ? onChange({ ...line, qty: line.qty - 10_000n }) : onRemove()}>−</button>
        <input aria-label="Quantity" className="w-20 rounded border px-1 text-center" defaultValue={fmt(line.qty).replace(/\.?0+$/, "")}
          key={String(line.qty)} onBlur={(e) => { const n = amountOf(e.target.value); if (n > 0n) onChange({ ...line, qty: n }); }} />
        <button aria-label="More" className="rounded border px-2" onClick={() => onChange({ ...line, qty: line.qty + 10_000n })}>+</button>
        {layout.uomPicker && uoms.length > 1 && v && (
          <select aria-label="Unit" className="rounded border px-1" value={line.uomId ?? ""} onChange={(e) => {
            const u = uoms.find((x) => x.uom_id === Number(e.target.value));
            const factor = u ? parse(u.factor) : 10_000n;
            onChange({ ...line, uomId: u?.uom_id ?? v.base_uom_id, factor, unitPrice: priceFor(v.price, v.promo_price, v.promo_active, factor) });
          }}>
            {uoms.map((u) => <option key={u.uom_id} value={u.uom_id}>{names.find((n) => n.id === u.uom_id)?.name ?? u.uom_id}{u.factor !== "1.000000" && u.factor !== "1" ? ` (x${parse(u.factor) / 10_000n})` : ""}</option>)}
          </select>
        )}
        {layout.table && (
          <>
            <input aria-label="Seat" className="w-14 rounded border px-1" placeholder="Seat" inputMode="numeric" onChange={(e) => onChange({ ...line, seatNo: e.target.value ? Number(e.target.value) : undefined })} />
            <input aria-label="Course" className="w-16 rounded border px-1" placeholder="Course" inputMode="numeric" onChange={(e) => onChange({ ...line, courseNo: e.target.value ? Number(e.target.value) : undefined })} />
          </>
        )}
        <button aria-label="Remove" className="ml-auto text-red-700" onClick={onRemove}>Remove</button>
      </div>
    </li>
  );
}
