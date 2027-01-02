# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Live check of the Lambda and CodeBuild calls with the official client (boto3), against this
server. Run by hand, once.

Set OUR_CLOUD_URL, OUR_KEY_ID and OUR_KEY_SECRET, with FUNCTIONS_ENABLED=true and
BUILDS_ENABLED=true, and
CLOUD_RUN_CONTAINERS=true for the invoke and the build. It makes one function and one project, and
removes both.
The values are read from the environment only; nothing is printed but the result of each step.
"""

import io
import os
import zipfile

import boto3

FUNCTION = "live-check-fn"
PROJECT = "live-check-build"
LAYER = "live-check-layer"
QUEUE = "live-check-queue"
ROLE = "arn:aws:iam::000000000000:role/live-check"


def code_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("app.py", "def handler(event, context):\n    return {'echo': event}\n")
    return buf.getvalue()


def layer_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("python/live_lib.py", "VALUE = 1\n")
    return buf.getvalue()


def main() -> None:
    url = os.environ["OUR_CLOUD_URL"]
    key = {
        "aws_access_key_id": os.environ["OUR_KEY_ID"],
        "aws_secret_access_key": os.environ["OUR_KEY_SECRET"],
    }
    region = "us-east-1"
    functions = boto3.client("lambda", endpoint_url=url, region_name=region, **key)
    builds = boto3.client("codebuild", endpoint_url=url, region_name=region, **key)
    queues = boto3.client("sqs", endpoint_url=url, region_name=region, **key)

    made = functions.create_function(
        FunctionName=FUNCTION,
        Runtime="python3.13",
        Role=ROLE,
        Handler="app.handler",
        Code={"ZipFile": code_zip()},
        Timeout=5,
        MemorySize=128,
    )
    print("create_function", made["FunctionName"], made["Runtime"])
    print("get_function", functions.get_function(FunctionName=FUNCTION)["Configuration"]["Handler"])
    print("list_functions", [f["FunctionName"] for f in functions.list_functions()["Functions"]])
    print("get_account_settings", sorted(functions.get_account_settings()["AccountLimit"]))

    called = functions.invoke(FunctionName=FUNCTION, Payload=b'{"a": 1}')
    print("invoke", called["StatusCode"], called.get("FunctionError"), called["Payload"].read())

    version = functions.publish_version(FunctionName=FUNCTION)
    print("publish_version", version["Version"])
    functions.create_alias(FunctionName=FUNCTION, Name="live", FunctionVersion=version["Version"])
    print(
        "list_aliases",
        [a["Name"] for a in functions.list_aliases(FunctionName=FUNCTION)["Aliases"]],
    )

    layer = functions.publish_layer_version(
        LayerName=LAYER, Content={"ZipFile": layer_zip()}, CompatibleRuntimes=["python3.13"]
    )
    print("publish_layer_version", layer["Version"])
    print(
        "list_layer_versions",
        [v["Version"] for v in functions.list_layer_versions(LayerName=LAYER)["LayerVersions"]],
    )
    functions.update_function_configuration(
        FunctionName=FUNCTION, Layers=[layer["LayerVersionArn"]]
    )
    print(
        "layers",
        [
            item["Arn"]
            for item in functions.get_function_configuration(FunctionName=FUNCTION)["Layers"]
        ],
    )

    address = functions.create_function_url_config(FunctionName=FUNCTION, AuthType="NONE")
    print("create_function_url_config", address["FunctionUrl"] != "")
    print(
        "list_function_url_configs",
        len(functions.list_function_url_configs(FunctionName=FUNCTION)["FunctionUrlConfigs"]),
    )

    queue_url = queues.create_queue(QueueName=QUEUE)["QueueUrl"]
    queue_arn = queues.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])[
        "Attributes"
    ]["QueueArn"]
    mapping = functions.create_event_source_mapping(
        EventSourceArn=queue_arn, FunctionName=FUNCTION, BatchSize=1
    )
    print("create_event_source_mapping", mapping["State"])
    print(
        "list_event_source_mappings",
        len(functions.list_event_source_mappings(FunctionName=FUNCTION)["EventSourceMappings"]),
    )
    functions.delete_event_source_mapping(UUID=mapping["UUID"])
    queues.delete_queue(QueueUrl=queue_url)
    functions.delete_function_url_config(FunctionName=FUNCTION)
    functions.update_function_configuration(FunctionName=FUNCTION, Layers=[])
    functions.delete_layer_version(LayerName=LAYER, VersionNumber=layer["Version"])

    project = builds.create_project(
        name=PROJECT,
        source={
            "type": "NO_SOURCE",
            "buildspec": '{"version": "0.2", "phases": {"build": {"commands": ["echo ok"]}}}',
        },
        artifacts={"type": "NO_ARTIFACTS"},
        environment={
            "type": "LINUX_CONTAINER",
            "image": "alpine:3.20",
            "computeType": "BUILD_GENERAL1_SMALL",
        },
        serviceRole=ROLE,
    )
    print("create_project", project["project"]["name"])
    print("list_projects", builds.list_projects()["projects"])

    functions.delete_alias(FunctionName=FUNCTION, Name="live")
    functions.delete_function(FunctionName=FUNCTION)
    builds.delete_project(name=PROJECT)
    print("cleaned up")


if __name__ == "__main__":
    main()
