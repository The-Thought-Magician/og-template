"use client";

import Link from "next/link";
import { notFound, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { api, type ApiError, type BookSummary, type BookTemplates, type BoardColour, type TeamSummary } from "@/lib/api";
import { colourName, COLOURS } from "@/lib/boards";
import { Swatch } from "@/components/boards/swatch";
import { Ask } from "@/components/ask";
import { CsvImport } from "@/components/tables/csv-import";
import { DescribeBook } from "@/components/tables/describe-book";
import { Talk } from "@/components/talk";
import { SidePanel } from "@/components/side-panel";
import { Icon } from "@/components/icon";

const colours = Object.keys(COLOURS) as BoardColour[];

export default function Tables() {
  const user = useSignedIn();
  if (!useSession().config.tables) notFound();
  return user && <Overview />;
}

function Overview() {
  const { fail } = useSession();
  const [teams, setTeams] = useState<TeamSummary[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api<TeamSummary[]>("GET", "/api/teams").then(setTeams, (failure: ApiError) => setError(fail(failure)));
  }, [fail]);

  return (
    <Page wide title="Tables">
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!teams && !error && (
        <p role="status" className="mt-6">
          Loading
        </p>
      )}
      {teams?.length === 0 && (
        <p className="mt-6">
          You have no team yet. <Link href="/teams" className="link">Make a team</Link> to start a book.
        </p>
      )}
      {teams?.map((team) => <TeamBooks key={team.id} team={team} />)}
    </Page>
  );
}

/** One team's books, its archived ones and a form for a new book. A failure stays in this team. */
function TeamBooks({ team }: { team: TeamSummary }) {
  const { config, fail } = useSession();
  const router = useRouter();
  const [books, setBooks] = useState<BookSummary[] | null>(null);
  const [archivedShown, setArchivedShown] = useState(false);
  const [title, setTitle] = useState("");
  const [colour, setColour] = useState<BoardColour>("blue");
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [busy, setBusy] = useState(false);
  // The form for a new book opens in a panel, so the list of books stays the page.
  const [making, setMaking] = useState(false);
  // The CSV import and the AI description open in panels too, so the list of books stays the page.
  const [importing, setImporting] = useState(false);
  const [describing, setDescribing] = useState(false);
  const [templates, setTemplates] = useState<BookTemplates | null>(null);
  // The template a new book starts from: "ours:" and our key, "team:" and the template's id, or "" for an empty book.
  const [start, setStart] = useState("");
  const member = team.role !== "viewer";

  const load = useCallback(
    () =>
      api<BookSummary[]>("GET", `/api/teams/${team.id}/books`).then(setBooks, (failure: ApiError) => setError(fail(failure))),
    [team.id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  const loadTemplates = useCallback(
    () => api<BookTemplates>("GET", `/api/teams/${team.id}/book-templates`).then(setTemplates, (failure: ApiError) => setError(fail(failure))),
    [team.id, fail],
  );

  useEffect(() => {
    void loadTemplates();
  }, [loadTemplates]);

  async function act(change: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await change();
      setNews(done);
    } catch (failure) {
      setError(fail(failure));
    }
    await load();
    setBusy(false);
  }

  async function make(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const template = start ? start.slice(start.indexOf(":") + 1) : undefined;
      const made = await api<BookSummary>("POST", `/api/teams/${team.id}/books`, { title: title.trim(), colour, template });
      router.push(`/tables/${made.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  const all = books ?? [];
  const active = all.filter((book) => !book.archived);
  const archived = all.filter((book) => book.archived);
  const ours = templates?.ours.find((item) => start === `ours:${item.key}`);

  return (
    <section aria-label={team.name} className="mt-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base">{team.name}</h2>
        {member && (
          <div className="flex flex-wrap items-center gap-2">
            {config.ai && (
              <button type="button" className="button-quiet" onClick={() => setDescribing(true)}>
                Describe it
              </button>
            )}
            <button type="button" className="button-quiet" onClick={() => setImporting(true)}>
              Import a CSV file
            </button>
            <button type="button" className="button" onClick={() => setMaking(true)}>
              <Icon name="plus" />
              New book
            </button>
          </div>
        )}
      </div>
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
      {news && (
        <p role="status" className="mt-2">
          {news}
        </p>
      )}
      {!books && !error && (
        <p role="status" className="mt-2">
          Loading
        </p>
      )}
      {books && (
        <>
          {active.length === 0 && <p className="mt-2">No books yet.</p>}
          <ul className="list mt-3">
            {active.map((book) => (
              <li key={book.id}>
                <Link href={`/tables/${book.id}`} className="list-row">
                  <Swatch colour={book.colour} />
                  <span className="min-w-0 truncate">{book.title}</span>
                </Link>
              </li>
            ))}
          </ul>
          {archived.length > 0 && (
            <>
              <button className="button-quiet mt-4" onClick={() => setArchivedShown(!archivedShown)}>
                {archivedShown ? "Hide archived books" : "Show archived books"}
              </button>
              {archivedShown && (
                <ul className="list mt-3">
                  {archived.map((book) => (
                    <li key={book.id} className="flex flex-wrap items-center justify-between gap-3 px-3 py-2">
                      <span className="flex min-w-0 items-center gap-2">
                        <Swatch colour={book.colour} />
                        <Link href={`/tables/${book.id}`} className="link">
                          {book.title}
                        </Link>
                      </span>
                      {member && (
                        <button
                          className="button-quiet"
                          aria-label={`Bring back ${book.title}`}
                          disabled={busy}
                          onClick={() => act(() => api("POST", `/api/books/${book.id}`, { archived: false }), `Brought back ${book.title}.`)}
                        >
                          Bring back
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
          {templates && templates.team.length > 0 && (
            <section aria-labelledby={`templates-${team.id}`} className="mt-6">
              <h3 id={`templates-${team.id}`} className="text-base">
                Templates of the team
              </h3>
              <ul className="list mt-3">
                {templates.team.map((item) => (
                  <li key={item.id} className="flex flex-wrap items-center justify-between gap-3 px-3 py-2">
                    <span className="flex items-center gap-2">
                      <Swatch colour={item.colour} />
                      {item.title}
                    </span>
                    {team.role === "owner" && (
                      <Ask
                        label={`Remove the template ${item.title}`}
                        question={`Remove the template ${item.title}? Books made from it stay as they are.`}
                        yes="Remove the template"
                        no="Keep it"
                        disabled={busy}
                        onYes={async () => {
                          await act(() => api("DELETE", `/api/books/${item.id}`), `Removed the template ${item.title}.`);
                          await loadTemplates();
                        }}
                      />
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
          <SidePanel title="New book" open={making} onClose={() => setMaking(false)}>
            <form className="flex flex-col gap-4" onSubmit={make}>
              <label className="field">
                Book name
                <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
                <Talk />
              </label>
              <label className="field">
                Colour
                <select className="input" value={colour} onChange={(event) => setColour(event.target.value as BoardColour)}>
                  {colours.map((name) => (
                    <option key={name} value={name}>
                      {colourName(name)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                Start from
                <select className="input" value={start} onChange={(event) => setStart(event.target.value)}>
                  <option value="">An empty book</option>
                  <optgroup label="Our templates">
                    {templates?.ours.map((item) => (
                      <option key={item.key} value={`ours:${item.key}`}>
                        {item.title}
                      </option>
                    ))}
                  </optgroup>
                  {templates && templates.team.length > 0 && (
                    <optgroup label="The team's templates">
                      {templates.team.map((item) => (
                        <option key={item.id} value={`team:${item.id}`}>
                          {item.title}
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>
              </label>
              {ours && <p className="text-sm text-muted">{ours.about}</p>}
              <button className="button self-start" disabled={busy}>
                Make the book
              </button>
            </form>
          </SidePanel>
          {member && config.ai && (
            <SidePanel title="Describe it" open={describing} onClose={() => setDescribing(false)}>
              <DescribeBook team={team} onMade={load} />
            </SidePanel>
          )}
          {member && (
            <SidePanel title="Import a CSV file" wide open={importing} onClose={() => setImporting(false)}>
              <CsvImport team={team} books={all} onMade={load} />
            </SidePanel>
          )}
        </>
      )}
    </section>
  );
}
