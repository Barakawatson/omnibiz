// The register layout is a function of the tenant's enabled MODULES, never of business_type (CLAUDE.md section 7).
export type LayoutKey = "scan" | "floor" | "dispense" | "trade" | "booking";

export interface LayoutCfg {
  key: LayoutKey;
  title: string;
  table: boolean; // pick a table, seat/course on lines (restaurant)
  rx: boolean; // prescription capture + batch/expiry awareness (pharmacy)
  customer: boolean; // customer-first, credit header (wholesale)
  uomPicker: boolean; // sell in box/carton/bag
  staff: boolean; // attribute lines to a stylist (salon)
}

const base: Omit<LayoutCfg, "key" | "title"> = { table: false, rx: false, customer: false, uomPicker: false, staff: false };

export function chooseLayout(modules: string[]): LayoutCfg {
  const has = (m: string) => modules.includes(m);
  if (has("restaurant.floor_plan")) return { ...base, key: "floor", title: "Floor register", table: true };
  if (has("pharmacy.prescriptions")) return { ...base, key: "dispense", title: "Dispensing register", rx: true, uomPicker: has("catalog.multi_uom") };
  if (has("service.appointments")) return { ...base, key: "booking", title: "Service register", staff: true };
  if (has("pricing.price_lists") && has("sales.customer_credit")) return { ...base, key: "trade", title: "Trade counter", customer: true, uomPicker: true };
  return { ...base, key: "scan", title: "Scan register", uomPicker: has("catalog.multi_uom") };
}
