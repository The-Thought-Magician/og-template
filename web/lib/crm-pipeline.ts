import type { CrmStage, TableRow } from "./api";
import { moneyText } from "./crm";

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
  return moneyText(String(value), currency);
}

/** A count of deals in words: "1 deal", "3 deals". */
export const dealCount = (count: number) => (count === 1 ? "1 deal" : `${count} deals`);
