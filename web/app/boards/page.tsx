"use client";

import Link from "next/link";
import { notFound, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { api, type ApiError, type BoardColour, type BoardSummary, type FoundCard, type Team, type TeamSummary } from "@/lib/api";
import { COLOURS } from "@/lib/boards";

const colours = Object.keys(COLOURS) as BoardColour[];

/** The colour of a board as a small dot beside its title; the title says the name. */
function Swatch({ colour }: { colour: BoardColour }) {
  return <span aria-hidden="true" className={`inline-block size-3 shrink-0 rounded-full border border-border ${COLOURS[colour]}`} />;
}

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
  const [archivedShown, setArchivedShown] = useState(false);
  const [title, setTitle] = useState("");
  const [colour, setColour] = useState<BoardColour>("blue");
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [busy, setBusy] = useState(false);
  const member = team.role !== "viewer";

  const load = useCallback(
    () =>
      Promise.all([api<BoardSummary[]>("GET", `/api/teams/${team.id}/boards`), api<Team>("GET", `/api/teams/${team.id}`)]).then(
        ([list, detail]) => {
          setBoards(list);
          setLimits(detail.limits);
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
      const made = await api<BoardSummary>("POST", `/api/teams/${team.id}/boards`, { title, colour });
      router.push(`/boards/${made.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  const all = boards ?? [];
  const active = all.filter((board) => !board.archived);
  const archived = all.filter((board) => board.archived);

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
          {member && (
            <form className="panel mt-6 flex max-w-sm flex-col gap-4" onSubmit={make}>
              <label className="flex flex-col gap-1">
                Board name
                <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
              </label>
              <label className="flex flex-col gap-1">
                Colour
                <select className="input" value={colour} onChange={(event) => setColour(event.target.value as BoardColour)}>
                  {colours.map((name) => (
                    <option key={name} value={name}>
                      {name[0].toUpperCase() + name.slice(1)}
                    </option>
                  ))}
                </select>
              </label>
              <button className="button self-start" disabled={busy}>
                Make the board
              </button>
            </form>
          )}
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
