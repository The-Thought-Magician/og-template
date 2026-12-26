// Pusher Channels protocol 7, for hosted Pusher and our own server.
// https://pusher.com/docs/channels/library_auth_reference/pusher-websockets-protocol/
import { api } from "../api";
import type { Client, Retry } from "./client";

const PONG_WAIT = 30_000;

const retryFor = (code: number): Retry =>
  code >= 4000 && code < 4100 ? "never" : code >= 4200 && code < 4300 ? "now" : "later";

export const pusher: Client = ({ url, channel }, on) => {
  const socket = new WebSocket(url);
  let timer: ReturnType<typeof setTimeout>;
  let quiet = 120_000;
  let over = false;

  const stop = () => {
    over = true;
    clearTimeout(timer);
    socket.close();
  };
  const end = (retry: Retry) => {
    if (over) return;
    stop();
    on.closed(retry);
  };
  const send = (event: string, data: object) => socket.send(JSON.stringify({ event, data }));

  // A silent connection may be dead without closing, so it is asked and then given up.
  function watch() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      send("pusher:ping", {});
      timer = setTimeout(() => end("later"), PONG_WAIT);
    }, quiet);
  }

  async function subscribe(socket_id: string) {
    try {
      const auth = await api<object>("POST", "/api/realtime/auth", { socket_id, channel_name: channel });
      if (!over) send("pusher:subscribe", { channel, ...auth });
    } catch {
      end("later");
    }
  }

  // The protocol sends `data` as JSON inside the JSON.
  watch();
  socket.onclose = ({ code }) => end(retryFor(code));
  socket.onmessage = ({ data: text }) => {
    const { event, data } = JSON.parse(text);
    if (event === "pusher:connection_established") {
      const { socket_id, activity_timeout } = JSON.parse(data);
      quiet = activity_timeout * 1000;
      subscribe(socket_id);
    } else if (event === "pusher_internal:subscription_succeeded") on.ready();
    else if (event === "pusher:subscription_error") end("later");
    else if (event === "pusher:ping") send("pusher:pong", {});
    else if (event === "changed") on.change(JSON.parse(data));
    watch();
  };
  return stop;
};
