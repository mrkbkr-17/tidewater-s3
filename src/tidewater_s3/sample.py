"""Sample mode: realistic made-up S3 data for every tab, with no AWS at all.

`tw-s3 serve --sample` (or the setting sample = true) serves the same /v1/ answers as a real install, read
from an in-memory made-up account instead of AWS: nine managed buckets in two regions, a month of storage
numbers, a nightly check that found one bucket changed by hand, one bucket over its size limit, the last
24 hours of activity, and two more accounts for All accounts. Group grants (setting group_grants) are on, with
made-up sign-in roles mapped to the made-up groups; a real install's default stays off. Plans are made by the tool's own code and
applying one changes only the made-up account (read back like a real apply), so a demo can be clicked
end to end. Nothing here creates an AWS session: SampleAws has no credentials, no boto3 session and
no network, and every made-up client still sits behind the tool's allow-list.

The data is made up (account numbers from AWS's documentation examples, example.com websites,
invented teams). Pages say "Example data".
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import itertools
import json
import re
import tempfile
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from tidewater_toolkit.apply import method_name
from tidewater_toolkit.aws import GuardedClient, allow_list

from . import denies as DENY
from . import metric_shapes as SHAPES
from . import tags as TAGS
from . import who_sample as WHO_SAMPLE
from .express_name import is_express
from .aws import ALLOWED
from .cors import rule as cors_rule
from . import region_keys as RK
from .grants import policy_statements
from .recipe import BucketRequest, access_log_statement, build_plan, region_short
from .settings import Settings
from .state import State

ACCOUNT = "111122223333"                 # made up (an AWS documentation example number)
MEMBERS = {"analytics": "444455556666", "sandbox": "123456789012"}
# A made-up organization (All accounts from AWS Organizations): the home account, the two members above, and one
# suspended and one closed account, which the tab names and leaves out. Names only; never an email address.
SAMPLE_ORG = [{"Id": ACCOUNT, "Name": "Example shop", "State": "ACTIVE"},
              {"Id": MEMBERS["analytics"], "Name": "Analytics", "State": "ACTIVE"},
              {"Id": MEMBERS["sandbox"], "Name": "Sandbox", "State": "ACTIVE"},
              {"Id": "2" * 12, "Name": "Old marketing", "State": "SUSPENDED"},
              {"Id": "5" * 12, "Name": "Retired test", "State": "CLOSED"}]
SAMPLE_PLUGIN_ID = "s3-sample"
# Made-up people and groups for the owner picker (some own sample buckets, some own none yet).
SAMPLE_PEOPLE = {"ana-ruiz": "Ana Ruiz", "ben-okafor": "Ben Okafor", "chen-li": "Chen Li", "dana-kowal": "Dana Kowal",
                 "eli-moreau": "Eli Moreau"}
SAMPLE_GROUPS = {"sales": "Sales team", "finance": "Finance", "data": "Data platform", "web": "Web team",
                 "ml": "Machine learning", "support": "Customer support", "legal": "Legal"}
# A made-up Identity Center directory (owner list, directory.py): some names also in the settings above.
SAMPLE_DIRECTORY_USERS = ["Ana Ruiz", "Farah Haddad", "Gus Lindqvist", "Hana Sato", "Ivo Petrov", "Samantha Rivera"]
# Sign-in names for some of them: the sample console's made-up Sam Rivera signs in as sam-rivera, which is
# Samantha Rivera here, so the Owner list shows her once, as "Samantha Rivera (you)".
SAMPLE_SIGN_IN = {"Samantha Rivera": "sam-rivera"}
SAMPLE_DIRECTORY_GROUPS = ["Data engineers", "Finance", "Platform admins"]
# Who is in which made-up group (the Access card turns a group into one grant per person).
SAMPLE_MEMBERS = {"Data engineers": ["Ana Ruiz", "Hana Sato", "Ivo Petrov"], "Finance": ["Farah Haddad"],
                  "Platform admins": ["Gus Lindqvist", "Samantha Rivera"]}
SAMPLE_STORE_ID = "d-0000000000"
SAMPLE_INSTANCE = "arn:aws:sso:::instance/ssoins-0000000000000000"
# The made-up account's roles (iam:ListRoles): Identity Center's for three permission sets, one SAML sign-in role
# and one service role (not a sign-in role, so Settings > S3 > Groups does not offer it).
SSO_PATH = "/aws-reserved/sso.amazonaws.com/"
SAMPLE_ROLES = [
    {"RoleName": "AWSReservedSSO_DataEngineer_1a2b3c4d5e6f7a8b", "Path": SSO_PATH},
    {"RoleName": "AWSReservedSSO_AdministratorAccess_9f8e7d6c5b4a3921", "Path": SSO_PATH},
    {"RoleName": "AWSReservedSSO_ViewOnlyAccess_0a1b2c3d4e5f6071", "Path": SSO_PATH},
    {"RoleName": "partner-analysts", "Path": "/", "AssumeRolePolicyDocument": {"Statement": [
        {"Effect": "Allow", "Principal": {"Federated": f"arn:aws:iam::{ACCOUNT}:saml-provider/made-up"},
         "Action": "sts:AssumeRoleWithSAML"}]}},
    {"RoleName": "nightly-export-lambda", "Path": "/service/", "AssumeRolePolicyDocument": {"Statement": [
        {"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]}},
]
# The made-up account's single IAM users (iam:ListUsers), offered after the roles in Who on Give access.
SAMPLE_VPCS = (("vpc-0a1b2c3d4e5f60718", "main"), ("vpc-0f9e8d7c6b5a43210", "reports"))
SAMPLE_IAM_USERS = ["backup-script"]
# Groups mapped to their sign-in role (Settings > S3 > Groups); Finance has none, so it cannot be picked.
SAMPLE_GROUP_ROLES = {"data-engineers": "AWSReservedSSO_DataEngineer_1a2b3c4d5e6f7a8b",
                      "platform-admins": "AWSReservedSSO_AdministratorAccess_9f8e7d6c5b4a3921"}
GB = 1024 ** 3


_ANSWERS = itertools.count(1)


def made_up_ids() -> dict[str, Any]:
    """ResponseMetadata as S3 sends it, with made-up IDs: 16 capitals and digits, and a base64 extended ID."""
    n = next(_ANSWERS)
    request_id = f"STANDIN{n:09X}"
    host_id = base64.b64encode(f"stand-in extended request id {n:08d}".encode()).decode()
    return {"RequestId": request_id, "HostId": host_id,
            "HTTPHeaders": {"x-amz-request-id": request_id, "x-amz-id-2": host_id}}


class SampleError(Exception):
    """Reads like an AWS error to error_code(): the made-up account's own refusals."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.response = {"Error": {"Code": code, "Message": message or code}, "ResponseMetadata": made_up_ids()}


# ---------------------------------------------------------------------------------------------- settings

def sample_plugin_id(base: Settings) -> str:
    """The plug-in id sample mode serves under: s3-sample unless plugin_id was set to something else. install
    plugs in under the same id, or the console's token (made for the id plugged in) is refused by the service."""
    return base.plugin_id if base.plugin_id != "buckets" else SAMPLE_PLUGIN_ID


def sample_settings(base: Settings) -> Settings:
    """The settings sample mode runs with: the person's own choices kept where they are only words
    (names, presets, ports), and everything that names a real AWS thing replaced by a made-up one. Extra tags
    (their values are often cost centres or account names) and the group sign-in roles (a real account's role
    names, mapped to groups the sample does not have) are never carried over (tests/test_sample_pages.py), nor are
    names of real buckets (reserved names, per-bucket size limits; tests/test_sample_data_coverage.py)."""
    kms = {r: f"arn:aws:kms:{r}:{ACCOUNT}:alias/tidewater-buckets" for r in ("us-east-1", "eu-west-1")}
    logs = {r: f"s3-access-logs-{ACCOUNT}-{r}" for r in ("us-east-1", "eu-west-1")}
    return replace(
        base, scan_buckets=(), scan_deny_threats=False, regions=("us-east-1", "eu-west-1"), kms_keys=kms, access_log_buckets=logs,
        layouts=base.layouts or {"lake": ["landing=30", "raw", "curated"]},
        account_id="", role_arn="", org_accounts=dict(MEMBERS), org_accounts_from="organizations", org_role_arn="",
        plugin_id=sample_plugin_id(base),
        backup_role_arn=f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets-backup",
        replication_role_arn=f"arn:aws:iam::{ACCOUNT}:role/tidewater-s3-replication",
        replication_accounts=(MEMBERS["analytics"],), grant_accounts=(MEMBERS["analytics"],),
        owner_people=base.owner_people or dict(SAMPLE_PEOPLE), owner_groups=base.owner_groups or dict(SAMPLE_GROUPS),
        group_roles=dict(SAMPLE_GROUP_ROLES), group_grants=True,
        owner_directory="identity-center", identity_store_id="", identity_center_region="",
        event_accounts=(), extra_tags={}, size_limits={"models-prod-euw1-t8n5": 500},
        # Real bucket names (often with the account number in them) never reach the sample: the names nobody may
        # use and the per-bucket size limits are the sample's own.
        reserved_names=(),
        # The made-up storage reading is from this morning: kept for two days so the sample never reads it again,
        # and a made-up $60 budget so the Overview's cost card shows its bar.
        stats_refresh_hours=max(base.stats_refresh_hours, 48), monthly_budget_dollars=base.monthly_budget_dollars or 60)


# ---------------------------------------------------------------------------------------------- the made-up account

STORE = {  # put method -> (kept as, argument)
    "put_public_access_block": ("pab", "PublicAccessBlockConfiguration"),
    "put_bucket_ownership_controls": ("ownership", "OwnershipControls"),
    "put_bucket_encryption": ("encryption", "ServerSideEncryptionConfiguration"),
    "put_bucket_versioning": ("versioning", "VersioningConfiguration"),
    "put_bucket_lifecycle_configuration": ("lifecycle", "LifecycleConfiguration"),
    "put_bucket_policy": ("policy", "Policy"),
    "put_bucket_tagging": ("tagging", "Tagging"),
    "put_bucket_logging": ("logging", "BucketLoggingStatus"),
    "put_bucket_cors": ("cors", "CORSConfiguration"),
    "put_bucket_replication": ("replication", "ReplicationConfiguration"),
    "put_bucket_notification_configuration": ("notification", "NotificationConfiguration"),
    "put_object_lock_configuration": ("object_lock", "ObjectLockConfiguration"),
    "put_bucket_request_payment": ("request_payment", "RequestPaymentConfiguration"),
    "put_bucket_accelerate_configuration": ("accelerate", "AccelerateConfiguration"),
}
READ = {  # get method -> (kept as, how the answer wraps it, error when none)
    "get_public_access_block": ("pab", "PublicAccessBlockConfiguration", "NoSuchPublicAccessBlockConfiguration"),
    "get_bucket_ownership_controls": ("ownership", "OwnershipControls", "OwnershipControlsNotFoundError"),
    "get_bucket_encryption": ("encryption", "ServerSideEncryptionConfiguration",
                              "ServerSideEncryptionConfigurationNotFoundError"),
    "get_bucket_versioning": ("versioning", None, None),
    "get_bucket_lifecycle_configuration": ("lifecycle", None, "NoSuchLifecycleConfiguration"),
    "get_bucket_policy": ("policy", "Policy", "NoSuchBucketPolicy"),
    "get_bucket_tagging": ("tagging", None, "NoSuchTagSet"),
    "get_bucket_logging": ("logging", None, None),
    "get_bucket_cors": ("cors", None, "NoSuchCORSConfiguration"),
    "get_bucket_replication": ("replication", "ReplicationConfiguration", "ReplicationConfigurationNotFoundError"),
    "get_bucket_notification_configuration": ("notification", None, None),
    "get_bucket_accelerate_configuration": ("accelerate", None, None),
    "get_object_lock_configuration": ("object_lock", "ObjectLockConfiguration",
                                      "ObjectLockConfigurationNotFoundError"),
}
DELETE = {"delete_bucket_cors": "cors", "delete_bucket_replication": "replication"}
BY_ID = {  # id-keyed configurations: (kept as, argument, list key)
    "metrics": ("metrics", "MetricsConfiguration", "MetricsConfigurationList"),
    "intelligent_tiering": ("tiering", "IntelligentTieringConfiguration", "IntelligentTieringConfigurationList"),
    "inventory": ("inventory", "InventoryConfiguration", "InventoryConfigurationList"),
}


class World:
    """One made-up account: its buckets and their settings, AWS Backup plans, KMS grants and the
    storage profile behind the made-up CloudWatch numbers."""

    def __init__(self, account: str, now: Callable[[], datetime]) -> None:
        self.account = account
        self.now = now
        self.one_call = threading.RLock()     # each made-up call is whole, as AWS's are, when pages ask at once
        self.buckets: dict[str, dict[str, Any]] = {}
        self.profiles: dict[str, dict[str, Any]] = {}     # bucket -> storage profile (sizes, growth, requests)
        self.lens_configs: dict[tuple[str, str], dict[str, Any]] = {}
        self.report_files: dict[str, dict[str, bytes]] = {}   # log bucket -> key -> an inventory report's file
        self.backup_plans: dict[str, dict[str, Any]] = {}
        self.grants: list[dict[str, Any]] = []
        self.key_policies: dict[str, str] = {}             # region -> the region key's policy (JSON text)
        self.key_states: dict[str, dict[str, Any] | str] = {}   # key as asked for -> what differs in KMS's answer, or its error
        self.roles: dict[str, dict[str, Any] | str] = {}   # role name -> what differs in IAM's answer, or its error
        self.failed_copies: dict[tuple[str, str, str], int] = {}   # (bucket, destination, rule ID) -> yesterday's count
        self.waiting_copies: dict[tuple[str, str, str], tuple[int, int]] = {}   # the same -> yesterday's most waiting, seconds behind
        self.findings: dict[str, list[dict[str, Any]]] = {}   # region -> Access Analyzer findings
        self.jobs: dict[str, dict[str, Any]] = {}
        self.job_tokens: dict[str, str] = {}              # ClientRequestToken -> the job it made
        self.scans = {}
        self.permissions: dict[str, list[Any]] | None = None   # everyone's permissions (who_sample.py); None: the role may not read them
        self.account_block: dict[str, bool] | None = None   # the account's own Block Public Access; None: never set
        self.seed_errors: list[str] = []
        self.access_points: dict[tuple[str, str], dict[str, Any]] = {}   # (region, name) -> the point
        self.multi_region: list[dict[str, Any]] = []                     # Multi-Region Access Points (read only)
        # Table buckets: (region, name) -> the bucket (settings, tags, namespaces -> table names); the Glue
        # catalog of the analytics services integration per region.
        self.table_buckets: dict[tuple[str, str], dict[str, Any]] = {}
        self.catalogs: dict[str, dict[str, Any]] = {}
        # Extra made-up buckets (serve --sample --sample-buckets N): their specs, as BUCKETS'.
        self.scale: list[dict[str, Any]] = []
        # Names S3 holds that are not this account's buckets: another
        # account's bucket (name -> its account and region), and a bucket deleted here (name -> region and when).
        self.others: dict[str, dict[str, str]] = {}
        self.deleted: dict[str, tuple[str, datetime]] = {}
        # What a bucket holds, entry by entry, where a count (profiles) is not enough: bucket -> {"Versions": [...],
        # "DeleteMarkers": [...], "Uploads": [...]} as S3 lists them.
        self.held: dict[str, dict[str, list[dict[str, Any]]]] = {}
        # Explicit denies the made-up policies hold, as AWS words them: action -> the kind of policy, like "service control
        # policy" ("" when AWS does not say). A bucket's own policy and the key's count by themselves.
        self.denied: dict[str, str] = {}
        self.role_arn = ""      # the role calls are made on, for a policy that names it

    def refuse_denied(self, service: str, region: str, name: str, kw: dict[str, Any]) -> None:
        """AWS's refusal when a policy explicitly denies this call."""
        from .setup import IAM_ACTION
        operation = "".join(part.title() for part in name.split("_"))
        action = IAM_ACTION.get(operation, f"s3:{operation}") if service == "s3" else f"{service}:{operation}"
        resource, policy = "*", None
        if service == "s3" and kw.get("Bucket") in self.buckets:
            resource = f"arn:aws:s3:::{kw['Bucket']}"
            policy = self.buckets[kw["Bucket"]]["config"].get("policy")
        elif service == "kms" and region in self.key_policies:
            resource, policy = str(kw.get("KeyId")), self.key_policies[region]
        kind = self.denied.get(action)
        if kind is None and policy and any(
                DENY.judge(st, action, resource, self.role_arn, self.account, region) for st in policy_statements(DENY.as_policy(policy))):
            kind = "resource-based policy"
        if kind is not None:
            raise SampleError("AccessDenied" if service == "s3" else "AccessDeniedException",
                              f"User: arn:aws:sts::{self.account}:assumed-role/made-up-role/made-up-session is not authorized to "
                              f'perform: {action} on resource: "{resource}" with an explicit deny' + (f" in a {kind}" if kind else ""))

    def bucket(self, name: str) -> dict[str, Any]:
        """One made-up bucket, or S3's error for a name that is another account's or not there."""
        if name in self.others:         # as S3: another account's bucket is there, and not ours to read
            raise SampleError("AccessDenied", "Access Denied")
        if name not in self.buckets:
            raise SampleError("NoSuchBucket", f"The specified bucket does not exist: {name}")
        return self.buckets[name]

    def add(self, name: str, region: str, created: datetime | None = None, lock: bool = False) -> dict[str, Any]:
        """Put an empty bucket in the account: no settings yet, as a bucket S3 just made. lock: made with object lock."""
        b = {"region": region, "created": created or self.now(), "config": {}, "by_id": {}, "lock_enabled": lock}
        self.buckets[name] = b
        return b


SCAN_SYSTEM_TAG = "aws:guardduty:malware-protection-enabled"


def _system_tags_kept(bucket: dict[str, Any], tagging: dict[str, Any]) -> None:
    """As S3 does: a new tag set must keep the bucket's system tags (aws:) and may not add any; every other tag
    keeps S3's count, key and value limits, one per key, and an empty value is taken while an empty key is not."""
    have = {t["Key"]: t.get("Value") or "" for t in (bucket["config"].get("tagging") or {}).get("TagSet", [])
            if str(t.get("Key", "")).lower().startswith("aws:")}
    tag_set = tagging.get("TagSet", [])
    if not isinstance(tag_set, list):
        raise SampleError("MalformedXML", "The XML you provided was not well-formed or did not validate against our published schema")
    sent: dict[str, str] = {}
    own: list[tuple[str, str]] = []
    for t in tag_set:
        if not isinstance(t, dict) or not isinstance(t.get("Key"), str):
            raise SampleError("MalformedXML", "The XML you provided was not well-formed or did not validate against our published schema")
        key, value = t["Key"], t.get("Value", "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise SampleError("InvalidTag", "Tag value must be text")
        if key.lower().startswith("aws:"):
            sent[key] = value
        else:
            own.append((key, value))
    for key in have:
        if key not in sent:
            raise SampleError("InvalidTag", "System tags cannot be removed by requester")
    for key, value in sent.items():
        if key not in have:
            raise SampleError("InvalidTag", "Your TagKey cannot be prefixed with aws:")
        if have[key] != value:
            raise SampleError("InvalidTag", "System tags cannot be changed by requester")
    if len(own) > 50:      # AWS's own tags do not count
        raise SampleError("BadRequest", "Bucket tag count cannot be greater than 50")
    seen: set[str] = set()
    for key, value in own:
        # A key or value written with a separate accent (as another tool might have put on the bucket) is judged as
        # the letter it makes, as the tool itself does; what S3 does not take is refused.
        if why := TAGS.pair_problem(TAGS.NAMES.composed(key), TAGS.NAMES.composed(value)):
            raise SampleError("InvalidTag", why)
        if key in seen:
            raise SampleError("InvalidTag", f"Duplicate tag key: {key}")
        seen.add(key)


CORS_METHODS = ("GET", "PUT", "HEAD", "POST", "DELETE")
CORS_MAX_RULES = 100


def _cors_kept(config: Any) -> dict[str, Any]:
    """As S3 does: a CORS configuration has 1 to 100 rules; each rule names at least one origin and one method
    from S3's five, an ID of at most 255 characters, and origins and headers with at most one * each. The
    configuration is checked whole before it is kept, so a refused put leaves the old rules in place."""
    malformed = "The XML you provided was not well-formed or did not validate against our published schema"
    if not isinstance(config, dict):
        raise SampleError("MalformedXML", malformed)
    rules = config.get("CORSRules")
    if not isinstance(rules, list) or not rules:
        raise SampleError("MalformedXML", "A CORS configuration needs at least one rule")
    if len(rules) > CORS_MAX_RULES:
        raise SampleError("MalformedXML",
                          f"A bucket can have at most {CORS_MAX_RULES} CORS rules, not {len(rules)}")
    for r in rules:
        if not isinstance(r, dict):
            raise SampleError("MalformedXML", malformed)
        rule_id = r.get("ID")
        if rule_id is not None:
            if not isinstance(rule_id, str):
                raise SampleError("MalformedXML", malformed)
            if len(rule_id) > 255:
                raise SampleError("MalformedXML", "A CORS rule ID can be at most 255 characters")
        max_age = r.get("MaxAgeSeconds")
        if max_age is not None and (isinstance(max_age, bool) or not isinstance(max_age, int) or max_age < 0):
            raise SampleError("MalformedXML", "MaxAgeSeconds must be a whole number of seconds, 0 or more")
        methods = r.get("AllowedMethods")
        if not isinstance(methods, list) or not methods:
            raise SampleError("MalformedXML",
                              "Each CORS rule needs at least one method: GET, PUT, HEAD, POST or DELETE")
        for method in methods:
            if not isinstance(method, str) or method not in CORS_METHODS:
                raise SampleError("MalformedXML",
                                  f"{method!r} is not a CORS method: use GET, PUT, HEAD, POST or DELETE")
        origins = r.get("AllowedOrigins")
        if not isinstance(origins, list) or not origins:
            raise SampleError("MalformedXML", "Each CORS rule needs at least one origin")
        for origin in origins:
            if not isinstance(origin, str) or not origin:
                raise SampleError("MalformedXML", "A CORS origin must be text, not empty")
            if origin.count("*") > 1:
                raise SampleError("MalformedXML", f"An origin can have at most one *: {origin!r}")
        for key in ("AllowedHeaders", "ExposeHeaders"):
            headers = r.get(key)
            if headers is None:
                continue
            if not isinstance(headers, list):
                raise SampleError("MalformedXML", malformed)
            for header in headers:
                if not isinstance(header, str) or not header:
                    raise SampleError("MalformedXML", "A CORS header must be text, not empty")
                if header.count("*") > 1:
                    raise SampleError("MalformedXML", f"A header can have at most one *: {header!r}")
    return copy.deepcopy(config)


def _owner(world: World, kw: dict[str, Any]) -> None:
    owner = kw.get("ExpectedBucketOwner")
    if owner is not None and owner != world.account:
        raise SampleError("AccessDenied", "Access Denied")


class FakeS3:
    """The S3 calls the tool makes, answered from the made-up account (bucket settings only; there are
    no objects to read, only a count for each bucket)."""

    def __init__(self, world: World, region: str) -> None:
        self.w, self.region = world, region

    def list_buckets(self, MaxBuckets: int | None = None, ContinuationToken: str = "", **kw: Any) -> dict[str, Any]:
        """As S3: pages of MaxBuckets with a token for the rest, and each bucket's region only when the request has
        a parameter (S3's API reference, Bucket.BucketRegion)."""
        names = sorted(n for n in self.w.buckets if not is_express(n))
        if ContinuationToken:
            names = [n for n in names if n > ContinuationToken.removeprefix("made-up-next:")]
        page = names[:MaxBuckets] if MaxBuckets else names
        asked = bool(MaxBuckets or ContinuationToken or kw)
        out: dict[str, Any] = {"Buckets": [
            {"Name": n, "CreationDate": self.w.buckets[n]["created"],
             **({"BucketRegion": self.w.buckets[n]["region"]} if asked else {})} for n in page]}
        if len(page) < len(names):
            out["ContinuationToken"] = "made-up-next:" + page[-1]
        return out

    def list_directory_buckets(self, **kw):
        """The high-speed buckets (S3 Express One Zone) of this client's region."""
        return {"Buckets": [{"Name": n, "CreationDate": b["created"]} for n, b in self.w.buckets.items()
                            if is_express(n) and b["region"] == self.region]}

    def get_bucket_location(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """As S3: no name for us-east-1."""
        _owner(self.w, kw)
        r = self.w.bucket(Bucket)["region"]
        return {"LocationConstraint": None if r == "us-east-1" else r}

    def create_bucket(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """As S3: a name in use is refused, and a deleted one's for a while in another region."""
        if Bucket in self.w.buckets:
            raise SampleError("BucketAlreadyOwnedByYou", "You already own this bucket")
        if Bucket in self.w.others:
            raise SampleError("BucketAlreadyExists", "The requested bucket name is not available. The bucket namespace "
                                                     "is shared by all users of the system. Please select a different name "
                                                     "and try again.")
        region = (kw.get("CreateBucketConfiguration") or {}).get("LocationConstraint") or "us-east-1"
        if Bucket in self.w.deleted:
            # As S3: a deleted bucket's name is held for a while before it can be made in another region (here: an
            # hour); in its own region it can be made again at once.
            was, at = self.w.deleted[Bucket]
            if was != region and (self.w.now() - at).total_seconds() < 3600:
                raise SampleError("OperationAborted", "A conflicting conditional operation is currently in progress "
                                                      "against this resource. Please try again.")
            del self.w.deleted[Bucket]
        self.w.add(Bucket, region, lock=bool(kw.get("ObjectLockEnabledForBucket")))
        if is_express(Bucket):
            self.w.buckets[Bucket]["region"] = self.region
            tags = (kw.get("CreateBucketConfiguration") or {}).get("Tags") or []
            _system_tags_kept(self.w.buckets[Bucket], {"TagSet": tags})
            self.w.buckets[Bucket]["config"]["tagging"] = {"TagSet": copy.deepcopy(tags)}
        return {"Location": f"/{Bucket}"}

    def delete_bucket(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """As S3: only an empty bucket without access points. The name is then held for a while."""
        _owner(self.w, kw)
        self.w.bucket(Bucket)
        held = self.w.held.get(Bucket, {})
        if self.w.profiles.get(Bucket, {}).get("objects") or held.get("Versions") or held.get("DeleteMarkers"):
            raise SampleError("BucketNotEmpty", "The bucket you tried to delete is not empty")
        if any(p["Bucket"] == Bucket for p in self.w.access_points.values()):
            raise SampleError("BucketHasAccessPointsAttached", "The bucket you tried to delete has access points attached")
        region = self.w.buckets[Bucket]["region"]
        del self.w.buckets[Bucket]
        self.w.deleted[Bucket] = (region, self.w.now())
        self.w.profiles.pop(Bucket, None)
        self.w.held.pop(Bucket, None)
        return {}

    def list_object_versions(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """What the bucket holds (World.held); one made-up version and more to come where only a count is known."""
        _owner(self.w, kw)
        self.w.bucket(Bucket)
        if self.w.profiles.get(Bucket, {}).get("objects"):
            return {"Versions": [{"Key": "made-up/object-1.csv", "VersionId": "1", "IsLatest": True}],
                    "IsTruncated": True}
        held = self.w.held.get(Bucket, {})
        rows = sorted(((e["Key"], i, kind, e) for kind in ("Versions", "DeleteMarkers")
                       for i, e in enumerate(held.get(kind, []))), key=lambda r: r[:3])
        page = rows[:kw.get("MaxKeys", 1000)]
        out: dict[str, Any] = {"IsTruncated": len(page) < len(rows)}
        for _, _, kind, e in page:
            out.setdefault(kind, []).append(dict(e))
        return out

    def list_multipart_uploads(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """The unfinished uploads a test put in the bucket (World.held)."""
        _owner(self.w, kw)
        self.w.bucket(Bucket)
        uploads = self.w.held.get(Bucket, {}).get("Uploads", [])
        return {"IsTruncated": False, **({"Uploads": [dict(u) for u in uploads]} if uploads else {})}

    def _accelerate_refused(self, Bucket: str) -> None:
        """As S3: no transfer acceleration for a directory bucket, a name with dots or a partition without it."""
        b = self.w.bucket(Bucket)
        if is_express(Bucket) or b["region"].startswith(("cn-", "us-gov-", "us-iso")):
            raise SampleError("NotImplemented", "A header you provided implies functionality that is not implemented")
        if "." in Bucket:
            raise SampleError("InvalidRequest", "S3 Transfer Acceleration is not supported for buckets with periods (.) in their names")

    def put_bucket_accelerate_configuration(self, Bucket: str, AccelerateConfiguration: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """As S3: refused where the bucket cannot have transfer acceleration, and for a status that is none."""
        _owner(self.w, kw)
        self._accelerate_refused(Bucket)
        if AccelerateConfiguration.get("Status") not in ("Enabled", "Suspended"):
            raise SampleError("MalformedXML", "The XML you provided was not well-formed or did not validate against our published schema")
        self.w.bucket(Bucket)["config"]["accelerate"] = {"Status": AccelerateConfiguration["Status"]}
        return {}

    def get_bucket_accelerate_configuration(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """As S3: an empty answer where it was never set; a name with dots reads as never set (it cannot be)."""
        _owner(self.w, kw)
        b = self.w.bucket(Bucket)
        if is_express(Bucket) or b["region"].startswith(("cn-", "us-gov-", "us-iso")):
            self._accelerate_refused(Bucket)
        return copy.deepcopy(b["config"].get("accelerate", {}))

    def get_bucket_request_payment(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """As S3: every bucket has an answer, also one where nobody set it."""
        _owner(self.w, kw)
        return {"Payer": "BucketOwner", **self.w.bucket(Bucket)["config"].get("request_payment", {})}

    def get_bucket_versioning(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """As S3: Status and, when configured, MFADelete (Enabled or Disabled)."""
        _owner(self.w, kw)
        return copy.deepcopy(self.w.bucket(Bucket)["config"].get("versioning") or {})

    def put_bucket_versioning(self, Bucket: str, VersioningConfiguration: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """As S3: changing versioning or MFA delete on an MFA delete bucket needs the MFA header; MFA delete cannot
        be turned on while a lifecycle configuration is on the bucket."""
        _owner(self.w, kw)
        b = self.w.bucket(Bucket)
        old = b["config"].get("versioning") or {}
        status = VersioningConfiguration.get("Status")
        if status not in ("Enabled", "Suspended"):
            raise SampleError("MalformedXML", "The XML you provided was not well-formed or did not validate against our published schema")
        mfa = VersioningConfiguration.get("MFADelete")
        if mfa is not None and mfa not in ("Enabled", "Disabled"):
            raise SampleError("MalformedXML", "The XML you provided was not well-formed or did not validate against our published schema")
        mfa_on = old.get("MFADelete") == "Enabled"
        changes_status = status != old.get("Status")
        changes_mfa = mfa is not None and (mfa == "Enabled") != mfa_on
        if (mfa_on and (changes_status or changes_mfa)) or (mfa == "Enabled" and not mfa_on) or (mfa == "Disabled" and mfa_on):
            if not kw.get("MFA"):
                raise SampleError("InvalidRequest", "The request is missing an MFA header, or the MFA header is invalid.")
        if mfa == "Enabled":
            if (b["config"].get("lifecycle") or {}).get("Rules"):
                raise SampleError("InvalidBucketState",
                                  "Mfa Authentication is not supported on a bucket with lifecycle configuration. "
                                  "Delete lifecycle configuration before enabling Mfa Authentication.")
            b["config"]["versioning"] = {"Status": status, "MFADelete": "Enabled"}
        elif mfa == "Disabled":
            b["config"]["versioning"] = {"Status": status}
        else:
            b["config"]["versioning"] = {"Status": status, **({"MFADelete": "Enabled"} if mfa_on else {})}
        return {}

    def put_bucket_lifecycle_configuration(self, Bucket: str, LifecycleConfiguration: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """As S3: no lifecycle configuration on a bucket with MFA delete on."""
        _owner(self.w, kw)
        b = self.w.bucket(Bucket)
        if (b["config"].get("versioning") or {}).get("MFADelete") == "Enabled":
            raise SampleError("InvalidBucketState",
                              "MFA Delete is enabled on this bucket; S3 Lifecycle is not supported on a bucket with "
                              "MFA Delete enabled. Disable MFA Delete first.")
        b["config"]["lifecycle"] = copy.deepcopy(LifecycleConfiguration)
        return {}

    def get_bucket_acl(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        """As S3: the owner's own grant, and what else the bucket's ACL holds (none in the sample's own buckets)."""
        _owner(self.w, kw)
        owner = {"ID": hashlib.sha256(self.w.account.encode()).hexdigest()}
        mine = {"Grantee": {"Type": "CanonicalUser", **owner}, "Permission": "FULL_CONTROL"}
        return {"Owner": owner, "Grants": [mine, *copy.deepcopy(self.w.bucket(Bucket)["config"].get("acl", []))]}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name in STORE:
            key, arg = STORE[name]

            def put(Bucket: str, **kw: Any) -> dict[str, Any]:
                _owner(self.w, kw)
                b = self.w.bucket(Bucket)
                if key == "object_lock" and not b["lock_enabled"]:
                    # As S3 does today: an existing bucket may turn object lock on only while versioning is on.
                    if (b["config"].get("versioning") or {}).get("Status") != "Enabled":
                        raise SampleError("InvalidBucketState",
                                          "Versioning must be 'Enabled' on the bucket to apply a Object Lock configuration")
                    b["lock_enabled"] = True
                if key == "tagging":
                    _system_tags_kept(b, kw[arg])
                value = _cors_kept(kw[arg]) if key == "cors" else copy.deepcopy(kw[arg])
                if key == "ownership" and b["config"].get("acl") and any(
                        r.get("ObjectOwnership") == "BucketOwnerEnforced" for r in kw[arg].get("Rules", [])):
                    raise SampleError("InvalidBucketAclWithObjectOwnership",
                                      "Bucket cannot have ACLs set with ObjectOwnership's BucketOwnerEnforced setting")
                b["config"][key] = value
                return {}
            return put
        if name in READ:
            key, wrap, missing = READ[name]

            def get(Bucket: str, **kw: Any) -> dict[str, Any]:
                _owner(self.w, kw)
                b = self.w.bucket(Bucket)
                if key not in b["config"]:
                    if missing:
                        raise SampleError(missing)
                    return {}
                value = copy.deepcopy(b["config"][key])
                return {wrap: value} if wrap else value
            return get
        if name in DELETE:
            def delete(Bucket: str, **kw: Any) -> dict[str, Any]:
                _owner(self.w, kw)
                self.w.bucket(Bucket)["config"].pop(DELETE[name], None)
                return {}
            return delete
        for part, (key, arg, list_key) in BY_ID.items():
            if name == f"put_bucket_{part}_configuration":
                def put_id(Bucket: str, Id: str, key: str = key, arg: str = arg, **kw: Any) -> dict[str, Any]:
                    _owner(self.w, kw)
                    self.w.bucket(Bucket)["by_id"].setdefault(key, {})[Id] = copy.deepcopy(kw[arg])
                    return {}
                return put_id
            if name == f"get_bucket_{part}_configuration":
                def get_id(Bucket: str, Id: str, key: str = key, arg: str = arg, **kw: Any) -> dict[str, Any]:
                    _owner(self.w, kw)
                    got = self.w.bucket(Bucket)["by_id"].get(key, {}).get(Id)
                    if got is None:
                        raise SampleError("NoSuchConfiguration", "The specified configuration does not exist.")
                    return {arg: copy.deepcopy(got)}
                return get_id
            if name == f"delete_bucket_{part}_configuration":
                def delete_id(Bucket: str, Id: str, key: str = key, **kw: Any) -> dict[str, Any]:
                    _owner(self.w, kw)
                    self.w.bucket(Bucket)["by_id"].get(key, {}).pop(Id, None)
                    return {}
                return delete_id
            if name == f"list_bucket_{part}_configurations":
                def list_id(Bucket: str, key: str = key, list_key: str = list_key, **kw: Any) -> dict[str, Any]:
                    _owner(self.w, kw)
                    found = self.w.bucket(Bucket)["by_id"].get(key, {})
                    return {list_key: [copy.deepcopy(v) for _, v in sorted(found.items())], "IsTruncated": False}
                return list_id
        raise SampleError("NotImplemented", f"sample mode does not answer {name}")


METRICS_FILTER = "EntireBucket"     # the request-metrics configuration tw-s3 turns on (stats.METRICS_ID)


class FakeCloudWatch:
    """GetMetricData for S3's daily storage numbers (and request numbers where turned on), from each
    bucket's made-up profile: steady growth with a little day-to-day wobble, no randomness."""

    def __init__(self, world: World) -> None:
        self.w = world

    def get_metric_data(self, MetricDataQueries: list[dict[str, Any]], StartTime: datetime, EndTime: datetime,
                        **kw: Any) -> dict[str, Any]:
        """One number a day for each query, up to yesterday, as S3's daily numbers are."""
        days = []
        t = StartTime.replace(hour=0, minute=0, second=0, microsecond=0)
        while t < EndTime:
            days.append(t)
            t += timedelta(days=1)
        today = self.w.now().replace(hour=0, minute=0, second=0, microsecond=0)
        out = []
        for q in MetricDataQueries:
            stat = q["MetricStat"]
            dims = {d["Name"]: d["Value"] for d in stat["Metric"]["Dimensions"]}
            if SHAPES.problem(q) or dims.get("FilterId", METRICS_FILTER) != METRICS_FILTER:
                # As CloudWatch does: a query whose dimensions are not the metric's own (or a filter nobody
                # made) gets no numbers and no error.
                out.append({"Id": q["Id"], "Timestamps": [], "Values": [], "StatusCode": "Complete"})
                continue
            name, metric = dims.get("BucketName", ""), stat["Metric"]["MetricName"]
            if stat["Metric"]["Namespace"] == "AWS/GuardDuty/MalwareProtection":
                out.append({"Id": q["Id"], "Values": [84 if metric == "CompletedScanCount" else 1],
                            "StatusCode": "Complete"})
                continue
            if metric == "OperationsFailedReplication":
                n = self.w.failed_copies.get((dims["SourceBucket"], dims["DestinationBucket"], dims["RuleId"]))
                out.append({"Id": q["Id"], "Timestamps": [today - timedelta(days=1)] if n else [],
                            "Values": [float(n)] if n else [], "StatusCode": "Complete"})
                continue
            if metric in ("OperationsPendingReplication", "ReplicationLatency"):
                lag = self.w.waiting_copies.get((dims["SourceBucket"], dims["DestinationBucket"], dims["RuleId"]))
                out.append({"Id": q["Id"], "Timestamps": [today - timedelta(days=1)] if lag else [],
                            "Values": [float(lag[metric == "ReplicationLatency"])] if lag else [], "StatusCode": "Complete"})
                continue
            prof = self.w.profiles.get(name)
            value_at = None if prof is None else _metric_fn(prof, metric, dims)
            stamps, values = [], []
            if value_at is not None:
                created = prof.get("since_days", 400)
                for d in days:
                    if d >= today:                   # S3 reports a day late
                        continue
                    age = (today - d).days           # 1 = yesterday
                    if age > created:
                        continue
                    stamps.append(d)
                    values.append(value_at(age))
            out.append({"Id": q["Id"], "Timestamps": stamps, "Values": values, "StatusCode": "Complete"})
        return {"MetricDataResults": out}


@lru_cache(maxsize=None)     # a few storage types and metrics by 455 days: 2,000 buckets ask millions of times
def _wobble(seed: str, age: int) -> float:
    h = int(hashlib.sha256(f"{seed}:{age}".encode()).hexdigest()[:8], 16)
    return (h / 0xFFFFFFFF - 0.5) * 2      # -1 .. 1, the same every time


def _metric_fn(prof: dict[str, Any], metric: str, dims: dict[str, str]) -> Callable[[int], float] | None:
    """One bucket's daily number as a function of the day's age, 1 for yesterday (None: the bucket has no such number),
    looked up once per query rather than once a day (2,000 made-up buckets ask for about 11 million days)."""
    keep = 1 - prof.get("growth", 0.0)
    if metric == "BucketSizeBytes":
        kind = dims.get("StorageType", "")
        gb = prof.get("sizes", {}).get(kind)
        if gb is None:
            return None
        back = prof.get("back")      # (days ago, share): that share of Standard was in Infrequent Access until then
        if back and kind in ("StandardStorage", "StandardIAStorage"):
            was, share = prof["sizes"]["StandardStorage"], back[1] if kind == "StandardIAStorage" else -back[1]
            return lambda age: max((gb + (was * share if age > back[0] else 0.0)) * keep ** (age - 1), 0.0) * GB
        return lambda age: max(gb * keep ** (age - 1) * (1 + 0.004 * _wobble(kind, age)), 0.0) * GB
    if metric == "NumberOfObjects":
        n = prof.get("objects")
        return None if n is None else (lambda age: float(round(n * keep ** (age - 1))))
    base = prof.get("requests", {}).get(metric)
    if base is None:
        return None
    weekday0 = prof.get("weekday0", 0)
    return lambda age: float(round(base * (0.35 if (weekday0 - age) % 7 in (5, 6) else 1.0)
                                   * (1 + 0.15 * _wobble(metric, age))))


def _sample_id(kind: str, name: str) -> str:
    """A made-up Identity Center ID for a sample user or group."""
    return f"{kind}-" + name.lower().replace(" ", "-")


def _as_kms_keeps(doc: dict[str, Any]) -> dict[str, Any]:
    """A key policy the way KMS may hand it back: same meaning, other order and shape."""
    def shuffle(v: Any) -> Any:
        if isinstance(v, list):
            return v[0] if len(v) == 1 else list(reversed(v))
        return v
    out = dict(doc)
    statements = []
    for s in doc.get("Statement", []):
        s = {k: shuffle(v) for k, v in reversed(list(s.items()))}
        if isinstance(s.get("Condition"), dict):
            s["Condition"] = {op: {k: shuffle(v) for k, v in reversed(list(keys.items()))}
                              for op, keys in reversed(list(s["Condition"].items()))}
        statements.append(s)
    out["Statement"] = statements
    return out


class FakeService:
    """The few calls the tool makes to other services: AWS Backup plans, KMS grants, IAM Access Analyzer,
    the notification targets' existence checks and S3 Batch Operations jobs."""

    def __init__(self, world: World, service: str, region: str) -> None:
        self.w, self.service, self.region = world, service, region

    # IAM Identity Center (owner list): one made-up directory, one page per list; IAM: the account's roles.
    def get_paginator(self, name: str) -> Any:
        """The lists the tool reads page by page: sign-in directory, roles, users and VPCs. One page each."""
        pages = {
            "list_instances": lambda **kw: [{"Instances": [{"IdentityStoreId": SAMPLE_STORE_ID,
                                                            "InstanceArn": SAMPLE_INSTANCE}]}],
            "list_roles": lambda **kw: [{"Roles": [{**r, "Arn": f"arn:aws:iam::{self.w.account}:role{r['Path']}{r['RoleName']}"}
                                                   for r in SAMPLE_ROLES]}],
            # iam:ListUsers (Who on Give access): the account's single IAM users; identitystore's: the directory's people.
            "list_users": (lambda **kw: [{"Users": [{"UserName": n, "Path": "/",
                                                     "Arn": f"arn:aws:iam::{self.w.account}:user/{n}"}
                                                    for n in SAMPLE_IAM_USERS]}]) if self.service == "iam" else
                          lambda **kw: [{"Users": [{"UserName": SAMPLE_SIGN_IN.get(n, n.lower().replace(" ", ".")),
                                                    "UserId": _sample_id("u", n),
                                                    "DisplayName": n} for n in SAMPLE_DIRECTORY_USERS]}],
            "list_groups": lambda **kw: [{"Groups": [{"DisplayName": n, "GroupId": _sample_id("g", n)}
                                                     for n in SAMPLE_DIRECTORY_GROUPS]}],
            "list_group_memberships": lambda GroupId="", **kw: [{"GroupMemberships": [
                {"MemberId": {"UserId": _sample_id("u", m)}} for g, ms in SAMPLE_MEMBERS.items()
                if _sample_id("g", g) == GroupId for m in ms]}],
            # ec2:DescribeVpcs (Network on New access point): two private networks in every region.
            "describe_vpcs": lambda **kw: [{"Vpcs": [{"VpcId": i, "Tags": [{"Key": "Name", "Value": n}]} for i, n in SAMPLE_VPCS]}],
        }
        if name not in pages:
            raise SampleError("InvalidRequest", f"no sample paginator {name}")

        class _Pages:
            def paginate(self, **kw: Any) -> Any:
                return pages[name](**kw)
        return _Pages()

    # AWS Organizations: the made-up organization's accounts, two a page so paging is used.
    def list_accounts(self, NextToken: str = "", **kw: Any) -> dict[str, Any]:
        """The made-up organization, two accounts a page."""
        start = int(NextToken or 0)
        page = SAMPLE_ORG[start:start + 2]
        more = start + 2 < len(SAMPLE_ORG)
        return {"Accounts": [{**a, "Arn": f"arn:aws:organizations::{ACCOUNT}:account/o-example/{a['Id']}"} for a in page],
                **({"NextToken": str(start + 2)} if more else {})}

    # AWS Backup
    def list_backup_plans(self, **kw: Any) -> dict[str, Any]:
        """The backup plans of this client's region."""
        return {"BackupPlansList": [{"BackupPlanId": i, "BackupPlanName": p["BackupPlanName"],
                                     "BackupPlanArn": f"arn:aws:backup:{self.region}:{self.w.account}:backup-plan:{i}"}
                                    for i, p in sorted(self.w.backup_plans.items()) if p["region"] == self.region]}

    def get_backup_plan(self, BackupPlanId: str, **kw: Any) -> dict[str, Any]:
        """One plan as it was made."""
        p = self._plan(BackupPlanId)
        return {"BackupPlanId": BackupPlanId, "BackupPlan": copy.deepcopy(p["body"])}

    def list_backup_selections(self, BackupPlanId: str, **kw: Any) -> dict[str, Any]:
        """What one plan backs up, by ID and name only."""
        return {"BackupSelectionsList": [{"SelectionId": i, "SelectionName": s["SelectionName"], "BackupPlanId": BackupPlanId}
                                         for i, s in sorted(self._plan(BackupPlanId)["selections"].items())]}

    def get_backup_selection(self, BackupPlanId: str, SelectionId: str, **kw: Any) -> dict[str, Any]:
        """One selection whole, with the buckets it names."""
        s = self._plan(BackupPlanId)["selections"].get(SelectionId)
        if s is None:
            raise SampleError("ResourceNotFoundException")
        return {"BackupSelection": copy.deepcopy(s), "SelectionId": SelectionId, "BackupPlanId": BackupPlanId}

    def create_backup_plan(self, BackupPlan: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """Keep a new plan in this region, still without selections."""
        i = f"sample-plan-{len(self.w.backup_plans) + 1}"
        self.w.backup_plans[i] = {"region": self.region, "BackupPlanName": BackupPlan["BackupPlanName"],
                                  "body": copy.deepcopy(BackupPlan), "selections": {}, "tags": dict(kw.get("BackupPlanTags") or {})}
        return {"BackupPlanId": i}

    def update_backup_plan(self, BackupPlanId: str, BackupPlan: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """Put a new body in a plan; its selections stay."""
        self._plan(BackupPlanId)["body"] = copy.deepcopy(BackupPlan)
        return {"BackupPlanId": BackupPlanId}

    def delete_backup_plan(self, BackupPlanId: str, **kw: Any) -> dict[str, Any]:
        """Remove a plan. Unlike AWS, one that still has selections goes too."""
        self._plan(BackupPlanId)
        del self.w.backup_plans[BackupPlanId]
        return {"BackupPlanId": BackupPlanId}

    def create_backup_selection(self, BackupPlanId: str, BackupSelection: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """Add what a plan backs up."""
        p = self._plan(BackupPlanId)
        i = f"sample-selection-{len(p['selections']) + 1}"
        p["selections"][i] = copy.deepcopy(BackupSelection)
        return {"SelectionId": i, "BackupPlanId": BackupPlanId}

    def delete_backup_selection(self, BackupPlanId: str, SelectionId: str, **kw: Any) -> dict[str, Any]:
        """Take one selection out of a plan; one that is not there is no error."""
        self._plan(BackupPlanId)["selections"].pop(SelectionId, None)
        return {}

    def _plan(self, ident: str) -> dict[str, Any]:
        if ident not in self.w.backup_plans:
            raise SampleError("ResourceNotFoundException", "the backup plan does not exist")
        return self.w.backup_plans[ident]

    # IAM: every role asked for is there and trusted by S3, unless World.roles says otherwise.
    def get_role(self, RoleName: str, **kw: Any) -> dict[str, Any]:
        """Every role is there and trusted by S3, unless World.roles says otherwise."""
        from .setup import replication_trust
        role = self.w.roles.get(RoleName, {})
        if isinstance(role, str):
            raise SampleError(role)
        return {"Role": {"RoleName": RoleName, "Arn": f"arn:aws:iam::{self.w.account}:role/{RoleName}",
                         "AssumeRolePolicyDocument": replication_trust(self.w.account), **role}}

    # Who can open a bucket (who_read.py): the made-up people of serve --sample (who_sample.py); without them the made-up
    # role has not got the permission yet, so the sample shows that state.
    def get_account_authorization_details(self, Filter: Any = (), **kw: Any) -> dict[str, Any]:
        """Everyone's permissions, or a refusal in an account made without them."""
        if self.w.permissions is None:
            raise SampleError("AccessDenied", "the made-up role may not read the account's permissions")
        return copy.deepcopy(WHO_SAMPLE.page(self.w.permissions, list(Filter)))

    def simulate_principal_policy(self, ActionNames: Any = (), **kw: Any) -> dict[str, Any]:
        """AWS's own second answer: it agrees with everything here (the made-up organization sets no limits)."""
        if self.w.permissions is None:
            raise SampleError("AccessDenied", "the made-up role may not ask that")
        return {"IsTruncated": False, "EvaluationResults": [
            {"EvalActionName": a, "EvalDecision": "allowed", "MissingContextValues": [],
             "OrganizationsDecisionDetail": {"AllowedByOrganizations": True}} for a in ActionNames]}

    # KMS
    def describe_key(self, KeyId: str, **kw: Any) -> dict[str, Any]:
        """Every key works, unless World.key_states says otherwise; another account's is refused."""
        from . import key_health as KEYS
        state = KEYS.standin_state(self.w.key_states, str(KeyId)) or {}
        if isinstance(state, str):
            raise SampleError(state)
        _, owner = KEYS.parts(str(KeyId))
        if owner and owner != self.w.account and not state:
            raise SampleError("AccessDeniedException", "the made-up key is another account's")   # as KMS without a grant
        if str(KeyId).startswith("arn:aws:kms:") and ":key/" in str(KeyId):
            arn = str(KeyId)
        else:
            arn = KEYS.standin_arn(self.region, self.w.account)
        kstate = state.get("KeyState", "Enabled") if isinstance(state, dict) else "Enabled"
        return {"KeyMetadata": {"KeyId": arn.rsplit("/", 1)[1], "Arn": arn, "KeyManager": "CUSTOMER",
                                "KeyState": kstate, "Enabled": kstate == "Enabled", **state}}

    def list_grants(self, KeyId: str, **kw: Any) -> dict[str, Any]:
        """The grants of this region, whichever key is asked for: there is one key a region."""
        return {"Grants": [copy.deepcopy(g) for g in self.w.grants if g["region"] == self.region], "Truncated": False}

    def create_grant(self, **kw: Any) -> dict[str, Any]:
        """Keep a grant; the same request gets the same ID."""
        gid = hashlib.sha256(json.dumps(kw, sort_keys=True, default=str).encode()).hexdigest()[:32]
        self.w.grants.append({**copy.deepcopy(kw), "GrantId": gid, "region": self.region,
                              "KeyId": kw.get("KeyId", "")})
        return {"GrantId": gid, "GrantToken": "made-up"}

    def revoke_grant(self, KeyId: str, GrantId: str, **kw: Any) -> dict[str, Any]:
        """Remove a grant; one that is not there is no error."""
        self.w.grants = [g for g in self.w.grants if g["GrantId"] != GrantId]
        return {}

    def get_key_policy(self, KeyId: str, PolicyName: str = "default", **kw: Any) -> dict[str, Any]:
        """The region key's policy, KMS's default one when none was put. As KMS: not by alias."""
        if ":alias/" in KeyId:
            raise SampleError("NotFoundException", "GetKeyPolicy takes a key ID or ARN, not an alias")
        default = {"Version": "2012-10-17", "Id": "key-default-1", "Statement": [
            {"Sid": "Enable IAM User Permissions", "Effect": "Allow",
             "Principal": {"AWS": f"arn:aws:iam::{self.w.account}:root"}, "Action": "kms:*", "Resource": "*"}]}
        return {"Policy": self.w.key_policies.get(self.region) or json.dumps(default), "PolicyName": PolicyName}

    def put_key_policy(self, KeyId: str, Policy: str, PolicyName: str = "default", **kw: Any) -> dict[str, Any]:
        """Keep a key policy, refused when it would lock the account out; given back in another order, as KMS may."""
        if ":alias/" in KeyId or kw.get("BypassPolicyLockoutSafetyCheck"):
            raise SampleError("InvalidRequest", "sample mode takes a key ARN and keeps the lockout check")
        doc = json.loads(Policy)
        if not any(s.get("Principal", {}).get("AWS") == f"arn:aws:iam::{self.w.account}:root"
                   for s in doc.get("Statement", [])):
            raise SampleError("MalformedPolicyDocumentException", "the new key policy would lock the account out")
        # Like KMS, hand it back in its own shape: condition operators and keys in another order, lists of
        # values reversed, one-item lists as plain values, pretty-printed.
        self.w.key_policies[self.region] = json.dumps(_as_kms_keeps(doc), indent=2)
        return {}

    # IAM Access Analyzer (read only)
    def list_analyzers(self, **kw: Any) -> dict[str, Any]:
        """One free analyzer (outside access) in each region."""
        return {"analyzers": [{"arn": f"arn:aws:access-analyzer:{self.region}:{self.w.account}:analyzer/account-analyzer",
                               "name": "account-analyzer", "type": "ACCOUNT", "status": "ACTIVE"}]}

    def list_findings_v2(self, **kw: Any) -> dict[str, Any]:
        """The findings whose bucket the filter names, by ID only."""
        wanted = json.dumps(kw.get("filter", {}))
        return {"findings": [{"id": f["id"]} for f in self.w.findings.get(self.region, []) if f["bucket"] in wanted]}

    def get_finding_v2(self, id: str, **kw: Any) -> dict[str, Any]:
        """One finding whole."""
        for f in self.w.findings.get(self.region, []):
            if f["id"] == id:
                return copy.deepcopy(f["doc"])
        raise SampleError("ResourceNotFoundException")

    def get_public_access_block(self, AccountId: str, **kw: Any) -> dict[str, Any]:
        """S3 Control's: the account's own block."""
        if AccountId != self.w.account:
            raise SampleError("AccessDenied", "Access Denied")
        if self.w.account_block is None:
            raise SampleError("NoSuchPublicAccessBlockConfiguration")
        return {"PublicAccessBlockConfiguration": dict(self.w.account_block)}

    def get_storage_lens_configuration(self, ConfigId: str, **kw: Any) -> dict[str, Any]:
        """One S3 Storage Lens configuration, S3's error when there is none."""
        config = self.w.lens_configs.get((self.region, ConfigId))
        if config is None:
            raise SampleError("NoSuchConfiguration")
        return {"StorageLensConfiguration": copy.deepcopy(config)}

    def put_storage_lens_configuration(self, ConfigId: str, StorageLensConfiguration: dict[str, Any],
                                       **kw: Any) -> dict[str, Any]:
        """Keep a Storage Lens configuration. No report ever follows (hidden_cost has the figures)."""
        self.w.lens_configs[self.region, ConfigId] = copy.deepcopy(StorageLensConfiguration)
        return {}

    def delete_storage_lens_configuration(self, ConfigId: str, **kw: Any) -> dict[str, Any]:
        """Remove one; one that is not there is no error."""
        self.w.lens_configs.pop((self.region, ConfigId), None)
        return {}

    # Notification targets: each made-up target exists, but for one topic
    def get_queue_url(self, QueueName: str, **kw: Any) -> dict[str, Any]:
        """Every queue asked for is there."""
        return {"QueueUrl": f"https://sqs.{self.region}.amazonaws.com/{kw.get('QueueOwnerAWSAccountId', self.w.account)}/{QueueName}"}

    def get_topic_attributes(self, TopicArn: str, **kw: Any) -> dict[str, Any]:
        """Every topic is there but SAMPLE_GONE_TOPIC."""
        if TopicArn.endswith(":" + SAMPLE_GONE_TOPIC):
            raise SampleError("NotFound", "Topic does not exist")
        return {"Attributes": {"TopicArn": TopicArn}}

    def get_function_concurrency(self, FunctionName: str, **kw: Any) -> dict[str, Any]:
        """Every function is there, with no limit of its own."""
        return {}

    def describe_rule(self, Name: str, **kw: Any) -> dict[str, Any]:
        """Every EventBridge rule is there and on."""
        return {"Name": Name, "State": "ENABLED"}

    # S3 Batch Operations (the one-time copy of replication's --existing)
    # Jobs are kept as S3 keeps them: a made one is Active with nothing counted
    # yet, or Suspended when it asks for a yes; a test sets Status, ProgressSummary, FailureReasons or Report by hand.
    # The same ClientRequestToken gives the same job, as S3's does.
    def create_job(self, **kw: Any) -> dict[str, Any]:
        """Keep a new job: Suspended when it waits for a yes, else Active, with nothing counted yet."""
        token = kw.get("ClientRequestToken")
        if token and token in self.w.job_tokens:
            return {"JobId": self.w.job_tokens[token]}
        jid = f"sample-job-{len(self.w.jobs) + 1}"
        if token:
            self.w.job_tokens[token] = jid
        self.w.jobs[jid] = {"JobId": jid, "Status": "Suspended" if kw.get("ConfirmationRequired") else "Active",
                            "Priority": kw.get("Priority", 10), "Description": kw.get("Description", ""),
                            "Operation": kw.get("Operation", {}), "ConfirmationRequired": bool(kw.get("ConfirmationRequired")),
                            "Report": kw.get("Report", {"Enabled": False}), "RoleArn": kw.get("RoleArn", ""),
                            "CreationTime": self.w.now(),
                            "ProgressSummary": {"TotalNumberOfTasks": 0, "NumberOfTasksSucceeded": 0, "NumberOfTasksFailed": 0}}
        return {"JobId": jid}

    def list_jobs(self, AccountId: str, **kw: Any) -> dict[str, Any]:
        """The jobs in pages of MaxResults, with the fields S3 lists."""
        if AccountId != self.w.account:
            raise SampleError("AccessDenied", "Access Denied")
        keys = ("JobId", "Description", "Operation", "Priority", "Status", "CreationTime", "TerminationDate", "ProgressSummary")
        found = [{k: copy.deepcopy(j[k]) for k in keys if k in j} for j in self.w.jobs.values()]
        size = int(kw.get("MaxResults") or 1000)
        start = int(kw.get("NextToken") or 0)
        page = {"Jobs": found[start:start + size]}
        if start + size < len(found):
            page["NextToken"] = str(start + size)
        return page

    def describe_job(self, AccountId: str, JobId: str, **kw: Any) -> dict[str, Any]:
        """One job whole."""
        if AccountId != self.w.account:
            raise SampleError("AccessDenied", "Access Denied")
        if JobId not in self.w.jobs:
            raise SampleError("NotFoundException", "The specified job does not exist")
        return {"Job": copy.deepcopy(self.w.jobs[JobId])}

    # S3 Access Points: points in this region, their policies and tags; Multi-Region Access Points, listed only.
    def _point(self, Name: str) -> dict[str, Any]:
        point = self.w.access_points.get((self.region, Name))
        if point is None:
            raise SampleError("NoSuchAccessPoint", f"no access point {Name}")
        return point

    def _point_by_arn(self, arn: str) -> dict[str, Any]:
        for p in self.w.access_points.values():
            if p["AccessPointArn"] == arn:
                return p
        raise SampleError("NoSuchAccessPoint", "no such access point")

    def list_access_points(self, AccountId: str, Bucket: str = "", **kw: Any) -> dict[str, Any]:
        """This region's points, all or one bucket's, without policies and tags as S3 lists them."""
        found = [p for (r, _), p in sorted(self.w.access_points.items()) if r == self.region
                 and (not Bucket or p["Bucket"] == Bucket)]
        return {"AccessPointList": [{k: copy.deepcopy(p[k]) for k in ("Name", "NetworkOrigin", "Bucket",
                                     "AccessPointArn", "BucketAccountId", *(("VpcConfiguration",) if "VpcConfiguration" in p else ()))}
                                    for p in found]}

    def get_access_point(self, AccountId: str, Name: str, **kw: Any) -> dict[str, Any]:
        """One point's settings; its policy and tags have calls of their own."""
        p = self._point(Name)
        return {k: copy.deepcopy(v) for k, v in p.items() if k not in ("Policy", "Tags")}

    def get_access_point_policy(self, AccountId: str, Name: str, **kw: Any) -> dict[str, Any]:
        """One point's policy, S3's error when it has none."""
        p = self._point(Name)
        if not p.get("Policy"):
            raise SampleError("NoSuchAccessPointPolicy")
        return {"Policy": p["Policy"]}

    def _ap_list_tags_for_resource(self, AccountId: str, ResourceArn: str, **kw: Any) -> dict[str, Any]:
        return {"Tags": [{"Key": k, "Value": v} for k, v in sorted(self._point_by_arn(ResourceArn)["Tags"].items())]}

    def create_access_point(self, AccountId: str, Name: str, Bucket: str, **kw: Any) -> dict[str, Any]:
        """Make a point on a bucket that is there; all public access blocked unless asked otherwise."""
        if (self.region, Name) in self.w.access_points:
            raise SampleError("AccessPointAlreadyOwnedByYou")
        self.w.bucket(Bucket)
        arn = f"arn:aws:s3:{self.region}:{AccountId}:accesspoint/{Name}"
        point = {"Name": Name, "Bucket": Bucket, "BucketAccountId": kw.get("BucketAccountId", AccountId),
                 "NetworkOrigin": "VPC" if kw.get("VpcConfiguration") else "Internet", "AccessPointArn": arn,
                 "PublicAccessBlockConfiguration": copy.deepcopy(kw.get("PublicAccessBlockConfiguration") or {
                     "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True,
                     "RestrictPublicBuckets": True}),
                 "Policy": "", "Tags": {t["Key"]: t["Value"] for t in kw.get("Tags") or []}}
        if kw.get("VpcConfiguration"):
            point["VpcConfiguration"] = copy.deepcopy(kw["VpcConfiguration"])
        self.w.access_points[self.region, Name] = point
        return {"AccessPointArn": arn, "Alias": f"{Name}-made-up-s3alias"}

    def delete_access_point(self, AccountId: str, Name: str, **kw: Any) -> dict[str, Any]:
        """Remove a point with its policy and tags."""
        self._point(Name)
        del self.w.access_points[self.region, Name]
        return {}

    def put_access_point_policy(self, AccountId: str, Name: str, Policy: str, **kw: Any) -> dict[str, Any]:
        """Put a point's whole policy."""
        self._point(Name)["Policy"] = Policy
        return {}

    def _ap_tag_resource(self, AccountId: str, ResourceArn: str, Tags: list[dict[str, str]], **kw: Any) -> dict[str, Any]:
        self._point_by_arn(ResourceArn)["Tags"].update({t["Key"]: t["Value"] for t in Tags})
        return {}

    def untag_resource(self, AccountId: str, ResourceArn: str, TagKeys: list[str], **kw: Any) -> dict[str, Any]:
        """Take tags off an access point; a key it does not have is no error."""
        tags = self._point_by_arn(ResourceArn)["Tags"]
        for k in TagKeys:
            tags.pop(k, None)
        return {}

    def list_multi_region_access_points(self, AccountId: str, **kw: Any) -> dict[str, Any]:
        """As S3: answered in us-west-2 only."""
        if self.region != "us-west-2":
            raise SampleError("InvalidRequest", "Multi-Region Access Points are read in us-west-2")
        return {"AccessPoints": copy.deepcopy(self.w.multi_region)}

    # Tagging calls share their names between S3 Control (access points) and S3 Tables.
    def list_tags_for_resource(self, **kw: Any) -> dict[str, Any]:
        """The tags of a high-speed bucket, a table bucket or an access point, by the ARN or this client's service."""
        if kw.get("ResourceArn", "").startswith("arn:aws:s3express:"):
            bucket = kw["ResourceArn"].split("/")[-1]
            return {"Tags": copy.deepcopy(self.w.bucket(bucket)["config"]["tagging"]["TagSet"])}
        return {"s3tables": self._tb_list_tags_for_resource}.get(
            self.service, self._ap_list_tags_for_resource)(**kw)

    def tag_resource(self, **kw: Any) -> dict[str, Any]:
        """Add tags to a table bucket or an access point, by this client's service."""
        return {"s3tables": self._tb_tag_resource}.get(
            self.service, self._ap_tag_resource)(**kw)

    # S3 Tables (table buckets): settings, namespaces and table names only; there is no table data here at all.
    def _tb(self, arn: str) -> dict[str, Any]:
        m = re.fullmatch(r"arn:aws:s3tables:([a-z0-9-]+):([0-9]{12}):bucket/([a-z0-9-]+)", arn or "")
        found = self.w.table_buckets.get((self.region, m[3])) if m and m[1] == self.region and m[2] == self.w.account else None
        if found is None:
            raise SampleError("NotFoundException", "The specified table bucket does not exist.")
        return found

    def list_table_buckets(self, prefix: str = "", **kw: Any) -> dict[str, Any]:
        """This region's table buckets whose names start with prefix."""
        return {"tableBuckets": [{k: b[k] for k in ("arn", "name", "createdAt")} | {
            "ownerAccountId": self.w.account, "tableBucketId": b["id"], "type": "customer"}
            for (r, n), b in sorted(self.w.table_buckets.items()) if r == self.region and n.startswith(prefix)]}

    def get_table_bucket(self, tableBucketARN: str, **kw: Any) -> dict[str, Any]:
        """One table bucket: its ARN, name, owner and when it was made."""
        b = self._tb(tableBucketARN)
        return {k: b[k] for k in ("arn", "name", "createdAt")} | {"ownerAccountId": self.w.account,
                                                                   "tableBucketId": b["id"], "type": "customer"}

    def get_table_bucket_encryption(self, tableBucketARN: str, **kw: Any) -> dict[str, Any]:
        """The encryption it was made with."""
        return {"encryptionConfiguration": copy.deepcopy(self._tb(tableBucketARN)["encryption"])}

    def get_table_bucket_maintenance_configuration(self, tableBucketARN: str, **kw: Any) -> dict[str, Any]:
        """Its clean-up of files no table uses."""
        b = self._tb(tableBucketARN)
        return {"tableBucketARN": b["arn"], "configuration": {"icebergUnreferencedFileRemoval": copy.deepcopy(b["maintenance"])}}

    def get_table_bucket_storage_class(self, tableBucketARN: str, **kw: Any) -> dict[str, Any]:
        """The storage class its new tables get."""
        return {"storageClassConfiguration": {"storageClass": self._tb(tableBucketARN)["storage_class"]}}

    def list_namespaces(self, tableBucketARN: str, **kw: Any) -> dict[str, Any]:
        """The namespaces of one table bucket, by name."""
        return {"namespaces": [{"namespace": [ns], "createdAt": self.w.now(), "ownerAccountId": self.w.account}
                               for ns in sorted(self._tb(tableBucketARN)["namespaces"])]}

    def list_tables(self, tableBucketARN: str, **kw: Any) -> dict[str, Any]:
        """Every table's name in one table bucket, all namespaces at once."""
        b = self._tb(tableBucketARN)
        return {"tables": [{"name": t, "namespace": [ns], "type": "customer", "tableARN": f"{b['arn']}/table/{ns}.{t}"}
                           for ns, names in sorted(b["namespaces"].items()) for t in sorted(names)]}

    def create_table_bucket(self, name: str, encryptionConfiguration: dict[str, Any] | None = None,
                            storageClassConfiguration: dict[str, Any] | None = None,
                            tags: dict[str, str] | None = None, **kw: Any) -> dict[str, Any]:
        """Make a table bucket with S3's defaults for what is not given."""
        if (self.region, name) in self.w.table_buckets:
            raise SampleError("ConflictException", "The table bucket already exists.")
        arn = f"arn:aws:s3tables:{self.region}:{self.w.account}:bucket/{name}"
        self.w.table_buckets[self.region, name] = {
            "arn": arn, "name": name, "createdAt": self.w.now(), "id": _sample_id("tb", name),
            "encryption": copy.deepcopy(encryptionConfiguration or {"sseAlgorithm": "AES256"}),
            "storage_class": (storageClassConfiguration or {}).get("storageClass", "STANDARD"),
            # S3's default for a new table bucket: file removal on, 3 and 10 days.
            "maintenance": {"status": "enabled", "settings": {"icebergUnreferencedFileRemoval": {
                "unreferencedDays": 3, "nonCurrentDays": 10}}},
            "tags": dict(tags or {}), "namespaces": {}}
        return {"arn": arn}

    def delete_table_bucket(self, tableBucketARN: str, **kw: Any) -> dict[str, Any]:
        """As S3: only one without namespaces."""
        b = self._tb(tableBucketARN)
        if b["namespaces"]:
            raise SampleError("ConflictException", "The table bucket is not empty.")
        del self.w.table_buckets[self.region, b["name"]]
        return {}

    def put_table_bucket_maintenance_configuration(self, tableBucketARN: str, type: str, value: dict[str, Any],
                                                   **kw: Any) -> dict[str, Any]:
        """Put the clean-up of files no table uses; no other kind is known here."""
        if type != "icebergUnreferencedFileRemoval":
            raise SampleError("BadRequestException", "unknown maintenance type")
        self._tb(tableBucketARN)["maintenance"] = copy.deepcopy(value)
        return {}

    def create_namespace(self, tableBucketARN: str, namespace: list[str], **kw: Any) -> dict[str, Any]:
        """Add an empty namespace."""
        b = self._tb(tableBucketARN)
        if namespace[0] in b["namespaces"]:
            raise SampleError("ConflictException", "The namespace already exists.")
        b["namespaces"][namespace[0]] = []
        return {"tableBucketARN": b["arn"], "namespace": list(namespace)}

    def delete_namespace(self, tableBucketARN: str, namespace: str, **kw: Any) -> dict[str, Any]:
        """As S3: only one without tables."""
        b = self._tb(tableBucketARN)
        if b["namespaces"].get(namespace):
            raise SampleError("ConflictException", "The namespace is not empty.")
        b["namespaces"].pop(namespace, None)
        return {}

    def _tb_list_tags_for_resource(self, resourceArn: str, **kw: Any) -> dict[str, Any]:
        return {"tags": dict(self._tb(resourceArn)["tags"])}

    def _tb_tag_resource(self, resourceArn: str, tags: dict[str, str], **kw: Any) -> dict[str, Any]:
        self._tb(resourceArn)["tags"].update(tags)
        return {}

    # Glue: only the analytics services integration's catalog (s3tablescatalog).
    def get_catalog(self, CatalogId: str, **kw: Any) -> dict[str, Any]:
        """The analytics integration's catalog, Glue's error when it is off in this region."""
        cat = self.w.catalogs.get(self.region)
        if cat is None or CatalogId not in (cat["Name"], f"{self.w.account}:{cat['Name']}"):
            raise SampleError("EntityNotFoundException", "Catalog not found.")
        return {"Catalog": copy.deepcopy(cat)}

    def create_catalog(self, Name: str, CatalogInput: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """Turn the analytics integration on in this region."""
        if self.region in self.w.catalogs:
            raise SampleError("AlreadyExistsException", "Catalog already exists.")
        self.w.catalogs[self.region] = {"Name": Name, **copy.deepcopy(CatalogInput)}
        return {}

    def delete_catalog(self, CatalogId: str, **kw: Any) -> dict[str, Any]:
        """Turn the analytics integration off in this region."""
        self.get_catalog(CatalogId)
        del self.w.catalogs[self.region]
        return {}

    def list_malware_protection_plans(self):
        """This region's malware scan plans, by ID."""
        return {"MalwareProtectionPlans": [{"MalwareProtectionPlanId": i} for i, (r, _) in self.w.scans.items()
                                           if r == self.region]}

    def get_malware_protection_plan(self, MalwareProtectionPlanId):
        """One scan plan whole."""
        return copy.deepcopy(self.w.scans[MalwareProtectionPlanId][1])

    def create_malware_protection_plan(self, **kw):
        """Start scanning a bucket, and mark it with GuardDuty's system tag."""
        bucket = kw["ProtectedResource"]["S3Bucket"]["BucketName"]
        ident = _sample_id("scan", bucket)
        self.w.scans[ident] = self.region, copy.deepcopy(dict(kw, Status="ACTIVE"))
        # As GuardDuty does: it marks the bucket with a system tag of its own.
        if bucket in self.w.buckets:
            tags = self.w.buckets[bucket]["config"].setdefault("tagging", {"TagSet": []})["TagSet"]
            if not any(t["Key"] == SCAN_SYSTEM_TAG for t in tags):
                tags.append({"Key": SCAN_SYSTEM_TAG, "Value": ""})
        return {"MalwareProtectionPlanId": ident}

    def update_malware_protection_plan(self, MalwareProtectionPlanId, ProtectedResource, **kw):
        """Change a scan plan: the bucket settings given replace those it had."""
        current = self.w.scans[MalwareProtectionPlanId][1]
        current.update(kw)
        current["ProtectedResource"]["S3Bucket"].update(ProtectedResource["S3Bucket"])
        return {}

    def delete_malware_protection_plan(self, MalwareProtectionPlanId):
        """Stop scanning, and take GuardDuty's tag off the bucket."""
        _, gone = self.w.scans.pop(MalwareProtectionPlanId)
        bucket = self.w.buckets.get(gone["ProtectedResource"]["S3Bucket"]["BucketName"])
        if bucket and "tagging" in bucket["config"]:
            tagging = bucket["config"]["tagging"]
            tagging["TagSet"] = [t for t in tagging["TagSet"] if t["Key"] != SCAN_SYSTEM_TAG]
        return {}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raise SampleError("NotImplemented", f"sample mode does not answer {self.service} {name}")


class _OneAtATime:
    """A made-up client whose calls wait for each other: serve answers several pages at once, and a list must not
    change while another call goes through it."""

    def __init__(self, raw: Any, lock: Any, refuse: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self._raw, self._lock, self._refuse = raw, lock, refuse

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._raw, name)
        if not callable(found):
            return found

        def call(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                if self._refuse is not None:
                    self._refuse(name, kwargs)
                return found(*args, **kwargs)
        return call


class _ReportFiles:
    """The inventory report files in a made-up log bucket (World.report_files), listed and read as S3 does."""

    def __init__(self, world: World) -> None:
        self.w = world

    def _files(self, bucket: str) -> dict[str, bytes]:
        self.w.bucket(bucket)
        return self.w.report_files.get(bucket, {})

    def list_objects_v2(self, Bucket: str, Prefix: str, Delimiter: str | None = None, **kw: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"Contents": [], "CommonPrefixes": []}
        folders = set()
        for key, body in sorted(self._files(Bucket).items()):
            if not key.startswith(Prefix):
                continue
            head, slash, _ = key[len(Prefix):].partition(Delimiter or "/")
            if Delimiter and slash:
                folders.add(Prefix + head + slash)
            else:
                out["Contents"].append({"Key": key, "Size": len(body)})
        out["CommonPrefixes"] = [{"Prefix": f} for f in sorted(folders)]
        return out

    def get_object(self, Bucket: str, Key: str, **kw: Any) -> dict[str, Any]:
        files = self._files(Bucket)
        if Key not in files:
            raise SampleError("NoSuchKey", "The specified key does not exist.")
        return {"Body": io.BytesIO(files[Key])}


class SampleAws:
    """Stands in for AwsAccess in sample mode: the same methods, answered from the made-up account.
    It never makes a boto3 session, so it cannot reach AWS whatever credentials are around."""

    profile = None
    role_arn = None
    sample = True

    def __init__(self, world: World, members: dict[str, World] | None = None) -> None:
        self.world = world
        self.members = members or {}
        self._allowed = allow_list(ALLOWED)
        self._clients: dict[tuple[str, str], Any] = {}

    def account_id(self) -> str:
        """The made-up account's number."""
        return self.world.account

    def session(self) -> Any:
        """Always an error: there is no sign-in behind the sample."""
        raise RuntimeError("sample mode has no AWS session")

    def client(self, service: str, region: str) -> Any:
        """The made-up client for a service in a region, behind the same allow-list as a real one."""
        key = (service, region)
        if key not in self._clients:
            raw: Any = (FakeS3(self.world, region) if service == "s3" else
                        FakeCloudWatch(self.world) if service == "cloudwatch" else
                        FakeService(self.world, service, region))
            def refuse(name: str, kw: dict[str, Any]) -> None:
                self.world.refuse_denied(service, region, name, kw)

            self._clients[key] = GuardedClient(_OneAtATime(raw, self.world.one_call, refuse), service,
                                               self._allowed.get(service, frozenset()))
        return self._clients[key]

    def s3(self, region: str) -> Any:
        """The made-up S3 client of a region."""
        return self.client("s3", region)

    def cloudwatch(self, region: str) -> Any:
        """The made-up CloudWatch client of a region."""
        return self.client("cloudwatch", region)

    def inventory_reader(self, region: str, bucket: str, folder: str) -> Any:
        """Reads the made-up inventory reports, as a live install reads its own."""
        from .inventory_health import InventoryReader
        return InventoryReader(_OneAtATime(_ReportFiles(self.world), self.world.one_call), bucket, folder)

    def hidden_cost(self, names: list[str]) -> dict[str, Any]:
        """Made-up old versions and unfinished uploads for the Overview's Hidden cost card (a live install reads
        these from S3 Storage Lens's free daily report): a small share of each bucket's Standard storage."""
        from .prices import price
        old = sum(self.world.profiles.get(n, {}).get("sizes", {}).get("StandardStorage", 0.0) * 0.21 for n in names)
        parts = sum(self.world.profiles.get(n, {}).get("sizes", {}).get("StandardStorage", 0.0) * 0.018
                    for n in names if n.startswith(("crm-", "models-")))
        rate = price("us-east-1", "StandardStorage")
        return {"old_versions": {"gb": round(old, 1), "dollars": round(old * rate, 2)},
                "unfinished_uploads": {"gb": round(parts, 1), "dollars": round(parts * rate, 2)}}

    def empty_buckets(self, names: list[str]) -> set[str]:
        """The made-up buckets that hold nothing (a live install knows them from S3's daily report)."""
        return {n for n in names if self.world.profiles.get(n, {}).get("sizes") == {}}

    def for_account(self, number: str) -> SampleAws:
        """A member account of All accounts (sample mode's stand-in for switching to its role)."""
        if number == self.world.account:
            return self       # the home account is in the made-up organization too
        if number not in self.members:
            raise SampleError("AccessDenied", "not a made-up member account")
        return SampleAws(self.members[number])


# ---------------------------------------------------------------------------------------------- the made-up data

# key (how the seed below names it), owner, scope and project (or an older bucket's purpose, "legacy": made
# before the naming change, so it keeps its older name), code (the name's 4 characters, fixed so the sample
# is the same each start), environment, sensitivity, retention days, region, folders, lock, profile.
# profile: GB per storage type yesterday, daily growth, objects, days since made, request numbers per day.
BUCKETS: list[dict[str, Any]] = [
    {"key": "sales-exports", "owner": "sales", "scope": "project", "project": "crm", "code": "k3x9", "description": "Nightly CRM exports", "environment": "prod", "sensitivity": "internal", "retention": 365,
     "region": "us-east-1", "folders": ("landing=30", "raw", "curated"),
     "profile": {"sizes": {"StandardStorage": 312.4, "StandardIAStorage": 96.0}, "growth": 0.0042,
                 "objects": 1_284_330, "since_days": 400,
                 "requests": {"AllRequests": 48_200, "4xxErrors": 310, "5xxErrors": 2, "FirstByteLatency": 41}}},
    {"key": "finance-ledgers", "owner": "finance", "scope": "project", "project": "ledger", "code": "f2a8", "description": "Month-end ledgers", "environment": "prod", "sensitivity": "confidential", "retention": 2555,
     "region": "us-east-1", "folders": ("monthly", "year-end"), "lock": ("governance", 2555),
     "transitions": ("GLACIER_IR:90",),
     "profile": {"sizes": {"StandardStorage": 41.7, "GlacierInstantRetrievalStorage": 128.3}, "growth": 0.0011,
                 "objects": 96_410, "since_days": 400}},
    {"key": "web-assets", "owner": "web", "scope": "project", "project": "shop", "code": "w7c2", "description": "Website images and scripts", "environment": "prod", "sensitivity": "public", "retention": 365, "old_version_days": 90,
     "region": "us-east-1", "folders": (),
     "profile": {"sizes": {"StandardStorage": 18.9}, "growth": 0.0006, "objects": 42_118, "since_days": 400}},
    {"key": "data-scratch", "owner": "dana-kowal", "scope": "personal", "code": "s5p2", "description": "Scratch space", "environment": "dev", "sensitivity": "internal", "retention": 30,
     "region": "us-east-1", "folders": (),
     "profile": {"sizes": {"StandardStorage": 63.2}, "growth": 0.0, "objects": 210_442, "since_days": 120}},
    {"key": "marketing-campaigns", "owner": "marketing", "scope": "project", "project": "campaigns", "code": "m4q1", "environment": "qa", "sensitivity": "internal", "retention": 365,
     "region": "us-east-1", "folders": (),
     "profile": {"sizes": {"StandardStorage": 7.4}, "growth": -0.02, "objects": 18_902, "since_days": 300}},
    {"key": "ml-training", "owner": "ml", "scope": "project", "project": "models", "code": "t8n5", "description": "Training data and checkpoints", "environment": "prod", "sensitivity": "internal", "retention": 730, "upload_days": 60,
     "region": "eu-west-1", "folders": ("datasets", "checkpoints=90"), "transitions": ("INTELLIGENT_TIERING:0",),
     "profile": {"sizes": {"StandardStorage": 402.0, "IntelligentTieringFAStorage": 151.8,
                           "IntelligentTieringIAStorage": 58.6}, "growth": 0.0095, "objects": 3_904_117,
                 "since_days": 200}},
    {"key": "finance-ledgers-copy", "owner": "finance", "scope": "project", "project": "ledger", "code": "r6d3", "description": "Copy of the ledgers", "environment": "prod", "sensitivity": "confidential",
     "retention": 2555, "region": "eu-west-1", "folders": (), "lock": ("governance", 2555),
     "profile": {"sizes": {"GlacierInstantRetrievalStorage": 159.2}, "growth": 0.0011, "objects": 95_870,
                 "since_days": 380}},
    {"key": "support-attachments", "owner": "support", "purpose": "attachments", "legacy": True, "environment": "prod", "sensitivity": "confidential",
     "retention": 1095, "region": "eu-west-1", "folders": ("tickets",),
     "profile": {"sizes": {"StandardStorage": 22.6, "StandardIAStorage": 31.0}, "growth": 0.0028,
                 "objects": 512_006, "since_days": 400}},
    {"key": "analytics-reports", "owner": "chen-li", "scope": "personal", "code": "a9r4", "environment": "dev", "sensitivity": "internal", "retention": 30,
     "region": "us-east-1", "folders": (),
     "profile": {"sizes": {"StandardStorage": 0.8}, "growth": 0.01, "objects": 1_204, "since_days": 0}},
]
UNMANAGED = [("old-website-backup-2019", "us-east-1"), ("cf-templates-made-up-us-east-1", "us-east-1")]
UNMANAGED_TAGS = {"cf-templates-made-up-us-east-1": {"ManagedBy": "terraform"}}       # another tool's
# Reasons the made-up account has no bucket for (one AWS refuses would stop tw-s3 export --all): only rows of the kept list.
UNMANAGED_ROWS = [("hr-letters", "us-east-1", "2021-04-12", "refused"), ("photos-hong-kong", "ap-east-1", "2022-09-05", "region-off"),
                  ("partner-uploads", "eu-west-1", "2021-08-17", "old-access")]
MEMBER_BUCKETS = {
    "analytics": [("prod-analytics-warehouse-unload", "us-east-1"), ("prod-analytics-dashboards", "us-east-1"),
                  ("dev-analytics-sandbox", "eu-west-1")],
    "sandbox": [("sandbox-terraform-state", "us-east-1")],
}


# Buckets the tool manages in a member account (they open with their settings from All accounts).
MEMBER_MANAGED = {"analytics": [
    {"key": "analytics-unload", "owner": "analytics", "scope": "project", "project": "warehouse", "code": "u2h7", "environment": "prod", "sensitivity": "internal", "retention": 90,
     "region": "us-east-1", "folders": ("daily=14",),
     "profile": {"sizes": {"StandardStorage": 74.5}, "growth": 0.003, "objects": 88_310, "since_days": 150}}]}


# ------------------------------------------------- many more made-up buckets (serve --sample --sample-buckets N)

SCALE_MAX = 5000
SCALE_FILES = 450          # every 50th extra bucket has a logs/ folder of this many files (the Files page pages)
SCALE_PROJECTS = ("atlas", "beacon", "cobalt", "delta", "ember", "fjord", "garnet", "harbor", "indigo", "juniper",
                  "kestrel", "lumen", "meadow", "nimbus", "orchid", "pioneer", "quarry", "radiant", "summit", "tundra")
_B36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _code(i: int) -> str:
    """A 4-letter name code, different for each i below 36 ** 3 (q000, q001, ...)."""
    return "q" + "".join(_B36[(i // 36 ** p) % 36] for p in (2, 1, 0))


def check_count(n: Any) -> int:
    """The number of extra buckets asked for, or ValueError when it is none or over SCALE_MAX."""
    if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= SCALE_MAX:
        raise ValueError(f"the sample can add 0 to {SCALE_MAX:,} buckets, not {n!r}")
    return n


def scale_specs(n: int, environments: tuple[str, ...] = ("dev", "qa", "prod")) -> list[dict[str, Any]]:
    """n more made-up buckets, the same every time, made by the tool's own plan like BUCKETS: owners from the
    made-up people and groups, 20 projects, both sample regions, every environment, sizes from under 1 GB to
    250 GB, some shrinking, some forgotten, every 50th with a big logs/ folder. For trying the console with
    thousands of buckets; nothing here is real."""
    check_count(n)
    owners = (*SAMPLE_PEOPLE, *SAMPLE_GROUPS)
    envs = tuple(environments) or ("dev",)
    out = []
    for i in range(n):
        owner = owners[i % len(owners)]
        project = SCALE_PROJECTS[(i // 3) % len(SCALE_PROJECTS)]
        personal = owner in SAMPLE_PEOPLE and i % 4 == 0
        sizes = {"StandardStorage": round(0.4 + (i * 7919) % 25_000 / 100, 2)}      # 0.4 GB to 250 GB
        if i % 4 == 1:
            sizes["StandardIAStorage"] = round(sizes["StandardStorage"] / 3, 2)
        since = 20 + (i * 17) % 400
        if i % 37 == 5:                     # for the Clean up tab: some buckets hold nothing
            sizes = {}
        profile = {"sizes": sizes, "growth": round(((i * 5) % 11 - 2) * 0.0007, 4),
                   "objects": 500 + (i * 131) % 2_000_000 if sizes else 0, "since_days": since}
        if i % 40 == 13:                    # for What grew: some went back to a dearer storage class
            profile["back"] = (12, 0.6)
        if i % 50 == 0:
            profile["files"] = SCALE_FILES
        out.append({"key": f"scale-{i}", "owner": owner, "scope": "personal" if personal else "project",
                    **({} if personal else {"project": project}), "code": _code(i),
                    "description": f"{project.capitalize()} {('exports', 'reports', 'archive', 'uploads', 'models')[i % 5]} part {i + 1}",
                    "environment": envs[i % len(envs)], "sensitivity": ("internal", "internal", "confidential")[i % 3],
                    "retention": (30, 90, 365, 730)[i % 4], "region": ("us-east-1", "eu-west-1")[i % 2],
                    "folders": (), "profile": profile, "last_read": min(since, (i * 29) % 260),
                    # And some keep old versions, or unfinished uploads, longer than the rule for every bucket.
                    **({"old_version_days": (30, 90)[i % 2]} if i % 9 == 4 else {}), **({"upload_days": 60} if i % 13 == 6 else {})})
    return out


def _request(spec: dict[str, Any]) -> BucketRequest:
    lock = spec.get("lock") or ("", 0)
    return BucketRequest(owner=spec["owner"], purpose=spec.get("purpose", ""), environment=spec["environment"],
                         sensitivity=spec["sensitivity"], retention_days=spec["retention"], region=spec["region"],
                         folders=tuple(spec.get("folders", ())), object_lock=lock[0], lock_days=lock[1],
                         scope=spec.get("scope", ""), project=spec.get("project", ""),
                         description=spec.get("description", ""),
                         transitions=tuple(spec.get("transitions", ())),
                         old_version_days=spec.get("old_version_days", 0), upload_days=spec.get("upload_days", 0))


def _name(spec: dict[str, Any], account: str) -> str:
    if spec.get("legacy"):   # made before the naming change: the older pattern
        return f"{spec['environment']}-{spec['owner']}-{spec['purpose']}-{account}-{spec['region']}"
    return f"{_request(spec).scope_name}-{spec['environment']}-{region_short(spec['region'])}-{spec['code']}"


def _make(world: World, settings: Settings, spec: dict[str, Any], account: str) -> str:
    """Make one bucket in the made-up account exactly as the tool's own plan would."""
    plan = build_plan(_request(spec), settings, account, chosen_name=_name(spec, account))
    s3 = FakeS3(world, plan.region)
    for call in plan.calls:
        getattr(s3, method_name(call.operation))(**copy.deepcopy(call.parameters))
    created = world.now() - timedelta(days=spec["profile"].get("since_days", 0), hours=3)
    world.buckets[plan.bucket]["created"] = created
    world.profiles[plan.bucket] = {**spec["profile"], "weekday0": world.now().weekday()}
    return plan.bucket


SAMPLE_OWN_TAGS = {"sales-exports": {"cost-center": "cc-1001", "env": "prod", "reviewed": ""},
                   "data-scratch": {"cost-center": "cc-2040"}}


def _tags(world: World, name: str) -> dict[str, str]:
    return {t["Key"]: t.get("Value", "") for t in world.buckets[name]["config"]["tagging"]["TagSet"]}


def _set_tags(world: World, name: str, tags: dict[str, str]) -> None:
    world.buckets[name]["config"]["tagging"] = {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}


def build_world(settings: Settings, now: Callable[[], datetime], extra: int = 0) -> tuple[World, dict[str, World]]:
    """The made-up account and its two member accounts; extra: that many more made-up buckets (scale_specs)."""
    w = World(ACCOUNT, now)
    # The made-up buckets have environments of their own: this computer's list of tags says nothing about them.
    settings = replace(settings, tag_rules_file=str(Path(settings.state_dir).expanduser() / "no-list.toml"))
    settings = RK.naming(settings, lambda r: FakeService(w, "kms", r))
    w.account_block = dict.fromkeys(("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"), True)
    names = {b["key"]: _make(w, settings, b, ACCOUNT) for b in BUCKETS}
    w.scale = scale_specs(extra, settings.environments)
    for spec in w.scale:
        _make(w, settings, spec, ACCOUNT)
    directory = build_plan(BucketRequest("example", "cache", "dev", "internal", 30, "us-east-1"),
                           replace(settings, network_default={}), ACCOUNT, chosen_name="example-cache", kind="express", zone="use1-az4")
    for call in directory.calls:
        getattr(FakeS3(w, directory.region), method_name(call.operation))(**copy.deepcopy(call.parameters))
    w.profiles[directory.bucket] = {"sizes": {"ExpressOneZoneStorage": 10}, "objects": 40}
    # Tags people added of their own (the Change form shows them as rows; the check leaves them alone).
    for key, own in SAMPLE_OWN_TAGS.items():
        _set_tags(w, names[key], {**_tags(w, names[key]), **own})
    for name, region in UNMANAGED:
        w.add(name, region, created=now() - timedelta(days=900))
        _set_tags(w, name, {"Team": "web", **UNMANAGED_TAGS.get(name, {})})
    from .lens import lens_region, lens_statement
    from .tiering import inventory_statement
    for region, log in settings.access_log_buckets.items():
        w.add(log, region, created=now() - timedelta(days=400))
        _set_tags(w, log, {"ManagedBy": f"{settings.managed_by}/setup", "Purpose": "access-logs"})      # as setup tags its own
        statements = [inventory_statement(log, ACCOUNT, settings.inventory_prefix), access_log_statement(log, ACCOUNT)]
        if region == lens_region(settings):
            statements.append(lens_statement(log, ACCOUNT, region, settings.storage_lens_prefix))
        w.buckets[log]["config"]["policy"] = json.dumps({"Version": "2012-10-17", "Statement": statements})

    # Changed by hand since the last apply: the scratch bucket's versioning and its TLS rule (the nightly
    # check finds both; Needs you offers the repair plan).
    try:        # its files are copied too, and S3 copies nothing without versioning (Needs you: a backup failed)
        from .replication import plan_replication
        _run(w, plan_replication(SampleAws(w), ACCOUNT, settings, names["data-scratch"], names["sales-exports"],
                                 "", "", "STANDARD", False, False, None), settings)
    except Exception as e:   # the sample still works without it; tests check none fails
        w.seed_errors.append(f"copies: {e}")
    scratch = w.buckets[names["data-scratch"]]["config"]
    scratch["versioning"] = {"Status": "Suspended"}
    scratch["policy"] = json.dumps({"Version": "2012-10-17", "Statement": []})
    # A read grant for the analytics account on the sales exports (with its policy statement).
    sales = names["sales-exports"]
    grant_role = f"arn:aws:iam::{MEMBERS['analytics']}:role/reporting-reader"
    try:
        from .grants import plan_access
        aws = SampleAws(w)
        _run(w, plan_access(aws.s3, ACCOUNT, settings, sales, grant_role, "read", "curated", False,
                            lambda r: aws.client("kms", r)), settings)
    except Exception as e:   # the sample still works without the grant; tests check none fails
        w.seed_errors.append(f"grant: {e}")
    # An access point on the sales exports for the finance team's reports (read only, its folder), with one person
    # granted on it; and a Multi-Region Access Point over the two ledger buckets (listed only). The point was made before
    # names had the project and environment, so its name starts with the bucket's owner.
    try:
        from .access_points import OLD_PATTERN, plan_access_point
        aws = SampleAws(w)
        earlier = replace(settings, access_point_pattern=OLD_PATTERN)
        _run(w, plan_access_point(aws, ACCOUNT, earlier, sales, "add", "finance", folder="curated"), earlier)
        point = next(n for (_, n) in w.access_points)
        _run(w, plan_access_point(aws, ACCOUNT, settings, sales, "grant", point,
                                  principal=f"person:{ACCOUNT}:farah.haddad",
                                  grant_mode="read"), settings)
    except Exception as e:   # the sample still works without it; tests check none fails
        w.seed_errors.append(f"access point: {e}")
    w.multi_region = [{"Name": "ledgers-everywhere", "Alias": "made-up.mrap", "Status": "READY",
                       "PublicAccessBlock": {"BlockPublicAcls": True, "IgnorePublicAcls": True,
                                             "BlockPublicPolicy": True, "RestrictPublicBuckets": True},
                       "Regions": [{"Bucket": names["finance-ledgers"], "Region": "us-east-1"},
                                   {"Bucket": names["finance-ledgers-copy"], "Region": "eu-west-1"}]}]
    # Request metrics on the sales exports (the Overview's request charts).
    FakeS3(w, "us-east-1").put_bucket_metrics_configuration(
        Bucket=sales, Id="EntireBucket", MetricsConfiguration={"Id": "EntireBucket"})
    # CORS for the website's assets.
    w.buckets[names["web-assets"]]["config"]["cors"] = {"CORSRules": [
        cors_rule(["https://shop.example.com"], "read", settings.cors_max_age_seconds)]}
    # Event notifications of the website's assets: one to a queue, and one made by hand whose topic was deleted since.
    from .events import add_direct
    sends: dict[str, Any] = {"TopicConfigurations": [{
        "Id": "site-updates", "TopicArn": f"arn:aws:sns:us-east-1:{ACCOUNT}:{SAMPLE_GONE_TOPIC}",
        "Events": ["s3:ObjectRemoved:*"]}]}
    add_direct(sends, "sqs", f"arn:aws:sqs:us-east-1:{ACCOUNT}:resize-images", "created", "images/")
    w.buckets[names["web-assets"]]["config"]["notification"] = sends
    # Set by hand: the website's uploads are accelerated, and other accounts pay to download the training data.
    w.buckets[names["web-assets"]]["config"]["accelerate"] = {"Status": "Enabled"}
    w.buckets[names["ml-training"]]["config"]["request_payment"] = {"Payer": "Requester"}
    # Backups, replication, archive tiers and an emptying bucket, each made by the tool's own planners.
    for maker in (_seed_backup, _seed_replication, _seed_tiering, _seed_empty, _seed_network, _seed_scan,
                  _seed_tables):
        try:
            maker(w, settings, names)
        except Exception as e:   # the sample still works without it; tests check none fails
            w.seed_errors.append(f"{maker.__name__}: {e}")
    # IAM Access Analyzer: one outside-access finding on the website assets (a made-up partner account reads them).
    web = names["web-assets"]
    w.findings["us-east-1"] = [{"id": "made-up-finding-1", "bucket": web, "doc": {
        "id": "made-up-finding-1", "resource": f"arn:aws:s3:::{web}", "status": "ACTIVE",
        "findingType": "ExternalAccess", "findingDetails": [{"externalAccessDetails": {
            "action": ["s3:GetObject"], "isPublic": False,
            "principal": {"AWS": "arn:aws:iam::444455556666:root"},
            "sources": [{"type": "BUCKET_POLICY"}]}}]}}]

    members = {}
    for label, number in MEMBERS.items():
        m = World(number, now)
        for name, region in MEMBER_BUCKETS[label]:
            m.add(name, region, created=now() - timedelta(days=200))
            _set_tags(m, name, {"Team": label})
        for spec in MEMBER_MANAGED.get(label, []):
            _make(m, settings, spec, number)
        members[number] = m
    return w, members


def _run(world: World, plan: Any, settings: Settings) -> None:
    """Apply one of the seed's plans to the made-up account with the tool's own apply (read back too)."""
    from .apply import apply_plan
    aws = SampleAws(world)
    result = apply_plan(plan, aws.s3(plan.region), world.account, confirm=plan.bucket, settings=settings,
                        target_for=lambda service, r: aws.client(service, r), kms_for=lambda r: aws.client("kms", r))
    if result.status not in ("done", "differs"):
        raise SampleError("SeedFailed", f"{plan.action} on {plan.bucket}: {result.status}")


SAMPLE_GONE_TOPIC = "old-site-updates"   # made up: the web assets still notify it, but it is gone
SAMPLE_VPCE = "vpce-0f1e2d3c4b5a69788"   # made up: the ledgers are reached only from the office network's endpoint


def _seed_network(w: World, s: Settings, names: dict[str, str]) -> None:
    from .network import plan_network
    _run(w, plan_network(SampleAws(w), ACCOUNT, s, names["finance-ledgers"], "only", SAMPLE_VPCE), s)


def _seed_backup(w: World, s: Settings, names: dict[str, str]) -> None:
    from .backups import plan_backup
    _run(w, plan_backup(SampleAws(w), ACCOUNT, s, names["finance-ledgers"], "daily", 35, None), s)


def _seed_replication(w: World, s: Settings, names: dict[str, str]) -> None:
    from .replication import plan_replication
    _run(w, plan_replication(SampleAws(w), ACCOUNT, s, names["finance-ledgers"], names["finance-ledgers-copy"],
                             "", "", "GLACIER_IR", False, False, None), s)


def _seed_tiering(w: World, s: Settings, names: dict[str, str]) -> None:
    from .tiering import plan_tiering
    _run(w, plan_tiering(SampleAws(w), ACCOUNT, s, names["ml-training"], "on", "datasets", None, None), s)


SAMPLE_TABLE_BUCKET = "analytics-lake"       # made by the tool's own plan, with the analytics integration on
SAMPLE_TABLES = {"sales": ["orders", "customers", "returns"], "web": ["page_views"]}
SAMPLE_HAND_TABLE_BUCKET = "ml-feature-store"  # made by hand in eu-west-1: listed only


def _seed_tables(w: World, s: Settings, names: dict[str, str]) -> None:
    from .tables import plan_tables
    aws = SampleAws(w)
    _run(w, plan_tables(aws, ACCOUNT, s, "new", SAMPLE_TABLE_BUCKET, "us-east-1", owner="analytics", environment="prod",
                        sensitivity="internal", namespaces=list(SAMPLE_TABLES), analytics=True), s)
    for ns, tables in SAMPLE_TABLES.items():      # made by an engine (Athena, Spark) in real life: names only here
        w.table_buckets["us-east-1", SAMPLE_TABLE_BUCKET]["namespaces"][ns] = list(tables)
    FakeService(w, "s3tables", "eu-west-1").create_table_bucket(name=SAMPLE_HAND_TABLE_BUCKET, tags={"Team": "ml"})
    w.table_buckets["eu-west-1", SAMPLE_HAND_TABLE_BUCKET]["namespaces"] = {"features": ["user_features"]}


def _seed_empty(w: World, s: Settings, names: dict[str, str]) -> None:
    from .empty import plan_empty
    _run(w, plan_empty(SampleAws(w).s3, ACCOUNT, s, names["marketing-campaigns"], False), s)


# The last 24 hours, as the activity list shows it: (hours ago, what, tone, details); {key} is a bucket's name.
ACTIVITY = [
    (23.2, "Made {analytics-reports}", "ok", "by Priya Nair (made up)"),
    (21.5, "Set backups for {finance-ledgers}", "ok", "by Sam Okafor (made up)"),
    (19.9, "Set replication for {finance-ledgers}", "ok", "to {finance-ledgers-copy}, Glacier Instant Retrieval"),
    (17.0, "Granted access to {sales-exports}", "ok", "read on curated/, for the analytics account"),
    (9.4, "Started emptying {marketing-campaigns}", "attention", "by Lena Fischer (made up)"),
    (6.1, "Set CORS for {web-assets}", "ok", "https://shop.example.com"),
    (2.8, "Set archive tiers for {ml-training}", "ok", "datasets/: 90 and 180 days"),
    (0.7, "Request metrics on for {sales-exports}", "ok", "by Priya Nair (made up)"),
]


def seed_state(folder: Path, settings: Settings, aws: SampleAws, now: datetime) -> State:
    """The state a real install keeps, made from the made-up account by the tool's own check: last night's
    check, a month of storage numbers, the last 24 hours of activity and request metrics."""
    from . import stats as ST
    from .check import check

    def at(hours_ago: float) -> Callable[[], float]:
        return lambda: (now - timedelta(hours=hours_ago)).timestamp()

    names = {b["key"]: _name(b, aws.account_id()) for b in BUCKETS}
    specs = [*BUCKETS, *aws.world.scale]
    for hours, what, tone, details in ACTIVITY:
        # Each change took a few minutes (the Home timeline's span), the check about six.
        what = what.format_map(names)
        State(folder, clock=at(hours)).add_activity(what, tone, details.format_map(names), kind="change",
                                                    started=at(hours + 3 / 60)(), bucket=what.rsplit(" ", 1)[-1])
    check_at = now.replace(hour=2, minute=30, second=0, microsecond=0)
    if check_at > now:
        check_at -= timedelta(days=1)
    hours_ago = (now - check_at).total_seconds() / 3600
    from .inventory_health import Checker
    result = check(aws.s3, aws.account_id(), settings, kms_for=lambda r: aws.client("kms", r),
                   control_for=lambda r: aws.client("s3control", r),
                   scan_for=aws.client, copies_for=aws.client,
                   reports=Checker(aws.inventory_reader, State(folder, clock=at(hours_ago))))
    doc = {"status": "clean" if result.clean else "differences", **result.to_dict()}
    from . import unmanaged as OTHERS
    if doc["buckets"]:
        doc["unmanaged"] = [*doc["unmanaged"], *(OTHERS.row(*r) for r in UNMANAGED_ROWS)]
        doc["unmanaged_skipped"] += len(UNMANAGED_ROWS)
    from .not_in_use import account_mark
    mark = account_mark(aws.account_id())
    # The activity file is sorted by time when shown; the check lands at its own hour.
    State(folder, clock=at(hours_ago)).save_check(
        {**doc, "buckets": [{k: v for k, v in b.items() if k != "fix_plan"} for b in doc["buckets"]]},
        started=at(hours_ago + 6 / 60)(), mark=mark)
    state = State(folder)
    sales = next((n for n in aws.world.buckets if n.startswith("crm-prod-use1-")), None)
    if sales is not None:     # a made-up account with no buckets (the edge tests) has none to turn on
        state.set_metrics(sales, True)
    managed = [{"bucket": b["bucket"], "region": b["region"]} for b in doc["buckets"] if b.get("region")]
    from .history import BACKFILL_DAYS, History
    back = ST.collect(aws.cloudwatch, managed, now, prices=settings.storage_prices, days=BACKFILL_DAYS)
    History(folder).merge(back["daily"], {b["bucket"]: b["region"] for b in managed}, backfill_days=BACKFILL_DAYS)
    _seed_growth(state, aws, back)
    stats = ST.collect(aws.cloudwatch, managed, now, prices=settings.storage_prices, metrics_on=state.metrics_on())
    stats.pop("classes")
    stats["metrics_on"] = state.metrics_on()
    # The storage numbers were read at 06:10 this morning (local), as a live install's morning reading is.
    State(folder, clock=at(max(0.5, (now - now.replace(hour=6, minute=10, second=0, microsecond=0)).total_seconds() / 3600))).save_stats(stats)
    # Made-up access-log counts for the Forgotten tile (a live install's nightly pass reads them from the logs).
    reads = made_up_reads({b["key"]: _name(b, aws.account_id()) for b in specs}, doc["buckets"], now, specs)
    state.save_access_reads({**reads, **({"account": mark} if mark else {})})
    # A made-up setup preview for Settings > S3's role line: the role is two read permissions behind.
    from .console_settings import save_role_check
    save_role_check(State(folder, clock=at(5)), settings.role_name, exists=True,
                    adds=["access-analyzer:GetFinding", "access-analyzer:ListFindings"], drops=[])
    return state



def _seed_growth(state: State, aws: SampleAws, back: dict[str, Any]) -> None:
    """The nights growth.py would have kept: today's old versions and unfinished uploads as hidden_cost has them, and for each
    bucket a share of what it gained or lost since. Which share, and whether its files got more or bigger, goes by its place."""
    from . import growth as GROWTH
    from .prices import price
    rate = price("us-east-1", "StandardStorage")
    GROWTH.keep_classes(state, back["classes"], back["daily"])
    parts: dict[str, dict[str, Any]] = {}
    for i, (name, days) in enumerate(sorted(back["daily"].items())):
        read = {d: row for d, row in days.items() if row[0] is not None}
        if not read:
            continue
        now, last = aws.hidden_cost([name]), read[max(read)]
        old, uploads = now["old_versions"]["gb"], now["unfinished_uploads"]["gb"]
        to_old, to_uploads = (0.08, 0.7, 0.15)[i % 3], 0.6 if uploads and i % 2 else 0.0
        files = round((last[1] or 0) * 0.8)
        for d in sorted(read)[-GROWTH.KEEP_DAYS:]:
            less = last[0] - read[d][0]
            a, b = max(0.0, old - less * to_old), max(0.0, uploads - less * to_uploads * (1 - to_old))
            n = files if i % 4 == 0 else round((read[d][1] or 0) * 0.8)
            parts.setdefault(name, {})[d] = [round(a, 4), round(a * rate, 5), round(b, 4), round(b * rate, 5), n]
    with state.locked():
        GROWTH._save(state, {**GROWTH.read(state), "parts": parts})


# Days since each made-up bucket was last read (the sample's story: two buckets nobody reads).
LAST_READ_DAYS = {"marketing-campaigns": 212, "support-attachments": 140, "finance-ledgers-copy": 21,
                  "finance-ledgers": 8, "ml-training": 3, "sales-exports": 2, "data-scratch": 1, "analytics-unload": 5,
                  "analytics-reports": 0, "web-assets": 0}


def made_up_reads(names: dict[str, str], buckets: list[dict[str, Any]], now: datetime,
                  specs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """What the nightly access-log pass would keep for the made-up buckets: counts and dates only. specs: the
    buckets' specs (BUCKETS by default; the extra ones carry their own last_read)."""
    specs = BUCKETS if specs is None else specs
    by_key = {x["key"]: x for x in specs}
    today = now.astimezone(timezone.utc).date()
    by_name = {v: k for k, v in names.items()}
    out: dict[str, Any] = {"at": (now - timedelta(hours=1)).astimezone(timezone.utc).isoformat(timespec="seconds"),
                           "after_days": 90, "buckets": {}, "errors": [], "files": 0, "bytes": 0, "skipped_lines": 0}
    for b in buckets:
        key = by_name.get(b.get("bucket", ""))
        if key is None:
            continue
        spec = by_key.get(key, {})
        since = spec.get("profile", {}).get("since_days", 365)
        start = today - timedelta(days=min(since, 365))
        ago = LAST_READ_DAYS.get(key, spec.get("last_read"))
        last = today - timedelta(days=ago) if ago is not None and today - timedelta(days=ago) >= start else None
        days = {}
        for n in range(min(30, (today - start).days + 1)):
            d = today - timedelta(days=n)
            reads = (40 + 7 * n) % 97 if last is not None and d <= last and (last - d).days < 20 else 0
            days[d.isoformat()] = [reads, (3 * n) % 11]
        entry = {"from": start.isoformat(), "through": today.isoformat(), "days": days,
                 "after": f"s3/{b['bucket']}/{today.isoformat()}-01-00-00-SAMPLE"}
        if last is not None:
            entry["last_read"] = last.isoformat()
            days.setdefault(last.isoformat(), [0, 0])[0] = max(1, days.get(last.isoformat(), [0, 0])[0])
        out["buckets"][b["bucket"]] = entry
    return out


class Sample:
    """Everything sample mode needs, made once per start: settings, the made-up AWS and a state folder of
    its own (a new temporary folder, removed when the service stops)."""

    def __init__(self, base: Settings, now: Callable[[], datetime] | None = None, folder: Path | None = None,
                 buckets: int = 0, people: bool = False) -> None:
        """people: with the made-up accounts' users, groups and roles, so the Access card lists everyone."""
        check_count(buckets)     # before the temporary folder, so a refused number leaves nothing behind
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._tmp = None if folder else tempfile.TemporaryDirectory(prefix="tw-s3-sample-")
        self.folder = Path(folder) if folder else Path(self._tmp.name)
        self.settings = replace(sample_settings(base), state_dir=str(self.folder))
        world, members = build_world(self.settings, self.now, buckets)
        if people:
            _seed_people(world, members, self.settings)
        self.aws = SampleAws(world, members)
        self.state = seed_state(self.folder, self.settings, self.aws, self.now())

    def close(self) -> None:
        """Remove the temporary folder; a folder the caller gave stays."""
        if self._tmp is not None:
            self._tmp.cleanup()


def _seed_people(w: World, members: dict[str, World], settings: Settings) -> None:
    """Everyone's permissions (who_sample.py), and what was given on the Access card of one bucket in each account."""
    from .grants import plan_access
    names = {b["key"]: _name(b, w.account) for b in BUCKETS}
    m = members[MEMBERS["analytics"]]
    small = {b["key"]: _name(b, m.account) for b in MEMBER_MANAGED["analytics"]}
    w.permissions, m.permissions = WHO_SAMPLE.large(w.account), WHO_SAMPLE.small(m.account)
    given = WHO_SAMPLE.added(w.account, SAMPLE_GROUP_ROLES["data-engineers"], _sample_id("g", "Data engineers"))
    for world, buckets, rows in ((w, names, given), (m, small, WHO_SAMPLE.added_small(m.account))):
        aws = SampleAws(world)
        for key, who, level, folder in rows:
            try:
                _run(world, plan_access(aws.s3, world.account, settings, buckets[key], who, level, folder, False,
                                        lambda r, a=aws: a.client("kms", r)), settings)
            except Exception as e:   # the sample still works without it; tests check none fails
                w.seed_errors.append(f"people: {who}: {e}")


def _seed_scan(w, settings, names):
    from .malware import plan_scan
    _run(w, plan_scan(SampleAws(w), ACCOUNT, settings, names["support-attachments"], "on", "tickets"), settings)
