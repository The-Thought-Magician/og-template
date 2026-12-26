import type { Scheduling } from ".";

export const PLATFORM = {
  name: "Acuity Scheduling",
  docs: "https://developers.acuityscheduling.com/docs/embed",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://*.acuityscheduling.com"] });

/** `id` is the name before .acuityscheduling.com. */
export function connect(): Scheduling {
  return { show: (id) => ({ frame: `https://${id.replace(/[^a-z0-9-]/gi, "")}.acuityscheduling.com` }) };
}
