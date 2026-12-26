/** The browser platforms that are running, and what pages may ask of them. */
import type { Analytics, Values } from "@/platforms/analytics";
import { describe, type ErrorCollector } from "@/platforms/browser_errors";
import type { Chat } from "@/platforms/chat_widget";
import type { Flags } from "@/platforms/flags";
import { load, removeStored, type Feature, type Settings } from "@/platforms/platform";

type Running = { analytics?: Analytics; browser_errors?: ErrorCollector; chat_widget?: Chat; flags?: Flags };

// A page that fails in a loop must not flood the collector.
const MOST_REPORTS = 10;

let running: Running = {};
let allowed: Partial<Record<Feature, string>> = {};
let address = "";
let reports = 0;

export const track = (name: string, values?: Values) => running.analytics?.event(name, values);
export const forgetVisitor = () => running.analytics?.forget();

export function reportError(error: unknown) {
  if (!running.browser_errors || reports >= MOST_REPORTS) return;
  reports += 1;
  running.browser_errors.report(describe(error));
}

/** Called with the address of each page, without query and fragment. */
export function visited(url: string) {
  if (url === address) return;
  address = url;
  running.analytics?.pageView(url);
}

/** Starts what is now allowed. False when something running is not allowed any more. */
export function allow(next: Partial<Record<Feature, string>>, settings: Settings) {
  const withdrawn = (Object.keys(allowed) as Feature[]).filter((feature) => !next[feature]);
  const added = (Object.entries(next) as [Feature, string][]).filter(([feature]) => !allowed[feature]);
  allowed = next;
  for (const feature of withdrawn) if (feature !== "browser_errors") running[feature as "analytics" | "chat_widget" | "flags"]?.stop();
  // The id that flags knew this visitor by. lib/flags.ts makes it.
  if (withdrawn.includes("flags")) removeStored(/^flags_visitor$/);
  if (withdrawn.length > 0) {
    running = {};
    return false;
  }
  for (const [feature, name] of added) void start(feature, name, settings);
  return true;
}

async function start(feature: Feature, name: string, settings: Settings) {
  try {
    const platform = await load(feature, name);
    // The visitor may have said no while the file was on its way.
    if (allowed[feature] !== name) return;
    Object.assign(running, { [feature]: platform.connect(settings) });
    if (feature === "analytics") running.analytics!.pageView(address);
  } catch (error) {
    console.error((error as Error).message);
  }
}

export function forgetAll() {
  running = {};
  allowed = {};
  address = "";
  reports = 0;
}
