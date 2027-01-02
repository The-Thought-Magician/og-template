"""The checks on what a caller sends to Oracle Functions, with no database and no network."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_functions_rows as rows
from app.cloud.compute import oracle_functions_shape as shape
from app.cloud.compute.tables_oracle_functions import (
    OracleFunction,
    OracleFunctionApp,
    OracleFunctionWork,
)
from app.config import Settings

NOW = datetime(2027, 1, 1, 12, 0, 0, 123000, tzinfo=UTC)
IMAGE = {"sourceType": "CONTAINER_IMAGE", "image": "registry.example/fn:1"}


def refused(code: str, work: Any) -> Refused:
    with pytest.raises(Refused) as caught:
        work()
    assert caught.value.code == code
    return caught.value


def test_body_must_be_a_json_object() -> None:
    assert shape.body_object(b"") == {}
    refused("InvalidParameter", lambda: shape.body_object(b"[1]"))
    refused("InvalidParameter", lambda: shape.body_object(b"{not json"))


def test_stamp_is_utc_with_milliseconds() -> None:
    assert shape.stamp(NOW) == "2027-01-01T12:00:00.123Z"


def test_ids_have_the_cloud_prefix_and_differ() -> None:
    first, second = shape.new_id(shape.APP_OCID), shape.new_id(shape.APP_OCID)
    assert first.startswith("ocid1.fnapp.oc1..") and first != second


def test_compartment_must_be_an_ocid() -> None:
    assert shape.compartment_of("ocid1.compartment.oc1..abc") == "ocid1.compartment.oc1..abc"
    refused("InvalidParameter", lambda: shape.compartment_of("compartment-one"))
    refused("InvalidParameter", lambda: shape.compartment_of(None))


def test_names_are_text_without_control_characters() -> None:
    assert shape.text_of("fn-one", "displayName") == "fn-one"
    refused("InvalidParameter", lambda: shape.text_of("", "displayName"))
    refused("InvalidParameter", lambda: shape.text_of("a\nb", "displayName"))
    refused("InvalidParameter", lambda: shape.text_of("x" * 256, "displayName"))
    refused("InvalidParameter", lambda: shape.text_of(3, "displayName"))


def test_whole_numbers_are_checked_and_bools_are_refused() -> None:
    assert shape.whole(5, 1, 10, "limit") == 5
    refused("InvalidParameter", lambda: shape.whole(True, 1, 10, "limit"))
    refused("InvalidParameter", lambda: shape.whole(11, 1, 10, "limit"))
    refused("InvalidParameter", lambda: shape.whole("5", 1, 10, "limit"))


def test_config_keys_are_variable_names_and_values_are_text() -> None:
    assert shape.config_of({"MY_SETTING": "on"}) == {"MY_SETTING": "on"}
    assert shape.config_of(None) == {}
    refused("InvalidParameter", lambda: shape.config_of({"bad key": "x"}))
    refused("InvalidParameter", lambda: shape.config_of({"OK": 1}))
    refused("InvalidParameter", lambda: shape.config_of({"OK": "x" * 5000}))
    refused("InvalidParameter", lambda: shape.config_of({f"K{i}": "v" for i in range(65)}))


def test_tags_have_limits() -> None:
    assert shape.freeform_of({"team": "a"}) == {"team": "a"}
    refused("InvalidParameter", lambda: shape.freeform_of({"team": 1}))
    refused("InvalidParameter", lambda: shape.freeform_of({"k" * 257: "v"}))
    assert shape.defined_of({"ns": {"key": "v"}}) == {"ns": {"key": "v"}}
    refused("InvalidParameter", lambda: shape.defined_of({"ns": "not an object"}))


def test_off_refuses_anything_that_is_not_empty() -> None:
    shape.off(None, "no")
    shape.off([], "no")
    shape.off(False, "no")
    refused("MethodNotImplemented", lambda: shape.off(["subnet"], "Subnets are not built."))


def test_application_refuses_features_it_does_not_build() -> None:
    refused(
        "MethodNotImplemented",
        lambda: shape.application_fields({"subnetIds": ["ocid1.subnet.oc1..x"]}),
    )
    refused("MethodNotImplemented", lambda: shape.application_fields({"syslogUrl": "tcp://x"}))
    refused(
        "MethodNotImplemented",
        lambda: shape.application_fields({"logging": {"lineFormat": "JSON"}}),
    )
    refused(
        "MethodNotImplemented",
        lambda: shape.application_fields({"traceConfig": {"isEnabled": True}}),
    )
    refused("MethodNotImplemented", lambda: shape.application_fields({"shape": "GENERIC_ARM"}))
    refused(
        "MethodNotImplemented",
        lambda: shape.application_fields({"imagePolicyConfig": {"isPolicyEnabled": True}}),
    )
    refused("InvalidParameter", lambda: shape.application_fields({"unknownField": 1}))


def test_application_defaults_are_stored() -> None:
    fields = shape.application_fields({"config": {"A": "1"}})
    assert fields["shape"] == "GENERIC_X86"
    assert fields["traceConfig"] == {"isEnabled": False}
    assert fields["imagePolicyConfig"] == {"isPolicyEnabled": False, "keyDetails": []}
    assert fields["config"] == {"A": "1"}


def test_only_a_container_image_is_a_source() -> None:
    assert shape.source_of(dict(IMAGE))["image"] == "registry.example/fn:1"
    refused("MethodNotImplemented", lambda: shape.source_of({"sourceType": "PRE_BUILT_FUNCTIONS"}))
    refused("MethodNotImplemented", lambda: shape.source_of({"sourceType": "ARCHIVE"}))
    refused("InvalidParameter", lambda: shape.source_of({"sourceType": "OTHER"}))
    refused("InvalidParameter", lambda: shape.source_of("image"))
    refused(
        "InvalidParameter",
        lambda: shape.source_of({"sourceType": "CONTAINER_IMAGE", "image": "-bad"}),
    )
    refused(
        "InvalidParameter",
        lambda: shape.source_of(
            {"sourceType": "CONTAINER_IMAGE", "image": "a:1", "imageDigest": "sha256:xyz"}
        ),
    )
    digest = "sha256:" + "a" * 64
    assert (
        shape.source_of({"sourceType": "CONTAINER_IMAGE", "image": "a:1", "imageDigest": digest})[
            "imageDigest"
        ]
        == digest
    )


def test_function_needs_a_source_and_gets_defaults() -> None:
    refused("InvalidParameter", lambda: shape.function_fields({}, None))
    fields = shape.function_fields({"sourceDetails": dict(IMAGE)}, None)
    assert fields["memoryInMBs"] == shape.DEFAULT_MEMORY
    assert fields["timeoutInSeconds"] == shape.DEFAULT_TIMEOUT
    assert fields["provisionedConcurrencyConfig"] == {"strategy": "NONE"}
    assert fields["failureDestination"] == {"kind": "NONE"}


def test_function_limits_and_unbuilt_parts() -> None:
    base = {"sourceDetails": dict(IMAGE)}
    refused("InvalidParameter", lambda: shape.function_fields(base | {"memoryInMBs": 64}, None))
    refused(
        "InvalidParameter", lambda: shape.function_fields(base | {"timeoutInSeconds": 301}, None)
    )
    refused(
        "MethodNotImplemented",
        lambda: shape.function_fields(base | {"detachedModeTimeoutInSeconds": 5}, None),
    )
    refused(
        "MethodNotImplemented",
        lambda: shape.function_fields(
            base | {"provisionedConcurrencyConfig": {"strategy": "CONSTANT"}}, None
        ),
    )
    refused(
        "MethodNotImplemented",
        lambda: shape.function_fields(base | {"successDestination": {"kind": "QUEUE"}}, None),
    )
    refused(
        "InvalidParameter", lambda: shape.function_fields(base | {"shape": "GENERIC_X86"}, None)
    )


def test_update_keeps_the_stored_values_it_does_not_send() -> None:
    current = shape.function_fields({"sourceDetails": dict(IMAGE), "timeoutInSeconds": 45}, None)
    updated = shape.function_fields({"memoryInMBs": 256}, current)
    assert updated["timeoutInSeconds"] == 45
    assert updated["memoryInMBs"] == 256
    assert "sourceDetails" not in updated


def test_json_shapes_of_the_stored_rows() -> None:
    app = OracleFunctionApp(
        id=shape.APP_OCID + "1",
        compartment_id="ocid1.compartment.oc1..c",
        display_name="app-one",
        lifecycle_state="ACTIVE",
        body={"config": {"A": "1"}},
        time_created=NOW,
        time_updated=NOW,
    )
    out = shape.app_json(app)
    assert (
        out["config"] == {"A": "1"} and out["subnetIds"] == [] and out["timeCreated"].endswith("Z")
    )
    function = OracleFunction(
        id=shape.FUNCTION_OCID + "1",
        application_id=app.id,
        display_name="fn-one",
        lifecycle_state="ACTIVE",
        body={
            "compartmentId": "ocid1.compartment.oc1..c",
            "sourceDetails": IMAGE,
            "memoryInMBs": 256,
        },
        time_created=NOW,
        time_updated=NOW,
    )
    out = shape.function_json(function, "http://127.0.0.1:8000")
    assert out["invokeEndpoint"] == "http://127.0.0.1:8000" and out["memoryInMBs"] == 256
    assert (
        out["compartmentId"] == "ocid1.compartment.oc1..c"
        and out["detachedModeTimeoutInSeconds"] is None
    )


@pytest.mark.parametrize(
    ("operation", "entity"),
    [("CREATE_FUNCTION", "function"), ("DELETE_APPLICATION", "application")],
)
def test_work_request_names_its_entity(operation: str, entity: str) -> None:
    work = OracleFunctionWork(
        id=shape.WORK_OCID + "1",
        compartment_id="ocid1.compartment.oc1..c",
        operation=operation,
        resource_id="ocid1.fnfunc.oc1..x",
        status="SUCCEEDED",
        time_accepted=NOW,
        time_finished=NOW,
    )
    out = shape.work_json(work)
    assert out["resources"][0]["entityType"] == entity and out["status"] == "SUCCEEDED"


def test_tags_and_shapes_take_only_their_own_forms() -> None:
    assert shape.freeform_of(None) == {}
    assert shape.freeform_of({"a": "b"}) == {"a": "b"}
    refused("InvalidParameter", lambda: shape.freeform_of("x"))
    refused("InvalidParameter", lambda: shape.freeform_of({"a": 1}))
    assert shape.defined_of(None) == {}
    refused("InvalidParameter", lambda: shape.defined_of(["x"]))
    refused("InvalidParameter", lambda: shape.defined_of({"ns": "x"}))
    huge = {"ns": {"k": "x" * (shape.TAG_VALUE_MAX * shape.TAG_MAX + 1)}}
    refused("InvalidParameter", lambda: shape.defined_of(huge))
    assert shape.shape_of(None) == "GENERIC_X86"
    refused("MethodNotImplemented", lambda: shape.shape_of("GENERIC_ARM"))
    refused("InvalidParameter", lambda: shape.shape_of("GENERIC_SPARC"))


def test_a_switch_is_off_or_an_object_and_an_on_switch_is_refused() -> None:
    assert shape.switch_off(None, "Tracing") == {"isEnabled": False}
    refused("InvalidParameter", lambda: shape.switch_off("on", "Tracing"))
    refused("MethodNotImplemented", lambda: shape.switch_off({"isEnabled": True}, "Tracing"))


def test_a_list_takes_a_whole_limit_a_sort_and_a_valid_page(cloud_settings: Settings) -> None:
    assert rows.limit_of({}) == rows.DEFAULT_LIMIT
    refused("InvalidParameter", lambda: rows.limit_of({"limit": "many"}))
    refused("InvalidParameter", lambda: rows.limit_of({"limit": "0"}))
    items = [
        SimpleNamespace(id="b", display_name="y", time_created=NOW),
        SimpleNamespace(id="a", display_name="x", time_created=NOW),
    ]
    ids = [item.id for item in rows.sorted_rows(items, {"sortBy": "id"})]
    assert ids == ["a", "b"]
    descending = rows.sorted_rows(items, {"sortBy": "id", "sortOrder": "DESC"})
    assert [item.id for item in descending] == ["b", "a"]
    refused("InvalidParameter", lambda: rows.sorted_rows(items, {"sortBy": "size"}))
    refused("InvalidParameter", lambda: rows.sorted_rows(items, {"sortOrder": "UP"}))
    call = cast(Call, SimpleNamespace(settings=cloud_settings))
    server = auth.server_secret(cloud_settings)

    def token(position: dict[str, Any]) -> str:
        return secret_store.seal_page(server, "oracle", "digest", position)

    assert rows._start(call, {"page": token({"o": 2})}, "digest") == 2
    refused("InvalidParameter", lambda: rows._start(call, {"page": token({"o": "x"})}, "digest"))
    refused("InvalidParameter", lambda: rows._start(call, {"page": token({"o": -1})}, "digest"))
