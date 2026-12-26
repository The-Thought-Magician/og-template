import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { url } from "./tests/navigation";

vi.mock("next/navigation", async (original) => {
  const { router, url } = await import("./tests/navigation");
  return {
    ...(await original<typeof import("next/navigation")>()),
    useRouter: () => router,
    useParams: () => ({ id: url.id }),
    useSearchParams: () => new URLSearchParams(url.query),
  };
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  Object.assign(url, { id: "i1", query: "" });
});
