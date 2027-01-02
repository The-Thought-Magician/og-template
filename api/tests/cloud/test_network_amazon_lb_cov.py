"""Elastic Load Balancing on our proxy, the edge cases the other files leave: a single value given
where a list is read, an attribute with no key, a group used only by a second listener, an HTTPS
change to a listener, and a rule or listener named by the wrong kind of arn. The services are
switched on by the fixture of the file these helpers come from; no address is called."""

from . import test_network_amazon_lb_ops as lb_ops
from .conftest import Aws
from .test_network_amazon_lb_ops import balancer, elb, forward_listener, group, path_rule, refused

# The fixtures of the balancer file: a key that may use every name, and the switch that turns on.
aws = lb_ops.aws
on = lb_ops.on


async def test_a_single_value_given_where_a_list_is_read_is_taken_as_one_item(
    aws: Aws, on: None
) -> None:
    lb = await balancer(aws, "shop")
    status, root = await elb(aws, "DescribeLoadBalancers", Names="shop")
    assert status == 200
    assert root.findtext(".//LoadBalancerArn") == lb


async def test_a_target_group_attribute_without_a_key_is_refused(aws: Aws, on: None) -> None:
    tg = await group(aws)
    await refused(
        aws,
        "ModifyTargetGroupAttributes",
        "ValidationError",
        TargetGroupArn=tg,
        **{"Attributes.member.1.Value": "x"},
    )


async def test_a_group_used_only_by_the_second_listener_cannot_be_deleted(
    aws: Aws, on: None
) -> None:
    lb = await balancer(aws, "shop")
    first = await group(aws, "first-tg", "8080")
    second = await group(aws, "second-tg", "9090")
    await forward_listener(aws, lb, first, "8080")
    await forward_listener(aws, lb, second, "9090")
    # The listeners are kept in the order of their random arns, so each group is tried: one of the
    # two is found only past the other's listener.
    await refused(aws, "DeleteTargetGroup", "ResourceInUse", TargetGroupArn=first)
    await refused(aws, "DeleteTargetGroup", "ResourceInUse", TargetGroupArn=second)


async def test_a_listener_cannot_be_changed_to_https(aws: Aws, on: None) -> None:
    lb = await balancer(aws, "shop")
    listener = await forward_listener(aws, lb, await group(aws))
    await refused(
        aws, "ModifyListener", "OperationNotPermitted", ListenerArn=listener, Protocol="HTTPS"
    )


async def test_a_rule_arn_given_as_a_listener_is_listener_not_found(aws: Aws, on: None) -> None:
    lb = await balancer(aws, "shop")
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    rule = await path_rule(aws, listener, tg, "10", "/pets/*")
    await refused(aws, "ModifyListener", "ListenerNotFound", ListenerArn=rule, Port="9000")


async def test_a_listener_arn_given_as_a_rule_is_rule_not_found(aws: Aws, on: None) -> None:
    lb = await balancer(aws, "shop")
    tg = await group(aws)
    listener = await forward_listener(aws, lb, tg)
    await path_rule(aws, listener, tg, "10", "/pets/*")
    await refused(aws, "ModifyRule", "RuleNotFound", RuleArn=listener)


async def test_a_rule_of_the_second_listener_is_found_past_the_first(aws: Aws, on: None) -> None:
    lb = await balancer(aws, "shop")
    tg = await group(aws)
    await forward_listener(aws, lb, tg, "8080")
    second = await forward_listener(aws, lb, tg, "9090")
    rule = await path_rule(aws, second, tg, "10", "/pets/*")
    status, root = await elb(
        aws,
        "ModifyRule",
        RuleArn=rule,
        **{
            "Conditions.member.1.Field": "path-pattern",
            "Conditions.member.1.Values.member.1": "/cats/*",
        },
    )
    assert status == 200
    assert root.findtext(".//Rules/member/Conditions/member/Values/member") == "/cats/*"
