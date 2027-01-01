"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useDrag } from "@/components/boards/use-drag";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { useRows } from "@/components/tables/use-rows";
import { type ApiError, type BookTable, type Crm, type CrmPipeline, type CrmStage, type Person, type TableRow, crmApi, api } from "@/lib/api";
import { decimalsOf, moneyShort, todayUtc } from "@/lib/crm";
import { companyOf, dealCount, dealsIn, dotOf, NO_STAGE, stageOf, sumText, valueText } from "@/lib/crm-pipeline";
import { DealCard } from "./deal-card";
import { LostDialog } from "./lost-dialog";
import { NoStageColumn } from "./no-stage-column";
import { StageColumn } from "./stage-column";
import { useAct } from "./use-act";

// Every deal, in the order of the table. The stages are read from the pipeline, not from this filter.
const ALL = { filter: { all: [] }, sort: [] };

/**
 * The deals of a CRM as a board: a column for each stage. A card is dragged, or moved with its "Move to" choice.
 * `version` counts the deals added on the page, so that the board reads them again; `onAdd` opens the New deal panel.
 */
export function PipelineBoard({ crm, deals, people, version, onAdd }: { crm: Crm; deals: BookTable; people: Person[]; version: number; onAdd: (stage: string) => void }) {
  const { fail } = useSession();
  const [pipeline, setPipeline] = useState<CrmPipeline | null>(null);
  const [loadError, setLoadError] = useState("");
  // Counts the changes made here, so that the counts and the deals are read again after each one.
  const [changes, setChanges] = useState(0);
  const [lost, setLost] = useState<TableRow | null>(null);
  // Where the focus goes back to once the board shows the card again: its new stage after a move, else its old one.
  const back = useRef<{ id: string; stage: string } | null>(null);
  const { act, busy, error, news } = useAct(() => setChanges((count) => count + 1));
  // Both counters only go up, so their sum changes with either one.
  const refresh = changes + version;
  const cards = useRows(deals.id, ALL, "", refresh);
  const area = useRef<HTMLDivElement>(null);
  const member = crm.role !== "viewer";
  const stages = pipeline?.stages ?? [];
  const stageCol = crm.roles["deals.stage"];
  const titleCol = crm.roles["deals.title"];
  const valueCol = crm.roles["deals.value"];
  const companyCol = crm.roles["deals.company"];
  const closeCol = crm.roles["deals.close_day"];
  const ownerCol = crm.roles["deals.owner"];
  const lostCol = crm.roles["deals.lost_because"];
  const lostId = crm.roles["deals.lost"];
  const wonId = crm.roles["deals.won"];
  const today = todayUtc();

  useEffect(() => {
    crmApi.pipeline(crm.id).then(setPipeline, (failure: ApiError) => setLoadError(fail(failure)));
  }, [crm.id, refresh, fail]);

  // The column a deal is shown in: its stage, or the first column when it has none.
  const listOf = (row: TableRow) => stageOf(row, stageCol, stages) ?? NO_STAGE;

  const titleOf = (row: TableRow) => {
    const title = row.cells[titleCol];
    return typeof title === "string" ? title : "";
  };

  const ownerOf = (row: TableRow) => {
    const id = row.cells[ownerCol];
    return typeof id === "string" ? people.find((person) => person.user_id === id) : undefined;
  };

  function move(row: TableRow, stage: string, reason?: string) {
    const cells: Record<string, unknown> = { [stageCol]: stage };
    if (reason !== undefined) cells[lostCol] = reason;
    back.current = { id: row.id, stage };
    return act(() => api("POST", `/api/tables/${deals.id}/rows/change`, { rows: [{ id: row.id, cells }] }), `Moved ${titleOf(row) || "the deal"}.`).then(
      (done) => {
        if (!done) back.current = { id: row.id, stage: listOf(row) };
        return done;
      },
    );
  }

  // A disabled control loses the focus, so once the board is read again the focus goes to the card, unless something
  // else has it. It waits while the Lost dialog is open.
  useEffect(() => {
    const target = back.current;
    const active = document.activeElement;
    if (!target || busy || lost || (active && active !== document.body && !active.matches(":disabled"))) return;
    const select = area.current?.querySelector<HTMLSelectElement>(`[data-list-id="${target.stage}"] [data-card-id="${target.id}"] select`);
    if (!select) return;
    back.current = null;
    select.focus();
  });

  // Moving a deal to Lost asks why first; every other stage moves at once.
  function choose(row: TableRow, stage: string) {
    if (stage === lostId) setLost(row);
    else void move(row, stage);
  }

  const { drag, start, ghost } = useDrag(area, member && !busy, (cardId, spot) => {
    const row = cards.rows.find((item) => item.id === cardId);
    // Dropping a card in the first column moves nothing: a deal cannot go back to having no stage.
    if (row && spot.listId !== NO_STAGE && listOf(row) !== spot.listId) choose(row, spot.listId);
  });
  const dragged = drag ? cards.rows.find((row) => row.id === drag.cardId) : undefined;
  const card = (row: TableRow, stageId: string | null, stage?: CrmStage) => {
    const closeValue = row.cells[closeCol];
    const closeDay = typeof closeValue === "string" && closeValue !== "" ? closeValue : null;
    const standing = stage?.stale.find((deal) => deal.id === row.id);
    return (
      <DealCard
        key={row.id}
        crm={crm}
        row={row}
        title={titleOf(row)}
        company={companyOf(row.cells[companyCol])}
        money={valueText(row.cells[valueCol], crm.currency)}
        closeDay={closeDay}
        late={closeDay !== null && closeDay < today && stageId !== wonId && stageId !== lostId}
        owner={ownerOf(row)}
        staleDays={standing ? standing.days : null}
        stages={stages}
        stageId={stageId}
        busy={busy}
        editable={member}
        dragging={drag?.cardId === row.id}
        onStart={(event) => start(event, row.id)}
        onChoose={(id) => choose(row, id)}
      />
    );
  };
  const unstaged = pipeline ? cards.rows.filter((row) => stageOf(row, stageCol, stages) === null) : [];
  // While the Lost question is open, its own failure is said inside it, where it can be seen.
  const shown = (lost ? "" : error) || loadError || cards.error;

  // The open stages are the ones that are neither won nor lost. Their totals are added as exact text amounts.
  const open = stages.filter((stage) => stage.id !== wonId && stage.id !== lostId);
  const decimals = decimalsOf(crm.currency);
  const summary = `${dealCount(open.reduce((sum, stage) => sum + stage.count, 0))} open, ${moneyShort(sumText(open.map((stage) => stage.total), decimals), crm.currency)} in all, ${moneyShort(sumText(open.map((stage) => stage.expected), decimals), crm.currency)} expected`;
  // Every page is read only when the deals are loaded and no more follow: an empty column or board is then really empty.
  const allRead = !cards.loading && !cards.error && !cards.hasMore;
  const none = pipeline && allRead && cards.rows.length === 0;

  return (
    <div className="flex flex-col gap-4">
      {news && <p role="status">{news}</p>}
      {shown && <p role="alert">{shown}</p>}
      {!pipeline && !loadError && <p role="status">Loading</p>}
      {pipeline && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-sm">
          <p>{summary}</p>
          {crm.role === "owner" && (
            <Link href={`/crm/${crm.id}?show=settings`} className="link">
              Change the chances
            </Link>
          )}
        </div>
      )}
      {none && (
        <div className="flex flex-wrap items-center gap-3">
          <p>No deals yet.</p>
          {member && (
            <button type="button" className="button" onClick={() => onAdd("")}>
              <Icon name="plus" />
              New deal
            </button>
          )}
        </div>
      )}
      <div
        role="region"
        aria-label="Stages"
        tabIndex={-1}
        ref={area}
        className="relative flex items-stretch gap-3 overflow-x-auto pb-2 snap-x snap-mandatory sm:snap-none"
      >
        <div
          ref={ghost}
          aria-hidden="true"
          hidden={!drag}
          className="pointer-events-none fixed top-0 left-0 z-50 max-w-48 rounded-md border border-border bg-background px-3 py-2 text-sm shadow-lg"
        >
          {dragged && titleOf(dragged)}
        </div>
        {pipeline && unstaged.length > 0 && <NoStageColumn count={unstaged.length}>{unstaged.map((row) => card(row, null))}</NoStageColumn>}
        {pipeline &&
          stages.map((stage, place) => {
            const list = dealsIn(cards.rows, stageCol, stage.id);
            return (
              <StageColumn
                key={stage.id}
                stage={stage}
                dot={dotOf(stage.id, place, wonId, lostId)}
                currency={crm.currency}
                staleDays={pipeline.stale_days}
                empty={allRead && list.length === 0}
                onAdd={member && stage.id !== lostId ? () => onAdd(stage.id) : undefined}
              >
                {list.map((row) => card(row, stage.id, stage))}
              </StageColumn>
            );
          })}
      </div>
      {cards.hasMore && (
        <button type="button" className="button-quiet self-start" onClick={() => void cards.more()}>
          Show more deals
        </button>
      )}
      {lost && (
        <LostDialog
          deal={titleOf(lost) || "this deal"}
          busy={busy}
          error={error}
          onSave={async (reason) => {
            if (await move(lost, lostId, reason)) setLost(null);
          }}
          onCancel={() => {
            back.current = { id: lost.id, stage: listOf(lost) };
            setLost(null);
          }}
        />
      )}
    </div>
  );
}
