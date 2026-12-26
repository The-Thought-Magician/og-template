"""The common test every vector platform passes. Each one has a sample in samples/vectors/."""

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
from app.platforms.vectors import Vectors, key

FEATURE = "vectors"
NAMES = platform_names(FEATURE)
OWNER = UUID("11111111-1111-4111-8111-111111111111")
OTHER = UUID("22222222-2222-4222-8222-222222222222")
ID = "test-item"
VECTOR = [0.5, 0.25]
PRIVATE = [ID, str(OWNER)]


def vectors(name: str, http: httpx.AsyncClient) -> Vectors:
    return platform(FEATURE, name).connect(http)


async def run(name: str, operation: str, network: Script, id: str = ID) -> list[str]:
    async with network.client() as http:
        client = vectors(name, http)
        if operation == "add":
            await client.add(OWNER, id, VECTOR)
        elif operation == "remove":
            await client.remove(OWNER, id)
        else:
            return await client.nearest(OWNER, VECTOR, 5)
        return []


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


def test_a_key_is_of_one_owner_and_one_id() -> None:
    assert key(OWNER, "a") != key(OTHER, "a")
    assert key(OWNER, "a") != key(OWNER, "b")


@pytest.mark.parametrize("operation", ["add", "remove", "nearest"])
@pytest.mark.parametrize("name", NAMES)
async def test_each_operation_makes_the_documented_request(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script([sample[operation]], None, [])
    found = await run(name, operation, network)
    [request] = network.requests
    assert ID not in str(request.url)
    assert_request_matches(request, sample[operation]["request"])
    # The sample's answer also holds another owner's vector, which never comes out.
    assert found == ([ID] if operation == "nearest" else [])


# The answer of these to a delete says nothing that has to be read.
UNREAD_REMOVE = ["chroma", "pinecone", "qdrant", "turbopuffer", "upstash_vector", "weaviate"]


@pytest.mark.parametrize("fault", [*FAULTS, "unreadable"])
@pytest.mark.parametrize("operation", ["add", "remove", "nearest"])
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
    unread = (operation == "remove" and name in UNREAD_REMOVE) or (
        # Chroma answers a change with an empty object.
        operation == "add" and name == "chroma"
    )
    if fault == "unreadable" and unread:
        await run(name, operation, network)
        return
    with pytest.raises(PlatformError) as caught:
        await run(name, operation, network)
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


def answered(body: object, status: int = 200) -> Script:
    return Script([{"response": {"status": status, "body": body}}], None, [])


@pytest.mark.parametrize(
    ("name", "answer"),
    [
        ("qdrant", {"result": {"points": [{"payload": {}}]}}),
        ("pinecone", {"matches": "none"}),
        ("weaviate", {"data": {"Get": {"TestIndex": None}}}),
        ("milvus", {"code": 0, "data": [1]}),
        ("upstash_vector", {"result": [{}]}),
        ("turbopuffer", {"rows": [{}]}),
        ("chroma", {"metadatas": [None]}),
        ("vectorize", {"success": True, "result": {"matches": [{}]}}),
    ],
)
async def test_an_answer_of_another_shape_is_an_error(
    name: str, answer: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    with pytest.raises(PlatformError) as caught:
        await run(name, "nearest", answered(answer))
    assert caught.value.code == "unexpected_answer"


@pytest.mark.parametrize(
    ("name", "answer", "code"),
    [
        ("weaviate", [{"result": {"errors": {"error": [{"message": ID}]}}}], "refused"),
        ("milvus", {"code": 1100, "message": ID}, "1100"),
        ("vectorize", {"success": False, "errors": [{"code": 40006}]}, "40006"),
    ],
)
async def test_a_refusal_inside_a_good_answer_is_an_error(
    name: str, answer: object, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    with pytest.raises(PlatformError) as caught:
        await run(name, "add", answered(answer))
    assert caught.value.code == code
    assert ID not in str(caught.value)


async def test_weaviate_removing_what_is_not_there_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, "weaviate"))
    await run("weaviate", "remove", answered(None, 404))


async def test_a_chroma_server_without_a_key_is_called_without_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = load_sample(FEATURE, "chroma")
    use_settings(monkeypatch, sample)
    monkeypatch.delenv("CHROMA_API_KEY")
    network = Script([sample["remove"]], None, [])
    await run("chroma", "remove", network)
    assert "x-chroma-token" not in network.requests[0].headers


@pytest.mark.parametrize(
    ("name", "setting"),
    [
        ("qdrant", "QDRANT_URL"),
        ("pinecone", "PINECONE_HOST"),
        ("weaviate", "WEAVIATE_URL"),
        ("milvus", "MILVUS_URL"),
        ("upstash_vector", "UPSTASH_VECTOR_REST_URL"),
        ("chroma", "CHROMA_URL"),
    ],
)
async def test_an_address_from_a_setting_must_be_https(
    name: str, setting: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    monkeypatch.setenv(setting, "http://vectors.example.com")
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="must use https"):
            vectors(name, http)
