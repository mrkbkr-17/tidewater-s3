"""S3's two levels: View (look), which only reads, and Manage (full), the role S3 has always had.

View's rules are cut out of Manage's own, never written a second time: a statement of Manage's keeps only the actions named in READS,
with its resource and its limits as they are. So View can't have a permission Manage lacks, and a permission Manage gets later is not
View's until it is named here (tests/test_view_level.py).

Left out though they only read: s3:ListBucketVersions and s3:ListBucketMultipartUploads, which show the names of files. S3 asks them
to see that a bucket is empty before it deletes one, which View never does.
"""
from __future__ import annotations

from typing import Any

LOOK, FULL = "look", "full"
LEVELS = (LOOK, FULL)
EARLIER = {"manage": FULL}      # the one level's value before there were two
TITLES = {LOOK: "View", FULL: "Manage"}

READS = frozenset({
    # Every bucket and its settings
    "s3:ListAllMyBuckets", "s3:GetBucketLocation", "s3:GetAccelerateConfiguration", "s3:GetBucketAcl", "s3:GetBucketCORS",
    "s3:GetBucketLogging", "s3:GetBucketNotification", "s3:GetBucketObjectLockConfiguration", "s3:GetBucketOwnershipControls",
    "s3:GetBucketPolicy", "s3:GetBucketPublicAccessBlock", "s3:GetBucketRequestPayment", "s3:GetBucketTagging",
    "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration", "s3:GetIntelligentTieringConfiguration", "s3:GetInventoryConfiguration",
    "s3:GetLifecycleConfiguration", "s3:GetMetricsConfiguration", "s3:GetReplicationConfiguration", "s3:GetAccountPublicAccessBlock",
    "s3express:ListAllMyDirectoryBuckets", "s3express:ListTagsForResource", "s3express:GetBucketPolicy",
    "s3express:GetEncryptionConfiguration", "s3express:GetLifecycleConfiguration",
    "s3tables:ListTableBuckets", "s3tables:GetTableBucket", "s3tables:GetTableBucketEncryption",
    "s3tables:GetTableBucketMaintenanceConfiguration", "s3tables:GetTableBucketStorageClass", "s3tables:ListNamespaces",
    "s3tables:ListTables", "s3tables:ListTagsForResource", "glue:GetCatalog",
    "s3:ListAccessPoints", "s3:ListMultiRegionAccessPoints", "s3:GetAccessPoint", "s3:GetAccessPointPolicy",
    "s3:GetAccessPointPolicyStatus", "s3:ListTagsForResource",
    # The checks: backups, copies, and whether what a bucket tells is still there
    "backup:ListBackupPlans", "backup:GetBackupPlan", "backup:ListBackupSelections", "backup:GetBackupSelection",
    "s3:ListJobs", "s3:DescribeJob", "iam:GetRole",
    "sqs:GetQueueUrl", "sns:GetTopicAttributes", "lambda:GetFunctionConcurrency", "events:DescribeRule",
    # Sizes and costs, and the history of changes
    "cloudwatch:GetMetricData", "s3:GetStorageLensConfiguration", "cloudtrail:LookupEvents",
    # Who can open a bucket
    "iam:ListRoles", "iam:ListUsers", "iam:GetAccountAuthorizationDetails", "iam:SimulatePrincipalPolicy",
    "kms:DescribeKey", "kms:GetKeyPolicy", "kms:ListGrants", "ec2:DescribeVpcs",
    "access-analyzer:ListAnalyzers", "access-analyzer:ListFindings", "access-analyzer:GetFinding",
    "sso:ListInstances", "identitystore:ListUsers", "identitystore:ListGroups", "identitystore:ListGroupMemberships",
})
_NEVER = ("NeverObjectsOrAcls", "NeverTableData")       # Manage's two refusals, kept word for word
# A statement that is cut down gets a name that says what is left of it.
_SIDS = {"MakeAndCheckBuckets": "ReadBuckets", "BeforeTheBucketIsThere": "FindBuckets", "BucketBackupPlans": "ReadBackupPlans",
         "BatchReplicationJobs": "ReadReplicationJobs", "ManageAccessPoints": "ReadAccessPoints",
         "FreeStorageLensReport": "ReadStorageLensSettings",
         "TableBuckets": "ReadTableBuckets", "TablesAnalyticsCatalog": "ReadTablesCatalog"}


def of(value: Any) -> str | None:
    """The level a console sent, or None for anything else."""
    if not isinstance(value, str):
        return None
    value = EARLIER.get(value, value)
    return value if value in LEVELS else None


def only_reads(policy: dict[str, Any]) -> dict[str, Any]:
    """Manage's rules cut down to View's."""
    out = []
    for st in policy["Statement"]:
        if st["Effect"] == "Deny":
            if st.get("Sid") in _NEVER:
                out.append(st)
            continue
        if "Sid" not in st:     # what the role may do with the stack's own key: View has none, and ReadKeyRules reads every key
            continue
        actions = [a for a in st["Action"] if a in READS]
        if actions:
            sid = _SIDS.get(st["Sid"], st["Sid"]) if len(actions) < len(st["Action"]) else st["Sid"]
            out.append({**st, "Sid": sid, "Action": actions})
    return {**policy, "Statement": out}
