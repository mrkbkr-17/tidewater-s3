"""`tw-s3 setup`: what the tool needs in an AWS account, as a plan (dry run unless --apply).

- **The narrow role** (setting role_name): it may make and configure buckets, read their settings,
  and delete an empty bucket. It may never read, write or delete objects or set ACLs (an explicit
  deny). Who may switch to it: role_trusted. When empty: the computers with a sign-in of their own, or
  this account when there is none.
- **A KMS key per region** (--kms): for the regions in the settings that have no key yet; yearly
  rotation on; found again by its alias (setting kms_alias), so a second run makes nothing new.
- **Backups** (--backups): the backup role AWS Backup uses for S3 (setting backup_role_name; AWS's
  own S3 backup and restore policies, trusted by AWS Backup only) and a backup vault in each region
  (setting backup_vault), encrypted with the region's key when the settings name one by key ARN.
- **Replication** (--replication): the role S3 uses to copy objects for `tw-s3 replicate` (setting
  replication_role_name), trusted only by S3 and S3 Batch Operations for this account. It may read
  object versions for replication, write replicas, start Batch Replication, and use KMS keys only
  through S3. The tool's own role may only pass it to those two services.
- **Cost allocation tags** (--cost-tags): turns the tag keys in the setting cost_tags (Owner and
  Project) on in billing, so Cost Explorer and the bill can be split by them. Only the
  organization's management account (or an account outside an organization) can do this, and
  billing lists a key only after some resource carries it (up to a day); setup says so and
  leaves it for a later run. Turning a tag on shows costs from then on, not before.
- **An access-log bucket per region** (--log-buckets): public access blocked, ACLs off,
  encrypted, TLS only, logs expire after log_retention_days, writable only by the S3 log service
  and (under inventory_prefix, for tw-s3 inventory) S3 Inventory, for this account; a log bucket
  setup made before that gets the inventory statement added to its policy. Tagged so the nightly check leaves it alone.
- **This machine's own sign-in** (--machine-identity): a key and certificate made here, and an IAM Roles Anywhere trust
  anchor and profile, so the service signs in as the narrow role without a stored AWS key.
- **The account's public access block** (--block-public-access): all four switches on, for every bucket of the account.
- **The organization read role** (--org-role, alone): in the organization's management account (or a
  delegated administrator), a role (setting org_role_name) that may only list the organization's accounts,
  trusted by org_trusted (else role_trusted). It plans nothing else, prints the steps, and makes it only with
  --apply, signed in to that account.

It reads what is there first and plans only what is missing or different; it runs with the
person's own sign-in (setting up the role is the one thing the role cannot do for itself). Only
the calls listed in SETUP_ALLOWED can be made. At the end it prints the settings lines to add.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, NamedTuple

from tidewater_toolkit.apply import error_code, method_name
from tidewater_toolkit.aws import AwsAccess as KitAwsAccess
from tidewater_toolkit.plan import ACCOUNT_PLACEHOLDER, canonical

from . import mark as MARK
from . import policy_size
from . import trouble as TR
from .aws import ALLOWED as TOOL_ALLOWED
from .plan import Call
from .recipe import NO_LOCATION_CONSTRAINT, TAG_MANAGED_BY, TAG_PURPOSE, PlanRefused, access_log_statement, name_problem, tls_only_policy
from .retries import careful_session, unclear
from .settings import Settings, named_regions
from .stats import METRICS_ID
from .step_names import step_name
from .systemtags import read_set
from .aws import ACCESS_POINTS, ACCOUNT_BLOCK, LENS
from .lens import LENS_ID, LENS_SID, lens_allowed, lens_config, lens_region, lens_statement
from .lens import summary as lens_summary
from .tiering import INVENTORY_ID, INVENTORY_SID, inventory_statement
from . import forgotten as FORGOTTEN
from .grants import policy_statements

SETUP_ALLOWED = {
    "s3control": ("GetPublicAccessBlock", "PutPublicAccessBlock",
                  # The free Storage Lens report (lens.py), on by default with the log bucket.
                  "GetStorageLensConfiguration", "PutStorageLensConfiguration"),
    "iam": ("GetRole", "GetRolePolicy", "CreateRole", "PutRolePolicy", "UpdateAssumeRolePolicy",
            "ListAttachedRolePolicies", "AttachRolePolicy",
            # Read only: other policies on the narrow role (added by hand), named in the role check.
            "ListRolePolicies",
            # Read only: how long a role's trust may be in this account, asked only when it is near the usual limit.
            "GetAccountSummary",
            # The container image's runner (image.py): a user that may only switch to the role, with one key.
            "GetUser", "CreateUser", "GetUserPolicy", "PutUserPolicy", "ListAccessKeys", "CreateAccessKey"),
    "backup": ("DescribeBackupVault", "CreateBackupVault"),
    # setup --org-role: whether the signed-in account is the organization's management account, read only.
    "organizations": ("DescribeOrganization",),
    "ce": ("ListCostAllocationTags", "UpdateCostAllocationTagsStatus"),
    "kms": ("ListAliases", "CreateKey", "CreateAlias", "EnableKeyRotation"),
    "s3": ("ListBuckets", "GetBucketTagging", "GetBucketPolicy", "CreateBucket", "PutPublicAccessBlock", "PutBucketEncryption", "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketTagging"),
    # Machine identity (identity.py): the trust anchor and profile setup makes, and their undo.
    "rolesanywhere": ("ListTrustAnchors", "CreateTrustAnchor", "UpdateTrustAnchor", "DisableTrustAnchor",
                      "DeleteTrustAnchor", "ListProfiles", "CreateProfile", "UpdateProfile", "DeleteProfile"),
}
NEW_KEY = "<new-key-id>"
# Machine identity: filled in by apply from what an earlier step of the same plan made.
NEW_TRUST_ANCHOR = "<new-trust-anchor-arn>"
NEW_PROFILE = "<new-profile-arn>"
NEW_CA = "<new-machine-ca-certificate>"
LOCAL = "local"     # a step made on this machine, not an AWS call
SERVICE_RA = "rolesanywhere"
POLICY_NAME = "tidewater-buckets"
IAM_REGION = "us-east-1"   # IAM is global; its endpoint lives here
REPLICATION_SERVICES = ("s3.amazonaws.com", "batchoperations.s3.amazonaws.com")
REPLICATION_POLICY_NAME = "tidewater-s3-replication"
# AWS's managed policies for backing up and restoring S3 buckets with AWS Backup.
BACKUP_POLICIES = ("arn:aws:iam::aws:policy/AWSBackupServiceRolePolicyForS3Backup",
                   "arn:aws:iam::aws:policy/AWSBackupServiceRolePolicyForS3Restore")

# The IAM action behind each S3 operation the tool may make (aws.ALLOWED). A test keeps them in step.
IAM_ACTION = {
    "ListDirectoryBuckets": "s3express:ListAllMyDirectoryBuckets",
    "ListBuckets": "s3:ListAllMyBuckets", "GetBucketLocation": "s3:GetBucketLocation",
    "GetBucketTagging": "s3:GetBucketTagging", "GetPublicAccessBlock": "s3:GetBucketPublicAccessBlock",
    "GetBucketOwnershipControls": "s3:GetBucketOwnershipControls", "GetBucketAcl": "s3:GetBucketAcl",
    "GetBucketRequestPayment": "s3:GetBucketRequestPayment",
    "GetBucketAccelerateConfiguration": "s3:GetAccelerateConfiguration",
    "GetBucketEncryption": "s3:GetEncryptionConfiguration", "GetBucketVersioning": "s3:GetBucketVersioning",
    "GetBucketLifecycleConfiguration": "s3:GetLifecycleConfiguration", "GetBucketPolicy": "s3:GetBucketPolicy",
    "GetBucketLogging": "s3:GetBucketLogging", "ListObjectVersions": "s3:ListBucketVersions",
    "ListMultipartUploads": "s3:ListBucketMultipartUploads",
    "CreateBucket": "s3:CreateBucket", "PutPublicAccessBlock": "s3:PutBucketPublicAccessBlock",
    "PutBucketOwnershipControls": "s3:PutBucketOwnershipControls",
    "PutBucketEncryption": "s3:PutEncryptionConfiguration", "PutBucketVersioning": "s3:PutBucketVersioning",
    "PutBucketLifecycleConfiguration": "s3:PutLifecycleConfiguration", "PutBucketPolicy": "s3:PutBucketPolicy",
    "PutBucketTagging": "s3:PutBucketTagging", "PutBucketLogging": "s3:PutBucketLogging",
    "DeleteBucket": "s3:DeleteBucket",
    "GetObjectLockConfiguration": "s3:GetBucketObjectLockConfiguration",
    "PutObjectLockConfiguration": "s3:PutBucketObjectLockConfiguration",
    "GetBucketNotificationConfiguration": "s3:GetBucketNotification",
    "PutBucketNotificationConfiguration": "s3:PutBucketNotification",
    # S3 uses one permission for writing and for removing a replication configuration.
    "GetBucketReplication": "s3:GetReplicationConfiguration", "PutBucketReplication": "s3:PutReplicationConfiguration",
    "DeleteBucketReplication": "s3:PutReplicationConfiguration",
    # S3 uses one permission for writing and for removing a CORS configuration.
    "GetBucketCors": "s3:GetBucketCORS", "PutBucketCors": "s3:PutBucketCORS", "DeleteBucketCors": "s3:PutBucketCORS",
    # Archive tiers and inventory: one permission each for reading, and for writing and removing.
    "ListBucketIntelligentTieringConfigurations": "s3:GetIntelligentTieringConfiguration",
    "PutBucketIntelligentTieringConfiguration": "s3:PutIntelligentTieringConfiguration",
    "DeleteBucketIntelligentTieringConfiguration": "s3:PutIntelligentTieringConfiguration",
    "ListBucketInventoryConfigurations": "s3:GetInventoryConfiguration",
    "PutBucketInventoryConfiguration": "s3:PutInventoryConfiguration",
    "DeleteBucketInventoryConfiguration": "s3:PutInventoryConfiguration",
    # S3 uses one permission for writing and for removing a metrics configuration.
    "GetBucketMetricsConfiguration": "s3:GetMetricsConfiguration",
    "PutBucketMetricsConfiguration": "s3:PutMetricsConfiguration",
    "DeleteBucketMetricsConfiguration": "s3:PutMetricsConfiguration",
}
# S3 Control's call has the same name as the bucket's, and an action of its own.
ACCOUNT_IAM_ACTION = {"GetPublicAccessBlock": "s3:GetAccountPublicAccessBlock"}
# Table buckets (tables.py): the IAM actions behind each S3 Tables and Glue call the tool may make (aws.TABLES).
# Making a bucket with encryption, a storage class and tags also needs those three put actions.
TABLES_IAM_ACTION = {
    **{op: [f"s3tables:{op}"] for op in ("ListTableBuckets", "GetTableBucket", "GetTableBucketEncryption",
                                         "GetTableBucketMaintenanceConfiguration", "GetTableBucketStorageClass",
                                         "ListNamespaces", "ListTables", "ListTagsForResource", "DeleteTableBucket",
                                         "PutTableBucketMaintenanceConfiguration", "CreateNamespace",
                                         "DeleteNamespace", "TagResource")},
    "CreateTableBucket": ["s3tables:CreateTableBucket", "s3tables:PutTableBucketEncryption",
                          "s3tables:PutTableBucketStorageClass", "s3tables:TagResource"],
    "GetCatalog": ["glue:GetCatalog"], "CreateCatalog": ["glue:CreateCatalog", "glue:PassConnection"],
    "DeleteCatalog": ["glue:DeleteCatalog"],
}
# Access Analyzer (reach.py): AWS checks the V2 calls under the older names; there are no ...V2 actions.
ANALYZER_IAM_ACTION = {"ListAnalyzers": "access-analyzer:ListAnalyzers",
                       "ListFindingsV2": "access-analyzer:ListFindings", "GetFindingV2": "access-analyzer:GetFinding"}
# Never: table data, tables themselves, or the policies that open them (tables.DATA_OPS), whatever else allows it.
TABLES_NEVER = sorted({"s3tables:GetTableData", "s3tables:PutTableData", "s3tables:PutRows", "s3tables:CreateTable", "s3tables:DeleteTable",
                       "s3tables:RenameTable", "s3tables:GetTableMetadataLocation",
                       "s3tables:UpdateTableMetadataLocation", "s3tables:PutTableMaintenanceConfiguration",
                       "s3tables:PutTablePolicy", "s3tables:PutTableBucketPolicy", "s3tables:DeleteTableBucketPolicy"})


def _tables_statements(account: str) -> list[dict[str, Any]]:
    """Table buckets: their settings, namespaces and tags (tables listed by name only), and the one Glue catalog of
    the analytics services integration. Not limited by the ManagedBy tag (S3 Tables' support for tag conditions is to
    be tried in the live test); the tool itself changes only table buckets it made (tables.py).
    Table buckets are limited to the role's own account by AWS's general key: S3 Tables has none of its own
    (_bucket_statements says why ...IfExists). The Glue statements name the account in the resource: the tool asks for the
    catalog of its own account only (tables.CATALOG, without an account), never one another account shares."""
    actions = sorted({a for ops in TABLES_IAM_ACTION.values() for a in ops
                      if a.startswith("s3tables:") and a != "s3tables:ListTableBuckets"})
    return [
        {"Sid": "TableBuckets", "Effect": "Allow", "Action": actions,
         "Resource": ["arn:aws:s3tables:*:*:bucket/*", "arn:aws:s3tables:*:*:bucket/*/table/*"],
         "Condition": {"StringEqualsIfExists": {"aws:ResourceAccount": account}}},
        {"Sid": "TablesAnalyticsCatalog", "Effect": "Allow",
         "Action": ["glue:CreateCatalog", "glue:DeleteCatalog", "glue:GetCatalog"],
         "Resource": [f"arn:aws:glue:*:{account}:catalog", f"arn:aws:glue:*:{account}:catalog/s3tablescatalog",
                      f"arn:aws:glue:*:{account}:catalog/s3tablescatalog/*"]},
        {"Sid": "TablesAnalyticsConnection", "Effect": "Allow", "Action": ["glue:PassConnection"],
         "Resource": f"arn:aws:glue:*:{account}:connection/aws:s3tables"},
        {"Sid": "NeverTableData", "Effect": "Deny", "Action": TABLES_NEVER, "Resource": "*"},
    ]


# Never allowed to the role, whatever else a policy in the account says. A high-speed bucket has no action for each file:
# who may open a session has them all, so the session itself is refused (nothing the role does needs one: express.py).
DENIED = ["s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*", "s3:RestoreObject", "s3:PutBucketAcl",
          "s3:PutObjectAcl", "s3:DeleteBucketPolicy", "s3express:CreateSession"]


class SetupAccess(KitAwsAccess):
    """The person's own sign-in, limited to the setup calls."""

    def __init__(self, profile: str | None = None, **kwargs: Any) -> None:
        super().__init__(profile, None, allow=SETUP_ALLOWED, session_name="tidewater-buckets-setup", **kwargs)

    def _new_session(self, **kwargs: Any) -> Any:
        from . import door as DOOR
        if self._factory is not None:
            return careful_session(super()._new_session(**kwargs))
        DOOR.check_off()        # off for now: not with someone's own sign-in either (paused.py)
        return DOOR.guard_session(careful_session(super()._new_session(**kwargs)))


@dataclass(frozen=True)
class SetupCall(Call):
    """One call of a setup plan. It has a region of its own, as setup works in several."""

    region: str = IAM_REGION

    def to_dict(self) -> dict[str, Any]:
        """The call with its region, whole."""
        return {**super().to_dict(), "region": self.region}

    def shown(self) -> dict[str, Any]:
        """The call as plans show it, with its region."""
        return {**super().shown(), "region": self.region}


@dataclass
class SetupPlan:
    """What setup would make, what is there already and what it will not touch. apply_setup makes its calls."""

    account_id: str
    calls: list[SetupCall] = field(default_factory=list)
    already: list[str] = field(default_factory=list)       # what is there and right
    refused: list[str] = field(default_factory=list)       # what it will not touch, and why
    settings_lines: dict[str, Any] = field(default_factory=dict)
    # The live role against what this version needs (read only; None when planned offline): {exists, adds, drops}, and
    # "unsure": true when setup cannot tell whose role it is and left its permissions alone.
    role_check: dict[str, Any] | None = None
    # What to do once the settings lines are added (the role's permissions follow the settings).
    then: list[str] = field(default_factory=list)
    # Machine identity: this machine's name, and the other machines that sign in as the same role (left alone).
    machine: str = ""
    others: list[str] = field(default_factory=list)
    # The refusals that leave out something the person asked for (each is in refused too).
    blocked: list[str] = field(default_factory=list)
    # Each role's trust as this plan read it, by the role's name. The call that writes a trust writes all of it, so apply
    # looks at that role once more first: a computer added meanwhile is never cut off.
    trust_read: dict[str, Any] = field(default_factory=dict)
    # The same for a log bucket that is there: {bucket: its policy as this plan read it}. A rule added meanwhile is never lost.
    policies_read: dict[str, Any] = field(default_factory=dict)

    def block(self, why: str) -> None:
        """Something asked for cannot be done: with one of these, apply makes no call at all."""
        self.refused.append(why)
        self.blocked.append(why)

    def to_dict(self) -> dict[str, Any]:
        """The plan for JSON answers; the role check and the next steps only when there are any."""
        return {"account_id": self.account_id, "calls": [c.shown() for c in self.calls], "already": self.already,
                "refused": self.refused, "settings": self.settings_lines,
                **({"role_check": self.role_check} if self.role_check is not None else {}),
                **({"then": self.then} if self.then else {})}


# ------------------------------------------------------------ what the role may do

# Actions the role gets only on the buckets it manages, named one by one (request metrics cost money,
# so they are never allowed on a bucket of the same account that someone else runs). setup lists the
# managed buckets it finds; a bucket made after the last setup run needs setup again for these.
MANAGED_ONLY = frozenset({"s3:PutMetricsConfiguration"})
# The AWS Backup calls the role may make only with the tool's ManagedBy tag: on the new plan, and on the plan that is there.
BACKUP_MAKES = ("CreateBackupPlan",)
BACKUP_CHANGES = ("UpdateBackupPlan", "DeleteBackupPlan", "DeleteBackupSelection")
# IAM refuses a role whose inline policies are longer than this together, white space not counted. The list of managed
# buckets is cut to what fits, with some room kept for a small policy someone added to the role by hand.
ROLE_POLICY_MAX = 10_240
ROLE_POLICY_ROOM = 240

# The role of the setup file (connect/tpl.py) only. The file is one fixed text: it cannot name buckets, nobody runs
# setup again after it, and the Owner list can be switched on long after the role was made. So its role holds these
# always:
# - request numbers on or off, on any bucket of the stack's own account (the condition: never another account's bucket,
#   also when that account lets this role in). The tool still does it only for a bucket it manages (change.plan_metrics,
#   and apply asks again), after the price was shown and confirmed.
# - the four reads of the Owner list, on the narrowest resources AWS takes for them (its Service Authorization
#   Reference, read 2026-12-23): the store in any account (a member account's store belongs to its organisation's
#   main account, and its id is not known when the file is written), and every user or every group, the only form
#   the list calls take. sso:ListInstances takes no resource at all, so "*".
#   Who is in a group: AWS also checks that call on the store's own records of who is in which group. Their name in
#   an ARN is a word this open tool's code never holds (tests/test_standalone.py), so the statement names everything
#   kept in a store instead, which is the users, the groups and those records: one step wider than AWS's narrowest.
_STORE = "arn:aws:identitystore::*:identitystore/*"
_USERS, _GROUPS, _KEPT_IN_A_STORE = (f"arn:aws:identitystore:::{kind}" for kind in ("user/*", "group/*", "*"))
SETUP_FILE_ONLY = (
    {"Sid": "FindOwnerDirectory", "Effect": "Allow", "Resource": "*", "Action": ["sso:ListInstances"]},
    {"Sid": "ReadOwnerDirectory", "Effect": "Allow", "Resource": [_STORE, _GROUPS, _USERS],
     "Action": ["identitystore:ListGroups", "identitystore:ListUsers"]},
    {"Sid": "ReadGroupMembers", "Effect": "Allow", "Resource": [_STORE, _KEPT_IN_A_STORE],
     "Action": ["identitystore:ListGroupMemberships"]},
)
THE_ACCOUNT = "THE-ACCOUNT"      # stands for the stack's account in the forms below
REQUEST_NUMBERS_ANY_BUCKET = {"Sid": "RequestNumbersAnyBucket", "Effect": "Allow", "Action": sorted(MANAGED_ONLY),
                              "Resource": "arn:aws:s3:::*",
                              "Condition": {"StringEquals": {"s3:ResourceAccount": THE_ACCOUNT}}}

# The ordinary bucket settings, for both roles (the setup file's and setup's own): only on buckets of the role's own account,
# so never on another account's bucket, also when that account lets this role in. AWS's Service
# Authorization Reference (read 2026-12-23) names s3:ResourceAccount for every one of these actions. It names it for
# s3:ListAllMyBuckets and s3:CreateJob too, which are asked on no bucket, so it does not say that AWS sends the key while
# there is no bucket yet. If it does not, an Allow that asks for it fails, and no bucket could be made. So:
# - s3:CreateBucket has no limit. It needs none: a bucket it makes is always this account's own.
# - What AWS also checks inside CreateBucket (its API page: ACLs off, which every new bucket asks for, and object lock,
#   which needs two), and GetBucketLocation, which asks whether a name is free, are allowed when the bucket is this
#   account's or when AWS names no owner (...IfExists). A bucket that is there always has an owner.
# Access points, Express buckets and table buckets (role_policy, _tables_statements) have the same limit.
# The Reference (read 2026-12-24) names s3:ResourceAccount for each access point
# action and s3express:ResourceAccount for each Express one; for S3 Tables it names no such key, but IAM's page of global
# keys says aws:ResourceAccount is sent for all actions but a few, none of them S3 Tables'. ...IfExists where a statement
# also makes the thing or asks whether it is there; plain where the ManagedBy tag must be on it already.
BEFORE_THE_BUCKET = frozenset({"s3:GetBucketLocation", "s3:PutBucketObjectLockConfiguration",
                               "s3:PutBucketOwnershipControls", "s3:PutBucketVersioning"})


def _bucket_statements(actions: Iterable[str], account: str) -> list[dict[str, Any]]:
    """The statements that make, read, change and delete ordinary buckets, in this account only."""
    limited = sorted(set(actions) - BEFORE_THE_BUCKET - {"s3:CreateBucket"})
    mine = {"s3:ResourceAccount": account}
    return [{"Sid": "MakeAndCheckBuckets", "Effect": "Allow", "Action": limited, "Resource": "arn:aws:s3:::*",
             "Condition": {"StringEquals": mine}},
            {"Sid": "MakeBuckets", "Effect": "Allow", "Action": ["s3:CreateBucket"], "Resource": "arn:aws:s3:::*"},
            {"Sid": "BeforeTheBucketIsThere", "Effect": "Allow", "Action": sorted(BEFORE_THE_BUCKET),
             "Resource": "arn:aws:s3:::*", "Condition": {"StringEqualsIfExists": mine}}]


# The optional monthly budget (budget.py): in no role made now, as reading the budget is another tool's. Some earlier setup
# files gave their role this one read. A role that has it keeps it: setup writes it back, never adds it. Apart from the four statements
# above on purpose: a role is known as the file's with it and without it.
def _read_budget(account: str) -> dict[str, Any]:
    return {"Sid": "ReadTidewaterBudget", "Effect": "Allow", "Action": ["budgets:ViewBudget"],
            "Resource": f"arn:aws:budgets::{account}:budget/tidewater-*"}


def _reads_budget(live: Any, account: str) -> bool:
    """Whether the live role has the budget statement an earlier setup file gave it, under any name."""
    want = _as_iam_reads(_nameless(_read_budget(account)))
    return any(_as_iam_reads(_nameless(st)) == want for st in _statements(live))


# Every form the four statements had before today's, oldest first, each written out in full (never by the names above:
# they change). A role with all four of one of them was made by the setup file too, and setup writes it as today's form.
# CHANGING ONE OF THE FOUR? Put the form as it was at the end of this list first; tests/test_setup_keeps_file_role.py
# fails until it is here.
SETUP_FILE_EARLIER = (
    # Request numbers without the account condition.
    ({"Sid": "RequestNumbersAnyBucket", "Effect": "Allow", "Action": ["s3:PutMetricsConfiguration"],
      "Resource": "arn:aws:s3:::*"},
     {"Sid": "FindOwnerDirectory", "Effect": "Allow", "Resource": "*", "Action": ["sso:ListInstances"]},
     {"Sid": "ReadOwnerDirectory", "Effect": "Allow",
      "Resource": ["arn:aws:identitystore::*:identitystore/*", "arn:aws:identitystore:::group/*",
                   "arn:aws:identitystore:::user/*"],
      "Action": ["identitystore:ListGroups", "identitystore:ListUsers"]},
     {"Sid": "ReadGroupMembers", "Effect": "Allow",
      "Resource": ["arn:aws:identitystore::*:identitystore/*", "arn:aws:identitystore:::*"],
      "Action": ["identitystore:ListGroupMemberships"]}),
)


def setup_file_forms(account: str) -> list[list[dict[str, Any]]]:
    """The four statements as the setup file writes them in this account: today's form first, then the earlier ones."""
    forms = [(REQUEST_NUMBERS_ANY_BUCKET, *SETUP_FILE_ONLY), *reversed(SETUP_FILE_EARLIER)]
    return [json.loads(json.dumps(form).replace(THE_ACCOUNT, account)) for form in forms]


# The Sids no role but the setup file's has (the other two are also the names of setup's own Owner list statements).
_FILE_ONLY_SIDS = frozenset({"FindOwnerDirectory", "RequestNumbersAnyBucket"})
# Said by tw-s3 setup on a role the setup file made.
FILE_ROLE_KEPT = ("role {name}: the setup file made this role. Setup keeps the permissions that only that file gives: switching "
                  "request numbers on or off on any bucket, and the four read permissions for the Owner list (Identity Center)")
# Added to it on a role that has the budget statement of an earlier setup file.
FILE_ROLE_BUDGET = ". It also keeps the permission to read budgets whose names start with tidewater-, from an earlier setup file"
# Said when setup was asked to make a plan it cannot finish.
WOULD_STOP = ("Dry run: nothing was changed. With --apply, setup would stop here and change nothing until you fix "
              "what is listed under “Will not touch”.")
NOBODY_NAMED = ("Tidewater doesn't know who may use S3's role. Put your own role or user in the setting role_trusted, then run "
                "setup again.")
FILE_ROLE_UNSURE = ("role {name}: setup cannot tell whether the setup file made this role. The role has only some of the "
                    "permissions that file gives, or has them under other names ({found}). Setup leaves the role’s "
                    "permissions exactly as they are. To go on, either update the CloudFormation stack with the "
                    "current setup file, or remove those statements from the role’s policy {policy} in the IAM console. "
                    "Then run setup again.")


def _as_iam_reads(st: Any) -> Any:
    """One statement with what IAM does not tell apart made the same: the order and case of action names, the order
    of resources, one value or a list of one."""
    if not isinstance(st, dict):
        return st
    out = dict(st)
    for key, fold in (("Action", str.lower), ("Resource", str)):
        values = out.get(key)
        if isinstance(values, str) or (isinstance(values, list) and all(isinstance(v, str) for v in values)):
            out[key] = sorted({fold(v) for v in ([values] if isinstance(values, str) else values)})
    return canonical(out)


class FileStatements(NamedTuple):
    """The Sids of the setup file's four statements in a live role: there exactly as the file writes them, there under
    another name, and missing or changed."""
    there: list[str]
    renamed: list[str]
    changed: list[str]

    @property
    def the_files(self) -> bool:
        """Whether the setup file made the role: its statements are there and none was changed."""
        return bool(self.there) and not self.renamed and not self.changed

    @property
    def unsure(self) -> bool:
        """Whether some statements look like the file's but were renamed or changed, so nobody can tell whose role it is."""
        return bool(self.renamed or self.changed)


def setup_file_statements(live: Any, account: str) -> FileStatements:
    """How tw-s3 setup tells that the setup file made a role: by the role's own permissions as they are in AWS now,
    and by nothing kept on this computer (another computer, or a person, may have written the role since).
    live: the role's inline policy (a dict, JSON text or IAM's encoded text; None when there is none).
    All four there, in today's form or one earlier form (SETUP_FILE_EARLIER): the file's role. No sign of the file (none
    of the four, not under another name either, and no Sid only the file writes): not the file's role, or one with
    nothing to lose. Anything else: it cannot be told, and setup stops, so that it never takes one of them away."""
    statements = _statements(live)
    have = [_as_iam_reads(st) for st in statements]
    bare = [_as_iam_reads(_nameless(st)) for st in statements]
    sids = {st["Sid"] for st in statements if isinstance(st, dict) and isinstance(st.get("Sid"), str)}
    found = []
    for four in setup_file_forms(account):
        there = sorted(st["Sid"] for st in four if _as_iam_reads(st) in have)
        renamed = sorted(st["Sid"] for st in four if st["Sid"] not in there and _as_iam_reads(_nameless(st)) in bare)
        found.append(FileStatements(there, renamed, sorted({st["Sid"] for st in four} - {*there, *renamed})))
    best = max(found, key=lambda f: (len(f.there), len(f.renamed)))      # the first of equals: the newest form
    if not any(f.there or f.renamed for f in found) and not (sids & _FILE_ONLY_SIDS):
        return FileStatements([], [], [])
    return best


def _nameless(st: Any) -> Any:
    return {k: v for k, v in st.items() if k != "Sid"} if isinstance(st, dict) else st


def role_policy(settings=None, managed: tuple[str, ...] | list[str] = (), *, setup_file: bool = False,
                account: str = "", budget: bool = False) -> dict[str, Any]:
    """managed: names of the buckets this tool manages (setup finds them by their ManagedBy tag).
    setup_file: the role the setup file makes (see SETUP_FILE_ONLY); everything else is the same role.
    budget: with setup_file, for a role that already has the budget statement of an earlier setup file (_reads_budget).
    account: the account the role is in, which its bucket statements are limited to (default: the settings' account_id, else the
    stand-in every plan made without a sign-in has, which apply_setup fills in)."""
    account = account or (settings.account_id if settings else "") or ACCOUNT_PLACEHOLDER
    request_numbers, *owner_reads = setup_file_forms(account)[0]
    bucket_actions = sorted({IAM_ACTION[op] for op in TOOL_ALLOWED["s3"]} - {"s3:ListAllMyBuckets", "s3express:ListAllMyDirectoryBuckets"} - MANAGED_ONLY)
    only_managed = ([request_numbers] if setup_file else
                    [{"Sid": "ManagedBucketsOnly", "Effect": "Allow", "Action": sorted(MANAGED_ONLY),
                      "Resource": [f"arn:aws:s3:::{b}" for b in sorted(managed)]}] if managed else [])
    permissions = []
    for key in (settings.kms_keys.values() if settings else ()):
        scope = {"Resource": key}
        if ":alias/" in key:
            arn, alias = key.split(":alias/")
            scope = {"Resource": arn + ":key/*", "Condition": {"ForAnyValue:StringEquals": {
                "kms:ResourceAliases": "alias/" + alias}}}
        permissions.append({"Effect": "Allow", "Action": ["kms:DescribeKey", "kms:ListGrants", "kms:RevokeGrant"], **scope})
        permissions.append({"Effect": "Allow", **scope, "Action": ["kms:CreateGrant"], "Condition": {
            **scope.get("Condition", {}), "StringEquals": {"kms:GrantConstraintType": "EncryptionContextSubset"},
            "ForAllValues:StringEquals": {"kms:GrantOperations": ["Decrypt", "GenerateDataKey"]}}})
        # Access card, people on a bucket with this key: one statement each in the key's policy (grants.py
        # key_statement). Never with the lockout safety check switched off.
        # (A Deny on bypass = true, not an Allow on false: a call that leaves the parameter out has no such key.)
        permissions.append({"Effect": "Allow", **scope, "Action": ["kms:GetKeyPolicy", "kms:PutKeyPolicy"]})
        permissions.append({"Effect": "Deny", "Resource": scope["Resource"], "Action": ["kms:PutKeyPolicy"],
                            "Condition": {"Bool": {"kms:BypassPolicyLockoutSafetyCheck": "true"}}})
    if setup_file:
        permissions += [*owner_reads, *([_read_budget(account)] if budget else [])]
    elif settings is not None and settings.owner_directory == "identity-center":
        # Owner list (directory.py): names of Identity Center users and groups, read only. These
        # calls take no narrower resource that works for every store, so "*" (they read nothing else).
        permissions.append({"Sid": "ReadOwnerDirectory", "Effect": "Allow", "Resource": "*",
                            "Action": ["identitystore:ListGroups", "identitystore:ListUsers", "sso:ListInstances"]})
        # Access card: who is in a group, read when a group is picked (one grant per person).
        permissions.append({"Sid": "ReadGroupMembers", "Effect": "Allow", "Resource": "*",
                            "Action": ["identitystore:ListGroupMemberships"]})
    return {"Version": "2012-10-17", "Statement": [
        *permissions,
        # New access point: the region's private networks (VPCs) to pick from, names and ids only.
        # Read only; DescribeVpcs takes no narrower resource.
        {"Sid": "ListVpcs", "Effect": "Allow", "Resource": "*", "Action": ["ec2:DescribeVpcs"]},
        # The names of the account's roles and users, always (not only with Identity Center on): the Who
        # search of Give access, and the sign-in roles of Settings > S3 > Groups. Read only; neither call takes a
        # narrower resource.
        {"Sid": "ListRolesAndUsers", "Effect": "Allow", "Resource": "*", "Action": ["iam:ListRoles", "iam:ListUsers"]},
        # Who can open a bucket (who_read.py): everyone's permissions, AWS's own second answer, and the rules of every
        # key of the account. All read only. The first call takes no narrower resource; the keys are held to this account.
        {"Sid": "ReadPermissions", "Effect": "Allow", "Resource": "*",
         "Action": ["iam:GetAccountAuthorizationDetails", "iam:SimulatePrincipalPolicy"]},
        {"Sid": "ReadKeyRules", "Effect": "Allow", "Resource": f"arn:aws:kms:*:{account}:key/*",
         "Action": ["kms:DescribeKey", "kms:GetKeyPolicy", "kms:ListGrants"]},
        {"Sid": "DirectoryTags", "Effect": "Allow", "Resource": "arn:aws:s3express:*:*:bucket/*--x-s3",
         "Action": ["s3express:ListTagsForResource"],
         "Condition": {"StringEqualsIfExists": {"s3express:ResourceAccount": account}}},
        # The settings of every high-speed bucket, also one Tidewater did not make: these three reads, so without
        # the tag. What changes a bucket stays behind it, in ManagedDirectoryBuckets.
        {"Sid": "ReadDirectoryBuckets", "Effect": "Allow", "Resource": "arn:aws:s3express:*:*:bucket/*--x-s3",
         "Action": ["s3express:GetBucketPolicy", "s3express:GetEncryptionConfiguration", "s3express:GetLifecycleConfiguration"],
         "Condition": {"StringEqualsIfExists": {"s3express:ResourceAccount": account}}},
        {"Sid": "CreateDirectoryBucket", "Effect": "Allow", "Resource": "arn:aws:s3express:*:*:bucket/*--x-s3",
         "Action": ["s3express:CreateBucket", "s3express:TagResource"],
         "Condition": {"StringEquals": {"aws:RequestTag/ManagedBy": MARK.in_rules(settings or Settings())},
                       "StringEqualsIfExists": {"s3express:ResourceAccount": account}}},
        {"Sid": "ManagedDirectoryBuckets", "Effect": "Allow", "Resource": "arn:aws:s3express:*:*:bucket/*--x-s3",
         "Action": ["s3express:" + op for op in ("PutBucketPolicy", "PutEncryptionConfiguration", "PutLifecycleConfiguration", "DeleteBucket")],
         "Condition": {"StringEquals": {"aws:ResourceTag/ManagedBy": MARK.in_rules(settings or Settings()),
                                        "s3express:ResourceAccount": account}}},
        # Reads on any resource, in one statement: the role's length is limited, and what is saved here leaves room for names
        # of managed buckets (managed_that_fit). Each is a list or a look-up that changes nothing:
        {"Sid": "LookUps", "Effect": "Allow", "Resource": "*", "Action": [
            "s3:ListAllMyBuckets", "s3express:ListAllMyDirectoryBuckets", "s3tables:ListTableBuckets",
            # Whether the destination of an event notification is there (events.check_target). In other accounts too: the setting
            # event_accounts can name one long after the role was made.
            "sqs:GetQueueUrl", "sns:GetTopicAttributes", "lambda:GetFunctionConcurrency", "events:DescribeRule",
            # Who can reach a bucket (tw-s3 who): read findings only; analyzers are made by people, not the tool. AWS has no
            # way to allow only the findings about buckets.
            *sorted(ANALYZER_IAM_ACTION[op] for op in TOOL_ALLOWED["accessanalyzer"]),
            # Why a bucket is or is not public (public_why.py): the account's own block. It has no narrower resource.
            *sorted(ACCOUNT_IAM_ACTION[op] for op in ACCOUNT_BLOCK),
            # Changes made outside the tool (outside.py). AWS takes no resource for it and has no condition key of its own.
            "cloudtrail:LookupEvents"]},
        # One AWS Backup plan per bucket with backups on; plan IDs are made by AWS, so not known here. A plan is made with the
        # ManagedBy tag, and only a plan that has it can be changed or deleted: never one somebody else made. AWS's Service
        # Authorization Reference (read 2026-12-26) names both tag keys for these actions. CreateBackupSelection has no limit
        # yet: it comes right after CreateBackupPlan, and AWS does not say that the new plan's tag counts at once.
        {"Sid": "BucketBackupPlans", "Effect": "Allow", "Resource": "*",
         "Action": sorted(f"backup:{op}" for op in TOOL_ALLOWED["backup"] if op not in (*BACKUP_MAKES, *BACKUP_CHANGES))},
        {"Sid": "MakeBackupPlans", "Effect": "Allow", "Resource": "*",
         "Action": [*(f"backup:{op}" for op in BACKUP_MAKES), "backup:TagResource"],
         "Condition": {"StringEquals": {"aws:RequestTag/ManagedBy": MARK.in_rules(settings or Settings())}}},
        {"Sid": "ChangeOwnBackupPlans", "Effect": "Allow", "Resource": "*", "Action": [f"backup:{op}" for op in BACKUP_CHANGES],
         "Condition": {"StringEquals": {"aws:ResourceTag/ManagedBy": MARK.in_rules(settings or Settings())}}},
        {"Sid": "PassBackupRole", "Effect": "Allow", "Action": ["iam:PassRole"],
         "Resource": f"arn:aws:iam::*:role/{settings.backup_role_name if settings else Settings().backup_role_name}",
         "Condition": {"StringEquals": {"iam:PassedToService": "backup.amazonaws.com"}}},
        # S3 copies with the replication role; the tool may only hand it to S3, and start the
        # one-time Batch Replication job (job IDs are made by AWS, so not known here).
        {"Sid": "PassReplicationRole", "Effect": "Allow", "Action": ["iam:PassRole"],
         "Resource": f"arn:aws:iam::*:role/{(settings or Settings()).replication_role_name}",
         "Condition": {"StringEquals": {"iam:PassedToService": list(REPLICATION_SERVICES)}}},
        # The bucket page says when that role is gone or S3 may not use it (replication_health.py): this one role only.
        {"Sid": "LookAtReplicationRole", "Effect": "Allow", "Action": ["iam:GetRole"],
         "Resource": f"arn:aws:iam::*:role/{(settings or Settings()).replication_role_name}"},
        {"Sid": "BatchReplicationJobs", "Effect": "Allow", "Resource": "*",
         "Action": sorted(f"s3:{op}" for op in TOOL_ALLOWED["s3control"] if op not in LENS + ACCESS_POINTS + ACCOUNT_BLOCK)},
        # Access points: the account's points and their policies and records. Listing takes no narrower resource;
        # the rest only on access points (the tool itself never changes a point it did not make).
        {"Sid": "ListAccessPoints", "Effect": "Allow", "Resource": "*",
         "Action": ["s3:ListAccessPoints", "s3:ListMultiRegionAccessPoints"]},
        {"Sid": "ManageAccessPoints", "Effect": "Allow", "Resource": "arn:aws:s3:*:*:accesspoint/*",
         "Action": sorted(f"s3:{op}" for op in ACCESS_POINTS if not op.startswith("List"))
         + ["s3:ListTagsForResource"],
         "Condition": {"StringEqualsIfExists": {"s3:ResourceAccount": account}}},
        # Hidden cost (lens.py): only this tool's free Storage Lens configuration.
        {"Sid": "FreeStorageLensReport", "Effect": "Allow", "Action": sorted(f"s3:{op}" for op in LENS),
         "Resource": f"arn:aws:s3:*:*:storage-lens/{LENS_ID}"},
        *_report_reads(settings),
        *_bucket_statements(bucket_actions, account),
        *only_managed,
        # GetMetricData cannot be limited to some metrics; it reads numbers only, never data.
        {"Sid": "ReadStorageNumbers", "Effect": "Allow", "Action": ["cloudwatch:GetMetricData"], "Resource": "*"},
        *_scan_permissions(settings),
        *_never_objects(settings),
        *_tables_statements(account),
    ]}


def managed_that_fit(settings, managed: list[str], account: str) -> list[str]:
    """The first of the managed buckets, by name, that setup's own role can name and still be taken by IAM."""
    fit = sorted(managed)
    over = policy_size.size(role_policy(settings, fit, account=account)) - (ROLE_POLICY_MAX - ROLE_POLICY_ROOM)
    while over > 0 and fit:
        over -= len(f'"arn:aws:s3:::{fit.pop()}",')
    return fit


def _report_folders(settings) -> list[str]:
    """The Storage Lens report folder in the default region's access-log bucket (any account: the role's policy is
    written before the account is known everywhere), as an object ARN pattern."""
    if settings is None:
        return []
    log = settings.access_log_buckets.get(lens_region(settings))
    return [f"arn:aws:s3:::{log}/{settings.storage_lens_prefix}/StorageLens/*"] if log else []


def _log_folders(settings) -> list[str]:
    """The access-log folders (s3/ in each region's access-log bucket) the Forgotten pass reads (forgotten.py), as
    object ARN patterns; none when access_log_reads is off."""
    if settings is None or not settings.access_log_reads:
        return []
    return [f"arn:aws:s3:::{log}/{FORGOTTEN.LOG_ROOT}*" for log in sorted(set(settings.access_log_buckets.values()))]


def _inventory_manifests(settings) -> list[str]:
    """The manifests of this tool's inventory reports in each region's access-log bucket (inventory_health.py), as object
    ARN patterns. Never the lists beside them, which hold the names of files."""
    if settings is None:
        return []
    return [f"arn:aws:s3:::{log}/{settings.inventory_prefix}/*/{INVENTORY_ID}/*/manifest.json"
            for log in sorted(set(settings.access_log_buckets.values()))]


def _report_reads(settings) -> list[dict[str, Any]]:
    """The only object reads the role has: Storage Lens's daily report, the access logs under s3/ for the
    Forgotten tile's last-read dates (counts and dates only kept) and the manifests of the
    inventory reports (is the report there and whole), nothing else."""
    out: list[dict[str, Any]] = []
    folders = _report_folders(settings)
    if folders:
        log = settings.access_log_buckets[lens_region(settings)]
        out += [{"Sid": "ReadStorageLensReport", "Effect": "Allow", "Action": ["s3:GetObject"], "Resource": folders},
                {"Sid": "ListStorageLensReport", "Effect": "Allow", "Action": ["s3:ListBucket"],
                 "Resource": f"arn:aws:s3:::{log}",
                 "Condition": {"StringLike": {"s3:prefix": f"{settings.storage_lens_prefix}/StorageLens/*"}}}]
    logs = _log_folders(settings)
    if logs:
        out += [{"Sid": "ReadAccessLogs", "Effect": "Allow", "Action": ["s3:GetObject"], "Resource": logs},
                {"Sid": "ListAccessLogs", "Effect": "Allow", "Action": ["s3:ListBucket"],
                 "Resource": [f"arn:aws:s3:::{b}" for b in sorted(set(settings.access_log_buckets.values()))],
                 "Condition": {"StringLike": {"s3:prefix": f"{FORGOTTEN.LOG_ROOT}*"}}}]
    manifests = _inventory_manifests(settings)
    if manifests:
        out += [{"Sid": "ReadInventoryManifests", "Effect": "Allow", "Action": ["s3:GetObject"], "Resource": manifests},
                {"Sid": "ListInventoryReports", "Effect": "Allow", "Action": ["s3:ListBucket"],
                 "Resource": [f"arn:aws:s3:::{b}" for b in sorted(set(settings.access_log_buckets.values()))],
                 "Condition": {"StringLike": {"s3:prefix": f"{settings.inventory_prefix}/*"}}}]
    return out


def _never_objects(settings) -> list[dict[str, Any]]:
    """Never objects or ACLs. Reading Storage Lens's report folder, the access logs' s3/ folders and the inventory
    reports' manifests are the only exceptions, for GetObject alone."""
    folders = _report_folders(settings) + _log_folders(settings) + _inventory_manifests(settings)
    if not folders:
        return [{"Sid": "NeverObjectsOrAcls", "Effect": "Deny", "Action": DENIED, "Resource": "*"}]
    reads = [a for a in DENIED if a.startswith("s3:GetObject")]
    return [{"Sid": "NeverObjectsOrAcls", "Effect": "Deny", "Action": [a for a in DENIED if a not in reads],
             "Resource": "*"},
            {"Sid": "NeverReadObjects", "Effect": "Deny", "Action": reads, "NotResource": folders}]


def replication_trust(account_id: str) -> dict[str, Any]:
    """Who may use the replication role: S3 and S3 Batch Operations, for this account only."""
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": list(REPLICATION_SERVICES)}, "Action": "sts:AssumeRole",
         "Condition": {"StringEquals": {"aws:SourceAccount": account_id}}}]}


def replication_policy() -> dict[str, Any]:
    """What S3 may do with the replication role: copy object versions between buckets, never more.
    Buckets cannot be limited by tag here, so the trust (S3, this account) and the tool's checks
    (managed source and destination) keep it to managed buckets."""
    via_s3 = {"StringLike": {"kms:ViaService": "s3.*.amazonaws.com"}}
    return {"Version": "2012-10-17", "Statement": [
        {"Sid": "ReadSourceSettings", "Effect": "Allow", "Resource": "arn:aws:s3:::*",
         "Action": ["s3:GetReplicationConfiguration", "s3:ListBucket", "s3:PutInventoryConfiguration"]},
        {"Sid": "ReadVersionsToCopy", "Effect": "Allow", "Resource": "arn:aws:s3:::*/*",
         "Action": ["s3:GetObjectVersionForReplication", "s3:GetObjectVersionAcl", "s3:GetObjectVersionTagging",
                    "s3:GetObjectRetention", "s3:GetObjectLegalHold", "s3:InitiateReplication"]},
        {"Sid": "WriteCopies", "Effect": "Allow", "Resource": "arn:aws:s3:::*/*",
         "Action": ["s3:ReplicateObject", "s3:ReplicateDelete", "s3:ReplicateTags",
                    "s3:ObjectOwnerOverrideToBucketOwner"]},
        {"Sid": "KeysThroughS3Only", "Effect": "Allow", "Resource": "*", "Condition": via_s3,
         "Action": ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey"]},
    ]}


# Machine sign-in (IAM Roles Anywhere and the like) also needs these two in the trust. Setup never adds them,
# but keeps them when the live role already has them, so a second run does not break that sign-in.
KEPT_TRUST_ACTIONS = ("sts:SetSourceIdentity", "sts:TagSession")


def trust_policy(settings: Settings, account_id: str, keep: Iterable[str] = ()) -> dict[str, Any]:
    """Who may switch to the narrow role. `keep`: actions of KEPT_TRUST_ACTIONS to keep (others are ignored)."""
    who = list(dict.fromkeys(settings.role_trusted)) or [f"arn:aws:iam::{account_id}:root"]
    kept = [a for a in KEPT_TRUST_ACTIONS if a.lower() in {k.lower() for k in keep}]
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"AWS": who if len(who) > 1 else who[0]},
         "Action": ["sts:AssumeRole", *kept] if kept else "sts:AssumeRole"}]}


def kept_trust_actions(live: Any) -> list[str]:
    """Which of KEPT_TRUST_ACTIONS an Allow statement of the live trust (dict or IAM's encoded text) names."""
    named: set[str] = set()
    for st in _statements(live):
        if not isinstance(st, dict) or st.get("Effect") != "Allow":
            continue
        actions = st.get("Action", [])
        named |= {a.lower() for a in ([actions] if isinstance(actions, str) else actions) if isinstance(a, str)}
    return [a for a in KEPT_TRUST_ACTIONS if a.lower() in named]


def _doc(value: Any) -> Any:
    """A policy as IAM returns it (a dict, or URL-encoded JSON text) as a dict."""
    if isinstance(value, str):
        from urllib.parse import unquote
        return json.loads(unquote(value))
    return value


def _same(a: Any, b: Any) -> bool:
    return canonical(_doc(a)) == canonical(_doc(b))


def _norm(doc: Any) -> Any:
    """A policy as IAM reads it: the order and case of action names, and the order of the AWS, service or federated
    principals (one or a list of one), do not count."""
    def one_or_sorted(values: list[Any]) -> Any:
        return values[0] if len(values) == 1 else sorted(values, key=lambda v: json.dumps(canonical(v)))
    if not isinstance(doc, dict) or not isinstance(doc.get("Statement"), list):
        return doc
    out = []
    for st in doc["Statement"]:
        if isinstance(st, dict):
            for key in ("Action", "NotAction"):
                if key in st:
                    actions = st[key] if isinstance(st[key], list) else [st[key]]
                    st = {**st, key: sorted({a.lower() if isinstance(a, str) else json.dumps(canonical(a))
                                             for a in actions})}
            who = st.get("Principal")
            # IAM gives back a list of principals in either order (seen in AWS: the replication role's two
            # services came back swapped on about one read in three, and setup planned to rewrite its trust).
            for kind in ("AWS", "Service", "Federated"):
                if isinstance(who, dict) and isinstance(who.get(kind), list) and who[kind]:
                    who = {**who, kind: one_or_sorted(list(dict.fromkeys(
                        json.dumps(canonical(w)) if not isinstance(w, str) else w for w in who[kind])))}
                    st = {**st, "Principal": who}
        out.append(st)
    return {**doc, "Statement": out}


def _same_trust(live: Any, want: dict[str, Any]) -> bool:
    """Like _same, but compared as IAM reads them (_norm)."""
    try:
        return canonical(_norm(_doc(live))) == canonical(_norm(want))
    except ValueError:
        return False


_same_policy = _same_trust      # a role's permissions are compared as its trust is: AWS may give a list back in another order


def trusted_principals(doc: Any) -> list[str]:
    """The AWS principals an Allow statement of a trust policy names (dict or IAM's encoded text)."""
    out: list[str] = []
    for st in _statements(doc):
        if not isinstance(st, dict) or st.get("Effect") != "Allow" or not isinstance(st.get("Principal"), dict):
            continue
        who = st["Principal"].get("AWS", [])
        out += [w for w in ([who] if isinstance(who, str) else who if isinstance(who, list) else []) if isinstance(w, str)]
    return list(dict.fromkeys(out))


# ------------------------------------------------------------ machine identity (IAM Roles Anywhere; identity.py)

MACHINE_SID = "TidewaterMachineIdentity"
ROLES_ANYWHERE = "rolesanywhere.amazonaws.com"
CN_KEY = "aws:PrincipalTag/x509Subject/CN"
MACHINE_ACTIONS = ["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"]


# A role's trust policy may hold this many characters unless AWS raised it for the account (spaces do not count).
TRUST_LIMIT = 2048


def machine_name(settings: Settings, own_id: str) -> str:
    """The trust anchor's, the profile's and the machine certificate's name (its subject CN): the role's name and the
    machine's own id, so two machines with one role never share a part."""
    return f"{settings.role_name[:46]}-machine-{own_id}"


def machine_sid(name: str) -> str:
    """The Sid of a machine's trust statement: the common part and the machine's id (the end of its name)."""
    return MACHINE_SID + name.rsplit("-", 1)[-1]


def machine_names(settings: Settings, names: Iterable[Any]) -> list[str]:
    """Which of these names are machines of this role."""
    shape = re.compile(re.escape(machine_name(settings, "")) + "[0-9a-f]{8}")
    return list(dict.fromkeys(n for n in names if isinstance(n, str) and shape.fullmatch(n)))


def machine_statement(trust_anchor_arn: str, name: str) -> dict[str, Any]:
    """The one trust statement machine identity adds: Roles Anywhere may hand out the role only for this trust
    anchor (aws:SourceArn) and only to a certificate whose subject CN is this machine's name."""
    return {"Sid": machine_sid(name), "Effect": "Allow", "Principal": {"Service": ROLES_ANYWHERE},
            "Action": list(MACHINE_ACTIONS),
            "Condition": {"ArnEquals": {"aws:SourceArn": trust_anchor_arn}, "StringEquals": {CN_KEY: name}}}


def _statements(doc: Any) -> list[Any]:
    """The statements of a live policy (a dict, JSON text or IAM's encoded text); none when it can't be read."""
    try:
        doc = _doc(doc) or {}
    except ValueError:
        return []
    st = doc.get("Statement", []) if isinstance(doc, dict) else []
    return [st] if isinstance(st, dict) else list(st) if isinstance(st, list) else []


def _is_machines(st: Any) -> bool:
    return isinstance(st, dict) and isinstance(st.get("Sid"), str) and st["Sid"].startswith(MACHINE_SID)


def machine_statement_of(doc: Any, name: str) -> dict[str, Any] | None:
    """One machine's statement in a trust policy (dict or IAM's encoded text), found by its Sid."""
    return next((st for st in _statements(doc) if isinstance(st, dict) and st.get("Sid") == machine_sid(name)), None)


def machine_of(st: Any, settings: Settings, account: str) -> str:
    """The name of the machine a trust statement is for; "" when it is not one setup makes for this role."""
    name = machine_name(settings, st["Sid"][len(MACHINE_SID):]) if _is_machines(st) else ""
    return name if machine_names(settings, [name]) and is_machine_statement(st, account, name) else ""


def is_machine_statement(st: Any, account: str, name: str) -> bool:
    """The statement is the one setup makes, for a trust anchor of this account: its Sid alone proves nothing."""
    try:
        arn = st["Condition"]["ArnEquals"]["aws:SourceArn"]
    except (KeyError, TypeError):
        return False
    number = "[0-9]{12}" if account == ACCOUNT_PLACEHOLDER else re.escape(account)
    if not isinstance(arn, str) or not re.fullmatch(
            rf"arn:aws[a-z-]*:rolesanywhere:[a-z0-9-]+:{number}:trust-anchor/[A-Za-z0-9-]+", arn):
        return False
    return _same_trust({"Statement": [st]}, {"Statement": [machine_statement(arn, name)]})


def without_machine_statement(doc: Any, name: str = "") -> dict[str, Any]:
    """The trust policy with this machine's statement taken out (no name: every machine's) and every other statement
    kept as it is."""
    try:
        base = _doc(doc) or {}
    except ValueError:
        base = {}
    base = base if isinstance(base, dict) else {}
    kept = [st for st in _statements(doc) if not (_is_machines(st) and (not name or st["Sid"] == machine_sid(name)))]
    # Every other part of the document stays as it is, in its own order (Version, Id, ...).
    return {**({"Version": "2012-10-17"} if "Version" not in base else {}), **base, "Statement": kept}


def with_machine_statement(doc: Any, statement: dict[str, Any]) -> dict[str, Any]:
    """The trust policy with one machine's statement put in (where that machine's older one is); every other
    statement, another machine's too, kept as it is."""
    out = {**without_machine_statement(doc), "Statement": _statements(doc)}
    at = next((i for i, st in enumerate(out["Statement"])
               if isinstance(st, dict) and st.get("Sid") == statement["Sid"]), None)
    if at is None:
        return {**out, "Statement": [*out["Statement"], statement]}
    return {**out, "Statement": [*out["Statement"][:at], statement, *out["Statement"][at + 1:]]}


@dataclass
class _Trust:
    want: dict[str, Any]            # the trust the role should have
    kept: list[str]                 # KEPT_TRUST_ACTIONS the people's statement keeps
    machines: list[str]             # the machines whose statement stays
    borrowed: list[str]             # Sids that look like a machine's but are not setup's: they go


def _trust_wanted(settings: Settings, account: str, live: Any, machine: dict[str, Any] | None) -> _Trust:
    """The people's statement and every machine's own, in the order they are in now; machine: this machine's, put in.
    With a machine to trust, the whole account is not trusted beside it: people are, when role_trusted names them."""
    kept = kept_trust_actions(without_machine_statement(live))   # never added by setup; kept when the live role has them
    want = trust_policy(settings, account, keep=kept)
    machines, borrowed = [], []
    for st in _statements(live):
        if not _is_machines(st):
            continue
        name = machine_of(st, settings, account)
        if name:
            machines.append(name)
            want["Statement"].append(st)
        elif machine is None or st["Sid"] != machine["Sid"]:
            borrowed.append(st["Sid"])      # only the name is a machine's: never kept, never called a machine's sign-in
    if machine is not None:
        want = with_machine_statement(want, machine)
    if not settings.role_trusted and any(_is_machines(st) for st in want["Statement"]):
        want, kept = {**want, "Statement": [st for st in want["Statement"] if _is_machines(st)]}, []
    return _Trust(want, kept, machines, borrowed)


def trust_size(doc: Any) -> int:
    """How long IAM counts a trust policy to be (spaces between its parts do not count)."""
    return len(json.dumps(doc, separators=(",", ":")))


def _trust_limit(client: Any) -> int:
    """The account's own limit for a role's trust; the usual one when it cannot be read."""
    try:
        found = client("iam", IAM_REGION).get_account_summary()["SummaryMap"]["AssumeRolePolicySizeQuota"]
    except Exception:  # noqa: BLE001 - this sign-in may not read it: the usual limit is the safe answer
        return TRUST_LIMIT
    return found if isinstance(found, int) and not isinstance(found, bool) and found > 0 else TRUST_LIMIT


def _live_role(client: Any, name: str) -> dict[str, Any] | None:
    if client is None:
        return None
    try:
        return client("iam", IAM_REGION).get_role(RoleName=name)["Role"]
    except Exception as e:
        if not _missing(e):
            raise
        return None


def _room_for(plan: SetupPlan, settings: Settings, client: Any, account: str, role: dict[str, Any] | None,
              name: str) -> bool:
    """Whether the role's trust has room for this machine. Said before anything is made for it."""
    live = (role or {}).get("AssumeRolePolicyDocument", {})
    if client is None or machine_statement_of(live, name) is not None:
        return True
    # A trust anchor's address ends in an id of 36 characters.
    arn = f"arn:aws:rolesanywhere:{settings.default_region}:{account}:trust-anchor/{'0' * 36}"
    trust = _trust_wanted(settings, account, live, machine_statement(arn, name))
    size = trust_size(trust.want)
    if size <= TRUST_LIMIT or size <= (limit := _trust_limit(client)):
        return True
    plan.block(f"the role {settings.role_name} has no room for another computer. AWS allows {limit} characters for the "
               f"list of who may use a role, and this would make it {size}. {len(trust.machines)} computers use it now. "
               "Take away one you no longer use (tw-s3 setup --remove-machine-identity --machine ID), or ask AWS for a higher "
               "limit")
    return False


def _pem(text: Any) -> str:
    return "".join(str(text or "").split())


def _all_pages(call: Callable[..., Any], key: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    token = None
    for _ in range(100):
        page = call(**({"nextToken": token} if token else {}))
        out += [x for x in page.get(key, []) if isinstance(x, dict)]
        token = page.get("nextToken")
        if not token:
            break
    return out


def _find(items: list[dict[str, Any]], name: str, trusted_arn: str = "") -> dict[str, Any] | None:
    """The entry of that name. trusted_arn: the trust anchor the role trusts, which wins over any other of the name
    (a second one must not stand in the way of turning a lost machine off)."""
    for x in items:
        if trusted_arn and x.get("trustAnchorArn") == trusted_arn:
            return x
    found = [x for x in items if x.get("name") == name]
    if len(found) > 1:
        raise ValueError(f"AWS has more than one computer entry named {name}. Remove the extra one by hand, in AWS under "
                         "IAM Roles Anywhere")
    return found[0] if found else None


@dataclass
class _Machine:
    name: str
    region: str
    folder: str
    trust_anchor_arn: str


def _plan_machine_anchor(plan: SetupPlan, settings: Settings, client: Any, account: str, tags: list[dict[str, str]],
                         own_id: str) -> tuple[dict[str, Any], _Machine] | None:
    """The local key and certificate, and the trust anchor holding the CA. None: the anchor is turned off (left so)."""
    from . import identity as ID
    region, folder = settings.default_region, ID.folder_of(settings)
    name = machine_name(settings, own_id)
    anchor = None
    if client is not None:
        anchors = _all_pages(client(SERVICE_RA, region).list_trust_anchors, "trustAnchors")
        anchor = _find(anchors, name)
        plan.others += [n for n in machine_names(settings, (a.get("name") for a in anchors))
                        if n != name and n not in plan.others]
    if anchor is not None and not anchor.get("enabled", False):     # before any step: nothing is made here either
        plan.block(f"This computer's entry in AWS, {name}, is turned off. Someone may have done that on purpose, "
                   "after the computer was lost. To let it sign in again, turn on the trust anchor of that name in the "
                   "AWS console, under IAM Roles Anywhere")
        return None
    st = ID.status(folder)
    new_ca = not st["exists"] or bool(st.get("new_ca_due"))
    leaf = (new_ca or st.get("renew_due") or not st.get("chain_ok") or st.get("name") != name or not st.get("private")
            or ID.machine_id(folder) != own_id)
    if leaf:
        why = ("a new certificate authority and machine key" if new_ca else "a new machine key and certificate")
        plan.calls.append(SetupCall("MakeMachineIdentity", {"Folder": str(folder), "Name": name, "NewCa": new_ca,
                                                            "MachineId": own_id},
                                    f"on this machine (no AWS call): make {why} for {name}, in {folder}, readable "
                                    "only by the user the tool runs as", LOCAL, ""))
    else:
        plan.already.append(f"this machine's key and certificate: there ({st['machine_days_left']} days left)")
    pem = NEW_CA if new_ca else ID.ca_pem(folder)
    source = {"sourceType": "CERTIFICATE_BUNDLE", "sourceData": {"x509CertificateData": pem}}
    if anchor is None:
        plan.calls.append(SetupCall("CreateTrustAnchor", {
            "name": name, "source": source, "enabled": True,
            "tags": [{"key": t["Key"], "value": t["Value"]} for t in tags]},
            f"let AWS accept this machine's certificate authority (IAM Roles Anywhere trust anchor {name})",
            SERVICE_RA, region))
        arn = NEW_TRUST_ANCHOR
    else:
        arn = str(anchor.get("trustAnchorArn", ""))
        live = ((anchor.get("source") or {}).get("sourceData") or {}).get("x509CertificateData")
        if new_ca or _pem(live) != _pem(pem):
            plan.calls.append(SetupCall("UpdateTrustAnchor", {
                "trustAnchorId": anchor["trustAnchorId"], "source": source},
                f"put this machine's certificate authority in trust anchor {name} (the one there is not this "
                "machine's, or it runs out soon)",
                SERVICE_RA, region))
        else:
            plan.already.append(f"IAM Roles Anywhere trust anchor {name}: there, with this machine's authority")
    return machine_statement(arn, name), _Machine(name, region, str(folder), arn)


def _plan_machine_profile(plan: SetupPlan, settings: Settings, client: Any, account: str,
                          tags: list[dict[str, str]], m: _Machine) -> None:
    """The profile naming the tool's role, and the AWS config file the tool signs in with."""
    from pathlib import Path
    from . import identity as ID
    role_arn = f"arn:aws:iam::{account}:role/{settings.role_name}"
    profile = None
    if client is not None:
        profile = _find(_all_pages(client(SERVICE_RA, m.region).list_profiles, "profiles"), m.name)
    if profile is None:
        plan.calls.append(SetupCall("CreateProfile", {
            "name": m.name, "roleArns": [role_arn], "durationSeconds": ID.SESSION_SECONDS, "enabled": True,
            "tags": [{"key": t["Key"], "value": t["Value"]} for t in tags]},
            f"let this machine sign in as {settings.role_name} for an hour at a time (IAM Roles Anywhere profile "
            f"{m.name})", SERVICE_RA, m.region))
        profile_arn = NEW_PROFILE
    else:
        profile_arn = str(profile.get("profileArn", ""))
        if not profile.get("enabled", False):
            plan.block(f"This computer's entry in AWS, {m.name}, is turned off, perhaps on purpose. To let it sign in "
                       "again, turn on the profile of that name in the AWS console, under IAM Roles Anywhere")
            return
        if profile.get("roleArns") != [role_arn] or profile.get("durationSeconds") != ID.SESSION_SECONDS:
            plan.calls.append(SetupCall("UpdateProfile", {
                "profileId": profile["profileId"], "roleArns": [role_arn], "durationSeconds": ID.SESSION_SECONDS},
                f"let profile {m.name} hand out {settings.role_name} only, for an hour at a time", SERVICE_RA,
                m.region))
        else:
            plan.already.append(f"IAM Roles Anywhere profile {m.name}: there, for {settings.role_name}")
    known = ACCOUNT_PLACEHOLDER not in role_arn and NEW_PROFILE != profile_arn and NEW_TRUST_ANCHOR != m.trust_anchor_arn
    if known and ID.config_is(
            Path(m.folder), m.region, m.trust_anchor_arn, profile_arn, role_arn):
        plan.already.append("this machine's AWS sign-in file: there")
    else:
        plan.calls.append(SetupCall("WriteMachineSignIn", {
            "Folder": m.folder, "Region": m.region, "TrustAnchorArn": m.trust_anchor_arn, "ProfileArn": profile_arn,
            "RoleArn": role_arn}, f"on this machine (no AWS call): write the AWS config file the tool signs in with "
                                  f"({Path(m.folder) / ID.AWS_CONFIG}, profile {ID.PROFILE_NAME})", LOCAL, ""))
    plan.then.append(f"start the tool with AWS_CONFIG_FILE={Path(m.folder) / ID.AWS_CONFIG} and "
                     f"AWS_PROFILE={ID.PROFILE_NAME}: it then signs in as {settings.role_name} with this machine's "
                     "key, and no person's sign-in is needed. "
                     + ("Keep role_arn in the settings: people's own commands switch to the role with it, and the machine, "
                        "which already is the role, notices and does not" if settings.role_trusted else
                        "Nobody else in the account may use this role. To let somebody run tw-s3 with their own sign-in, put "
                        "their role in the setting role_trusted and run setup again"))
    if ACCOUNT_PLACEHOLDER not in account:
        plan.settings_lines["account_id"] = account


def plan_machine_undo(settings: Settings, client: Callable[[str, str], Any], account_id: str,
                      remove_keys: bool = False, disable_only: bool = False, machine: str = "") -> SetupPlan:
    """Take one machine's identity away again: its statement in the role's trust (every other one kept), its profile
    and its trust anchor, found by its name. machine: another machine's id (one that was lost, say); without it, this
    machine's own. Other machines are named and left alone. disable_only: only turn the trust anchor off (a lost or stolen
    machine; nothing is deleted, and it can be turned on again). remove_keys: also delete this machine's keys and
    certificates (only when the person asks; they cannot be made again the same)."""
    from . import identity as ID
    if client is None:
        raise ValueError("taking machine identity away reads what is there first; it needs AWS")
    plan = SetupPlan(account_id)
    own = ID.machine_id(ID.folder_of(settings))
    if machine and not ID.ID_RE.fullmatch(machine):
        raise ValueError("a machine's id is the last 8 characters of its name, digits and letters a to f")
    if machine and machine != own and remove_keys:
        raise ValueError("another machine's keys can only be deleted on that machine")
    region = settings.default_region
    ra = client(SERVICE_RA, region)
    try:
        role = client("iam", IAM_REGION).get_role(RoleName=settings.role_name)["Role"]
    except Exception as e:
        if not _missing(e) and not disable_only:    # turning a lost machine off needs no reading of the role
            raise
        role = None
    live = role.get("AssumeRolePolicyDocument", {}) if role is not None else {}
    anchors = _all_pages(ra.list_trust_anchors, "trustAnchors")
    there = list(dict.fromkeys([*(n for st in _statements(live) if (n := machine_of(st, settings, account_id))),
                                *machine_names(settings, (a.get("name") for a in anchors))]))
    if not (machine or own):
        plan.others = there
        plan.already.append("this machine has no identity of its own here"
                            + (f"; {_others_words(settings, there)}" if there else ""))
        if remove_keys and ID.folder_of(settings).exists():
            plan.calls.append(_remove_keys_call(ID.folder_of(settings)))
        return plan
    name = plan.machine = machine_name(settings, machine or own)
    plan.others = [n for n in there if n != name]
    if plan.others:
        plan.already.append(_others_words(settings, plan.others))
    statement = machine_statement_of(live, name)
    trusted = (statement["Condition"]["ArnEquals"]["aws:SourceArn"]
               if is_machine_statement(statement, account_id, name) else "")
    anchor = _find(anchors, name, trusted)
    if disable_only:
        if anchor is None:
            plan.already.append(f"no IAM Roles Anywhere trust anchor {name}")
        elif not anchor.get("enabled", False):
            plan.already.append(f"IAM Roles Anywhere trust anchor {name}: already turned off")
        else:
            plan.calls.append(SetupCall("DisableTrustAnchor", {"trustAnchorId": anchor["trustAnchorId"]},
                                        f"turn off trust anchor {name}: no certificate of this machine's authority "
                                        "can sign in from now on (it can be turned on again)", SERVICE_RA, region))
        return plan
    if role is not None and statement is not None:
        plan.trust_read[settings.role_name] = live
        rest = without_machine_statement(role["AssumeRolePolicyDocument"], name)
        if not rest["Statement"]:
            # Nothing is refused: with its trust anchor gone the statement opens nothing, and a role must trust somebody.
            plan.already.append(f"role {settings.role_name} is trusted by nothing but this machine; taking the "
                                "statement away would leave a role no one can use: remove the role by hand")
        else:
            plan.calls.append(SetupCall("UpdateAssumeRolePolicy", {
                "RoleName": settings.role_name, "PolicyDocument": json.dumps(rest)},
                f"stop this machine signing in as {settings.role_name} (only its own statement goes; every other "
                "statement of the role's trust stays)", "iam"))
    else:
        plan.already.append(f"role {settings.role_name}: no machine statement in its trust")
    profile = _find(_all_pages(ra.list_profiles, "profiles"), name)
    if profile is not None:
        plan.calls.append(SetupCall("DeleteProfile", {"profileId": profile["profileId"]},
                                    f"delete IAM Roles Anywhere profile {name}", SERVICE_RA, region))
    else:
        plan.already.append(f"no IAM Roles Anywhere profile {name}")
    if anchor is not None:
        plan.calls.append(SetupCall("DeleteTrustAnchor", {"trustAnchorId": anchor["trustAnchorId"]},
                                    f"delete IAM Roles Anywhere trust anchor {name}", SERVICE_RA, region))
    else:
        plan.already.append(f"no IAM Roles Anywhere trust anchor {name}")
    folder = ID.folder_of(settings)
    if machine and machine != own:
        return plan
    if remove_keys and folder.exists():
        plan.calls.append(_remove_keys_call(folder))
    elif folder.exists():
        plan.already.append(f"this machine's keys stay in {folder} (delete them only when asked)")
    return plan


def _remove_keys_call(folder: Any) -> SetupCall:
    return SetupCall("RemoveMachineIdentity", {"Folder": str(folder)},
                     f"on this machine (no AWS call): delete this machine's keys, certificates and sign-in file in "
                     f"{folder}; they cannot be made again the same", LOCAL, "")


def _others_words(settings: Settings, names: list[str]) -> str:
    return (f"other computers sign in as {settings.role_name} too and are left alone: {', '.join(names)}")


def _local(operation: str, params: dict[str, Any]) -> dict[str, Any]:
    """A plan's step on this machine."""
    from pathlib import Path
    from . import identity as ID
    folder = Path(params["Folder"])
    if operation == "MakeMachineIdentity":
        ID.make(folder, params["Name"], new_ca=bool(params.get("NewCa")), own_id=params.get("MachineId", ""))
        return {"ca": ID.ca_pem(folder)}
    if operation == "WriteMachineSignIn":
        ID.write_aws_config(folder, params["Region"], params["TrustAnchorArn"], params["ProfileArn"], params["RoleArn"])
        return {}
    if operation == "RemoveMachineIdentity":
        return {"removed": ID.remove(folder)}
    raise ValueError(f"not a step this tool makes on the machine: {operation}")


def _fill(params: dict[str, Any], placeholder: str, value: str) -> dict[str, Any]:
    return json.loads(json.dumps(params).replace(placeholder, json.dumps(value)[1:-1]))


def _missing(e: BaseException) -> bool:
    return error_code(e) in ("NoSuchEntity", "NoSuchBucket", "NoSuchEntityException")


# ------------------------------------------------------------ the plan

def regions_of(settings: Settings) -> list[str]:
    """The regions the settings name, each once, without "*" (setup makes things only in named regions)."""
    return named_regions(settings.regions)


def log_bucket_name(settings: Settings, account_id: str, region: str) -> str:
    """The name of a region's access-log bucket, from the setting log_bucket_pattern."""
    return settings.creation_pattern(settings.log_bucket_pattern).format(account=account_id, region=region)


def plan_setup(settings: Settings, client: Callable[[str, str], Any] | None, account_id: str | None,
               kms: bool = False, log_buckets: bool = False, block_public_access: bool = False,
               backups: bool = False, cost_tags: bool = False, replication: bool = False,
               machine_identity: bool = False, machine_id: str = "",
               settled: bool = False, named: bool = False) -> SetupPlan:
    """client(service, region) reads what is there; None plans offline (as if nothing were there).
    machine_identity: also the machine's own sign-in (identity.py): its key and certificate here, a Roles Anywhere
    trust anchor and profile, and the role's trust statement for them. machine_id: the id to give this machine when it
    has none yet (a plan shown before; else a new random one).
    settled: the caller writes the settings lines itself, so the role is planned at once with what they let it do (no
    second run).
    named: stop when neither a computer nor role_trusted says who may use the role, as tw-s3 setup does (not offline, where
    nobody can say whether a computer uses it). The image's own
    setup (image.py) leaves it out: it makes a user that may switch to the role, and trusts the account for it."""
    account = account_id or ACCOUNT_PLACEHOLDER
    plan = SetupPlan(account)
    role_arn = f"arn:aws:iam::{account}:role/{settings.role_name}"
    tags = [{"Key": TAG_MANAGED_BY, "Value": MARK.setup_mark(settings)}]
    later = SetupPlan(account)      # settled: the keys and log buckets are looked at first and made after the role
    if settled:
        if kms:
            _plan_keys(later, settings, client, account, tags)
        if log_buckets:
            _plan_logs(later, settings, client, account)
        settings = replace(settings, **{key: {**getattr(settings, key), **later.settings_lines[key]}
                                        for key in ROLE_GAINS if key in later.settings_lines})
    machine, role = None, _UNREAD
    if machine_identity:
        from . import identity as ID
        own_id = ID.machine_id(ID.folder_of(settings)) or machine_id or ID.new_id()
        plan.machine = machine_name(settings, own_id)
        role = _live_role(client, settings.role_name)
        if _room_for(plan, settings, client, account, role, plan.machine):
            machine = _plan_machine_anchor(plan, settings, client, account, tags, own_id)
    _plan_role(plan, settings, client, account, tags, machine[0] if machine else None, role, named)
    if machine:
        _plan_machine_profile(plan, settings, client, account, tags, machine[1])
    plan.settings_lines["role_arn"] = role_arn
    if block_public_access:
        _plan_public_block(plan, client, settings.default_region)
    if settled:
        plan.calls += later.calls
        plan.already += later.already
        plan.refused += later.refused
        plan.blocked += later.blocked
        plan.settings_lines.update(later.settings_lines)
        plan.policies_read.update(later.policies_read)      # else apply would write over a rule added meanwhile
    elif kms:
        _plan_keys(plan, settings, client, account, tags)
    if backups:
        _plan_backups(plan, settings, client, account, tags)
    if replication:
        _plan_replication_role(plan, settings, client, account, tags)
    if settings.scan_buckets:
        _plan_scan_role(plan, settings, client, account, tags)
    if cost_tags:
        _plan_cost_tags(plan, settings, client)
    if log_buckets and not settled:
        _plan_logs(plan, settings, client, account)
    _plan_then(plan, settings)
    return plan


_UNREAD: Any = object()     # the role was not read yet


def _plan_keys(plan: SetupPlan, settings: Settings, client: Any, account: str, tags: list[dict[str, str]]) -> None:
    """A key for each region without one. The settings line is the whole one, with the regions already in the settings: a
    settings file holds kms_keys once, so a line with only the new regions would lose the others."""
    keys: dict[str, str] = {}
    for region in regions_of(settings):
        if region in settings.kms_keys:
            plan.already.append(f"KMS key for {region}: set in the settings")
            continue
        keys[region] = _plan_key(plan, settings, client, account, region, tags)
    if keys:
        plan.settings_lines["kms_keys"] = {**settings.kms_keys, **keys}


def _plan_logs(plan: SetupPlan, settings: Settings, client: Any, account: str) -> None:
    """A log bucket for each region without one. The settings line is the whole one, as in _plan_keys."""
    logs: dict[str, str] = {}
    for region in regions_of(settings):
        if region in settings.access_log_buckets:
            plan.already.append(f"access-log bucket for {region}: set in the settings")
            _plan_inventory_writes(plan, settings, client, account, region, settings.access_log_buckets[region],
                                   named=True)
            continue
        name = _plan_log_bucket(plan, settings, client, account, region)
        if name:
            logs[region] = name
    if logs:
        plan.settings_lines["access_log_buckets"] = {**settings.access_log_buckets, **logs}
    lens_log = settings.access_log_buckets.get(lens_region(settings)) or logs.get(lens_region(settings))
    if settings.storage_lens_report and lens_log:
        _plan_lens_report(plan, settings, client, account, lens_log)


# What each settings line lets the narrow role do once it is in the settings.
ROLE_GAINS = {"kms_keys": "use the new KMS keys", "access_log_buckets": "read Storage Lens's daily report and the access logs"}


def _plan_then(plan: SetupPlan, settings: Settings) -> None:
    """The role's permissions are planned from the settings as they are; a line this plan prints (a new key, a new
    log bucket) changes them only once it is in the settings. Say so, so the second run is not missed."""
    gains = []
    for key, what in ROLE_GAINS.items():
        new = plan.settings_lines.get(key)
        if not new:
            continue
        after = replace(settings, **{key: {**new, **getattr(settings, key)}})
        if role_policy(after) != role_policy(settings):
            gains.append(what)
    if gains:
        plan.then.append("run tw-s3 setup again once these lines are in the settings, so the role "
                         f"{settings.role_name} may {' and '.join(gains)}")


def _plan_lens_report(plan: SetupPlan, settings: Settings, client: Any, account: str, log: str) -> None:
    """S3 Storage Lens's free daily report, on by default: one free configuration whose CSV goes
    to the default region's log bucket. Left as it is when this tool's free configuration is already there."""
    region = lens_region(settings)
    config = lens_config(account, log, settings.storage_lens_prefix)
    if client is not None:
        try:
            now = client("s3control", region).get_storage_lens_configuration(
                ConfigId=LENS_ID, AccountId=account).get("StorageLensConfiguration")
        except Exception as e:
            if error_code(e) not in ("NoSuchConfiguration", "NotFound", "NoSuchStorageLensConfiguration"):
                note = "S3 Storage Lens: cannot read the report's configuration."
                plan.refused.append(TR.with_words(e, note))
                return
            now = None
        if lens_summary(now) == lens_summary(config):
            plan.already.append("S3 Storage Lens's free daily report is on")
            return
    plan.calls.append(SetupCall("PutStorageLensConfiguration",
                                {"ConfigId": LENS_ID, "AccountId": account, "StorageLensConfiguration": config},
                                f"turn on S3 Storage Lens's free daily report (free metrics only), written to {log} "
                                f"under {settings.storage_lens_prefix}/", "s3control", region))


def _plan_backups(plan: SetupPlan, settings: Settings, client: Any, account: str,
                  tags: list[dict[str, str]]) -> None:
    name = settings.backup_role_name
    trust = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": "backup.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    role, attached = None, set()
    if client is not None:
        iam = client("iam", IAM_REGION)
        try:
            role = iam.get_role(RoleName=name)["Role"]
        except Exception as e:
            if not _missing(e):
                raise
        if role is not None:
            attached = {p["PolicyArn"] for p in iam.list_attached_role_policies(RoleName=name).get("AttachedPolicies", [])}
    if role is None:
        plan.calls.append(SetupCall("CreateRole", {
            "RoleName": name, "AssumeRolePolicyDocument": json.dumps(trust),
            "Description": "Tidewater S3: the role AWS Backup uses to back up and restore buckets",
            "MaxSessionDuration": 3600, "Tags": tags}, f"make the backup role {name}", "iam"))
    elif _same_trust(role.get("AssumeRolePolicyDocument", {}), trust):
        plan.already.append(f"backup role {name}: there, trusted by AWS Backup")
    else:
        plan.trust_read[name] = role.get("AssumeRolePolicyDocument", {})
        plan.calls.append(SetupCall("UpdateAssumeRolePolicy", {"RoleName": name, "PolicyDocument": json.dumps(trust)},
                                    f"let only AWS Backup use {name}", "iam"))
    for arn in BACKUP_POLICIES:
        if arn in attached:
            continue
        plan.calls.append(SetupCall("AttachRolePolicy", {"RoleName": name, "PolicyArn": arn},
                                    f"let {name} use AWS's {arn.rsplit('/', 1)[1]}", "iam"))
    plan.settings_lines["backup_role_arn"] = f"arn:aws:iam::{account}:role/{name}"
    for region in regions_of(settings):
        vault = settings.backup_vault
        if client is not None:
            try:
                client("backup", region).describe_backup_vault(BackupVaultName=vault)
                plan.already.append(f"backup vault {vault} in {region}: there")
                continue
            except Exception as e:
                # AWS Backup answers AccessDenied, not NotFound, for some vaults that are not there.
                if error_code(e) not in ("ResourceNotFoundException", "AccessDeniedException"):
                    raise
        create: dict[str, Any] = {"BackupVaultName": vault, "BackupVaultTags": {t["Key"]: t["Value"] for t in tags}}
        key = settings.kms_keys.get(region, "")
        if ":key/" in key:
            create["EncryptionKeyArn"] = key
        plan.calls.append(SetupCall("CreateBackupVault", create,
                                    f"make the backup vault {vault} in {region}"
                                    + (" (the region's key)" if "EncryptionKeyArn" in create else " (AWS Backup's key)"),
                                    "backup", region))


@dataclass(frozen=True)
class _RoleWords:
    """What setup says of one role, each where it is so. {name} is the role's name; {put} is "set" or "put back"."""
    description: str        # kept in AWS with the role
    make: str
    trusted: str            # already there, trusted as it should be
    trust: str              # its trust is written again
    right: str              # already there, its permissions as they should be
    allow: str              # its permissions are written: the first time, or again


def _live_role_and_permissions(client: Any, name: str, policy_name: str) -> tuple[Any, Any]:
    """(the role, its permissions under policy_name) as IAM has them now; None for each that is not there."""
    role = current = None
    if client is not None:
        iam = client("iam", IAM_REGION)
        try:
            role = iam.get_role(RoleName=name)["Role"]
            current = iam.get_role_policy(RoleName=name, PolicyName=policy_name)["PolicyDocument"]
        except Exception as e:
            if not _missing(e):
                raise
    return role, current


def _put_permissions(name: str, policy_name: str, policy: dict[str, Any], purpose: str) -> SetupCall:
    return SetupCall("PutRolePolicy", {"RoleName": name, "PolicyName": policy_name, "PolicyDocument": json.dumps(policy)},
                     purpose, "iam")


def _plan_a_role(plan: SetupPlan, client: Any, tags: list[dict[str, str]], name: str, trust: dict[str, Any],
                 policy_name: str, policy: dict[str, Any], words: _RoleWords, put: tuple[str, str] = ("set", "put back")) -> None:
    """Make or correct a role whose trust and permissions are setup's alone: replication and organization. Its trust
    and its permissions are each compared as IAM reads them, and written only when they differ.
    put: the word for writing the permissions the first time, and again.

    Three roles are planned apart. The tool's own (_plan_role) keeps what others added to its trust. AWS Backup's
    (_plan_backups) has AWS's own policies attached and none written here. The scanner's (_plan_scan_role) stops when somebody else is trusted, and
    never writes that trust again."""
    role, current = _live_role_and_permissions(client, name, policy_name)
    if role is None:
        plan.calls.append(SetupCall("CreateRole", {
            "RoleName": name, "AssumeRolePolicyDocument": json.dumps(trust), "Description": words.description,
            "MaxSessionDuration": 3600, "Tags": tags}, words.make.format(name=name), "iam"))
    elif _same_trust(role.get("AssumeRolePolicyDocument", {}), trust):
        plan.already.append(words.trusted.format(name=name))
    else:
        plan.trust_read[name] = role.get("AssumeRolePolicyDocument", {})
        plan.calls.append(SetupCall("UpdateAssumeRolePolicy", {"RoleName": name, "PolicyDocument": json.dumps(trust)},
                                    words.trust.format(name=name), "iam"))
    if current is not None and _same_policy(current, policy):
        plan.already.append(words.right.format(name=name))
    else:
        plan.calls.append(_put_permissions(name, policy_name, policy, words.allow.format(
            name=name, put=put[0] if current is None else put[1])))


def _plan_replication_role(plan: SetupPlan, settings: Settings, client: Any, account: str,
                           tags: list[dict[str, str]]) -> None:
    name = settings.replication_role_name
    _plan_a_role(plan, client, tags, name, replication_trust(account), REPLICATION_POLICY_NAME, replication_policy(), _RoleWords(
        description="Tidewater S3: the role S3 uses to copy objects between managed buckets",
        make="make the replication role {name}",
        trusted="replication role {name}: there, trusted by S3 for this account",
        trust="let only S3 (for this account) use {name}",
        right="replication role {name}: its permissions are as they should be",
        allow="{put} what S3 may do with {name} (copy object versions; keys only through S3)"))
    plan.settings_lines["replication_role_arn"] = f"arn:aws:iam::{account}:role/{name}"


ORG_POLICY_NAME = "tidewater-s3-org-read"


def org_policy() -> dict[str, Any]:
    """The org read role's one permission: the organization's account list. Nothing else in Organizations."""
    return {"Version": "2012-10-17", "Statement": [
        {"Sid": "ListAccountsOnly", "Effect": "Allow", "Action": "organizations:ListAccounts", "Resource": "*"}]}


def org_trust(settings: Settings) -> dict[str, Any] | None:
    """Who may switch to the org read role: org_trusted, else role_trusted (the service's own sign-in, which is in
    another account); None when neither names anyone (the management account's own root is never assumed)."""
    who = list(dict.fromkeys(settings.org_trusted or settings.role_trusted))
    if not who:
        return None
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"AWS": who if len(who) > 1 else who[0]}, "Action": "sts:AssumeRole"}]}


ORG_STEPS = (
    "sign in to the organization's management account (or a delegated administrator that may list accounts) as "
    "someone who may manage IAM, and run this again there to see the plan read from that account",
    "with the owner's yes, run it there with --apply; it makes only this role, nothing in the member accounts",
    "let the service's own sign-in use the role: sts:AssumeRole on its ARN, in the account the service runs in",
    "each account the tab lists needs the tool's role (role_name) trusting the service's sign-in, as today",
)


def plan_org_role(settings: Settings, client: Callable[[str, str], Any] | None, account_id: str | None) -> SetupPlan:
    """The read-only role in the management account that lets the service read the account list
    (tw-s3 setup --org-role). client None plans offline. Only this role: never the tool's role or anything else."""
    account = account_id or ACCOUNT_PLACEHOLDER
    plan = SetupPlan(account)
    name = settings.org_role_name
    tags = [{"Key": TAG_MANAGED_BY, "Value": MARK.setup_mark(settings)}]
    trust, policy = org_trust(settings), org_policy()
    if client is not None:
        try:
            org = client("organizations", IAM_REGION).describe_organization()["Organization"]
            if org.get("MasterAccountId") == account:
                plan.already.append("this is the organization's management account")
            else:
                plan.refused.append("this account is not the organization's management account: the role can list "
                                    "accounts only if this account is a delegated administrator for Organizations")
        except Exception as e:
            plan.refused.append("this account's organization could not be read: "
                                + ("it is not in an organization" if error_code(e) == "AWSOrganizationsNotInUseException"
                                   else f"{TR.why(e)} Sign in to the management account"))
    if trust is None:
        plan.refused.append(f"the role {name}: no one to trust yet. Set org_trusted (or role_trusted) to the "
                            "service's own sign-in, like arn:aws:iam::HOME-ACCOUNT:role/NAME")
        plan.then += list(ORG_STEPS)
        return plan
    _plan_a_role(plan, client, tags, name, trust, ORG_POLICY_NAME, policy, _RoleWords(
        description="Tidewater S3: reads the organization's list of accounts, nothing else",
        make="make the read-only role {name}",
        trusted="role {name}: there, trusted as set",
        trust="set who may use {name}",
        right="role {name}: may list the organization's accounts and nothing else",
        allow="{put} {name} list the organization's accounts (organizations:ListAccounts), nothing else"), put=("let", "put back:"))
    plan.settings_lines["org_accounts_from"] = "organizations"
    plan.settings_lines["org_role_arn"] = f"arn:aws:iam::{account}:role/{name}"
    plan.then += list(ORG_STEPS)
    return plan


def _plan_cost_tags(plan: SetupPlan, settings: Settings, client: Any) -> None:
    """Turn the setting's tag keys on as cost allocation tags (Cost Explorer's API, us-east-1)."""
    keys = list(dict.fromkeys(settings.cost_tags))
    if not keys:
        plan.already.append("cost tags: the setting cost_tags names none")
        return
    status: dict[str, str] = {}
    if client is not None:
        ce, token = client("ce", IAM_REGION), None
        try:
            while True:
                page = ce.list_cost_allocation_tags(TagKeys=keys, Type="UserDefined", **({"NextToken": token} if token else {}))
                status.update({t["TagKey"]: t.get("Status", "") for t in page.get("CostAllocationTags", [])})
                token = page.get("NextToken")
                if not token:
                    break
        except Exception as e:
            if error_code(e) in ("AccessDeniedException", "AccessDenied"):
                plan.refused.append("cost tags: this sign-in may not read billing's cost tags; in an organization "
                                    "only the management account can turn them on, so run setup --cost-tags there")
                return
            raise
    turn_on = []
    for key in keys:
        if status.get(key) == "Active":
            plan.already.append(f"cost tag {key}: on in billing")
        elif client is not None and key not in status:
            plan.refused.append(f"cost tag {key}: billing has not seen it on any resource yet (it shows up to a day "
                                "after a bucket carries it); run setup --cost-tags again then")
        else:
            turn_on.append(key)
    if turn_on:
        plan.calls.append(SetupCall("UpdateCostAllocationTagsStatus", {"CostAllocationTagsStatus": [
            {"TagKey": k, "Status": "Active"} for k in turn_on]},
            f"turn on {', '.join(turn_on)} as cost allocation tags (bills split by them from now on, not before)",
            "ce", IAM_REGION))


def _plan_public_block(plan: SetupPlan, client: Any, region: str) -> None:
    from .reach import SWITCHES, switches_off
    desired = {k: True for k, _ in SWITCHES}
    off = list(desired)
    if client is not None:
        try:
            found = client("s3control", region).get_public_access_block(AccountId=plan.account_id)
        except Exception as exc:
            if error_code(exc) != "NoSuchPublicAccessBlockConfiguration":
                raise
        else:
            # Only the four switches count, each only when truly on; an answer without them is as if none were set.
            off = switches_off(found.get("PublicAccessBlockConfiguration") if isinstance(found, dict) else None)
            if not off:
                plan.already.append("All public access blocked across the account")
                return
    now = ("" if client is None or len(off) == len(desired) else
           f" (now off: {', '.join(off)})")
    plan.calls.append(SetupCall("PutPublicAccessBlock", {
        "AccountId": plan.account_id, "PublicAccessBlockConfiguration": desired},
        f"Block public access across all regions, including existing public sites{now}", "s3control", region))


def _plan_role(plan: SetupPlan, settings: Settings, client: Any, account: str, tags: list[dict[str, str]],
               machine: dict[str, Any] | None = None, role: Any = _UNREAD, named: bool = False) -> None:
    """machine: this machine's trust statement to have (machine_sid). Every machine's statement the live role already
    has is kept as it is, so a setup run never cuts a machine off. role: the live role, when it was read before.
    named: stop rather than trust the whole account."""
    name = settings.role_name
    found_managed = _managed_buckets(settings, client, account)
    managed = managed_that_fit(settings, found_managed, account)
    left_out = found_managed[len(managed):]     # both are in order of name
    metrics = (f"request metrics allowed on {len(managed)} managed bucket{'' if len(managed) == 1 else 's'}: "
               f"{', '.join(managed)}") if managed else ""
    policy = role_policy(settings, managed, account=account)
    if role is _UNREAD:
        role = _live_role(client, name)
    live_trust = role.get("AssumeRolePolicyDocument", {}) if role is not None else {}
    plan.trust_read[name] = live_trust
    wanted = _trust_wanted(settings, account, live_trust, machine)
    trust, borrowed = wanted.want, wanted.borrowed
    if named and client is not None and not plan.blocked and not settings.role_trusted and not any(_is_machines(st) for st in trust["Statement"]):
        plan.block(NOBODY_NAMED)
        return
    if wanted.kept:
        plan.already.append(f"role {name}: keeps {', '.join(wanted.kept)} in its trust (machine sign-in)")
    mine = plan.machine or _own_machine(settings)
    if machine is None and mine in wanted.machines:
        plan.already.append(f"role {name}: keeps this machine's sign-in (IAM Roles Anywhere) in its trust")
    plan.others += [n for n in wanted.machines if n != mine and n not in plan.others]
    if plan.others:
        plan.already.append(_others_words(settings, plan.others))
    live_machine = machine_statement_of(live_trust, mine) if machine is not None else None
    machine_words = ("" if machine is None or (live_machine is not None and _same_trust(
        {"Statement": [live_machine]}, {"Statement": [machine]})) else
        " and let this machine sign in as it through IAM Roles Anywhere (only its own trust anchor, only its "
        f"certificate's name {machine['Condition']['StringEquals'][CN_KEY]})")
    if role is None:
        plan.calls.append(SetupCall("CreateRole", {
            "RoleName": name, "AssumeRolePolicyDocument": json.dumps(trust),
            "Description": "Tidewater S3: make and check safe S3 buckets; never objects",
            "MaxSessionDuration": 3600, "Tags": tags}, f"make the narrow role {name}{machine_words}", "iam"))
    elif _same_trust(role.get("AssumeRolePolicyDocument", {}), trust):
        plan.already.append(f"role {name}: there, trusted as set")
    else:
        gone = [w for w in trusted_principals(role.get("AssumeRolePolicyDocument", {}))
                if w not in trusted_principals(trust)]
        plan.calls.append(SetupCall("UpdateAssumeRolePolicy", {"RoleName": name, "PolicyDocument": json.dumps(trust)},
                                    f"set who may switch to {name}"
                                    + (f" (no longer: {', '.join(gone)}; not in role_trusted)" if gone else "")
                                    + (f" (statement {', '.join(borrowed)} there now is not one setup makes; it goes)"
                                       if borrowed else "")
                                    + machine_words, "iam"))
    current = None
    if role is not None:
        try:
            current = client("iam", IAM_REGION).get_role_policy(RoleName=name, PolicyName=POLICY_NAME)["PolicyDocument"]
        except Exception as e:
            if not _missing(e):
                raise
    # A role the setup file made (connect/tpl.py) has four statements setup's own role lacks. Setup never takes them
    # away: with all four there it writes the file's role for these settings; with only part of them it cannot tell
    # whose role this is and writes no permissions at all. Its own role is written exactly as before.
    file_has = setup_file_statements(current, account)
    unsure = file_has.unsure
    if file_has.the_files:
        budget = _reads_budget(current, account)
        policy = role_policy(settings, managed, setup_file=True, account=account, budget=budget)
        metrics = ""    # the file's role names no bucket, so none is left out either
        plan.already.append(FILE_ROLE_KEPT.format(name=name) + (FILE_ROLE_BUDGET if budget else ""))
    elif unsure:
        found = "; ".join(f"{words}: {', '.join(names)}" for words, names in (
            ("as the file writes them", file_has.there), ("under another name", file_has.renamed),
            ("missing or changed", file_has.changed)) if names)
        plan.block(FILE_ROLE_UNSURE.format(name=name, found=found, policy=POLICY_NAME))
    elif left_out:
        plan.refused.append(f"{len(left_out)} of {len(found_managed)} managed buckets do not fit in the role, because AWS limits "
                            f"its length: turn request metrics on or off for {', '.join(left_out)} in the S3 console "
                            f"instead, with a filter named {METRICS_ID}")
    if client is not None:
        have = {a.lower(): a for a in allowed_actions(current or {})}
        want = {a.lower(): a for a in allowed_actions(policy)}
        plan.role_check = {"exists": role is not None, "adds": sorted(want[a] for a in set(want) - set(have)),
                           "drops": [] if unsure else sorted(have[a] for a in set(have) - set(want)),
                           **({"unsure": True} if unsure else {})}     # never told as "nothing missing"
        others = _other_policies(plan, client, name) if role is not None else []
        if others:
            plan.role_check["others"] = others
    if unsure:
        return      # said above; no call that writes the role's permissions
    if current is not None and _same_policy(current, policy):
        if metrics:
            plan.already.append(metrics)
        plan.already.append(f"role {name}: its permissions are as they should be")
    else:
        # Only "already there" once the live role allows it: else new buckets are listed as
        # already allowed while the plan is adding them.
        plan.calls.append(SetupCall("PutRolePolicy", {
            "RoleName": name, "PolicyName": POLICY_NAME, "PolicyDocument": json.dumps(policy)},
            f"{'set' if current is None else 'put back'} what {name} may do (buckets only; never objects"
            + (f"; {metrics})" if metrics else ")"), "iam"))


def _own_machine(settings: Settings) -> str:
    from . import identity as ID
    own = ID.machine_id(ID.folder_of(settings))
    return machine_name(settings, own) if own else ""


def allowed_actions(policy: Any) -> set[str]:
    """Every action a policy document allows (Allow statements only), as written; a NotAction statement as
    "all actions except ..." (dict, JSON text or IAM's encoded text)."""
    out: set[str] = set()
    for st in _statements(policy):
        if isinstance(st, dict) and st.get("Effect") == "Allow":
            acts = st.get("Action", [])
            out |= {acts} if isinstance(acts, str) else {a for a in acts if isinstance(a, str)} if isinstance(acts, list) else set()
            if "NotAction" in st:
                nots = st["NotAction"] if isinstance(st["NotAction"], list) else [st["NotAction"]]
                out.add("all actions except " + ", ".join(sorted(str(a) for a in nots)))
    return out


def _other_policies(plan: SetupPlan, client: Any, name: str) -> list[str]:
    """Policies on the narrow role besides setup's own (attached or inline, added by hand). Setup leaves them as they
    are; the plan and the role check name them, since they may allow more than the tool needs."""
    iam, attached, inline = client("iam", IAM_REGION), [], []
    try:
        marker = None
        while True:
            page = iam.list_attached_role_policies(RoleName=name, **({"Marker": marker} if marker else {}))
            attached += [p.get("PolicyArn") or p.get("PolicyName") or "?" for p in page.get("AttachedPolicies", [])
                         if isinstance(p, dict)]
            marker = page.get("Marker")
            if not page.get("IsTruncated") or not marker:
                break
        marker = None
        while True:
            page = iam.list_role_policies(RoleName=name, **({"Marker": marker} if marker else {}))
            inline += [n for n in page.get("PolicyNames", []) if isinstance(n, str) and n != POLICY_NAME]
            marker = page.get("Marker")
            if not page.get("IsTruncated") or not marker:
                break
    except Exception as e:
        note = f"role {name}: could not list its other policies, so they were not checked."
        plan.already.append(TR.with_words(e, note))
        return []
    others = [*sorted(dict.fromkeys(attached)), *(f"inline {n}" for n in sorted(dict.fromkeys(inline)))]
    if others:
        plan.already.append(f"role {name}: also has {', '.join(others)}, not from setup; left as it is "
                            "(it may let the role do more than the tool needs)")
    return others


def _managed_buckets(settings: Settings, client: Any, account: str) -> list[str]:
    """The buckets in this account that carry this tool's ManagedBy tag (none when planning offline)."""
    if client is None:
        return []
    s3 = client("s3", settings.default_region)
    names: list[str] = []
    token = None
    seen: set[str] = set()
    while True:
        try:
            page = s3.list_buckets(MaxBuckets=1000, **({"ContinuationToken": token} if token else {}))
        except Exception:
            return []   # cannot list buckets with this sign-in: request metrics stay off everywhere
        names += [b["Name"] for b in page.get("Buckets", [])]
        token = page.get("ContinuationToken")
        if not token:
            break
        if token in seen:
            return []   # a page given twice: no list to trust, the same as none
        seen.add(token)
    out = []
    for name in names:
        try:
            tags = read_set(s3.get_bucket_tagging(Bucket=name, ExpectedBucketOwner=account).get("TagSet"))
        except Exception:
            continue   # untagged, elsewhere or unreadable: not one of ours
        if tags.get(TAG_MANAGED_BY) in settings.marks:
            out.append(name)
    return sorted(out)


class AliasListingError(ValueError):
    """Setup cannot tell whether the regional key already exists."""


def _plan_key(plan: SetupPlan, settings: Settings, client: Any, account: str, region: str,
              tags: list[dict[str, str]]) -> str:
    alias_arn = f"arn:aws:kms:{region}:{account}:{settings.kms_alias}"
    if client is not None:
        kms, marker = client("kms", region), None
        seen: set[str] = set()
        while True:
            page = kms.list_aliases(**({"Marker": marker} if marker else {}))
            if any(a.get("AliasName") == settings.kms_alias and a.get("TargetKeyId") for a in page.get("Aliases", [])):
                plan.already.append(f"KMS key for {region}: {settings.kms_alias} is there")
                return alias_arn
            if not page.get("Truncated"):
                break
            marker = page.get("NextMarker")
            if not isinstance(marker, str) or not marker or marker in seen:
                raise AliasListingError((f"Setup could not finish listing your encryption keys in {region} (KMS aliases). "
                                         "Run setup again before you make a key."))
            seen.add(marker)
    kms_tags = [{"TagKey": t["Key"], "TagValue": t["Value"]} for t in tags]
    plan.calls += [
        SetupCall("CreateKey", {"Description": f"Tidewater S3: bucket encryption in {region}",
                                "KeyUsage": "ENCRYPT_DECRYPT", "KeySpec": "SYMMETRIC_DEFAULT", "Tags": kms_tags},
                  f"make a KMS key in {region} (its default key policy: this account)", "kms", region),
        SetupCall("EnableKeyRotation", {"KeyId": NEW_KEY}, f"rotate the {region} key yearly", "kms", region),
        SetupCall("CreateAlias", {"AliasName": settings.kms_alias, "TargetKeyId": NEW_KEY},
                  f"name it {settings.kms_alias}, so the next run finds it", "kms", region),
    ]
    return alias_arn


def _plan_log_bucket(plan: SetupPlan, settings: Settings, client: Any, account: str, region: str) -> str | None:
    name = log_bucket_name(settings, account, region)
    problem = name_problem(name, account != ACCOUNT_PLACEHOLDER)
    if problem or (name.endswith("-an") and not settings.account_regional_names):
        reason = problem or "the -an suffix requires account regional names"
        plan.block(f"Access-log bucket in {region}: {reason}")
        return None
    owner = {"Bucket": name, "ExpectedBucketOwner": account}
    if client is not None:
        try:
            tags = read_set(client("s3", region).get_bucket_tagging(**owner).get("TagSet"))
            if tags.get(TAG_MANAGED_BY) in MARK.setup_marks(settings):
                plan.already.append(f"access-log bucket for {region}: {name} is there")

                def finish() -> None:
                    plan.already.append(f"{name}: a setup that was cut off left it unfinished; this run finishes it")
                    plan.calls.extend(_log_bucket_settings(settings, account, region, name))
                _plan_inventory_writes(plan, settings, client, account, region, name, finish=finish)
                return name
            plan.block(f"There is already a bucket named {name}, and this setup did not make it. To use it for logs, "
                       f"name it in the setting access_log_buckets for {region}")
            return None
        except Exception as e:
            code = error_code(e)
            if code == "NoSuchTagSet":
                # No tags at all: someone else's, or a setup cut off between making it and its tag, the next call.
                plan.block(f"There is already a bucket named {name}, and no tag says this setup made it. To use it for "
                           f"logs, name it in the setting access_log_buckets for {region}. If a setup that stopped "
                           "partway made it just now, it is empty, with no settings of its own. Then give it the tag "
                           f"{TAG_MANAGED_BY}={MARK.setup_mark(settings)} in S3 and run setup again to finish it")
                return None
            if code != "NoSuchBucket":
                why = TR.words(e) or "Check the log_bucket_pattern setting."
                plan.block(f"{name}: cannot use it. {why}")
                return None
    create: dict[str, Any] = {"Bucket": name, "ObjectOwnership": "BucketOwnerEnforced"}
    if settings.account_regional_names:
        create["BucketNamespace"] = "account-regional"
    if region != NO_LOCATION_CONSTRAINT:
        create["CreateBucketConfiguration"] = {"LocationConstraint": region}
    # Its tag comes right after the bucket and its policy last, so that a setup cut off part-way leaves a bucket the
    # next run knows as its own and as unfinished.
    plan.calls += [
        SetupCall("CreateBucket", create, f"make the access-log bucket for {region}", "s3", region),
        SetupCall("PutBucketTagging", {**owner, "Tagging": {"TagSet": [
            {"Key": TAG_MANAGED_BY, "Value": MARK.setup_mark(settings)},
            {"Key": TAG_PURPOSE, "Value": "access-logs"}]}}, "tag it as setup's own", "s3", region),
        *_log_bucket_settings(settings, account, region, name),
    ]
    return name


def _log_bucket_settings(settings: Settings, account: str, region: str, name: str) -> list[SetupCall]:
    """What a new access-log bucket gets once it is made and tagged; its policy last. Each is a whole setting, so
    putting them again on a bucket a cut-off setup left unfinished does no harm."""
    owner = {"Bucket": name, "ExpectedBucketOwner": account}
    policy = tls_only_policy(name)
    policy["Statement"].append(access_log_statement(name, account))
    policy["Statement"].append(inventory_statement(name, account, settings.inventory_prefix))
    if region == lens_region(settings):
        policy["Statement"].append(lens_statement(name, account, region, settings.storage_lens_prefix))
    days = settings.log_retention_days
    return [
        SetupCall("PutPublicAccessBlock", {**owner, "PublicAccessBlockConfiguration": {
            "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True}}, "block public access", "s3", region),
        SetupCall("PutBucketEncryption", {**owner, "ServerSideEncryptionConfiguration": {"Rules": [
            {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}},
            "encrypt (S3-managed keys: S3 logging cannot write with a KMS key)", "s3", region),
        SetupCall("PutBucketLifecycleConfiguration", {**owner, "LifecycleConfiguration": {"Rules": [
            {"ID": "expire-logs", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": days},
             "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7}}]}},
            f"keep logs {days} days", "s3", region),
        SetupCall("PutBucketPolicy", {**owner, "Policy": json.dumps(policy)},
                  "TLS only; only the S3 log, inventory and Storage Lens services may write, for this account", "s3", region),
    ]


def _plan_inventory_writes(plan: SetupPlan, settings: Settings, client: Any, account: str, region: str, name: str,
                           named: bool = False, finish: Callable[[], None] | None = None) -> None:
    """A log bucket setup made, from before inventory reports: add the statement that lets S3 write inventory reports. finish: what
    to do instead for one of setup's own with no policy at all, which is one a cut-off setup never finished."""
    if client is None:
        return
    s3 = client("s3", region)
    owner = {"Bucket": name, "ExpectedBucketOwner": account}
    if named:   # named in the settings: only a bucket setup made is changed
        try:
            tags = read_set(s3.get_bucket_tagging(**owner).get("TagSet"))
        except Exception as e:
            if error_code(e) != "NoSuchTagSet":
                # Not "it was not made by this setup": nobody knows.
                note = (f"{name}: cannot read its tags, so whether this setup made it is not known and it is left as it is. "
                        f"For inventory reports, run setup again when they can be read, or let s3.amazonaws.com write under "
                        f"{settings.inventory_prefix}/ in its policy yourself.")
                plan.already.append(TR.with_words(e, note))
                return
            tags = {}       # no tags at all: not one of setup's own
        if tags.get(TAG_MANAGED_BY) not in MARK.setup_marks(settings):
            plan.already.append(f"{name} was not made by this setup: for inventory reports, let s3.amazonaws.com "
                                f"write under {settings.inventory_prefix}/ in its policy yourself")
            return
    try:
        policy = json.loads(s3.get_bucket_policy(**owner).get("Policy") or "{}")
    except Exception as e:
        if finish is not None and error_code(e) == "NoSuchBucketPolicy":
            finish()
            return
        note = f"{name}: cannot read its policy, so inventory reports cannot be set up."
        plan.refused.append(TR.with_words(e, note))
        return
    wanted = {INVENTORY_SID: (inventory_statement(name, account, settings.inventory_prefix),
                              f"inventory reports (under {settings.inventory_prefix}/)")}
    if region == lens_region(settings):
        wanted[LENS_SID] = (lens_statement(name, account, region, settings.storage_lens_prefix),
                            f"Storage Lens's free daily report (under {settings.storage_lens_prefix}/)")
    missing = {sid: v for sid, v in wanted.items() if not lens_allowed(policy, v[0])}
    for sid, (_, what) in wanted.items():
        if sid not in missing:
            plan.already.append(f"{name}: S3 may write {what.split(' (')[0]}")
    if not missing:
        return
    plan.policies_read[name] = json.loads(json.dumps(policy))      # as it was read: the lines below change it
    policy.setdefault("Version", "2012-10-17")
    policy["Statement"] = [s for s in policy_statements(policy) if s.get("Sid") not in missing] + [
        v[0] for v in missing.values()]
    try:
        sent = policy_size.checked(policy)
    except PlanRefused as e:
        plan.refused.append(f"{name}: {e.problems['grants']}")
        return
    plan.calls.append(SetupCall("PutBucketPolicy", {**owner, "Policy": sent},
                                f"let S3 write {' and '.join(v[1] for v in missing.values())} to {name}",
                                "s3", region))


# ------------------------------------------------------------ apply

@dataclass
class SetupResult:
    """How an apply of a setup plan ended: done, failed or refused, each call made and the words for the person."""

    status: str
    calls: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""
    made: dict[str, str] = field(default_factory=dict)       # placeholder -> what an earlier step of the plan made

    def to_dict(self) -> dict[str, Any]:
        """The result for JSON answers."""
        return {"status": self.status, "message": self.message, "calls": self.calls}


def _stopped_at(call: SetupCall) -> str:
    return f"Stopped at {step_name(call.operation)} in {call.region}. Run setup again: it goes on from what is there."


def apply_setup(plan: SetupPlan, client: Callable[[str, str], Any], account_id: str) -> SetupResult:
    """Make the plan's calls in order; stop at the first failure. A new key's ID fills NEW_KEY for
    the calls after it in the same region."""
    if plan.account_id not in (ACCOUNT_PLACEHOLDER, account_id):
        return SetupResult("refused", message="this setup was planned for another AWS account")
    if plan.blocked:        # something asked for cannot be done: no call at all, not the half that could
        return SetupResult("refused", message="Setup stopped, and nothing was changed. In the way: "
                                              f"{'; '.join(plan.blocked).rstrip('.')}.")
    result = SetupResult("done")
    new_keys: dict[str, str] = {}
    made = result.made             # machine identity: what an earlier step made (NEW_CA, NEW_TRUST_ANCHOR, NEW_PROFILE)
    for call in plan.calls:
        params = json.loads(json.dumps(call.parameters).replace(ACCOUNT_PLACEHOLDER, account_id))
        if call.region in new_keys:
            params = json.loads(json.dumps(params).replace(NEW_KEY, new_keys[call.region]))
        for placeholder, value in made.items():
            params = _fill(params, placeholder, value)
        if call.service == LOCAL:
            from .identity import IdentityError
            try:
                answer = _local(call.operation, params)
            except (IdentityError, OSError, ValueError, KeyError) as e:
                result.calls.append({"operation": call.operation, "region": call.region, "ok": False,
                                     "error": type(e).__name__})
                result.status = "failed"
                why = str(e) if isinstance(e, IdentityError) else type(e).__name__
                result.message = (f"Stopped at {call.operation} on this machine ({why}). Running setup again picks "
                                  "up from what is there.")
                return result
            if call.operation == "MakeMachineIdentity":
                made[NEW_CA] = answer["ca"]
            result.calls.append({"operation": call.operation, "region": call.region, "ok": True})
            continue
        try:
            if call.operation == "UpdateAssumeRolePolicy" and params["RoleName"] in plan.trust_read:
                now = (_live_role(client, params["RoleName"]) or {}).get("AssumeRolePolicyDocument", {})
                if not _same_trust(now, plan.trust_read[params["RoleName"]]):
                    result.calls.append({"operation": call.operation, "region": call.region, "ok": False, "error": "Changed"})
                    result.status = "failed"
                    result.message = (f"Who may use the role {params['RoleName']} changed in AWS while this ran (another "
                                      "computer, perhaps), so that part was not written over. Running setup again picks up "
                                      "from what is there.")
                    return result
            if call.operation == "PutBucketPolicy" and params["Bucket"] in plan.policies_read:
                now = client(call.service, call.region).get_bucket_policy(
                    Bucket=params["Bucket"], ExpectedBucketOwner=account_id).get("Policy")
                if not _same(json.loads(now or "{}"), plan.policies_read[params["Bucket"]]):
                    result.calls.append({"operation": call.operation, "region": call.region, "ok": False, "error": "Changed"})
                    result.status, result.message = "failed", _stopped_at(call)
                    return result
            answer = getattr(client(call.service, call.region), method_name(call.operation))(**params)
        except Exception as e:  # botocore's ClientError, connection errors, a refused call
            result.calls.append({"operation": call.operation, "region": call.region, "ok": False,
                                 "error": error_code(e)})
            result.status = "failed"
            result.message = _stopped_at(call)
            if call.service == "kms" and call.region in new_keys:
                result.message = (f"Stopped at {step_name(call.operation)} in {call.region}. "
                                  "Before you try again, look at the new key in AWS (KMS): its yearly change (rotation) "
                                  "and its name (alias). Without that name, setup may make another key.")
            if unclear(error_code(e)):
                result.message += f" {TR.MAYBE_MADE}"
                if call.operation == "CreateKey":   # setup finds its key by the alias, made after it
                    result.message = (f"Stopped at making the encryption key in {call.region}. {TR.MAYBE_MADE} Look "
                                      "in KMS for a new key with no alias before running setup again: setup would not "
                                      "find it and would make another.")
                return result
            result.message = TR.with_words(e, result.message)
            return result
        failed = (answer or {}).get("Errors") if call.operation == "UpdateCostAllocationTagsStatus" else None
        if failed:  # this call reports each tag key that was not turned on, with a success status
            code = str(failed[0].get("Code", "Error"))
            result.calls.append({"operation": call.operation, "region": call.region, "ok": False, "error": code})
            result.status = "failed"
            result.message = (f"Stopped at {step_name(call.operation)}: {', '.join(e.get('TagKey', '?') for e in failed)} "
                              "not turned on. Run setup again: it goes on from what is there.")
            result.message = TR.explain(result.message, [code])
            return result
        if call.operation == "CreateKey":
            new_keys[call.region] = answer["KeyMetadata"]["KeyId"]
        elif call.operation == "CreateTrustAnchor":
            made[NEW_TRUST_ANCHOR] = answer["trustAnchor"]["trustAnchorArn"]
        elif call.operation == "CreateProfile":
            made[NEW_PROFILE] = answer["profile"]["profileArn"]
        result.calls.append({"operation": call.operation, "region": call.region, "ok": True})
    result.message = "Done." if plan.calls else "Nothing to do."
    return result


def settings_text(lines: dict[str, Any]) -> list[str]:
    """The TOML lines to add to the settings file."""
    def one(v: Any) -> str:
        if isinstance(v, dict):
            return "{ " + ", ".join(f"{json.dumps(k)} = {one(x)}" for k, x in v.items()) + " }"
        if isinstance(v, (list, tuple)):
            return "[" + ", ".join(one(x) for x in v) + "]"
        return json.dumps(v)
    return [f"{k} = {one(v)}" for k, v in lines.items()]


def _scan_permissions(settings):
    from .malware import SERVICE, role
    if not settings or not settings.scan_buckets:
        return []
    return [
        {"Sid": "ReadScans", "Effect": "Allow", "Resource": "*",
         "Action": ["guardduty:ListMalwareProtectionPlans", "guardduty:GetMalwareProtectionPlan"]},
        {"Sid": "StartScans", "Effect": "Allow", "Resource": "*",
         "Action": ["guardduty:CreateMalwareProtectionPlan", "guardduty:TagResource"],
         "Condition": {"StringEquals": {f"aws:RequestTag/{TAG_MANAGED_BY}": MARK.in_rules(settings)}}},
        {"Sid": "ChangeScans", "Effect": "Allow", "Resource": "arn:aws:guardduty:*:*:malware-protection-plan/*",
         "Action": ["guardduty:UpdateMalwareProtectionPlan", "guardduty:DeleteMalwareProtectionPlan"],
         "Condition": {"StringEquals": {f"aws:ResourceTag/{TAG_MANAGED_BY}": MARK.in_rules(settings)}}},
        {"Sid": "PassScanner", "Effect": "Allow", "Resource": role("*"), "Action": ["iam:PassRole"],
         "Condition": {"StringEquals": {"iam:PassedToService": SERVICE}}}]


def _plan_scan_role(plan, settings, client, account, tags):
    from .malware import ROLE, SERVICE
    if ROLE in (settings.role_name, settings.backup_role_name, settings.replication_role_name):
        raise ValueError("the scanner needs its own role")
    trust = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": SERVICE}, "Action": "sts:AssumeRole",
         "Condition": {"StringEquals": {"aws:SourceAccount": account},
                       "ArnLike": {"aws:SourceArn": f"arn:aws:guardduty:*:{account}:malware-protection-plan/*"}}}]}
    buckets = [f"arn:aws:s3:::{b}" for b in settings.scan_buckets]
    rules = f"arn:aws:events:*:{account}:rule/DO-NOT-DELETE-AmazonGuardDutyMalwareProtectionS3*"
    policy = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Resource": rules, "Action": ["events:PutRule", "events:DeleteRule",
         "events:PutTargets", "events:RemoveTargets"], "Condition": {"StringEquals": {"events:ManagedBy": SERVICE}}},
        {"Effect": "Allow", "Resource": rules, "Action": ["events:DescribeRule", "events:ListTargetsByRule"]},
        {"Effect": "Allow", "Resource": buckets, "Action": ["s3:GetBucketNotification", "s3:PutBucketNotification",
                                                             "s3:ListBucket"]},
        {"Effect": "Allow", "Resource": [b + "/malware-protection-resource-validation-object" for b in buckets],
         "Action": ["s3:PutObject"]},
        {"Effect": "Allow", "Resource": [b + "/*" for b in buckets],
         "Action": ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectTagging", "s3:GetObjectVersionTagging",
                    "s3:PutObjectTagging", "s3:PutObjectVersionTagging"]},
        {"Effect": "Allow", "Resource": f"arn:aws:kms:*:{account}:key/*",
         "Action": ["kms:GenerateDataKey", "kms:Decrypt"],
         "Condition": {"StringLike": {"kms:ViaService": "s3.*.amazonaws.com",
                                      "kms:EncryptionContext:aws:s3:arn": buckets + [b + "/*" for b in buckets]}}}]}
    name = "UploadScanning"
    role, current = _live_role_and_permissions(client, ROLE, name)
    if role is None:
        plan.calls.append(SetupCall("CreateRole", {"RoleName": ROLE, "AssumeRolePolicyDocument": json.dumps(trust),
                                    "Tags": tags}, "Make the GuardDuty upload scanning role", "iam"))
    elif not _same_trust(role["AssumeRolePolicyDocument"], trust):
        raise ValueError("the scanner role already exists with different trust")
    if current is None or not _same_policy(current, policy):
        plan.calls.append(_put_permissions(ROLE, name, policy, "Scope scanning to scan_buckets"))
    else:
        plan.already.append("GuardDuty upload scanning role is configured")
