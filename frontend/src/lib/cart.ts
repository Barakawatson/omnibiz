// Cart maths: a line-for-line port of backend/app/sales/service.py (_create_sale steps 3 and 4), in bigint money.
// The server recomputes everything; the till's figure is what the customer is charged, so they must agree.
import { allocate, exclusiveTax, fmt, inclusiveTax, max, min, mul, parse, sum, ZERO, type Money } from "./money";

export interface CartLine {
  key: string;
  variantId: number;
  name: string;
  uomId: number | null;
  factor: Money; // base units per uom (4dp)
  qty: Money;
  unitPrice: Money; // per uom
  lineDiscount: Money;
  taxRate: Money; // percent
  taxInclusive: boolean;
  seatNo?: number;
  courseNo?: number;
  staffId?: number;
  prescriptionId?: number;
}

export interface LineCalc { gross: Money; net: Money; tax: Money; total: Money }
export interface Totals { lines: LineCalc[]; subtotal: Money; discountTotal: Money; tax: Money; total: Money }

export function computeTotals(lines: CartLine[], orderDiscount: Money = ZERO): Totals {
  const gross = lines.map((l) => mul(l.unitPrice, l.qty));
  const net = lines.map((l, i) => max(gross[i]! - l.lineDiscount, ZERO));
  const od = min(orderDiscount, sum(net));
  const shares = allocate(od, net);
  const calc = lines.map((l, i): LineCalc => {
    const n = max(net[i]! - shares[i]!, ZERO);
    if (l.taxInclusive) return { gross: gross[i]!, net: n, tax: inclusiveTax(n, l.taxRate), total: n };
    const tax = exclusiveTax(n, l.taxRate);
    return { gross: gross[i]!, net: n, tax, total: n + tax };
  });
  const subtotal = sum(gross);
  return {
    lines: calc,
    subtotal,
    discountTotal: subtotal - sum(calc.map((c) => c.net)),
    tax: sum(calc.map((c) => c.tax)),
    total: sum(calc.map((c) => c.total)),
  };
}

/** Effective list price per uom: promo wins when active (server: catalog.list_price + uom factor). */
export function priceFor(price: string, promo: string | null, promoActive: boolean, factor: Money): Money {
  const p = promoActive && promo !== null && parse(promo) > 0n ? parse(promo) : parse(price);
  return factor === 10_000n ? p : mul(p, factor);
}

export type Method = "CASH" | "MOBILE_MONEY" | "CARD" | "BANK_TRANSFER" | "ON_ACCOUNT";
export interface Tender { method: Method; amount: Money; reference?: string; provider?: string; pending?: boolean }

/** Same rules as the server: electronic may not exceed the total, tendered must cover it, change comes only from cash. */
export function settle(total: Money, tenders: Tender[]): { ok: true; paid: Money; change: Money } | { ok: false; error: string } {
  const cash = sum(tenders.filter((t) => t.method === "CASH").map((t) => t.amount));
  const other = sum(tenders.filter((t) => t.method !== "CASH").map((t) => t.amount));
  const paid = cash + other;
  if (tenders.some((t) => t.amount <= 0n)) return { ok: false, error: "Enter how the customer is paying" };
  if (other > total) return { ok: false, error: `Electronic payment (${fmt(other)}) is more than the total (${fmt(total)})` };
  if (paid < total) return { ok: false, error: `Short by ${fmt(total - paid)}` };
  if (paid - total > cash) return { ok: false, error: "Change cannot exceed the cash tendered" };
  return { ok: true, paid, change: paid - total };
}
