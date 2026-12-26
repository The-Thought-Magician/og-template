"use client";

import { useSession } from "./session";

export function Page({ title, children }: { title: string; children: React.ReactNode }) {
  const { config } = useSession();
  return (
    <div className="mx-auto max-w-6xl px-4 py-10">
      <div className="max-w-4xl">
        <title>{`${title} · ${config.app_name}`}</title>
        <h1>{title}</h1>
        {children}
      </div>
    </div>
  );
}
