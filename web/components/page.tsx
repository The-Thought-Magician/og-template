"use client";

import { useSession } from "./session";

export function Page({ title, children }: { title: string; children: React.ReactNode }) {
  const { config } = useSession();
  return (
    <>
      <title>{`${title} · ${config.app_name}`}</title>
      <h1>{title}</h1>
      {children}
    </>
  );
}
