import "fake-indexeddb/auto";
import { beforeEach, describe, expect, it } from "vitest";
import type { components } from "../api-types";
import type { CartLine } from "./cart";
import Dexie from "dexie";
import { dbNameFor, PosDb, purgeLegacyDb, scrub } from "./db";
import { fmt, parse } from "./money";
import { applyPull, checkout, deviceTag, flushOutbox, type SyncApi } from "./sync";

type S = components["schemas"];
const line = (variantId = 1): CartLine => ({
  key: String(variantId), variantId, name: "Sugar", uomId: null, factor: 10_000n, qty: parse("1"), unitPrice: parse("1000"),
  lineDiscount: 0n, taxRate: parse("18"), taxInclusive: true,
});
const sell = (db: PosDb, over: Partial<Parameters<typeof checkout>[1]> = {}) =>
  checkout(db, { branchId: 3, deviceId: 7, lines: [line()], tenders: [{ method: "CASH", amount: parse("1000") }], ...over });

/** A fake server with the REAL contract: unique client_receipt_id, DUPLICATE on a repeat. `dropResponse` loses the reply. */
class FakeServer implements SyncApi {
  sales = new Map<string, number>();
  dropNext = 0;
  reject = new Set<string>();
  async postSales(body: S["SyncRequest"]): Promise<S["SyncResponse"]> {
    const results = body.sales.map((s): S["SaleResult"] => {
      const id = s.client_receipt_id;
      if (this.reject.has(id)) return { client_receipt_id: id, status: "REJECTED", error: "Short by 5", flags: [] };
      const had = this.sales.has(id);
      if (!had) this.sales.set(id, this.sales.size + 1);
      return { client_receipt_id: id, status: had ? "DUPLICATE" : "CREATED", sale_id: this.sales.get(id)!, flags: [], server_total: String(s.claimed_total) };
    });
    if (this.dropNext > 0) { this.dropNext--; throw new Error("network dropped the reply"); }
    return { batch_uuid: body.batch_uuid, results };
  }
}

let db: PosDb;
beforeEach(async () => {
  db = new PosDb("t" + Math.random());
  await db.stock.put({ key: "1:0", variantId: 1, batchId: 0, onHand: "100.0000" });
});

describe("offline checkout", () => {
  it("writes sale, outbox row, receipt number and stock decrement together", async () => {
    const a = await sell(db), b = await sell(db);
    expect([a.receiptNumber, b.receiptNumber]).toEqual(["3-7-000001", "3-7-000002"]); // device-minted, sequential
    expect(await db.outbox.count()).toBe(2);
    expect((await db.stock.get("1:0"))!.onHand).toBe("98.0000");
    const row = (await db.outbox.get(a.clientReceiptId))!;
    expect(row.payload.claimed_total).toBe("1000.0000");
    expect(row.payload.lines[0]!.quantity).toBe("1.0000"); // money/quantity travel as exact strings
  });

  it("a refused sale writes NOTHING and does not burn a receipt number", async () => {
    await expect(sell(db, { tenders: [{ method: "CASH", amount: parse("10") }] })).rejects.toThrow(/Short by/);
    expect(await db.outbox.count()).toBe(0);
    expect(await db.meta.get("seq")).toBeUndefined();
    expect((await sell(db)).receiptNumber).toBe("3-7-000001");
  });
});

describe("upload", () => {
  it("20 offline sales, flaky network, retried: 20 on the server, 0 duplicates, outbox empty", async () => {
    for (let i = 0; i < 20; i++) await sell(db);
    const server = new FakeServer();
    server.dropNext = 1; // the server RECORDS the batch but the reply is lost
    await expect(flushOutbox(db, server)).rejects.toThrow(/dropped/);
    expect(await db.outbox.count()).toBe(20); // device cannot know, so it keeps everything
    const r = await flushOutbox(db, server); // retry: the server answers DUPLICATE for all of them
    expect(r).toMatchObject({ sent: 20, created: 0, duplicates: 20, rejected: 0 });
    expect(server.sales.size).toBe(20);
    expect(await db.outbox.count()).toBe(0);
    expect((await db.sales.toArray()).every((s) => s.status === "SYNCED")).toBe(true);
  });

  it("a rejected sale is kept, flagged, and not re-sent forever", async () => {
    const good = await sell(db), bad = await sell(db);
    const server = new FakeServer();
    server.reject.add(bad.clientReceiptId);
    expect(await flushOutbox(db, server)).toMatchObject({ created: 1, rejected: 1 });
    expect(await db.outbox.count()).toBe(1);
    expect(await db.outbox.get(bad.clientReceiptId)).toMatchObject({ rejected: true, error: "Short by 5" });
    expect(await flushOutbox(db, server)).toMatchObject({ sent: 0 });
    expect((await db.sales.get(good.clientReceiptId))!.status).toBe("SYNCED");
    expect((await db.sales.get(bad.clientReceiptId))!.status).toBe("REJECTED");
  });
});

describe("pull", () => {
  it("replaces server data but re-applies sales still waiting to upload (no overselling)", async () => {
    await sell(db);
    await sell(db);
    const pull = {
      cursor: "x", modules: ["core.pos"], identity: { tenant_id: 1, branch_id: 3, device_id: 7, business_type: "RETAIL" },
      variants: [], variant_uoms: [], tables: [], tax_classes: [], uoms: [], customers: [], staff: [],
      stock: [{ variant_id: 1, batch_id: 0, on_hand: fmt(parse("100")) }], // the server has not seen the 2 queued sales
    } as S["PullOut"];
    await applyPull(db, pull);
    expect((await db.stock.get("1:0"))!.onHand).toBe("98.0000");
    expect(await db.outbox.count()).toBe(2);
  });
});

describe("device tag", () => {
  it("uses the server device id when there is one; otherwise a stable random tag that differs between tills", async () => {
    expect(await deviceTag(db, 7)).toBe("7");
    const t = await deviceTag(db, null);
    expect(t).toMatch(/^W[0-9A-F]{5}$/);
    expect(await deviceTag(db, null)).toBe(t); // stable across calls
    expect(await deviceTag(new PosDb("other" + Math.random()), undefined)).not.toBe(t); // another till gets another tag
  });
});

describe("one device, several businesses", () => {
  it("databases are namespaced per business and branch", () => {
    expect(dbNameFor(1, 3)).not.toBe(dbNameFor(2, 3));
    expect(dbNameFor(1, 3)).not.toBe(dbNameFor(1, 4));
  });

  it("sign-out wipes personal data but keeps sales that have not uploaded", async () => {
    await db.customers.put({ id: 1, name: "Mama Lucy", phone: "+255700000001" });
    await db.staff.put({ id: 1, username: "amina", role: "CASHIER", pin_hash: "$argon2id$x" });
    await sell(db);
    await scrub(db);
    expect(await db.customers.count()).toBe(0);
    expect(await db.staff.count()).toBe(0);
    expect(await db.stock.count()).toBe(0);
    expect(await db.outbox.count()).toBe(1); // takings are never discarded
    expect(await db.sales.count()).toBe(1);
  });

  it("a database with nothing left to protect is deleted outright", async () => {
    const empty = new PosDb("clean" + Math.random());
    await empty.customers.put({ id: 1, name: "x", phone: null });
    await scrub(empty);
    expect(await empty.open().then(() => empty.customers.count()).catch(() => 0)).toBe(0);
  });
});

describe("the pre-upgrade shared database", () => {
  it("is removed when nothing in it is unsent", async () => {
    const old = new PosDb("omnibiz-pos");
    await old.customers.put({ id: 1, name: "Mama Lucy", phone: null });
    old.close();
    await purgeLegacyDb();
    expect(await Dexie.exists("omnibiz-pos")).toBe(false);
  });

  it("is kept while it still holds an unsent sale", async () => {
    const old = new PosDb("omnibiz-pos");
    await sell(old);
    old.close();
    await purgeLegacyDb();
    expect(await Dexie.exists("omnibiz-pos")).toBe(true);
    await new PosDb("omnibiz-pos").delete();
  });
});
