// Mercure read with fetch, because the hub takes the token only in a header.
// https://mercure.rocks/spec
import type { Client } from "./client";

export const mercure: Client = ({ url, token }, on) => {
  const stop = new AbortController();

  async function read() {
    const response = await fetch(url, {
      method: "GET",
      headers: { authorization: `Bearer ${token}` },
      signal: stop.signal,
    });
    if (!response.ok) return;
    on.ready();
    const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
    let text = "";
    for (let part = await reader.read(); !part.done; part = await reader.read()) {
      const lines = (text + part.value).split("\n");
      text = lines.pop()!;
      // We publish one line of JSON, so each data line is a whole event.
      for (const line of lines.filter((each) => each.startsWith("data: "))) {
        const { event, data } = JSON.parse(line.slice(6));
        if (event === "changed") on.change(data);
      }
    }
  }

  const ended = () => {
    if (!stop.signal.aborted) on.closed("later");
  };
  read().then(ended, ended);
  return () => stop.abort();
};
