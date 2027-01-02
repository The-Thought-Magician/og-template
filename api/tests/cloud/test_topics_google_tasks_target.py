"""The helpers of Cloud Tasks' HTTP parts, one refusal and one reading at a time. No route is
called and no network is used.
"""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.topics import google_tasks_target as target

LOCAL = False


def refused_status(call: Any) -> str:
    with pytest.raises(Refused) as caught:
        call()
    return caught.value.code


def test_user_headers_refuse_what_cloud_tasks_sets_itself() -> None:
    assert target.user_headers(None) == {}
    assert refused_status(lambda: target.user_headers("x")) == "INVALID_ARGUMENT"
    assert refused_status(lambda: target.user_headers({"Host": "a"})) == "INVALID_ARGUMENT"
    assert (
        refused_status(lambda: target.user_headers({"content-length": "1"})) == "INVALID_ARGUMENT"
    )
    assert refused_status(lambda: target.user_headers({"X-Google-A": "1"})) == "INVALID_ARGUMENT"
    assert refused_status(lambda: target.user_headers({"X-AppEngine-A": "1"})) == "INVALID_ARGUMENT"
    too_many = {f"H{i}": "1" for i in range(101)}
    assert refused_status(lambda: target.user_headers(too_many)) == "INVALID_ARGUMENT"
    assert target.user_headers({"X-Ok": "1"}) == {"X-Ok": "1"}


def test_header_overrides_are_a_list_of_headers() -> None:
    assert target._overrides(None) == {}
    assert refused_status(lambda: target._overrides({})) == "INVALID_ARGUMENT"
    assert refused_status(lambda: target._overrides([1])) == "INVALID_ARGUMENT"
    assert refused_status(lambda: target._overrides([{"header": "x"}])) == "INVALID_ARGUMENT"
    many = [{"header": {"key": f"H{i}", "value": "1"}} for i in range(101)]
    assert refused_status(lambda: target._overrides(many)) == "INVALID_ARGUMENT"
    ok = target._overrides([{"header": {"key": "X-A", "value": "1"}}])
    assert ok == {"X-A": "1"}


def test_oidc_must_be_an_object() -> None:
    assert target.oidc_of(None) is None
    assert refused_status(lambda: target.oidc_of("x")) == "INVALID_ARGUMENT"
    token = {"serviceAccountEmail": "s@x.test", "audience": "https://a.test/"}
    assert target.oidc_of(token) == {"email": "s@x.test", "audience": "https://a.test/"}


def test_uri_override_refusals() -> None:
    assert target._uri(None) is None
    assert refused_status(lambda: target._uri("x")) == "INVALID_ARGUMENT"
    assert refused_status(lambda: target._uri({"scheme": "FTP"})) == "INVALID_ARGUMENT"
    mode = {"uriOverrideEnforceMode": "LATER"}
    assert refused_status(lambda: target._uri(mode)) == "INVALID_ARGUMENT"
    assert refused_status(lambda: target._uri({"pathOverride": "x"})) == "INVALID_ARGUMENT"
    assert (
        refused_status(lambda: target._uri({"pathOverride": {"path": "p"}})) == "INVALID_ARGUMENT"
    )
    assert refused_status(lambda: target._uri({"host": 5})) == "INVALID_ARGUMENT"
    read = target._uri({"queryOverride": {"queryParams": "?a=1"}, "scheme": "HTTP"})
    assert read is not None
    assert read["query"] == "a=1"
    assert read["scheme"] == "HTTP"
    assert read["mode"] == "URI_OVERRIDE_ENFORCE_MODE_UNSPECIFIED"


def test_target_of_empty_object_and_oauth() -> None:
    assert target.target_of(None) is None
    assert target.target_of({}) is None
    assert refused_status(lambda: target.target_of("x")) == "INVALID_ARGUMENT"
    assert refused_status(lambda: target.target_of({"oauthToken": {}})) == "UNIMPLEMENTED"


def test_target_json_reads_back_every_part() -> None:
    assert target.target_json(None) is None
    full = target.target_of(
        {
            "httpMethod": "PUT",
            "headerOverrides": [{"header": {"key": "X-A", "value": "1"}}],
            "uriOverride": {
                "scheme": "HTTPS",
                "host": "w.test",
                "port": 443,
                "pathOverride": {"path": "/p"},
            },
            "oidcToken": {"serviceAccountEmail": "s@x.test"},
        }
    )
    out = target.target_json(full)
    assert out is not None
    assert out["httpMethod"] == "PUT"
    assert out["headerOverrides"] == [{"header": {"key": "X-A", "value": "1"}}]
    assert out["uriOverride"]["pathOverride"] == {"path": "/p"}
    assert out["oidcToken"]["serviceAccountEmail"] == "s@x.test"
    bare = target.target_json(target.target_of({"uriOverride": {"host": "w.test"}}))
    assert bare is not None
    assert "httpMethod" not in bare
    assert "oidcToken" not in bare


def test_merged_url_laws() -> None:
    assert target.merged_url(None, None) is None
    assert target.merged_url("https://a.test/x", None) == "https://a.test/x"
    always = {
        "scheme": "HTTPS",
        "host": "w.test",
        "port": 8443,
        "path": "/p",
        "query": "q=1",
        "mode": "ALWAYS",
    }
    assert target.merged_url("https://a.test/x", always) == "https://w.test:8443/p?q=1"
    unset = {**always, "mode": "URI_OVERRIDE_ENFORCE_MODE_UNSPECIFIED", "port": 0, "query": ""}
    assert target.merged_url("https://a.test/x", unset) == "https://w.test/p"
    fill = {**always, "mode": "IF_NOT_EXISTS", "port": 0, "path": "/p", "query": ""}
    assert target.merged_url("https://a.test/x", fill) == "https://a.test/x"
    assert target.merged_url("https://a.test", fill) == "https://a.test/p"
    assert (
        target.merged_url("https://a.test/x", {**fill, "scheme": "SCHEME_UNSPECIFIED"})
        == "https://a.test/x"
    )
    no_scheme = {**always, "scheme": "SCHEME_UNSPECIFIED"}
    assert target.merged_url(None, no_scheme) is None
    no_host = {**always, "host": ""}
    assert target.merged_url(None, no_host) is None
    assert (
        refused_status(lambda: target.merged_url("https://a.test:99999/", None))
        == "INVALID_ARGUMENT"
    )


def test_http_request_refusals() -> None:
    assert refused_status(lambda: target.http_request(None, LOCAL, None)) == "INVALID_ARGUMENT"
    assert refused_status(lambda: target.http_request("x", LOCAL, None)) == "INVALID_ARGUMENT"
    oauth = {"url": "https://a.test/", "oauthToken": {}}
    assert refused_status(lambda: target.http_request(oauth, LOCAL, None)) == "UNIMPLEMENTED"
    no_url = {"httpMethod": "POST"}
    assert refused_status(lambda: target.http_request(no_url, LOCAL, None)) == "INVALID_ARGUMENT"
    body_get = {"url": "https://a.test/", "httpMethod": "GET", "body": "eA=="}
    assert refused_status(lambda: target.http_request(body_get, LOCAL, None)) == "INVALID_ARGUMENT"
    plain = {"url": "http://a.test/"}
    assert refused_status(lambda: target.http_request(plain, LOCAL, None)) == "INVALID_ARGUMENT"


def test_http_request_takes_the_queue_parts() -> None:
    queue = target.target_of(
        {
            "httpMethod": "PATCH",
            "headerOverrides": [{"header": {"key": "x-a", "value": "queue"}}],
            "uriOverride": {
                "scheme": "HTTPS",
                "host": "w.test",
                "uriOverrideEnforceMode": "ALWAYS",
            },
            "oidcToken": {"serviceAccountEmail": "queue@x.test"},
        }
    )
    task = {
        "url": "https://own.test/x",
        "httpMethod": "POST",
        "headers": {"X-A": "task", "X-B": "b"},
        "body": "eA==",
        "oidcToken": {"serviceAccountEmail": "task@x.test"},
    }
    made = target.http_request(task, LOCAL, queue)
    assert made["method"] == "PATCH"
    assert made["url"] == "https://w.test/x"
    assert made["headers"] == {"X-B": "b", "x-a": "queue"}
    assert made["body"] == b"x"
    assert made["oidc"] == {"email": "task@x.test", "audience": ""}
    no_token = {"url": "https://own.test/x"}
    assert target.http_request(no_token, LOCAL, queue)["oidc"] == {
        "email": "queue@x.test",
        "audience": "",
    }
    empty = target.http_request(None, LOCAL, queue)
    assert empty["url"] == "https://w.test"
    assert empty["body"] == b""
