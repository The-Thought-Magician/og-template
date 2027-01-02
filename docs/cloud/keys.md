# Keys: every option of `key add`

A key is made with `python -m app.cloud key add`, and the command prints its secret once.
The options below are the ones in `api/app/cloud/commands.py` and `api/app/cloud/keys.py`.
Every other page that names an option links here.

`--cloud` picks the kind of key: `amazon` (the default), `google`, `azure`, `azure-mail`, `azure-ai` or `oracle`.
An option that the kind does not take is refused by `key add`, with the flag named.
A key with no prefix option for a service may use none of that service.

| Option | Takes | Limits the key to | Kinds that take it |
| --- | --- | --- | --- |
| `--queues PREFIX` | a name prefix | queue names (SQS, Pub/Sub, Service Bus, OCI queues), topics and subscriptions; `''` is every name | amazon, google, azure, oracle |
| `--groups PREFIX` | a name prefix | schedule group names (EventBridge Scheduler), and Oracle consumer groups | amazon, oracle |
| `--secrets PREFIX` | a name prefix | secret names | amazon, google, azure, oracle |
| `--monitor PREFIX` | a name prefix | log group, namespace, metric and alarm names | amazon, google, azure, oracle |
| `--mail PREFIX` | a From address prefix | the From addresses the key may send from | amazon, azure-mail, oracle |
| `--ai PREFIX` | a model name prefix | the model names the key may use | amazon, google, azure-ai, oracle |
| `--ai-user EMAIL` | an app user's email | the app user whose daily AI limit pays for the key's requests | amazon, google, azure-ai, oracle |
| `--id ID` | a key id | the key id that is used, instead of a made one | amazon |
| `--secret SECRET` | a secret | the secret that is used, instead of a made one | amazon |
| `--dynamodb PREFIX` | a name prefix | DynamoDB table names | amazon |
| `--firestore PREFIX` | a name prefix | Firestore database names | google |
| `--bigtable PREFIX` | a name prefix | Bigtable instance, table and view names | google |
| `--tables PREFIX` | a name prefix | Table Storage table names of an Azure `--account` | azure (with `--account` only) |
| `--cosmos PREFIX` | a name prefix | Cosmos DB database names of an Azure `--account` | azure (with `--account` only) |
| `--nosql PREFIX` | a name prefix | Oracle NoSQL table names | oracle |
| `--sql PREFIX` | a name prefix | SQL and cache service names (RDS, ElastiCache, Cloud SQL, Memorystore, Azure SQL and Redis, Autonomous Database, OCI Cache) | amazon, google, azure, oracle |
| `--identity PREFIX` | a name prefix | identity names: Cognito pools, Identity Platform projects, OCI users, groups and policies | amazon, google, oracle |
| `--functions PREFIX` | a name prefix | function names (Lambda, Cloud Functions, Azure Functions, OCI Functions) and build names | amazon, google, azure, oracle |
| `--cloudrun PREFIX` | a name prefix | Cloud Run service names | google |
| `--containers PREFIX` | a name prefix | container names (ECS, EC2, Azure Container Apps and Instances, OCI containers) | amazon, azure, oracle |
| `--vms PREFIX` | a name prefix | machine names (Azure VMs, Compute Engine, OCI Compute) | google, azure, oracle |
| `--registry PREFIX` | a repository prefix | image repository names (ECR, Artifact Registry, Azure Container Registry, OCIR) | amazon, google, azure, oracle |
| `--network PREFIX` | a name prefix | API gateway, load balancer, DNS zone and certificate names | amazon, google, azure, oracle |
| `--account NAME` | an Azure storage account name | makes the Azure storage key, or Table Storage or Cosmos DB keys, of that account | azure |

## Notes

- Google's APIs share some addresses, such as Secret Manager's and Firestore's backups or the operations of a region.
  Point a Google client at the server with a Host name made from its API name: `firestore.localhost:8200`, `secretmanager.localhost:8200`, `redis.localhost:8200` (Memorystore), `run.localhost` (Cloud Run), `cloudfunctions.localhost`, `cloudbuild.localhost`, `cloudtasks.localhost`, `pubsub.localhost`, `monitoring.localhost`, `logging.localhost`, `sqladmin.localhost`, `identitytoolkit.localhost`, `aiplatform.localhost`, `compute.localhost`, `dns.localhost`, `apigateway.localhost`, `certificatemanager.localhost`, `bigtable.localhost` and `bigtableadmin.localhost`.
  Such a Host sends its calls to that API only; a call that no part of this server answers is refused in Google's own error shape.
  Without such a name, a shared address goes to the fixed part: Secret Manager answers the locations and the operations of our region, Firestore answers the backups of every other location, and Memorystore answers its shared addresses only for the `redis` name.
- A prefix of `''` (empty) means every name, and an option left out means none.
- `--queues` on an Azure `--account` key is the queue prefix of its storage queues.
- `--ai-user` makes an AI key pay from that app user's daily limit.
  Google, Oracle and Azure AI refuse every call of a key that has none, with a plain sentence.
  Amazon keeps its own daily count (`CLOUD_AI_A_DAY`, see [mailai-amazon.md](mailai-amazon.md)) for a key with no `--ai-user`.
- An Amazon key made with `--secret` does not print the secret, because the owner gave it.
- The other `key` commands are `key list` (shows each key's prefixes) and `key remove ID`.

See [jobs.md](../jobs.md) for the queue and schedule server these keys call.
