"""MTA-STS paths the other tests do not reach: policy files that are refused (too large, wrong
version, unknown or missing mode, a max_age that is not a number or is out of range, no mx line),
an mx line that is not a policy line, exact and wildcard MX matches, the HTTPS fetch (status,
content type, size), and the cache: a policy is kept until it expires or its id changes, a failed
fetch means no policy, and a policy that turns off is dropped from the cache."""

import httpx
import pytest

from app.mailserver import mta_sts
from tests.mailserver.fakes import FakeLookup

ENFORCE = "version: STSv1\nmode: enforce\nmx: mx.example.com\nmax_age: 600\n"


def _lookup(record: str) -> FakeLookup:
    return FakeLookup(txt={"_mta-sts.example.com": [record]})


def test_policy_file_is_read_with_its_mode_hosts_and_age() -> None:
    policy = mta_sts.parse_policy(ENFORCE)
    assert policy == mta_sts.Policy("enforce", ("mx.example.com",), 600)


def test_policy_file_larger_than_the_limit_is_refused() -> None:
    with pytest.raises(mta_sts.PolicyError, match="too large"):
        mta_sts.parse_policy("version: STSv1\nmode: none\n" + "x" * mta_sts.MAX_POLICY_BYTES)


def test_policy_needs_version_stsv1() -> None:
    with pytest.raises(mta_sts.PolicyError, match="the version is not STSv1"):
        mta_sts.parse_policy("version: STSv2\nmode: none\n")


def test_policy_needs_exactly_one_known_mode() -> None:
    with pytest.raises(mta_sts.PolicyError, match="the mode is missing or not known"):
        mta_sts.parse_policy("version: STSv1\nmode: maybe\n")
    with pytest.raises(mta_sts.PolicyError, match="the mode is missing or not known"):
        mta_sts.parse_policy("version: STSv1\nmode: none\nmode: none\n")


def test_line_without_a_colon_is_ignored() -> None:
    policy = mta_sts.parse_policy("garbage\nversion: STSv1\nmode: none\n")
    assert policy.mode == "none"


def test_max_age_that_is_not_a_number_is_refused() -> None:
    with pytest.raises(mta_sts.PolicyError, match="max_age is not a number"):
        mta_sts.parse_policy("version: STSv1\nmode: none\nmax_age: soon\n")


def test_max_age_above_one_year_is_refused() -> None:
    with pytest.raises(mta_sts.PolicyError, match="max_age is out of range"):
        mta_sts.parse_policy("version: STSv1\nmode: none\nmax_age: 31557601\n")


def test_enforce_policy_needs_an_mx_line() -> None:
    with pytest.raises(mta_sts.PolicyError, match="no mx line"):
        mta_sts.parse_policy("version: STSv1\nmode: enforce\n")


def test_wildcard_mx_covers_one_label_only() -> None:
    policy = mta_sts.Policy("enforce", ("*.example.com",), 60)
    assert mta_sts.mx_allowed(policy, "mx1.example.com.") is True
    assert mta_sts.mx_allowed(policy, "a.b.example.com") is False
    assert mta_sts.mx_allowed(policy, "example.com") is False


def test_exact_mx_must_match_the_host() -> None:
    policy = mta_sts.Policy("enforce", ("mx.example.com",), 60)
    assert mta_sts.mx_allowed(policy, "MX.example.com") is True
    assert mta_sts.mx_allowed(policy, "mx2.example.com") is False


def _mock_http(monkeypatch: pytest.MonkeyPatch, response: httpx.Response) -> None:
    real = httpx.AsyncClient

    def client(timeout: float, follow_redirects: bool) -> httpx.AsyncClient:
        transport = httpx.MockTransport(lambda request: response)
        return real(timeout=timeout, follow_redirects=follow_redirects, transport=transport)

    monkeypatch.setattr(httpx, "AsyncClient", client)


async def test_fetch_returns_the_policy_text(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_http(
        monkeypatch,
        httpx.Response(200, text=ENFORCE, headers={"content-type": "text/plain; charset=utf-8"}),
    )
    assert await mta_sts.http_get("https://mta-sts.example.com/.well-known/mta-sts.txt") == ENFORCE


async def test_fetch_that_is_not_status_200_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_http(monkeypatch, httpx.Response(404, text="gone"))
    with pytest.raises(mta_sts.PolicyError, match="status 200"):
        await mta_sts.http_get("https://mta-sts.example.com/.well-known/mta-sts.txt")


async def test_fetch_that_is_not_text_plain_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_http(
        monkeypatch, httpx.Response(200, text=ENFORCE, headers={"content-type": "text/html"})
    )
    with pytest.raises(mta_sts.PolicyError, match="not text/plain"):
        await mta_sts.http_get("https://mta-sts.example.com/.well-known/mta-sts.txt")


async def test_fetch_larger_than_the_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    big = "x" * (mta_sts.MAX_POLICY_BYTES + 1)
    _mock_http(monkeypatch, httpx.Response(200, text=big, headers={"content-type": "text/plain"}))
    with pytest.raises(mta_sts.PolicyError, match="too large"):
        await mta_sts.http_get("https://mta-sts.example.com/.well-known/mta-sts.txt")


async def test_no_id_record_means_no_policy() -> None:
    sts = mta_sts.Sts(FakeLookup(), fetch=_never_fetch)
    assert await sts.policy("example.com") is None


async def _never_fetch(url: str) -> str:
    raise AssertionError(f"no policy should be fetched, got {url}")


async def test_failed_fetch_means_no_policy() -> None:
    async def refused(url: str) -> str:
        raise mta_sts.PolicyError("the policy is not served with status 200")

    sts = mta_sts.Sts(_lookup("v=STSv1; id=1"), fetch=refused)
    assert await sts.policy("example.com") is None


async def test_network_error_while_fetching_means_no_policy() -> None:
    async def unreachable(url: str) -> str:
        raise httpx.ConnectError("no route")

    sts = mta_sts.Sts(_lookup("v=STSv1; id=1"), fetch=unreachable)
    assert await sts.policy("example.com") is None


async def test_policy_is_cached_until_it_expires() -> None:
    fetched: list[str] = []
    now = [1000.0]

    async def fetch(url: str) -> str:
        fetched.append(url)
        return ENFORCE

    sts = mta_sts.Sts(_lookup("v=STSv1; id=1"), fetch=fetch, clock=lambda: now[0])
    first = await sts.policy("example.com")
    again = await sts.policy("example.com")
    assert first == again == mta_sts.Policy("enforce", ("mx.example.com",), 600)
    assert len(fetched) == 1
    now[0] += 601
    await sts.policy("example.com")
    assert len(fetched) == 2


async def test_new_policy_id_fetches_the_policy_again() -> None:
    fetched: list[str] = []

    async def fetch(url: str) -> str:
        fetched.append(url)
        return ENFORCE

    lookup = FakeLookup(txt={"_mta-sts.example.com": ["v=STSv1; id=1"]})
    sts = mta_sts.Sts(lookup, fetch=fetch)
    await sts.policy("example.com")
    lookup.texts["_mta-sts.example.com"] = ["v=STSv1; id=2"]
    await sts.policy("example.com")
    assert fetched == [
        "https://mta-sts.example.com/.well-known/mta-sts.txt",
        "https://mta-sts.example.com/.well-known/mta-sts.txt",
    ]


async def test_policy_that_turns_off_is_dropped_from_the_cache() -> None:
    texts = [ENFORCE, "version: STSv1\nmode: none\nmax_age: 600\n", ENFORCE]
    served: list[str] = []

    async def fetch(url: str) -> str:
        served.append(url)
        return texts.pop(0)

    lookup = FakeLookup(txt={"_mta-sts.example.com": ["v=STSv1; id=1"]})
    sts = mta_sts.Sts(lookup, fetch=fetch)
    assert await sts.policy("example.com") is not None
    lookup.texts["_mta-sts.example.com"] = ["v=STSv1; id=2"]
    assert await sts.policy("example.com") is None
    lookup.texts["_mta-sts.example.com"] = ["v=STSv1; id=3"]
    assert await sts.policy("example.com") is not None
    assert len(served) == 3


async def test_policy_with_zero_max_age_is_not_cached() -> None:
    fetched: list[str] = []

    async def fetch(url: str) -> str:
        fetched.append(url)
        return "version: STSv1\nmode: enforce\nmx: mx.example.com\nmax_age: 0\n"

    sts = mta_sts.Sts(_lookup("v=STSv1; id=1"), fetch=fetch)
    assert await sts.policy("example.com") is None
    assert await sts.policy("example.com") is None
    assert len(fetched) == 2


def test_record_without_an_id_has_no_id() -> None:
    assert mta_sts.record_id(["v=STSv1"]) is None
    assert mta_sts.record_id(["v=STSv1; id="]) is None
