"""The pure parts of the Amazon container calls: checks, specs, refusals, the XML form and the
settings.

They need no database, no server and no driver.
"""

from collections.abc import Callable
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_common import new_hex, split_arn
from app.cloud.compute.amazon_containers_ec2_names import EC2_ACTIONS
from app.cloud.compute.amazon_containers_ec2_refused import reason_for as ec2_reason
from app.cloud.compute.amazon_containers_ec2_refused import refusal as ec2_refusal
from app.cloud.compute.amazon_containers_ec2_sizes import image_of, is_instance_id, size_of
from app.cloud.compute.amazon_containers_ec2_xml import (
    answer_xml,
    error_xml,
    flag,
    items,
    number,
    parse_form,
    strings,
)
from app.cloud.compute.amazon_containers_ecs_names import ECS_OPERATIONS
from app.cloud.compute.amazon_containers_refused import reason_for, refusal
from app.cloud.compute.amazon_containers_spec import (
    check_definition,
    check_overrides,
    pick_port,
    spec_for,
    task_limits,
)
from app.cloud.compute.settings_amazon_containers import AmazonContainersSettings
from app.cloud.containers import ContainerError, ContainerSettings

AMI = "ami-0123456789abcdef0"
BASE = {
    "family": "app-web",
    "containerDefinitions": [
        {
            "name": "web",
            "image": "nginx:1.27",
            "memory": 256,
            "portMappings": [{"containerPort": 80}],
        }
    ],
}


def _refused(call: Callable[..., object], *args: object) -> Refused:
    with pytest.raises(Refused) as caught:
        call(*args)
    return caught.value


def test_a_definition_is_kept_with_only_what_is_served() -> None:
    body = check_definition(
        BASE | {"cpu": "256", "networkMode": "bridge", "requiresCompatibilities": ["EC2"]}
    )
    container = body["containerDefinitions"][0]
    assert body["networkMode"] == "bridge"
    assert body["cpu"] == "256"
    assert container == {
        "name": "web",
        "image": "nginx:1.27",
        "memory": 256,
        "portMappings": [{"containerPort": 80, "hostPort": 0}],
    }


def test_falsy_fields_are_dropped_and_true_unserved_ones_refused() -> None:
    body = check_definition(BASE | {"volumes": []})
    assert "volumes" not in body
    err = _refused(check_definition, BASE | {"taskRoleArn": "arn:x"})
    assert err.code == "UnsupportedFeatureException"
    assert err.message == "taskRoleArn is not served on this machine."


@pytest.mark.parametrize(
    "change",
    [
        {"networkMode": "awsvpc"},
        {"requiresCompatibilities": ["FARGATE"]},
        {"containerDefinitions": []},
        {"containerDefinitions": [{"name": "a", "image": "x", "entryPoint": ["sh"]}]},
        {"containerDefinitions": [{"name": "a", "image": "x", "essential": False}]},
        {
            "containerDefinitions": [
                {
                    "name": "a",
                    "image": "x",
                    "memory": 256,
                    "portMappings": [{"containerPort": 80, "protocol": "udp"}],
                }
            ]
        },
        {
            "containerDefinitions": [
                {
                    "name": "a",
                    "image": "x",
                    "memory": 256,
                    "logConfiguration": {"logDriver": "awslogs"},
                }
            ]
        },
        {
            "containerDefinitions": [
                {
                    "name": "a",
                    "image": "x",
                    "memory": 256,
                    "logConfiguration": {"logDriver": "json-file", "options": {"max-size": "1m"}},
                }
            ]
        },
        {
            "containerDefinitions": [
                {
                    "name": "a",
                    "image": "x",
                    "memory": 256,
                    "secrets": [{"name": "s", "valueFrom": "arn"}],
                }
            ]
        },
        {"containerDefinitions": [{"name": "Bad Name", "image": "x", "memory": 256}]},
        {"family": "bad family!"},
        {"cpu": "1.5"},
        {"containerDefinitions": [{"name": "a", "image": "x", "memory": 2}]},
    ],
)
def test_unserved_or_bad_definitions_are_refused(change: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(Refused):
        check_definition(BASE | change)


def test_overrides_must_name_the_one_container() -> None:
    body = check_definition(BASE)
    ok = check_overrides(
        {
            "containerOverrides": [
                {
                    "name": "web",
                    "command": ["sh", "-c", "true"],
                    "environment": [{"name": "A", "value": "1"}],
                }
            ],
            "cpu": "512",
        },
        body,
    )
    assert ok == {
        "cpu": "512",
        "containerOverrides": [
            {"name": "web", "command": ["sh", "-c", "true"], "environment": {"A": "1"}}
        ],
    }
    assert (
        _refused(check_overrides, {"containerOverrides": [{"name": "other"}]}, body).code
        == "InvalidParameterException"
    )
    assert (
        _refused(
            check_overrides, {"resourceRequirements": [{"type": "GPU", "value": "1"}]}, body
        ).code
        == "UnsupportedFeatureException"
    )


def test_a_spec_takes_the_task_limits_and_a_free_port() -> None:
    body = check_definition(BASE)
    settings = ContainerSettings.model_validate({"cloud_run_containers": True})
    used = {20000}
    spec, shown = spec_for(new_hex(32), body, {}, used, settings)
    assert spec.memory_mb == 256
    assert spec.cpus == 1.0
    assert spec.ports == {80: 20001}
    assert shown == [{"containerPort": 80, "hostPort": 20001}]
    assert spec.user == "65532:65532"
    assert spec.pids == 256
    assert used == {20000, 20001}


def test_limits_come_from_the_task_first_and_a_missing_memory_is_refused() -> None:
    body = check_definition(BASE | {"memory": "512", "cpu": "2048"})
    assert task_limits(body, {"memory": "1024"}) == (1024, 2048)
    no_memory = check_definition(
        {"family": "app-x", "containerDefinitions": [{"name": "a", "image": "x"}]}
    )
    assert _refused(task_limits, no_memory, {}).code == "InvalidParameterException"


def test_the_port_range_can_run_out() -> None:
    settings = ContainerSettings.model_validate(
        {"container_port_min": 20000, "container_port_max": 20001}
    )
    assert pick_port({20000}, settings) == 20001
    with pytest.raises(ContainerError):
        pick_port({20000, 20001}, settings)


def test_the_settings_take_an_ami_map_and_refuse_anything_else() -> None:
    good = AmazonContainersSettings.model_validate(
        {"compute_vm_images": f'{{"{AMI}": "alpine:3.20"}}'}
    )
    assert good.vm_images == {AMI: "alpine:3.20"}
    assert AmazonContainersSettings.model_validate({}).vm_images == {}
    for bad in (
        "[]",
        "not json",
        '{"nope": "alpine"}',
        f'{{"{AMI}": 3}}',
        f'{{"{AMI}": "bad image!"}}',
    ):
        with pytest.raises(ValidationError):
            AmazonContainersSettings.model_validate({"compute_vm_images": bad})


def test_ecs_names_are_split_and_foreign_arns_refused() -> None:
    cfg = SimpleNamespace(cloud_region="us-east-1", cloud_account_id="000000000000")
    assert split_arn(cfg, "app-c") == (None, "app-c")
    assert split_arn(cfg, "arn:aws:ecs:us-east-1:000000000000:cluster/app-c") == (
        "cluster",
        "app-c",
    )
    assert (
        _refused(split_arn, cfg, "arn:aws:ecs:eu-west-1:000000000000:cluster/app-c").code
        == "InvalidParameterException"
    )


def test_refused_ecs_operations_get_a_reason_by_name() -> None:
    assert "daemons" in reason_for("CreateDaemon")
    assert (
        reason_for("DescribeNothingKnown")
        == "this part of ECS needs a service this machine does not have."
    )
    err = refusal("CreateGateway")
    assert err.code == "UnsupportedFeatureException"
    assert (
        err.message
        == "CreateGateway is not served on this machine: gateways are not served on this machine."
    )
    assert "RunTask" in ECS_OPERATIONS and "CreateCapacityProvider" in ECS_OPERATIONS


def test_the_ecs_name_list_is_the_whole_model() -> None:
    assert len(ECS_OPERATIONS) == 88
    assert len(EC2_ACTIONS) >= 800


def test_refused_ec2_actions_get_a_reason_by_name() -> None:
    assert ec2_reason("CreateKeyPair").startswith("key pairs")
    assert ec2_reason("DescribeNothingKnown").startswith("this part of EC2")
    err = ec2_refusal("AllocateAddress")
    assert err.code == "UnsupportedOperation"
    assert "addresses" in err.message


def test_the_form_is_a_tree_and_bad_forms_are_refused() -> None:
    tree = parse_form(
        "Action=RunInstances&MinCount=1&TagSpecification.1.ResourceType=instance&TagSpecification.1.Tag.1.Key=env"
    )
    assert tree["TagSpecification"]["1"]["Tag"]["1"]["Key"] == "env"
    assert number(tree, "MinCount", 1, 1) == 1
    assert items(tree, "TagSpecification")[0]["ResourceType"] == "instance"
    assert _refused(parse_form, "A=1&A=2").code == "InvalidParameterCombination"
    assert _refused(parse_form, "A=1&A.1=2").code == "InvalidParameterCombination"
    assert _refused(parse_form, "A..B=1").code == "InvalidParameterValue"
    assert _refused(parse_form, "A.1.2.3.4.5.6.7.8.9=1").code == "InvalidParameterValue"
    assert _refused(items, {"X": "1"}, "X").code == "InvalidParameterValue"
    assert _refused(strings, {"X": {"a": {}}}, "X").code == "InvalidParameterValue"


def test_flags_and_numbers_are_checked() -> None:
    node = {"On": "true", "Off": "false", "Bad": "maybe", "Count": "3", "Text": "x"}
    assert (
        flag(node, "On") is True and flag(node, "Off") is False and flag(node, "Gone", True) is True
    )
    assert _refused(flag, node, "Bad").code == "InvalidParameterValue"
    assert number(node, "Count", 1, 5) == 3
    assert _refused(number, node, "Count", 4, 5).code == "InvalidParameterValue"
    assert _refused(number, node, "Text", 0, 9).code == "InvalidParameterValue"


def test_ec2_answers_and_errors_are_xml_of_the_ec2_shape() -> None:
    body = answer_xml(
        "RunInstances",
        {"reservationId": "r-1", "instancesSet": [{"instanceId": "i-1", "tagSet": []}]},
        "req-1",
    )
    assert body.startswith(
        '<RunInstancesResponse xmlns="http://ec2.amazonaws.com/doc/2016-11-15/"><requestId>req-1</requestId>'
    )
    assert "<instancesSet><item><instanceId>i-1</instanceId><tagSet/></item></instancesSet>" in body
    error = error_xml("InvalidAction", "a < b & c", "req-2")
    assert (
        error == "<Response><Errors><Error><Code>InvalidAction</Code>"
        "<Message>a &lt; b &amp; c</Message></Error></Errors>"
        "<RequestID>req-2</RequestID></Response>"
    )


def test_sizes_images_and_ids() -> None:
    assert size_of(None) == ("t3.micro", 1024, 1.0)
    assert _refused(size_of, "m9.big").code == "InvalidParameterValue"
    settings = AmazonContainersSettings.model_validate(
        {"compute_vm_images": f'{{"{AMI}": "alpine:3.20"}}'}
    )
    assert image_of(settings, AMI) == "alpine:3.20"
    assert _refused(image_of, settings, "ami-ffffffff").code == "InvalidAMIID.NotFound"
    assert _refused(image_of, settings, None).code == "MissingParameter"
    assert is_instance_id("i-0123456789abcdef0")
    assert not is_instance_id("i-1")
