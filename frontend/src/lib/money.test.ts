import { describe, expect, it } from "vitest";
import vectors from "../../../shared/money-vectors.json";
import { allocate, display, exclusiveTax, fmt, inclusiveTax, mul, parse } from "./money";

// The SAME vectors the backend's pytest uses (shared/money-vectors.json): a till and the API must agree to the last unit.
const decimals = (s: string) => (s.split(".")[1] ?? "").length;

describe("money vectors (shared with the backend)", () => {
  it.each(vectors.q as [string, string][])("parse+fmt %s -> %s", (raw, expected) => {
    expect(fmt(parse(raw))).toBe(expected);
  });

  it.each(vectors.mul as [string, string, string][])("mul %s x %s -> %s", (a, b, expected) => {
    // Money has 4 decimals; a vector with finer inputs tests the server's exact-decimal API, not this one.
    if (decimals(a) > 4 || decimals(b) > 4) return;
    expect(fmt(mul(parse(a), parse(b)))).toBe(expected);
  });

  it.each(vectors.inclusive_tax as [string, string, string][])("inclusive tax %s @ %s%% -> %s", (g, r, e) => {
    expect(fmt(inclusiveTax(parse(g), parse(r)))).toBe(e);
  });

  it.each(vectors.exclusive_tax as [string, string, string][])("exclusive tax %s @ %s%% -> %s", (n, r, e) => {
    expect(fmt(exclusiveTax(parse(n), parse(r)))).toBe(e);
  });

  it.each(vectors.allocate as [string, string[], string[]][])("allocate %s over %j", (total, weights, expected) => {
    expect(allocate(parse(total), weights.map(parse)).map(fmt)).toEqual(expected);
  });
});

describe("money behaviour", () => {
  it("allocate always sums exactly", () => {
    for (const total of ["0.01", "7", "99.9999", "1000.0001"]) {
      for (const ws of [["1", "1", "1"], ["3", "5", "7", "11"], ["0.01", "100"]]) {
        const parts = allocate(parse(total), ws.map(parse));
        expect(parts.reduce((a, b) => a + b, 0n)).toBe(parse(total));
      }
    }
  });

  it("rounds half away from zero, like the server (not banker's rounding)", () => {
    expect(fmt(parse("0.00005"))).toBe("0.0001");
    expect(fmt(parse("0.00015"))).toBe("0.0002");
    expect(fmt(parse("-0.00005"))).toBe("-0.0001");
  });

  it("rejects things that are not amounts", () => {
    for (const bad of ["", "abc", "1,000", "1e3", "1.2.3"]) expect(() => parse(bad)).toThrow();
  });

  it("displays with thousands separators and the currency's decimals", () => {
    expect(display(parse("1234567.5"))).toBe("1,234,568");
    expect(display(parse("1234567.5"), 2)).toBe("1,234,567.50");
    expect(display(parse("-999.4"))).toBe("-999");
  });
});
