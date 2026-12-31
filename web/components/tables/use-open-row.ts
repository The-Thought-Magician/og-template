"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";

/** Opens a row in the row panel at its address, or closes the panel with null. Back closes it. */
export function useOpenRow() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  return (id: string | null) => {
    const next = new URLSearchParams(params.toString());
    if (id) next.set("row", id);
    else next.delete("row");
    router.push(`${pathname}?${next}`);
  };
}
