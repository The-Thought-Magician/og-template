"use client";

import { useEffect, useRef, useState } from "react";
import type { Captcha } from "@/platforms/captcha";
import { load, type Settings } from "@/platforms/platform";

/** The captcha of a form. A token works once, so a new `attempt` starts the widget again. */
export function CaptchaBox({ name, settings, attempt, onToken }: { name: string; settings: Settings; attempt: number; onToken: (token: string) => void }) {
  const element = useRef<HTMLDivElement>(null);
  const reset = useRef<() => void>(undefined);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    // An effect can run twice, and a widget cannot share its element.
    const widget = element.current!.appendChild(document.createElement("div"));
    load<Captcha>("captcha", name)
      .then((platform) => platform.connect(settings).render(widget, onToken))
      .then(
        (again) => (reset.current = again),
        () => setFailed(true),
      );
    return () => widget.remove();
  }, [name, settings, onToken]);

  useEffect(() => {
    if (attempt > 0) reset.current?.();
  }, [attempt]);

  return (
    <>
      <div ref={element} />
      {failed && <p role="alert">The captcha could not load. Reload the page to try again.</p>}
    </>
  );
}
