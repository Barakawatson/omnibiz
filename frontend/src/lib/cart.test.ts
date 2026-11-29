import { describe, expect, it } from "vitest";
import { computeTotals, settle, priceFor, type CartLine } from "./cart";
import { fmt, parse } from "./money";

const line = (over: Partial<CartLine> = {}): CartLine => ({
  key: "a", variantId: 1, name: "Sugar", uomId: 1, factor: 10_000n, qty: parse("2"), unitPrice: parse("1000"),
  lineDiscount: 0n, taxRate: parse("18"), taxInclusive: true, ...over,
});

describe("cart totals match the server", () => {
  it("tax-inclusive: 2 x 1000 @18% (same figures as the backend's checkout test)", () => {
    const t = computeTotals([line()]);
    expect(fmt(t.total)).toBe("2000.0000");
    expect(fmt(t.tax)).toBe("305.0847"); // backend: sale.tax_total == 305.0847
  });

  it("tax-exclusive adds the tax on top", () => {
    const t = computeTotals([line({ taxInclusive: false, qty: parse("1"), unitPrice: parse("100") })]);
    expect([fmt(t.tax), fmt(t.total)]).toEqual(["18.0000", "118.0000"]);
  });

  it("an order discount is allocated so line totals add up exactly", () => {
    const lines = [line({ key: "a", unitPrice: parse("33.33"), qty: parse("1") }), line({ key: "b", unitPrice: parse("33.33"), qty: parse("1") }),
      line({ key: "c", unitPrice: parse("33.34"), qty: parse("1") })];
    const t = computeTotals(lines, parse("10"));
    expect(t.lines.reduce((s, l) => s + l.net, 0n)).toBe(parse("90"));
    expect(fmt(t.discountTotal)).toBe("10.0000");
  });

  it("a discount larger than the order is capped, never negative", () => {
    expect(fmt(computeTotals([line()], parse("999999")).total)).toBe("0.0000");
  });

  it("price per unit of measure = list price x factor; promo wins when active", () => {
    expect(fmt(priceFor("100", null, false, parse("12")))).toBe("1200.0000");
    expect(fmt(priceFor("100", "80", true, 10_000n))).toBe("80.0000");
    expect(fmt(priceFor("100", "80", false, 10_000n))).toBe("100.0000");
  });
});

describe("tender rules match the server", () => {
  const total = parse("2000");
  it("cash covers the total and change comes back", () => {
    expect(settle(total, [{ method: "CASH", amount: parse("2500") }])).toMatchObject({ ok: true, change: parse("500") });
  });
  it("short and over-tendered electronic payments are refused", () => {
    expect(settle(total, [{ method: "CASH", amount: parse("1999") }])).toMatchObject({ ok: false });
    expect(settle(total, [{ method: "MOBILE_MONEY", amount: parse("2500") }])).toMatchObject({ ok: false });
  });
  it("split tender: cash + mobile money", () => {
    expect(settle(total, [{ method: "CASH", amount: parse("1000") }, { method: "MOBILE_MONEY", amount: parse("1000") }])).toMatchObject({ ok: true, change: 0n });
  });
});
