"use client";

import { notFound, useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { CardDialog } from "@/components/boards/card-dialog";
import { Lists } from "@/components/boards/lists";
import { useBoard } from "@/components/boards/use-board";
import { useSession, useSignedIn } from "@/components/session";

export default function BoardPage() {
  const user = useSignedIn();
  if (!useSession().config.boards) notFound();
  const { id } = useParams<{ id: string }>();
  return (
    user && (
      <Suspense>
        <Detail key={id} id={id} />
      </Suspense>
    )
  );
}

function Detail({ id }: { id: string }) {
  const { config } = useSession();
  const router = useRouter();
  const params = useSearchParams();
  const { board, missing, error, news, version, act, move } = useBoard(id);
  const cardId = params.get("card");

  if (missing) notFound();

  // The other parts of the address, such as the view, stay when a card opens or closes.
  function address(query: URLSearchParams) {
    const text = query.toString();
    return text ? `/boards/${id}?${text}` : `/boards/${id}`;
  }

  function open(card: string) {
    const query = new URLSearchParams(params);
    query.set("card", card);
    router.push(address(query));
  }

  function close() {
    const query = new URLSearchParams(params);
    query.delete("card");
    router.replace(address(query));
  }

  return (
    <div className="px-4 py-10">
      <title>{`${board ? board.title : "Board"} · ${config.app_name}`}</title>
      <h1>{board ? board.title : "Board"}</h1>
      <p role="status" className="mt-4">
        {news}
      </p>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!board && !error && <p className="mt-6">Loading</p>}
      {board && <Lists board={board} act={act} move={move} onOpen={open} />}
      {board && cardId && <CardDialog board={board} cardId={cardId} version={version} act={act} move={move} onClose={close} />}
    </div>
  );
}
