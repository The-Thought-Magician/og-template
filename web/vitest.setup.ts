import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { url } from "./tests/navigation";

// The build turns this import into font files, which tests do not have.
vi.mock("next/font/google", () => ({ Schibsted_Grotesk: () => ({ variable: "font-app" }) }));

vi.mock("next/navigation", async (original) => {
  const { router, url } = await import("./tests/navigation");
  return {
    ...(await original<typeof import("next/navigation")>()),
    useRouter: () => router,
    useParams: () => ({ id: url.id, row: url.row }),
    usePathname: () => url.pathname,
    useSearchParams: () => new URLSearchParams(url.search),
  };
});

// jsdom has no methods on <dialog>. These are the smallest stand-ins the card dialog needs.
// Tests that run without jsdom have no <dialog> at all.
if (typeof HTMLDialogElement !== "undefined") {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  };
}

afterEach(() => {
  cleanup();
  // Tests that run without jsdom have no window.
  if (typeof window !== "undefined") window.sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  Object.assign(url, { id: "i1", pathname: "/", search: "" });
});
