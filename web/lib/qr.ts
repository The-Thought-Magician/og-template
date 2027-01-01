// A QR code writer: byte mode, error level M, versions 1 to 10. It picks the mask with the lowest penalty of the eight.

export type Code = { version: number; mask: number; modules: boolean[][] };

// Data codewords, then the error codes per block, and the blocks as [count, data codewords] for error level M.
export const BLOCKS: Record<number, { ec: number; groups: [number, number][] }> = {
  1: { ec: 10, groups: [[1, 16]] },
  2: { ec: 16, groups: [[1, 28]] },
  3: { ec: 26, groups: [[1, 44]] },
  4: { ec: 18, groups: [[2, 32]] },
  5: { ec: 24, groups: [[2, 43]] },
  6: { ec: 16, groups: [[4, 27]] },
  7: { ec: 18, groups: [[4, 31]] },
  8: { ec: 22, groups: [[2, 38], [2, 39]] },
  9: { ec: 22, groups: [[3, 36], [2, 37]] },
  10: { ec: 26, groups: [[4, 43], [1, 44]] },
};

const ALIGNMENT: Record<number, number[]> = {
  1: [],
  2: [6, 18],
  3: [6, 22],
  4: [6, 26],
  5: [6, 30],
  6: [6, 34],
  7: [6, 22, 38],
  8: [6, 24, 42],
  9: [6, 26, 46],
  10: [6, 28, 50],
};

// Galois field GF(256) with the QR polynomial 0x11d, as exponent and logarithm tables.
const EXP: number[] = new Array(512).fill(0);
const LOG: number[] = new Array(256).fill(0);
{
  let x = 1;
  for (let i = 0; i < 255; i++) {
    EXP[i] = x;
    LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
}

function gmul(a: number, b: number): number {
  if (a === 0 || b === 0) return 0;
  return EXP[LOG[a] + LOG[b]];
}

function multiply(a: number[], b: number[]): number[] {
  const out: number[] = new Array(a.length + b.length - 1).fill(0);
  a.forEach((x, i) => b.forEach((y, j) => (out[i + j] ^= gmul(x, y))));
  return out;
}

/** The error codes of some data codewords: the remainder of the data divided by the generator of the given degree. */
export function errorCodes(data: number[], degree: number): number[] {
  let generator = [1];
  for (let i = 0; i < degree; i++) generator = multiply(generator, [1, EXP[i]]);
  let rest: number[] = new Array(degree).fill(0);
  for (const byte of data) {
    const factor = byte ^ rest[0];
    rest = [...rest.slice(1), 0];
    for (let i = 0; i < degree; i++) rest[i] ^= gmul(generator[i + 1], factor);
  }
  return rest;
}

/** The 15 format bits of error level M (00) and a mask: a BCH code, masked with 101010000010010. */
export function formatBits(mask: number): number {
  const data = mask;
  let rest = data << 10;
  for (let i = 14; i >= 10; i--) if ((rest >> i) & 1) rest ^= 0x537 << (i - 10);
  return ((data << 10) | rest) ^ 0x5412;
}

/** The 18 version bits of a version of 7 or more: a BCH code. */
export function versionBits(version: number): number {
  let rest = version << 12;
  for (let i = 17; i >= 12; i--) if ((rest >> i) & 1) rest ^= 0x1f25 << (i - 12);
  return (version << 12) | rest;
}

/** Whether a mask turns the module at this row and column dark. */
export function maskDark(mask: number, row: number, column: number): boolean {
  switch (mask) {
    case 0:
      return (row + column) % 2 === 0;
    case 1:
      return row % 2 === 0;
    case 2:
      return column % 3 === 0;
    case 3:
      return (row + column) % 3 === 0;
    case 4:
      return (Math.floor(row / 2) + Math.floor(column / 3)) % 2 === 0;
    case 5:
      return ((row * column) % 2) + ((row * column) % 3) === 0;
    case 6:
      return (((row * column) % 2) + ((row * column) % 3)) % 2 === 0;
    default:
      return (((row + column) % 2) + ((row * column) % 3)) % 2 === 0;
  }
}

/** The data codewords for the text: the byte mode header, the bytes, the end and the padding to the capacity. */
function dataCodewords(bytes: number[], version: number): number[] {
  const capacity = BLOCKS[version].groups.reduce((sum, [count, size]) => sum + count * size, 0) * 8;
  const bits: number[] = [];
  const push = (value: number, length: number) => {
    for (let i = length - 1; i >= 0; i--) bits.push((value >> i) & 1);
  };
  push(0b0100, 4);
  push(bytes.length, version < 10 ? 8 : 16);
  for (const byte of bytes) push(byte, 8);
  // The end takes four bits, which always leave the bits on a byte boundary.
  push(0, 4);
  let pad = 0xec;
  while (bits.length < capacity) {
    push(pad, 8);
    pad = pad === 0xec ? 0x11 : 0xec;
  }
  const words: number[] = [];
  for (let i = 0; i < bits.length; i += 8) words.push(parseInt(bits.slice(i, i + 8).join(""), 2));
  return words;
}

/** The data and error codewords in the order they are placed: the data interleaved block by block, then the errors. */
function codewords(bytes: number[], version: number): number[] {
  const spec = BLOCKS[version];
  const data = dataCodewords(bytes, version);
  const blocks: number[][] = [];
  let offset = 0;
  for (const [count, size] of spec.groups) {
    for (let b = 0; b < count; b++) {
      blocks.push(data.slice(offset, offset + size));
      offset += size;
    }
  }
  const errors = blocks.map((block) => errorCodes(block, spec.ec));
  const longest = Math.max(...blocks.map((block) => block.length));
  const out: number[] = [];
  for (let i = 0; i < longest; i++) for (const block of blocks) if (i < block.length) out.push(block[i]);
  for (let i = 0; i < spec.ec; i++) for (const block of errors) out.push(block[i]);
  return out;
}

type Grid = { modules: boolean[][]; fixed: boolean[][] };

/** The modules that hold the patterns, the format and version information, and no data. */
function patterns(version: number): Grid {
  const size = 17 + 4 * version;
  const grid: Grid = { modules: Array.from({ length: size }, () => new Array(size).fill(false)), fixed: Array.from({ length: size }, () => new Array(size).fill(false)) };
  const set = (x: number, y: number, dark: boolean) => {
    grid.modules[y][x] = dark;
    grid.fixed[y][x] = true;
  };
  for (let i = 0; i < size; i++) {
    set(6, i, i % 2 === 0);
    set(i, 6, i % 2 === 0);
  }
  for (const [cx, cy] of [
    [3, 3],
    [size - 4, 3],
    [3, size - 4],
  ]) {
    for (let dy = -4; dy <= 4; dy++) {
      for (let dx = -4; dx <= 4; dx++) {
        const x = cx + dx;
        const y = cy + dy;
        if (x >= 0 && y >= 0 && x < size && y < size) set(x, y, Math.max(Math.abs(dx), Math.abs(dy)) !== 2 && Math.max(Math.abs(dx), Math.abs(dy)) !== 4);
      }
    }
  }
  const centres = ALIGNMENT[version];
  centres.forEach((cy, i) =>
    centres.forEach((cx, j) => {
      const corner = (i === 0 && j === 0) || (i === 0 && j === centres.length - 1) || (i === centres.length - 1 && j === 0);
      if (corner) return;
      for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) set(cx + dx, cy + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
    }),
  );
  set(8, size - 8, true);
  if (version >= 7) {
    const bits = versionBits(version);
    for (let i = 0; i < 18; i++) {
      const bit = ((bits >> i) & 1) === 1;
      const a = size - 11 + (i % 3);
      const b = Math.floor(i / 3);
      set(a, b, bit);
      set(b, a, bit);
    }
  }
  // The format cells are kept out of the data from the start; their values are written for each mask.
  writeFormat(grid, 0);
  return grid;
}

/** The format information of a mask, written in both places it is kept, and kept out of the data. */
function writeFormat(grid: Grid, mask: number) {
  const size = grid.modules.length;
  const bits = formatBits(mask);
  const bit = (i: number) => ((bits >> i) & 1) === 1;
  const set = (x: number, y: number, dark: boolean) => {
    grid.modules[y][x] = dark;
    grid.fixed[y][x] = true;
  };
  for (let i = 0; i <= 5; i++) set(8, i, bit(i));
  set(8, 7, bit(6));
  set(8, 8, bit(7));
  set(7, 8, bit(8));
  for (let i = 9; i < 15; i++) set(14 - i, 8, bit(i));
  for (let i = 0; i < 8; i++) set(size - 1 - i, 8, bit(i));
  for (let i = 8; i < 15; i++) set(8, size - 15 + i, bit(i));
}

/** The data bits in the order they are placed, up and down the columns from the right, skipping the patterns. */
function place(grid: Grid, bits: number[], mask: number): boolean[][] {
  const size = grid.modules.length;
  const modules = grid.modules.map((row) => [...row]);
  let at = 0;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    for (let vert = 0; vert < size; vert++) {
      for (let j = 0; j < 2; j++) {
        const x = right - j;
        const upward = ((right + 1) & 2) === 0;
        const y = upward ? size - 1 - vert : vert;
        if (!grid.fixed[y][x] && at < bits.length) {
          modules[y][x] = (bits[at] === 1) !== maskDark(mask, y, x);
          at++;
        }
      }
    }
  }
  return modules;
}

/** The penalty of a code: runs, blocks, finder-like patterns and how far the dark share is from half. */
export function penalty(modules: boolean[][]): number {
  const size = modules.length;
  const columns = modules.map((_, x) => modules.map((row) => row[x]));
  let score = 0;
  for (const line of [...modules, ...columns]) {
    let run = 1;
    for (let i = 1; i <= size; i++) {
      if (i < size && line[i] === line[i - 1]) run++;
      else {
        if (run >= 5) score += 3 + (run - 5);
        run = 1;
      }
    }
    const bits = line.map((dark) => (dark ? 1 : 0)).join("");
    for (const pattern of ["10111010000", "00001011101"]) {
      let from = bits.indexOf(pattern);
      while (from !== -1) {
        score += 40;
        from = bits.indexOf(pattern, from + 1);
      }
    }
  }
  for (let y = 0; y < size - 1; y++) {
    for (let x = 0; x < size - 1; x++) {
      const dark = modules[y][x];
      if (dark === modules[y][x + 1] && dark === modules[y + 1][x] && dark === modules[y + 1][x + 1]) score += 3;
    }
  }
  const dark = modules.reduce((sum, row) => sum + row.filter(Boolean).length, 0);
  score += Math.floor(Math.abs((dark * 100) / (size * size) - 50) / 5) * 10;
  return score;
}

/** The data bits of a version's codewords, most significant first. */
function bitsOf(bytes: number[], version: number): number[] {
  return codewords(bytes, version).flatMap((word) => Array.from({ length: 8 }, (_, i) => (word >> (7 - i)) & 1));
}

/** The penalty of each of the eight masks, in order, for the bytes of a version. */
export function scores(version: number, bytes: number[]): number[] {
  const bits = bitsOf(bytes, version);
  return Array.from({ length: 8 }, (_, mask) => {
    const grid = patterns(version);
    grid.modules = place(grid, bits, mask);
    writeFormat(grid, mask);
    return penalty(grid.modules);
  });
}

/** The bytes the text takes in UTF-8, and how many bytes a version of 1 to 10 holds after its header. */
const capacityOf = (version: number) => {
  const words = BLOCKS[version].groups.reduce((sum, [count, size]) => sum + count * size, 0);
  const header = 4 + (version < 10 ? 8 : 16);
  return Math.floor((words * 8 - header) / 8);
};

/** The modules that hold no data, for a version: patterns and format and version information. */
export function reservedModules(version: number): boolean[][] {
  return patterns(version).fixed;
}

/** The smallest version that holds the text, with the mask of the lowest penalty. Null when the text is too long. */
export function encode(text: string): Code | null {
  const bytes = Array.from(new TextEncoder().encode(text));
  const version = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10].find((candidate) => capacityOf(candidate) >= bytes.length);
  if (version === undefined) return null;
  const found = scores(version, bytes);
  const mask = found.indexOf(Math.min(...found));
  const grid = patterns(version);
  grid.modules = place(grid, bitsOf(bytes, version), mask);
  writeFormat(grid, mask);
  return { version, mask, modules: grid.modules };
}

/** The SVG path of a code's dark modules, for a view box of its size plus a quiet zone of four modules on each side. */
export function svgPath(modules: boolean[][]): string {
  return modules.flatMap((row, y) => row.flatMap((dark, x) => (dark ? [`M${x + 4} ${y + 4}h1v1h-1z`] : []))).join("");
}
