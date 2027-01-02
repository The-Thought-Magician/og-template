"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession } from "@/components/session";
import { ApiError } from "@/lib/api";
import { catalogueApp, groupLabel, install, type InstallAnswer, licenceWords, type StoreApp, STATUS_WORDS } from "@/lib/store";

const MISSING = "This app is not in the store.";

/** One app: what it does, its licence and its source. The install button is off until a recipe is checked for it. */
export function AppDetail({ slug }: { slug: string }) {
  const { fail } = useSession();
  const [app, setApp] = useState<StoreApp | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [made, setMade] = useState<InstallAnswer | null>(null);
  const [installError, setInstallError] = useState("");

  useEffect(() => {
    let live = true;
    catalogueApp(slug).then(
      (found) => {
        if (live) setApp(found);
      },
      (failure: unknown) => {
        if (live) setError(failure instanceof ApiError && failure.status === 404 ? MISSING : fail(failure));
      },
    );
    return () => {
      live = false;
    };
  }, [slug, fail]);

  const back = (
    <Link href="/store" className="button-quiet">
      Back to the store
    </Link>
  );
  if (error) {
    return (
      <Page title="App store" wide actions={back}>
        <p role="alert">{error}</p>
      </Page>
    );
  }
  if (!app) {
    return (
      <Page title="App store" wide actions={back}>
        <p role="status">Loading</p>
      </Page>
    );
  }

  async function add() {
    setBusy(true);
    setInstallError("");
    try {
      setMade(await install(slug));
    } catch (failure) {
      setInstallError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Page title={app.name} wide actions={back}>
      <div className="flex max-w-2xl flex-col gap-4">
        <p>{app.what}</p>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
          <dt className="text-muted">Group</dt>
          <dd>{groupLabel(app.group)}</dd>
          <dt className="text-muted">Licence</dt>
          <dd>{licenceWords(app.licences)}</dd>
          <dt className="text-muted">Source</dt>
          <dd>
            <a className="link break-all" href={app.source} target="_blank" rel="noreferrer">
              {app.source}
            </a>
          </dd>
        </dl>
        {app.installable ? (
          <button className="button self-start" onClick={add} disabled={busy}>
            Install
          </button>
        ) : (
          <p>{app.why}</p>
        )}
        {installError && <p role="alert">{installError}</p>}
        {made && (
          <div role="status" className="flex flex-col gap-1">
            <p>Status: {STATUS_WORDS[made.status]}.</p>
            {made.last_error && <p>{made.last_error}</p>}
            {made.first_login && <p>{made.first_login}</p>}
            <Link href="/store/installed" className="link self-start">
              See installed apps
            </Link>
          </div>
        )}
      </div>
    </Page>
  );
}
