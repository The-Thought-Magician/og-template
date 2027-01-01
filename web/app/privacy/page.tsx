"use client";

import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession } from "@/components/session";
import { KINDS, useConsent, type Answers } from "@/lib/consent";
import { load, type Feature } from "@/platforms/platform";

/** The names of the chosen platforms, by feature. */
function useNames(platforms: Record<string, string>) {
  const [names, setNames] = useState<Partial<Record<string, string>>>({});
  useEffect(() => {
    Promise.all(
      // Our own flags reach nobody else, so they are not one of the optional services.
      Object.entries(platforms).filter(([feature, name]) => !(feature === "flags" && name === "own")).map(async ([feature, name]) => {
        const found = await load(feature as Feature, name).catch(() => null);
        return [feature, found?.PLATFORM.name ?? name];
      }),
    ).then((entries) => setNames(Object.fromEntries(entries)));
  }, [platforms]);
  return (features: readonly string[]) => features.flatMap((feature) => names[feature] ?? []).join(", ");
}

function Kind({ label, detail, services, ...input }: { label: string; detail: string; services: string } & React.ComponentProps<"input">) {
  return (
    <div>
      <label className="flex min-h-11 items-center gap-3 font-medium">
        <input type="checkbox" className="size-5 accent-accent" {...input} />
        {label}
      </label>
      <p className="text-sm text-muted">{detail}</p>
      <p className="text-sm text-muted">{services || "Nothing uses this now."}</p>
    </div>
  );
}

export default function Privacy() {
  const { platforms } = useSession().config;
  const { answers, gpc, used, save } = useConsent(platforms);
  const names = useNames(platforms);
  const [edited, setEdited] = useState<Answers | null>(null);
  const [saved, setSaved] = useState(false);
  const shown = edited ?? answers;

  if (!used) {
    return (
      <Page title="Privacy choices">
        <p className="mt-4">This site uses no optional services.</p>
      </Page>
    );
  }
  return (
    <Page title="Privacy choices">
      {gpc && <p className="mt-4">Your browser sends Global Privacy Control, so optional services stay off.</p>}
      <form
        className="panel mt-6 flex max-w-xl flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          save(shown);
          setEdited(null);
          setSaved(true);
        }}
      >
        <Kind label="Needed" detail="Keeps you signed in and keeps bots out." services={names(["captcha"])} checked disabled />
        <h2 className="text-base">Optional services</h2>
        {KINDS.map((kind) => (
          <Kind
            key={kind.id}
            label={kind.label}
            detail={kind.detail}
            services={names(kind.features)}
            checked={!!shown[kind.id]}
            disabled={gpc}
            onChange={(event) => {
              setEdited({ ...shown, [kind.id]: event.target.checked });
              setSaved(false);
            }}
          />
        ))}
        <div className="flex flex-wrap items-center gap-3">
          <button className="button" disabled={gpc}>
            Save
          </button>
          <p role="status" className="text-sm text-muted">{saved ? "Your choice is saved." : ""}</p>
        </div>
      </form>
    </Page>
  );
}
