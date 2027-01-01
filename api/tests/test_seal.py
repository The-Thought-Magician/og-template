"""Sealing: a value opens only with its key and its purpose, and automations keep their old seal."""

import pytest
from cryptography.fernet import InvalidToken
from pydantic import SecretStr

from app import seal
from app.automations import web
from app.config import Settings


def test_a_sealed_value_opens_only_with_its_key_and_purpose() -> None:
    sealed = seal.seal("one key", "grant", "the secret")
    assert "the secret" not in sealed
    assert seal.unseal("one key", "grant", sealed) == "the secret"
    with pytest.raises(InvalidToken):
        seal.unseal("another key", "grant", sealed)
    with pytest.raises(InvalidToken):
        seal.unseal("one key", "other use", sealed)


def test_an_automation_secret_opens_with_the_shared_seal(settings: Settings) -> None:
    settings.form_key = SecretStr("a form key")
    sealed = web.seal(settings, "the signing key")
    assert seal.unseal("a form key", "automation secret", sealed) == "the signing key"
