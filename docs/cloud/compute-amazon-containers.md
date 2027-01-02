# Amazon containers and virtual machines on this machine

This page covers two parts of the Amazon compute calls.
ECS serves containers: clusters, task definitions, tasks and services.
EC2 serves virtual machines: machines that run as containers with the memory and CPU of their size.
The code is in `api/app/cloud/compute/amazon_containers*.py`.
Both use the shared container driver in `api/app/cloud/containers/`, see [containers.md](containers.md).

## Off by default

Nothing runs until `CLOUD_RUN_CONTAINERS=true` is set.
Until then, every call that needs a container is refused with "Containers are off on this machine: set CLOUD_RUN_CONTAINERS=true to use them."
Calls that only read or write our own records, such as describing a cluster or registering a task definition, still work.

## A virtual machine is less separate than a real one

A machine here is a container.
It shares the kernel of this machine, so a kernel bug can reach other containers and the host.
A real virtual machine has its own kernel.
The EC2 answers say "machine" and "instance" because the cloud's clients expect those words, but this is not a virtual machine.

## What ECS serves

ECS's JSON calls are posted to `/` with `X-Amz-Target: AmazonEC2ContainerServiceV20141113.<Operation>`.

- Clusters: `CreateCluster`, `DescribeClusters`, `ListClusters`, `DeleteCluster`.
- Task definitions: `RegisterTaskDefinition`, `DescribeTaskDefinition`, `DeregisterTaskDefinition`, `ListTaskDefinitions`, `ListTaskDefinitionFamilies`, `DeleteTaskDefinitions`.
- Tasks: `RunTask`, `StopTask`, `DescribeTasks`, `ListTasks`.
- Services: `CreateService`, `DescribeServices`, `UpdateService`, `DeleteService`, `ListServices`.
- Tags: `TagResource`, `UntagResource`, `ListTagsForResource`, for clusters, services, tasks and task definitions.

Every other operation in ECS's model is refused by name.
The refusal says "<Operation> is not served on this machine: <reason>", with the reason in a plain sentence.
An operation ECS does not have is an `UnknownOperationException`.

Limits of the ECS part:

- One container per task. Each container has its own network here, so a task with two containers is refused.
- Bridge networking only. `host`, `awsvpc` and `none` are refused.
- The EC2 launch type only. Fargate and external are refused.
- Port mappings are TCP, on `127.0.0.1`, from the port range in the settings. A host port of 0 or none is picked from the range.
- No volumes, secrets, roles, health checks, log drivers other than `json-file` with no options, placement, capacity providers, or Execute Command.
- `entryPoint` is refused. Put the whole command in `command`.
- A missing CPU is 1 vCPU. A missing memory is refused, unless the task or the container has one.
- `RunTask` takes `count` up to 10. A start that fails is listed in `failures` with its plain sentence, and the other starts go on.
- `clientToken` gives the same tasks again when it is sent again with the same cluster.
- Stopping a task stops and removes its container, so its disk is freed. The task stays listed as `STOPPED`.
- Reading a running task asks Docker. A container that stopped on its own, or is gone, shows as `STOPPED` with a reason.
- A service has no scheduler loop. It is brought to its count when it is created, changed or read. A change of task definition or a forced deployment stops the old tasks before the new ones start.
- A service's deployment settings and its load balancers, registries and networks are refused.

Names and keys: a cluster, a task definition family and a service are named, and a key may use only the names that start with its prefix.
A key without the containers option may use no names.

## What EC2 serves

EC2's query form is posted to `/` with a signature for the `ec2` service, and it is answered in EC2's XML.

- `RunInstances`, `DescribeInstances`, `StopInstances`, `StartInstances`, `RebootInstances`, `TerminateInstances`.
- `CreateTags`, `DeleteTags`, `DescribeTags`.

Every other EC2 action is refused by name with "<Action> is not served on this machine: <reason>".
An action EC2 does not have is `InvalidAction`.

Limits of the EC2 part:

- One machine per call. `MinCount` and `MaxCount` must both be 1.
- Sizes: `t3.nano` (512 MB, 1 vCPU), `t3.micro` (1 GB, 1 vCPU, the default), `t3.small` (2 GB, 1 vCPU) and `t3.medium` (4 GB, 2 vCPUs).
  A size above the container limit is refused by the driver with its plain sentence.
- Images come from `COMPUTE_VM_IMAGES`, a JSON object that maps an AMI id to a container image that is already pulled on this machine.
  An AMI that is not mapped is refused with `InvalidAMIID.NotFound`.
- Refused on a run: key pairs, security groups, subnets, placement, user data, block devices, launch templates, Spot, hibernation, and dry runs.
- `StopInstances` with `Force` or `SkipOsShutdown` stops the container without waiting. Without them it waits 10 seconds.
- `StopInstances` keeps the container, so `StartInstances` can start it again. `TerminateInstances` removes it.
- A stopped machine shows `stopped`. A machine whose container exited on its own also shows `stopped`, with a reason.
- A terminated machine stays listed as `terminated`.
- A machine has no address, so `DescribeInstances` sends no IP addresses and no DNS names.
- Filters: only `instance-id` and `instance-state-name`. Tags: only `resource-id`, `resource-type` and `key`.
- Pages are not served, so a call that sends `MaxResults` or `NextToken` is refused.
- Tags on a machine are limited to 50, and a run may carry tags on the instance only.
- A `ClientToken` gives the same machine again when it is sent again by the same key.

Names and keys: a machine belongs to the key that ran it, and another key sees it as `InvalidInstanceID.NotFound`.
A key without the containers option may not run machines.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `CLOUD_RUN_CONTAINERS` | `false` | Off until true. Set in the container driver's settings. |
| `COMPUTE_VM_IMAGES` | `{}` | A JSON object of AMI ids to container images. Empty refuses every run. |

The settings are in `api/app/cloud/compute/settings_amazon_containers.py`.
The limits of a container, and the port range, are the driver's settings, see [containers.md](containers.md).

## Keys

A key's containers option is a name prefix, as `--containers PREFIX` when the key is made.
The prefix is the only name a key may use for clusters, task definitions and services.
A key made without it may not use containers at all.

## Tables

The rows are kept in `compute_ecs_clusters`, `compute_ecs_task_defs`, `compute_ecs_tasks`, `compute_ecs_services` and `compute_ec2_instances`, defined in `api/app/cloud/compute/tables_amazon_containers.py`.
Each row carries the key that made it.
The migration for these tables is written by the join step, not here.

## Tests

- `api/tests/cloud/test_compute_amazon_containers_ecs.py` and `..._ec2.py` run the calls through the server, with the in-memory fake driver in `api/tests/cloud/amazon_containers_support.py`.
- `api/tests/cloud/test_compute_amazon_containers_units.py` covers the checks, specs, refusals, XML and settings without a database.
- `api/tests/live/cloud_compute_amazon_containers.py` runs the official boto3 ECS and EC2 clients against a running server, by hand, once.

Status: tested with a fake, not live.
The live script `tests/live/cloud_compute_amazon_containers.py` passed on 2027-01-02 with boto3 1.45.11, for the ECS task and the EC2 machine steps.

## Not confirmed

- The ECS error names and status codes are taken from the model's error names, and the status is 400 except for `ServerException`.
  Whether the official client reads `message` or `Message` from a JSON error is not confirmed.
- `UnknownOperationException` as the answer for an operation ECS does not have is not confirmed.
- The ECS failure reason `MISSING` for a task or service that is not there is not confirmed.
- The `ClientException` with "The specified task definition does not exist." for a missing definition is not confirmed.
- The EC2 error codes used here (`InvalidInstanceID.NotFound`, `InvalidInstanceID.Malformed`, `InvalidAMIID.NotFound`, `IncorrectInstanceState`, `UnauthorizedOperation`, `UnsupportedOperation`, `InvalidAction`) come from EC2's documented error names, not from its model, which has no error shapes.
- The EC2 XML field names of an instance are taken from the model's members; the fields not listed are not sent.
- That `RebootInstances` answers with no fields is not confirmed against the official client.
- The timestamps in ECS JSON as seconds since 1970 with fractions follow the JSON protocol; the official client is not yet checked against them.
- The container's default command runs when no command is given; an image that exits at once shows a stopped machine.
- Whether Docker on this machine has the disk limit the driver sets is not confirmed, as in [containers.md](containers.md).

## Job runs and their results

- A task started by RunTask or by a service has a watch: the container's exit is waited for in the background.
- When it ends, the task is marked STOPPED with its exit code, and DescribeTasks shows that code as the container's `exitCode`.
- The last 200 lines of its log, at most 16 KB, are kept on the task row, because the container is removed.
- A task whose watch did not run, after a restart for example, is marked when it is read, with the same result.
- A stopped task keeps its exit code and its log lines too.
- No call here serves the log: the ECS API has no log call, and the log of a job is read through CloudWatch Logs, which is not in this part.
- Not confirmed: the `exitCode` and `stopCode` values that a user's stop gives.



## Other behaviour

- The task watch gives up after about a week of waits, and it removes the container even when no exit code came back.
- A task row is locked when the watch marks it ended, so the watch and a read of the task cannot both write it.
