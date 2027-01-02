"""A Cloud Tasks queue's target that names a method and no address: its read-back keeps the method
and shows no URI override, as Google's HttpTarget does when the queue sets none."""

from app.cloud.topics import google_tasks_target as target


def test_a_target_with_a_method_and_no_address_reads_back_without_a_uri_override() -> None:
    bare = target.target_json(target.target_of({"httpMethod": "PUT"}))
    assert bare is not None
    assert bare["httpMethod"] == "PUT"
    assert "uriOverride" not in bare
    assert bare["headerOverrides"] == []
