import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { expect, test } from "vitest";

const ROOT = join(import.meta.dirname, "..");
// Public pages: no sign-in, and no Talk, since a stranger's words are not heard here.
const PUBLIC = ["app/form/", "app/shared/", "components/form/", "components/forms-app/visit-question.tsx"];

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return walk(path);
    return entry.name.endsWith(".tsx") ? [path] : [];
  });
}

/** Each opening tag of an input or a textarea. A `>` inside braces, such as in `=>`, does not end it. */
function tagsOf(text: string): string[] {
  return [...text.matchAll(/<(?:input|textarea)\b/g)].map((match) => {
    const start = match.index as number;
    let i = start + match[0].length;
    let depth = 0;
    let quote = "";
    while (i < text.length) {
      const char = text[i];
      if (quote) {
        if (char === quote) quote = "";
      } else if (char === '"' || char === "'") quote = char;
      else if (char === "{") depth++;
      else if (char === "}") depth--;
      else if (char === ">" && depth === 0) break;
      i++;
    }
    return text.slice(start, i + 1);
  });
}

/** A box for words a person writes: not a password, a number, a date, an address, a three-letter code, read-only or always off. */
function isProse(tag: string) {
  if (/\binputMode="(?:numeric|decimal|email|tel|url)"|\bmaxLength=\{3\}|\bdisabled(?![=\w])/.test(tag)) return false;
  if (/\breadOnly\b|name="trap"/.test(tag) || /\btype=\{/.test(tag)) return false;
  const type = /\btype="([^"]+)"/.exec(tag)?.[1];
  return type === undefined || type === "text" || type === "search";
}

const files = [...walk(join(ROOT, "app")), ...walk(join(ROOT, "components"))].map((file) => ({
  path: relative(ROOT, file),
  text: readFileSync(file, "utf8"),
}));

test("every box for prose has Talk after it, so a new box without it fails", () => {
  const missing: string[] = [];
  let boxes = 0;
  for (const { path, text } of files) {
    if (PUBLIC.some((dir) => path.startsWith(dir))) continue;
    const count = tagsOf(text).filter(isProse).length;
    const talks = text.split("<Talk />").length - 1;
    boxes += count;
    if (talks < count) missing.push(`${path}: ${count} boxes, ${talks} Talk`);
  }
  expect(missing).toEqual([]);
  expect(boxes).toBeGreaterThan(50);
});

test("the public pages never offer Talk", () => {
  const found = files.filter(({ path, text }) => PUBLIC.some((dir) => path.startsWith(dir)) && text.includes("<Talk"));
  expect(found.map(({ path }) => path)).toEqual([]);
});
