"""Google's secret calls that need no database: the addresses, the filter and the forms."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.cloud import secret_store
from app.cloud.call import Call, Refused, Request
from app.cloud.secrets import google
from app.cloud.secrets import google_filter as filters
from app.cloud.secrets import google_path as paths
from app.cloud.secrets import google_values as values
from app.config import Settings

from .conftest import SECRET

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def request(method: str, raw_path: str, query: str = "", body: bytes = b"") -> Request:
    return Request(method, raw_path, query, {}, body, "req")


def refusal(call: object) -> tuple[str, str]:
    with pytest.raises(Refused) as caught:
        call()  # type: ignore[operator]
    return caught.value.code, caught.value.message


def test_an_address_is_read_into_its_place_shape_and_action() -> None:
    # method, address, action, (project, location), item, version, verb
    cases: list[
        tuple[str, str, str, tuple[str, str | None], str | None, str | None, str | None]
    ] = [
        ("POST", "/v1/projects/p/secrets", "create_secret", ("p", None), None, None, None),
        ("GET", "/v1/projects/p/secrets/s", "get_secret", ("p", None), "s", None, None),
        (
            "GET",
            "/v1/projects/p/locations/l/secrets/s/versions/latest:access",
            "access_version",
            ("p", "l"),
            "s",
            "latest",
            "access",
        ),
        (
            "POST",
            "/v1/projects/p/secrets/s:addVersion",
            "add_version",
            ("p", None),
            "s",
            None,
            "addVersion",
        ),
        ("GET", "/v1/projects/p/locations", "list_locations", ("p", None), None, None, None),
        ("GET", "/v1/projects/p/locations/l", "get_location", ("p", "l"), None, None, None),
        (
            "GET",
            "/v1/projects/p/locations/l/operations",
            "list_operations",
            ("p", "l"),
            None,
            None,
            None,
        ),
        (
            "POST",
            "/v1/projects/p/locations/l/backups/b:restore",
            "restore_backup",
            ("p", "l"),
            "b",
            None,
            "restore",
        ),
        (
            "POST",
            "/v1/projects/p/secrets/s/versions/2:destroy",
            "change_version",
            ("p", None),
            "s",
            "2",
            "destroy",
        ),
    ]
    for method, path, action, (project, location), item, version, verb in cases:
        found = paths.route(request(method, path))
        assert found.action == action, path
        assert found.place == paths.Place(project, location), path
        assert (found.item, found.version, found.verb) == (item, version, verb), path


def test_a_place_has_the_scope_that_its_secrets_are_kept_in() -> None:
    assert paths.Place("p", None).scope == "projects/p"
    assert paths.Place("p", "l").scope == "projects/p/locations/l"


def test_an_address_that_is_not_ours_or_has_a_bad_id_is_refused() -> None:
    not_found = [
        ("GET", "/v2/projects/p/secrets"),
        ("GET", "/v1/projects/p"),
        ("GET", "/v1/projects/p/secrets/s/versions/1/x"),
        ("GET", "/v1/projects/p/secrets/s/x/y/z"),
        ("GET", "/v1/projects/p/backups"),
        ("GET", "/v1/projects/p/operations/o"),
        ("GET", "/v1/projects/p/locations/l/backups/b/x"),
        ("GET", "/v1/projects/p/locations/l/unknown"),
        ("GET", "/v1/projects/p/locations/l/secrets/s:nope"),
        ("GET", "/v1/projects/p/locations/l/secrets/s/versions/1:access:more"),
        ("DELETE", "/v1/projects/p/locations/l/operations/o"),
        ("GET", "/v1/projects/p/x"),
        ("GET", "/v1/projects/p/locations/l/x/y"),
        ("GET", "/v1/projects/p/locations/l/operations/o/z"),
    ]
    for method, path in not_found:
        code, message = refusal(lambda m=method, p=path: paths.route(request(m, p)))
        assert code == "NOT_FOUND", path
        assert message == "Method not found.", path
    bad = [
        "/v1/projects/bad@p/secrets",
        "/v1/projects/p/secrets/bad.name",
        "/v1/projects/p/secrets/%00",
        "/v1/projects/p/locations/bad%20l/secrets",
        "/v1/projects/p/locations/l/backups/b%00",
        "/v1/projects/p/locations/l/operations/%2E%2E",
    ]
    for path in bad:
        code, _ = refusal(lambda p=path: paths.route(request("GET", p)))
        assert code == "INVALID_ARGUMENT", path


def test_a_body_and_a_query_are_read_as_json_and_pairs() -> None:
    assert paths.body(request("POST", "/v1/projects/p/secrets")) == {}
    assert paths.body(request("POST", "/x", body=b'{"a": 1}')) == {"a": 1}
    code, _ = refusal(lambda: paths.body(request("POST", "/x", body=b"[1]")))
    assert code == "INVALID_ARGUMENT"
    code, _ = refusal(lambda: paths.body(request("POST", "/x", body=b"{")))
    assert code == "INVALID_ARGUMENT"
    assert paths.query(request("GET", "/x", "a=1&b=&a=2")) == {"a": "2", "b": ""}
    code, _ = refusal(lambda: paths.only({"x": 1}, frozenset({"y"})))
    assert code == "INVALID_ARGUMENT"
    assert paths.camel("version_aliases") == "versionAliases"
    assert paths.camel("labels") == "labels"


def test_a_page_size_is_a_number_the_cap_holds() -> None:
    assert paths.page_size({}, 10, 100) == 10
    assert paths.page_size({"pageSize": "0"}, 10, 100) == 10
    assert paths.page_size({"pageSize": "500"}, 10, 100) == 100
    assert paths.page_size({"pageSize": "7"}, 10, 100) == 7
    for text in ["x", "-1"]:
        code, _ = refusal(lambda t=text: paths.page_size({"pageSize": t}, 10, 100))
        assert code == "INVALID_ARGUMENT"


def test_a_page_token_whose_position_is_not_a_number_is_refused(cloud_settings: Settings) -> None:
    call = Call(request("GET", "/x"), None, cloud_settings, NOW)  # type: ignore[arg-type]
    digest = secret_store.digest("list", "p")
    for position in [{"after": "x"}, {"after": True}, {"after": -1}, {}]:
        token = secret_store.seal_page(SECRET, "google", digest, position)
        code, _ = refusal(lambda t=token: paths.page_after(call, {"pageToken": t}, digest))
        assert code == "INVALID_ARGUMENT", position
    token = secret_store.seal_page(SECRET, "google", digest, {"after": 4})
    assert paths.page_after(call, {"pageToken": token}, digest) == 4
    assert paths.page_after(call, {}, digest) is None


def test_the_filter_reads_comparisons_joins_negations_and_groups() -> None:
    record = {
        "name": "projects/p/secrets/alpha",
        "state": "ENABLED",
        "labels.team": "core",
        "labels.empty": "",
        "create_time": datetime(2027, 1, 1, tzinfo=UTC),
        "number": 3,
    }
    yes = [
        "name = projects/p/secrets/alpha",
        'name="projects/p/secrets/alpha"',
        "name != other",
        "labels.team:co",
        "labels.team:*",
        "state:ENABL",
        "create_time > 2026-12-31T00:00:00Z",
        "create_time >= 2027-01-01T00:00:00Z",
        "create_time <= 2027-01-01T00:00:00Z",
        "create_time < 2027-01-02T00:00:00Z",
        "state = ENABLED AND labels.team = core",
        "state = DISABLED OR labels.team = core",
        "(state = DISABLED OR name = projects/p/secrets/alpha) AND -labels.missing:x",
        "NOT state = DISABLED",
        "-state = DISABLED",
        'labels.team = "co\\re" OR state = ENABLED',
        "state = ENABLED labels.team = core",
        "number < 4",
        "number >= 3",
        "number > 2",
        "number <= 3",
    ]
    no = [
        "name = other",
        "labels.missing = x",
        "labels.missing:*",
        "state:zzz",
        "create_time < 2026-01-01T00:00:00Z",
        "state = ENABLED AND labels.team = ops",
        "-state = ENABLED",
        "NOT (state = ENABLED)",
        "state = DISABLED OR labels.team = ops",
        "number = 9",
    ]
    for text in yes:
        predicate = filters.compile_filter(text)
        assert predicate is not None and predicate(record), text
    missing = filters.compile_filter("missing > 1")
    assert missing is not None and missing({"missing": None}) is False
    for text in no:
        predicate = filters.compile_filter(text)
        assert predicate is not None and not predicate(record), text
    assert filters.compile_filter(None) is None
    assert filters.compile_filter("   ") is None


def test_a_filter_that_is_not_right_is_refused() -> None:
    bad = [
        "oops",
        "a = ",
        "= 1",
        "(a = 1",
        "a = 1)",
        "a = 1 OR",
        "a = (",
        "a ! 1",
        "a = 'unfinished",
        "a = 1 2",
        "a.b. = 1",
        "-",
        "a = 1 :",
        "a b = 1",
        "labels.x:",
        "1x:abc",
        "a = 1 b",
        "a = 1 (",
        "create_time > nope",
    ]
    for text in bad:
        code, _ = refusal(lambda t=text: _check_filter(t))
        assert code == "INVALID_ARGUMENT", text


def _check_filter(text: str) -> None:
    predicate = filters.compile_filter(text)
    if predicate is not None:
        predicate({"create_time": NOW})


def test_an_order_by_names_fields_and_directions() -> None:
    allowed = frozenset({"name", "create_time"})
    assert filters.compile_order(None, allowed) == []
    assert filters.compile_order("  ", allowed) == []
    assert filters.compile_order("name", allowed) == [("name", False)]
    assert filters.compile_order("create_time desc, name ASC", allowed) == [
        ("create_time", True),
        ("name", False),
    ]
    for text in ["nope", "name sideways", "name desc extra", ","]:
        code, _ = refusal(lambda t=text: filters.compile_order(t, allowed))
        assert code == "INVALID_ARGUMENT", text


def test_records_sort_by_each_key_and_keep_missing_values_last() -> None:
    records = [
        {"name": "b", "rank": 2},
        {"name": "a"},
        {"name": "c", "rank": 1},
        {"name": "a", "rank": 5},
    ]
    by_name = filters.sort_records(records, [("name", False)])
    assert [item["name"] for item in by_name] == ["a", "a", "b", "c"]
    by_rank = filters.sort_records(records, [("rank", True), ("name", False)])
    assert [item.get("rank") for item in by_rank] == [5, 2, 1, None]
    assert filters.sort_records(records, []) == records


def test_a_time_is_read_with_an_offset_and_written_in_utc() -> None:
    assert values.parse_time("2027-01-01T13:00:00+01:00", "t") == NOW
    assert values.parse_time("2027-01-01T12:00:00.123456789Z", "t").microsecond == 123456
    assert values.parse_time("2027-01-01T12:00:00.5Z", "t").microsecond == 500000
    assert values.show_time(NOW) == "2027-01-01T12:00:00Z"
    assert values.show_time(NOW + timedelta(microseconds=7)) == "2027-01-01T12:00:00.000007Z"
    for text in ["yesterday", 5, "2027-13-01T00:00:00Z", None]:
        code, _ = refusal(lambda t=text: values.parse_time(t, "t"))
        assert code == "INVALID_ARGUMENT", text


def test_a_duration_is_read_and_written_in_seconds() -> None:
    assert values.parse_duration("3600s", "d") == 3600 * 10**9
    assert values.parse_duration("1.5s", "d") == 1_500_000_000
    assert values.parse_duration("0.000000001s", "d") == 1
    assert values.show_duration(3600 * 10**9) == "3600s"
    assert values.show_duration(1_500_000_000) == "1.5s"
    assert values.show_duration(0) == "0s"
    for text in ["3600", "s", 3600, "1.0000000001s", "-1s"]:
        code, _ = refusal(lambda t=text: values.parse_duration(t, "d"))
        assert code == "INVALID_ARGUMENT", text


def test_payload_bytes_are_base64_in_either_alphabet() -> None:
    assert values.decode_data("aGk=") == b"hi"
    assert values.decode_data("-_8=") == b"\xfb\xff"
    assert values.decode_data("+/8=") == b"\xfb\xff"
    assert values.encode_data(b"hi") == "aGk="
    for text in ["!!", "a", None, 3]:
        code, _ = refusal(lambda t=text: values.decode_data(t))
        assert code == "INVALID_ARGUMENT", text


def test_the_checksum_is_castagnoli_crc32c() -> None:
    assert values.crc32c(b"123456789") == 0xE3069283
    assert values.crc32c(b"") == 0


def test_labels_and_annotations_are_checked_for_shape_and_size() -> None:
    assert values.labels_of(None) == {}
    assert values.labels_of({"env-1": "prod_2"}) == {"env-1": "prod_2"}
    assert values.annotations_of({"a.b-c_d": "x"}) == {"a.b-c_d": "x"}
    assert values.annotations_of({"k": "v" * 100}) == {"k": "v" * 100}
    for value in [{"x" * 129: "v"}, {"Ab": "v" * 129}, {"": "v"}]:
        code, _ = refusal(lambda v=value: values.labels_of(v))
        assert code == "INVALID_ARGUMENT", value
    for value in [{"a": 1}, ["a"], {"-x": "y"}, {"x" * 129: "v"}]:
        code, _ = refusal(lambda v=value: values.annotations_of(v))
        assert code == "INVALID_ARGUMENT", value
    code, _ = refusal(lambda: values.annotations_of({f"k{i:03d}": "v" * 200 for i in range(90)}))
    assert code == "INVALID_ARGUMENT"


def test_a_refusal_names_its_grpc_status_and_http_code() -> None:
    not_found = values.missing("Secret", "projects/p/secrets/s")
    assert (not_found.code, not_found.status) == ("NOT_FOUND", 404)
    denied = values.denied("secretmanager.secrets.get", "projects/p/secrets/s")
    assert denied.status == 403
    assert "or it may not exist" in denied.message
    assert values.unsupported("x").status == 501


def test_an_error_body_is_google_shaped() -> None:
    response = google.render(Refused("ALREADY_EXISTS", "made already", 409), "r1")
    assert response.status_code == 409
    assert json.loads(bytes(response.body)) == {
        "error": {"code": 409, "message": "made already", "status": "ALREADY_EXISTS"}
    }


def test_the_route_table_has_a_handler_for_every_action() -> None:
    actions = set(paths.ACTIONS.values())
    assert actions <= set(google.HANDLERS)
    assert set(google.HANDLERS) <= actions | {"refuse_rotation", "refuse_iam"}


def test_the_version_state_is_destroyed_once_a_delayed_destroy_is_due() -> None:
    from app.models import CloudSecretVersion

    version = CloudSecretVersion(
        state="DISABLED",
        settings={"scheduled_destroy_time": (NOW - timedelta(seconds=1)).isoformat()},
        created_at=NOW,
    )
    assert values.version_state(version, NOW) == "DESTROYED"
    assert values.version_state(version, NOW - timedelta(seconds=5)) == "DISABLED"
    version.settings = {}
    assert values.version_state(version, NOW) == "DISABLED"
    body = values.version_json(
        CloudSecretVersion(
            id=1,
            number=1,
            state="DISABLED",
            value=None,
            labels={},
            settings={"scheduled_destroy_time": (NOW + timedelta(hours=1)).isoformat()},
            created_at=NOW,
        ),
        "projects/p/secrets/s",
        NOW,
    )
    assert body["scheduledDestroyTime"] == "2027-01-01T13:00:00Z"
    assert body["state"] == "DISABLED"
    destroyed = values.version_json(
        CloudSecretVersion(
            id=2,
            number=2,
            state="DESTROYED",
            value=None,
            labels={},
            settings={"destroy_time": NOW.isoformat()},
            created_at=NOW,
        ),
        "projects/p/secrets/s",
        NOW,
    )
    assert destroyed["destroyTime"] == "2027-01-01T12:00:00Z"


def test_a_number_in_a_filter_must_be_a_number() -> None:
    predicate = filters.compile_filter("number = abc")
    assert predicate is not None
    code, _ = refusal(lambda: predicate({"number": 3}))
    assert code == "INVALID_ARGUMENT"
