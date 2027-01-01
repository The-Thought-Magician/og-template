"""The text a reader sees in an HTML page: no scripts, styles or hidden parts, and each block on its
own line. Shared by the assistant's mail and the CRM's email log."""

import re
from html.parser import HTMLParser

# These have no end tag, so they must not be counted as open.
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
UNSEEN = {"script", "style", "head", "title", "template", "noscript"}
HIDING = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])")


class Visible(HTMLParser):
    """The text a reader would see. Nothing is fetched and comments are dropped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.open: list[tuple[str, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("br", "p", "div", "tr", "li"):
            self.parts.append("\n")
        if tag in VOID:
            return
        found = dict(attrs)
        hidden = tag in UNSEEN or "hidden" in found or bool(HIDING.search(found.get("style") or ""))
        self.open.append((tag, hidden))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("p", "div", "tr", "li"):
            self.parts.append("\n")
        for index in range(len(self.open) - 1, -1, -1):
            if self.open[index][0] == tag:
                del self.open[index:]
                return

    def handle_data(self, data: str) -> None:
        if not any(hidden for _, hidden in self.open):
            self.parts.append(data)


def html_text(html: str) -> str:
    parser = Visible()
    parser.feed(html)
    parser.close()
    return re.sub(r"\n\s*\n+", "\n\n", "".join(parser.parts)).strip()
