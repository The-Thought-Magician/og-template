// Centrifugo's JSON protocol. The server subscribes the channel named in the token.
// https://centrifugal.dev/docs/transports/client_protocol
import type { Client, Retry } from "./client";

// Time allowed past the server's ping before the connection is taken to be dead.
const SPARE = 10_000;

const retryFor = (code: number): Retry => {
  if (code === 3005) return "now"; // the token expired
  return (code >= 3500 && code < 4000) || (code >= 4500 && code < 5000) ? "never" : "later";
};

export const centrifugo: Client = ({ url, token }, on) => {
  const socket = new WebSocket(url);
  let timer: ReturnType<typeof setTimeout>;
  let quiet = 30_000;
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
  function watch() {
    clearTimeout(timer);
    timer = setTimeout(() => end("later"), quiet + SPARE);
  }

  watch();
  socket.onopen = () => socket.send(JSON.stringify({ id: 1, connect: { token } }));
  socket.onclose = ({ code }) => end(retryFor(code));
  socket.onmessage = ({ data: text }) => {
    for (const line of String(text).split("\n")) {
      const reply = JSON.parse(line);
      if (reply.error) end("later");
      else if (reply.connect) {
        quiet = reply.connect.ping * 1000;
        on.ready();
      } else if (reply.push?.pub?.data.event === "changed") on.change(reply.push.pub.data.data);
      // An empty message is the server's ping.
      else if (!reply.push) socket.send("{}");
    }
    watch();
  };
  return stop;
};
