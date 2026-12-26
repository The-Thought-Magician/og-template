import type { BoardColour } from "@/lib/api";
import { COLOURS } from "@/lib/boards";

/** A colour as a small dot. Beside a title it is decoration; the title says the name. */
export function Swatch({ colour, large = false }: { colour: BoardColour; large?: boolean }) {
  return <span aria-hidden="true" className={`inline-block ${large ? "size-4" : "size-3"} shrink-0 rounded-full border border-border ${COLOURS[colour]}`} />;
}
