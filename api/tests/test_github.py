import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.insights.github import Repository, github
from app.insights.source import Snapshot, SourceError

REPOSITORY: dict[str, Any] = {
    "full_name": "fastapi/fastapi",
    "html_url": "https://github.com/fastapi/fastapi",
    "description": "FastAPI framework, high performance, easy to learn",
    "stargazers_count": 105680,
    "forks_count": 10356,
    "open_issues_count": 41,
    "subscribers_count": 834,
    "watchers_count": 105680,
    "language": "Python",
    "license": {"key": "mit", "name": "MIT License", "spdx_id": "MIT"},
    "created_at": "2018-12-08T08:21:47Z",
    "pushed_at": "2026-12-25T15:26:02Z",
    "archived": False,
    "topics": ["api", "async", "fastapi"],
}

LANGUAGES: dict[str, Any] = {
    "Python": 4834625,
    "JavaScript": 1066,
    "Shell": 574,
    "HTML": 480,
    "CSS": 25,
}

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.mark.parametrize(
    "name",
    [
        "fastapi/fastapi",
        "a/b",
        "a-b-1/.github",
        "a/...",
        "a/x_y-z.js",
        f"{'o' * 39}/{'n' * 100}",
    ],
)
def test_repository_names_github_allows(name: str) -> None:
    assert Repository(repository=f"  {name} ").repository == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        "fastapi",
        "a/",
        "/b",
        "a/b/c",
        "https://github.com/a/b",
        "a b/c",
        "-a/x",
        "a-/x",
        "a--b/x",
        "a_b/x",
        "é/x",
        "a/é",
        "a/.",
        "a/..",
        "a/b?x=1",
        "a/b#c",
        "a/%2e%2e",
        "a/b\nc",
        f"{'o' * 40}/x",
        f"x/{'n' * 101}",
    ],
)
def test_other_repository_names_are_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="owner/name"):
        Repository(repository=name)


async def fetch(handler: Handler, repository: str = "fastapi/fastapi") -> Snapshot:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await github.fetch(client, Repository(repository=repository))


def answers(repository: object = REPOSITORY, languages: object = LANGUAGES) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        body = languages if request.url.path.endswith("/languages") else repository
        return httpx.Response(200, content=json.dumps(body))

    return handle


def values(snapshot: Snapshot) -> dict[str, str | int | float]:
    return {fact.key: fact.value for fact in snapshot.facts}


async def test_snapshot_of_a_repository() -> None:
    snapshot = await fetch(answers())
    assert snapshot.title == "fastapi/fastapi"
    assert snapshot.source_name == "GitHub"
    assert snapshot.source_url == "https://github.com/fastapi/fastapi"
    assert snapshot.fetched_at.utcoffset() is not None
    pushed = datetime(2026, 12, 25, 15, 26, 2, tzinfo=UTC)
    assert [(fact.key, fact.label, fact.value, fact.unit) for fact in snapshot.facts] == [
        ("stars", "Stars", 105680, None),
        ("forks", "Forks", 10356, None),
        ("open_issues_and_pulls", "Open issues and pull requests", 41, None),
        ("watchers", "Watchers", 834, None),
        ("language", "Main language", "Python", None),
        ("language.Python", "Share of code in Python", 100.0, "%"),
        ("language.JavaScript", "Share of code in JavaScript", 0.0, "%"),
        ("language.Shell", "Share of code in Shell", 0.0, "%"),
        ("language.HTML", "Share of code in HTML", 0.0, "%"),
        ("language.CSS", "Share of code in CSS", 0.0, "%"),
        ("licence", "Licence", "MIT License", None),
        ("created", "Created", "2018-12-08", None),
        ("last_push", "Last push", "2026-12-25", None),
        (
            "days_since_push",
            "Days since the last push",
            (snapshot.fetched_at - pushed).days,
            "days",
        ),
        ("archived", "Archived", "no", None),
        ("description", "Description", REPOSITORY["description"], None),
        ("topics", "Topics", "api, async, fastapi", None),
    ]


async def test_five_largest_languages_as_shares_of_all_code() -> None:
    languages = {"F": 1, "B": 200, "A": 400, "E": 50, "D": 99, "C": 250}
    shares = [f for f in (await fetch(answers(languages=languages))).facts if f.unit == "%"]
    assert [(fact.key, fact.value) for fact in shares] == [
        ("language.A", 40.0),
        ("language.C", 25.0),
        ("language.B", 20.0),
        ("language.D", 9.9),
        ("language.E", 5.0),
    ]


async def test_requests_go_to_the_two_fixed_endpoints() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return answers()(request)

    await fetch(handle)
    assert [str(request.url) for request in requests] == [
        "https://api.github.com/repos/fastapi/fastapi",
        "https://api.github.com/repos/fastapi/fastapi/languages",
    ]
    for request in requests:
        assert request.headers["Accept"] == "application/vnd.github+json"
        assert request.headers["User-Agent"] == "og-template"
        assert "Authorization" not in request.headers


@pytest.mark.parametrize(
    "missing",
    [
        {"language": None, "license": None, "pushed_at": None, "description": None, "topics": []},
        {"description": ""},
    ],
)
async def test_missing_values_are_left_out(missing: dict[str, Any]) -> None:
    keys = set(values(await fetch(answers(REPOSITORY | missing, languages={}))))
    gone = set(missing) - {"license", "pushed_at"}
    if "license" in missing:
        gone |= {"licence", "last_push", "days_since_push"}
    assert {"stars", "created", "archived"} <= keys
    assert not keys & gone
    assert not [key for key in keys if key.startswith("language.")]


async def test_answer_without_optional_keys() -> None:
    optional = {"language", "license", "pushed_at", "description", "topics"}
    bare = {name: value for name, value in REPOSITORY.items() if name not in optional}
    assert not set(values(await fetch(answers(bare | {"archived": True})))) & optional
    assert values(await fetch(answers(bare | {"archived": True})))["archived"] == "yes"


def moved(location: str) -> httpx.Response:
    return httpx.Response(301, headers={"Location": location})


async def test_renamed_repository() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/repos/old/name":
            return moved("https://api.github.com/repositories/160919119")
        return answers()(request)

    snapshot = await fetch(handle, "old/name")
    assert snapshot.title == "fastapi/fastapi"
    assert snapshot.source_url == "https://github.com/fastapi/fastapi"
    assert [request.url.path for request in requests] == [
        "/repos/old/name",
        "/repositories/160919119",
        "/repos/fastapi/fastapi/languages",
    ]
    assert requests[1].headers["User-Agent"] == "og-template"
    assert requests[1].headers["Accept"] == "application/vnd.github+json"


@pytest.mark.parametrize(
    "location",
    [
        "https://example.com/repos/a/b",
        "https://api.github.com.example.com/repos/a/b",
        "http://api.github.com/repos/a/b",
        "//example.com/repos/a/b",
        "https://api.github.com/repos/fastapi/fastapi",
    ],
)
async def test_redirects_stay_on_the_api_host_and_end(location: str) -> None:
    urls: list[httpx.URL] = []

    def handle(request: httpx.Request) -> httpx.Response:
        urls.append(request.url)
        return moved(location)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), follow_redirects=True
    ) as client:
        with pytest.raises(SourceError, match="^GitHub could not be reached.$"):
            await github.fetch(client, Repository(repository="fastapi/fastapi"))
    assert all((url.scheme, url.host) == ("https", "api.github.com") for url in urls)
    assert len(urls) <= 4


def failing_at(path: str, response: httpx.Response) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        return response if request.url.path.endswith(path) else answers()(request)

    return handle


async def fails_with(handler: Handler, message: str) -> None:
    with pytest.raises(SourceError) as raised:
        await fetch(handler)
    assert str(raised.value) == message


@pytest.mark.parametrize("path", ["/fastapi", "/languages"])
@pytest.mark.parametrize("status", [403, 429])
async def test_rate_limit(path: str, status: int) -> None:
    response = httpx.Response(status, headers={"x-ratelimit-remaining": "0"})
    await fails_with(
        failing_at(path, response), "GitHub's request limit is used up. Try again later."
    )


async def test_missing_or_private_repository() -> None:
    await fails_with(
        failing_at("/fastapi", httpx.Response(404)),
        "No public repository with that name was found. It may be private or misspelled.",
    )


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403),
        httpx.Response(403, headers={"x-ratelimit-remaining": "59"}),
        httpx.Response(429),
        httpx.Response(500, headers={"x-ratelimit-remaining": "0"}),
        httpx.Response(302),
    ],
)
async def test_other_status(response: httpx.Response) -> None:
    await fails_with(failing_at("/fastapi", response), "GitHub could not be reached.")


@pytest.mark.parametrize(
    "error, message",
    [
        (httpx.ReadTimeout, "GitHub took too long to answer."),
        (httpx.ConnectError, "GitHub could not be reached."),
    ],
)
async def test_no_answer(error: type[httpx.RequestError], message: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise error("failed", request=request)

    await fails_with(handle, message)


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx.Response(200, content="<html>"),
        answers({"full_name": "fastapi/fastapi"}),
        answers(REPOSITORY | {"full_name": "../.."}),
        answers(REPOSITORY | {"full_name": "a/b/../../users"}),
        answers(REPOSITORY | {"pushed_at": "2026-12-25T15:26:02"}),
        answers(languages=[]),
        answers(languages={"Python": "many"}),
        answers(languages={"Python": 0}),
    ],
)
async def test_malformed_answer(handler: Handler) -> None:
    await fails_with(handler, "GitHub sent an answer we could not read.")


def test_form_field() -> None:
    assert [field.model_dump() for field in github.fields] == [
        {"name": "repository", "label": "Repository", "placeholder": "fastapi/fastapi"}
    ]


async def test_the_largest_share_of_code_is_a_highlight() -> None:
    [highlight] = (await fetch(answers())).highlights
    assert highlight.label == "Largest share of code"
    assert highlight.value == "Python, 100 %"
    assert highlight.evidence == ["language.Python"]


async def test_languages_shown_with_equal_shares_are_all_named() -> None:
    snapshot = await fetch(answers(languages={"C": 1001, "Go": 1000, "Shell": 1}))
    [highlight] = snapshot.highlights
    assert highlight.value == "C and Go, 50 % each"
    assert highlight.evidence == ["language.C", "language.Go"]


@pytest.mark.parametrize("languages", [{}, {"Python": 5}])
async def test_nothing_to_compare(languages: dict[str, int]) -> None:
    assert (await fetch(answers(languages=languages))).highlights == []
