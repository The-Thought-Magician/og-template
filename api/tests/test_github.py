import pytest
from pydantic import ValidationError

from app.insights.github import Repository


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
