from datetime import UTC, datetime

import httpx

from app.platforms.aws import sign


def test_signs_the_published_iam_list_users_example() -> None:
    """Expected value checked against botocore on 2026-12-26. botocore is not a dependency."""
    headers = sign(
        "GET",
        httpx.URL("https://iam.amazonaws.com/?Action=ListUsers&Version=2010-05-08"),
        {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        b"",
        access_key="AKIDEXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        service="iam",
        when=datetime(2015, 8, 30, 12, 36, 0, tzinfo=UTC),
    )
    assert headers == {
        "x-amz-date": "20150830T123600Z",
        "Authorization": (
            "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/iam/aws4_request, "
            "SignedHeaders=content-type;host;x-amz-date, "
            "Signature=5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7"
        ),
    }
