"use client";

import { notFound } from "next/navigation";
import { useEffect, useState } from "react";
import { SharedBoardView } from "@/components/boards/shared-board";
import { useSession } from "@/components/session";
import { api, type ApiError, type SharedBoard } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

const DEAD = "This link does not work. It may have been switched off.";

/** A board shared by its view-only link. Nobody signs in here. */
export default function Shared() {
  const ready = useIsClient();
  const { config } = useSession();
  if (!config.boards) notFound();
  return (
    <div className="px-4 py-5 sm:px-6">
      <title>{`Shared board · ${config.app_name}`}</title>
      {ready && <Read />}
    </div>
  );
}

function Read() {
  const token = useFragmentToken();
  const { fail } = useSession();
  const [reading, setReading] = useState<{ board?: SharedBoard; failure?: string } | null>(null);

  useEffect(() => {
    if (!token) return;
    api<SharedBoard>("POST", "/api/shared", { token }).then(
      (board) => setReading({ board }),
      (error: ApiError) => setReading({ failure: error.status === 404 || error.status === 422 ? DEAD : fail(error) }),
    );
  }, [token, fail]);

  if (reading?.board) return <SharedBoardView board={reading.board} />;
  return (
    <>
      <h1 className="text-xl">Shared board</h1>
      {!token || reading?.failure ? <p role="alert">{reading?.failure ?? DEAD}</p> : <p role="status">Loading</p>}
    </>
  );
}
