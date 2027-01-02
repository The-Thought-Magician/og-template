"""The sealed values and the page tokens of the secrets service, without a database. A value opens
only for its own secret and version, and with the server's own key. A page token opens only for
its own cloud and list. A secret whose time to go has come is gone."""

import json
from datetime import UTC, datetime

import pytest

from app.cloud import secret_store as store
from app.cloud.auth import box
from app.models import CloudSecret

SECRET = "a test secret of some length"
NOW = datetime(2027, 1, 1, tzinfo=UTC)


def test_a_value_opens_for_its_own_secret_and_version() -> None:
    sealed = store.seal(SECRET, b"the value", 1, 2)
    assert store.open_value(SECRET, sealed, 1, 2) == b"the value"


@pytest.mark.parametrize(("secret_id", "version_id"), [(1, 3), (4, 2)])
def test_a_value_copied_to_another_secret_or_version_does_not_open(
    secret_id: int, version_id: int
) -> None:
    sealed = store.seal(SECRET, b"the value", 1, 2)
    with pytest.raises(ValueError, match="another secret or version"):
        store.open_value(SECRET, sealed, secret_id, version_id)


def test_a_value_sealed_without_its_separator_does_not_open() -> None:
    sealed = box(SECRET).encrypt(b"secret 1 version 2")
    with pytest.raises(ValueError, match="another secret or version"):
        store.open_value(SECRET, sealed, 1, 2)


def test_a_value_does_not_open_with_another_server_secret() -> None:
    sealed = store.seal(SECRET, b"the value", 1, 2)
    with pytest.raises(ValueError, match="cannot be opened"):
        store.open_value("another secret of some length", sealed, 1, 2)


def test_a_page_token_opens_for_its_own_cloud_and_list() -> None:
    filter_digest = store.digest("aws", "prefix")
    token = store.seal_page(SECRET, "aws", filter_digest, {"after": "name-1"})
    assert store.open_page(SECRET, token, "aws", filter_digest) == {"after": "name-1"}


@pytest.mark.parametrize(
    ("cloud", "filter_digest"),
    [("google", store.digest("aws", "prefix")), ("aws", store.digest("aws", "other"))],
)
def test_a_page_token_of_another_cloud_or_list_is_refused(cloud: str, filter_digest: str) -> None:
    token = store.seal_page(SECRET, "aws", store.digest("aws", "prefix"), {})
    with pytest.raises(store.PageError, match="not for this list"):
        store.open_page(SECRET, token, cloud, filter_digest)


def test_a_page_token_that_is_not_a_token_is_refused() -> None:
    with pytest.raises(store.PageError, match="not valid"):
        store.open_page(SECRET, "not a token", "aws", store.digest("aws"))


def test_a_page_token_whose_contents_are_not_an_object_is_refused() -> None:
    filter_digest = store.digest("aws")
    token = box(SECRET).encrypt(json.dumps(["aws", filter_digest]).encode()).decode()
    with pytest.raises(store.PageError, match="not for this list"):
        store.open_page(SECRET, token, "aws", filter_digest)


def test_a_page_token_whose_position_is_not_an_object_is_refused() -> None:
    filter_digest = store.digest("aws")
    body = {"c": "aws", "f": filter_digest, "p": "name-1"}
    token = box(SECRET).encrypt(json.dumps(body).encode()).decode()
    with pytest.raises(store.PageError, match="not valid"):
        store.open_page(SECRET, token, "aws", filter_digest)


def test_a_digest_tells_one_list_from_another() -> None:
    assert store.digest("aws", 1) == store.digest("aws", 1)
    assert store.digest("aws", 1) != store.digest("aws", 2)


def test_a_secret_is_gone_from_its_time_to_go_on() -> None:
    assert store.removed(CloudSecret(purge_at=NOW), NOW)
    assert not store.removed(CloudSecret(purge_at=None), NOW)
    assert not store.removed(CloudSecret(purge_at=datetime(2027, 1, 2, tzinfo=UTC)), NOW)
