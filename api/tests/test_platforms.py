import pytest

from app.platforms import load


def test_load_finds_a_platform_file_by_name() -> None:
    assert load("signin", "github").PLATFORM == "github"


@pytest.mark.parametrize("name", ["missing", "../auth", "Github"])
def test_load_refuses_unknown_or_unsafe_names(name: str) -> None:
    with pytest.raises(ValueError, match="There is no signin platform called"):
        load("signin", name)
