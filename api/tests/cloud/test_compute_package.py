"""The compute package's own rules: the key prefixes, the table names, and which calls it claims.

These checks need no database and no network. They guard the faults that the join found: two tables
with one name, a part whose `matches` took other arguments than the rest, a Lambda key that had no
prefix to check, and a claim that took a call from another cloud.
"""

import pytest

from app.cloud import compute
from app.cloud.auth import Caller
from app.cloud.call import Refused
from app.cloud.compute import access, amazon_functions_common, oracle_functions, oracle_vms
from app.models import Base

EC2_AUTH = (
    "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20260101/us-east-1/ec2/aws4_request, "
    "SignedHeaders=host, Signature=x"
)
SNS_AUTH = (
    "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20260101/us-east-1/sns/aws4_request, "
    "SignedHeaders=host, Signature=x"
)


def test_prefix_allows_only_names_under_it() -> None:
    assert access.may_use("fn-", "fn-1")
    assert not access.may_use("fn-", "other")
    assert access.may_use("", "anything")


def test_no_prefix_allows_no_name() -> None:
    assert not access.may_use(None, "fn-1")


def test_lambda_key_without_prefix_is_refused() -> None:
    caller = Caller(key_id="key", queue_prefix=None, group_prefix=None, function_prefix=None)
    with pytest.raises(Refused):
        amazon_functions_common.check_key(caller, "fn-1")


def test_lambda_key_with_prefix_may_use_its_names() -> None:
    caller = Caller(key_id="key", queue_prefix=None, group_prefix=None, function_prefix="fn-")
    amazon_functions_common.check_key(caller, "fn-1")


def test_table_names_are_registered_once() -> None:
    names = set(Base.metadata.tables)
    for name in (
        "cloud_functions",
        "cloud_builds",
        "cloud_google_functions",
        "cloud_google_builds",
        "cloud_azure_functions",
        "cloud_function_apps",
        "cloud_run_revisions",
        "registry_tokens",
        "registry_upload_chunks",
        "cloud_google_gen1_runs",
        "cloud_event_invoke_configs",
        "cloud_async_events",
        "cloud_acr_tasks",
        "cloud_acr_runs",
        "cloud_acr_run_logs",
        "cloud_azure_definitions",
        "cloud_azure_builds",
        "cloud_azure_build_logs",
        "cloud_oci_devops_projects",
        "cloud_oci_build_pipelines",
        "cloud_oci_build_stages",
    ):
        assert name in names


def test_key_rows_have_the_five_compute_prefixes() -> None:
    columns = Base.metadata.tables["cloud_keys"].columns
    for name in (
        "function_prefix",
        "run_prefix",
        "container_prefix",
        "vm_prefix",
        "registry_prefix",
    ):
        assert columns[name].nullable


def test_oracle_functions_matches_takes_the_shared_arguments() -> None:
    assert oracle_functions.matches("/20260325/applications", "", {})
    assert not oracle_functions.matches("/20210415/containerInstances", "", {})


def test_google_run_paths_are_claimed_before_tasks() -> None:
    assert compute.claims("/v2/projects/p/locations/us-central1/services", "", {})


def test_cloud_tasks_queue_path_is_not_claimed_by_compute() -> None:
    assert not compute.claims("/v2/projects/p/locations/us-central1/queues", "", {})


def test_ec2_call_is_claimed_and_sns_call_is_not() -> None:
    assert compute.claims("/", "", {"authorization": EC2_AUTH})
    assert not compute.claims("/", "", {"authorization": SNS_AUTH})


def test_oracle_functions_path_is_claimed() -> None:
    assert compute.claims("/20260325/applications", "", {})


def test_oracle_vms_leaves_identity_and_sql_names_alone() -> None:
    assert oracle_vms.matches("/20160918/instances", "", {})
    assert not oracle_vms.matches("/20160918/users", "", {})
    assert not oracle_vms.matches("/20160918/autonomousDatabases", "", {})
    assert not oracle_vms.matches("/20160918/container/repos", "", {})
