# Lambda: asynchronous calls, destinations, dead letters and streamed answers

This page is for the Lambda part of our own compute services.
It says what the calls do on this machine and what is still not built.
Nothing on this page was run against a real cloud; it is tested with a fake.

## What works

- Event invocations and InvokeAsync are queued in Postgres and answered with 202 at once.
- A worker runs each queued call when it is due.
- A failed call is tried again after 60 seconds, then after 120 seconds, and so on, up to the retry count.
- The retry count is 0 to 2, and the default is 2.
- A call older than its maximum age is not tried again. The age is 60 to 21600 seconds, and the default is 21600.
- A success goes to the OnSuccess destination, if one is set.
- A final failure goes to the OnFailure destination, if one is set.
- Without an OnFailure destination, a final failure goes to the function's dead letter queue, if one is set.
- The destinations are our SQS standard queues, or our functions.
- A destination function is called with a record of the call: its request, its answer and why it was sent.
- Streamed answers (InvokeWithResponseStream) send the payload in chunks of 64 KB, then one completion event.
- A streamed answer that fails ends with the error in the completion event.
- Event config calls work: put, get, update, delete and list, for each qualifier (`$LATEST`, a version or an alias).

## What is refused, and why

- A destination to an SNS topic or an EventBridge bus: this machine does not send to them.
- A destination that is a FIFO queue: Lambda takes standard queues only.
- A destination queue or function that does not exist, or that is in another region or account.
- A function that is its own destination.
- An Event call without the container service, because the call needs it to run.
- An Event call over 1 MB, and a streamed call over 6 MB.
- A streamed call with the Event invocation type: a streamed answer is never run in the background.
- A streamed call with a log request or a client context: those are refused in the same way as ordinary calls.
- A full queue: when the queue holds the number of calls set by FUNCTIONS_ASYNC_MAX_QUEUED, a new call is refused with TooManyRequestsException.

## Settings

All of them are safe by default.

- `FUNCTIONS_ASYNC_MAX_QUEUED`: calls waiting at once, default 10000.
- `FUNCTIONS_ASYNC_RETRY_SECONDS`: wait before the first retry, default 60.
- `FUNCTIONS_ASYNC_POLL_SECONDS`: how often the worker looks for a due call, default 1.0.
- `FUNCTIONS_ASYNC_LEASE_SECONDS`: how long a claimed call is held while it runs, default 300.
  After a crash, the call runs again once this time has passed.
- `FUNCTIONS_ENABLED` and `CLOUD_RUN_CONTAINERS` must both be true for any call to run.

## How a call is settled

1. The call is added to the queue in the caller's transaction.
2. The worker claims it: it sets a lease, and commits.
3. The function runs with no transaction open.
4. The result is settled in a new transaction: deleted, retried, or sent to a destination or a dead letter queue.

A call refused as busy (rate exceeded) waits 5 seconds and is not counted as a try.

## Not built, or not confirmed

- SNS and EventBridge destinations.
- Lambda's six-hour limit for a throttled call.
  A busy call here waits 5 seconds and is tried again, with no limit on the total wait.
- The Content-Type of a streamed answer: we send `application/vnd.amazon.eventstream`. The cloud's value is not in the model.
- The destination record and the dead letter attribute names. They follow the Lambda documentation and are not in the model.
- The retry waits. They follow the Lambda documentation ("1 minute, then 2 minutes") and are settings here.
- A cycle of destinations (A calls B, B calls A). Only a function that is its own destination is refused.
- A queue or dead letter queue that is deleted after the function is set up: the letter is lost, with a log line.
  The function's dead letter queue is checked only by its name when the letter is sent, not when the function is created.
- A streamed answer is not streamed from the function while it runs. The whole answer is read first, then sent in chunks.

## Where the code is

- `api/app/cloud/compute/amazon_async_config.py`: the event config calls.
- `api/app/cloud/compute/amazon_async_queue.py`: the queue, the rules and the defaults.
- `api/app/cloud/compute/amazon_async_worker.py`: the worker, the settling and the destinations.
- `api/app/cloud/compute/amazon_stream.py`: the streamed answer and the event stream framing.
- `api/tests/cloud/test_compute_amazon_async.py` and `test_compute_amazon_stream.py`: the tests, through the HTTP door and the database.
