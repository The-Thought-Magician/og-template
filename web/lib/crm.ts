import { localeOf } from "./currency";

/** Decimal places of a currency, as Intl knows them: JPY 0, KWD 3 and most others 2. */
export function decimalsOf(currency: string): number {
  return new Intl.NumberFormat("en", { style: "currency", currency }).resolvedOptions().maximumFractionDigits as number;
}

/**
 * An amount as the API sends it: decimal text in the currency's units, such as "1200.5" for 1,200.50 USD. It is
 * turned into a number only to be shown, with the currency's decimals. The CRM takes no typed money.
 */
export function moneyText(amount: string, currency: string): string {
  const decimals = decimalsOf(currency);
  return new Intl.NumberFormat(localeOf(currency) ?? "en", { style: "currency", currency, minimumFractionDigits: decimals, maximumFractionDigits: decimals }).format(
    Number(amount),
  );
}

/** An amount where there is little room: whole units only, since the full amount is one step away. */
export const moneyShort = (amount: string, currency: string) =>
  new Intl.NumberFormat(localeOf(currency) ?? "en", { style: "currency", currency, maximumFractionDigits: 0 }).format(Number(amount));

const LINK_PROTOCOLS = ["https:", "http:", "mailto:", "tel:"];

/** An address from data as a link target: only https, http, mailto and tel. Null for anything else. */
export function linkOf(address: string): string | null {
  try {
    const url = new URL(address.trim());
    return LINK_PROTOCOLS.includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

/** A site as a link. A site written without its scheme is taken as https. */
export function siteLink(site: string): string | null {
  return linkOf(/^[a-z][a-z\d+.-]*:/i.test(site) ? site : `https://${site}`);
}

/** Today's date in UTC, as `YYYY-MM-DD`, which is how the API counts today. */
export const todayUtc = (now: Date = new Date()) => now.toISOString().slice(0, 10);

/** A day from the API, in words, in UTC, so that no local zone can move it. */
export function dayText(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString("en", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" });
}

/** A count of days in words: "1 day", "14 days". */
export const daysText = (days: number) => (days === 1 ? "1 day" : `${days} days`);
