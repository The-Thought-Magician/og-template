"""Microsoft Graph mail: the mailbox setting goes into the address path, so it must be escaped."""

import pytest
from samples import Network, load_sample, use_settings

from app.platforms.email import Email, microsoft_graph_mail

MESSAGE = Email(
    sender="sender@example.com",
    to="reader@example.com",
    subject="Test subject",
    text="Test body",
)


@pytest.mark.parametrize(
    ("setting", "path"),
    [
        ("sender@example.com", "/v1.0/users/sender@example.com/sendMail"),
        ("user-id-1234", "/v1.0/users/user-id-1234/sendMail"),
        ("a/b?c#d", "/v1.0/users/a%2Fb%3Fc%23d/sendMail"),
    ],
)
async def test_the_mailbox_setting_is_escaped_in_the_path(
    setting: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample("email", "microsoft_graph_mail")
    use_settings(monkeypatch, sample)
    monkeypatch.setenv("MICROSOFT_GRAPH_USER", setting)
    network = Network(sample, None, ["test-key"])
    async with network.client() as http:
        await microsoft_graph_mail.connect(http).send(MESSAGE)
    [request] = network.requests
    assert request.url.raw_path.decode() == path
