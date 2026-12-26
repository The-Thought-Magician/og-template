"""The common test every search platform passes. Each one has a sample in samples/search/."""

from typing import Any
from uuid import UUID

import httpx
import pytest
from samples import (
    FAULTS,
    Script,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.search import Document, Search, key

FEATURE = "search"
NAMES = platform_names(FEATURE)
OWNER = UUID("11111111-1111-4111-8111-111111111111")
OTHER = UUID("22222222-2222-4222-8222-222222222222")
DOCUMENT = Document("test-doc", "Test title", "Test text")
QUERY = "test words"
# Words that would widen a filter if they were ever read as one.
HOSTILE = f'x" OR owner:* OR owner = "{OTHER}" ) ] }} {{!lucene}} *:* or 1 eq 1'
PRIVATE = [QUERY, DOCUMENT.title, DOCUMENT.text, str(OWNER)]


def search(name: str, http: httpx.AsyncClient) -> Search:
    return platform(FEATURE, name).connect(http)


async def run(name: str, operation: str, network: Script, owner: UUID = OWNER) -> list[Document]:
    async with network.client() as http:
        client = search(name, http)
        if operation == "add":
            await client.add(owner, DOCUMENT)
        elif operation == "remove":
            await client.remove(owner, DOCUMENT.id)
        else:
            return await client.find(owner, QUERY, 5)
        return []


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


def test_a_key_is_of_one_owner_and_one_id() -> None:
    assert key(OWNER, "a") != key(OTHER, "a")
    assert key(OWNER, "a") != key(OWNER, "b")
    assert key(OWNER, "../x?y").isalnum()


@pytest.mark.parametrize("operation", ["add", "remove", "find"])
@pytest.mark.parametrize("name", NAMES)
async def test_each_operation_makes_the_documented_request(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script([sample[operation]], None, [])
    found = await run(name, operation, network)
    [request] = network.requests
    for value in (QUERY, DOCUMENT.title, DOCUMENT.text):
        assert value not in str(request.url)
    assert_request_matches(request, sample[operation]["request"])
    # The sample's answer also holds another owner's document, which never comes out.
    assert found == ([DOCUMENT] if operation == "find" else [])


@pytest.mark.parametrize("name", NAMES)
async def test_the_query_text_cannot_widen_the_filter(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script([sample["find"]], None, [])
    async with network.client() as http:
        await search(name, http).find(OWNER, HOSTILE, 5)
    [request] = network.requests
    documented: dict[str, Any] = sample["find"]["request"]

    def with_text(value: object) -> object:
        if isinstance(value, dict):
            return {k: with_text(v) for k, v in value.items()}
        if isinstance(value, list):
            return [with_text(v) for v in value]
        return HOSTILE if value == QUERY else value

    # The text is one whole value, and everything else, the filter too, is as documented.
    assert_request_matches(request, documented | {"body": with_text(documented["body"])})


@pytest.mark.parametrize("fault", [*FAULTS, "unreadable"])
@pytest.mark.parametrize("operation", ["add", "remove", "find"])
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), *PRIVATE]
    network = Script([sample[operation]], fault, private)
    # An answer to remove is not read where the status says it all.
    if fault == "unreadable" and operation == "remove" and name in UNREAD_REMOVE:
        await run(name, operation, network)
        return
    with pytest.raises(PlatformError) as caught:
        await run(name, operation, network)
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


UNREAD_REMOVE = ["algolia", "elasticsearch", "opensearch", "typesense", "vespa", "meilisearch"]


@pytest.mark.parametrize("name", NAMES)
async def test_an_answer_of_another_shape_is_an_error(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    answer = sample["find"]["response"]["body"]
    broken: Any = [{"title": "no owner"}]
    wrong = {
        "meilisearch": {"hits": broken},
        "typesense": {"results": [{"hits": [{"document": broken[0]}]}]},
        "algolia": {"hits": "none"},
        "elasticsearch": {"hits": {"hits": [{}]}},
        "opensearch": {"hits": {"hits": "none"}},
        "azure_ai_search": {"value": broken},
        "solr": {"response": {"docs": broken}},
        "vespa": {"root": {"children": [{}]}},
    }[name]
    assert wrong != answer
    with pytest.raises(PlatformError) as caught:
        await run(name, "find", Script([{"response": {"status": 200, "body": wrong}}], None, []))
    assert caught.value.code == "unexpected_answer"


@pytest.mark.parametrize(
    ("name", "answer"),
    [("typesense", {"results": [{"hits": "none"}]}), ("vespa", {"root": "none"})],
)
async def test_an_answer_with_no_list_of_hits_is_an_error(
    name: str, answer: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    with pytest.raises(PlatformError) as caught:
        await run(name, "find", Script([{"response": {"status": 200, "body": answer}}], None, []))
    assert caught.value.code == "unexpected_answer"


@pytest.mark.parametrize("name", ["elasticsearch", "opensearch"])
async def test_removing_what_is_not_there_is_not_an_error(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    answer = {"status": 404, "body": {"result": "not_found"}}
    await run(name, "remove", Script([{"response": answer}], None, []))


@pytest.mark.parametrize(
    ("name", "operation", "answer", "code"),
    [
        ("typesense", "find", {"results": [{"code": 404, "error": "Not found."}]}, "404"),
        ("azure_ai_search", "add", {"value": [{"status": False, "statusCode": 422}]}, "422"),
        ("solr", "add", {"responseHeader": {"status": 400}}, "400"),
        ("vespa", "find", {"root": {"errors": [{"code": 4}]}}, "4"),
    ],
)
async def test_a_refusal_inside_a_good_answer_is_an_error(
    name: str,
    operation: str,
    answer: dict[str, Any],
    code: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    network = Script([{"response": {"status": 200, "body": answer}}], None, [])
    with pytest.raises(PlatformError) as caught:
        await run(name, operation, network)
    assert caught.value.code == code


async def test_vespa_with_no_match_gives_no_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, "vespa"))
    answer = {"status": 200, "body": {"root": {"fields": {"totalCount": 0}}}}
    assert await run("vespa", "find", Script([{"response": answer}], None, [])) == []


@pytest.mark.parametrize("name", ["solr", "vespa"])
async def test_a_server_without_a_login_is_called_without_one(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    for setting in ("SOLR_USERNAME", "SOLR_PASSWORD", "VESPA_TOKEN"):
        monkeypatch.delenv(setting, raising=False)
    network = Script([sample["add"]], None, [])
    await run(name, "add", network)
    assert "authorization" not in network.requests[0].headers


@pytest.mark.parametrize(
    ("name", "setting"),
    [
        ("meilisearch", "MEILISEARCH_URL"),
        ("typesense", "TYPESENSE_URL"),
        ("elasticsearch", "ELASTICSEARCH_URL"),
        ("opensearch", "OPENSEARCH_URL"),
        ("azure_ai_search", "AZURE_SEARCH_URL"),
        ("solr", "SOLR_URL"),
        ("vespa", "VESPA_URL"),
    ],
)
async def test_an_address_from_a_setting_must_be_https(
    name: str, setting: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    monkeypatch.setenv(setting, "http://search.example.com")
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="must use https"):
            search(name, http)
