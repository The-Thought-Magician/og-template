import { request } from "./api";

/** The words for one group of answers: a choice by its name, an empty cell in words, anything else as it is. */
export function groupWords(key: unknown, names: Record<string, string>): string {
  if (key === null || key === undefined || key === "") return "Left empty";
  const text = String(key);
  return names[text] ?? text;
}

/** A share of the answers as a whole percentage, or 0 when nothing was answered. */
export function percentOf(count: number, whole: number): number {
  return whole === 0 ? 0 : Math.round((count / whole) * 100);
}

/** Downloads the answers of a form's table as CSV, in the zone of this browser. */
export async function downloadAnswers(tableId: string, title: string): Promise<void> {
  const blob = await (await request("POST", `/api/tables/${tableId}/export`, { zone: Intl.DateTimeFormat().resolvedOptions().timeZone })).blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${title.replace(/[^\p{L}\p{N} \-_.]/gu, "_")} answers.csv`;
  link.click();
  URL.revokeObjectURL(url);
}
