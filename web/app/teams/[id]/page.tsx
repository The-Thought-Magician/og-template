"use client";

import { notFound, useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { AiLeft } from "@/components/ai-left";
import { Ask } from "@/components/ask";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Time } from "@/components/time";
import { api, type ApiError, type Invite, type Person, type Role, type Team } from "@/lib/api";
import { roleName, ROLES } from "@/lib/roles";
import { Talk } from "@/components/talk";

/** Runs one change, says what happened and reads the team again. False when it failed. */
type Act = (change: () => Promise<unknown>, done?: string) => Promise<boolean>;

export default function TeamPage() {
  const user = useSignedIn();
  if (!useSession().config.teams) notFound();
  const { id } = useParams<{ id: string }>();
  return user && <Detail key={id} id={id} userId={user.id} />;
}

function Detail({ id, userId }: { id: string; userId: string }) {
  const { config, fail } = useSession();
  const router = useRouter();
  const [team, setTeam] = useState<Team | null>(null);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [missing, setMissing] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      api<Team>("GET", `/api/teams/${id}`).then(setTeam, (error: ApiError) => {
        if (error.status === 404) setMissing(true);
        else setError(fail(error));
      }),
    [id, fail],
  );

  useEffect(() => {
    load();
  }, [load]);

  if (missing) notFound();

  const act: Act = async (change, done = "") => {
    setBusy(true);
    setError("");
    setNews("");
    let worked = true;
    try {
      await change();
      setNews(done);
    } catch (error) {
      setError(fail(error));
      worked = false;
    }
    await load();
    setBusy(false);
    return worked;
  };

  // For leaving and deleting, after which there is no team here to read again.
  async function end(path: string) {
    setBusy(true);
    setError("");
    try {
      await api("DELETE", path);
      router.push("/teams");
    } catch (error) {
      setError(fail(error));
      setBusy(false);
    }
  }

  const owner = team?.role === "owner";
  return (
    <Page title={team ? team.name : "Team"}>
      <p role="status" className="mt-4">
        {news}
      </p>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!team && !error && <p className="mt-6">Loading</p>}
      {team && (
        <>
          {owner && <Rename team={team} busy={busy} act={act} />}
          <People team={team} userId={userId} busy={busy} act={act} />
          {config.ai && <AiLeft team={id} />}
          {config.ai && config.tables && <AiRows team={team} owner={owner} busy={busy} act={act} />}
          {owner && <Invites team={team} busy={busy} act={act} />}
          <div className="mt-10 flex flex-col gap-6 border-t border-border pt-6">
            <Ask
              label="Leave the team"
              question={`Leave ${team.name}?`}
              yes="Yes, leave"
              no="Stay"
              disabled={busy}
              onYes={() => end(`/api/teams/${id}/people/${userId}`)}
            />
            {owner && <Delete team={team} busy={busy} onDelete={() => end(`/api/teams/${id}`)} />}
          </div>
        </>
      )}
    </Page>
  );
}

function Rename({ team, busy, act }: { team: Team; busy: boolean; act: Act }) {
  const [name, setName] = useState(team.name);
  return (
    <form
      className="mt-2 flex max-w-sm flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        act(() => api("POST", `/api/teams/${team.id}`, { name }), "Saved the name.");
      }}
    >
      <label className="flex flex-col gap-1">
        Team name
        <input className="input" required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
        <Talk />
      </label>
      <button className="button-quiet self-start" disabled={busy}>
        Save the name
      </button>
    </form>
  );
}

/** Whether the AI may read up to 200 matching rows of the team's books. Off by default; the sentence says what it sends. Members read it; only an owner changes it. */
function AiRows({ team, owner, busy, act }: { team: Team; owner: boolean; busy: boolean; act: Act }) {
  return (
    <section aria-labelledby="ai-rows-heading" className="mt-10">
      <h2 id="ai-rows-heading" className="text-lg font-medium">
        AI and rows
      </h2>
      {owner ? (
        <label className="mt-2 flex items-center gap-2">
          <input
            type="checkbox"
            checked={team.ai_reads_rows}
            disabled={busy}
            onChange={(event) => act(() => api("POST", `/api/teams/${team.id}/ai-reads-rows`, { on: event.target.checked }), "Saved the AI setting.")}
          />
          Let the AI read rows to answer questions
        </label>
      ) : (
        <p className="mt-2">{team.ai_reads_rows ? "Rows go to the AI." : "Rows do not go to the AI."}</p>
      )}
      <p className="mt-2 text-sm text-muted">
        {team.ai_reads_rows
          ? "On. The AI reads up to 200 matching rows of a question, without people's email addresses, to write the answer."
          : "Off. The AI sees only the names of columns and choices. Our code writes the answer."}
      </p>
    </section>
  );
}

function RoleField({ label = "Role", value, onChange }: { label?: string; value: Role; onChange: (role: Role) => void }) {
  return (
    <select aria-label={label} className="input" value={value} onChange={(e) => onChange(e.target.value as Role)}>
      {ROLES.map((role) => (
        <option key={role} value={role}>
          {roleName(role)}
        </option>
      ))}
    </select>
  );
}

function People({ team, userId, busy, act }: { team: Team; userId: string; busy: boolean; act: Act }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const owner = team.role === "owner";
  const limit = team.limits?.people;

  return (
    <section className="mt-10">
      <h2 ref={heading} tabIndex={-1}>
        People
      </h2>
      {limit !== undefined && (
        <p className="mt-1 text-sm text-muted">
          {owner
            ? `${team.people.length + team.invites.length} of ${limit} places used on the free plan.`
            : `A free team holds ${limit} people.`}
        </p>
      )}
      <ul className="mt-2 divide-y divide-border">
        {team.people.map((person) => (
          <Row
            key={`${person.user_id} ${person.role}`}
            team={team}
            person={person}
            self={person.user_id === userId}
            busy={busy}
            act={act}
            // The row with the focused button is about to go.
            onRemoved={() => heading.current?.focus()}
          />
        ))}
      </ul>
    </section>
  );
}

function Row({
  team,
  person,
  self,
  busy,
  act,
  onRemoved,
}: {
  team: Team;
  person: Person;
  self: boolean;
  busy: boolean;
  act: Act;
  onRemoved: () => void;
}) {
  const [role, setRole] = useState(person.role);
  const who = person.name ?? person.email;
  const path = `/api/teams/${team.id}/people/${person.user_id}`;

  return (
    <li className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
      <div className="min-w-0">
        <p className="font-medium">{who}</p>
        {person.name && <p className="text-sm text-muted">{person.email}</p>}
      </div>
      {team.role !== "owner" ? (
        <p className="text-muted">{roleName(person.role)}</p>
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <RoleField label={`Role of ${who}`} value={role} onChange={setRole} />
          <button
            className="button-quiet"
            aria-label={`Save role of ${who}`}
            disabled={busy || role === person.role}
            onClick={() => act(() => api("POST", path, { role }), `Saved the role of ${who}.`)}
          >
            Save role
          </button>
          {!self && (
            <Ask
              label="Remove"
              name={`Remove ${who}`}
              question={`Remove ${who} from the team?`}
              yes="Yes, remove"
              no="Keep them"
              disabled={busy}
              onYes={async () => {
                if (await act(() => api("DELETE", path), `Removed ${who}.`)) onRemoved();
              }}
            />
          )}
        </div>
      )}
    </li>
  );
}

function Invites({ team, busy, act }: { team: Team; busy: boolean; act: Act }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [made, setMade] = useState<{ email: string; link: string; emailed: boolean } | null>(null);
  const [copied, setCopied] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);

  async function invite(event: React.FormEvent) {
    event.preventDefault();
    setMade(null);
    setCopied("");
    await act(async () => {
      const answer = await api<{ link: string; emailed: boolean }>("POST", `/api/teams/${team.id}/invites`, { email, role });
      setMade({ email, ...answer });
      setEmail("");
    });
  }

  async function copy(link: string) {
    try {
      await navigator.clipboard.writeText(link);
      setCopied("Copied.");
    } catch {
      setCopied("Could not copy. Select the link and copy it yourself.");
    }
  }

  async function remove(invite: Invite) {
    setMade(null);
    const path = `/api/teams/${team.id}/invites/${invite.id}`;
    if (await act(() => api("DELETE", path), `Removed the invite for ${invite.email}.`)) heading.current?.focus();
  }

  return (
    <section className="mt-10">
      <h2 ref={heading} tabIndex={-1}>
        Invites
      </h2>
      <form onSubmit={invite} className="panel mt-4 flex max-w-sm flex-col gap-4">
        <label className="flex flex-col gap-1">
          Email
          <input className="input" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          Role
          <RoleField value={role} onChange={setRole} />
        </label>
        <button className="button self-start" disabled={busy}>
          Make an invite link
        </button>
      </form>
      {made && (
        <div className="panel mt-4 flex max-w-sm flex-col gap-3">
          <p>
            {made.emailed
              ? `We emailed the link to ${made.email}.`
              : `It was not emailed. Send it to ${made.email} yourself.`}
          </p>
          <label className="flex flex-col gap-1">
            Invite link
            <input className="input" readOnly value={made.link} onFocus={(e) => e.target.select()} />
          </label>
          <p className="text-sm text-muted">The link is shown only now.</p>
          <button className="button-quiet self-start" onClick={() => copy(made.link)}>
            Copy the link
          </button>
          <p role="status">{copied}</p>
        </div>
      )}
      {team.invites.length === 0 && <p className="mt-4">No open invites.</p>}
      <ul className="mt-2 divide-y divide-border">
        {team.invites.map((invite) => (
          <li key={invite.id} className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
            <div className="min-w-0">
              <p className="font-medium">{invite.email}</p>
              <p className="text-sm text-muted">
                {roleName(invite.role)}, ends <Time at={invite.expires_at} />
              </p>
            </div>
            <button
              className="button-quiet self-start"
              aria-label={`Remove the invite for ${invite.email}`}
              disabled={busy}
              onClick={() => remove(invite)}
            >
              Remove invite
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Delete({ team, busy, onDelete }: { team: Team; busy: boolean; onDelete: () => void }) {
  const [typed, setTyped] = useState("");
  return (
    <form
      className="flex max-w-sm flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        onDelete();
      }}
    >
      <label className="flex flex-col gap-1">
        Type {team.name} to delete the team
        <input className="input" autoComplete="off" value={typed} onChange={(e) => setTyped(e.target.value)} />
        <Talk />
      </label>
      <p className="text-sm text-muted">This cannot be undone.</p>
      <button className="button self-start" disabled={busy || typed !== team.name}>
        Delete the team
      </button>
    </form>
  );
}
