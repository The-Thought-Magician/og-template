"""Pure checks of the Oracle IAM calls: the shapes, the OCIDs, the codes, the lock and the routes.
No database, no server and no clock: the times are given."""

from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.cloud.auth import Caller
from app.cloud.call import Refused
from app.cloud.identity import oracle, oracle_common, oracle_keys, oracle_mfa, oracle_shape
from app.cloud.identity.settings_oracle import IdentityOracleSettings
from app.cloud.identity.tables_oracle import OciMfaDevice

SEED = b"12345678901234567890"
SETTINGS = IdentityOracleSettings()


def refused(call: Callable[[], object]) -> Refused:
    with pytest.raises(Refused) as caught:
        call()  # the call is a lambda that raises
    return caught.value


def test_settings_are_off_and_bounded() -> None:
    assert SETTINGS.enabled is False
    assert SETTINGS.lock_failures == 10
    assert SETTINGS.lock_minutes == 15
    with pytest.raises(ValueError):
        IdentityOracleSettings(lock_failures=0)


def test_totp_matches_the_rfc_6238_vector() -> None:
    # RFC 6238 appendix B: time 59 with the SHA-1 seed gives 94287082, so six digits are 287082.
    assert oracle_mfa.totp(SEED, 1) == "287082"


def test_step_is_thirty_seconds() -> None:
    assert oracle_mfa.step_of(datetime(1970, 1, 1, 0, 0, 59, tzinfo=UTC)) == 1
    assert oracle_mfa.step_of(datetime(1970, 1, 1, 0, 1, 0, tzinfo=UTC)) == 2


def test_matching_step_takes_one_step_either_side_and_no_replay() -> None:
    code = oracle_mfa.totp(SEED, 101)
    assert oracle_mfa._matching_step(SEED, code, 100, -1) == 101
    assert oracle_mfa._matching_step(SEED, code, 100, 101) is None
    assert oracle_mfa._matching_step(SEED, oracle_mfa.totp(SEED, 105), 100, -1) is None


def test_wrong_codes_lock_the_device_then_reset_the_count() -> None:
    row = OciMfaDevice(failures=0, locked_until=None)
    settings = IdentityOracleSettings(lock_failures=2, lock_minutes=5)
    now = datetime(2027, 1, 1, tzinfo=UTC)
    oracle_mfa._count_failure(row, settings, now)
    assert row.failures == 1 and row.locked_until is None
    oracle_mfa._count_failure(row, settings, now)
    assert row.failures == 0
    assert row.locked_until == datetime(2027, 1, 1, 0, 5, tzinfo=UTC)


def test_limit_is_a_whole_number_in_range() -> None:
    assert oracle_shape.limit_of({}) == oracle_shape.LIMIT_DEFAULT
    assert oracle_shape.limit_of({"limit": "1000"}) == 1000
    assert refused(lambda: oracle_shape.limit_of({"limit": "0"})).status == 400
    assert refused(lambda: oracle_shape.limit_of({"limit": "abc"})).status == 400


def test_names_need_text_without_control_characters() -> None:
    assert oracle_shape.name_of({"name": "app-one"}) == "app-one"
    assert refused(lambda: oracle_shape.name_of({})).code == "MissingParameter"
    assert refused(lambda: oracle_shape.name_of({"name": "a\nb"})).code == "InvalidParameter"
    assert refused(lambda: oracle_shape.name_of({"name": "x" * 101})).code == "InvalidParameter"
    assert refused(lambda: oracle_shape.name_of({"name": 5})).code == "InvalidParameter"


def test_text_and_email_are_checked() -> None:
    assert oracle_shape.text_of({}) == ""
    assert oracle_shape.text_of({"description": None}) == ""
    assert refused(lambda: oracle_shape.text_of({"description": 3})).status == 400
    assert oracle_shape.email_of({"email": "a@b.co"}) == "a@b.co"
    assert oracle_shape.email_of({}) is None
    assert refused(lambda: oracle_shape.email_of({"email": "nope"})).status == 400


def test_tags_keep_freeform_and_defined_and_refuse_bad_shapes() -> None:
    tags = oracle_shape.tags_of({"freeformTags": {"a": "b"}, "definedTags": {"ns": {"k": "v"}}})
    assert tags == {"freeform": {"a": "b"}, "defined": {"ns": {"k": "v"}}}
    assert oracle_shape.tags_json(tags)["definedTags"] == {"ns": {"k": "v"}}
    assert oracle_shape.tags_json(None) == {"freeformTags": {}, "definedTags": {}}
    assert refused(lambda: oracle_shape.tags_of({"freeformTags": []})).status == 400
    assert refused(lambda: oracle_shape.tags_of({"freeformTags": {"a": 1}})).status == 400
    assert refused(lambda: oracle_shape.tags_of({"definedTags": {"ns": "x"}})).status == 400
    many = {f"k{n}": "v" for n in range(65)}
    assert refused(lambda: oracle_shape.tags_of({"freeformTags": many})).status == 400
    assert refused(lambda: oracle_shape.tags_of({"freeformTags": {"": "v"}})).status == 400


def test_capabilities_take_only_the_six_the_cloud_names() -> None:
    assert oracle_shape.capabilities_of({"canUseApiKeys": True}) == {"canUseApiKeys": True}
    assert refused(lambda: oracle_shape.capabilities_of({"canFly": True})).status == 400
    assert refused(lambda: oracle_shape.capabilities_of({"canUseApiKeys": "yes"})).status == 400


def test_times_need_a_zone() -> None:
    assert oracle_shape.when_of({}, "versionDate") is None
    when = oracle_shape.when_of({"versionDate": "2027-01-01T00:00:00Z"}, "versionDate")
    assert when == datetime(2027, 1, 1, tzinfo=UTC)
    assert refused(lambda: oracle_shape.when_of({"versionDate": 5}, "versionDate")).status == 400
    assert refused(lambda: oracle_shape.when_of({"versionDate": "soon"}, "versionDate")).status
    assert (
        refused(
            lambda: oracle_shape.when_of({"versionDate": "2027-01-01T00:00:00"}, "versionDate")
        ).status
        == 400
    )


def test_policy_lines_are_read_into_a_tree() -> None:
    line = "Allow group Admins to manage buckets in tenancy where request.user.id = 'x'"
    parsed = oracle_shape.parse_statement(line, 2000)
    assert parsed["verb"] == "allow"
    assert parsed["subject"] == "group Admins"
    assert parsed["to"] == "manage buckets"
    assert parsed["in"] == "tenancy"
    assert parsed["where"] == "request.user.id = 'x'"
    define = oracle_shape.parse_statement("Define tenancy T as ocid1.tenancy.oc1..x", 2000)
    assert define["verb"] == "define"
    for bad in (
        "Grant group G to manage x in tenancy",
        "Allow group G manage in tenancy",
        "Allow group G to manage x",
        "Define tenancy T ocid1.tenancy.oc1..x",
        "Allow group G to manage x in",
        "Allow group G to manage x in tenancy\n",
        "Define group G as ocid1.group.oc1..x y",
    ):
        assert refused(lambda bad=bad: oracle_shape.parse_statement(bad, 2000)).status == 400
    assert refused(lambda: oracle_shape.parse_statement("Allow " + "x" * 30, 20)).status == 400


def test_statements_count_and_type_are_checked() -> None:
    settings = IdentityOracleSettings(policy_statements_max=2)
    line = "Allow group G to manage buckets in tenancy"
    assert oracle_shape.statements_of({"statements": [line]}, settings) == [line]
    assert refused(lambda: oracle_shape.statements_of({}, settings)).code == "MissingParameter"
    assert refused(lambda: oracle_shape.statements_of({"statements": []}, settings)).status == 400
    assert refused(lambda: oracle_shape.statements_of({"statements": [1]}, settings)).status == 400


def test_ocids_are_read_back_to_their_rows() -> None:
    assert oracle_common.ocid("user", 3) == "ocid1.user.oc1..3"
    assert oracle_common.row_of("user", "ocid1.user.oc1..12") == 12
    for bad in (
        "ocid1.group.oc1..12",
        "ocid1.user.oc1..x",
        "ocid1.user.oc1..",
        "ocid1.user.oc1..9" * 3,
    ):
        assert refused(lambda bad=bad: oracle_common.row_of("user", bad)).code == (
            "NotAuthorizedOrNotFound"
        )


def test_a_key_sees_only_its_tenancy_and_prefix() -> None:
    caller = Caller("ocid1.tenancy.oc1..t/ocid1.user.oc1..u/aa", None, None, identity_prefix="app-")
    assert oracle_common.tenancy_of(caller) == "ocid1.tenancy.oc1..t"
    assert oracle_common.scoped(caller, "app-one") is True
    assert oracle_common.scoped(caller, "other") is False
    unprefixed = Caller("t/u/aa", None, None)
    assert oracle_common.scoped(unprefixed, "app-one") is False


def test_refusals_render_in_the_cloud_shape() -> None:
    response = oracle_common.render(Refused("NotFound", "Nothing here.", 404), "req-1")
    assert response.status_code == 404
    assert response.headers["opc-request-id"] == "req-1"
    assert b'"code": "NotFound"' in response.body or b'"code":"NotFound"' in response.body


def test_the_route_table_answers_405_and_404() -> None:
    handler, args = oracle._route("GET", ["users", "ocid1.user.oc1..1", "apiKeys"])
    assert callable(handler) and args == ("ocid1.user.oc1..1",)
    assert refused(lambda: oracle._route("PATCH", ["users"])).status == 405
    assert refused(lambda: oracle._route("GET", ["nothing"])).status == 404


async def test_the_service_is_off_until_switched_on() -> None:
    off = SimpleNamespace(settings=SimpleNamespace(identity_oracle=SETTINGS))
    with pytest.raises(Refused) as caught:
        await oracle.answer(off)  # type: ignore[arg-type]
    assert caught.value.status == 404


def test_public_keys_must_be_rsa_of_a_fair_size() -> None:
    strong = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = (
        strong.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    assert oracle_keys.public_key_of(pem).key_size == 2048
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    small_pem = (
        small.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    assert refused(lambda: oracle_keys.public_key_of(small_pem)).status == 400
    curve = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    assert refused(lambda: oracle_keys.public_key_of(curve)).status == 400
    assert refused(lambda: oracle_keys.public_key_of("not a key")).status == 400


def test_fingerprints_are_sixteen_colon_pairs() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
    parts = oracle_keys.fingerprint_of(key).split(":")
    assert len(parts) == 16 and all(len(part) == 2 for part in parts)
    assert oracle_keys.digest("x") == oracle_keys.digest("x")
    assert len(oracle_keys.new_secret()) > 30
