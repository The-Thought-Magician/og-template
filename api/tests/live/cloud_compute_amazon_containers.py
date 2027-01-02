# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official AWS SDK for Python (boto3) ECS and EC2 clients against a running server.

It prints each check that passed. It is not part of the test run, and it runs once, by hand, at the
end. The server must have CLOUD_RUN_CONTAINERS=true, a Docker socket, the image below already
pulled on this machine, and COMPUTE_VM_IMAGES mapping the AMI below to that image.
Set these first, with the values `key add --cloud amazon --containers app-` printed:

    AWS_CONTAINERS_URL       the server address, for example http://127.0.0.1:8200
    AWS_ACCESS_KEY_ID        the key the server printed
    AWS_SECRET_ACCESS_KEY    its secret
    AWS_REGION               optional, the region the server signs for (us-east-1 by default)

Run it with:

    uv run --with boto3 python tests/live/cloud_compute_amazon_containers.py
"""

import os
import time

import boto3

IMAGE = "alpine:3.20"
AMI = "ami-0123456789abcdef0"
PREFIX = "app-live"


def check(name: str, ok: bool) -> None:
    if not ok:
        raise SystemExit(f"FAILED: {name}")
    print(f"ok: {name}")


def job_check(ecs: object) -> None:
    """A task that exits with code 3 is a job: its exit code and its log tail are kept, and it is
    STOPPED on its own."""
    ecs.register_task_definition(
        family=PREFIX + "-job",
        containerDefinitions=[
            {
                "name": "job",
                "image": IMAGE,
                "memory": 64,
                "command": ["sh", "-c", "echo job-ok; exit 3"],
            }
        ],
        cpu="256",
        memory="64",
    )
    ran = ecs.run_task(cluster=PREFIX, taskDefinition=PREFIX + "-job", count=1)
    arn = ran["tasks"][0]["taskArn"]
    task = None
    # Bounded: 60 looks, one second apart. The watcher marks the task once its container has ended.
    for _ in range(60):
        task = ecs.describe_tasks(cluster=PREFIX, tasks=[arn])["tasks"][0]
        if task["lastStatus"] == "STOPPED":
            break
        time.sleep(1)
    assert task is not None, "the job was never described"
    check("ECS job is stopped", task["lastStatus"] == "STOPPED")
    check("ECS job keeps its exit code", task["containers"][0].get("exitCode") == 3)
    check("ECS job keeps its stop reason", task.get("stopCode") == "EssentialContainerExited")


def main() -> None:
    url = os.environ["AWS_CONTAINERS_URL"]
    region = os.environ.get("AWS_REGION", "us-east-1")
    ecs = boto3.client("ecs", endpoint_url=url, region_name=region)
    ec2 = boto3.client("ec2", endpoint_url=url, region_name=region)

    made = ecs.create_cluster(clusterName=PREFIX)["cluster"]
    check("ECS cluster is made", made["status"] == "ACTIVE")
    ecs.register_task_definition(
        family=PREFIX,
        containerDefinitions=[
            {"name": "web", "image": IMAGE, "memory": 64, "command": ["sleep", "60"]}
        ],
        cpu="256",
        memory="64",
    )
    ran = ecs.run_task(cluster=PREFIX, taskDefinition=PREFIX, count=1)
    check("ECS task runs", len(ran["tasks"]) == 1 and ran["tasks"][0]["lastStatus"] == "RUNNING")
    task_arn = ran["tasks"][0]["taskArn"]
    described = ecs.describe_tasks(cluster=PREFIX, tasks=[task_arn])["tasks"]
    check("ECS task is described as running", described[0]["lastStatus"] == "RUNNING")
    stopped = ecs.stop_task(cluster=PREFIX, task=task_arn, reason="live check")["task"]
    check("ECS task stops", stopped["lastStatus"] == "STOPPED")
    job_check(ecs)
    gone = ecs.delete_cluster(cluster=PREFIX)["cluster"]
    check("ECS cluster is deleted", gone["status"] == "INACTIVE")

    ran_vm = ec2.run_instances(ImageId=AMI, InstanceType="t3.nano", MinCount=1, MaxCount=1)
    instance = ran_vm["Instances"][0]["InstanceId"]
    check("EC2 machine runs", instance.startswith("i-"))
    state = ec2.describe_instances(InstanceIds=[instance])["Reservations"][0]["Instances"][0][
        "State"
    ]["Name"]
    check("EC2 machine is described as running", state == "running")
    ec2.stop_instances(InstanceIds=[instance])
    ec2.start_instances(InstanceIds=[instance])
    ending = ec2.terminate_instances(InstanceIds=[instance])["TerminatingInstances"][0]
    check(
        "EC2 machine is stopped, started and terminated",
        ending["CurrentState"]["Name"] == "terminated",
    )


if __name__ == "__main__":
    main()
