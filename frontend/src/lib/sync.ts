// Offline checkout and the outbox sync (CLAUDE.md section 6). Nothing here may `await fetch` on the checkout path.
import type { components } from "../api-types";
import { computeTotals, settle, type CartLine, type Tender } from "./cart";
import type { Pull, PosDb, SalePayload, SaleRec } from "./db";
import { fmt, parse, mul, ZERO } from "./money";

type S = components["schemas"];

export interface CheckoutInput {
  branchId: number;
  deviceId: number | string;
  lines: CartLine[];
  tenders: Tender[];
  orderDiscount?: bigint;
  customerId?: number | null;
  orderType?: "COUNTER" | "DINE_IN" | "TAKEAWAY" | "DELIVERY";
  tableId?: number | null;
  now?: Date;
}

/** A till with no server-registered device still needs a receipt-number prefix no other till shares: a stable random tag. */
export async function deviceTag(db: PosDb, serverDeviceId: number | null | undefined): Promise<string> {
  if (serverDeviceId) return String(serverDeviceId);
  const have = (await db.meta.get("deviceTag"))?.value as string | undefined;
  if (have) return have;
  const tag = `W${crypto.randomUUID().replace(/-/g, "").slice(0, 5).toUpperCase()}`;
  await db.meta.put({ key: "deviceTag", value: tag });
  return tag;
}

const stockKey = (variantId: number, batchId: number) => `${variantId}:${batchId}`;

/** Take `baseQty` off the local stock projection (earliest batch rows first, remainder from the unbatched row). */
async function decrementStock(db: PosDb, variantId: number, baseQty: bigint): Promise<void> {
  const rows = (await db.stock.where("variantId").equals(variantId).toArray()).sort((a, b) => a.batchId - b.batchId);
  let left = baseQty;
  for (const r of rows.filter((x) => x.batchId !== 0)) {
    const have = parse(r.onHand);
    if (left <= 0n || have <= 0n) continue;
    const take = have < left ? have : left;
    await db.stock.put({ ...r, onHand: fmt(have - take) });
    left -= take;
  }
  if (left > 0n) {
    const base = rows.find((x) => x.batchId === 0);
    const have = base ? parse(base.onHand) : ZERO;
    await db.stock.put({ key: stockKey(variantId, 0), variantId, batchId: 0, onHand: fmt(have - left) }); // may go negative: flagged server-side
  }
}

/**
 * Complete a sale with the network unplugged. ONE Dexie transaction writes the sale, the outbox row, the next
 * receipt sequence number and the stock decrement, so a crash can never leave a half-recorded sale (spec 8.2).
 * Throws (and writes nothing) when the tenders do not cover the total.
 */
export async function checkout(db: PosDb, input: CheckoutInput): Promise<SaleRec> {
  const totals = computeTotals(input.lines, input.orderDiscount ?? ZERO);
  const s = settle(totals.total, input.tenders);
  if (!s.ok) throw new Error(s.error);
  const now = input.now ?? new Date();

  return db.transaction("rw", [db.meta, db.outbox, db.sales, db.stock], async () => {
    const seq = (((await db.meta.get("seq"))?.value as number | undefined) ?? 0) + 1;
    await db.meta.put({ key: "seq", value: seq });
    const receiptNumber = `${input.branchId}-${input.deviceId}-${String(seq).padStart(6, "0")}`;
    const clientReceiptId = crypto.randomUUID();
    const payload: SalePayload = {
      client_receipt_id: clientReceiptId,
      receipt_number: receiptNumber,
      client_created_at: now.toISOString().slice(0, 19), // naive UTC, as the API expects
      order_discount: fmt(input.orderDiscount ?? ZERO),
      customer_id: input.customerId ?? null,
      order_type: input.orderType ?? "COUNTER",
      table_id: input.tableId ?? null,
      claimed_total: fmt(totals.total),
      lines: input.lines.map((l) => ({
        variant_id: l.variantId, uom_id: l.uomId, quantity: fmt(l.qty), unit_price: fmt(l.unitPrice),
        line_discount: fmt(l.lineDiscount), seat_no: l.seatNo ?? null, course_no: l.courseNo ?? null,
        staff_id: l.staffId ?? null, prescription_id: l.prescriptionId ?? null, modifiers: [],
      })),
      payments: input.tenders.map((t) => ({
        method: t.method, amount: fmt(t.amount), reference: t.reference ?? null, provider: t.provider ?? null,
        status: t.pending ? "PENDING" : "CAPTURED", client_uuid: crypto.randomUUID(),
      })),
    };
    await db.outbox.add({ clientReceiptId, createdAt: now.getTime(), payload, attempts: 0 });
    const rec: SaleRec = {
      clientReceiptId, receiptNumber, createdAt: now.getTime(), total: fmt(totals.total),
      itemCount: input.lines.length, status: "PENDING",
    };
    await db.sales.add(rec);
    for (const l of input.lines) await decrementStock(db, l.variantId, mul(l.qty, l.factor));
    return rec;
  });
}

// ------------------------------------------------------------------------------------------ upload

export interface SyncApi {
  postSales(body: S["SyncRequest"]): Promise<S["SyncResponse"]>;
}
export interface FlushResult { sent: number; created: number; duplicates: number; rejected: number }

/** Upload up to 50 queued sales. CREATED and DUPLICATE both mean "the server has it": the outbox row is removed. */
export async function flushOutbox(db: PosDb, api: SyncApi): Promise<FlushResult> {
  const batch = (await db.outbox.orderBy("createdAt").filter((r) => !r.rejected).limit(50).toArray());
  const out: FlushResult = { sent: batch.length, created: 0, duplicates: 0, rejected: 0 };
  if (batch.length === 0) return out;
  const res = await api.postSales({ batch_uuid: crypto.randomUUID(), sales: batch.map((b) => b.payload) });
  await db.transaction("rw", [db.outbox, db.sales], async () => {
    for (const r of res.results) {
      const id = r.client_receipt_id;
      if (r.status === "REJECTED") {
        out.rejected++;
        await db.outbox.update(id, { rejected: true, error: r.error ?? "Rejected", attempts: (batch.find((b) => b.clientReceiptId === id)?.attempts ?? 0) + 1 });
        await db.sales.update(id, { status: "REJECTED" });
      } else {
        if (r.status === "CREATED") out.created++;
        else out.duplicates++;
        await db.outbox.delete(id);
        await db.sales.update(id, { status: "SYNCED", serverTotal: r.server_total ?? undefined, flags: r.flags });
      }
    }
  });
  return out;
}

/** Replace the local catalogue with the server's, then re-apply sales that have not reached the server yet. */
export async function applyPull(db: PosDb, pull: Pull): Promise<void> {
  await db.transaction("rw", [db.variants, db.stock, db.variantUoms, db.taxClasses, db.uoms, db.customers, db.staff, db.diningTables, db.outbox, db.meta], async () => {
    await Promise.all([db.variants.clear(), db.stock.clear(), db.variantUoms.clear(), db.taxClasses.clear(), db.uoms.clear(),
      db.customers.clear(), db.staff.clear(), db.diningTables.clear()]);
    await db.variants.bulkPut(pull.variants);
    await db.stock.bulkPut(pull.stock.map((s) => ({ key: stockKey(s.variant_id, s.batch_id), variantId: s.variant_id, batchId: s.batch_id, onHand: s.on_hand })));
    await db.variantUoms.bulkPut(pull.variant_uoms.map((u) => ({ ...u, key: `${u.variant_id}:${u.uom_id}` })));
    await db.taxClasses.bulkPut(pull.tax_classes);
    await db.uoms.bulkPut(pull.uoms);
    await db.customers.bulkPut(pull.customers);
    await db.staff.bulkPut(pull.staff);
    await db.diningTables.bulkPut(pull.tables);
    await db.meta.put({ key: "pull", value: { cursor: pull.cursor, modules: pull.modules, identity: pull.identity } });
    // The server's stock excludes sales still waiting in the outbox: take them off again so the till never oversells.
    for (const o of await db.outbox.toArray()) {
      for (const l of o.payload.lines) {
        const factor = l.uom_id ? (await db.variantUoms.get(`${l.variant_id}:${l.uom_id}`))?.factor : undefined;
        await decrementStock(db, l.variant_id, mul(parse(String(l.quantity)), factor ? parse(factor) : 10_000n));
      }
    }
  });
}

export interface WorkerState { online: boolean; lastError?: string }

/** Background uploader: on a timer and whenever the browser says it is back online; exponential backoff with jitter. */
export function startSyncWorker(db: PosDb, api: SyncApi, onState: (s: WorkerState) => void): () => void {
  let stopped = false;
  let failures = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const tick = async () => {
    if (stopped) return;
    try {
      let r: FlushResult;
      do r = await flushOutbox(db, api); while (r.sent === 50);
      failures = 0;
      onState({ online: true });
    } catch (e) {
      failures++;
      onState({ online: false, lastError: e instanceof Error ? e.message : String(e) });
    }
    const wait = Math.min(60_000, 5_000 * 2 ** Math.min(failures, 4)) * (0.75 + Math.random() * 0.5);
    timer = setTimeout(tick, failures ? wait : 15_000);
  };
  const kick = () => { clearTimeout(timer); void tick(); };
  if (typeof window !== "undefined") window.addEventListener("online", kick);
  void tick();
  return () => { stopped = true; clearTimeout(timer); if (typeof window !== "undefined") window.removeEventListener("online", kick); };
}
