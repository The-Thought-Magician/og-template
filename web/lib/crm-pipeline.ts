import type { CrmStage, TableRow } from "./api";
import { moneyText, moneyShort } from "./crm";

/** The id of the first column of the pipeline, for the deals with no stage. It is not a stage id. */
export const NO_STAGE = "no-stage";

/** The stage a deal is in: its stage cell when it names a stage of the pipeline, else null. */
export function stageOf(row: TableRow, column: string, stages: CrmStage[]): string | null {
  const value = row.cells[column];
  return typeof value === "string" && stages.some((stage) => stage.id === value) ? value : null;
}

/** The deals in one stage, in the order the rows come. */
export const dealsIn = (rows: TableRow[], column: string, stageId: string) => rows.filter((row) => row.cells[column] === stageId);

/** A deal's value as money, or "No value" when it has none. */
export function valueText(value: unknown, currency: string): string {
  if (value === null || value === undefined || value === "") return "No value";
  const amount = Number(value);
  // The cents are shown only when there are some: a card is narrow.
  return Number.isInteger(amount) ? moneyShort(String(value), currency) : moneyText(String(value), currency);
}

/** A count of deals in words: "1 deal", "3 deals". */
export const dealCount = (count: number) => (count === 1 ? "1 deal" : `${count} deals`);

const SERIES = ["bg-series-1", "bg-series-2", "bg-series-3", "bg-series-4", "bg-series-5", "bg-series-6"];

/** The colour class of a stage's dot: Won is the accent and Lost the danger colour; the others take a series colour by place. */
export function dotOf(stageId: string, place: number, won: string, lost: string): string {
  if (stageId === won) return "bg-accent";
  if (stageId === lost) return "bg-danger";
  return SERIES[place % SERIES.length];
}

/** The sum of decimal amount texts, exact to the currency's smallest part, so that 0.1 and 0.2 make 0.3. */
export function sumText(values: string[], decimals: number): string {
  const scale = BigInt(10) ** BigInt(decimals);
  const total = values.reduce((sum, value) => sum + minorOf(value, decimals), BigInt(0));
  const sign = total < BigInt(0) ? "-" : "";
  const size = total < BigInt(0) ? -total : total;
  const whole = (size / scale).toString();
  if (decimals === 0) return `${sign}${whole}`;
  return `${sign}${whole}.${(size % scale).toString().padStart(decimals, "0")}`;
}

/** An amount text in whole smallest parts. Extra decimals past the currency's are dropped. */
function minorOf(value: string, decimals: number): bigint {
  const negative = value.trim().startsWith("-");
  const [whole, fraction = ""] = value.replace("-", "").trim().split(".");
  const units = BigInt(`${whole || "0"}${fraction.padEnd(decimals, "0").slice(0, decimals)}`);
  return negative ? -units : units;
}

/** A day from the API as a short date in UTC, such as "5 Jan". */
export const shortDay = (day: string) => new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", { timeZone: "UTC", day: "numeric", month: "short" });

/** The company a deal is linked to, by its name. A link cell is `{ rows, total }`; the first company is the one shown. */
export function companyOf(value: unknown): string {
  const name = (value as { rows?: { name?: unknown }[] } | null | undefined)?.rows?.[0]?.name;
  return typeof name === "string" ? name : "";
}
