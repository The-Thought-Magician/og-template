import { encode, svgPath } from "@/lib/qr";

/** The link as a QR code drawn in black on white, which phones read best. */
export function QrCode({ text }: { text: string }) {
  const code = encode(text);
  if (!code) return <p>This link is too long for a QR code. Copy the link instead.</p>;
  const size = code.modules.length + 8;
  return (
    <svg role="img" aria-label="QR code of the link" viewBox={`0 0 ${size} ${size}`} className="h-48 w-48" shapeRendering="crispEdges">
      <rect width={size} height={size} fill="#ffffff" />
      <path d={svgPath(code.modules)} fill="#000000" />
    </svg>
  );
}
