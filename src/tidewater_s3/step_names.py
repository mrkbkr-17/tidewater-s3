"""The step an apply or setup stopped at, in plain words.

A message says "Setting the bucket's access rules failed." and not "PutBucketPolicy failed.". The AWS name stays where the
exact calls are listed: the rows under a result, the plan's Details, --json's operation and the undo file.
Words for a whole planned call, with its reason, are in plan_words; after a failure only the operation is known.
"""

from __future__ import annotations

# Each fits in "... failed.", "Stopped at ..." and "... was next".
STEPS = {
    # a bucket
    "CreateBucket": "making the bucket",
    "DeleteBucket": "deleting the bucket",
    "PutPublicAccessBlock": "blocking public access",
    "PutBucketOwnershipControls": "switching off per-object sharing (ACLs)",
    "PutBucketEncryption": "setting the encryption",
    "PutBucketVersioning": "setting versioning",
    "PutBucketLifecycleConfiguration": "setting when files are moved or removed",
    "PutBucketPolicy": "setting the bucket's access rules",
    "PutBucketTagging": "writing the bucket's tags",
    "PutBucketLogging": "setting the access logs",
    "PutObjectLockConfiguration": "setting the object lock",
    "PutBucketCors": "setting which websites may use the bucket (CORS)",
    "DeleteBucketCors": "removing the website access (CORS)",
    "PutBucketNotificationConfiguration": "setting the notifications",
    "PutBucketMetricsConfiguration": "turning on request metrics",
    "DeleteBucketMetricsConfiguration": "turning off request metrics",
    "PutBucketIntelligentTieringConfiguration": "setting the archive tiers",
    "DeleteBucketIntelligentTieringConfiguration": "removing the archive tiers",
    "PutBucketInventoryConfiguration": "setting the inventory report",
    "DeleteBucketInventoryConfiguration": "removing the inventory report",
    "PutBucketReplication": "setting the replication",
    "DeleteBucketReplication": "removing the replication",
    "CreateJob": "starting the one-time copy",
    # access points, Storage Lens, table buckets
    "CreateAccessPoint": "making the access point",
    "DeleteAccessPoint": "removing the access point",
    "PutAccessPointPolicy": "setting the access point's rules",
    "PutStorageLensConfiguration": "turning on the daily storage report",
    "DeleteStorageLensConfiguration": "turning off the daily storage report",
    "CreateTableBucket": "making the table bucket",
    "DeleteTableBucket": "deleting the table bucket",
    "PutTableBucketMaintenanceConfiguration": "setting the table bucket's file removal",
    "CreateNamespace": "adding the namespace",
    "DeleteNamespace": "removing the namespace",
    "CreateCatalog": "turning on the analytics integration",
    "DeleteCatalog": "turning off the analytics integration",
    "TagResource": "writing the tags",
    "UntagResource": "removing the tags",
    # backups and scanning
    "CreateBackupVault": "making the backup vault",
    "CreateBackupPlan": "making the backup plan",
    "UpdateBackupPlan": "changing the backup plan",
    "DeleteBackupPlan": "removing the backup plan",
    "CreateBackupSelection": "adding the bucket to the backup plan",
    "DeleteBackupSelection": "taking the bucket out of the backup plan",
    "CreateMalwareProtectionPlan": "turning on upload scanning",
    "UpdateMalwareProtectionPlan": "changing upload scanning",
    "DeleteMalwareProtectionPlan": "turning off upload scanning",
    # keys, roles and billing
    "CreateKey": "making the encryption key",
    "EnableKeyRotation": "turning on the encryption key's yearly rotation",
    "CreateAlias": "naming the encryption key",
    "PutKeyPolicy": "setting the encryption key's access rules",
    "CreateGrant": "giving access to the encryption key",
    "RevokeGrant": "taking back access to the encryption key",
    "CreateRole": "making the role",
    "UpdateAssumeRolePolicy": "setting who may use the role",
    "CreateTrustAnchor": "adding the machine sign-in's certificate authority",
    "UpdateTrustAnchor": "changing the machine sign-in's certificate authority",
    "DisableTrustAnchor": "turning off this computer's sign-in to AWS",
    "DeleteTrustAnchor": "removing the machine sign-in's certificate authority",
    "CreateProfile": "making the machine sign-in profile",
    "UpdateProfile": "changing the machine sign-in profile",
    "DeleteProfile": "removing the machine sign-in profile",
    "PutRolePolicy": "setting what the role may do",
    "AttachRolePolicy": "adding AWS's ready-made permissions to the role",
    "CreateUser": "making the runner's user",
    "PutUserPolicy": "setting what the runner's user may do",
    "CreateAccessKey": "making the runner's access key",
    "UpdateCostAllocationTagsStatus": "turning on the cost tags",
}
UNNAMED = "one step of the plan"     # never the AWS name by itself; a test keeps every call the tool plans in STEPS


def step_name(operation: str | None) -> str:
    """The step in plain words, to go inside a sentence."""
    return STEPS.get(operation or "", UNNAMED)


def step_start(operation: str | None) -> str:
    """The step in plain words, to begin a sentence."""
    name = step_name(operation)
    return name[0].upper() + name[1:]
