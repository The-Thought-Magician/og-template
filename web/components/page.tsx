"use client";

import { useSession } from "./session";

/**
 * A page's frame. `wide` uses the full width of the work area, with the title and `actions` in one row
 * and `tabs` under it. Without `wide` the page keeps its narrow frame.
 */
export function Page({
  title,
  actions,
  tabs,
  wide = false,
  children,
}: {
  title: string;
  actions?: React.ReactNode;
  tabs?: React.ReactNode;
  wide?: boolean;
  children: React.ReactNode;
}) {
  const { config } = useSession();
  if (!wide) {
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
  return (
    <div className="px-4 py-5 sm:px-6">
      <title>{`${title} · ${config.app_name}`}</title>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl">{title}</h1>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {tabs && <div className="-mx-4 mt-3 sm:-mx-6">{tabs}</div>}
      <div className="mt-5 text-sm">{children}</div>
    </div>
  );
}
