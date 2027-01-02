# Cloud services and our own versions

This page lists the cloud services we copy, the name each cloud gives them, the official address to read, and the part of our code that answers the same calls.
Our versions live in `app/cloud/`, one package per service group.
Nothing here talks to a real cloud.
Each service's page says whether it was tested with the official client or with a fake.

## Rules used here

- The cloud's own name and address come first; our version is only a short label.
- Calls were checked against the cloud's machine-readable definitions or its official client source where we could fetch them; the rows marked "not confirmed" are not.
- Google's discovery documents (for example `https://storage.googleapis.com/$discovery/rest?version=v1`) and the Oracle SDK's `base_path` values were the main sources.
- Azure calls were checked against the Azure SDK for Python packages on PyPI (`azure-mgmt-*`, `azure-communication-email`, `azure-monitor-ingestion`).
- Oracle anchors on `docs.oracle.com/en-us/iaas/api/#/` are single-page-app links; the API version is the one the OCI SDK uses.

## Core services

Each row gives the cloud's address and call, and the package and page of our version.
"checked" means the row was verified as written; "corrected" means the address or call was changed when it was checked.

| Feature | Cloud | Cloud's name | Official address | Call | Our version |
|---|---|---|---|---|---|
| storage | AWS | Amazon S3 | https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html | PutObject | RustFS 1.1.0 in Docker; the same code talks to Amazon S3 ([storage.md](../storage.md)) |
| storage | Google Cloud | Cloud Storage | https://cloud.google.com/storage/docs/json_api/v1/objects/insert | objects.insert (POST b/{bucket}/o, upload) | its own calls are not built; RustFS 1.1.0 in Docker answers the S3 calls ([storage.md](../storage.md)) |
| storage | Azure | Blob Storage | https://learn.microsoft.com/en-us/rest/api/storageservices/put-blob | Put Blob | its own calls are not built; RustFS 1.1.0 in Docker answers the S3 calls ([storage.md](../storage.md)) |
| storage | Oracle Cloud | Object Storage | https://docs.oracle.com/en-us/iaas/api/#/en/objectstorage/20160918/Object/PutObject | PutObject (PUT /n/{namespace}/b/{bucket}/o/{object}) | its own calls are not built; RustFS 1.1.0 in Docker answers the S3 calls ([storage.md](../storage.md)) |
| queue | AWS | Amazon SQS | https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_SendMessage.html | SendMessage | `app/cloud/queues.py` ([queues-amazon.md](queues-amazon.md)) |
| queue | Google Cloud | Cloud Tasks | https://cloud.google.com/tasks/docs/reference/rest/v2/projects.locations.queues.tasks/create | projects.locations.queues.tasks.create | `app/cloud/topics/google_tasks.py` ([queues-google.md](queues-google.md)) |
| queue | Azure | Queue Storage | https://learn.microsoft.com/en-us/rest/api/storageservices/put-message | Put Message | `app/cloud/topics/azure_queues.py` ([queues-azure.md](queues-azure.md)) |
| queue | Oracle Cloud | Queue | https://docs.oracle.com/en-us/iaas/api/#/en/queue/20210201/Message/PutMessages | PutMessages (POST /20210201/messages) | `app/cloud/topics/oracle_queues.py` ([queues-oracle.md](queues-oracle.md)) |
| cache | AWS | ElastiCache | https://docs.aws.amazon.com/AmazonElastiCache/latest/APIReference/API_CreateCacheCluster.html | CreateCacheCluster | `app/cloud/sql/amazon_cache.py` ([sql-amazon.md](sql-amazon.md)) |
| cache | Google Cloud | Memorystore for Redis | https://cloud.google.com/memorystore/docs/redis/reference/rest/v1/projects.locations.instances/create | projects.locations.instances.create | `app/cloud/sql/google*.py` ([sql-google.md](sql-google.md)) |
| cache | Azure | Azure Cache for Redis | https://learn.microsoft.com/en-us/rest/api/redis/redis/create?view=rest-redis-2024-11-01 | Redis - Create (PUT .../providers/Microsoft.Cache/redis/{cacheName}) | `app/cloud/sql/azure_redis.py` ([sql-azure.md](sql-azure.md)) |
| cache | Oracle Cloud | OCI Cache | https://docs.oracle.com/en-us/iaas/api/#/en/redis/20220315/RedisCluster/CreateRedisCluster | CreateRedisCluster | `app/cloud/sql/oracle_cache.py` ([sql-oracle.md](sql-oracle.md)) |
| sql_database | AWS | Amazon RDS | https://docs.aws.amazon.com/AmazonRDS/latest/APIReference/API_CreateDBInstance.html | CreateDBInstance | `app/cloud/sql/amazon_rds.py` ([sql-amazon.md](sql-amazon.md)) |
| sql_database | Google Cloud | Cloud SQL | https://cloud.google.com/sql/docs/mysql/admin-api/rest/v1/instances/insert | sql.instances.insert (POST v1/projects/{project}/instances) | `app/cloud/sql/google*.py` ([sql-google.md](sql-google.md)) |
| sql_database | Azure | Azure Database for PostgreSQL | https://learn.microsoft.com/en-us/rest/api/postgresql/ | Servers - Create (PUT .../providers/Microsoft.DBforPostgreSQL/flexibleServers/{serverName}) | `app/cloud/sql/azure_postgres.py` ([sql-azure.md](sql-azure.md)) |
| sql_database | Oracle Cloud | Autonomous Database | https://docs.oracle.com/en-us/iaas/api/#/en/database/20160918/AutonomousDatabase/CreateAutonomousDatabase | CreateAutonomousDatabase | `app/cloud/sql/oracle_autonomous.py` ([sql-oracle.md](sql-oracle.md)) |
| document_database | AWS | Amazon DocumentDB | https://docs.aws.amazon.com/documentdb/latest/developerguide/API_CreateDBCluster.html | CreateDBCluster | not built yet |
| document_database | Google Cloud | Firestore | https://cloud.google.com/firestore/docs/reference/rest/v1/projects.databases.documents/commit | commit | `app/cloud/data/google*.py` ([data-google.md](data-google.md), [data-firestore-grpc.md](data-firestore-grpc.md)) |
| document_database | Azure | Azure Cosmos DB | https://learn.microsoft.com/en-us/rest/api/cosmos-db/create-a-document | Create a Document | `app/cloud/data/azure_cosmos.py` ([data-azure.md](data-azure.md)) |
| document_database | Oracle Cloud | NoSQL Database | https://docs.oracle.com/en-us/iaas/api/#/en/nosql-database/20190828/Row/UpdateRow | UpdateRow | `app/cloud/data/oracle*.py` ([data-oracle.md](data-oracle.md)) |
| key_value | AWS | Amazon DynamoDB | https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_PutItem.html | PutItem | `app/cloud/data/amazon*.py` ([data-amazon.md](data-amazon.md)) |
| key_value | Google Cloud | Bigtable | https://bigtable.googleapis.com/$discovery/rest?version=v2 | projects.instances.tables.mutateRow (POST v2/.../tables/{tablesId}:mutateRow) | `app/cloud/data/google*.py` ([data-google.md](data-google.md), [data-bigtable-grpc.md](data-bigtable-grpc.md)) |
| key_value | Azure | Table Storage | https://learn.microsoft.com/en-us/rest/api/storageservices/insert-entity | Insert Entity | `app/cloud/data/azure*.py` ([data-azure.md](data-azure.md)) |
| key_value | Oracle Cloud | NoSQL Database | https://docs.oracle.com/en-us/iaas/api/#/en/nosql-database/20190828/Row/UpdateRow | UpdateRow | `app/cloud/data/oracle*.py` ([data-oracle.md](data-oracle.md)) |
| functions | AWS | AWS Lambda | https://docs.aws.amazon.com/lambda/latest/api/API_Invoke.html | Invoke | `app/cloud/compute/amazon_functions*.py` ([compute-amazon-functions.md](compute-amazon-functions.md)) |
| functions | Google Cloud | Cloud Functions | https://cloud.google.com/functions/docs/reference/rest/v1/projects.locations.functions/call | projects.locations.functions.call (POST v1/.../functions/{functionsId}:call; v2 has no call) | `app/cloud/compute/google_functions*.py` ([compute-google.md](compute-google.md)) |
| functions | Azure | Azure Functions | https://learn.microsoft.com/en-us/rest/api/appservice/web-apps/create-or-update | Web Apps - Create Or Update | `app/cloud/compute/azure_functions.py` ([compute-azure.md](compute-azure.md)) |
| functions | Oracle Cloud | OCI Functions | https://docs.oracle.com/en-us/iaas/api/#/en/functions/20260325/ | InvokeFunction (invoke API, base 20260325; anchor not confirmed) | `app/cloud/compute/oracle_functions*.py` ([compute-oracle.md](compute-oracle.md)) |
| containers | AWS | Amazon ECS | https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_RunTask.html | RunTask | `app/cloud/compute/amazon_containers*.py`, `app/cloud/containers/` ([compute-amazon-containers.md](compute-amazon-containers.md)) |
| containers | Google Cloud | Cloud Run | https://cloud.google.com/run/docs/reference/rest/v2/projects.locations.jobs/run | projects.locations.jobs.run | `app/cloud/compute/` ([compute-google-containers.md](compute-google-containers.md)) |
| containers | Azure | Azure Container Apps | https://learn.microsoft.com/en-us/rest/api/containerapps/ | Jobs - Start (POST .../providers/Microsoft.App/jobs/{jobName}/start) | `app/cloud/compute/azure_containers*.py` ([compute-azure-containers.md](compute-azure-containers.md)) |
| containers | Oracle Cloud | OCI Container Instances | https://docs.oracle.com/en-us/iaas/api/#/en/container-instances/20210415/ContainerInstance/CreateContainerInstance | CreateContainerInstance | `app/cloud/compute/oracle_containers*.py` ([compute-oracle-containers.md](compute-oracle-containers.md)) |
| virtual_machines | AWS | Amazon EC2 | https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_RunInstances.html | RunInstances | `app/cloud/compute/amazon_containers_ec2*.py` ([compute-amazon-containers.md](compute-amazon-containers.md)) |
| virtual_machines | Google Cloud | Compute Engine | https://cloud.google.com/compute/docs/reference/rest/v1/instances/insert | instances.insert | `app/cloud/compute/` ([compute-google-vms.md](compute-google-vms.md)) |
| virtual_machines | Azure | Azure Virtual Machines | https://learn.microsoft.com/en-us/rest/api/compute/virtual-machines/create-or-update | Virtual Machines - Create Or Update | `app/cloud/compute/azure_vms.py` ([compute-azure-vms.md](compute-azure-vms.md)) |
| virtual_machines | Oracle Cloud | OCI Compute | https://docs.oracle.com/en-us/iaas/api/#/en/iaas/20160918/Instance/LaunchInstance | LaunchInstance | `app/cloud/compute/` ([compute-oracle-vms.md](compute-oracle-vms.md)) |
| load_balancer | AWS | Elastic Load Balancing | https://docs.aws.amazon.com/elasticloadbalancing/latest/APIReference/API_CreateLoadBalancer.html | CreateLoadBalancer | `app/cloud/network/amazon_lb*.py` ([network-amazon.md](network-amazon.md)) |
| load_balancer | Google Cloud | Cloud Load Balancing | https://cloud.google.com/compute/docs/reference/rest/v1/forwardingRules/insert | forwardingRules.insert | `app/cloud/network/google*.py` ([network-google.md](network-google.md)) |
| load_balancer | Azure | Azure Load Balancer | https://learn.microsoft.com/en-us/rest/api/load-balancer/load-balancers/create-or-update | Load Balancers - Create Or Update | `app/cloud/network/azure*.py` ([network-azure.md](network-azure.md)) |
| load_balancer | Oracle Cloud | OCI Load Balancer | https://docs.oracle.com/en-us/iaas/api/#/en/loadbalancer/20170115/LoadBalancer/CreateLoadBalancer | CreateLoadBalancer | `app/cloud/network/oracle*.py` ([network-oracle.md](network-oracle.md)) |
| dns | AWS | Amazon Route 53 | https://docs.aws.amazon.com/Route53/latest/APIReference/API_ChangeResourceRecordSets.html | ChangeResourceRecordSets | `app/cloud/network/amazon_dns*.py` ([network-amazon.md](network-amazon.md)) |
| dns | Google Cloud | Cloud DNS | https://cloud.google.com/dns/docs/reference/rest/v1/changes/create | changes.create | `app/cloud/network/google*.py` ([network-google.md](network-google.md)) |
| dns | Azure | Azure DNS | https://learn.microsoft.com/en-us/rest/api/dns/record-sets/create-or-update | Record Sets - Create Or Update | `app/cloud/network/azure*.py` ([network-azure.md](network-azure.md)) |
| dns | Oracle Cloud | OCI DNS | https://docs.oracle.com/en-us/iaas/api/#/en/dns/20180115/ | PatchZoneRecords (base 20180115; anchor not confirmed) | `app/cloud/network/oracle*.py` ([network-oracle.md](network-oracle.md)) |
| certificates | AWS | AWS Certificate Manager | https://docs.aws.amazon.com/acm/latest/APIReference/API_RequestCertificate.html | RequestCertificate | `app/cloud/network/amazon_cert.py` ([network-amazon.md](network-amazon.md)) |
| certificates | Google Cloud | Certificate Manager | https://cloud.google.com/certificate-manager/docs/reference/certificate-manager/rest/v1/projects.locations.certificates/create | projects.locations.certificates.create | `app/cloud/network/google*.py` ([network-google.md](network-google.md)) |
| certificates | Azure | Key Vault certificates | https://learn.microsoft.com/en-us/rest/api/keyvault/certificates/create-certificate/create-certificate | Create Certificate | `app/cloud/network/azure*.py` ([network-azure.md](network-azure.md)) |
| certificates | Oracle Cloud | OCI Certificates | https://docs.oracle.com/en-us/iaas/api/#/en/certificatesmanagement/20210224/Certificate/CreateCertificate | CreateCertificate | `app/cloud/network/oracle*.py` ([network-oracle.md](network-oracle.md)) |
| secrets | AWS | AWS Secrets Manager | https://docs.aws.amazon.com/secretsmanager/latest/apireference/API_GetSecretValue.html | GetSecretValue | `app/cloud/secrets/aws*.py` ([secrets-aws.md](secrets-aws.md)) |
| secrets | Google Cloud | Secret Manager | https://cloud.google.com/secret-manager/docs/reference/rest/v1/projects.secrets.versions/access | projects.secrets.versions.access | `app/cloud/secrets/google*.py` ([secrets-google.md](secrets-google.md)) |
| secrets | Azure | Key Vault | https://learn.microsoft.com/en-us/rest/api/keyvault/secrets/get-secret/get-secret | Get Secret | `app/cloud/secrets/azure*.py` ([secrets-azure.md](secrets-azure.md)) |
| secrets | Oracle Cloud | OCI Vault | https://docs.oracle.com/en-us/iaas/api/#/en/secretmgmt/20190301/SecretBundle/GetSecretBundle | GetSecretBundle | `app/cloud/secrets/oracle*.py` ([secrets-oracle.md](secrets-oracle.md)) |
| identity | AWS | Amazon Cognito | https://docs.aws.amazon.com/cognito-user-identity-pools/latest/APIReference/API_InitiateAuth.html | InitiateAuth | `app/cloud/identity/amazon*.py` ([identity-amazon.md](identity-amazon.md)) |
| identity | Google Cloud | Identity Platform | https://cloud.google.com/identity-platform/docs/reference/rest/v1/accounts/signInWithPassword | signInWithPassword | `app/cloud/identity/google*.py` ([identity-google.md](identity-google.md)) |
| identity | Azure | Microsoft Entra ID | https://learn.microsoft.com/en-us/graph/api/user-post-users | Create user (POST /v1.0/users on Microsoft Graph; Entra token endpoint not fetched) | `app/cloud/identity/azure*.py` ([identity-azure.md](identity-azure.md)) |
| identity | Oracle Cloud | OCI Identity and Access Management | https://docs.oracle.com/en-us/iaas/api/#/en/identity/20160918/User/CreateUser | CreateUser | `app/cloud/identity/` ([identity-oracle.md](identity-oracle.md)) |
| email | AWS | Amazon SES | https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html | SendEmail | `app/cloud/mailai/amazon*.py` ([mailai-amazon.md](mailai-amazon.md)) |
| email | Azure | Azure Communication Services Email | https://learn.microsoft.com/en-us/azure/communication-services/concepts/email/email-overview | Send (POST /emails:send) | `app/cloud/mailai/azure_mail.py` ([mailai-azure.md](mailai-azure.md)) |
| email | Oracle Cloud | OCI Email Delivery | https://docs.oracle.com/en-us/iaas/api/#/en/emaildataplane/20220926/ | SubmitEmail (data plane, base 20220926; anchor not confirmed) | `app/cloud/mailai/oracle_mail.py` ([mailai-oracle.md](mailai-oracle.md)) |
| logs | AWS | Amazon CloudWatch Logs | https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_PutLogEvents.html | PutLogEvents | `app/cloud/monitor/amazon*.py` ([monitor-amazon.md](monitor-amazon.md)) |
| logs | Google Cloud | Cloud Logging | https://cloud.google.com/logging/docs/reference/v2/rest/v2/entries/write | entries.write | `app/cloud/monitor/google*.py` ([monitor-google.md](monitor-google.md)) |
| logs | Azure | Azure Monitor Logs Ingestion | https://learn.microsoft.com/en-us/azure/azure-monitor/logs/logs-ingestion-api-overview | Logs Ingestion (POST {endpoint}/dataCollectionRules/{ruleId}/streams/{stream}) | `app/cloud/monitor/azure*.py` ([monitor-azure.md](monitor-azure.md)) |
| logs | Oracle Cloud | OCI Logging | https://docs.oracle.com/en-us/iaas/api/#/en/logging-ingestion/20200831/ | PutLogs (base 20200831; anchor not confirmed) | `app/cloud/monitor/oracle*.py` ([monitor-oracle.md](monitor-oracle.md)) |
| metrics | AWS | Amazon CloudWatch | https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/API_PutMetricData.html | PutMetricData | `app/cloud/monitor/amazon*.py` ([monitor-amazon.md](monitor-amazon.md)) |
| metrics | Google Cloud | Cloud Monitoring | https://cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.timeSeries/create | timeSeries.create | `app/cloud/monitor/google*.py` ([monitor-google.md](monitor-google.md)) |
| metrics | Azure | Azure Monitor Metrics | https://learn.microsoft.com/en-us/rest/api/monitor/metrics-batch/batch | Metrics - Batch (regional host {region}.metrics.monitor.azure.com; path not SDK-confirmed) | `app/cloud/monitor/azure*.py` ([monitor-azure.md](monitor-azure.md)) |
| metrics | Oracle Cloud | OCI Monitoring | https://docs.oracle.com/en-us/iaas/api/#/en/monitoring/20180401/MetricData/PostMetricData | PostMetricData | `app/cloud/monitor/oracle*.py` ([monitor-oracle.md](monitor-oracle.md)) |
| alerts | AWS | CloudWatch Alarms | https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/API_PutMetricAlarm.html | PutMetricAlarm | `app/cloud/monitor/amazon_alarms.py` ([monitor-amazon.md](monitor-amazon.md)) |
| alerts | Google Cloud | Cloud Monitoring alert policies | https://cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.alertPolicies/create | alertPolicies.create | `app/cloud/monitor/google*.py` ([monitor-google.md](monitor-google.md)) |
| alerts | Azure | Azure Monitor metric alerts | https://learn.microsoft.com/en-us/rest/api/monitor/metric-alerts/create-or-update | Metric Alerts - Create Or Update | `app/cloud/monitor/azure_alarms.py` ([monitor-azure.md](monitor-azure.md)) |
| alerts | Oracle Cloud | OCI Alarms | https://docs.oracle.com/en-us/iaas/api/#/en/monitoring/20180401/Alarm/CreateAlarm | CreateAlarm | `app/cloud/monitor/oracle*.py` ([monitor-oracle.md](monitor-oracle.md)) |
| schedules | AWS | Amazon EventBridge Scheduler | https://docs.aws.amazon.com/scheduler/latest/APIReference/API_CreateSchedule.html | CreateSchedule | `app/cloud/schedules.py` (no page of its own yet) |
| schedules | Google Cloud | Cloud Scheduler | https://cloud.google.com/scheduler/docs/reference/rest/v1/projects.locations.jobs/create | projects.locations.jobs.create | `app/cloud/schedules.py` (no page of its own yet) |
| schedules | Oracle Cloud | OCI Resource Scheduler | https://docs.oracle.com/en-us/iaas/api/#/en/resourcescheduler/20240430/Schedule/CreateSchedule | CreateSchedule | `app/cloud/schedules.py` (no page of its own yet) |
| ci | AWS | AWS CodeBuild | https://docs.aws.amazon.com/codebuild/latest/APIReference/API_StartBuild.html | StartBuild | `app/cloud/compute/amazon_functions_builds.py` ([compute-amazon-functions.md](compute-amazon-functions.md)) |
| ci | Google Cloud | Cloud Build | https://cloud.google.com/build/docs/api/reference/rest/v1/projects.builds/create | projects.builds.create | `app/cloud/compute/grpc_google_build.py` ([compute-google.md](compute-google.md)) |
| ci | Azure | Azure Pipelines | https://learn.microsoft.com/en-us/rest/api/azure/devops/build/builds/queue | Builds - Queue | `app/cloud/compute/azure_pipelines.py` ([compute-azure-pipelines.md](compute-azure-pipelines.md)) |
| ci | Oracle Cloud | OCI DevOps | https://docs.oracle.com/en-us/iaas/api/#/en/devops/20210630/BuildRun/CreateBuildRun | CreateBuildRun | `app/cloud/compute/` ([compute-oracle-devops.md](compute-oracle-devops.md)) |
| registry | AWS | Amazon ECR | https://docs.aws.amazon.com/AmazonECR/latest/APIReference/API_CreateRepository.html | CreateRepository | `app/cloud/compute/amazon_registry.py` ([compute-registry.md](compute-registry.md)) |
| registry | Google Cloud | Artifact Registry | https://cloud.google.com/artifact-registry/docs/reference/rest/v1/projects.locations.repositories/create | projects.locations.repositories.create | `app/cloud/compute/` ([compute-registry.md](compute-registry.md)) |
| registry | Azure | Azure Container Registry | https://learn.microsoft.com/en-us/rest/api/containerregistry/ | Registries - Create (PUT .../providers/Microsoft.ContainerRegistry/registries/{registryName}) | `app/cloud/compute/azure_registry.py` ([compute-azure-registry.md](compute-azure-registry.md)) |
| registry | Oracle Cloud | OCI Container Registry | https://docs.oracle.com/en-us/iaas/api/#/en/registry/20160918/Repository/CreateContainerRepository | CreateContainerRepository (SDK package is artifacts, base 20160918) | `app/cloud/compute/` ([compute-oracle-registry.md](compute-oracle-registry.md)) |
| api_gateway | AWS | Amazon API Gateway | https://docs.aws.amazon.com/apigateway/latest/api/API_CreateRestApi.html | CreateRestApi | `app/cloud/network/amazon_rest*.py` ([network-amazon.md](network-amazon.md)) |
| api_gateway | Google Cloud | API Gateway | https://cloud.google.com/api-gateway/docs/reference/rest/v1/projects.locations.apis/create | projects.locations.apis.create | `app/cloud/network/google*.py` ([network-google.md](network-google.md)) |
| api_gateway | Azure | Azure API Management | https://learn.microsoft.com/en-us/rest/api/apimanagement/api/create-or-update | Api - Create Or Update | `app/cloud/network/azure_apim*.py` ([network-azure.md](network-azure.md)) |
| api_gateway | Oracle Cloud | OCI API Gateway | https://docs.oracle.com/en-us/iaas/api/#/en/apigateway/20190501/Gateway/CreateGateway | CreateGateway | `app/cloud/network/oracle*.py` ([network-oracle.md](network-oracle.md)) |
| ai_text | AWS | Amazon Bedrock | https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_InvokeModel.html | InvokeModel | `app/cloud/mailai/amazon_bedrock.py` ([mailai-amazon.md](mailai-amazon.md)) |
| ai_text | Google Cloud | Vertex AI | https://cloud.google.com/vertex-ai/generative-ai/docs/reference/rest/v1/projects.locations.publishers.models/generateContent | generateContent | `app/cloud/mailai/google_ai.py` ([mailai-google.md](mailai-google.md)) |
| ai_text | Azure | Azure OpenAI | https://learn.microsoft.com/en-us/azure/ai-services/openai/reference | Chat Completions (path not confirmed; openai SDK uses relative /chat/completions and /responses) | `app/cloud/mailai/azure_ai*.py` ([mailai-azure.md](mailai-azure.md)) |
| ai_text | Oracle Cloud | OCI Generative AI | https://docs.oracle.com/en-us/iaas/api/#/en/generative-ai-inference/20231130/ChatResult/Chat | Chat | `app/cloud/mailai/oracle_ai.py` ([mailai-oracle.md](mailai-oracle.md)) |

## Copied since the list was made

- Amazon SNS: `app/cloud/topics/amazon*.py` ([queues-amazon.md](queues-amazon.md)).
- Google Pub/Sub: `app/cloud/topics/google_pubsub.py` ([queues-google.md](queues-google.md)).
- Azure Service Bus: `app/cloud/bus/` ([service-bus.md](service-bus.md)).
- OCI Notifications: `app/cloud/topics/oracle*.py` ([queues-oracle.md](queues-oracle.md)).

## Useful services we may copy later

These are not in the table yet; the addresses were not fetched.

- AWS: AWS KMS (`https://docs.aws.amazon.com/kms/latest/APIReference/`), AWS Step Functions (`https://docs.aws.amazon.com/step-functions/latest/apireference/`), AWS IAM (`https://docs.aws.amazon.com/IAM/latest/APIReference/`), Amazon Kinesis (`https://docs.aws.amazon.com/kinesis/latest/APIReference/`).
- Google Cloud: Cloud KMS (`https://cloud.google.com/kms/docs/reference/rest`), Cloud IAM (`https://cloud.google.com/iam/docs/reference/rest`), BigQuery (`https://cloud.google.com/bigquery/docs/reference/rest`), Cloud Spanner (`https://cloud.google.com/spanner/docs/reference/rest`).
- Azure: Event Hubs (`https://learn.microsoft.com/en-us/rest/api/eventhub/`), Event Grid (`https://learn.microsoft.com/en-us/rest/api/eventgrid/`), Azure AI Search (`https://learn.microsoft.com/en-us/rest/api/searchservice/`).
- Oracle Cloud: OCI Streaming (`https://docs.oracle.com/en-us/iaas/api/#/en/streaming/`), OCI Block Volume and File Storage (`https://docs.oracle.com/en-us/iaas/api/#/en/iaas/`).

## Rare services (usually not worth copying)

- AWS: Amazon EFS, App Runner, Athena, Glue, Lightsail.
- Google Cloud: Dataflow, Cloud Endpoints, Apigee, Filestore.
- Azure: Azure Batch, Digital Twins, Data Explorer, Maps, Logic Apps.
- Oracle Cloud: OCI Data Flow, GoldenGate, Bastion, Big Data.

## Eight smaller clouds

Each row gives the cloud's API home, the service that matches our storage or compute, and what we would copy.
The addresses were written from memory and are not confirmed by a fetch.

| Cloud | API home (not confirmed) | Matching service | What we would copy |
|---|---|---|---|
| DigitalOcean | `https://docs.digitalocean.com/reference/api/` | Droplets, Spaces, Managed Databases | Spaces is S3-compatible, so the S3 calls can reach it |
| Hetzner | `https://docs.hetzner.cloud/` | Cloud servers, Object Storage | Object Storage is S3-compatible; servers are plain Linux machines |
| Linode (Akamai Cloud) | `https://techdocs.akamai.com/linode-api/reference/api` | Linodes, Object Storage | Object Storage is S3-compatible |
| Vultr | `https://www.vultr.com/api/` | Instances, Object Storage | Object Storage is S3-compatible |
| Scaleway | `https://www.scaleway.com/en/developers/api/` | Instances, Object Storage, Containers | Object Storage is S3-compatible |
| OVHcloud | `https://api.ovh.com/` | Public Cloud instances, Object Storage | Object Storage is S3-compatible; the API has its own login |
| IBM Cloud | `https://cloud.ibm.com/apidocs` | Cloud Object Storage, Code Engine | Cloud Object Storage is S3-compatible |
| Alibaba Cloud | `https://api.aliyun.com/` | OSS, ECS, ApsaraDB | OSS has its own API, not S3; copy the OSS calls only if needed |

## Left for later

- Oracle anchors for OCI Functions, OCI DNS, OCI Email Delivery, OCI Logging and OCI Container Registry are not confirmed; the API version is from the SDK.
- Azure Monitor Metrics and Azure OpenAI call paths are not confirmed from a client package.
- Microsoft Entra ID is checked through the Graph page for "Create user"; the Entra token endpoint was not fetched.
