// Offline store (Dexie / IndexedDB): the whole branch catalogue plus the outbox of sales waiting to upload.
import Dexie, { type Table } from "dexie";
import type { components } from "../api-types";

type S = components["schemas"];
export type Pull = S["PullOut"];
export type SalePayload = S["SalePayload"];
export type Variant = S["PullVariant"];

export interface OutboxRec {
  clientReceiptId: string;
  createdAt: number;
  payload: SalePayload;
  attempts: number;
  rejected?: boolean; // the server refused it: shown in a "needs attention" tray, NEVER silently dropped
  error?: string;
}

export interface SaleRec {
  clientReceiptId: string;
  receiptNumber: string;
  createdAt: number;
  total: string;
  itemCount: number;
  status: "PENDING" | "SYNCED" | "REJECTED";
  serverTotal?: string;
  flags?: string[];
}

export interface StockRec { key: string; variantId: number; batchId: number; onHand: string }

export class PosDb extends Dexie {
  variants!: Table<Variant, number>;
  stock!: Table<StockRec, string>;
  variantUoms!: Table<S["PullVariantUom"] & { key: string }, string>;
  taxClasses!: Table<S["PullTax"], number>;
  uoms!: Table<S["PullUom"], number>;
  customers!: Table<S["PullCustomer"], number>;
  staff!: Table<S["PullStaff"], number>;
  diningTables!: Table<S["PullTable"], number>;
  outbox!: Table<OutboxRec, string>;
  sales!: Table<SaleRec, string>;
  meta!: Table<{ key: string; value: unknown }, string>;

  constructor(name = "omnibiz-pos") {
    super(name);
    this.version(1).stores({
      variants: "id, barcode, sku, name",
      stock: "key, variantId",
      variantUoms: "key, variantId, barcode",
      taxClasses: "id",
      uoms: "id",
      customers: "id, name, phone",
      staff: "id, username",
      diningTables: "id",
      outbox: "clientReceiptId, createdAt",
      sales: "clientReceiptId, createdAt",
      meta: "key",
    });
  }
}

/** One IndexedDB per business AND branch: another login on the same device can never see, or upload, this one's data. */
export const dbNameFor = (tenantId: number | null | undefined, branchId: number | null | undefined) =>
  `omnibiz-t${tenantId ?? 0}-b${branchId ?? 0}`;

/** Live binding: modules read `db` at call time, so rebinding on sign-in switches every consumer at once. */
export let db = new PosDb(dbNameFor(0, 0));

/**
 * Before per-business databases there was one shared "omnibiz-pos" holding whichever business signed in last.
 * Remove it once nothing in it is unsent; shortcut: a legacy database that still holds unsent sales is left alone
 * (we cannot tell which business they belong to), upgrade by hand if one ever shows up.
 */
export async function purgeLegacyDb(): Promise<void> {
  if (!(await Dexie.exists("omnibiz-pos"))) return;
  const old = new PosDb("omnibiz-pos");
  if ((await old.outbox.count()) === 0) await old.delete();
  else old.close();
}

export function bindDb(tenantId: number | null | undefined, branchId: number | null | undefined): PosDb {
  const name = dbNameFor(tenantId, branchId);
  if (db.name !== name) {
    db.close();
    db = new PosDb(name);
    void purgeLegacyDb().catch(() => undefined);
  }
  return db;
}

/**
 * Sign-out: wipe everything personal (customers, staff PIN hashes, catalogue, stock) but KEEP sales that have not
 * reached the server yet. Dropping those would lose real takings; they stay in this business's own database and
 * upload at its next sign-in.
 */
export async function scrub(d: PosDb): Promise<void> {
  await d.transaction("rw", [d.variants, d.stock, d.variantUoms, d.taxClasses, d.uoms, d.customers, d.staff, d.diningTables, d.meta], async () => {
    await Promise.all([d.variants.clear(), d.stock.clear(), d.variantUoms.clear(), d.taxClasses.clear(), d.uoms.clear(),
      d.customers.clear(), d.staff.clear(), d.diningTables.clear(), d.meta.where("key").equals("pull").delete()]);
  });
  if ((await d.outbox.count()) === 0) await d.delete(); // nothing to protect: remove the whole database
}
