"""The package file of the mail and AI calls: its claims, and its imports that avoid a cycle."""

import ast
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.cloud import mailai
from app.cloud.mailai import amazon, azure, google, model_name, oracle
from app.cloud.mailai.settings_azure import AzureMailaiSettings
from app.cloud.mailai.settings_google import GoogleAiSettings
from app.cloud.mailai.settings_oracle import OracleMailaiSettings

PACKAGE_FILE = Path(mailai.__file__)
GOOGLE_CALL = "/v1/projects/p/locations/us-east1/publishers/google/models/m:generateContent"


def test_claims_take_each_parts_addresses() -> None:
    assert mailai.claims("/emails:send", "", {})
    assert mailai.claims("/openai/deployments/d/chat/completions", "api-version=1", {})
    assert mailai.claims("/20231130/actions/chat", "", {})
    assert mailai.claims(GOOGLE_CALL, "", {})
    assert mailai.claims("/model/anthropic.claude-x/converse", "", {})


def test_claims_leave_other_addresses_alone() -> None:
    assert not mailai.claims("/", "", {})
    assert not mailai.claims("/v1/projects/p/secrets/s:access", "", {})
    assert not mailai.claims("/2/ordinary", "", {})


def test_the_package_file_imports_no_part_at_the_top() -> None:
    """app/config imports this package's settings. A top-level import of a part would reach
    app/config again through app/cloud/call, which is a cycle, so the parts are imported inside."""
    tree = ast.parse(PACKAGE_FILE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("app.cloud.mailai.amazon")
            assert node.module not in ("app.cloud.mailai", "app.cloud.call", "app.config")
            assert node.module not in ("app.cloud.mailai.google", "app.cloud.mailai.oracle")


def test_the_model_name_is_empty_without_a_provider() -> None:
    model_name.model_of.cache_clear()
    try:
        assert model_name.model_of("") == ""
    finally:
        model_name.model_of.cache_clear()


def _http(raw_path: str, query: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        scope={"raw_path": raw_path.encode(), "query_string": query.encode()},
        method="POST",
        headers={},
    )


async def test_serve_hands_each_call_to_the_part_it_belongs_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def part(name: str) -> Callable[..., Awaitable[str]]:
        async def answer(*_args: object, **_kwargs: object) -> str:
            return name

        return answer

    monkeypatch.setattr(amazon, "serve", part("amazon"))
    monkeypatch.setattr(oracle, "serve", part("oracle"))
    monkeypatch.setattr(azure, "serve", part("azure"))
    monkeypatch.setattr(google, "serve", part("google"))
    options = mailai.Options(
        google=GoogleAiSettings(), azure=AzureMailaiSettings(), oracle=OracleMailaiSettings()
    )
    routes = {
        "amazon": ("/v2/email/outbound-emails", ""),
        "oracle": ("/20220926/actions/submitEmail", ""),
        "azure": ("/emails:send", "api-version=2025-09-01"),
        "google": (GOOGLE_CALL, ""),
    }
    for name, (raw_path, query) in routes.items():
        answered = await mailai.serve(
            _http(raw_path, query),  # type: ignore[arg-type]
            "req-1",
            cast(Any, None),
            cast(Any, None),
            None,
            None,
            options,
        )
        assert answered == name


async def test_serve_refuses_an_address_that_is_no_mail_or_ai_call() -> None:
    options = mailai.Options(
        google=GoogleAiSettings(), azure=AzureMailaiSettings(), oracle=OracleMailaiSettings()
    )
    with pytest.raises(ValueError, match="check claims first"):
        await mailai.serve(
            _http("/2/ordinary"),  # type: ignore[arg-type]
            "req-2",
            cast(Any, None),
            cast(Any, None),
            None,
            None,
            options,
        )
