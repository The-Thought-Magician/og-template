"""The operations of CloudWatch Logs and of CloudWatch (metrics, alarms and the rest), with the
members each one reads, as the official model names them.

Each line is an operation, then its members. A member with `*` is required. A member that is not
listed is accepted and ignored, so a newer client that sends more still works. A listed member is
checked against its type (TYPES), and a member with a length limit (LIMITS) or a set of values
(ENUMS) is checked against those. Names of the operations are the model's; the error names come
from the two services' own tables in amazon.py.
"""

import math
import re
from dataclasses import dataclass
from typing import Any

from app.cloud.monitor.common import Problem

LOGS_TARGET = "Logs_20140328."
METRICS_TARGET = "GraniteServiceVersion20100801."

LOGS_TEXT = """
AssociateKmsKey logGroupName resourceIdentifier kmsKeyId*
AssociateSourceToS3TableIntegration integrationArn* dataSource
CancelExportTask taskId*
CancelImportTask importId*
CreateDelivery deliverySourceName* deliveryDestinationArn* recordFields fieldDelimiter \
    s3DeliveryConfiguration tags
CreateExportTask taskName logGroupName* logStreamNamePrefix from* to* destination* destinationPrefix
CreateImportTask importSourceArn* importRoleArn* importFilter
CreateLogAnomalyDetector logGroupArnList* detectorName evaluationFrequency filterPattern kmsKeyId \
    anomalyVisibilityTime tags
CreateLogGroup logGroupName* kmsKeyId tags logGroupClass deletionProtectionEnabled
CreateLogStream logGroupName* logStreamName*
CreateLookupTable lookupTableName* description tableBody queryId kmsKeyId tags
CreateScheduledQuery name* description queryLanguage* queryString* logGroupIdentifiers \
    scheduleExpression* timezone startTimeOffset endTimeOffset destinationConfiguration \
    scheduleStartTime scheduleEndTime executionRoleArn* state tags
DeleteAccountPolicy policyName* policyType* dryRun
DeleteDataProtectionPolicy logGroupIdentifier*
DeleteDelivery id*
DeleteDeliveryDestination name*
DeleteDeliveryDestinationPolicy deliveryDestinationName*
DeleteDeliverySource name*
DeleteDestination destinationName*
DeleteIndexPolicy logGroupIdentifier*
DeleteIntegration integrationName* force
DeleteLogAnomalyDetector anomalyDetectorArn*
DeleteLogGroup logGroupName*
DeleteLogStream logGroupName* logStreamName*
DeleteLookupTable lookupTableArn*
DeleteMetricFilter logGroupName* filterName*
DeleteQueryDefinition queryDefinitionId*
DeleteResourcePolicy policyName resourceArn expectedRevisionId
DeleteRetentionPolicy logGroupName*
DeleteScheduledQuery identifier*
DeleteSubscriptionFilter logGroupName* filterName*
DeleteSyslogConfiguration logGroupIdentifier* vpcEndpointId
DeleteTransformer logGroupIdentifier*
DescribeAccountPolicies policyType policyName accountIdentifiers nextToken
DescribeConfigurationTemplates service logTypes resourceTypes deliveryDestinationTypes nextToken \
    limit
DescribeDeliveries nextToken limit deliverySourceNames
DescribeDeliveryDestinations nextToken limit names
DescribeDeliverySources nextToken limit resourceArns
DescribeDestinations DestinationNamePrefix nextToken limit
DescribeExportTasks taskId statusCode nextToken limit
DescribeFieldIndexes logGroupIdentifiers indexCategories nextToken
DescribeImportTaskBatches importId* batchImportStatus limit nextToken
DescribeImportTasks importId importStatus importSourceArn limit nextToken
DescribeIndexPolicies logGroupIdentifiers nextToken
DescribeLogGroups accountIdentifiers logGroupNamePrefix logGroupNamePattern nextToken limit \
    includeLinkedAccounts logGroupClass logGroupIdentifiers
DescribeLogStreams logGroupName logGroupIdentifier logStreamNamePrefix orderBy descending \
    nextToken limit
DescribeLookupTables lookupTableNamePrefix maxResults nextToken
DescribeMetricFilters logGroupName filterNamePrefix nextToken limit metricName metricNamespace
DescribeQueries logGroupName status maxResults nextToken queryLanguage
DescribeQueryDefinitions queryLanguage queryDefinitionNamePrefix maxResults nextToken
DescribeResourcePolicies nextToken limit resourceArn policyScope
DescribeSubscriptionFilters logGroupName* filterNamePrefix nextToken limit
DisassociateKmsKey logGroupName* resourceIdentifier*
DisassociateSourceFromS3TableIntegration identifier*
FilterLogEvents logGroupName logGroupIdentifier logStreamNames logStreamNamePrefix startTime \
    endTime filterPattern nextToken limit startFromHead interleaved unmask
GetDataProtectionPolicy logGroupIdentifier*
GetDelivery id*
GetDeliveryDestination name*
GetDeliveryDestinationPolicy deliveryDestinationName*
GetDeliverySource name*
GetIntegration integrationName*
GetLogAnomalyDetector anomalyDetectorArn*
GetLogEvents logGroupName logGroupIdentifier logStreamName startTime endTime nextToken limit \
    startFromHead unmask
GetLogFields dataSourceName* dataSourceType*
GetLogGroupFields logGroupName time logGroupIdentifier
GetLogObject unmask logObjectPointer*
GetLogRecord logRecordPointer* unmask
GetLookupTable lookupTableArn*
GetQueryResults queryId* nextToken maxItems
GetScheduledQuery identifier*
GetScheduledQueryHistory identifier* startTime* endTime* executionStatuses maxResults nextToken
GetStorageTierPolicy
GetTransformer logGroupIdentifier*
ListAggregateLogGroupSummaries accountIdentifiers includeLinkedAccounts logGroupClass \
    logGroupNamePattern dataSources groupBy nextToken limit
ListAnomalies anomalyDetectorArn* suppressionState limit nextToken
ListIntegrations integrationNamePrefix integrationType integrationStatus
ListLogAnomalyDetectors filterLogGroupArn limit nextToken
ListLogGroups logGroupNamePattern logGroupClass includeLinkedAccounts accountIdentifiers nextToken \
    limit dataSources fieldIndexNames logGroupTags
ListLogGroupsForQuery queryId* nextToken maxResults
ListScheduledQueries maxResults nextToken state scheduleType
ListSourcesForS3TableIntegration integrationArn* maxResults nextToken
ListSyslogConfigurations logGroupIdentifier* vpcEndpointId nextToken maxResults
ListTagsForResource resourceArn*
ListTagsLogGroup logGroupName*
PutAccountPolicy policyName* policyDocument* policyType* scope selectionCriteria dryRun
PutBearerTokenAuthentication logGroupIdentifier* bearerTokenAuthenticationEnabled*
PutDataProtectionPolicy logGroupIdentifier* policyDocument*
PutDeliveryDestination name* outputFormat deliveryDestinationConfiguration \
    deliveryDestinationType* roleArn tags
PutDeliveryDestinationPolicy deliveryDestinationName* deliveryDestinationPolicy*
PutDeliverySource name* resourceArn* logType* tags deliverySourceConfiguration
PutDestination destinationName* targetArn* roleArn* tags
PutDestinationPolicy destinationName* accessPolicy* forceUpdate
PutIndexPolicy logGroupIdentifier* policyDocument*
PutIntegration integrationName* resourceConfig* integrationType*
PutLogEvents logGroupName* logStreamName* logEvents* sequenceToken entity
PutLogGroupDeletionProtection logGroupIdentifier* deletionProtectionEnabled*
PutMetricFilter logGroupName* filterName* filterPattern* metricTransformations* \
    applyOnTransformedLogs fieldSelectionCriteria emitSystemFieldDimensions
PutQueryDefinition queryLanguage name* queryDefinitionId logGroupNames queryString* clientToken \
    parameters
PutResourcePolicy policyName policyDocument resourceArn expectedRevisionId
PutRetentionPolicy logGroupName* retentionInDays*
PutStorageTierPolicy storageTier*
PutSubscriptionFilter logGroupName* filterName* filterPattern* destinationArn* roleArn* \
    distribution applyOnTransformedLogs fieldSelectionCriteria emitSystemFields otlpDestination
PutSyslogConfiguration logGroupIdentifier* vpcEndpointId
PutTransformer logGroupIdentifier* transformerConfig*
StartLiveTail logGroupIdentifiers* logStreamNames logStreamNamePrefixes logEventFilterPattern
StartQuery queryLanguage logGroupName logGroupNames logGroupIdentifiers startTime* endTime* \
    queryString* limit
StopQuery queryId*
TagLogGroup logGroupName* tags*
TagResource resourceArn* tags*
TestMetricFilter filterPattern* logEventMessages*
TestTransformer transformerConfig* logEventMessages*
UntagLogGroup logGroupName* tags*
UntagResource resourceArn* tagKeys*
UpdateAnomaly anomalyId* patternId* anomalyDetectorArn* suppressionType suppressionPeriod baseline
UpdateDeliveryConfiguration id* recordFields fieldDelimiter s3DeliveryConfiguration
UpdateLogAnomalyDetector anomalyDetectorArn* evaluationFrequency filterPattern \
    anomalyVisibilityTime enabled*
UpdateLookupTable lookupTableArn* description tableBody queryId kmsKeyId
UpdateScheduledQuery identifier* description queryLanguage* queryString* logGroupIdentifiers \
    scheduleExpression* timezone startTimeOffset endTimeOffset destinationConfiguration \
    scheduleStartTime scheduleEndTime executionRoleArn* state
"""

METRICS_TEXT = """
AssociateDatasetKmsKey DatasetIdentifier* KmsKeyArn*
CreateResourceMetricsConfiguration ResourceArn* MetricSelections*
DeleteAlarmMuteRule AlarmMuteRuleName*
DeleteAlarms AlarmNames*
DeleteAnomalyDetector AnomalyDetectorId Namespace MetricName Dimensions \
    SingleMetricAnomalyDetector MetricMathAnomalyDetector Stat
DeleteDashboards DashboardNames*
DeleteInsightRules RuleNames*
DeleteMetricDataQueryDefinition Id*
DeleteMetricStream Name*
DeleteResourceMetricsConfiguration ResourceArn*
DescribeAlarmContributors AlarmName* NextToken
DescribeAlarmHistory AlarmName AlarmContributorId AlarmTypes HistoryItemType StartDate EndDate \
    MaxRecords NextToken ScanBy
DescribeAlarms AlarmNames AlarmNamePrefix AlarmTypes ChildrenOfAlarmName ParentsOfAlarmName \
    StateValue ActionPrefix MaxRecords NextToken
DescribeAlarmsForMetric MetricName* Namespace* Statistic ExtendedStatistic Dimensions Period Unit
DescribeAnomalyDetectors AnomalyDetectorIds NextToken MaxResults Namespace MetricName Dimensions \
    AnomalyDetectorTypes
DescribeInsightRules NextToken MaxResults
DisableAlarmActions AlarmNames*
DisableInsightRules RuleNames*
DisassociateDatasetKmsKey DatasetIdentifier*
EnableAlarmActions AlarmNames*
EnableInsightRules RuleNames*
GetAlarmMuteRule AlarmMuteRuleName*
GetDashboard DashboardName*
GetDataset DatasetIdentifier*
GetInsightRuleReport RuleName* StartTime* EndTime* Period* MaxContributorCount Metrics OrderBy
GetMetricData MetricDataQueries* StartTime* EndTime* NextToken ScanBy MaxDatapoints LabelOptions
GetMetricDataQueryDefinition Id*
GetMetricStatistics Namespace* MetricName* Dimensions StartTime* EndTime* Period* Statistics \
    ExtendedStatistics Unit
GetMetricStream Name*
GetMetricWidgetImage MetricWidget* OutputFormat
GetOTelEnrichment
GetResourceMetricsConfiguration ResourceArn*
ListAlarmMuteRules AlarmName Statuses MaxRecords NextToken
ListDashboards DashboardNamePrefix NextToken
ListManagedInsightRules ResourceARN* NextToken MaxResults
ListMetricDataQueryDefinitions MaxResults NextToken
ListMetricStreams NextToken MaxResults
ListMetrics Namespace MetricName Dimensions NextToken RecentlyActive IncludeLinkedAccounts \
    OwningAccount
ListTagsForResource ResourceARN*
PutAlarmMuteRule Name* Description Rule* MuteTargets Tags StartDate ExpireDate
PutAnomalyDetector Namespace MetricName Dimensions Stat Configuration MetricCharacteristics \
    SingleMetricAnomalyDetector MetricMathAnomalyDetector
PutCompositeAlarm AlarmName* AlarmRule* ActionsEnabled AlarmActions OKActions \
    InsufficientDataActions AlarmDescription Tags ActionsSuppressor ActionsSuppressorWaitPeriod \
    ActionsSuppressorExtensionPeriod ActionConfiguration
PutDashboard DashboardName* DashboardBody* Tags
PutInsightRule RuleName* RuleState* RuleDefinition* Tags ApplyOnTransformedLogs
PutLogAlarm AlarmName* ScheduledQueryConfiguration* ActionLogLineCount ActionLogLineRoleArn \
    ActionsEnabled OKActions AlarmActions InsufficientDataActions QueryResultsToEvaluate \
    QueryResultsToAlarm Threshold* ComparisonOperator* TreatMissingData Tags WarmUpConfiguration \
    ActionConfiguration
PutManagedInsightRules ManagedRules*
PutMetricAlarm AlarmName* AlarmDescription ActionsEnabled OKActions AlarmActions \
    InsufficientDataActions MetricName Namespace Statistic ExtendedStatistic Dimensions Period \
    Unit EvaluationPeriods DatapointsToAlarm Threshold ComparisonOperator TreatMissingData \
    EvaluateLowSampleCountPercentile Metrics Tags ThresholdMetricId EvaluationWindow \
    WarmUpConfiguration EvaluationCriteria EvaluationInterval ActionConfiguration
PutMetricData Namespace* MetricData EntityMetricData StrictEntityValidation
PutMetricDataQueryDefinition Id* Path* Expression* Type* Tags
PutMetricStream Name* IncludeFilters ExcludeFilters FirehoseArn* RoleArn* OutputFormat* Tags \
    StatisticsConfigurations IncludeLinkedAccountsMetrics
SetAlarmState AlarmName* StateValue* StateReason* StateReasonData
StartMetricStreams Names*
StartOTelEnrichment IncludeFilters ExcludeFilters EnableTagEnrichment
StopMetricStreams Names*
StopOTelEnrichment
TagResource ResourceARN* Tags*
UntagResource ResourceARN* TagKeys*
UpdateOTelEnrichment IncludeFilters ExcludeFilters EnableTagEnrichment
UpdateResourceMetricsConfiguration ResourceArn* MetricSelections*
"""

TYPES: dict[str, str] = {}
for _kind, _names in {
    "str": (
        "logGroupName logGroupIdentifier logStreamName logStreamNamePrefix kmsKeyId "
        "resourceIdentifier "
        "taskId taskName destinationPrefix destination importId importRoleArn importSourceArn name "
        "deliverySourceName deliveryDestinationArn deliveryDestinationName filterName "
        "filterPattern "
        "filterNamePrefix nextToken queryId queryString queryDefinitionId "
        "queryDefinitionNamePrefix "
        "policyName policyDocument policyType scope selectionCriteria identifier integrationName "
        "integrationType integrationNamePrefix lookupTableName lookupTableArn "
        "lookupTableNamePrefix "
        "description tableBody destinationName targetArn roleArn accessPolicy clientToken "
        "sequenceToken resourceArn resourceARN logObjectPointer logRecordPointer dataSourceName "
        "dataSourceType anomalyDetectorArn anomalyId patternId deliveryDestinationPolicy id "
        "metricName metricNamespace ruleName RuleName RuleState RuleDefinition "
        "DashboardName "
        "DashboardBody DashboardNamePrefix AlarmName AlarmNamePrefix ChildrenOfAlarmName "
        "ParentsOfAlarmName ActionPrefix StateValue StateReason StateReasonData AlarmRule "
        "Name "
        "Namespace MetricName Stat ExtendedStatistic Unit Statistic AlarmDescription "
        "ComparisonOperator TreatMissingData EvaluateLowSampleCountPercentile ThresholdMetricId "
        "Id Path Expression Type AlarmMuteRuleName Description ResourceArn ScanBy "
        "HistoryItemType AlarmContributorId AnomalyDetectorId NextToken DatasetIdentifier "
        "KmsKeyArn MetricWidget OutputFormat DestinationNamePrefix ScheduledQueryRoleARN "
        "ActionLogLineRoleArn ActionsSuppressor RecordFields RuleNamePrefix ResourceARN "
        "ExtendedStatistic OwningAccount RecentlyActive storageTier StorageTier queryLanguage"
    ),
    "int": (
        "from to time limit maxResults maxItems retentionInDays maxRecords MaxRecords MaxResults "
        "MaxDatapoints MaxContributorCount Period EvaluationPeriods DatapointsToAlarm "
        "EvaluationInterval ActionsSuppressorWaitPeriod ActionsSuppressorExtensionPeriod "
        "ActionLogLineCount QueryResultsToEvaluate QueryResultsToAlarm "
        "startTimeOffset endTimeOffset scheduleStartTime scheduleEndTime anomalyVisibilityTime "
        "Period StorageResolution"
    ),
    "num": (
        "startTime endTime StartTime EndTime StartDate EndDate ExpireDate Threshold Timestamp "
        "Value SampleCount Sum Minimum Maximum Average"
    ),
    "bool": (
        "startFromHead unmask interleaved dryRun deletionProtectionEnabled includeLinkedAccounts "
        "descending force baseline enabled applyOnTransformedLogs fieldSelectionCriteria "
        "bearerTokenAuthenticationEnabled forceUpdate includeLinkedAccounts ActionsEnabled "
        "EnableTagEnrichment IncludeLinkedAccountsMetrics StrictEntityValidation "
        "ApplyOnTransformedLogs"
    ),
    "list": (
        "logGroupIdentifiers logStreamNames logStreamNamePrefixes logGroupNames logEvents "
        "metricTransformations emitSystemFieldDimensions emitSystemFields logEventMessages "
        "tagKeys Tags transformerConfig accountIdentifiers MetricDataQueries "
        "MetricData EntityMetricData Dimensions AlarmNames AlarmActions OKActions "
        "InsufficientDataActions Statistics ExtendedStatistics MetricSelections Names "
        "RuleNames DashboardNames ManagedRules Metrics Statuses AlarmTypes IncludeFilters "
        "ExcludeFilters StatisticsConfigurations ResourceArns resourceArns names logTypes "
        "resourceTypes deliveryDestinationTypes recordFields batchImportStatus dataSources "
        "fieldIndexNames logGroupTags indexCategories deliverySourceNames logGroupArnList "
        "ExecutionStatuses executionStatuses"
    ),
}.items():
    for _name in _names.split():
        TYPES[_name] = _kind

# Members with a length limit: (smallest, largest) in characters, for strings.
LIMITS: dict[str, tuple[int, int]] = {
    "logGroupName": (1, 512),
    "logStreamName": (1, 512),
    "filterName": (1, 512),
    "filterPattern": (0, 1024),
    "queryString": (0, 10000),
    "tableBody": (1, 10_485_760),
    "policyDocument": (1, 51_200),
    "DashboardName": (1, 255),
    "AlarmName": (1, 255),
    "Namespace": (1, 255),
    "MetricName": (1, 255),
    "Name": (1, 255),
    "RuleName": (1, 128),
    "RuleDefinition": (1, 8192),
    "AlarmRule": (1, 10240),
    "AlarmDescription": (0, 1024),
    "StateReason": (0, 1023),
    "StateReasonData": (0, 4000),
    "resourceArn": (1, 1024),
    "ResourceArn": (1, 1024),
    "ResourceARN": (1, 1024),
    "queryDefinitionId": (1, 256),
}

# Lists with a most items each, as the model sets them; the lists without one are checked by their
# handler, where they are read.
MAX_ITEMS: dict[str, int] = {
    "AlarmNames": 100,
    "DashboardNames": 100,
    "RuleNames": 100,
    "tagKeys": 50,
    "TagKeys": 50,
    "Tags": 50,
    "logEvents": 10_000,
}

ENUMS: dict[str, tuple[str, ...]] = {
    "RuleState": ("ENABLED", "DISABLED"),
    "ScanBy": ("TimestampDescending", "TimestampAscending"),
    "TreatMissingData": ("breaching", "notBreaching", "ignore", "missing"),
    "HistoryItemType": (
        "ConfigurationUpdate",
        "StateUpdate",
        "Action",
        "AlarmContributorStateUpdate",
        "AlarmContributorAction",
    ),
    "AlarmTypes": ("MetricAlarm", "CompositeAlarm", "LogAlarm"),
    "logGroupClass": ("STANDARD", "INFREQUENT_ACCESS", "DELIVERY", "ESSENTIALS"),
    "StateValue": ("OK", "ALARM", "INSUFFICIENT_DATA"),
    "ComparisonOperator": (
        "GreaterThanOrEqualToThreshold",
        "GreaterThanThreshold",
        "LessThanThreshold",
        "LessThanOrEqualToThreshold",
        "LessThanLowerOrGreaterThanUpperThreshold",
        "LessThanLowerThreshold",
        "GreaterThanUpperThreshold",
    ),
    "queryLanguage": ("CWLI", "SQL", "PPL"),
    "policyType": (
        "DATA_PROTECTION_POLICY",
        "SUBSCRIPTION_FILTER_POLICY",
        "FIELD_INDEX_POLICY",
        "TRANSFORMER_POLICY",
        "METRIC_EXTRACTION_POLICY",
        "RETENTION_POLICY",
    ),
    "Statistic": ("SampleCount", "Average", "Sum", "Minimum", "Maximum"),
    "storageTier": ("STANDARD", "INTELLIGENT_TIERING"),
    "Unit": (
        "Seconds",
        "Microseconds",
        "Milliseconds",
        "Bytes",
        "Kilobytes",
        "Megabytes",
        "Gigabytes",
        "Terabytes",
        "Bits",
        "Kilobits",
        "Megabits",
        "Gigabits",
        "Terabits",
        "Percent",
        "Count",
        "Bytes/Second",
        "Kilobytes/Second",
        "Megabytes/Second",
        "Gigabytes/Second",
        "Terabytes/Second",
        "Bits/Second",
        "Kilobits/Second",
        "Megabits/Second",
        "Gigabits/Second",
        "Terabits/Second",
        "Count/Second",
        "None",
    ),
}

_NAME = re.compile(r"[\.\-_/#A-Za-z0-9]+")


@dataclass(frozen=True)
class Spec:
    name: str
    required: tuple[str, ...]
    members: tuple[str, ...]


def _table(text: str) -> dict[str, Spec]:
    specs: dict[str, Spec] = {}
    for line in text.strip().splitlines():
        words = line.split()
        required = tuple(word[:-1] for word in words[1:] if word.endswith("*"))
        members = tuple(word.rstrip("*") for word in words[1:])
        specs[words[0]] = Spec(words[0], required, members)
    return specs


LOGS: dict[str, Spec] = _table(LOGS_TEXT)
METRICS: dict[str, Spec] = _table(METRICS_TEXT)


def _is_type(value: Any, kind: str) -> bool:
    if kind == "str":
        return isinstance(value, str)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "num":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "list":
        return isinstance(value, list)
    return True


def finite(value: Any) -> float:
    """A number that is not a boolean, NaN or infinite. JSON may carry NaN, and the store cannot
    keep
    it, so it is refused here."""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise Problem("invalid", "A number is needed here.")
    return float(value)


def check(spec: Spec, body: dict[str, Any]) -> None:
    """Refuses a body that misses a required member, or has a listed member of the wrong type,
    length or value. Each refusal names the member."""
    for name in spec.required:
        if body.get(name) in (None, "", [], {}):
            raise Problem("invalid", f"The member {name} is required.")
    for name in spec.members:
        if name not in body or body[name] is None:
            continue
        value = body[name]
        kind = TYPES.get(name, "any")
        if not _is_type(value, kind):
            raise Problem("invalid", f"The member {name} is not of the type it must be.")
        if isinstance(value, str) and name in LIMITS:
            low, high = LIMITS[name]
            if not low <= len(value) <= high:
                raise Problem("invalid", f"The member {name} must be {low} to {high} characters.")
        if isinstance(value, list) and name in MAX_ITEMS and len(value) > MAX_ITEMS[name]:
            raise Problem("invalid", f"The member {name} holds at most {MAX_ITEMS[name]} items.")
        if name in ENUMS and any(
            item not in ENUMS[name] for item in (value if isinstance(value, list) else [value])
        ):
            raise Problem("invalid", f"The member {name} has a value that is not allowed.")
        if name in ("logGroupName", "logStreamName", "filterName") and isinstance(value, str):
            if name == "logGroupName" and not _NAME.fullmatch(value):
                raise Problem("invalid", "A log group name has a character that is not allowed.")
            if name != "logGroupName" and (":" in value or "*" in value):
                raise Problem("invalid", f"The member {name} may not hold a colon or a star.")
