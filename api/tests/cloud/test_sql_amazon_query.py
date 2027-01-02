"""RDS and ElastiCache: the form, the answer shape, the engine rules and the scope check. No
database
and no container: these are the pure parts. Written, not run; the main session runs them once."""

from datetime import UTC, datetime
from xml.etree import ElementTree

import pytest

from app.cloud.call import Refused
from app.cloud.sql import amazon, amazon_engines, amazon_known, amazon_query, amazon_xml
from app.cloud.sql.amazon_common import password
from app.cloud.sql.amazon_runs import literal, master_name, quoted
from app.cloud.sql.amazon_xml import Many, error_xml, result_xml

RDS_SCOPE = (
    "AWS4-HMAC-SHA256 Credential=AKIA0000/20260101/us-east-1/rds/aws4_request, "
    "SignedHeaders=host, Signature=00"
)
CACHE_SCOPE = RDS_SCOPE.replace("/rds/", "/elasticache/")
SQS_SCOPE = RDS_SCOPE.replace("/rds/", "/sqs/")


def test_decode_reads_the_action_and_drops_version() -> None:
    action, params = amazon_query.decode(
        "Action=CreateDBInstance&Version=2014-10-31&Engine=postgres"
    )
    assert action == "CreateDBInstance"
    assert params.flat == {"Engine": "postgres"}


@pytest.mark.parametrize(
    "form",
    ["Engine=postgres", "Action=A&Action=B", "Action=A&Port=1&Port=2", "Action=A%00"],
)
def test_bad_forms_are_refused(form: str) -> None:
    with pytest.raises(Refused):
        amazon_query.decode(form)


def test_tags_and_lists_are_read_by_index() -> None:
    _, params = amazon_query.decode(
        "Action=AddTagsToResource&ResourceName=x"
        "&Tags.Tag.1.Key=a&Tags.Tag.1.Value=1&Tags.Tag.2.Key=b&Tags.Tag.2.Value=2"
        "&TagKeys.member.1=a"
    )
    assert params.tags() == {"a": "1", "b": "2"}
    assert params.texts("TagKeys") == ["a"]


def test_a_list_with_a_gap_is_refused() -> None:
    _, params = amazon_query.decode("Action=X&TagKeys.member.1=a&TagKeys.member.3=c")
    with pytest.raises(Refused):
        params.texts("TagKeys")


def test_unlisted_names_are_refused_not_ignored() -> None:
    _, params = amazon_query.decode("Action=X&Filters.Filter.1.Name=a&MultiAZ=true")
    with pytest.raises(Refused) as error:
        params.reject({"MultiAZ"}, {"Filters": "filters are not run here."})
    assert error.value.code == "UnsupportedOperation"
    assert "Filters" in error.value.message


def test_flags_and_integers_are_checked() -> None:
    _, params = amazon_query.decode("Action=X&Flag=true&Number=12&Bad=yes&Neg=-3")
    assert params.flag("Flag") is True
    assert params.integer("Number", 1, 100) == 12
    with pytest.raises(Refused):
        params.flag("Bad")
    with pytest.raises(Refused):
        params.integer("Number", 1, 10)


def test_results_are_xml_in_the_cloud_namespace() -> None:
    body = result_xml(
        amazon_xml.RDS_NAMESPACE,
        "DescribeDBInstances",
        {
            "DBInstances": Many("DBInstances", "DBInstance", [{"DBInstanceIdentifier": "db1"}]),
            "Marker": None,
        },
        "req-1",
    )
    root = ElementTree.fromstring(body)
    assert root.tag.endswith("DescribeDBInstancesResponse")
    found = root.find(
        f".//{{{amazon_xml.RDS_NAMESPACE}}}DBInstance/{{{amazon_xml.RDS_NAMESPACE}}}DBInstanceIdentifier"
    )
    assert found is not None and found.text == "db1"
    assert root.find(f".//{{{amazon_xml.RDS_NAMESPACE}}}Marker") is None


def test_an_operation_without_a_result_has_only_metadata() -> None:
    body = result_xml(amazon_xml.ELASTICACHE_NAMESPACE, "DeleteCacheParameterGroup", None, "r")
    root = ElementTree.fromstring(body)
    assert len(list(root)) == 1
    assert root[0].tag.endswith("ResponseMetadata")


def test_errors_are_the_cloud_error_shape() -> None:
    body = error_xml(amazon_xml.RDS_NAMESPACE, Refused("DBInstanceNotFound", "no <db>", 404), "r")
    root = ElementTree.fromstring(body)
    ns = f"{{{amazon_xml.RDS_NAMESPACE}}}"
    assert root.tag == ns + "ErrorResponse"
    assert root.find(f"{ns}Error/{ns}Code").text == "DBInstanceNotFound"  # type: ignore[union-attr]
    assert root.find(f"{ns}Error/{ns}Message").text == "no <db>"  # type: ignore[union-attr]


def test_dates_are_written_as_the_cloud_writes_them() -> None:
    assert amazon_xml.when(datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)) == "2026-01-02T03:04:05.000Z"
    assert amazon_xml.when(None) is None


def test_service_is_read_from_the_credential_scope_only() -> None:
    assert amazon.service_of("/", {"authorization": RDS_SCOPE}) == "rds"
    assert amazon.service_of("/", {"authorization": CACHE_SCOPE}) == "elasticache"
    assert amazon.service_of("/", {"authorization": SQS_SCOPE}) is None
    assert amazon.service_of("/other", {"authorization": RDS_SCOPE}) is None
    assert amazon.service_of("/", {}) is None


def test_engines_other_than_ours_are_refused() -> None:
    with pytest.raises(Refused) as mysql:
        amazon_engines.engine_for("rds", "mysql")
    assert mysql.value.code == "InvalidParameterValue"
    with pytest.raises(Refused):
        amazon_engines.engine_for("elasticache", "redis")
    assert amazon_engines.engine_for("rds", "postgres").port == 5432
    assert amazon_engines.engine_for("elasticache", "valkey").port == 6379


def test_versions_and_sizes_must_be_known() -> None:
    engine = amazon_engines.POSTGRES
    assert amazon_engines.version_for(engine, None) == engine.default_version
    with pytest.raises(Refused):
        amazon_engines.version_for(engine, "9.6")
    assert amazon_engines.memory_for("db.t3.micro") == 1024
    with pytest.raises(Refused):
        amazon_engines.memory_for("db.r6g.16xlarge")


def test_storage_is_kept_in_the_allowed_range() -> None:
    assert amazon_engines.check_storage(20) == 20
    assert amazon_engines.check_storage(None) is None
    for size in (19, 1025):
        with pytest.raises(Refused):
            amazon_engines.check_storage(size)


def test_settings_take_only_listed_names_and_ranges() -> None:
    assert amazon_engines.setting("rds", "max_connections", "50") == "50"
    assert amazon_engines.setting("elasticache", "maxmemory-policy", "allkeys-lru") == "allkeys-lru"
    for kind, name, value in [
        ("rds", "max_connections", "4"),
        ("rds", "fsync", "off"),
        ("elasticache", "maxmemory-policy", "everything"),
        ("elasticache", "hz", "9999"),
    ]:
        with pytest.raises(Refused):
            amazon_engines.setting(kind, name, value)


def test_arguments_are_fixed_and_sorted() -> None:
    assert amazon_engines.postgres_args({"statement_timeout": "5", "max_connections": "9"}) == (
        "postgres",
        "-c",
        "max_connections=9",
        "-c",
        "statement_timeout=5",
    )
    args = amazon_engines.valkey_args({"hz": "20"}, 1024)
    assert args[:2] == ("--maxmemory", "768mb")
    assert "--hz" in args
    # The password never becomes an argument of the server.
    assert "--requirepass" not in args


def test_free_ports_come_from_the_range() -> None:
    assert amazon_engines.free_port(55432, 55433, {55432}, "rds") == 55433
    with pytest.raises(Refused):
        amazon_engines.free_port(55432, 55432, {55432}, "rds")


def test_passwords_follow_the_cloud_rule() -> None:
    assert password("goodpass1") == "goodpass1"
    for bad in ["short", "has/slash", 'has"quote', "has@at", "has space1"]:
        with pytest.raises(Refused):
            password(bad)


def test_sql_text_is_quoted_and_checked() -> None:
    assert literal("it's") == "'it''s'"
    assert quoted('a"b') == '"a""b"'
    assert master_name("admin_1") == "admin_1"
    with pytest.raises(Refused):
        master_name("Admin")
    with pytest.raises(Refused):
        literal("a\x00b")


def test_known_names_are_the_cloud_names() -> None:
    assert "CreateDBInstance" in amazon_known.RDS_ACTIONS
    assert "CreateCacheCluster" in amazon_known.ELASTICACHE_ACTIONS
    assert "CreateDBProxy" in amazon_known.KNOWN["rds"]
    assert "Nonsense" not in amazon_known.KNOWN["rds"]


def test_tag_lists_need_both_fields() -> None:
    _, params = amazon_query.decode("Action=X&Tags.Tag.1.Key=a")
    with pytest.raises(Refused):
        params.tags()
