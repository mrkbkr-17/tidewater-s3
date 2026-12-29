"""Object permissions. Reserved tags record intent independently of the bucket policy.

Two kinds of principal:

- an IAM role or user ARN, or an account number (`tw-s3 grant`): one statement naming it.
- a group from IAM Identity Center (the Access card, `group:ACCOUNT:GROUP_ID:role:ROLE_NAME`): policies cannot
  name a group either, so the statement allows the group's sign-in role in this account, as mapped in Settings >
  S3 > Groups (setting group_roles; `aws:PrincipalArn` is that role, at any path). Whoever is in the group signs
  in with that role, so people who join later get it and people who leave lose it. A group with no role mapped
  cannot be picked. Grants made before the mapping (`group:ACCOUNT:GROUP_ID:PERMISSION_SET[/...]`, the roles of
  the group's permission sets, `.../aws-reserved/sso.amazonaws.com/[REGION/]AWSReservedSSO_NAME_*`) are still
  read, listed and removable; new ones are never made.
- a person from IAM Identity Center (the Access card, `person:ACCOUNT:USERNAME`): bucket policies cannot name
  an Identity Center user, so the statement allows any principal of this account that is an Identity Center
  role (path aws-reserved/sso.amazonaws.com, which only Identity Center can make or assume) and whose session
  name is the person's user name (Identity Center sets it at sign-in). Fixed to this account, so Block Public
  Access still sees it as not public. People can also list the bucket (or their folder). On a bucket with its
  own KMS key, people get one statement in the key's policy with the same conditions (key_statement); roles get a
  KMS grant (key_spec).

Levels: Read, Write, Read/write and Admin, as on a file system. Read lists, opens and downloads; Write adds, replaces
and deletes without opening; Read/write is both; there is no execute. Every kind of grantee gets the same. A delete is s3:DeleteObject
only, and no level ever gets s3:DeleteObjectVersion: the old version stays until the bucket's clean-up rule removes it
(kept_words says when, or that a delete is final where versioning is not on). Admin is
objects plus the bucket's own everyday settings, never its policy, tags, encryption, versioning, object lock, public
access block or the bucket itself.

A grant's record holds one saved word for its level (MODES). Grants made by an earlier version keep the words and
exactly the rights they were made with (OLDER): a role's or single user's read, write and read-write never listed
and never deleted, and a person's or group's write never deleted. The levels as they are now have words of their own (r, w, rw;
fresh_mode), so that no grant gains a right by an upgrade: a program given add-only stays add-only until someone gives
it Write again. A person's or group's read and read-write did not change, so they keep their words.
"""
import hashlib
import json
import re
from dataclasses import dataclass, replace

from tidewater_toolkit.measure import and_words

from . import partitions as PARTITIONS
from . import shown as NAMES
from .acl import acls_on
from . import tags as TAGS
from . import key_health as KEYS
from . import policy_size as SIZE
from . import unread as UNREAD
from .lifecycle import rules_in
from .network import TAG_NETWORK, statement_for as network_statement
from .openness import normal_statement
from .plan import Call, Plan, same
from .recipe import PlanRefused, TAG_MANAGED_BY, TAG_SENSITIVITY, day_words, tls_only_policy
from .who_list import USER_NOTE

PREFIX = "TwGrant"
# Access points (access_points.py): while a bucket has points of the tool's it keeps this tag, and its policy keeps
# one statement delegating object access to access points of this account (AWS's recommended pattern).
TAG_ACCESS_POINTS = "TwAccessPoints"
DELEGATE_SID = "TwAccessPointsDelegate"
DELEGATED_ACTIONS = ["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject", "s3:PutObjectTagging", "s3:DeleteObject",
                     "s3:AbortMultipartUpload", "s3:ListBucket", "s3:ListMultipartUploadParts"]
# The saved word of a grant -> what a role or single user gets on objects. read, write and read-write are the words
# of grants made by an earlier version and are never changed (see the top of this file); r, w and rw are today's levels.
MODES = {"read": ["s3:GetObject"], "write": ["s3:PutObject"],
         "read-write": ["s3:GetObject", "s3:PutObject"],
         "r": ["s3:GetObject"],
         "w": ["s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
         "rw": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
         # Another account's replication role may write copies here (S3 does the copying).
         "replicate": ["s3:ReplicateObject", "s3:ReplicateDelete", "s3:ReplicateTags",
                       "s3:ObjectOwnerOverrideToBucketOwner"],
         # Access card: everything Read/write does, plus the bucket's everyday settings (see ADMIN_BUCKET).
         "admin": ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectTagging", "s3:PutObject",
                   "s3:PutObjectTagging", "s3:DeleteObject", "s3:AbortMultipartUpload"]}
# What a person (Identity Center user) gets on objects: listing comes from the bucket statement. How long a deleted
# file's old version stays is the bucket's own (kept_words).
# read and read-write are today's Read and Read/write for them (nothing changed); write is the older Write (no
# delete), w today's.
PERSON_OBJECT = {"read": ["s3:GetObject"], "write": ["s3:PutObject", "s3:AbortMultipartUpload"],
                 "read-write": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
                 "w": MODES["w"], "admin": MODES["admin"]}
# The levels a person types or picks (command line, forms, API), and the level each saved word belongs to.
TYPED = ("read", "write", "read-write", "replicate", "admin")
LEVEL_OF = {"read": "read", "r": "read", "write": "write", "w": "write", "read-write": "read-write", "rw": "read-write",
            "admin": "admin", "replicate": "replicate"}
# A role or single user whose level lists file names (people and groups always do, and Admin): today's Read and
# Read/write. The list is limited to the folder when the grant has one (the s3:prefix condition in statements()).
ROLE_LISTS = ("r", "rw")
CANT_DELETE = ", can't delete"
CANT_LIST = ", can't list"
# Admin on the bucket itself: read every setting, change only the everyday ones. Never: DeleteBucket,
# Put/DeleteBucketPolicy, PutBucketTagging (the tool's records), PutBucketPublicAccessBlock, ACLs, ownership,
# PutBucketVersioning, PutEncryptionConfiguration, PutBucketObjectLockConfiguration, replication, logging,
# DeleteObjectVersion or bypassing an object lock (the list NEVER below).
ADMIN_BUCKET = ["s3:ListBucketVersions", "s3:ListBucketMultipartUploads", "s3:GetBucketTagging",
                "s3:GetBucketPolicy", "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration",
                "s3:GetLifecycleConfiguration", "s3:GetBucketCORS", "s3:GetBucketNotification",
                "s3:GetBucketLogging", "s3:GetReplicationConfiguration", "s3:GetBucketObjectLockConfiguration",
                "s3:GetBucketPublicAccessBlock", "s3:GetBucketOwnershipControls", "s3:GetInventoryConfiguration",
                "s3:GetIntelligentTieringConfiguration", "s3:GetMetricsConfiguration",
                "s3:PutLifecycleConfiguration", "s3:PutBucketCORS", "s3:PutBucketNotification",
                "s3:PutInventoryConfiguration", "s3:PutIntelligentTieringConfiguration", "s3:PutMetricsConfiguration"]
NEVER = ("s3:DeleteBucket", "s3:PutBucketPolicy", "s3:DeleteBucketPolicy", "s3:PutBucketTagging",
         "s3:PutBucketPublicAccessBlock", "s3:PutBucketAcl", "s3:PutObjectAcl", "s3:PutBucketOwnershipControls",
         "s3:PutBucketVersioning", "s3:PutEncryptionConfiguration", "s3:PutBucketObjectLockConfiguration",
         "s3:PutReplicationConfiguration", "s3:PutBucketLogging", "s3:DeleteObjectVersion",
         "s3:BypassGovernanceRetention")
PERSON_RE = re.compile(r"person:([0-9]{12}):([A-Za-z0-9_+=,.@-]{1,64})")
# A group by its permission sets (Identity Center allows [\w+=,.@-]{1,32}; a comma cannot go in an S3 tag, so not here).
GROUP_RE = re.compile(r"group:([0-9]{12}):([A-Za-z0-9-]{1,47}):([A-Za-z0-9_+=.@-]{1,32}(?:/[A-Za-z0-9_+=.@-]{1,32}){0,5})")
# A group by its sign-in role (Settings > S3 > Groups): an IAM role name (no comma: it cannot go in an S3 tag).
GROUP_ROLE_RE = re.compile(r"group:([0-9]{12}):([A-Za-z0-9-]{1,47}):role:([A-Za-z0-9_+=.@-]{1,64})")
# Identity Center's roles in an account all sit under this path; only Identity Center can make or assume them.
SSO_ROLE_PATH = "role/aws-reserved/sso.amazonaws.com/*"
# The names, the same everywhere. A grant's own name is Grant.level:
# an older grant that cannot delete, or an older Read that cannot list, says so after the name.
LEVEL_NAMES = {"read": "Read", "write": "Write", "read-write": "Read/write", "admin": "Admin", "replicate": "Replicate"}
LEVELS = {mode: LEVEL_NAMES[level] for mode, level in LEVEL_OF.items()}
# The line under the choice on both forms; each is true for every kind of grantee (tests/test_levels.py holds it).
LEVEL_LINES = {"read": "Open and download files.",
               "write": "Add, change and delete files, not open them.",
               "read-write": "Open, add, change and delete files.",
               "admin": "Read/write, plus change bucket settings."}
# Said with every plan that gives a delete (deletes_note). An Admin may set the bucket's lifecycle, which removes versions.
NO_VERSION = "No level can delete a version directly; an Admin can change the rules that clean up earlier versions."
PERSON_LEVEL_TEXT = {
    "read": "can list and read objects",
    "write": "can list and add objects",
    "w": "can list, add, replace and delete objects, not read them",
    "read-write": "can list, read, add, replace and delete objects",
    "admin": ("can do all Read/write allows, and read the bucket's settings and change its lifecycle, CORS, "
              "event notifications, inventory, archive tiers and request metrics; never its policy, tags, "
              "encryption, versioning, object lock or public access block, and never delete it"),
}
ROLE_LEVEL_TEXT = {"read": "can read objects (no listing)", "write": "can add objects (no listing)",
                   "read-write": "can read and add objects (no listing, no deletes)",
                   "r": "can list and read objects",
                   "w": "can add, replace and delete objects, not list or read them",
                   "rw": "can list, read, add, replace and delete objects",
                   "admin": PERSON_LEVEL_TEXT["admin"], "replicate": "can receive replicated copies"}


def fresh_mode(principal, level):
    """The saved word of a grant made now, for the level a person typed or picked. Write is new for everybody (it
    deletes); Read and Read/write are new for a role, single user or account (they list, and Read/write deletes) and
    unchanged for a person or group. Anything else (admin, replicate, a word that is already today's, or no level at
    all) comes back as it is, for Grant.parse to judge."""
    identity = isinstance(principal, str) and principal.startswith(("person:", "group:", "user:"))
    if level == "write":
        return "w"
    if not identity and level in ("read", "read-write"):
        return {"read": "r", "read-write": "rw"}[level]
    return level


def level_name(mode, principal=""):
    """A grant's level as shown, from its saved word and who it is for: Read, Write, Read/write, Admin; an older
    grant without delete is "Write, can't delete" or "Read/write, can't delete", and an older Read that shows no
    file names (a role's, a single user's or an account's) is "Read, can't list"."""
    identity = str(principal).startswith(("person:", "group:"))
    older = mode == "write" or (mode == "read-write" and not identity)
    return LEVELS.get(mode, mode) + (CANT_DELETE if older else CANT_LIST if mode == "read" and not identity else "")


@dataclass(frozen=True)
class Grant:
    """One access given on a bucket: who (principal), the saved word of the level (mode, see MODES) and the folder ("" is the whole bucket).
    Kept as a bucket tag, sid -> value, from which the policy's statements are written again."""
    principal: str
    mode: str
    folder: str

    @classmethod
    def parse(cls, principal, mode, folder=""):
        """A Grant from what was typed, sent or kept, or PlanRefused with a sentence for the field that is wrong. An account number becomes its
        root ARN, and a folder ends with "/"."""
        # A plan file or API body may carry anything: only text is a principal, a level or a folder.
        if not isinstance(principal, str):
            raise PlanRefused({"principal": "use a role or user ARN or an account number"})
        if not isinstance(mode, str):
            raise PlanRefused({"mode": "choose read, write, read-write or admin"})
        if not isinstance(folder, str):
            raise PlanRefused({"folder": "use a literal folder path without wildcards"})
        person = principal.startswith("person:")
        if person and not PERSON_RE.fullmatch(principal):
            raise PlanRefused({"principal": "an Identity Center user name: letters, digits and + = , . @ _ - "
                                            "(at most 64)"})
        if principal.startswith("group:"):
            if not (GROUP_ROLE_RE.fullmatch(principal) or GROUP_RE.fullmatch(principal)):
                raise PlanRefused({"principal": "an Identity Center group with its sign-in role (a role name of "
                                                "letters, digits and + = . @ _ -)"})
            person = True   # same rules as a person from here on (this account only, no replicate)
        if re.fullmatch(r"[0-9]{12}", principal):
            principal = f"arn:aws:iam::{principal}:root"
        if not person and (apart := PARTITIONS.arn_refusal(principal)):
            raise PlanRefused({"principal": apart})
        if not person and not re.fullmatch(r"arn:aws:iam::[0-9]{12}:(root|(?:role|user)/[A-Za-z0-9_+=.@-]+(?:/[A-Za-z0-9_+=.@-]+)*)", principal):
            raise PlanRefused({"principal": "use a role or user ARN or an account number"})
        if mode not in MODES or (person and mode not in PERSON_OBJECT):
            raise PlanRefused({"mode": "choose read, write, read-write or admin" + ("" if person else " (or replicate)")})
        if mode == "admin" and folder.strip("/"):
            raise PlanRefused({"folder": "Admin is for the whole bucket; leave Folder empty"})
        if folder:
            parts = folder.removesuffix("/").split("/")
            if any(p in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.=-]+", p) for p in parts):
                raise PlanRefused({"folder": "use a literal folder path without wildcards" + NAMES.folder_not_taken(folder)})
            folder = "/".join(parts) + "/"
        grant = cls(principal, mode, folder)
        if len(grant.value) > 256:
            raise PlanRefused({"principal": "grant exceeds the bucket tag size limit"})
        return grant

    @property
    def value(self):
        """The bucket tag's value: principal, mode and folder, parted by spaces (none of them can hold one)."""
        return f"{self.principal} {self.mode} {self.folder or '/'}"

    @property
    def sid(self):
        """The tag's key and the policy statement's Sid, worked out from value, so a record changed by hand is noticed."""
        return PREFIX + hashlib.sha256(self.value.encode()).hexdigest()[:24]

    @property
    def is_person(self):
        """Whether this is one person from IAM Identity Center."""
        return self.principal.startswith("person:")

    @property
    def is_group(self):
        """Whether this is a group from IAM Identity Center."""
        return self.principal.startswith("group:")

    @property
    def is_identity(self):
        """A person or a group from Identity Center (named by sign-in conditions, never by an ARN)."""
        return self.is_person or self.is_group

    @property
    def group_id(self):
        """The group's id in Identity Center; "" for anyone else."""
        return self.principal.split(":")[2] if self.is_group else ""

    @property
    def sign_in_role(self):
        """The group's sign-in role name (Settings > S3 > Groups), or "" (a person, a role, an older group grant)."""
        return self.principal.split(":")[4] if self.is_group and self.principal.count(":") == 4 else ""

    @property
    def permission_sets(self):
        """An older group grant's permission sets (before the sign-in role mapping), else ()."""
        if not self.is_group or self.sign_in_role:
            return ()
        return tuple(self.principal.split(":")[3].split("/"))

    @property
    def account(self):
        """The AWS account the principal belongs to."""
        return self.principal.split(":")[1] if self.is_identity else self.principal.split(":")[4]

    @property
    def user_name(self):
        """The person's user name in Identity Center; "" for anyone else."""
        return self.principal.split(":", 2)[2] if self.is_person else ""

    @property
    def level(self):
        """The level as shown everywhere: Read, Write, Read/write, Admin; "..., can't delete" or "Read, can't list" for an
        older grant."""
        return level_name(self.mode, self.principal)

    @property
    def older(self):
        """Made by an earlier version with rights today's level of that name does not have alone: it lists or deletes
        less. Kept, shown and removed exactly; never made again except to take back a removal (goback.py)."""
        return self.mode == "write" or (self.mode in ("read", "read-write") and not self.is_identity)

    @property
    def lists(self):
        """Whether this grant lets them see file names (in its folder)."""
        return self.is_identity or self.mode == "admin" or self.mode in ROLE_LISTS

    @property
    def allows(self):
        """What it lets them do, in single words, read from the rights themselves: open, add, delete, list, settings
        (Admin), copies (replicate)."""
        held = (PERSON_OBJECT if self.is_identity else MODES)[self.mode]
        words = {word for word, right in (("open", "s3:GetObject"), ("add", "s3:PutObject"), ("delete", "s3:DeleteObject"),
                                          ("copies", "s3:ReplicateObject")) if right in held}
        return words | ({"list"} if self.lists else set()) | ({"settings"} if self.mode == "admin" else set())

    @property
    def who(self):
        """The principal in plain words (a person's user name, else the ARN)."""
        if self.is_group:
            return f"Identity Center group {self.group_id}"
        return f"Identity Center user {self.user_name}" if self.is_person else self.principal

    def validate(self, account, settings):
        """PlanRefused when this account and its settings do not allow the grant: another account must be in
        grant_accounts, and never gets Admin."""
        if self.is_identity and self.account != account:
            raise PlanRefused({"principal": "people from another account are not offered; this account only"})
        if self.mode == "admin" and self.account != account:
            raise PlanRefused({"principal": "Admin is for this account only"})
        if self.account not in (account, *settings.grant_accounts):
            raise PlanRefused({"principal": "external account is not in grant_accounts"})

    def statements(self, bucket):
        """The policy statements for this grant: objects, then (for a grant that lists) the bucket itself. The list
        is limited to the grant's folder: s3:prefix must be the folder or start with it (it ends with "/", so a
        name that only starts like the folder does not pass, and a request with no prefix at all does not either)."""
        if self.is_identity:
            principal, cond, actions = {"AWS": "*"}, self.sign_in_condition(), PERSON_OBJECT[self.mode]
        else:
            principal, cond, actions = {"AWS": self.principal}, None, MODES[self.mode]
        first = {"Sid": self.sid, "Effect": "Allow", "Principal": principal,
                 "Action": actions[0] if len(actions) == 1 else actions,
                 "Resource": f"arn:aws:s3:::{bucket}/{self.folder}*"}
        if cond:
            first["Condition"] = cond
        out = [first]
        if self.lists:
            bucket_actions = ["s3:ListBucket"] + ([] if self.folder else ["s3:GetBucketLocation"])
            if self.mode == "admin":
                bucket_actions += ADMIN_BUCKET
            second = {"Sid": self.sid + "Bucket", "Effect": "Allow", "Principal": principal,
                      "Action": bucket_actions, "Resource": f"arn:aws:s3:::{bucket}"}
            bcond = {k: dict(v) for k, v in (cond or {}).items()}
            if self.folder:
                bcond.setdefault("StringLike", {})["s3:prefix"] = [self.folder, self.folder + "*"]
            if bcond:
                second["Condition"] = bcond
            out.append(second)
        return out

    def sign_in_condition(self):
        """Who this is, as policy conditions (people and groups): an Identity Center role of this account, and
        for a person their session name, for a group the roles of its own permission sets."""
        cond = {"StringEquals": {"aws:PrincipalAccount": self.account}}
        if self.is_group and self.sign_in_role:
            cond["ArnLike"] = {"aws:PrincipalArn": role_arns(self.account, self.sign_in_role)}
        elif self.is_group:
            cond["ArnLike"] = {"aws:PrincipalArn": group_role_arns(self.account, self.permission_sets)}
        else:
            cond["ArnLike"] = {"aws:PrincipalArn": f"arn:aws:iam::{self.account}:{SSO_ROLE_PATH}"}
            cond["StringLike"] = {"aws:userid": f"*:{self.user_name}"}
        return cond

    def words(self, name=""):
        """What this grant lets someone do, in plain words."""
        texts = PERSON_LEVEL_TEXT if self.is_identity else ROLE_LEVEL_TEXT
        if self.is_group:
            name = f"Everyone in group {name or self.group_id}"
        where = f"in folder {self.folder}" if self.folder else "in the whole bucket"
        return f"{name or self.who} {texts[self.mode]}, {where}."


def role_arns(account, name):
    """One role of this account by name, at any path (role names are unique in an account; Identity Center's sit
    under aws-reserved/sso.amazonaws.com/[REGION/])."""
    return [f"arn:aws:iam::{account}:role/{name}", f"arn:aws:iam::{account}:role/*/{name}"]


def group_role_arns(account, permission_sets):
    """The roles Identity Center makes in this account for these permission sets (AWSReservedSSO_NAME_ and a
    suffix; under sso.amazonaws.com/, or sso.amazonaws.com/REGION/ when Identity Center is not in us-east-1)."""
    base = f"arn:aws:iam::{account}:role/aws-reserved/sso.amazonaws.com/"
    return [p for name in permission_sets
            for p in (f"{base}AWSReservedSSO_{name}_*", f"{base}*/AWSReservedSSO_{name}_*")]


def grants(tags):
    """The grants recorded in a bucket's tags, in the order of their keys. PlanRefused when a record was changed by hand."""
    result = []
    for key in sorted(tags):
        if key.startswith(PREFIX):
            parts = tags[key].split(" ")
            if len(parts) != 3:
                raise PlanRefused({"grants": "invalid access tag"})
            grant = Grant.parse(parts[0], parts[1], "" if parts[2] == "/" else parts[2])
            if grant.sid != key or grant.value != tags[key]:
                raise PlanRefused({"grants": "access tag changed by hand"})
            result.append(grant)
    return result


def delegation_statement(bucket, account):
    """Object reads, writes and listing, only through an access point owned by this account; each point's own policy
    then says who gets what. A condition with a fixed account: Block Public Access does not count it as public."""
    return {"Sid": DELEGATE_SID, "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": list(DELEGATED_ACTIONS),
            "Resource": [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"],
            "Condition": {"StringEquals": {"s3:DataAccessPointAccount": account}}}


def delegate_of(tags, account):
    """The account to delegate to (the bucket has access points of the tool's), else ""."""
    return account if tags.get(TAG_ACCESS_POINTS) == "on" else ""


def policy(bucket, items, delegate="", network=None, tags=None):
    """TLS only, the grants' statements, the access points' delegation and the network rule
    (network.statement), in that order."""
    doc = tls_only_policy(bucket)
    doc["Statement"].extend(s for g in items for s in g.statements(bucket))
    if delegate:
        doc["Statement"].append(delegation_statement(bucket, delegate))
    if network:
        doc["Statement"].append(network)
    if "TwScanDeny" in (tags or {}):
        from .malware import deny_statement
        doc["Statement"].append(deny_statement(bucket))
    return doc


def policy_call(bucket, account, doc, items=()):
    """items: the grants the policy holds, so that a policy S3 would not take is refused with which to merge."""
    return Call("PutBucketPolicy", {"Bucket": bucket, "ExpectedBucketOwner": account, "Policy": SIZE.checked(doc, items)},
                "Enforce TLS and the managed object grants")


def with_grants(plan, tags, settings):
    """The plan with the bucket's grants (TwGrant tags) in its policy and tags."""
    items = grants(tags)
    delegate = delegate_of(tags, plan.account_id)
    network = network_statement(plan.bucket, tags, plan.account_id, settings)
    scan = {k: tags[k] for k in ("TwScan", "TwScanDeny") if k in tags}
    if not items and not delegate and not network and not scan:
        return plan
    for g in items:
        g.validate(plan.account_id, settings)
    doc = policy(plan.bucket, items, delegate, network, tags)
    calls = tuple(policy_call(plan.bucket, plan.account_id, doc, items) if c.operation == "PutBucketPolicy" else c
                  for c in plan.calls)
    marker = {TAG_ACCESS_POINTS: tags[TAG_ACCESS_POINTS]} if delegate else {}
    if network:
        marker[TAG_NETWORK] = tags[TAG_NETWORK]
    return replace(plan, calls=calls, expected={**plan.expected, "policy": doc,
                   "tags": {**plan.expected["tags"], **{g.sid: g.value for g in items}, **marker, **scan}})


def key_prefix(bucket):
    """The start of the name of every KMS grant the tool makes for this bucket: it tells them from other people's."""
    return "TwS3-" + bucket + "-grant-"


KEY_OPS = {"read": ["Decrypt"], "write": ["GenerateDataKey"], "read-write": ["Decrypt", "GenerateDataKey"],
           "r": ["Decrypt"], "w": ["Decrypt", "GenerateDataKey"], "rw": ["Decrypt", "GenerateDataKey"],
           "admin": ["Decrypt", "GenerateDataKey"], "replicate": ["Encrypt", "GenerateDataKey"]}


def key_spec(bucket, grant):
    """The KMS grant a role, user or account needs on the bucket's own key, limited to this bucket's data."""
    # Admin opens and adds files, so it gets the two operations Read/write gets, and no more: the key itself (its
    # policy, rotation, deletion) is never an Admin's.
    # Today's Write (w) also gets Decrypt, as a person's Write always has: S3 decrypts the data key to finish an
    # upload in parts. It opens no file: that takes s3:GetObject, which Write does not have.
    return {"Name": key_prefix(bucket) + grant.sid, "GranteePrincipal": grant.principal,
            "Operations": list(KEY_OPS[grant.mode]),
            "Constraints": {"EncryptionContextSubset": {"aws:s3:arn": f"arn:aws:s3:::{bucket}"}}}


def key_state(kms, key, bucket):
    """{key: its ARN, entries: {grant id: the KMS grant}} for this bucket's grants on the key that the tool made (read only)."""
    if ":alias/" in key:
        key = kms.describe_key(KeyId=key)["KeyMetadata"]["Arn"]
    entries = {}
    args = {"KeyId": key}
    while True:
        page = kms.list_grants(**args)
        for item in page["Grants"]:
            name = item.get("Name", "")
            if name.startswith(key_prefix(bucket)) and re.fullmatch(PREFIX + "[0-9a-f]{24}", name[len(key_prefix(bucket)):]):
                entries[item["GrantId"]] = {k: item.get(k) for k in ("Name", "GranteePrincipal", "Constraints")}
                entries[item["GrantId"]]["Operations"] = sorted(item["Operations"])
        if not page.get("Truncated"):
            return {"key": key, "entries": entries}
        args["Marker"] = page["NextMarker"]


# People on a bucket with its own KMS key: a KMS grant must name one IAM principal, and an Identity Center user
# is not one (their roles are shared by everyone with the same permission set). A key policy statement can carry
# the same conditions as the bucket policy, so each person gets one statement in the key's policy, used only
# through S3 in the bucket's region and only for this bucket's data (its encryption context).
KEY_POLICY_SIZE = 32768
PERSON_KEY_OPS = {"read": ["kms:Decrypt"],
                  # S3 also decrypts the data key to finish a multipart upload.
                  "write": ["kms:Decrypt", "kms:GenerateDataKey"],
                  "read-write": ["kms:Decrypt", "kms:GenerateDataKey"],
                  "w": ["kms:Decrypt", "kms:GenerateDataKey"],
                  "admin": ["kms:Decrypt", "kms:GenerateDataKey"]}


def key_sid_prefix(bucket):
    """The start of the Sid of every statement for this bucket in the key's policy."""
    return "TwS3-" + bucket + "-"


def key_statement(bucket, region, grant):
    """The key policy statement for one person's or group's grant (Identity Center only)."""
    arn = f"arn:aws:s3:::{bucket}"
    return {"Sid": key_sid_prefix(bucket) + grant.sid, "Effect": "Allow", "Principal": {"AWS": "*"},
            "Action": PERSON_KEY_OPS[grant.mode], "Resource": "*",
            "Condition": _key_condition(grant, region, arn)}


def _key_condition(grant, region, arn):
    cond = {k: dict(v) for k, v in grant.sign_in_condition().items()}
    cond["StringEquals"]["kms:ViaService"] = f"s3.{region}.amazonaws.com"
    # The bucket's ARN (S3 Bucket Keys) or one of its objects' (objects made without them).
    cond.setdefault("StringLike", {})["kms:EncryptionContext:aws:s3:arn"] = [arn, arn + "/*"]
    return cond


def key_statements(bucket, region, items):
    """The key policy's statements for the people and groups among items, in the order of their Sid."""
    return sorted((key_statement(bucket, region, g) for g in items if g.is_identity), key=lambda s: s["Sid"])


def normal_statements(statements):
    """This bucket's statements in one order and one spelling, for comparing what is there with what should be."""
    return sorted((normal_statement(s) for s in statements), key=lambda s: str(s.get("Sid", "")))


def policy_statements(doc):
    """A policy's statements as a list of objects, whatever shape it was written in (one statement object, a list,
    none); anything that is not a statement object is left out."""
    st = (doc or {}).get("Statement", []) if isinstance(doc, dict) else []
    st = [st] if isinstance(st, dict) else st if isinstance(st, list) else []
    return [s for s in st if isinstance(s, dict)]


def is_mine(statement, bucket):
    """Whether the tool wrote this key policy statement for this bucket, told by its Sid."""
    if not isinstance(statement, dict):
        return False
    sid = str(statement.get("Sid", ""))
    return sid.startswith(key_sid_prefix(bucket)) and re.fullmatch(
        PREFIX + "[0-9a-f]{24}", sid[len(key_sid_prefix(bucket)):]) is not None


def key_policy_state(kms, key, bucket):
    """The key's policy and this bucket's statements in it (read only)."""
    if ":alias/" in key or not key.startswith("arn:"):
        key = kms.describe_key(KeyId=key)["KeyMetadata"]["Arn"]
    doc = json.loads(kms.get_key_policy(KeyId=key, PolicyName="default")["Policy"])
    st = doc.get("Statement", [])
    st = [st] if isinstance(st, dict) else list(st)
    mine = sorted((s for s in st if is_mine(s, bucket)), key=lambda s: s["Sid"])
    return {"key": key, "policy": doc, "mine": mine}


def key_policy_call(state, bucket, want):
    """PutKeyPolicy keeping every statement that is not this bucket's, then this bucket's people. None when the
    key's policy already says exactly that."""
    if normal_statements(state["mine"]) == normal_statements(want):
        return None
    doc = dict(state["policy"])
    st = doc.get("Statement", [])
    st = [st] if isinstance(st, dict) else list(st)
    kept = [s for s in st if not is_mine(s, bucket)]
    if not kept:
        raise PlanRefused({"kms": "the key's policy has no statement of its own; it is left as it is"})
    doc["Statement"] = kept + want
    body = json.dumps(doc, separators=(",", ":"))
    if len(body.encode()) > KEY_POLICY_SIZE:
        raise PlanRefused({"kms": "the key's policy would be over 32 KiB; remove someone's access first"})
    # BypassPolicyLockoutSafetyCheck stays false: KMS refuses a policy that would lock the caller out.
    return Call("PutKeyPolicy", {"KeyId": state["key"], "PolicyName": "default", "Policy": body},
                "Let them use the bucket's KMS key (key policy, through S3, this bucket only)"
                if want else "Remove their use of the bucket's KMS key (key policy)", "kms")


def _kms_refused(error, enc, region, account, kms_for):
    """When KMS refused to read a bucket's key grants or policy because of the key's own state, refuse the plan with
    that state and its fix rather than AWS's code."""
    found = None
    try:
        found = KEYS.look(lambda r: kms_for(r), enc, region, account)
    except Exception:
        # No key state to name: the first error is raised as it is by the lines below.
        pass
    if found is not None and found.short is not None and not (
            found.foreign and found.short == "another AWS account's" and not found.fix):
        raise PlanRefused({"kms": f"{found.words()} No access was changed; check the key, then try again."}) from error
    raise error


OLD_KEY = "Old key permission"        # the difference in a check, and the line on the Access card


def old_key_grants(bucket, entries, items):
    """{grant id: entry} of the key grants this tool made for a role, user or account that has no access recorded on the
    bucket any more. entries are key_state's, so the name is already this bucket's and the tool's; what it allows and
    its limit to this bucket must be the tool's too, else somebody else made or changed it and it is left alone."""
    known = {g.principal for g in items if not g.is_identity}
    limit = {"EncryptionContextSubset": {"aws:s3:arn": f"arn:aws:s3:::{bucket}"}}
    out = {}
    for ident, v in entries.items():
        if v["GranteePrincipal"] in known or v["Constraints"] != limit or v["Operations"] not in KEY_OPS.values():
            continue
        try:
            named = Grant.parse(v["GranteePrincipal"], "read").principal == v["GranteePrincipal"]
        except PlanRefused:
            # KMS shows a deleted role or user by an id, which Remove cannot name. Nobody can use that grant.
            continue
        if named:
            out[ident] = v
    return out


def _old_key_plan(account, settings, bucket, region, before, wanted, name, kms_for, extra):
    """Remove for someone with no recorded access: the plan that takes away only the key grants the tool left them.
    None when there are none (Remove then says "no matching grant", as before)."""
    items = grants(before["tags"])
    key = before["encryption"]["kms_key"]
    if wanted.is_identity or not key or not kms_for or any(g.principal == wanted.principal for g in items):
        return None
    from .region_keys import able, is_region_key
    try:
        if not is_region_key(able(settings, kms_for), region, key):     # by its alias or its ARN
            return None
        state = key_state(kms_for(region), key, bucket)
    except Exception as e:
        _kms_refused(e, before["encryption"], region, account, kms_for)
    old = old_key_grants(bucket, state["entries"], items)
    mine = {i for i, v in old.items() if v["GranteePrincipal"] == wanted.principal}
    if not mine:
        return None
    before["kms"] = state
    calls = tuple(Call("RevokeGrant", {"KeyId": state["key"], "GrantId": i}, "Remove an old key grant", "kms")
                  for i in sorted(mine))
    # Only the key is touched: the record and the policy stay exactly as they are, and so does every other key grant.
    expected = {"tags": before["tags"].copy(), "policy": before["policy"],
                "kms_grants": sorted((v for i, v in state["entries"].items() if i not in mine), key=lambda v: v["Name"])}
    request = {"principal": wanted.principal, "mode": wanted.mode, "folder": wanted.folder,
               **{k: v for k, v in extra.items() if k in EXTRA_KEYS and v}}
    notes = (f"{name or wanted.who} has no access recorded on this bucket, but an earlier change left an old permission on "
             "the bucket's encryption key. This takes it away.", "No one else's access changes.")
    return Plan(bucket, region, account, request, calls, expected, notes, action="revoke", before=before)


def key_diffs(bucket, tags, key, kms, region=""):
    """What a check finds different on the bucket's own key: KMS grants, old ones left behind, and the key policy's statements for people.
    kms: gives the KMS client, asked only when the bucket has a key."""
    if not key:
        return []
    items = grants(tags)
    out = []
    want = [key_spec(bucket, g) for g in items if not g.is_identity]
    client = kms()
    entries = key_state(client, key, bucket)["entries"]
    old = old_key_grants(bucket, entries, items)
    have = [v for i, v in entries.items() if i not in old]
    if items and sorted(have, key=lambda x: x["Name"]) != want:
        out.append({"setting": "KMS grants", "expected": want, "found": have})
    if old:
        out.append({"setting": OLD_KEY, "expected": "only for those with recorded access",
                    "found": ", ".join(sorted({v["GranteePrincipal"] for v in old.values()}))})
    people = key_statements(bucket, region, items)
    if people:
        found = key_policy_state(client, key, bucket)["mine"]
        if normal_statements(found) != normal_statements(people):
            out.append({"setting": "Key policy", "expected": people, "found": found})
    return out


def kept_words(before, folder=""):
    """How long the old version of a file stays that someone replaces or deletes in this folder ("" is the whole
    bucket), from the bucket's own versioning and clean-up rules as just read (before: verify.describe)."""
    status = before.get("versioning")
    if status == "Suspended":
        return ("Versioning is paused on this bucket, so take a delete or a replace as final: S3 keeps no earlier version of a "
                "file added while it is paused.")
    if status != "Enabled":
        return "Versioning is not on for this bucket, so a delete or a replace is final: S3 keeps no earlier version."
    found = []      # (days, whether the rule removes every old version in the folder after exactly those days)
    for rule in rules_in(before.get("lifecycle")).values():
        days, prefix = rule.get("old_version_days"), rule.get("prefix")
        if not days or rule.get("status") != "Enabled":
            continue
        start = prefix if isinstance(prefix, str) else ""
        if folder.startswith(start) or start.startswith(folder):
            found.append((days, folder.startswith(start) and isinstance(prefix, str) and not rule.get("filter")
                          and not rule.get("newer_versions_kept")))
    if not found:
        return "A file they replace or delete keeps its earlier version, and no rule on this bucket removes it."
    days = min(d for d, _ in found)
    lock = before.get("object_lock") or {}
    longer = bool(lock) and not (lock.get("days") and lock["days"] <= days)     # a locked version outstays the rule
    if (days, True) in found and not longer:
        return f"A file they replace or delete keeps its earlier version for {day_words(days)}, then it is gone for good."
    return (f"A file they replace or delete keeps its earlier version for at least {day_words(days)}, then a clean-up rule may "
            "remove it for good.")


def deletes_note(g, before):
    """The plan's note for a grant that deletes: what becomes of a deleted file. "" for one that does not."""
    if "delete" not in g.allows:
        return ""
    words = kept_words(before, g.folder)
    return f"{words} {NO_VERSION}" if before.get("versioning") in ("Enabled", "Suspended") else words


def another_level(old, new):
    """Whether old is the same grantee's access to the same folder at another level, which a new level replaces unless
    the person keeps both. Replicate is no level of access: it stays beside any, and any beside it."""
    return (old.principal == new.principal and old.folder == new.folder and LEVEL_OF[old.mode] != LEVEL_OF[new.mode]
            and "replicate" not in (old.mode, new.mode))


def same_level(old, new):
    """The same grantee, folder and level in its other shape (an older grant and today's): never both on purpose."""
    return (old != new and old.principal == new.principal and old.folder == new.folder
            and LEVEL_OF[old.mode] == LEVEL_OF[new.mode])


def stays_note(o, g, name="", revoked=False):
    """The note for another grant of the same grantee that this plan leaves: its level, where, and what it still allows
    beyond g. "" when it reaches no file g does, or lies in another folder and adds nothing."""
    if o.principal != g.principal or o == g or not (o.folder.startswith(g.folder) or g.folder.startswith(o.folder)):
        return ""
    more = o.allows if revoked else o.allows - g.allows
    if not more and o.folder != g.folder:
        return ""
    where = "there" if o.folder == g.folder else f"in folder {o.folder}" if o.folder else "in the whole bucket"
    files = [w for w in ("open", "add", "delete") if w in more]
    can = ([f"{and_words(files)} files"] if files else []) + [
        words for word, words in (("list", "see the file names"), ("settings", "change the bucket's everyday settings"),
                                  ("copies", "receive replicated copies")) if word in more]
    who = f"Everyone in group {name or g.group_id}" if g.is_group else (name or o.who)
    return f"{who} keeps {o.level} access {where}" + (f" and can still {', and '.join(can)}." if can else " as well.")


def _role_note(g):
    """What a role's, single user's or account's grant covers besides its objects, in the plan's notes."""
    if g.mode == "admin":
        return ("Admin never covers the bucket policy, tags, encryption, versioning, object lock, public access "
                "block or deleting the bucket.")
    if g.mode not in ("r", "w", "rw"):
        return "Objects only: no listing and no deleting. Access given some other way is not changed."
    there = f"in folder {g.folder} only, never outside it" if g.folder else "in the whole bucket"
    lists = (f"They can see the names of the files {there}. " if g.lists else
             "They cannot see the names of the files or open them. ")
    return lists + "Access given some other way is not changed."


def principals_for(principal, account):
    """CLI and API: `user:NAME` is an Identity Center user of this account (person:ACCOUNT:NAME)."""
    items = principal if isinstance(principal, (list, tuple)) else [principal]
    return [f"person:{account}:{p[5:]}" if isinstance(p, str) and p.startswith("user:") else p for p in items]


def plan_access(client_for, account, settings, bucket, principal, mode, folder="", revoke=False, kms_for=None,
                extra=None, as_saved=False, keep=False):
    """keep: access at another level the same grantee has on the same folder stays beside the new one. Without it the
    new level replaces it, for every kind of grantee, and the plan says so.

    principal: one principal or a list (a group's people). extra: plain names kept in the request
    (who: the person or group as picked, names: each person as the pages show them).

    mode is the level as a person typed or picked it: a grant is made at today's level of that name (fresh_mode),
    and a removal takes the grant recorded with exactly that word when there is one, else today's of that name (so
    "read-write" removes an older grant, and the Remove button, which sends the saved word, removes its own).
    as_saved: mode is a grant's saved word, used as it is (taking back a removal puts back the grant that was
    there, with the rights it had)."""
    from .change import locate
    from .verify import describe

    people = principals_for(principal, account)
    if keep and not revoke:
        extra = {**(extra or {}), "keep": True}
    wanted = [Grant.parse(p, mode, folder) for p in people]    # refused here as before, whatever the word
    region, client = locate(client_for, settings, bucket, account)
    before = describe(client, bucket, account)
    if not as_saved:
        fresh = [Grant.parse(p, fresh_mode(p, mode), folder) for p in people]
        if revoke:
            try:
                recorded = grants(before["tags"])
            except PlanRefused:
                recorded = []      # access_plan refuses it with the reason
            wanted = [w if w in recorded else f for w, f in zip(wanted, fresh)]
        else:
            wanted = fresh
    return access_plan(account, settings, bucket, region, before,
                       wanted if isinstance(principal, (list, tuple)) else wanted[0], revoke, kms_for, extra)


# Plain words kept in a plan's request so apply rebuilds the same plan: who (the person or group as picked), names
# (each person as the pages show them), and for a group its people today (members: user names, member_names: as shown), so their own grants that the group now covers are taken out (the move from one grant per person). keep: true
# when the person chose to keep access at another level beside the new one.
EXTRA_KEYS = ("who", "names", "members", "member_names", "keep")


def request_grants(request):
    """(grant or grants, extra) from a plan's request, so apply can rebuild the plan."""
    mode, folder = request["mode"], request.get("folder", "")
    extra = {k: request[k] for k in EXTRA_KEYS if k in request}
    if "principals" in request:
        return [Grant.parse(p, mode, folder) for p in request["principals"]], extra
    return Grant.parse(request["principal"], mode, folder), extra


KEY_STAYS = "The bucket's key stays as it is."


def _is_the_set_key(settings, kms_for, region, key, revoke=False):
    """Whether the bucket's key is the one the settings name for the region. When removing access, a key that can't be
    looked up counts as another one, so the access still goes."""
    from .region_keys import able, is_region_key
    if not kms_for:
        return False
    try:
        return is_region_key(able(settings, kms_for), region, key)
    except PlanRefused:
        if revoke:
            return False
        raise


def access_plan(account, settings, bucket, region, before, grant, revoke, kms_for, extra=None):
    """Also rebuilt at apply, so changed permissions or a different key invalidate a saved plan."""
    many = isinstance(grant, (list, tuple))
    wanted = list(grant) if many else [grant]
    if not wanted:
        raise PlanRefused({"who": "no one to grant"})
    if revoke and len(wanted) != 1:
        raise PlanRefused({"principal": "remove one grant at a time"})
    extra = dict(extra or {})
    names = list(extra.get("names") or [])
    name_of = {g.principal: (names[i] if i < len(names) else "") for i, g in enumerate(wanted)}
    if not many and not names and extra.get("who"):
        name_of[wanted[0].principal] = str(extra["who"])
    tags = before["tags"].copy()
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "access changes require a managed bucket"})
    old = grants(tags)
    replaced = []
    covered, kept_own = [], []
    if revoke:
        if wanted[0] not in old:
            if (plan := _old_key_plan(account, settings, bucket, region, before, wanted[0], name_of[wanted[0].principal],
                                      kms_for, extra)) is not None:
                return plan
            raise PlanRefused({"principal": "no matching grant"})
        del tags[wanted[0].sid]
    else:
        for g in wanted:
            # One level per grantee and folder: a new level replaces the old one, higher or lower, unless the person
            # chose to keep both. The same level in its other shape (an older Read/write, which cannot delete) is always
            # replaced: two of those are never meant.
            for o in old:
                if o.sid in tags and (same_level(o, g) or (another_level(o, g) and extra.get("keep") is not True)):
                    del tags[o.sid]
                    replaced.append(o)
            if g.is_group:
                # A group's people today who have their own grant at the same level and folder: the group's
                # grant covers it, so theirs is taken out (a person's grant at another level stays).
                members = list(extra.get("members") or [])
                member_names = list(extra.get("member_names") or [])
                for o in old:
                    if o.is_person and o.user_name in members and o.folder == g.folder and o.sid in tags:
                        i = members.index(o.user_name)
                        shown = member_names[i] if i < len(member_names) and member_names[i] else o.user_name
                        if o.mode == g.mode:
                            del tags[o.sid]
                            covered.append(shown)
                        else:
                            kept_own.append((shown, o))
            tags[g.sid] = g.value
        TAGS.check_room(tags, "grants", "each grant")
    items = grants(tags)
    delegate = delegate_of(tags, account)
    network = network_statement(bucket, tags, account, settings)
    doc, unread = UNREAD.keep(policy(bucket, items, delegate, network, tags), before["policy"])
    was = UNREAD.also(policy(bucket, old, delegate, network, tags), unread)
    if not revoke:
        for item in items:
            item.validate(account, settings)
    elif not same(before["policy"], was):
        # Never restore a missing statement for a principal no longer allowed.
        remaining = policy_statements(before["policy"])
        for item in items:
            if any(s not in remaining for s in item.statements(bucket)):
                item.validate(account, settings)
    tag = Call("PutBucketTagging", {"Bucket": bucket, "ExpectedBucketOwner": account,
               "Tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in sorted(tags.items())]}},
               "Remove grant record" if revoke else "Record intended grant")
    calls = []
    if not revoke and tags != before["tags"]:
        calls.append(tag)
    people = any(g.is_identity for g in wanted)
    group = next((g for g in wanted if g.is_group), None)
    notes = []
    for g in wanted:
        if revoke:
            where = f"in folder {g.folder}" if g.folder else "in the whole bucket"
            who = f"Everyone in group {name_of[g.principal] or g.group_id}" if g.is_group else (name_of[g.principal] or g.who)
            notes.append(f"{who} loses {g.level} access {where}"
                         + (" (people with their own grant keep it)." if g.is_group else "."))
        else:
            notes.append(g.words(name_of[g.principal]))
    if not revoke and "object_ownership" in before and acls_on(before["object_ownership"]):
        notes.append("ACLs are on for this bucket, so a file another account uploaded may belong to that account, and no grant here "
                     "reaches it. Repair the bucket (tw-s3 check --fix-plan): with ACLs off, every file is this account's.")
    for o in replaced:
        notes.append(f"This replaces {name_of.get(o.principal) or o.who}'s {o.level} access there.")
    for shown in covered:
        notes.append(f"{shown}'s own {group.level} grant there is taken out: the group's grant covers it.")
    for shown, o in kept_own:
        notes.append(f"{shown} keeps their own {o.level} grant there as well.")
    # What else the same grantee has here and keeps, so a lower level never looks like all they have.
    notes += filter(None, (stays_note(o, g, name_of[g.principal], revoke) for g in wanted for o in items if o not in wanted))
    if group and not revoke:
        count = len(extra.get("members") or [])
        if group.sign_in_role:
            how = (f"They get it when signed in to this account with the group's sign-in role {group.sign_in_role} "
                   "(Settings > S3 > Groups)")
        else:
            sets = ", ".join(group.permission_sets)
            how = (f"They get it when signed in through IAM Identity Center to this account with the group's "
                   f"permission set{'s' if len(group.permission_sets) > 1 else ''} ({sets})")
        notes.append(how + ". People who join the group later get it too, and people who leave lose it"
                     + (f"; {count} {'person' if count == 1 else 'people'} in it today." if count else "."))
        notes.append("Anyone else who signs in with that role gets it too; a policy on the role that denies S3 "
                     "still wins." if group.sign_in_role else "A permission set that denies S3 still wins.")
    elif people and not revoke:
        notes.append("They get it when signed in through IAM Identity Center to this account, with any permission "
                     "set; a permission set that denies S3 still wins.")
    if people and not revoke:
        if many and extra.get("who"):
            notes.append(f"Group {extra['who']} has {len(wanted)} {'person' if len(wanted) == 1 else 'people'} today; "
                         "each gets their own grant. People who join the group later are not included: add them here.")
        notes.append("Block Public Access stays on; no one outside this account gets anything.")
    if not revoke and any(":user/" in g.principal for g in wanted):
        notes.append(USER_NOTE)
    if not people:
        # A removal says nothing of what the level allowed: "They can see ..." there read as access they keep.
        notes.append("Access given some other way is not changed." if revoke else _role_note(wanted[0]))
    elif not revoke and any(g.mode == "w" for g in wanted):
        notes.append("Write lets them see the names of the files there, as it always has for people and groups; "
                     "they cannot open them.")
    if not revoke and (said := deletes_note(wanted[0], before)):
        notes.append(said)
    key = before["encryption"]["kms_key"]
    expected = {"tags": tags, "policy": doc}
    ours = bool(key) and _is_the_set_key(settings, kms_for, region, key, revoke)
    if revoke and key and not (ours and before.get("bucket_key")):
        # Changed by hand. Taking access away never waits for a repair; another key's own rules are not ours to change.
        notes.append(KEY_STAYS)
    if key and (ours or not revoke):
        if many and not people:
            raise PlanRefused({"principal": "one grant at a time on a bucket with a KMS key"})
        if not revoke and not settings.kms_keys.get(region) and tags.get(TAG_SENSITIVITY) in settings.kms_required:
            # The repair plan is refused for the same reason, so it is not offered as the step.
            raise PlanRefused({"kms": f"this bucket needs its own encryption key in {region}, and there is none yet"})
        if not ours or not (before.get("bucket_key") or revoke):
            raise PlanRefused({"kms": "requires the configured KMS key and S3 Bucket Keys"})
        kms = kms_for(region)
        if people:
            # People: one statement each in the key's policy (see key_statement), never a KMS grant.
            try:
                state = key_policy_state(kms, key, bucket)
            except PlanRefused:
                raise
            except Exception as e:
                _kms_refused(e, before["encryption"], region, account, kms_for)
            before["key_policy"] = state["policy"]
            want = key_statements(bucket, region, items)
            call = key_policy_call(state, bucket, want)
            if call:
                calls.append(call)
            expected["key_policy"] = normal_statements(want)   # read-back compares the normal form
            if group:
                gname = name_of[group.principal] or group.group_id
                notes.append((f"Group {gname} can no longer use the bucket's KMS key: its statement leaves the key's "
                              "policy." if revoke else
                              f"The bucket has a KMS key of its own: the key's policy gets one statement for group "
                              f"{gname} (the same sign-in roles), usable only through S3 in {region} and only for "
                              "this bucket's data. The key's other statements are kept as they are."))
            else:
                names = ", ".join(name_of[g.principal] or g.user_name for g in wanted)
                notes.append((f"{names} can no longer use the bucket's KMS key: their statement leaves the key's policy."
                              if revoke else
                              f"The bucket has a KMS key of its own: the key's policy gets one statement "
                              f"{f'per person ({names})' if len(wanted) > 1 else f'for {names}'}, usable only through S3 in {region} and only for this bucket's data. "
                              "The key's other statements are kept as they are."))
        else:
            grant = wanted[0]
            try:
                state = key_state(kms, key, bucket)
            except Exception as e:
                _kms_refused(e, before["encryption"], region, account, kms_for)
            before["kms"] = state
            spec = key_spec(bucket, grant)
            matches = [i for i, v in state["entries"].items() if v["Name"] == spec["Name"]]
            if revoke:
                for ident in sorted(matches):
                    calls.append(Call("RevokeGrant", {"KeyId": state["key"], "GrantId": ident},
                                      "Remove this bucket's matching key grant", "kms"))
            elif not matches:
                calls.append(Call("CreateGrant", {"KeyId": state["key"], **spec}, "Allow use of the bucket key", "kms"))
            elif any(state["entries"][i] != spec for i in matches):
                raise PlanRefused({"kms": "key grant differs, revoke it first"})
            # The replaced grant's own key grant goes too, after the new one is made (no moment without the key). So does
            # any other this bucket's name is on for the same grantee that no recorded grant explains: a replacement that
            # stopped part-way leaves one, and its record is gone by then.
            gone = {key_spec(bucket, o)["Name"] for o in replaced}
            recorded = {key_spec(bucket, g)["Name"] for g in items if not g.is_identity}
            left = {i for i, v in state["entries"].items() if i not in matches and v["Name"] not in recorded | gone
                    and v["GranteePrincipal"] == grant.principal}
            for ident in sorted(i for i, v in state["entries"].items() if v["Name"] in gone):
                calls.append(Call("RevokeGrant", {"KeyId": state["key"], "GrantId": ident},
                                  "Remove the replaced grant's key grant", "kms"))
            for ident in sorted(left):
                calls.append(Call("RevokeGrant", {"KeyId": state["key"], "GrantId": ident},
                                  "Remove a key grant that an earlier change left", "kms"))
            if left:
                notes.append(f"An earlier change to {name_of[grant.principal] or grant.who}'s access stopped part-way and left an "
                             "old permission on the bucket's encryption key. This takes it away.")
            # Somebody else's old key grant is not this plan's to take: it is expected to be there still.
            others = [v for v in old_key_grants(bucket, state["entries"], items).values()
                      if v["GranteePrincipal"] != grant.principal]
            expected["kms_grants"] = sorted([key_spec(bucket, g) for g in items if not g.is_identity] + others,
                                            key=lambda v: v["Name"])
            notes.append("Use of the encryption key covers the whole bucket; a folder limit is held by the bucket's "
                         "access rules. Objects written before S3 Bucket Keys were on may need the key given separately.")
    elif before["encryption"]["algorithm"] != "AES256" and not revoke:
        raise PlanRefused({"kms": "unknown default encryption"})
    if not same(before["policy"], doc):
        if not same(before["policy"], was):
            notes.append("The bucket's access rules (its policy) differ from the record. This rewrites them: encrypted "
                         "connections only, plus the access recorded in the bucket's tags.")
            notes += UNREAD.lost_note(before["policy"], was, doc)
        notes += UNREAD.kept_note(before["policy"], unread)
        update = policy_call(bucket, account, doc, items)
        if revoke:
            calls.insert(0, update)
        else:
            calls.append(update)
            if filling := SIZE.near(doc, items):
                notes.append(filling)
    if revoke:
        calls.append(tag)
    first = wanted[0]
    if many:
        request = {"principals": [g.principal for g in wanted], "mode": first.mode, "folder": first.folder}
    else:
        request = {"principal": first.principal, "mode": first.mode, "folder": first.folder}
    request.update({k: v for k, v in extra.items() if k in EXTRA_KEYS and v})
    if not calls:
        notes.insert(0, "Nothing to do: this access is already in place.")
    return Plan(bucket, region, account, request, tuple(calls), expected,
                tuple(notes), action="revoke" if revoke else "grant", before=before)
