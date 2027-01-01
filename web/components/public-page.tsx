"use client";

import { useSession } from "./session";

/**
 * A text link that stays grey until it is hovered. The accent is kept for the main button, so a link
 * next to it does not compete.
 */
export const QUIET_LINK =
  "inline-flex min-h-9 items-center self-start text-sm text-muted underline decoration-1 underline-offset-4 hover:text-foreground pointer-coarse:min-h-11 motion-reduce:transition-none";

/**
 * A sign-in or account page: one centred column of 24rem, with the app's name above the title. The
 * children are stacked with one gap, so a panel or a note needs no margin of its own.
 */
export function PublicPage({ title, children }: { title: string; children: React.ReactNode }) {
  const { config } = useSession();
  return (
    <div className="mx-auto w-full max-w-sm px-4 py-12 sm:py-16">
      <title>{`${title} · ${config.app_name}`}</title>
      <p className="text-sm font-medium">{config.app_name}</p>
      <h1 tabIndex={-1} className="mt-6 text-xl focus:outline-none">
        {title}
      </h1>
      <div className="mt-6 flex flex-col gap-4">{children}</div>
    </div>
  );
}
