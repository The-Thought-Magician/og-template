"use client";

/** Video, maps, booking, forms and comments from the chosen platforms. Place them where you want them. */
import { useEffect, useRef, useState } from "react";
import type { Comments as CommentsPlatform } from "@/platforms/comments";
import type { Forms } from "@/platforms/forms";
import type { Maps, View } from "@/platforms/maps";
import { load, type Feature, type Settings, type Shown } from "@/platforms/platform";
import type { Scheduling as SchedulingPlatform } from "@/platforms/scheduling";
import type { Video as VideoPlatform } from "@/platforms/video";
import { useSession } from "./session";

type Make = (platform: unknown, input: string, title: string) => Shown;
type Props = { feature: Feature; input: string; title: string; make: Make; className?: string };

const SANDBOX = "allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-presentation";
const FAILED = "This could not load. Reload the page to try again.";

function Drawn({ render, className }: { render: (element: HTMLElement) => void | Promise<void | (() => void)>; className?: string }) {
  const element = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    // An effect can run twice, and a vendor cannot draw twice into one element.
    const child = element.current!.appendChild(document.createElement("div"));
    child.className = "h-full w-full";
    let left = false;
    let remove: void | (() => void);
    new Promise<void | (() => void)>((resolve) => resolve(render(child))).then(
      (value) => {
        if (left) value?.();
        else remove = value;
      },
      () => setFailed(true),
    );
    return () => {
      left = true;
      remove?.();
      child.remove();
    };
  }, [render]);

  return (
    <>
      <div ref={element} className={className} />
      {failed && <p role="alert">{FAILED}</p>}
    </>
  );
}

function Embed({ feature, input, title, make, className }: Props) {
  const { platforms, settings } = useSession().config;
  const name = platforms[feature];
  const [loaded, setLoaded] = useState<{ shown: Shown; company: string | null }>();
  const [failed, setFailed] = useState(false);
  const [asked, setAsked] = useState(false);

  useEffect(() => {
    if (!name) return;
    let left = false;
    load<unknown>(feature, name)
      .then((file) => {
        const shown = make(file.connect(settings as Settings), input, title);
        if (!left) setLoaded({ shown, company: shown.from === undefined ? file.PLATFORM.name : shown.from });
      })
      .catch(() => !left && setFailed(true));
    return () => {
      left = true;
    };
  }, [feature, name, settings, input, title, make]);

  if (!name) return null;
  if (failed) return <p role="alert">{FAILED}</p>;
  if (!loaded) return null;
  const { shown, company } = loaded;
  if (company && !asked) {
    return (
      <div className={`panel flex flex-col items-start justify-center gap-3 ${className}`}>
        <p className="font-medium">{title}</p>
        <p className="text-muted">This loads content from {company}, which may track you.</p>
        <button className="button" onClick={() => setAsked(true)}>
          Show
        </button>
      </div>
    );
  }
  if ("frame" in shown) {
    return (
      <iframe
        src={shown.frame}
        title={title}
        allow={shown.allow}
        sandbox={SANDBOX}
        referrerPolicy="strict-origin-when-cross-origin"
        className={`w-full border-0 ${className}`}
      />
    );
  }
  return <Drawn render={shown.render} className={className} />;
}

const video: Make = (platform, id, title) => (platform as VideoPlatform).show(id, title);
const scheduling: Make = (platform, id, title) => (platform as SchedulingPlatform).show(id, title);
const form: Make = (platform, id, title) => (platform as Forms).show(id, title);
const comments: Make = (platform, id, title) => (platform as CommentsPlatform).show(id, title);
const map: Make = (platform, view) => {
  const maps = platform as Maps;
  return { from: maps.from, render: (element) => maps.render(element, JSON.parse(view) as View) };
};

export function Video({ id, title }: { id: string; title: string }) {
  return <Embed feature="video" input={id} title={title} make={video} className="aspect-video w-full" />;
}

export function PlaceMap({ title, ...view }: View & { title: string }) {
  // Isolated, so that the map's own layers stay under the rest of the page.
  return <Embed feature="maps" input={JSON.stringify(view)} title={title} make={map} className="isolate h-96 w-full" />;
}

export function Booking({ id, title }: { id: string; title: string }) {
  return <Embed feature="scheduling" input={id} title={title} make={scheduling} className="min-h-[44rem] w-full" />;
}

export function Form({ id, title }: { id: string; title: string }) {
  return <Embed feature="forms" input={id} title={title} make={form} className="min-h-[32rem] w-full" />;
}

export function Comments({ id, title = "Comments" }: { id: string; title?: string }) {
  return <Embed feature="comments" input={id} title={title} make={comments} className="min-h-32 w-full" />;
}
