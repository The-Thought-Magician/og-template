"use client";

import { notFound, useParams, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { AiLeft } from "@/components/ai-left";
import { Ask } from "@/components/ask";
import { Icon } from "@/components/icon";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { Tabs } from "@/components/tabs";
import { Talk } from "@/components/talk";
import { Time } from "@/components/time";
import { api, type ApiError, type Invite, type Person, type Role, type Team } from "@/lib/api";
import { colourOf, initials } from "@/lib/presence";
import { roleName, ROLES } from "@/lib/roles";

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
  const params = useSearchParams();
  const [team, setTeam] = useState<Team | null>(null);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [missing, setMissing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [inviting, setInviting] = useState(false);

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
  // Two sections, each with its own address. Members see People and Settings too; only owners change things.
  const show = params.get("show") === "settings" ? "settings" : "people";
  return (
    <Page
      wide
      title={team ? team.name : "Team"}
      actions={
        owner && show === "people" ? (
          <button type="button" className="button" onClick={() => setInviting(true)}>
            <Icon name="plus" />
            Invite someone
          </button>
        ) : undefined
      }
      tabs={
        <Tabs
          label="Team sections"
          current={show}
          items={[
            { key: "people", title: "People", href: `/teams/${id}?show=people` },
            { key: "settings", title: "Settings", href: `/teams/${id}?show=settings` },
          ]}
        />
      }
    >
      <p role="status" className="mt-4">
        {news}
      </p>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!team && !error && <p className="mt-6">Loading</p>}
      {team && show === "people" && (
        <>
          <People team={team} userId={userId} busy={busy} act={act} />
          {owner && <Invites team={team} busy={busy} act={act} />}
        </>
      )}
      {team && show === "settings" && (
        <div className="flex max-w-xl flex-col gap-10">
          {owner && <Rename team={team} busy={busy} act={act} />}
          {config.ai && <AiLeft team={id} />}
          {config.ai && config.tables && <AiRows team={team} owner={owner} busy={busy} act={act} />}
          <section aria-labelledby="leave-heading" className="flex flex-col gap-6 border-t border-border pt-6">
            <h2 id="leave-heading" className="text-lg font-medium">
              Leave or delete
            </h2>
            <Ask
              label="Leave the team"
              question={`Leave ${team.name}?`}
              yes="Yes, leave"
              no="Stay"
              disabled={busy}
              onYes={() => end(`/api/teams/${id}/people/${userId}`)}
            />
            {owner && <Delete team={team} busy={busy} onDelete={() => end(`/api/teams/${id}`)} />}
          </section>
        </div>
      )}
      {team && (
        <SidePanel title="Invite someone" open={owner && inviting} onClose={() => setInviting(false)}>
          <InviteForm team={team} busy={busy} act={act} />
        </SidePanel>
      )}
    </Page>
  );
}

function Rename({ team, busy, act }: { team: Team; busy: boolean; act: Act }) {
  const [name, setName] = useState(team.name);
  return (
    <form
      className="flex max-w-md flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        act(() => api("POST", `/api/teams/${team.id}`, { name }), "Saved the name.");
      }}
    >
      <label className="field">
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
    <section aria-labelledby="ai-rows-heading">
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
    <select aria-label={label} className="input w-auto" value={value} onChange={(e) => onChange(e.target.value as Role)}>
      {ROLES.map((role) => (
        <option key={role} value={role}>
          {roleName(role)}
        </option>
      ))}
    </select>
  );
}

/** A person's initials in a small circle, in the colour that their id always gets. */
function Avatar({ id, name }: { id: string; name: string }) {
  return (
    <span aria-hidden="true" className={`flex size-7 shrink-0 items-center justify-center rounded-full text-xs font-medium ${colourOf(id)}`}>
      {initials(name)}
    </span>
  );
}

function People({ team, userId, busy, act }: { team: Team; userId: string; busy: boolean; act: Act }) {
  const heading = useRef<HTMLHeadingElement>(null);
  // The person whose details are open. Their details come from the team as it is read now, so a change shows at once.
  const [picked, setPicked] = useState<string | null>(null);
  const owner = team.role === "owner";
  const limit = team.limits?.people;
  const picking = team.people.find((person) => person.user_id === picked);

  return (
    <section>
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
      <ul className="list mt-3">
        {team.people.map((person) => {
          const words = (
            <>
              <Avatar id={person.user_id} name={person.name ?? person.email} />
              <span className="min-w-0 flex-1">
                <span className="block truncate font-medium">{person.name ?? person.email}</span>
                {person.name && <span className="block truncate text-xs text-muted">{person.email}</span>}
              </span>
              {person.user_id === userId && <span className="badge">You</span>}
              <span className="badge">{roleName(person.role)}</span>
            </>
          );
          return (
            <li key={`${person.user_id} ${person.role}`}>
              {owner ? (
                <button type="button" className="list-row" onClick={() => setPicked(person.user_id)}>
                  {words}
                </button>
              ) : (
                <div className="flex min-h-11 items-center gap-3 px-3 py-2 text-sm">{words}</div>
              )}
            </li>
          );
        })}
      </ul>
      <SidePanel title={picking ? (picking.name ?? picking.email) : ""} open={owner && picking !== undefined} onClose={() => setPicked(null)}>
        {picking && (
          <PersonDetails
            key={`${picking.user_id} ${picking.role}`}
            team={team}
            person={picking}
            self={picking.user_id === userId}
            busy={busy}
            act={act}
            onRemoved={() => {
              setPicked(null);
              heading.current?.focus();
            }}
          />
        )}
      </SidePanel>
    </section>
  );
}

/** One person's role, and removing them. Opened from the People list by an owner. */
function PersonDetails({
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
    <div className="flex flex-col gap-4">
      {person.name && <p className="text-muted">{person.email}</p>}
      <div className="flex flex-wrap items-center gap-3">
        <RoleField label={`Role of ${who}`} value={role} onChange={setRole} />
        <button
          type="button"
          className="button-quiet"
          aria-label={`Save role of ${who}`}
          disabled={busy || role === person.role}
          onClick={() => act(() => api("POST", path, { role }), `Saved the role of ${who}.`)}
        >
          Save role
        </button>
      </div>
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
  );
}

function Invites({ team, busy, act }: { team: Team; busy: boolean; act: Act }) {
  const heading = useRef<HTMLHeadingElement>(null);

  async function remove(invite: Invite) {
    const path = `/api/teams/${team.id}/invites/${invite.id}`;
    if (await act(() => api("DELETE", path), `Removed the invite for ${invite.email}.`)) heading.current?.focus();
  }

  return (
    <section className="mt-10">
      <h2 ref={heading} tabIndex={-1}>
        Invites
      </h2>
      {team.invites.length === 0 && <p className="mt-3 text-muted">No open invites.</p>}
      {team.invites.length > 0 && (
        <ul className="list mt-3">
          {team.invites.map((invite) => (
            <li key={invite.id} className="flex flex-wrap items-center justify-between gap-3 px-3 py-2">
              <div className="min-w-0">
                <p className="truncate font-medium">{invite.email}</p>
                <p className="text-xs text-muted">
                  {roleName(invite.role)}, ends <Time at={invite.expires_at} />
                </p>
              </div>
              <button
                className="button-quiet"
                aria-label={`Remove the invite for ${invite.email}`}
                disabled={busy}
                onClick={() => remove(invite)}
              >
                Remove invite
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** The form that invites someone by email, in a panel. The link is shown here once, after it is made. */
function InviteForm({ team, busy, act }: { team: Team; busy: boolean; act: Act }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [made, setMade] = useState<{ email: string; link: string; emailed: boolean } | null>(null);
  const [copied, setCopied] = useState("");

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

  return (
    <div className="flex flex-col gap-4">
      <form onSubmit={invite} className="flex flex-col gap-4">
        <label className="field">
          Email
          <input className="input" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label className="field">
          Role
          <RoleField value={role} onChange={setRole} />
        </label>
        <button className="button self-start" disabled={busy}>
          Make an invite link
        </button>
      </form>
      {made && (
        <div className="flex flex-col gap-3 border-t border-border pt-4">
          <p>
            {made.emailed
              ? `We emailed the link to ${made.email}.`
              : `It was not emailed. Send it to ${made.email} yourself.`}
          </p>
          <label className="field">
            Invite link
            <input className="input" readOnly value={made.link} onFocus={(e) => e.target.select()} />
          </label>
          <p className="text-xs text-muted">The link is shown only now.</p>
          <button className="button-quiet self-start" onClick={() => copy(made.link)}>
            Copy the link
          </button>
          <p role="status">{copied}</p>
        </div>
      )}
    </div>
  );
}

function Delete({ team, busy, onDelete }: { team: Team; busy: boolean; onDelete: () => void }) {
  const [typed, setTyped] = useState("");
  return (
    <form
      className="flex max-w-md flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        onDelete();
      }}
    >
      <label className="field">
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
