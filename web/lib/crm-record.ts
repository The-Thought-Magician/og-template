import type { CrmCellOut } from "./api";
import { dayText, linkOf, moneyText, siteLink } from "./crm";

/** A cell of a record as words, and the address it links to when it is an email, phone, site or link. */
export type Detail = { label: string; text: string; href: string | null };

const text = (value: unknown) => (typeof value === "string" || typeof value === "number" || typeof value === "boolean" ? String(value) : "");

/**
 * The words of one cell of a record. Money is in the CRM's currency, days are words in UTC, and a checkbox is yes or no.
 * An email, phone, site or address is a link only when it is a safe kind of link.
 */
export function detailOf(cell: CrmCellOut, currency: string): Detail {
  const value = text(cell.value);
  const base = { label: cell.title, text: value === "" ? "Empty" : value, href: null };
  if (value === "") return base;
  if (cell.meaning === "people.email" || cell.kind === "email") return { ...base, href: linkOf(`mailto:${value}`) };
  if (cell.meaning === "people.phone" || cell.kind === "phone") return { ...base, href: linkOf(`tel:${value.replace(/[\s().-]/g, "")}`) };
  if (cell.meaning === "companies.site") return { ...base, href: siteLink(value) };
  if (cell.kind === "url") return { ...base, href: linkOf(value) };
  if (cell.meaning === "deals.value") return { ...base, text: moneyText(value, currency) };
  if (cell.kind === "date") return { ...base, text: dayText(value) };
  if (cell.kind === "checkbox") return { ...base, text: cell.value ? "Yes" : "No" };
  return base;
}
