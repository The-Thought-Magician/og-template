/** Browser error reports. A platform file has PLATFORM, sites and `connect(settings): ErrorCollector`. */

export type Frame = { function: string; file: string; line: number; column: number };
export type Report = { id: string; time: string; name: string; message: string; stack: Frame[]; url: string; userAgent: string };

export type ErrorCollector = {
  report(report: Report): void;
};

/** Removes emails, tokens and the query and fragment of addresses. */
export function scrub(text: string) {
  return text
    .replace(/((?:https?|wss?):\/\/[^\s?#"'()]+)[?#][^\s"'():]*/g, "$1")
    .replace(/[^\s@"'<>]+@[^\s@"'<>]+\.[A-Za-z]{2,}/g, "[email]")
    .replace(/(?=[A-Za-z0-9_.\-]*\d)(?=[A-Za-z0-9_.\-]*[A-Za-z])[A-Za-z0-9_.\-]{24,}/g, "[token]")
    .slice(0, 1000);
}

const V8 = /^\s*at (?:(.*?) \()?(.*?):(\d+):(\d+)\)?$/;
const OTHERS = /^(.*?)@(.*?):(\d+):(\d+)$/;

function frames(stack: string): Frame[] {
  return stack.split("\n").flatMap((line) => {
    const found = V8.exec(line) ?? OTHERS.exec(line);
    if (!found) return [];
    const file = found[2].replace(/[?#].*$/, "");
    return [{ function: found[1] || "?", file, line: Number(found[3]), column: Number(found[4]) }];
  });
}

/** What is sent about an error. Nothing else from the page goes with it. */
export function describe(error: unknown): Report {
  const { name, message, stack } = error instanceof Error ? error : new Error(String(error));
  return {
    id: crypto.randomUUID().replaceAll("-", ""),
    time: new Date().toISOString(),
    name,
    message: scrub(message),
    stack: frames(stack ?? "").slice(0, 30),
    url: location.origin + location.pathname,
    userAgent: navigator.userAgent,
  };
}

/** The stack as text, newest call first, for platforms that take lines. */
export const lines = (report: Report) => report.stack.map((f) => `at ${f.function} (${f.file}:${f.line}:${f.column})`);
