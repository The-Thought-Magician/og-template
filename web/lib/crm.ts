/** Decimal places of a currency, as Intl knows them: JPY 0, KWD 3 and most others 2. */
export function decimalsOf(currency: string): number {
  return new Intl.NumberFormat("en", { style: "currency", currency }).resolvedOptions().maximumFractionDigits as number;
}

/** An amount of smallest units, as the API sends it, in words, such as "₹1,200.50". */
export function moneyText(units: string, currency: string): string {
  const decimals = decimalsOf(currency);
  return new Intl.NumberFormat("en", { style: "currency", currency, minimumFractionDigits: decimals, maximumFractionDigits: decimals }).format(
    Number(units) / 10 ** decimals,
  );
}

/**
 * Typed money as smallest units. No float is used: the text is split at the point, the part after it is padded
 * to the currency's decimals, and the two are joined. Null when the text is not an amount with no more decimals.
 */
export function toUnits(text: string, currency: string): string | null {
  const decimals = decimalsOf(currency);
  const match = /^(\d*)(?:\.(\d*))?$/.exec(text.trim().replace(/[,\s]/g, ""));
  if (!match) return null;
  const whole = match[1];
  const part = match[2] ?? "";
  if (!whole && !part) return null;
  if (part.length > decimals) return null;
  return (whole + part.padEnd(decimals, "0")).replace(/^0+(?=\d)/, "");
}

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
