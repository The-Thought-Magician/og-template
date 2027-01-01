import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import FormPageRoute from "@/app/forms/[id]/page";
import { type FormDesign } from "@/lib/api";
import { blankDesign } from "@/lib/form-design";
import { config, json, open, user } from "./server";
import { url } from "./navigation";

const link = "https://app.example/form#token=tok123";
const embed = "https://app.example/form/embed/f1";

function share(design: FormDesign = blankDesign(), shared = false, routes: Parameters<typeof open>[1] = {}, title = "Contact") {
  Object.assign(url, { id: "f1", search: "?show=share" });
  return open(<FormPageRoute />, {
    "GET /api/config": () => json({ ...config, forms_app: true }),
    "GET /api/auth/me": () => json(user),
    "GET /api/form-apps/f1": () => json({ id: "f1", table_id: "k1", book_id: "b1", role: "owner", title, open: true, closed_by: null, shared, answers: 0, last_answer: null, design }),
    ...routes,
  });
}

const listed = { ...blankDesign(), embed_sites: ["https://site.example"] };

describe("sharing a form", () => {
  test("a form with no link offers to make one", async () => {
    share();
    expect(await screen.findByText("The form has no public link yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save the form" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Make the link" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Take the link away" })).not.toBeInTheDocument();
  });

  test("a link is made, shown once with its QR code, and says so when no site is listed", async () => {
    const user_ = userEvent.setup();
    share(blankDesign(), false, { "POST /api/forms/f1/share": () => json({ link, embed }, 201) });
    await user_.click(await screen.findByRole("button", { name: "Make the link" }));
    expect(await screen.findByText("Made the link.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Public link to this form. It is shown only now." })).toHaveValue(link);
    expect(screen.getByRole("img", { name: "QR code of the link" })).toBeInTheDocument();
    expect(screen.getByText(/list the sites in Settings first/)).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Text to put in another site's page" })).not.toBeInTheDocument();
  });

  test("with sites listed, the text that frames the form is offered with the token", async () => {
    const user_ = userEvent.setup();
    share(listed, false, { "POST /api/forms/f1/share": () => json({ link, embed }, 201) });
    await user_.click(await screen.findByRole("button", { name: "Make the link" }));
    const text = await screen.findByRole("textbox", { name: "Text to put in another site's page" });
    expect(text).toHaveValue(`<iframe src="${embed}#token=tok123" width="100%" height="700" title="Contact"></iframe>`);
    expect(screen.queryByText(/list the sites in Settings first/)).not.toBeInTheDocument();
  });

  test("a link with no embed address offers no text", async () => {
    const user_ = userEvent.setup();
    share(listed, false, { "POST /api/forms/f1/share": () => json({ link, embed: null }, 201) });
    await user_.click(await screen.findByRole("button", { name: "Make the link" }));
    expect(await screen.findByRole("img", { name: "QR code of the link" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Text to put in another site's page" })).not.toBeInTheDocument();
  });

  test("the link and the text can be copied, and a refused copy says so", async () => {
    const user_ = userEvent.setup();
    const written: string[] = [];
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (text: string) => void written.push(text) } });
    share(listed, false, { "POST /api/forms/f1/share": () => json({ link, embed }, 201) });
    await user_.click(await screen.findByRole("button", { name: "Make the link" }));
    await user_.click(screen.getByRole("textbox", { name: "Public link to this form. It is shown only now." }));
    await user_.click(await screen.findByRole("button", { name: "Copy the link" }));
    expect(await screen.findByText("Copied.")).toBeInTheDocument();
    await user_.click(screen.getByRole("textbox", { name: "Text to put in another site's page" }));
    await user_.click(screen.getByRole("button", { name: "Copy the text" }));
    expect(written).toEqual([link, expect.stringContaining("<iframe")]);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async () => Promise.reject(new Error("no")) } });
    await user_.click(screen.getByRole("button", { name: "Copy the link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not copy.");
  });

  test("a shared form makes a new link, and the old one stops", async () => {
    const user_ = userEvent.setup();
    const calls = share(blankDesign(), true, { "POST /api/forms/f1/share": () => json({ link, embed: null }, 201) });
    await user_.click(await screen.findByRole("button", { name: "Make a new link" }));
    expect(await screen.findByText("Made a new link. The old one no longer works.")).toBeInTheDocument();
    expect(calls.some((call) => call.route === "POST /api/forms/f1/share")).toBe(true);
  });

  test("the link is taken away", async () => {
    const user_ = userEvent.setup();
    share(blankDesign(), true, {
      "DELETE /api/forms/f1/share": () => new Response(null, { status: 204 }),
      "POST /api/forms/f1/share": () => json({ link, embed: null }, 201),
    });
    await user_.click(await screen.findByRole("button", { name: "Make a new link" }));
    await user_.click(await screen.findByRole("button", { name: "Take the link away" }));
    expect(await screen.findByText("Took the link away.")).toBeInTheDocument();
    expect(screen.getByText("The form has no public link yet.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Public link to this form. It is shown only now." })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Share the form" })).toHaveFocus();
  });

  test("a title with quote marks or angle brackets is kept as text in the text to paste", async () => {
    const user_ = userEvent.setup();
    share({ ...listed }, false, { "POST /api/forms/f1/share": () => json({ link, embed }, 201) }, 'A "q" & <b>');
    await user_.click(await screen.findByRole("button", { name: "Make the link" }));
    const text = await screen.findByRole("textbox", { name: "Text to put in another site's page" });
    expect(text).toHaveValue(`<iframe src="${embed}#token=tok123" width="100%" height="700" title="A &#34;q&#34; &#38; &#60;b&#62;"></iframe>`);
  });

  test("a link that cannot be made says why", async () => {
    const user_ = userEvent.setup();
    share(blankDesign(), false, { "POST /api/forms/f1/share": () => json({ detail: "Not now." }, 500) });
    await user_.click(await screen.findByRole("button", { name: "Make the link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
  });

  test("a link that cannot be taken away says why, and the link stays", async () => {
    const user_ = userEvent.setup();
    share(blankDesign(), true, { "DELETE /api/forms/f1/share": () => json({ detail: "Busy." }, 500) });
    await user_.click(await screen.findByRole("button", { name: "Take the link away" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Busy.");
    expect(screen.getByText("The form has a public link.")).toBeInTheDocument();
  });

  test("a link too long for a code says to copy it", async () => {
    const user_ = userEvent.setup();
    const long = `https://app.example/form#token=${"x".repeat(250)}`;
    share(listed, false, { "POST /api/forms/f1/share": () => json({ link: long, embed }, 201) });
    await user_.click(await screen.findByRole("button", { name: "Make the link" }));
    expect(await screen.findByText("This link is too long for a QR code. Copy the link instead.")).toBeInTheDocument();
  });
});
