"""The one place the tool reaches AWS: the kit's AwsAccess with this tool's allow-list.

Credentials come from the usual AWS places (a profile, SSO, environment, instance role); the tool
never stores or prints them. With role_arn, the person's own sign-in only switches to the tool's
narrow role. Any S3 call not listed here is refused before it is sent: the tool never reads,
writes or deletes objects (it lists versions and uploads only to see that a bucket is empty). The
exceptions, read only and all in the access-log bucket: S3 Storage Lens's own daily report (report_reader),
the access logs (log_reader) and the manifests of the inventory reports (inventory_reader).
"""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from tidewater_toolkit.aws import AwsAccess as KitAwsAccess
from tidewater_toolkit.aws import RoleSwitchFailed as KitRoleSwitchFailed
from tidewater_toolkit.aws import sign_in_trouble
from tidewater_toolkit.s3compat.addresses import check_endpoint

from . import door as DOOR
from . import gone as GONE
from .region_off import NOTED, is_off
from .retries import CALL_LIMITS, NO_ACCELERATE, add_rule, call_limits, careful_session  # noqa: F401 (CALL_LIMITS is read from here)


class RoleSwitchFailed(KitRoleSwitchFailed):
    """The kit's, with words and a step where it gives AWS's code ("AWS said AccessDenied")."""

    def __init__(self, role_arn: str, cause: BaseException) -> None:
        super().__init__(role_arn, cause)
        if sign_in_trouble(cause) is None:
            from .trouble import NO_PERMISSION, why
            found = why(cause)
            if found == NO_PERMISSION:    # here it is the person's own sign-in that was refused, not the role
                found = ("your sign-in may not use it, or it is gone. Check role_arn in the settings and run tw-s3 setup, "
                         "which plans the role and who may use it.")
            self.args = (f"Could not switch to the tool's role {self.role_name}: {found}",)
            self.response = {"Error": {"Code": "RoleSwitchFailed", "Message": str(self)}}


READS = (
    "GetBucketNotificationConfiguration", "GetBucketCors", "GetBucketReplication",
    "ListBucketIntelligentTieringConfigurations", "ListBucketInventoryConfigurations",
    "ListDirectoryBuckets", "ListBuckets", "GetBucketLocation", "GetBucketTagging", "GetPublicAccessBlock", "GetBucketOwnershipControls",
    "GetBucketEncryption", "GetBucketVersioning", "GetBucketLifecycleConfiguration", "GetBucketPolicy",
    "GetBucketLogging", "GetBucketAcl", "GetBucketRequestPayment", "GetBucketAccelerateConfiguration",
    "ListObjectVersions", "ListMultipartUploads", "GetBucketMetricsConfiguration",
    "GetObjectLockConfiguration",
)
CHANGES = (
    "PutBucketNotificationConfiguration", "PutBucketCors", "DeleteBucketCors",
    "PutBucketReplication", "DeleteBucketReplication",
    "PutBucketIntelligentTieringConfiguration", "DeleteBucketIntelligentTieringConfiguration",
    "PutBucketInventoryConfiguration", "DeleteBucketInventoryConfiguration",
    "CreateBucket", "PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketEncryption",
    "PutBucketVersioning", "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketTagging",
    "PutBucketLogging", "DeleteBucket", "PutBucketMetricsConfiguration", "DeleteBucketMetricsConfiguration",
    # The bucket's default object lock, set once when a bucket is made; never a lock on an object.
    "PutObjectLockConfiguration",
)
# Event notifications (events.check_target): whether the queue, topic, function or rule is there, nothing else.
TARGET_READS = {"sqs": ("GetQueueUrl",), "sns": ("GetTopicAttributes",),
                "lambda": ("GetFunctionConcurrency",), "events": ("DescribeRule",)}
# AWS Backup: the one plan (and its selection) per bucket that has backups turned on.
BACKUP = ("ListBackupPlans", "GetBackupPlan", "ListBackupSelections", "GetBackupSelection",
          "CreateBackupPlan", "UpdateBackupPlan", "DeleteBackupPlan", "CreateBackupSelection", "DeleteBackupSelection")
# IAM Access Analyzer: reading findings for a bucket (tw-s3 who), never making or changing analyzers.
ANALYZER = ("ListAnalyzers", "ListFindingsV2", "GetFindingV2")
# S3 Batch Replication: the one-time copy job S3 runs; the tool starts it and reads its own back.
# ListJobs and DescribeJob read back this tool's jobs (batch_jobs.py).
BATCH = ("CreateJob", "ListJobs", "DescribeJob")
# S3 Storage Lens (lens.py): the one free configuration of this tool, read, made or removed.
LENS = ("GetStorageLensConfiguration", "PutStorageLensConfiguration", "DeleteStorageLensConfiguration")
# S3 Access Points (access_points.py): points on managed buckets, their policies and records (tags); Multi-Region
# Access Points are listed only.
ACCESS_POINTS = ("ListAccessPoints", "GetAccessPoint", "GetAccessPointPolicy", "GetAccessPointPolicyStatus", "ListTagsForResource",
                 "ListMultiRegionAccessPoints", "CreateAccessPoint", "DeleteAccessPoint", "PutAccessPointPolicy",
                 "TagResource", "UntagResource")
# The account's own Block Public Access (public_why.py), read only; turning it on is setup's, with the person's sign-in.
ACCOUNT_BLOCK = ("GetPublicAccessBlock",)
# IAM Identity Center (owner list, directory.py): users and groups, read only. IAM: the account's
# sign-in roles (Settings > S3 > Groups), and whether the replication role is there (replication_health.py), read only.
# Who can open a bucket (who_read.py): everyone's permissions in one read, and AWS's own second answer; read only.
DIRECTORY = {"sso-admin": ("ListInstances",),
             "identitystore": ("ListUsers", "ListGroups", "ListGroupMemberships"),
             "iam": ("ListRoles", "ListUsers", "GetRole", "GetAccountAuthorizationDetails", "SimulatePrincipalPolicy")}
# Table buckets (tables.py): table buckets, their settings, namespaces and tags; tables are listed by name only to
# count them and see a bucket is empty. Never table data, metadata locations, tables or policies (tables.DATA_OPS).
# Glue: only the federated catalog s3tablescatalog (the analytics services integration), read, made or removed.
TABLES = {"s3tables": ("ListTableBuckets", "GetTableBucket", "GetTableBucketEncryption",
                       "GetTableBucketMaintenanceConfiguration", "GetTableBucketStorageClass", "ListNamespaces",
                       "ListTables", "ListTagsForResource", "CreateTableBucket", "DeleteTableBucket",
                       "PutTableBucketMaintenanceConfiguration", "CreateNamespace", "DeleteNamespace", "TagResource"),
          "glue": ("GetCatalog", "CreateCatalog", "DeleteCatalog")}
# All accounts from AWS Organizations (org.py): the organization's account list, read only, through the read-only
# role in the management account (setting org_role_arn).
ORGANIZATIONS = {"organizations": ("ListAccounts",)}
USER_AGENT = "tw-s3/1"
SESSION_NAME = "tidewater-buckets"     # of the tool's own AWS session; outside.py knows the tool's own changes by it
GUARDDUTY = ("ListMalwareProtectionPlans", "GetMalwareProtectionPlan", "CreateMalwareProtectionPlan",
             "UpdateMalwareProtectionPlan", "DeleteMalwareProtectionPlan")
# New access point (web.py _vpcs): the region's VPCs to pick from, names and ids only, read only.
NETWORKS = {"ec2": ("DescribeVpcs",)}
# The optional monthly budget (budget.py): the budget named tidewater-budget, its warnings and whom they go to, read only.
BUDGETS = {"budgets": ("DescribeBudget", "DescribeNotificationsForBudget", "DescribeSubscribersForNotification")}
ALLOWED = {**ORGANIZATIONS, **NETWORKS, **BUDGETS, "guardduty": GUARDDUTY, "cloudtrail": ("LookupEvents",), **TARGET_READS, **TABLES, **DIRECTORY, "accessanalyzer": ANALYZER, "backup": BACKUP, "s3control": BATCH + LENS + ACCESS_POINTS + ACCOUNT_BLOCK, "kms": ("DescribeKey", "ListGrants", "CreateGrant", "RevokeGrant", "GetKeyPolicy", "PutKeyPolicy"), "s3": READS + CHANGES, "cloudwatch": ("GetMetricData",)}


# How often the person's own sign-in is read again from AWS's files (in minutes, about). botocore renews
# credentials once fewer than 15 minutes are left, so an end 16 minutes away means "read again in a minute".
OWN_SIGN_IN_READ_AGAIN = timedelta(minutes=16)


class AwsAccess(KitAwsAccess):
    """The kit's AwsAccess, with a sign-in that is read again while the service runs.

    The kit reads the person's own sign-in once, at the first call, and keeps it: a long-running
    `tw-s3 serve` whose machine sign-in is renewed on disk every hour (IAM Roles Anywhere's helper,
    an SSO login, a key rotated by hand) would go on switching roles with the first, run-out keys until
    it is restarted. Here the own sign-in is read again from AWS's files each time the role's keys
    are renewed, and, without a role, about once a minute, so the renewed sign-in is picked up on
    its own. Tests and stand-ins that pass session_factory keep the kit's behaviour.
    """

    def __init__(self, profile: str | None = None, role_arn: str | None = None, endpoint_url: str | None = None,
                 config_file: str = "", **kwargs: Any) -> None:
        super().__init__(profile, role_arn, allow=ALLOWED, session_name=SESSION_NAME, **kwargs)
        self.config_file = config_file          # the one AWS config file to sign in with; "": AWS's usual places
        # Pages are answered in several threads and share this object.
        self._making = threading.RLock()        # one session, and one client made from it at a time (boto3 asks for it)
        self._account_lock = threading.Lock()   # never held while AWS is asked
        self._sign_ins = 0                      # how many times the own sign-in became another one
        self._own_key: str | None = None   # the own sign-in's key ID when last read (own_keys); never shown
        self.caller_arn = ""               # the sign-in's ARN as AWS names it (account_id); for its partition only
        # The session's age for the Sign-in status line (sign_in_status): when it started, when its keys were
        # last got and how long they last, how often they were renewed, and the last renewal that failed.
        self._sign_in: dict[str, Any] = {"started": None, "keys_at": None, "until": None, "renewals": 0,
                                         "failed_at": None, "error": None}
        self._lost: dict[str, Any] | None = None    # connection_lost()
        self._back: datetime | None = None          # connection_back()
        # The setting endpoint_url (tests and development): every client goes to this address (LocalStack on
        # this machine) instead of AWS. https, or http only to localhost (the toolkit's s3compat.addresses).
        self.endpoint_url = check_endpoint(endpoint_url) if endpoint_url else None

    def _new_session(self, **kwargs: Any) -> Any:
        if self._factory is None:
            DOOR.may_sign_in()          # the packaged service: never with the role of the machine it runs on (door.py)
        session = careful_session(super()._new_session(**kwargs))
        if self._factory is None:       # the service's own sign-in: not after Disconnect from AWS (door.py)
            DOOR.guard_session(session)
        return _at(session, self.endpoint_url)

    # Not the toolkit's alone: a packaged install signs in with a config file of its own.
    def own_session(self) -> Any:
        """A new session from the own sign-in: AWS's config and credentials files are read again."""
        if self.config_file:
            return self._new_session(botocore_session=_botocore_session(None, self.config_file))
        return self._new_session(**({"profile_name": self.profile} if self.profile else {}))

    def session(self) -> Any:
        """The signed-in session, made by one thread at a time."""
        with self._making:
            return self._one_session()

    def client(self, service: str, region: str) -> Any:
        """The kit's client for a service and region, made by one thread at a time."""
        with self._making:
            return super().client(service, region)

    def _raw_client(self, service: str, **kwargs: Any) -> Any:
        with self._making:
            return self.session().client(service, **kwargs)

    def _one_session(self) -> Any:
        if self._session is not None or self._factory is not None:
            return super().session()
        try:
            self.own_session()  # a missing profile or sign-in is said at once, as before
        except Exception as e:
            self._note_lost(e)
            raise
        fetch = self._noted(self.role_keys(None) if self.role_arn else self.own_keys)
        import boto3
        inner = reading_botocore_session(fetch, self.profile, self.config_file)
        # After the rules of retries.py, which note the region that answered.
        events = inner.get_component("event_emitter")
        events.register_first("after-call", self._answered, unique_id="tidewater-s3-connection")
        self._session = _at(boto3.Session(botocore_session=inner), self.endpoint_url)
        return self._session

    # ------------------------------------------------------------ is the connection still there

    def connection_lost(self) -> dict[str, Any] | None:
        """{"at", "words"} from the call AWS refused because the sign-in or the tool's role is gone (or that could not
        be signed at all), until a call works again; None while all is well. Remembered from the calls that are made
        anyway: nothing is asked of AWS for it."""
        return self._lost

    def connection_back(self) -> datetime | None:
        """When a call first worked after connection_lost, or since this process began; None when none has worked yet."""
        return self._back

    def _note_lost(self, e: BaseException) -> None:
        from .trouble import UNKNOWN, words as aws_trouble
        if GONE.lost(e):
            self._lost = {"at": (self._lost or {}).get("at") or datetime.now(timezone.utc),
                          "words": aws_trouble(e) or UNKNOWN}

    def _answered(self, http_response: Any = None, parsed: Any = None, model: Any = None, context: Any = None,
                  **_: Any) -> None:
        """botocore's after-call event, for the calls made as the tool: one that works clears connection_lost; keys AWS
        does not know (the role was deleted while they were in use) set it. Any other refusal says nothing about it."""
        if getattr(http_response, "status_code", 0) < 300:
            if self._lost is not None or self._back is None:
                self._back = datetime.now(timezone.utc)
            self._lost = None
            return
        answer = parsed if isinstance(parsed, dict) else {}
        code = (answer.get("Error") or {}).get("Code")
        region = (answer.get("ResponseMetadata") or {}).get(NOTED) or (context or {}).get("client_region")
        if code not in GONE.UNKNOWN_KEYS | GONE.RAN_OUT or is_off(code, region):
            return
        from botocore.exceptions import ClientError
        refused = ClientError(answer, getattr(model, "name", ""))
        said = GONE.translate(refused, self._own_command())
        self._note_lost(said)
        if said is not refused:
            raise said from refused

    def _own_command(self) -> Any:
        try:
            return GONE.own_command(self.own_session())
        except Exception:  # noqa: BLE001 - the profile is not there: no command of ours
            return None

    def look_again(self) -> None:
        """Ask AWS once who this is (sts, which needs no permission): someone chose Check again. Raises as any call."""
        self._raw_client("sts").get_caller_identity()

    def _noted(self, fetch: Callable[[], dict[str, str]]) -> Callable[[], dict[str, str]]:
        """fetch(), noting when the keys were got (or why they could not be) for sign_in_status()."""
        info = self._sign_in

        def noted() -> dict[str, str]:
            now = datetime.now(timezone.utc)
            try:
                keys = fetch()
            except Exception as e:
                from .trouble import UNKNOWN, words as aws_trouble
                info["failed_at"], info["error"] = now, aws_trouble(e) or UNKNOWN
                self._note_lost(e)
                raise
            try:
                until = datetime.fromisoformat(keys["expiry_time"].replace("Z", "+00:00"))
            except (KeyError, TypeError, ValueError):
                until = None
            # All in one step: the settings page may read it in another thread.
            info.update(renewals=info["renewals"] + (info["keys_at"] is not None), started=info["started"] or now,
                        keys_at=now, until=until, failed_at=None, error=None)
            return keys
        return noted

    def sign_in_status(self) -> dict[str, Any]:
        """How old the session's keys are, for the Sign-in status line: kind ("role": the tool's role keys,
        renewed before they run out; "own": the own sign-in, read again about once a minute; "fixed": tests and
        stand-ins), started (first keys), keys_at, until, renewals and the last failure (failed_at, error, plain
        words). Times are aware datetimes or None (nothing asked of AWS yet). No keys, names or numbers."""
        kind = "fixed" if self._factory is not None else ("role" if self.role_arn else "own")
        return {"kind": kind, **self._sign_in}

    def role_keys(self, own: Any) -> Callable[[], dict[str, str]]:
        """Switch to the tool's role with the own sign-in as it is now (read again on every switch).
        With session_factory (tests), the given own session is used, as in the kit."""
        if self._factory is not None and own is not None:
            return super().role_keys(own)

        def fetch() -> dict[str, str]:
            try:
                own = self.own_session()
                sts = own.client("sts")
                if (keys := self._already_the_role(own, sts)) is not None:
                    return keys
            except Exception as e:  # the profile was removed, or no sign-in at all now
                raise self._switch_failed(e)
            try:
                return KitAwsAccess.role_keys(self, _Fixed(sts))()
            except KitRoleSwitchFailed as e:
                raise self._switch_failed(e.__cause__ or e)
        return fetch

    def _switch_failed(self, e: BaseException) -> KitRoleSwitchFailed:
        """The error to raise, its cause set to what the failure is (GONE.translate), which GONE.lost reads."""
        said = GONE.translate(e, self._own_command())
        gone = isinstance(said, GONE.ConnectionGone)
        out = said if gone else RoleSwitchFailed(str(self.role_arn), said)
        out.__cause__ = e if gone else said
        return out

    def _already_the_role(self, own: Any, sts: Any) -> dict[str, str] | None:
        """The own sign-in's keys when it is the tool's role already: the machine identity (identity.py) signs in as the
        role, which may not switch to itself. Asked only of a sign-in that a command hands out (credential_process),
        so a person's own sign-in switches as before, with no call more."""
        from botocore.credentials import ProcessProvider
        credentials = own.get_credentials()
        if credentials is None or credentials.method != ProcessProvider.METHOD:
            return None
        frozen = credentials.get_frozen_credentials()
        found = re.fullmatch(r"arn:(aws[\w-]*):sts::([0-9]{12}):assumed-role/([^/]+)/.+",
                             str(sts.get_caller_identity().get("Arn", "")))
        role = re.fullmatch(r"arn:(aws[\w-]*):iam::([0-9]{12}):role/(?:.*/)?([^/]+)", str(self.role_arn))
        if not found or not role or found.groups() != role.groups():
            return None
        until = getattr(credentials, "_expiry_time", None) or datetime.now(timezone.utc) + OWN_SIGN_IN_READ_AGAIN
        return {"access_key": frozen.access_key, "secret_key": frozen.secret_key, "token": frozen.token or "",
                "expiry_time": until.isoformat()}

    def account_id(self) -> str:
        """The signed-in account. The own sign-in is read again while the service runs, and the profile may by then be
        for another account: a due reading is done first, and new keys (own_keys) ask AWS again."""
        if self._account is not None and self._factory is None and not self.role_arn:
            if (credentials := self.session().get_credentials()) is not None:
                credentials.get_frozen_credentials()
        found = ""
        for _ in range(3):
            with self._account_lock:
                kept, sign_in = self._account, self._sign_ins
            if kept is not None:
                return kept
            said = self._raw_client("sts").get_caller_identity()
            found, arn = str(said["Account"]), said.get("Arn")
            # Kept so a sign-in outside the standard regions is said as that (partitions.py). Never shown.
            self.caller_arn = arn if isinstance(arn, str) else ""
            with self._account_lock:
                if sign_in == self._sign_ins:
                    self._account = found
                    return found
            # The sign-in changed while AWS was asked: the answer may be the old one's, so ask again.
        return found

    def forget_account(self) -> None:
        """The own sign-in is another one now: the account is asked for again."""
        with self._account_lock:
            self._sign_ins += 1
            self._account = None

    def own_keys(self) -> dict[str, str]:
        """The own sign-in's keys as they are now, in botocore's refresh form, to be read again soon."""
        from botocore.exceptions import NoCredentialsError
        try:
            credentials = self.own_session().get_credentials()
            if credentials is None:
                raise NoCredentialsError()
            keys = credentials.get_frozen_credentials()
        except Exception as e:
            said = GONE.translate(e, self._own_command())
            if said is e:
                raise
            raise said from e
        if not keys.access_key or not keys.secret_key:
            raise NoCredentialsError()
        if keys.access_key != self._own_key:
            first, self._own_key = self._own_key is None, keys.access_key
            if not first:
                self.forget_account()
        expiry = datetime.now(timezone.utc) + OWN_SIGN_IN_READ_AGAIN
        return {"access_key": keys.access_key, "secret_key": keys.secret_key, "token": keys.token or "",
                "expiry_time": expiry.isoformat()}

    def s3(self, region: str) -> Any:
        """The S3 client for a region."""
        return self.client("s3", region)

    def cloudwatch(self, region: str) -> Any:
        """The CloudWatch client for a region."""
        return self.client("cloudwatch", region)

    def report_reader(self, region: str, bucket: str, folder: str) -> Any:
        """The one exception to "never objects": Storage Lens's own report files, in one folder of the
        access-log bucket (lens.ReportReader refuses any other key; the role allows only that folder)."""
        from tidewater_toolkit.aws import GuardedClient

        from .lens import ReportReader
        raw = self._raw_client("s3", region_name=region)
        return ReportReader(GuardedClient(raw, "s3", frozenset({"list_objects_v2", "get_object"})), bucket, folder)

    def inventory_reader(self, region: str, bucket: str, folder: str) -> Any:
        """One bucket's inventory reports in the access-log bucket: whether they are there, and their manifests
        (inventory_health.InventoryReader refuses any other key; the role allows only manifest.json). Never the lists,
        which hold the names of files."""
        from tidewater_toolkit.aws import GuardedClient

        from .inventory_health import InventoryReader
        raw = self._raw_client("s3", region_name=region)
        return InventoryReader(GuardedClient(raw, "s3", frozenset({"list_objects_v2", "get_object"})), bucket, folder)

    def log_reader(self, region: str, bucket: str) -> Any:
        """The access logs under s3/ of one access-log bucket, for the Forgotten tile's last-read dates
        (forgotten.LogReader refuses any other key; the role allows only those folders; counts and dates only
        are kept)."""
        from tidewater_toolkit.aws import GuardedClient

        from .forgotten import LogReader
        raw = self._raw_client("s3", region_name=region)
        return LogReader(GuardedClient(raw, "s3", frozenset({"list_objects_v2", "get_object"})), bucket)


def _at(session: Any, endpoint_url: str | None) -> Any:
    return _EndpointSession(session, endpoint_url) if endpoint_url and session is not None else session


class _EndpointSession:
    """A boto3 session whose clients all go to one address (endpoint_url), S3 by path (bucket names in the
    path, as LocalStack on localhost needs). Everything else passes through."""

    def __init__(self, session: Any, endpoint_url: str) -> None:
        self._inner, self.endpoint_url = session, endpoint_url

    def client(self, service: str, *args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("endpoint_url", self.endpoint_url)
        if service == "s3" and "config" not in kwargs:
            from botocore.config import Config
            kwargs["config"] = Config(s3={"addressing_style": "path", **NO_ACCELERATE})
        return self._inner.client(service, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _Fixed:
    """Hands the kit's role switch one STS client already made (from the own sign-in as it is now)."""

    def __init__(self, sts: Any) -> None:
        self._sts = sts

    def client(self, service: str) -> Any:
        return self._sts


def _botocore_session(profile: str | None, config_file: str = "") -> Any:
    """A botocore session for a profile; with config_file, for the default sign-in and region of that one file alone."""
    from botocore.session import Session
    if not config_file:
        return Session(profile=profile)
    alone = Session()
    for name, value in (("config_file", config_file), ("credentials_file", os.devnull), ("profile", "default")):
        alone.set_config_variable(name, value)
    return alone


def reading_botocore_session(fetch: Callable[[], dict[str, str]], profile: str | None, config_file: str = "") -> Any:
    """A botocore session (the profile's region and settings) whose keys come from fetch() and are
    fetched again before they run out (botocore asks a quarter of an hour early, insists at ten)."""
    from botocore.credentials import CredentialProvider, RefreshableCredentials

    class Provider(CredentialProvider):
        METHOD = "tidewater-read-again"

        def load(self) -> Any:
            return RefreshableCredentials.create_from_metadata(metadata=fetch(), refresh_using=fetch,
                                                               method=self.METHOD)

    botocore_session = _botocore_session(profile, config_file)
    botocore_session.user_agent_extra = USER_AGENT
    botocore_session.set_default_client_config(call_limits())   # every client: time limits and standard retries
    add_rule(botocore_session.get_component("event_emitter"))   # and no write repeated blindly
    DOOR.guard(botocore_session.get_component("event_emitter"))     # and nothing sent once this computer is disconnected
    chain = botocore_session.get_component("credential_provider")
    chain.insert_before(chain.providers[0].METHOD, Provider())  # first in line, always
    return botocore_session
