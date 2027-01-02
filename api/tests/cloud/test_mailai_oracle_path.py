"""The Oracle addresses of the mail and AI calls: served, not built, and not known. No network."""

import pytest

from app.cloud.call import Refused
from app.cloud.mailai import oracle_path as paths


def test_the_two_served_calls_name_their_service() -> None:
    assert paths.read("/20220926/actions/submitEmail") == "mail"
    assert paths.read("/20231130/actions/chat") == "ai"


@pytest.mark.parametrize("raw_path", sorted(paths.NOT_BUILT))
def test_a_call_not_built_is_refused_with_a_sentence(raw_path: str) -> None:
    with pytest.raises(Refused) as caught:
        paths.read(raw_path)
    assert caught.value.status == 501
    assert caught.value.code == "NotImplemented"
    assert caught.value.message == paths.NOT_BUILT[raw_path]


@pytest.mark.parametrize(
    "raw_path",
    [
        "/20220926/actions/submitEmail/",
        "/20220926/actions/submit%45mail",
        "/20231130/actions/chat?x=1",
        "/20231130/models",
        "/20220926",
    ],
)
def test_any_other_address_is_not_known(raw_path: str) -> None:
    with pytest.raises(Refused) as caught:
        paths.read(raw_path)
    assert caught.value.status == 404
    assert caught.value.message == "This Oracle call is not known."


def test_matches_only_the_two_versions_of_this_part() -> None:
    assert paths.matches("/20220926/actions/submitEmail")
    assert paths.matches("/20231130/actions/chat")
    assert not paths.matches("/20180608/secrets/x")
    google = "/v1/projects/p/locations/l/publishers/google/models/m:generateContent"
    assert not paths.matches(google)
