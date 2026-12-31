"use client";

import Link from "next/link";
import { notFound, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { api, type ApiError, type BoardColour, type BoardSummary, type FoundCard, type Team, type Templates, type TeamSummary } from "@/lib/api";
import { Swatch } from "@/components/boards/swatch";
import { TeamTemplates } from "@/components/boards/templates";
import { TrelloImport } from "@/components/boards/trello";
import { colourName, COLOURS } from "@/lib/boards";
import { Talk } from "@/components/talk";

const colours = Object.keys(COLOURS) as BoardColour[];

export default function Boards() {
  const user = useSignedIn();
  if (!useSession().config.boards) notFound();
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
    <Page title="Boards">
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
          You have no team yet. <Link href="/teams" className="link">Make a team</Link> to start a board.
        </p>
      )}
      {teams && teams.length > 0 && <Search teams={teams} />}
      {teams?.map((team) => <TeamBoards key={team.id} team={team} />)}
    </Page>
  );
}

/** One team's boards, its limit, the archived ones and a form for a new board. A failure stays in this team. */
function TeamBoards({ team }: { team: TeamSummary }) {
  const { fail } = useSession();
  const router = useRouter();
  const [boards, setBoards] = useState<BoardSummary[] | null>(null);
  const [limits, setLimits] = useState<Team["limits"]>(null);
  const [templates, setTemplates] = useState<Templates>({ ours: [], team: [] });
  const [archivedShown, setArchivedShown] = useState(false);
  const [title, setTitle] = useState("");
  const [colour, setColour] = useState<BoardColour>("blue");
  // A template's key or id, or "" for three empty lists.
  const [start, setStart] = useState("");
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [busy, setBusy] = useState(false);
  const member = team.role !== "viewer";

  const load = useCallback(
    () =>
      Promise.all([
        api<BoardSummary[]>("GET", `/api/teams/${team.id}/boards`),
        api<Team>("GET", `/api/teams/${team.id}`),
        api<Templates>("GET", `/api/teams/${team.id}/templates`),
      ]).then(
        ([list, detail, found]) => {
          setBoards(list);
          setLimits(detail.limits);
          setTemplates(found);
        },
        (failure: ApiError) => setError(fail(failure)),
      ),
    [team.id, fail],
  );

  useEffect(() => {
    load();
  }, [load]);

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
      const made = await api<BoardSummary>("POST", `/api/teams/${team.id}/boards`, { title, colour, ...(start ? { template: start } : {}) });
      router.push(`/boards/${made.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  const all = boards ?? [];
  const active = all.filter((board) => !board.archived);
  const archived = all.filter((board) => board.archived);
  const about = templates.ours.find((item) => item.key === start)?.about;

  return (
    <section aria-label={team.name} className="mt-10">
      <h2>{team.name}</h2>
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
      {!boards && !error && (
        <p role="status" className="mt-2">
          Loading
        </p>
      )}
      {boards && (
        <>
          {limits && <p className="mt-1 text-sm text-muted">{`${active.length} of ${limits.boards} boards on the free plan.`}</p>}
          {active.length === 0 && <p className="mt-2">No boards yet.</p>}
          <ul className="mt-2 divide-y divide-border">
            {active.map((board) => (
              <li key={board.id} className="flex items-center gap-2 py-2">
                <Swatch colour={board.colour} />
                <Link href={`/boards/${board.id}`} className="link">
                  {board.title}
                </Link>
              </li>
            ))}
          </ul>
          {archived.length > 0 && (
            <>
              <button className="button-quiet mt-4" onClick={() => setArchivedShown(!archivedShown)}>
                {archivedShown ? "Hide archived boards" : "Show archived boards"}
              </button>
              {archivedShown && (
                <ul className="mt-2 divide-y divide-border">
                  {archived.map((board) => (
                    <li key={board.id} className="flex flex-wrap items-center justify-between gap-3 py-2">
                      <span className="flex items-center gap-2">
                        <Swatch colour={board.colour} />
                        <Link href={`/boards/${board.id}`} className="link">
                          {board.title}
                        </Link>
                      </span>
                      {member && (
                        <button
                          className="button-quiet"
                          aria-label={`Bring back ${board.title}`}
                          disabled={busy}
                          onClick={() => act(() => api("POST", `/api/boards/${board.id}`, { archived: false }), `Brought back ${board.title}.`)}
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
          <TeamTemplates team={team} templates={templates.team} busy={busy} act={act} />
          {member && (
            <form className="panel mt-6 flex max-w-sm flex-col gap-4" onSubmit={make}>
              <label className="flex flex-col gap-1">
                Board name
                <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
                <Talk />
              </label>
              <label className="flex flex-col gap-1">
                Colour
                <select className="input" value={colour} onChange={(event) => setColour(event.target.value as BoardColour)}>
                  {colours.map((name) => (
                    <option key={name} value={name}>
                      {colourName(name)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1">
                Start from
                <select className="input" value={start} onChange={(event) => setStart(event.target.value)}>
                  <option value="">Three empty lists</option>
                  <optgroup label="Ours">
                    {templates.ours.map((item) => (
                      <option key={item.key} value={item.key}>
                        {item.title}
                      </option>
                    ))}
                  </optgroup>
                  {templates.team.some((item) => !item.archived) && (
                    <optgroup label="Your team">
                      {templates.team
                        .filter((item) => !item.archived)
                        .map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.title}
                          </option>
                        ))}
                    </optgroup>
                  )}
                </select>
              </label>
              {about && <p className="text-sm text-muted">{about}</p>}
              <button className="button self-start" disabled={busy}>
                Make the board
              </button>
            </form>
          )}
          {member && <TrelloImport teamId={team.id} onImported={load} />}
        </>
      )}
    </section>
  );
}

type Found = { team: TeamSummary } & ({ cards: FoundCard[] } | { error: string });

/** Searches the cards of every team. Only the answers to the newest search are shown. */
function Search({ teams }: { teams: TeamSummary[] }) {
  const { fail } = useSession();
  const [text, setText] = useState("");
  const [found, setFound] = useState<Found[] | null>(null);
  const [busy, setBusy] = useState(false);
  const latest = useRef(0);

  async function search(event: React.FormEvent) {
    event.preventDefault();
    const ticket = ++latest.current;
    setBusy(true);
    setFound(null);
    const answers = await Promise.all(
      teams.map(
        (team): Promise<Found> =>
          api<FoundCard[]>("GET", `/api/teams/${team.id}/search?q=${encodeURIComponent(text)}`).then(
            (cards) => ({ team, cards }),
            (failure: ApiError) => ({ team, error: fail(failure) }),
          ),
      ),
    );
    if (ticket === latest.current) {
      setFound(answers);
      setBusy(false);
    }
  }

  return (
    <>
      <form className="mt-6 flex max-w-xl flex-wrap items-end gap-3" onSubmit={search}>
        <label className="flex flex-1 flex-col gap-1">
          Search cards
          <input type="search" className="input" required value={text} onChange={(event) => setText(event.target.value)} />
          <Talk />
        </label>
        <button className="button-quiet">Search</button>
      </form>
      <p className="mt-1 text-sm text-muted">Finds cards by their title or description, on the boards of all your teams.</p>
      {busy && (
        <p role="status" className="mt-4">
          Searching
        </p>
      )}
      {found && (
        <section aria-label="Search results" className="mt-4 flex flex-col gap-5">
          {found.map((item) => (
            <div key={item.team.id}>
              <h3 className="font-medium">{item.team.name}</h3>
              <Hits item={item} />
            </div>
          ))}
        </section>
      )}
    </>
  );
}

function Hits({ item }: { item: Found }) {
  if ("error" in item)
    return (
      <p role="alert" className="mt-1">
        {item.error}
      </p>
    );
  if (item.cards.length === 0) return <p className="mt-1 text-muted">No cards found.</p>;
  return (
    <ul className="mt-1 divide-y divide-border">
      {item.cards.map((card) => (
        <li key={card.id} className="py-2">
          <Link href={`/boards/${card.board_id}?card=${card.id}`} className="link">
            {card.title}
          </Link>{" "}
          <span className="text-sm text-muted">on {card.board_title}</span>
        </li>
      ))}
    </ul>
  );
}
