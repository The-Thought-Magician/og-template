import { describe, expect, test } from "vitest";
import { BLOCKS, encode, errorCodes, formatBits, maskDark, penalty, reservedModules, scores, svgPath, versionBits } from "@/lib/qr";

// A small reader, written apart from the writer: it reads the format, unmasks the data, checks every block
// with the syndromes of the Galois field, and reads the bytes back.
const exp: number[] = [];
const log: number[] = [];
{
  let x = 1;
  for (let i = 0; i < 255; i++) {
    exp[i] = x;
    log[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
}
const mul = (a: number, b: number) => (a === 0 || b === 0 ? 0 : exp[(log[a] + log[b]) % 255]);

function syndromeOf(word: number[], root: number) {
  return word.reduce((acc, byte) => mul(acc, root) ^ byte, 0);
}

function read(modules: boolean[][]): { mask: number; text: string; blocksOk: boolean } {
  const size = modules.length;
  const version = (size - 17) / 4;
  const bit = (x: number, y: number) => (modules[y][x] ? 1 : 0);
  const at = (i: number): [number, number] => (i <= 5 ? [8, i] : i === 6 ? [8, 7] : i === 7 ? [8, 8] : i === 8 ? [7, 8] : [14 - i, 8]);
  let value = 0;
  for (let i = 0; i < 15; i++) value |= bit(...at(i)) << i;
  const mask = [0, 1, 2, 3, 4, 5, 6, 7].find((candidate) => formatBits(candidate) === value);
  if (mask === undefined) throw new Error("no format");

  const reserved = reservedModules(version);
  const bits: number[] = [];
  let index = 0;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    for (let vert = 0; vert < size; vert++) {
      for (let j = 0; j < 2; j++) {
        const x = right - j;
        const upward = ((right + 1) & 2) === 0;
        const y = upward ? size - 1 - vert : vert;
        if (!reserved[y][x]) {
          bits[index++] = bit(x, y) ^ (maskDark(mask, y, x) ? 1 : 0);
        }
      }
    }
  }
  const words: number[] = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) words.push(parseInt(bits.slice(i, i + 8).join(""), 2));

  const spec = BLOCKS[version];
  const sizes = spec.groups.flatMap(([count, size]) => Array.from({ length: count }, () => size));
  const blocks: number[][] = sizes.map(() => []);
  let next = 0;
  for (let i = 0; i < Math.max(...sizes); i++) {
    sizes.forEach((size, b) => {
      if (i < size) blocks[b][i] = words[next++];
    });
  }
  for (let i = 0; i < spec.ec; i++) {
    blocks.forEach((block) => {
      block[block.length] = words[next++];
    });
  }
  const blocksOk = blocks.every((block) => Array.from({ length: spec.ec }, (_, i) => syndromeOf(block, exp[i])).every((value) => value === 0));

  const data = blocks.flatMap((block, b) => block.slice(0, sizes[b]));
  const stream = data.flatMap((word) => Array.from({ length: 8 }, (_, i) => (word >> (7 - i)) & 1));
  const countBits = version < 10 ? 8 : 16;
  const length = parseInt(stream.slice(4, 4 + countBits).join(""), 2);
  const bytes = Array.from({ length }, (_, k) => parseInt(stream.slice(4 + countBits + k * 8, 12 + countBits + k * 8).join(""), 2));
  return { mask, text: new TextDecoder().decode(new Uint8Array(bytes)), blocksOk };
}

describe("the QR code writer", () => {
  test("the format and version information are the codes of the standard", () => {
    expect(formatBits(0)).toBe(0b101010000010010);
    expect(versionBits(7)).toBe(0x07c94);
  });

  test("error codes are the remainder of the data, and an empty data word gives none", () => {
    expect(errorCodes([0], 2)).toEqual([0, 0]);
    expect(errorCodes([0x40], 1)).toHaveLength(1);
  });

  test("the patterns are drawn where a reader looks for them", () => {
    const code = encode("hello");
    expect(code?.version).toBe(1);
    const modules = code?.modules ?? [];
    expect(modules).toHaveLength(21);
    expect(modules[0].slice(0, 7).every(Boolean)).toBe(true);
    expect(modules[3][3]).toBe(true);
    expect(modules[1][1]).toBe(false);
    expect(modules[6][8]).toBe(true);
    expect(modules[13][8]).toBe(true);
  });

  test("the smallest version that holds the text is chosen, up to version 10", () => {
    const sizes: [number, number][] = [
      [14, 1],
      [15, 2],
      [26, 2],
      [27, 3],
      [42, 3],
      [62, 4],
      [84, 5],
      [106, 6],
      [122, 7],
      [152, 8],
      [180, 9],
      [213, 10],
    ];
    for (const [length, version] of sizes) {
      const text = "a".repeat(length);
      const code = encode(text);
      expect(code?.version).toBe(version);
      expect(code?.modules).toHaveLength(17 + 4 * version);
      expect(read(code?.modules ?? [])).toMatchObject({ text, blocksOk: true });
    }
    expect(encode("a".repeat(214))).toBeNull();
  });

  test("a text with several bytes per letter is read back the same", () => {
    const text = "https://example.com/form#token=café-ünïcode-✓";
    const code = encode(text);
    expect(read(code?.modules ?? [])).toMatchObject({ text, blocksOk: true });
  });

  test("the mask chosen is the one of the lowest penalty, and the reader finds it", () => {
    const text = "https://example.com/form#token=abc";
    const code = encode(text);
    const found = scores(code?.version ?? 0, Array.from(new TextEncoder().encode(text)));
    expect(code?.mask).toBe(found.indexOf(Math.min(...found)));
    expect(read(code?.modules ?? []).mask).toBe(code?.mask);
  });

  test("a module is dark by its mask formula", () => {
    expect([0, 1, 2, 3, 4, 5, 6, 7].map((mask) => maskDark(mask, 2, 4))).toEqual([true, true, false, true, true, false, true, true]);
  });

  test("the penalty of an all dark code is the runs, the blocks and the share added up", () => {
    const dark = Array.from({ length: 21 }, () => new Array(21).fill(true));
    expect(penalty(dark)).toBe(798 + 1200 + 100);
  });

  test("the SVG path draws one square for each dark module, in a quiet zone of four", () => {
    expect(svgPath([
      [true, false],
      [false, true],
    ])).toBe("M4 4h1v1h-1zM5 5h1v1h-1z");
  });
});
