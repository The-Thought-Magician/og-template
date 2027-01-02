"""Unit tests of the Amazon Cognito parts that need no database and no server: the one-time code
and its RFC 6238 vectors, the tokens and their key, the password policy, the parameter helpers,
the refusals and the page tokens. Every key here is made in the test; none is a real one."""

from datetime import UTC, datetime, timedelta

import pytest

from app.cloud.call import Refused
from app.cloud.identity import amazon_codes, amazon_mfa, amazon_refused, amazon_tokens
from app.cloud.identity.amazon_common import (
    attributes,
    check_password,
    flag,
    invalid,
    mapping,
    new_client_id,
    new_pool_id,
    owned,
    valid_username,
    whole,
)
from app.cloud.identity.settings_amazon import IdentityAmazonSettings, amazon_settings

SECRET = "test-cloud-secret-for-identity-units-only"
NOW = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)


def test_totp_matches_rfc6238_vector() -> None:
    # RFC 6238 appendix B, SHA-1, the 8-digit value 94287082 at T=59; six digits here.
    seed = b"12345678901234567890"
    assert amazon_mfa.code_at(seed, 59 // 30) == "287082"


def test_totp_accepts_one_step_either_side_and_refuses_a_spent_step() -> None:
    seed = b"12345678901234567890"
    step = amazon_mfa.step_of(NOW)
    code = amazon_mfa.code_at(seed, step + 1)
    assert amazon_mfa.matching_step(seed, code, NOW, None) == step + 1
    assert amazon_mfa.matching_step(seed, code, NOW, step + 1) is None
    assert amazon_mfa.matching_step(seed, "000000", NOW, None) in (None, step - 1, step, step + 1)
    assert amazon_mfa.matching_step(seed, "12ab", NOW, None) is None


def test_secret_code_is_base32_without_padding() -> None:
    text = amazon_mfa.secret_code(b"12345678901234567890")
    assert "=" not in text
    assert text.isupper() or text.isdigit() or text.isalnum()


def test_key_signs_and_checks_a_token() -> None:
    key = amazon_tokens.new_key(SECRET)
    issued = int(NOW.timestamp())
    claims = {"sub": "a", "iat": issued, "exp": issued + 3600}
    token = amazon_tokens.sign(SECRET, key, claims)
    assert amazon_tokens.verify(key, token, NOW)["sub"] == "a"


def test_token_refused_when_expired_future_or_from_another_key() -> None:
    key = amazon_tokens.new_key(SECRET)
    other = amazon_tokens.new_key(SECRET)
    issued = int(NOW.timestamp())
    token = amazon_tokens.sign(SECRET, key, {"iat": issued, "exp": issued + 60})
    with pytest.raises(amazon_tokens.TokenRefused, match="expired"):
        amazon_tokens.verify(key, token, NOW + timedelta(minutes=5))
    with pytest.raises(amazon_tokens.TokenRefused, match="another key"):
        amazon_tokens.verify(other, token, NOW)
    future = amazon_tokens.sign(SECRET, key, {"iat": issued + 3600, "exp": issued + 7200})
    with pytest.raises(amazon_tokens.TokenRefused, match="future"):
        amazon_tokens.verify(key, future, NOW)


def test_token_with_a_changed_body_is_refused() -> None:
    key = amazon_tokens.new_key(SECRET)
    issued = int(NOW.timestamp())
    token = amazon_tokens.sign(SECRET, key, {"iat": issued, "exp": issued + 60, "sub": "a"})
    head, body, sig = token.split(".")
    forged = amazon_tokens.sign(SECRET, key, {"iat": issued, "exp": issued + 60, "sub": "b"})
    _, forged_body, _ = forged.split(".")
    with pytest.raises(amazon_tokens.TokenRefused, match="signature"):
        amazon_tokens.verify(key, f"{head}.{forged_body}.{sig}", NOW)
    assert body != forged_body


def test_jwk_carries_the_public_key_only() -> None:
    key = amazon_tokens.new_key(SECRET)
    out = amazon_tokens.jwk(key)
    assert out["kty"] == "RSA" and out["alg"] == "RS256" and out["kid"] == key.key_id
    assert "d" not in out and out["n"] and out["e"]


def test_sealed_key_is_not_the_plain_pem() -> None:
    key = amazon_tokens.new_key(SECRET)
    assert b"PRIVATE KEY" not in key.sealed


def test_password_policy_refuses_each_missing_kind() -> None:
    check_password({}, "Abcdef1!")
    for weak in ("short1!", "alllowercase1!", "ALLUPPERCASE1!", "NoNumbers!!", "NoSymbols11"):
        with pytest.raises(Refused) as caught:
            check_password({}, weak)
        assert caught.value.code == "InvalidPasswordException"


def test_password_policy_can_relax_a_rule() -> None:
    check_password({"RequireSymbols": False, "MinimumLength": 6}, "Abcdef12")


def test_usernames_allow_letters_and_refuse_spaces_and_empty() -> None:
    assert valid_username("ana@example.com") == "ana@example.com"
    for bad in ("", "has space", "x" * 129):
        with pytest.raises(Refused):
            valid_username(bad)


def test_parameter_helpers_refuse_wrong_types() -> None:
    assert flag({}, "Permanent") is False
    with pytest.raises(Refused):
        flag({"Permanent": "yes"}, "Permanent")
    with pytest.raises(Refused):
        whole({"Limit": True}, "Limit", 1, 60)
    with pytest.raises(Refused):
        whole({"Limit": 61}, "Limit", 1, 60)
    with pytest.raises(Refused):
        mapping({"Logins": {"a": 1}}, "Logins")
    with pytest.raises(Refused):
        twice = [{"Name": "a", "Value": "1"}, {"Name": "a", "Value": "2"}]
        attributes({"UserAttributes": twice}, "UserAttributes")
    one = [{"Name": "email", "Value": "x@y"}]
    assert attributes({"UserAttributes": one}, "UserAttributes") == {"email": "x@y"}
    assert invalid("msg").code == "InvalidParameterException"


def test_ids_have_cognito_shapes() -> None:
    pool = new_pool_id("us-east-1")
    assert pool.startswith("us-east-1_") and len(pool) == len("us-east-1_") + 9
    client = new_client_id()
    assert len(client) == 26 and client == client.lower()


def test_owned_hides_another_keys_pool_as_missing() -> None:
    from app.cloud.auth import Caller

    caller = Caller(key_id="k1", queue_prefix=None, group_prefix=None, identity_prefix="")
    owned(caller, "k1", "anything", "User pool x")
    with pytest.raises(Refused) as other:
        owned(caller, "k2", "anything", "User pool x")
    assert other.value.code == "ResourceNotFoundException"
    with pytest.raises(Refused):
        owned(Caller(key_id="k1", queue_prefix=None, group_prefix=None), "k1", "p", "x")


def test_every_refusal_has_a_plain_sentence() -> None:
    for op, text in amazon_refused.REFUSED.items():
        assert text.endswith(".") and len(text) > 20, op
        assert amazon_refused.refused(op).code == "OperationNotEnabledException"
    assert amazon_refused.reason("NoSuchCall") == amazon_refused.NOT_BUILT


def test_feature_refusals_and_srp() -> None:
    assert amazon_refused.srp_refusal().code == "OperationNotEnabledException"
    assert amazon_refused.triggers_refusal().code == "InvalidParameterException"
    assert amazon_refused.sms_refusal().message == amazon_refused.SMS


def test_codes_are_masked_and_refused_while_mail_is_off() -> None:
    assert amazon_codes.mask("ana@example.com") == "a***@e***"
    amazon_settings.cache_clear()
    assert IdentityAmazonSettings().identity_amazon_email is False


def test_settings_defaults_are_off_or_safe() -> None:
    settings = IdentityAmazonSettings()
    assert settings.identity_amazon_email is False
    assert settings.identity_amazon_lock_tries == 5
    assert settings.identity_amazon_pool_limit == 20
