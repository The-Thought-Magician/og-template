"""Identity Platform's pure parts: the addresses, the values, the error body and the one-time codes.
None of these needs the database or the network."""

import json
import re

import pytest

from app.cloud.call import Refused
from app.cloud.identity import google_mail, google_routes, google_totp, google_values
from app.cloud.identity.settings_google import IdentityGoogleSettings


def test_claims_take_identity_addresses_only() -> None:
    for path in (
        "/v1/accounts:signUp",
        "/v1/token",
        "/v2/accounts/mfaEnrollment:start",
        "/v1/projects/p1/accounts:lookup",
        "/v2/projects/p1/config",
        "/v2/projects/p1/identityPlatform:initializeAuth",
        "/identitytoolkit/v3/relyingparty/signupNewUser",
        "/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com",
    ):
        assert google_routes.claims(path), path
    for path in (
        "/v1/projects/p1/secrets",
        "/v1/projects/p1/topics/t",
        "/v2/projects/p1/locations/l/queues",
        "/google/token",
        "/v1/accounts",
    ):
        assert not google_routes.claims(path), path


def test_client_call_resolves_without_project() -> None:
    route = google_routes.resolve("POST", "/v1/accounts:signInWithPassword")
    assert route.name == "sign_in_password"
    assert route.project is None
    assert route.admin is False


def test_admin_call_carries_its_project() -> None:
    route = google_routes.resolve("POST", "/v1/projects/p1/accounts:lookup")
    assert route.name == "admin_lookup"
    assert route.project == "p1"
    assert route.admin is True
    assert google_routes.resolve("POST", "/v1/projects/p1/accounts").name == "admin_create"


@pytest.mark.parametrize(
    ("method", "path", "reason_key"),
    [
        ("POST", "/v1/accounts:signInWithIdp", "idp"),
        ("POST", "/v1/accounts:signInWithPhoneNumber", "phone"),
        ("POST", "/v2/projects/p1/tenants", "tenant"),
        ("POST", "/v2/projects/p1/oauthIdpConfigs", "idp"),
        ("POST", "/v2/projects/p1/inboundSamlConfigs", "idp"),
        ("POST", "/v2/accounts:revokeToken", "revoke"),
        ("GET", "/v2/recaptchaConfig", "recaptcha"),
        ("POST", "/v1/projects/p1/accounts:query", "query"),
    ],
)
def test_known_but_unbuilt_calls_are_refused_with_a_sentence(
    method: str, path: str, reason_key: str
) -> None:
    route = google_routes.resolve(method, path)
    assert route.name == "refuse"
    assert route.reason == google_routes.REFUSED[reason_key]


def test_unknown_address_is_not_found() -> None:
    with pytest.raises(Refused) as caught:
        google_routes.resolve("POST", "/v1/accounts:nothingHere")
    assert caught.value.status == 404


def test_legacy_names_map_to_the_same_handlers() -> None:
    assert google_routes.resolve(
        "POST", "/identitytoolkit/v3/relyingparty/verifyPassword"
    ).name == ("sign_in_password")
    assert google_routes.resolve(
        "POST", "/identitytoolkit/v3/relyingparty/downloadAccount"
    ).name == ("refuse")


def test_error_body_is_the_cloud_shape() -> None:
    response = google_values.error_response(Refused("EMAIL_EXISTS", "Taken.", 400))
    body = json.loads(bytes(response.body))
    assert response.status_code == 400
    assert body["error"]["message"] == "EMAIL_EXISTS : Taken."
    assert body["error"]["errors"][0]["reason"] == "invalid"


def test_email_is_lower_cased_and_checked() -> None:
    assert google_values.email_of(" Ana@Example.COM ") == "ana@example.com"
    assert google_values.email_of(None) is None
    with pytest.raises(Refused) as caught:
        google_values.email_of("not an email")
    assert caught.value.code == "INVALID_EMAIL"


def test_password_has_a_minimum_and_its_longest_is_the_text_limit() -> None:
    assert google_values.password_of("123456") == "123456"
    with pytest.raises(Refused) as short:
        google_values.password_of("12345")
    assert short.value.code == "WEAK_PASSWORD"
    with pytest.raises(Refused) as missing:
        google_values.password_of(None)
    assert missing.value.code == "MISSING_PASSWORD"
    # A longer text never reaches here: text_of refuses anything over FIELD_MAX characters.
    assert google_values.password_of("x" * google_values.FIELD_MAX) == "x" * google_values.FIELD_MAX


def test_text_fields_refuse_other_types_and_nul() -> None:
    assert google_values.text_of({}, "name") is None
    assert google_values.text_of({"name": ""}, "name") is None
    with pytest.raises(Refused):
        google_values.text_of({"name": 5}, "name")
    with pytest.raises(Refused):
        google_values.text_of({"name": "a\x00b"}, "name")


def test_parse_object_takes_an_object_or_nothing() -> None:
    assert google_values.parse_object(b"") == {}
    assert google_values.parse_object(b'{"a": 1}') == {"a": 1}
    for raw in (b"[1]", b"nope"):
        with pytest.raises(Refused):
            google_values.parse_object(raw)


def test_local_id_is_28_letters_and_digits() -> None:
    for _ in range(20):
        local_id = google_values.new_local_id()
        assert len(local_id) == google_values.LOCAL_ID_LENGTH
        assert re.fullmatch(r"[A-Za-z0-9]{28}", local_id)


def test_times_are_milliseconds_as_strings() -> None:
    from datetime import UTC, datetime

    assert google_values.millis(datetime(2027, 1, 1, tzinfo=UTC)) == "1798761600000"
    assert google_values.millis(None) is None


def test_totp_matches_the_rfc_6238_vector() -> None:
    # RFC 6238, appendix B, SHA-1, time 59 seconds: the eight digit value 94287082 ends in 287082.
    secret = b"12345678901234567890"
    assert google_totp.code_at(secret, 1) == "287082"
    assert google_totp.matching_step(secret, "287082", 1, -1) == 1


def test_a_used_code_does_not_work_again() -> None:
    secret = b"12345678901234567890"
    assert google_totp.matching_step(secret, "287082", 1, 1) is None
    assert google_totp.matching_step(secret, "28708", 1, -1) is None
    assert google_totp.matching_step(secret, "abcdef", 1, -1) is None


def test_the_window_is_one_step_either_side() -> None:
    secret = b"12345678901234567890"
    assert google_totp.matching_step(secret, "287082", 2, -1) == 1
    assert google_totp.matching_step(secret, "287082", 3, -1) is None


def test_settings_are_off_by_default() -> None:
    fields = IdentityGoogleSettings.model_fields
    assert fields["identity_google_enabled"].default is False
    assert fields["identity_google_email"].default is False
    assert fields["identity_google_lock_tries"].default == 5


def test_the_link_names_the_mode_and_the_code() -> None:
    from app.config import Settings

    settings = Settings(database_url="postgresql://x/x", cloud_public_url="https://cloud.example")
    link = google_mail.link_for(settings, "PASSWORD_RESET", "abc", "AIzaKey")
    assert link.startswith("https://cloud.example/__/auth/action?")
    assert "mode=resetPassword" in link
    assert "oobCode=abc" in link
    assert "apiKey=AIzaKey" in link


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/identitytoolkit/v3/relyingparty/noSuchCall"),
        ("POST", "/v1/projects/p1/accounts:noSuchAction"),
        ("POST", "/v2/projects/p1/config"),
    ],
)
def test_a_name_unknown_under_a_known_address_is_not_found(method: str, path: str) -> None:
    with pytest.raises(Refused) as caught:
        google_routes.resolve(method, path)
    assert caught.value.code == "NOT_FOUND" and caught.value.status == 404


def test_the_default_identity_provider_list_is_refused_with_a_sentence() -> None:
    route = google_routes.resolve("GET", "/v2/defaultSupportedIdps")
    assert route.name == "refuse"
    assert route.reason == google_routes.REFUSED["idps"]
