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

export const db = new PosDb();
