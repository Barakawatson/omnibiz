// Money is a bigint in 1/10000 units, exactly the server's DECIMAL(19,4) (CLAUDE.md section 3). Never use `number`.
// Rounding is ROUND_HALF_UP (half away from zero) so a till and the API agree to the last unit.
export type Money = bigint;

export const SCALE = 10_000n;
export const ZERO = 0n;

/** n / d rounded half away from zero. */
export function roundDiv(n: bigint, d: bigint): bigint {
  const neg = n < 0n !== d < 0n;
  const an = n < 0n ? -n : n;
  const ad = d < 0n ? -d : d;
  let q = an / ad;
  if ((an % ad) * 2n >= ad) q += 1n;
  return neg ? -q : q;
}

const DECIMAL = /^-?\d+(\.\d+)?$/;

/** Parse a decimal string ("1234.5") into 4dp units, rounding half up on any digits beyond the 4th. */
export function parse(s: string): Money {
  const t = s.trim();
  if (!DECIMAL.test(t)) throw new Error(`Not a decimal amount: "${s}"`);
  const neg = t.startsWith("-");
  const [intPart = "0", frac = ""] = (neg ? t.slice(1) : t).split(".");
  let units = BigInt(intPart) * SCALE + BigInt(frac.slice(0, 4).padEnd(4, "0"));
  if (frac.length > 4 && frac.charCodeAt(4) >= 53) units += 1n; // 5th digit >= 5
  return neg ? -units : units;
}

/** Exact 4dp string, as the API sends and expects. */
export function fmt(m: Money): string {
  const neg = m < 0n;
  const a = neg ? -m : m;
  return `${neg ? "-" : ""}${a / SCALE}.${String(a % SCALE).padStart(4, "0")}`;
}

/** Human display with thousands separators, rounded to `dp` decimals (0 for TZS/KES/UGX). */
export function display(m: Money, dp = 0): string {
  const unit = 10n ** BigInt(4 - dp);
  const r = roundDiv(m, unit);
  const neg = r < 0n;
  const a = neg ? -r : r;
  const div = 10n ** BigInt(dp);
  const whole = (a / div).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const frac = dp > 0 ? `.${String(a % div).padStart(dp, "0")}` : "";
  return `${neg ? "-" : ""}${whole}${frac}`;
}

export const mul = (a: Money, b: Money): Money => roundDiv(a * b, SCALE);
export const sum = (xs: Money[]): Money => xs.reduce((t, x) => t + x, ZERO);
export const max = (a: Money, b: Money): Money => (a > b ? a : b);
export const min = (a: Money, b: Money): Money => (a < b ? a : b);

/** Tax contained in a tax-inclusive amount: gross - gross/(1+r) = gross*r/(100+r). `rate` is a percentage. */
export const inclusiveTax = (gross: Money, rate: Money): Money => roundDiv(gross * rate, 100n * SCALE + rate);
export const exclusiveTax = (net: Money, rate: Money): Money => roundDiv(net * rate, 100n * SCALE);

/** Split `total` pro-rata over `weights` by largest remainder, so the parts sum EXACTLY (ties keep input order). */
export function allocate(total: Money, weights: Money[]): Money[] {
  if (weights.length === 0) return [];
  const wsum = sum(weights);
  if (wsum === 0n) return weights.map((_, i) => (i === 0 ? total : 0n));
  const floors = weights.map((w) => (total * w) / wsum);
  const rems = weights.map((w) => (total * w) % wsum);
  const left = Number(total - sum(floors));
  const order = rems.map((_, i) => i).sort((a, b) => (rems[b]! > rems[a]! ? 1 : rems[b]! < rems[a]! ? -1 : 0));
  for (const i of order.slice(0, Math.max(left, 0))) floors[i] = floors[i]! + 1n;
  return floors;
}
