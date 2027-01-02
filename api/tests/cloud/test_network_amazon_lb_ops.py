"""Elastic Load Balancing on our proxy, every operation over HTTP to the database: balancers,
their attributes and tags, target groups, targets and their health, listeners and rules, the
priority of rules, and every refusal. The services are switched on here; no address is called.
Each call is a signed form post, as the client sends it."""

from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlencode
from xml.etree import ElementTree

import pytest
from fastapi import FastAPI

from app.cloud.network import (
    amazon_lb,
    amazon_lb_groups,
    amazon_lb_ops,
    amazon_lb_rules,
    proxy,
    settings_amazon,
)
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

FORM = {"content-type": "application/x-www-form-urlencoded"}
VERSION = "2015-12-01"
MISSING = "arn:aws:elasticloadbalancing:us-east-1:000000000000:loadbalancer/app/none/none"


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    """This file's client: a key that may use every network name."""
    async for signer in open_aws(cloud):
        yield signer


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(
        settings_amazon,
        "network_settings",
        lambda: NetworkSettings(
            network_gateways_enabled=False,
            network_balancers_enabled=True,
            network_dns_enabled=False,
            network_certificates_enabled=False,
        ),
    )
    yield
    proxy.apply(proxy.Config())


async def elb(aws: Aws, action: str, **params: str) -> tuple[int, ElementTree.Element]:
    body = urlencode({"Action": action, "Version": VERSION, **params})
    response = await aws.send("POST", "/", body.encode(), FORM, "elasticloadbalancing")
    root = ElementTree.fromstring(response.content)
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    return response.status_code, root


def code(root: ElementTree.Element) -> str:
    return root.findtext(".//Code") or ""


async def refused(aws: Aws, action: str, expected: str, **params: str) -> None:
    status, root = await elb(aws, action, **params)
    assert status == 400
    assert code(root) == expected


async def balancer(aws: Aws, name: str = "shop") -> str:
    status, root = await elb(aws, "CreateLoadBalancer", Name=name)
    assert status == 200
    return root.findtext(".//LoadBalancerArn") or ""


async def group(aws: Aws, name: str = "web-tg", port: str = "8080") -> str:
    status, root = await elb(aws, "CreateTargetGroup", Name=name, Port=port)
    assert status == 200
    return root.findtext(".//TargetGroupArn") or ""


async def forward_listener(aws: Aws, lb: str, tg: str, port: str = "8080") -> str:
    status, root = await elb(
        aws,
        "CreateListener",
        LoadBalancerArn=lb,
        Port=port,
        **{"DefaultActions.member.1.Type": "forward", "DefaultActions.member.1.TargetGroupArn": tg},
    )
    assert status == 200
    return root.findtext(".//ListenerArn") or ""


async def path_rule(aws: Aws, listener: str, tg: str, priority: str, path: str) -> str:
    status, root = await elb(
        aws,
        "CreateRule",
        ListenerArn=listener,
        Priority=priority,
        **{
            "Conditions.member.1.Field": "path-pattern",
            "Conditions.member.1.Values.member.1": path,
            "Actions.member.1.Type": "forward",
            "Actions.member.1.TargetGroupArn": tg,
        },
    )
    assert status == 200
    return root.findtext(".//RuleArn") or ""


def priorities_of(root: ElementTree.Element) -> dict[str, str]:
    return {
        rule.findtext("RuleArn") or "": rule.findtext("Priority") or ""
        for rule in root.findall(".//Rules/member")
    }


async def test_a_balancer_is_made_described_and_deleted(aws: Aws, on: None) -> None:
    lb = await balancer(aws, "shop")
    status, root = await elb(aws, "DescribeLoadBalancers", **{"Names.member.1": "shop"})
    assert status == 200
    assert root.findtext(".//LoadBalancerArn") == lb
    assert root.findtext(".//LoadBalancerName") == "shop"
    assert (await elb(aws, "DeleteLoadBalancer", LoadBalancerArn=lb))[0] == 200
    await refused(
        aws, "DescribeLoadBalancers", "LoadBalancerNotFound", **{"Names.member.1": "shop"}
    )


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"Name": "shop", "Type": "network"}, "OperationNotPermitted"),
        ({"Name": "shop", "IpAddressType": "dualstack"}, "OperationNotPermitted"),
        ({"Name": "shop", "SubnetMappings.member.1.SubnetId": "subnet-1"}, "OperationNotPermitted"),
        ({"Name": "shop", "Scheme": "open"}, "ValidationError"),
        ({"Name": "-bad-"}, "ValidationError"),
        ({"Name": "x" * 33}, "ValidationError"),
    ],
)
async def test_a_balancer_of_another_kind_or_a_bad_name_is_refused(
    aws: Aws,
    on: None,
    params: dict[str, str],
    expected: str,
) -> None:
    await refused(aws, "CreateLoadBalancer", expected, **params)


async def test_a_taken_balancer_name_is_refused(aws: Aws, on: None) -> None:
    await balancer(aws, "shop")
    await refused(aws, "CreateLoadBalancer", "DuplicateLoadBalancerName", Name="shop")


async def test_a_key_without_a_network_prefix_cannot_make_a_balancer(
    aws: Aws,
    limited: Aws,
    on: None,
) -> None:
    await refused(limited, "CreateLoadBalancer", "OperationNotPermitted", Name="shop")


async def test_deletion_protection_holds_a_balancer_until_it_is_off(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    protect = {
        "Attributes.member.1.Key": "deletion_protection.enabled",
        "Attributes.member.1.Value": "true",
    }
    status, root = await elb(aws, "ModifyLoadBalancerAttributes", LoadBalancerArn=lb, **protect)
    assert status == 200
    assert root.findtext(".//Value") == "true"
    await refused(aws, "DeleteLoadBalancer", "OperationNotPermitted", LoadBalancerArn=lb)
    unprotect = {
        "Attributes.member.1.Key": "deletion_protection.enabled",
        "Attributes.member.1.Value": "false",
    }
    await elb(aws, "ModifyLoadBalancerAttributes", LoadBalancerArn=lb, **unprotect)
    assert (await elb(aws, "DeleteLoadBalancer", LoadBalancerArn=lb))[0] == 200


async def test_balancer_attributes_are_read_and_only_served_ones_are_set(
    aws: Aws, on: None
) -> None:
    lb = await balancer(aws)
    status, root = await elb(aws, "DescribeLoadBalancerAttributes", LoadBalancerArn=lb)
    assert status == 200
    assert root.findtext(".//Key") == "deletion_protection.enabled"
    assert root.findtext(".//Value") == "false"
    timeout = {
        "Attributes.member.1.Key": "idle_timeout.timeout_seconds",
        "Attributes.member.1.Value": "30",
    }
    await refused(
        aws,
        "ModifyLoadBalancerAttributes",
        "InvalidConfigurationRequest",
        LoadBalancerArn=lb,
        **timeout,
    )
    await refused(
        aws,
        "ModifyLoadBalancerAttributes",
        "ValidationError",
        LoadBalancerArn=lb,
        **{"Attributes.member.1": "abc"},
    )
    await refused(
        aws, "DescribeLoadBalancerAttributes", "LoadBalancerNotFound", LoadBalancerArn=MISSING
    )


async def test_balancer_and_group_tags_are_added_listed_and_removed(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    both = {
        "ResourceArns.member.1": lb,
        "ResourceArns.member.2": tg,
        "Tags.member.1.Key": "env",
        "Tags.member.1.Value": "dev",
    }
    assert (await elb(aws, "AddTags", **both))[0] == 200
    status, root = await elb(aws, "DescribeTags", **{"ResourceArns.member.1": lb})
    assert status == 200
    assert [node.text for node in root.findall(".//Tags/member/Key")] == ["env"]
    assert (
        await elb(aws, "RemoveTags", **{"ResourceArns.member.1": lb, "TagKeys.member.1": "env"})
    )[0] == 200
    status, root = await elb(aws, "DescribeTags", **{"ResourceArns.member.1": lb})
    assert root.findall(".//Tags/member/Key") == []


async def test_a_listener_arn_cannot_be_tagged_here(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    await refused(
        aws, "DescribeTags", "UnsupportedOperation", **{"ResourceArns.member.1": listener}
    )


async def test_a_target_group_is_made_described_and_modified(aws: Aws, on: None) -> None:
    tg = await group(aws, "web-tg", "8080")
    status, root = await elb(aws, "DescribeTargetGroups", **{"Names.member.1": "web-tg"})
    assert status == 200
    assert root.findtext(".//TargetGroupArn") == tg
    assert root.findtext(".//Port") == "8080"
    status, root = await elb(
        aws,
        "ModifyTargetGroup",
        TargetGroupArn=tg,
        HealthCheckPath="/health",
        HealthCheckIntervalSeconds="10",
        **{"Matcher.HttpCode": "200-299"},
    )
    assert status == 200
    assert root.findtext(".//HealthCheckPath") == "/health"
    assert root.findtext(".//HttpCode") == "200-299"
    await refused(
        aws,
        "ModifyTargetGroup",
        "ValidationError",
        TargetGroupArn=tg,
        HealthCheckIntervalSeconds="1",
    )
    await refused(aws, "ModifyTargetGroup", "ValidationError", TargetGroupArn=tg, Matcher="abc")
    await refused(aws, "ModifyTargetGroup", "TargetGroupNotFound", TargetGroupArn=MISSING)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"Name": "tg", "TargetType": "instance"}, "OperationNotPermitted"),
        ({"Name": "tg", "Protocol": "HTTPS"}, "OperationNotPermitted"),
        ({"Name": "tg", "ProtocolVersion": "GRPC"}, "OperationNotPermitted"),
        ({"Name": "tg", "HealthCheckProtocol": "TCP"}, "OperationNotPermitted"),
        ({"Name": "tg", "TargetControlPort": "9000"}, "OperationNotPermitted"),
        ({"Name": "tg", "Port": "0"}, "ValidationError"),
        ({"Name": "-tg-"}, "ValidationError"),
    ],
)
async def test_a_target_group_of_another_kind_is_refused(
    aws: Aws,
    on: None,
    extra: dict[str, str],
    expected: str,
) -> None:
    await refused(aws, "CreateTargetGroup", expected, **extra)


async def test_a_taken_target_group_name_is_refused(aws: Aws, on: None) -> None:
    await group(aws, "web-tg")
    await refused(aws, "CreateTargetGroup", "DuplicateTargetGroupName", Name="web-tg", Port="80")


async def test_targets_are_registered_described_and_deregistered(
    aws: Aws,
    on: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The address rule is replaced here, so that the flow of targets is checked. The rule itself
    # is checked by the refusals below: plain http is refused unless CLOUD_PUSH_LOCAL is true.
    monkeypatch.setattr(proxy, "check_target", lambda url, local: None)
    tg = await group(aws)
    registered = {"Targets.member.1.Id": "8.8.8.8", "Targets.member.1.Port": "9000"}
    assert (await elb(aws, "RegisterTargets", TargetGroupArn=tg, **registered))[0] == 200
    status, root = await elb(aws, "DescribeTargetHealth", TargetGroupArn=tg)
    assert status == 200
    assert root.findtext(".//Id") == "8.8.8.8"
    assert root.findtext(".//State") == "initial"
    status, root = await elb(
        aws, "DescribeTargetHealth", TargetGroupArn=tg, **{"Targets.member.1.Id": "1.1.1.1"}
    )
    assert root.findtext(".//State") == "unused"
    assert (await elb(aws, "DeregisterTargets", TargetGroupArn=tg, **registered))[0] == 200
    status, root = await elb(aws, "DescribeTargetHealth", TargetGroupArn=tg)
    assert root.findall(".//TargetHealthDescriptions/member") == []


@pytest.mark.parametrize("ident", ["10.0.0.5", "not-an-ip", "i-0123456789"])
async def test_a_target_that_is_not_a_reachable_address_is_refused(
    aws: Aws,
    on: None,
    ident: str,
) -> None:
    tg = await group(aws)
    await refused(
        aws, "RegisterTargets", "InvalidTarget", TargetGroupArn=tg, **{"Targets.member.1.Id": ident}
    )


async def test_target_group_attributes_keep_only_the_served_values(aws: Aws, on: None) -> None:
    tg = await group(aws)
    status, root = await elb(aws, "DescribeTargetGroupAttributes", TargetGroupArn=tg)
    assert status == 200
    keys = [node.text for node in root.findall(".//Key")]
    assert "load_balancing.algorithm.type" in keys
    served = {"Attributes.member.1.Key": "stickiness.enabled", "Attributes.member.1.Value": "false"}
    assert (await elb(aws, "ModifyTargetGroupAttributes", TargetGroupArn=tg, **served))[0] == 200
    sticky = {"Attributes.member.1.Key": "stickiness.enabled", "Attributes.member.1.Value": "true"}
    await refused(
        aws,
        "ModifyTargetGroupAttributes",
        "InvalidConfigurationRequest",
        TargetGroupArn=tg,
        **sticky,
    )
    await refused(
        aws,
        "ModifyTargetGroupAttributes",
        "ValidationError",
        TargetGroupArn=tg,
        **{"Attributes.member.1": "abc"},
    )


async def test_a_group_a_listener_forwards_to_cannot_be_deleted(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    await refused(aws, "DeleteTargetGroup", "ResourceInUse", TargetGroupArn=tg)
    assert (await elb(aws, "DeleteListener", ListenerArn=listener))[0] == 200
    assert (await elb(aws, "DeleteTargetGroup", TargetGroupArn=tg))[0] == 200
    await refused(
        aws, "DescribeTargetGroups", "TargetGroupNotFound", **{"TargetGroupArns.member.1": tg}
    )


async def test_a_listener_is_made_described_changed_and_deleted(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg, "8080")
    assert any(key.endswith(":8080") for key in proxy._config.listeners)
    status, root = await elb(aws, "DescribeListeners", LoadBalancerArn=lb)
    assert status == 200
    assert root.findtext(".//ListenerArn") == listener
    status, _ = await elb(aws, "ModifyListener", ListenerArn=listener, Port="8081")
    assert status == 200
    assert any(key.endswith(":8081") for key in proxy._config.listeners)
    await refused(
        aws, "DescribeListeners", "ListenerNotFound", **{"ListenerArns.member.1": MISSING}
    )
    assert (await elb(aws, "DeleteListener", ListenerArn=listener))[0] == 200
    await refused(aws, "DeleteListener", "ListenerNotFound", ListenerArn=listener)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"Protocol": "HTTPS"}, "OperationNotPermitted"),
        (
            {"Certificates.member.1.CertificateArn": "arn:aws:acm:us-east-1:1:certificate/x"},
            "OperationNotPermitted",
        ),
        ({"DefaultActions.member.1.Type": "authenticate-oidc"}, "OperationNotPermitted"),
        (
            {
                "DefaultActions.member.1.Type": "forward",
                "DefaultActions.member.1.TargetGroupArn": MISSING,
            },
            "TargetGroupNotFound",
        ),
    ],
)
async def test_a_listener_of_another_kind_is_refused(
    aws: Aws,
    on: None,
    extra: dict[str, str],
    expected: str,
) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    base = {
        "LoadBalancerArn": lb,
        "Port": "8090",
        "DefaultActions.member.1.Type": "forward",
        "DefaultActions.member.1.TargetGroupArn": tg,
    }
    await refused(aws, "CreateListener", expected, **(base | extra))


async def test_a_listener_needs_one_default_action_and_a_free_port(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    await refused(aws, "CreateListener", "ValidationError", LoadBalancerArn=lb, Port="8080")
    await forward_listener(aws, lb, tg, "8080")
    await refused(
        aws,
        "CreateListener",
        "DuplicateListener",
        LoadBalancerArn=lb,
        Port="8080",
        **{"DefaultActions.member.1.Type": "forward", "DefaultActions.member.1.TargetGroupArn": tg},
    )


async def test_a_rule_is_made_and_its_conditions_and_actions_are_checked(
    aws: Aws, on: None
) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    rule = await path_rule(aws, listener, tg, "10", "/api/*")
    await refused(
        aws,
        "CreateRule",
        "PriorityInUse",
        ListenerArn=listener,
        Priority="10",
        **{
            "Conditions.member.1.Field": "path-pattern",
            "Conditions.member.1.Values.member.1": "/x",
            "Actions.member.1.Type": "forward",
            "Actions.member.1.TargetGroupArn": tg,
        },
    )
    status, root = await elb(aws, "DescribeRules", ListenerArn=listener)
    assert status == 200
    assert rule in [node.text for node in root.findall(".//RuleArn")]
    assert len(root.findall(".//RuleArn")) == 2
    assert "default" in [node.text for node in root.findall(".//Priority")]


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (
            {
                "Conditions.member.1.Field": "source-ip",
                "Conditions.member.1.Values.member.1": "10.0.0.0/8",
            },
            "OperationNotPermitted",
        ),
        ({"Actions.member.1.Type": "redirect"}, "OperationNotPermitted"),
        ({"Priority": "0"}, "ValidationError"),
        ({"Tags.member.1.Key": "x", "Tags.member.1.Value": "y"}, "OperationNotPermitted"),
        (
            {
                "Conditions.member.2.Field": "path-pattern",
                "Conditions.member.2.Values.member.1": "/again",
            },
            "OperationNotPermitted",
        ),
        (
            {
                "Actions.member.1.Type": "fixed-response",
                "Actions.member.1.FixedResponseConfig.StatusCode": "700",
            },
            "ValidationError",
        ),
    ],
)
async def test_a_rule_of_another_kind_is_refused(
    aws: Aws,
    on: None,
    extra: dict[str, str],
    expected: str,
) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    base = {
        "ListenerArn": listener,
        "Priority": "10",
        "Conditions.member.1.Field": "path-pattern",
        "Conditions.member.1.Values.member.1": "/api/*",
        "Actions.member.1.Type": "forward",
        "Actions.member.1.TargetGroupArn": tg,
    }
    await refused(aws, "CreateRule", expected, **(base | extra))


async def test_a_rule_can_be_changed_and_the_default_rule_cannot(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    rule = await path_rule(aws, listener, tg, "10", "/api/*")
    status, root = await elb(aws, "DescribeRules", ListenerArn=listener)
    default = next(node.text for node in root.findall(".//RuleArn") if node.text != rule)
    assert default is not None
    status, root = await elb(
        aws,
        "ModifyRule",
        RuleArn=rule,
        **{
            "Actions.member.1.Type": "fixed-response",
            "Actions.member.1.FixedResponseConfig.StatusCode": "503",
            "Actions.member.1.FixedResponseConfig.MessageBody": "down",
        },
    )
    assert status == 200
    assert root.findtext(".//StatusCode") == "503"
    await refused(
        aws,
        "ModifyRule",
        "OperationNotPermitted",
        RuleArn=default,
        **{"Actions.member.1.Type": "forward", "Actions.member.1.TargetGroupArn": tg},
    )
    await refused(aws, "DeleteRule", "OperationNotPermitted", RuleArn=default)
    await refused(aws, "DescribeRules", "RuleNotFound", **{"RuleArns.member.1": MISSING})
    assert (await elb(aws, "DeleteRule", RuleArn=rule))[0] == 200
    status, root = await elb(aws, "DescribeRules", ListenerArn=listener)
    assert root.findall(".//RuleArn") and len(root.findall(".//RuleArn")) == 1


async def test_two_rules_swap_priorities_in_one_call(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    first = await path_rule(aws, listener, tg, "10", "/a/*")
    second = await path_rule(aws, listener, tg, "20", "/b/*")
    swap = {
        "RulePriorities.member.1.RuleArn": first,
        "RulePriorities.member.1.Priority": "20",
        "RulePriorities.member.2.RuleArn": second,
        "RulePriorities.member.2.Priority": "10",
    }
    status, _ = await elb(aws, "SetRulePriorities", **swap)
    assert status == 200
    _, root = await elb(aws, "DescribeRules", ListenerArn=listener)
    assert priorities_of(root)[first] == "20"
    assert priorities_of(root)[second] == "10"


async def test_every_rule_priority_in_one_call_is_kept(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    first = await path_rule(aws, listener, tg, "10", "/a/*")
    second = await path_rule(aws, listener, tg, "20", "/b/*")
    move = {
        "RulePriorities.member.1.RuleArn": first,
        "RulePriorities.member.1.Priority": "30",
        "RulePriorities.member.2.RuleArn": second,
        "RulePriorities.member.2.Priority": "40",
    }
    assert (await elb(aws, "SetRulePriorities", **move))[0] == 200
    _, root = await elb(aws, "DescribeRules", ListenerArn=listener)
    assert priorities_of(root)[first] == "30"
    assert priorities_of(root)[second] == "40"


async def test_a_priority_taken_by_another_rule_is_refused(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    first = await path_rule(aws, listener, tg, "10", "/a/*")
    await path_rule(aws, listener, tg, "20", "/b/*")
    taken = {"RulePriorities.member.1.RuleArn": first, "RulePriorities.member.1.Priority": "20"}
    await refused(aws, "SetRulePriorities", "PriorityInUse", **taken)
    _, root = await elb(aws, "DescribeRules", ListenerArn=listener)
    assert priorities_of(root)[first] == "10"


async def test_the_default_rule_has_no_priority_to_set(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    _, root = await elb(aws, "DescribeRules", ListenerArn=listener)
    default = next(node.text for node in root.findall(".//RuleArn"))
    await refused(
        aws,
        "SetRulePriorities",
        "OperationNotPermitted",
        **{"RulePriorities.member.1.RuleArn": default, "RulePriorities.member.1.Priority": "5"},
    )


@pytest.mark.parametrize(
    "action",
    ["DescribeLoadBalancers", "DescribeTargetGroups", "DescribeListeners", "DescribeRules"],
)
async def test_a_marker_is_refused_because_none_is_issued(aws: Aws, on: None, action: str) -> None:
    await refused(aws, action, "InvalidNextToken", Marker="next")


@pytest.mark.parametrize("action", sorted(amazon_lb.REFUSED))
async def test_every_refused_operation_says_why(aws: Aws, on: None, action: str) -> None:
    await refused(aws, action, "OperationNotPermitted")


async def test_an_unknown_action_is_refused(aws: Aws, on: None) -> None:
    await refused(aws, "NoSuchAction", "InvalidAction")


async def test_a_target_group_of_another_kind_or_name_or_a_taken_one_is_refused(
    aws: Aws, limited: Aws, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await refused(
        aws, "CreateTargetGroup", "OperationNotPermitted", Name="v6-tg", IpAddressType="ipv6"
    )
    await refused(limited, "CreateTargetGroup", "OperationNotPermitted", Name="web-tg")
    await group(aws, "web-tg")
    await refused(aws, "CreateTargetGroup", "DuplicateTargetGroupName", Name="web-tg")
    monkeypatch.setattr(amazon_lb_groups, "MAX_GROUPS", 1)
    await refused(aws, "CreateTargetGroup", "TooManyTargetGroups", Name="another-tg")


async def test_a_target_group_is_found_by_the_listener_that_forwards_to_it(
    aws: Aws, on: None
) -> None:
    lb = await balancer(aws)
    served = await group(aws, "served-tg")
    await group(aws, "unserved-tg")
    await forward_listener(aws, lb, served)
    status, root = await elb(aws, "DescribeTargetGroups", LoadBalancerArn=lb)
    assert status == 200
    assert [node.text for node in root.findall(".//TargetGroupArn")] == [served]


async def test_a_target_group_health_check_can_be_switched_off(aws: Aws, on: None) -> None:
    tg = await group(aws, "quiet-tg")
    status, _ = await elb(aws, "ModifyTargetGroup", TargetGroupArn=tg, HealthCheckEnabled="false")
    assert status == 200
    status, root = await elb(aws, "DescribeTargetGroups", **{"Names.member.1": "quiet-tg"})
    assert root.findtext(".//HealthCheckEnabled") == "false"


async def test_a_target_that_is_not_an_entry_is_refused_and_a_repeat_is_kept_once(
    aws: Aws, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(proxy, "check_target", lambda url, local: None)
    tg = await group(aws)
    await refused(
        aws, "RegisterTargets", "ValidationError", TargetGroupArn=tg, **{"Targets.member.1": "x"}
    )
    target = {"Targets.member.1.Id": "8.8.8.8", "Targets.member.1.Port": "9000"}
    assert (await elb(aws, "RegisterTargets", TargetGroupArn=tg, **target))[0] == 200
    assert (await elb(aws, "RegisterTargets", TargetGroupArn=tg, **target))[0] == 200
    status, root = await elb(aws, "DescribeTargetHealth", TargetGroupArn=tg)
    assert len(root.findall(".//Target")) == 1


async def test_the_target_limit_of_a_group_is_kept(
    aws: Aws, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(proxy, "check_target", lambda url, local: None)
    monkeypatch.setattr(amazon_lb_groups, "MAX_TARGETS", 1)
    tg = await group(aws)
    first = {"Targets.member.1.Id": "8.8.8.8", "Targets.member.1.Port": "9000"}
    assert (await elb(aws, "RegisterTargets", TargetGroupArn=tg, **first))[0] == 200
    second = {"Targets.member.1.Id": "8.8.4.4", "Targets.member.1.Port": "9000"}
    await refused(aws, "RegisterTargets", "TooManyTargets", TargetGroupArn=tg, **second)


async def test_tags_and_balancers_over_their_limits_are_refused(
    aws: Aws, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    too_many = {f"Tags.member.{n}.Key": f"k{n}" for n in range(1, 52)}
    await refused(aws, "CreateLoadBalancer", "ValidationError", Name="many-tags", **too_many)
    extra = {"Tags.member.1.Key": "a", "Tags.member.1.Value": "b", "Tags.member.1.Other": "c"}
    await refused(aws, "CreateTargetGroup", "ValidationError", Name="extra-tg", **extra)
    await refused(
        aws, "CreateTargetGroup", "ValidationError", Name="text-tg", **{"Tags.member.1": "x"}
    )
    monkeypatch.setattr(amazon_lb_ops, "MAX_BALANCERS", 1)
    lb = await balancer(aws, "only")
    await refused(aws, "CreateLoadBalancer", "TooManyLoadBalancers", Name="second")
    monkeypatch.setattr(amazon_lb_ops, "MAX_TAGS", 1)
    await elb(aws, "AddTags", **{"ResourceArns.member.1": lb, "Tags.member.1.Key": "env"})
    await refused(
        aws,
        "AddTags",
        "TooManyTags",
        **{"ResourceArns.member.1": lb, "Tags.member.1.Key": "team"},
    )


async def test_rule_actions_and_conditions_are_checked_in_detail(aws: Aws, on: None) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    path = {
        "Conditions.member.1.Field": "path-pattern",
        "Conditions.member.1.Values.member.1": "/x",
    }
    forward = {"Actions.member.1.Type": "forward", "Actions.member.1.TargetGroupArn": tg}
    one_group = {
        "Actions.member.1.Type": "forward",
        "Actions.member.1.ForwardConfig.TargetGroups.member.1.TargetGroupArn": tg,
    }
    weighted = {
        **one_group,
        "Actions.member.1.ForwardConfig.TargetGroups.member.2.TargetGroupArn": tg,
    }
    content = {
        "Actions.member.1.Type": "fixed-response",
        "Actions.member.1.FixedResponseConfig.StatusCode": "200",
        "Actions.member.1.FixedResponseConfig.ContentType": "image/png",
    }
    method = {
        "Conditions.member.1.Field": "http-request-method",
        "Conditions.member.1.Values.member.1": "get",
    }
    host = {
        "Conditions.member.1.Field": "host-header",
        "Conditions.member.1.Values.member.1": "Shop.Test",
    }

    async def rule(priority: str, **params: str) -> None:
        await refused(
            aws, "CreateRule", "ValidationError", ListenerArn=listener, Priority=priority, **params
        )

    await rule("10", **path, **{"Actions.member.1": "forward"})
    await refused(
        aws,
        "CreateRule",
        "OperationNotPermitted",
        ListenerArn=listener,
        Priority="10",
        **path,
        **weighted,
    )
    status, _ = await elb(
        aws, "CreateRule", ListenerArn=listener, Priority="11", **path, **one_group
    )
    assert status == 200
    await rule("12", **path, **{"Actions.member.1.Type": "forward"})
    await rule("12", **path, **content)
    await rule("12", **{"Conditions.member.1": "x"}, **forward)
    await rule("12", **{"Conditions.member.1.Field": "path-pattern"}, **forward)
    await rule("12", **forward)
    status, _ = await elb(
        aws, "CreateRule", ListenerArn=listener, Priority="13", **forward, **method
    )
    assert status == 200
    status, _ = await elb(aws, "CreateRule", ListenerArn=listener, Priority="14", **forward, **host)
    assert status == 200


async def test_a_rule_in_a_second_listener_is_found_and_changed(
    aws: Aws, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lb = await balancer(aws)
    tg = await group(aws)
    first = await forward_listener(aws, lb, tg)
    second = await forward_listener(aws, lb, tg, port="9090")
    rule = await path_rule(aws, second, tg, "10", "/api/*")
    status, _ = await elb(
        aws,
        "ModifyRule",
        RuleArn=rule,
        **{
            "Conditions.member.1.Field": "path-pattern",
            "Conditions.member.1.Values.member.1": "/v2/*",
        },
    )
    assert status == 200
    status, _ = await elb(
        aws,
        "ModifyListener",
        ListenerArn=first,
        **{"DefaultActions.member.1.Type": "forward", "DefaultActions.member.1.TargetGroupArn": tg},
    )
    assert status == 200
    await refused(aws, "ModifyRule", "RuleNotFound", RuleArn=f"{rule}-missing")
    await refused(aws, "SetRulePriorities", "ValidationError", **{"RulePriorities.member.1": "x"})
    monkeypatch.setattr(amazon_lb_rules, "MAX_LISTENERS", 2)
    await refused(aws, "CreateListener", "TooManyListeners", LoadBalancerArn=lb, Port="7070")
    monkeypatch.setattr(amazon_lb_rules, "MAX_RULES", 1)
    await refused(
        aws,
        "CreateRule",
        "TooManyRules",
        ListenerArn=second,
        Priority="11",
        **{
            "Conditions.member.1.Field": "path-pattern",
            "Conditions.member.1.Values.member.1": "/z",
            "Actions.member.1.Type": "forward",
            "Actions.member.1.TargetGroupArn": tg,
        },
    )
