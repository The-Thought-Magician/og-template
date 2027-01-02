"""Elastic Load Balancing on our proxy: balancers, target groups, targets, listeners and rules,
tags and the refusals. Each call is a signed form post, as the client sends it. Targets here are
private addresses, which the address rule refuses unless the server allows local targets."""

import re
from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlencode

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import proxy, settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

FORM = {"content-type": "application/x-www-form-urlencoded"}
VERSION = "2015-12-01"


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


async def elb(aws: Aws, action: str, **params: str) -> httpx.Response:
    body = urlencode({"Action": action, "Version": VERSION, **params})
    return await aws.send("POST", "/", body.encode(), FORM, "elasticloadbalancing")


def code_of(text: str) -> str:
    found = re.search(r"<Code>([^<]+)</Code>", text)
    assert found is not None
    return found.group(1)


def arn_of(text: str, tag: str) -> str:
    found = re.search(rf"<{tag}>(arn:[^<]+)</{tag}>", text)
    assert found is not None
    return found.group(1)


async def test_balancer_group_and_fixed_listener_are_made(aws: Aws, on: None) -> None:
    made = await elb(aws, "CreateLoadBalancer", Name="web")
    assert made.status_code == 200
    lb = arn_of(made.text, "LoadBalancerArn")
    group = await elb(aws, "CreateTargetGroup", Name="web-tg", Port="8080")
    assert group.status_code == 200
    tg = arn_of(group.text, "TargetGroupArn")
    listener = await elb(
        aws,
        "CreateListener",
        LoadBalancerArn=lb,
        Port="8080",
        **{
            "DefaultActions.member.1.Type": "fixed-response",
            "DefaultActions.member.1.FixedResponseConfig.StatusCode": "200",
            "DefaultActions.member.1.FixedResponseConfig.MessageBody": "ok",
        },
    )
    assert listener.status_code == 200
    assert "web.us-east-1.elb.local:8080" in proxy._config.listeners
    assert tg.startswith("arn:aws:elasticloadbalancing:")


async def test_a_duplicate_name_and_a_private_target_are_refused(aws: Aws, on: None) -> None:
    await elb(aws, "CreateLoadBalancer", Name="dupe")
    again = await elb(aws, "CreateLoadBalancer", Name="dupe")
    assert code_of(again.text) == "DuplicateLoadBalancerName"
    await elb(aws, "CreateTargetGroup", Name="private-tg", Port="80")
    tg = await elb(aws, "DescribeTargetGroups", **{"Names.member.1": "private-tg"})
    tg_arn = arn_of(tg.text, "TargetGroupArn")
    target = await elb(
        aws, "RegisterTargets", TargetGroupArn=tg_arn, **{"Targets.member.1.Id": "10.0.0.5"}
    )
    assert code_of(target.text) == "InvalidTarget"


async def test_a_listener_with_https_is_refused_with_a_reason(aws: Aws, on: None) -> None:
    lb = arn_of((await elb(aws, "CreateLoadBalancer", Name="secure")).text, "LoadBalancerArn")
    refused = await elb(aws, "CreateListener", LoadBalancerArn=lb, Port="443", Protocol="HTTPS")
    assert code_of(refused.text) == "OperationNotPermitted"
    assert "HTTPS" in refused.text


async def test_an_unknown_action_and_a_marker_are_refused(aws: Aws, on: None) -> None:
    unknown = await elb(aws, "NoSuchThing")
    assert code_of(unknown.text) == "InvalidAction"
    marked = await elb(aws, "DescribeLoadBalancers", Marker="x")
    assert code_of(marked.text) == "InvalidNextToken"


async def test_a_balancer_in_use_group_cannot_be_deleted(aws: Aws, on: None) -> None:
    lb = arn_of((await elb(aws, "CreateLoadBalancer", Name="busy")).text, "LoadBalancerArn")
    group = await elb(aws, "CreateTargetGroup", Name="busy-tg", Port="80")
    tg = arn_of(group.text, "TargetGroupArn")
    await elb(
        aws,
        "CreateListener",
        LoadBalancerArn=lb,
        Port="80",
        **{"DefaultActions.member.1.Type": "forward", "DefaultActions.member.1.TargetGroupArn": tg},
    )
    gone = await elb(aws, "DeleteTargetGroup", TargetGroupArn=tg)
    assert code_of(gone.text) == "ResourceInUse"
