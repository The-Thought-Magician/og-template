// Ably over Server-Sent Events. The token allows one channel.
// https://ably.com/docs/api/sse
import type { Client } from "./client";

export const ably: Client = ({ url, channel, token }, on) => {
  const query = new URLSearchParams({ v: "1.2", channels: channel, accessToken: token });
  const source = new EventSource(`${url}?${query}`);
  source.onopen = () => on.ready();
  source.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.name === "changed") on.change(JSON.parse(message.data));
  };
  // The browser would retry with the same token, which may have expired.
  source.onerror = () => {
    source.close();
    on.closed("later");
  };
  return () => source.close();
};
