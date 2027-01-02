# Background jobs, queues and schedules

The app can run work outside a request, such as sending an email or removing old files.
It is off until `QUEUE_PROVIDER` is set.

## Write a job

```python
from app.jobs import Services, enqueue, job


@job("send-welcome")
async def send_welcome(services: Services, data: dict[str, object]) -> None:
    ...


# In a request, with the change that asks for the job:
enqueue(session, "send-welcome", {"user_id": str(user.id)})
await session.commit()
```

Import the module of the job in `app/worker.py`, so the worker knows its name.
`app/cleanup.py` is an example.

`enqueue` writes a row in the same transaction as your change.
If the change is rolled back, there is no job.
If it is saved, the worker sends the job to the queue, even after a crash.

**A job can run more than once, so it must be safe to run again.**
This happens when a worker dies, when a job takes longer than its hiding time, or when the queue delivers twice.
For example, record "welcome sent" with the user and check it first.

Keep the data small, such as ids.
A job and its data are 10 KB at most, and `enqueue` refuses more.

## Run the worker

```
uv run python -m app.worker
```

It takes one job at a time.
Start more workers to run more at once.

A failed job comes back after 10 seconds, then 20, 40 and so on, up to 15 minutes.
The queue decides when to give up: **set a dead letter rule on the queue**, or a broken job is retried until the queue drops it.
A job is stopped after `JOBS_TIMEOUT_SECONDS` (240) and counts as failed.
On a stop signal the worker finishes the running job and takes no new one.

## Choose a queue

`QUEUE_PROVIDER` names a file in `api/app/platforms/queue/`.
Each file's own settings are at its top.

| Name | Service | What differs |
|---|---|---|
| `sqs` | Amazon SQS, or our own server | use a standard queue, not FIFO |
| `pubsub` | Google Cloud Pub/Sub | one hide is at most 10 minutes, so keep the job timeout under 9 minutes |
| `service_bus` | Azure Service Bus | the queue's lock duration hides a job, so set it above the job timeout (5 minutes at most); a retry waits for the lock to end |
| `cloudflare` | Cloudflare Queues | needs an HTTP pull consumer on the queue |
| `oracle` | Oracle Cloud Queue | |

Only Amazon SQS through our own server has been run for real.
The others are checked against their documented requests with a fake network.

Google Cloud Tasks and Upstash QStash are left out.
They call your app instead of waiting to be asked, so a worker cannot read them.

### Jobs on a timetable

`SCHEDULE_PROVIDER` is `eventbridge` (Amazon EventBridge Scheduler, or our server) or `cloud_scheduler` (Google, with `pubsub`).
The worker then makes its own schedules when it starts.
Today there are two.
The file cleanup of [storage.md](storage.md) runs every hour.
With `MONEY_ENABLED=true`, the repeating entries of money run every day at 00:07 UTC (`money-repeat`).
That job makes the entries of every rule for the last 31 days, today included, that no earlier run or month opening made, so a missed run is caught up.
Each made day is kept, so a day is never made twice, even when an entry is deleted or moved.
Without `SCHEDULE_PROVIDER`, run the cleanup command yourself; the repeating entries are then made when a month is opened.

## Our own server

`python -m app.cloud` speaks the Amazon SQS API and the EventBridge Scheduler API, with the data in the app's Postgres.
It also keeps secrets, with the calls of four clouds: see [the secrets service](cloud/secrets.md).
It also sends email and answers AI text, with the mail and AI calls of four clouds, through the app's own mail sender and AI provider: see [the mail and AI calls](cloud/mailai.md).
It also has the topics and queues of Amazon SNS, Google Pub/Sub and Cloud Tasks, Azure Queue Storage, Azure Service Bus and Oracle Queue and Notifications: see [the topics and queues](cloud/queues.md).
An app written for Amazon switches to it by changing the address and the keys.
It listens on 127.0.0.1 only, so put a proxy with TLS in front of it before anything else calls it.

```
# in api/.env
CLOUD_SECRET=a long random text

uv run alembic upgrade head
uv run python -m app.cloud key add --queues '' --groups ''   # prints the keys once
uv run python -m app.cloud create jobs --dead-letters jobs-dead
uv run python -m app.cloud
```

Then, for the worker:

```
QUEUE_PROVIDER=sqs
SQS_QUEUE_URL=http://127.0.0.1:8200/000000000000/jobs
SQS_REGION=us-east-1
SQS_ACCESS_KEY_ID=...
SQS_SECRET_ACCESS_KEY=...
SCHEDULE_PROVIDER=eventbridge
SCHEDULER_ENDPOINT=http://127.0.0.1:8200
SCHEDULER_REGION=us-east-1
SCHEDULER_ACCESS_KEY_ID=...
SCHEDULER_SECRET_ACCESS_KEY=...
SCHEDULER_QUEUE_ARN=arn:aws:sqs:us-east-1:000000000000:jobs
SCHEDULER_ROLE_ARN=arn:aws:iam::000000000000:role/scheduler
```

`CLOUD_SECRET` encrypts the stored key secrets.
If you change it, make new keys.

A key can be limited: `--queues app-` allows only queues whose names start with `app-`, and `--groups` does the same for schedule groups.
`--queues ''` allows every queue.
Leave the option out to allow none.
Every option of `key add` is in [cloud/keys.md](cloud/keys.md).

### Owner commands

```
uv run python -m app.cloud queues                 # each queue and how many messages it holds
uv run python -m app.cloud peek jobs-dead         # the oldest dead letters, without taking them
uv run python -m app.cloud redrive jobs-dead      # send them back where they came from
uv run python -m app.cloud key list
uv run python -m app.cloud key remove KEY_ID
```

The server must be running for a redrive to move the messages.
For other services, use their own consoles.

### SQS operations

All are implemented: CancelMessageMoveTask, ChangeMessageVisibility, ChangeMessageVisibilityBatch, CreateQueue, DeleteMessage, DeleteMessageBatch, DeleteQueue, GetQueueAttributes, GetQueueUrl, ListDeadLetterSourceQueues, ListMessageMoveTasks, ListQueueTags, ListQueues, PurgeQueue, ReceiveMessage, SendMessage, SendMessageBatch, SetQueueAttributes, StartMessageMoveTask, TagQueue, UntagQueue.

AddPermission and RemovePermission answer `AWS.SimpleQueueService.UnsupportedOperation`, because there is no IAM.

Both the JSON protocol and the older query protocol work.

### Scheduler operations

All are implemented: CreateSchedule, GetSchedule, UpdateSchedule, DeleteSchedule, ListSchedules, CreateScheduleGroup, GetScheduleGroup, DeleteScheduleGroup, ListScheduleGroups, TagResource, UntagResource, ListTagsForResource.

A schedule can target one of our queues, through the queue's ARN or the universal `aws-sdk:sqs:sendMessage` target.
Any other target is refused when the schedule is made.

### What differs from Amazon

- Signature Version 4 in the `Authorization` header only; signed addresses are not accepted.
- No IAM: a role ARN must be well formed but grants nothing, and keys are limited by name prefix.
- No KMS: `KmsKeyArn` and the key and policy attributes are refused.
- No SNS, and of the other AWS services only [Secrets Manager](cloud/secrets-aws.md).
- No request throttling and no account quotas.
- Attribute changes and deletions take effect at once, and message counts are exact.
- `FifoThroughputLimit` is accepted and changes nothing.
- A failed delivery of a schedule is retried after 10 seconds, doubling up to one hour; Amazon does not publish its steps.
- A schedule missed while the server was off fires once, for the latest missed time, if it is still within its flexible window and maximum event age. Otherwise it goes to the dead letter queue.
- A skipped hour of daylight saving does not fire a cron time, and a repeated hour fires at its second occurrence.
- A one-time schedule more than 60 seconds in the past never fires. One that falls in a skipped hour fires just after the clock jumps.
- Prefix limits on a key are checked when a schedule is made, not each time it fires.

## Check it

`api/tests/live/cloud_check.py` runs the same requests through boto3 against our server or Amazon:

```
CLOUD_CHECK_ENDPOINT=http://127.0.0.1:8200 AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \
  uv run --with boto3 python tests/live/cloud_check.py
```

Its first lines name the settings for the restart and kill checks.
With 10,000 messages in a queue on a 12-core laptop, three runs sent 400 to 800 messages a second and received and deleted 260 to 400 a second.
Those rates are for boto3 and the server together on one machine.
It has not been run against Amazon.
Passed with the official client (boto3 1.45.11) on 2027-01-02: all 31 queue checks and all 19 schedule checks, against our server on localhost.
