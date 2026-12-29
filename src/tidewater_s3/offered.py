"""What an install connected with the setup file offers: the one list.

Two kinds of install. One made with tw-s3 setup, by an administrator with a sign-in of their own: it offers
everything, and nothing here changes that. One connected with the setup file (the stack; connect/): its role is one
fixed text, so two things its role cannot do are not offered there, and five that end in "run tw-s3 setup" are
offered only once the setting that step gives is in the settings.

Which kind: connect.connected(settings), which Disconnect from AWS already uses. It reads this computer's own sign-in
file and says whether the stack made it. Nothing is guessed from a refusal or a missing permission at run time.

FILE_INSTALL is the list. tests/test_offered.py holds it against the test of that role (test_role_setup_file.py),
both ways: a feature offered there whose calls the setup file's role does not allow fails, and so does a feature
held back whose calls are all allowed. Every call the tool can send belongs to one line, so a new feature's calls
land on the list too. The pages ask offered(); a page that shows a feature held back, or hides one offered, fails
the same test file.

To undo all of it in one place: HIDE = False. Every install then offers what it offered before this file.
"""
from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

# The one place to undo: False, and every install offers everything.
HIDE = True

# End user services (a signed-in person's own buckets, and their files in the console) is not in the first release: it comes back
# later as an add-on tool. False: its addresses answer like ones that do not exist, and no list of S3 names them. It is no line of
# FILE_INSTALL, as that list is only for installs connected with the setup file, and this holds for every install.
END_USER_SERVICES = False

YES = "offered"
NO = "not offered: the setup file's role cannot do it"


@dataclass(frozen=True)
class Feature:
    """One line of the list. offer: YES, NO, or the name of the setting a setup step gives (offered once it is
    set). calls: what belongs to it, as "action" or "action on kind" (that test's kinds of resource), * for any run
    of letters; the first line that matches a call owns it. grant_modes: access levels whose key grant is its own.
    actions: the plan actions that belong to it alone; not offered, its form and its plan are not there either, for
    someone who has the address (asks)."""
    key: str
    what: str
    offer: str
    calls: tuple[str, ...] = ()
    grant_modes: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()


FILE_INSTALL: tuple[Feature, ...] = (
    # ---- the setup file's role has the permissions for two of these (setup.SETUP_FILE_ONLY), and not for the other two:
    Feature("request-numbers", "Turn request numbers on or off for a bucket", YES, ("s3:PutMetricsConfiguration",)),
    Feature("malware-scanning", "Set malware scanning", NO, ("guardduty:*", "iam:PassRole on scanner role"),
            actions=("scan",)),
    Feature("identity-center-owners", "Owner list from Identity Center", YES, ("sso:*", "identitystore:*")),
    Feature("replicate-access-with-key", "Replicate access on a bucket with its own key", NO, grant_modes=("replicate",)),
    # ---- these end in "run tw-s3 setup": offered once the setting that step gives is there
    Feature("replication", "Set replication", "replication_role_arn",
            ("s3:PutReplicationConfiguration", "s3:CreateJob", "iam:PassRole on replication role"), actions=("replicate",)),
    Feature("backups", "Set backups", "backup_role_arn",
            ("backup:Create*", "backup:Update*", "backup:Delete*", "backup:TagResource", "iam:PassRole on backup role"),
            actions=("backup",)),
    Feature("inventory-reports", "Set inventory reports", "access_log_buckets", ("s3:PutInventoryConfiguration",),
            actions=("inventory",)),
    Feature("storage-report", "The Storage Lens report (earlier versions, unfinished uploads)", "access_log_buckets",
            ("s3:PutStorageLensConfiguration", "s3:DeleteStorageLensConfiguration"), actions=("lens",)),
    Feature("access-logs", "Access logs (Forgotten, the Regions count)", "access_log_buckets",
            ("s3:ListBucket on log bucket", "s3:GetObject on log file")),
    # ---- everything else the tool does: offered
    Feature("access", "Add and remove access, with the bucket's key", YES, ("kms:*", "iam:ListRoles", "iam:ListUsers")),
    Feature("access-points", "Access points", YES, ("s3:* on access point", "s3:ListAccessPoints",
                                                    "s3:ListMultiRegionAccessPoints", "ec2:DescribeVpcs")),
    Feature("table-buckets", "Table buckets and their analytics", YES, ("s3tables:*", "glue:*")),
    Feature("high-speed-buckets", "High speed (directory) buckets", YES, ("s3express:*",)),
    Feature("event-notifications", "Set event notifications", YES,
            ("s3:PutBucketNotification", "s3:GetBucketNotification", "sqs:*", "sns:*", "lambda:*", "events:*")),
    Feature("buckets", "New bucket, change, repair, adopt, empty, delete, storage, lock, limit, network, CORS", YES,
            ("s3:* on bucket",)),
    Feature("looking", "The check, the numbers, who can reach a bucket, what changed", YES, ("*",)),
)
BY_KEY = {f.key: f for f in FILE_INSTALL}


def owner_of(action: str, kind: str = "any") -> Feature:
    """The line a call belongs to: the first whose calls match the action, or the action on that kind of resource."""
    for f in FILE_INSTALL:
        if any(fnmatchcase(action, c) or fnmatchcase(f"{action} on {kind}", c) for c in f.calls):
            return f
    return FILE_INSTALL[-1]     # never reached: the last line takes any call


def by_setup_file(settings: Any) -> bool:
    """Whether this install was connected with the setup file (the stack), not made with tw-s3 setup."""
    if not HIDE:
        return False
    from .connect import connected
    try:
        return connected(settings) is not None
    except (OSError, ValueError):       # a sign-in folder that cannot be read is no proof of the stack: offer as before
        return False


def offered(settings: Any, key: str, region: str | None = None) -> bool:
    """Whether the pages offer this feature here. Always True on an install made with tw-s3 setup. region: for the
    lines that follow access_log_buckets, the bucket's region; left out, any region with a log bucket counts."""
    feature = BY_KEY[key]
    if feature.offer == YES or not by_setup_file(settings):
        return True
    if feature.offer == NO:
        return False
    value = getattr(settings, feature.offer)
    if isinstance(value, dict):
        return bool(value.get(region)) if region else any(value.values())
    return bool(value)


def asks(settings: Any, action: str) -> bool:
    """Whether the service has this action's form and plans it here: not for a feature that is not offered. The
    answer is then the one an action or a form that does not exist gets, so no page and no address leads to a call the
    role cannot make, or to words that end in "run tw-s3 setup"."""
    return all(offered(settings, f.key) for f in FILE_INSTALL if action in f.actions)


def scans(settings: Any) -> bool:
    """Whether anything here may ask GuardDuty: the pages, the check and tw-s3 scan. Not on an install connected with the
    setup file, whose role has none of the scan permissions, unless scan_buckets names buckets: then tw-s3 setup was run for
    them by hand."""
    return offered(settings, "malware-scanning") or bool(settings.scan_buckets)
