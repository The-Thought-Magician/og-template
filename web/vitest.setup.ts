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
    useParams: () => ({ id: url.id }),
    usePathname: () => url.pathname,
    useSearchParams: () => new URLSearchParams(url.search),
  };
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  Object.assign(url, { id: "i1", pathname: "/", search: "" });
});
