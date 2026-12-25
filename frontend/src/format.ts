import type { Field } from "./api";

const rupees = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
});
const day = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeZone: "UTC" });
const moment = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium",
  timeStyle: "short",
  timeZone: "Asia/Kolkata",
});

export const money = (amount: string) => rupees.format(Number(amount)).replace("-", "\u2212");
export const date = (iso: string) => day.format(new Date(`${iso}T00:00:00Z`));
export const time = (iso: string) => `${moment.format(new Date(iso))} IST`;

export function age(iso: string): string {
  const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 60_000));
  if (minutes < 1) return "under 1 min";
  if (minutes < 60) return `${minutes} min`;
  if (minutes < 48 * 60) return `${Math.floor(minutes / 60)} h`;
  return `${Math.floor(minutes / (24 * 60))} days`;
}

/** `total_mismatch` becomes "Total mismatch". */
export const words = (code: string) =>
  code.charAt(0).toUpperCase() + code.slice(1).replaceAll("_", " ");

export const PAGE_TYPE: Record<string, string> = {
  bill: "Bill",
  discharge: "Discharge summary",
  prescription: "Prescription",
  id: "ID card",
  lab: "Lab report",
  other: "Other",
};
export const pageType = (type: string | null) => PAGE_TYPE[type ?? "other"] ?? "Other";

const MONEY = new Set(["total_billed", "printed_total", "sum_insured"]);

export function fieldValue(field: Field): string {
  const value = field.value ?? field.text ?? "";
  if (/^\d{4}-\d\d-\d\d$/.test(value)) return date(value);
  if (MONEY.has(field.name) && value !== "" && !Number.isNaN(Number(value))) return money(value);
  return value;
}
