// Azure Web PubSub as a plain WebSocket: it receives what is sent to the user in its token.
// https://learn.microsoft.com/en-us/azure/azure-web-pubsub/reference-json-webpubsub-subprotocol
import type { Client } from "./client";

export const azure: Client = ({ url }, on) => {
  const socket = new WebSocket(url);
  let over = false;
  socket.onopen = () => on.ready();
  socket.onmessage = ({ data: text }) => {
    const { event, data } = JSON.parse(text);
    if (event === "changed") on.change(data);
  };
  socket.onclose = () => {
    if (!over) on.closed("later");
  };
  return () => {
    over = true;
    socket.close();
  };
};
