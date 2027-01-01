import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import Embed from "@/app/form/embed/[id]/page";
import { SiteHeader } from "@/components/chrome";
import type { FormDesign } from "@/lib/api";
import { blankDesign } from "@/lib/form-design";
import { url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open } from "./server";

const design: FormDesign = {
  ...blankDesign(),
  pages: [{ key: "one", title: "", text: "", questions: [{ key: "name", kind: "text", label: "Name", help: "", required: false, column: "c1", choices: [], rows: [], show_when: null, logic: [] }] }],
};
const show = () => json({ title: "Contact", about: "", fields: [], design });

beforeEach(() => {
  window.location.hash = "#token=abc";
});

afterEach(() => {
  window.history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  Object.assign(url, { pathname: "/" });
});

describe("the form in another site's page", () => {
  test("is not there while form apps are off", async () => {
    Object.assign(url, { pathname: "/form/embed/f1" });
    open(
      <Boundary>
        <Embed />
      </Boundary>,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("shows the form alone, with its first question, and no header", async () => {
    Object.assign(url, { pathname: "/form/embed/f1" });
    open(<Embed />, { "GET /api/config": () => json({ ...config, forms_app: true }), "POST /api/forms/show": show });
    expect(await screen.findByLabelText("Name")).toBeInTheDocument();
    expect(screen.queryByRole("banner")).not.toBeInTheDocument();
    expect(document.querySelectorAll(".p-2")).toHaveLength(1);
    expect(screen.getByLabelText("Name").closest(".p-2")).not.toBeNull();
  });

  test("works where the browser refuses to keep anything", async () => {
    Object.assign(url, { pathname: "/form/embed/f1" });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("refused");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("refused");
    });
    open(<Embed />, { "GET /api/config": () => json({ ...config, forms_app: true }), "POST /api/forms/show": show });
    expect(await screen.findByLabelText("Name")).toBeInTheDocument();
  });
});

describe("the site's header", () => {
  test("is shown on the site and left out of a framed form", () => {
    Object.assign(url, { pathname: "/" });
    const { unmount } = render(<SiteHeader><p>the header</p></SiteHeader>);
    expect(screen.getByText("the header")).toBeInTheDocument();
    unmount();
    Object.assign(url, { pathname: "/form/embed/f1" });
    render(<SiteHeader><p>the header</p></SiteHeader>);
    expect(screen.queryByText("the header")).not.toBeInTheDocument();
  });
});
