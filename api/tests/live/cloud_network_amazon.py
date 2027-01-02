# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official AWS SDK for Python (boto3) clients of API Gateway, Elastic Load Balancing,
Route 53 and ACM against a running server, with the network services switched on.

It prints each check that passed.

It is not part of the test run. Set these first, with the values `key add --cloud amazon
--network ""` printed:

    AWS_NETWORK_URL          the server address, for example http://127.0.0.1:8200
    AWS_ACCESS_KEY_ID        the key the server printed
    AWS_SECRET_ACCESS_KEY    its secret
    AWS_REGION               optional, the region the server signs for (us-east-1 by default)

Then run:
    uv run --with boto3 python tests/live/cloud_network_amazon.py
It makes and deletes its own resources, whose names start with "live". The key must have the
network prefix "" (every name) or one that "live" starts with. Nothing here calls a real cloud:
the target check sends to a private address, which the server refuses unless it allows local
targets, so that check expects the refusal.
"""

import os
import sys
import uuid
from collections.abc import Callable

import boto3
from botocore.exceptions import ClientError

PASSED: list[str] = []


def check(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        sys.exit(1)
    PASSED.append(label)
    print(f"passed {label}")


def refused(code: str, action: Callable[[], object]) -> None:
    """The call must fail with this error name."""
    try:
        action()
    except ClientError as error:
        if error.response["Error"]["Code"] != code:
            print(f"FAILED expected {code}, got {error.response['Error']['Code']}")
            sys.exit(1)
        PASSED.append(f"refused {code}")
        print(f"passed refused {code}")
        return
    print(f"FAILED expected {code}, the call succeeded")
    sys.exit(1)


def clients() -> dict[str, object]:
    url = os.environ["AWS_NETWORK_URL"]
    keys = {
        "aws_access_key_id": os.environ["AWS_ACCESS_KEY_ID"],
        "aws_secret_access_key": os.environ["AWS_SECRET_ACCESS_KEY"],
        "region_name": os.environ.get("AWS_REGION", "us-east-1"),
        "endpoint_url": url,
    }
    return {
        "apigateway": boto3.client("apigateway", **keys),
        "elbv2": boto3.client("elbv2", **keys),
        "route53": boto3.client("route53", **keys),
        "acm": boto3.client("acm", **keys),
    }


def main() -> None:
    c = clients()
    name = f"live{uuid.uuid4().hex[:8]}"

    def api() -> None:
        gateway = c["apigateway"]
        made = gateway.create_rest_api(name=name)
        root = gateway.get_resources(restApiId=made["id"])["items"][0]["id"]
        resource = gateway.create_resource(restApiId=made["id"], parentId=root, pathPart="pets")
        gateway.put_method(
            restApiId=made["id"],
            resourceId=resource["id"],
            httpMethod="GET",
            authorizationType="NONE",
        )
        gateway.put_integration(
            restApiId=made["id"],
            resourceId=resource["id"],
            httpMethod="GET",
            type="MOCK",
            requestTemplates={"application/json": '{"statusCode": 200}'},
        )
        deployed = gateway.create_deployment(restApiId=made["id"], stageName="dev")
        assert deployed["id"]
        gateway.delete_rest_api(restApiId=made["id"])

    def balancer() -> None:
        elb = c["elbv2"]
        lb = elb.create_load_balancer(Name=name)["LoadBalancers"][0]
        group = elb.create_target_group(Name=name + "t", Port=8080)["TargetGroups"][0]
        elb.create_listener(
            LoadBalancerArn=lb["LoadBalancerArn"],
            Port=8080,
            DefaultActions=[
                {
                    "Type": "fixed-response",
                    "FixedResponseConfig": {
                        "StatusCode": "200",
                        "ContentType": "text/plain",
                        "MessageBody": "ok",
                    },
                }
            ],
        )
        elb.delete_target_group(TargetGroupArn=group["TargetGroupArn"])
        elb.delete_load_balancer(LoadBalancerArn=lb["LoadBalancerArn"])

    def private_target() -> None:
        group = c["elbv2"].create_target_group(Name=name + "p", Port=80)["TargetGroups"][0]
        c["elbv2"].register_targets(
            TargetGroupArn=group["TargetGroupArn"], Targets=[{"Id": "10.0.0.5"}]
        )

    def zone() -> None:
        dns = c["route53"]
        made = dns.create_hosted_zone(Name=f"{name}.test", CallerReference=name)
        zone_id = made["HostedZone"]["Id"].rsplit("/", 1)[-1]
        record = {
            "Name": f"www.{name}.test",
            "Type": "A",
            "TTL": 300,
            "ResourceRecords": [{"Value": "192.0.2.10"}],
        }
        dns.change_resource_record_sets(
            HostedZoneId=zone_id,
            ChangeBatch={"Changes": [{"Action": "CREATE", "ResourceRecordSet": record}]},
        )
        listed = dns.list_resource_record_sets(HostedZoneId=zone_id)
        assert any(r["Type"] == "A" for r in listed["ResourceRecordSets"])
        dns.change_resource_record_sets(
            HostedZoneId=zone_id,
            ChangeBatch={"Changes": [{"Action": "DELETE", "ResourceRecordSet": record}]},
        )
        dns.delete_hosted_zone(Id=zone_id)

    def certificate() -> None:
        acm = c["acm"]
        arn = acm.request_certificate(DomainName=f"{name}.test")["CertificateArn"]
        assert acm.describe_certificate(CertificateArn=arn)["Certificate"]["Status"] == "ISSUED"
        acm.delete_certificate(CertificateArn=arn)

    check("api gateway: api, resource, mock, deployment", api)
    check("load balancer: balancer, target group, fixed listener", balancer)
    refused("InvalidTarget", private_target)
    check("route 53: zone, records, delete", zone)
    check("acm: request, describe, delete", certificate)
    print(f"all {len(PASSED)} checks passed")


if __name__ == "__main__":
    main()
