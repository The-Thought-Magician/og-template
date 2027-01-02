import Link from "next/link";
import { groupLabel, licenceWords, type StoreApp } from "@/lib/store";

/** One app in the catalogue: its name, what it does, its group and its licence. No logo, so no artwork is copied. */
export function AppCard({ app }: { app: StoreApp }) {
  return (
    <li className="panel flex flex-col gap-2">
      <Link href={`/store/${app.slug}`} className="link font-medium">
        {app.name}
      </Link>
      <p>{app.what}</p>
      <p className="text-sm text-muted">
        {groupLabel(app.group)} · {licenceWords(app.licences)}
      </p>
    </li>
  );
}
