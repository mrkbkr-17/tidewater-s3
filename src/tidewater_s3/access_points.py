"""S3 Access Points: one point per team or folder, each with its own policy, on a managed bucket.

A point the tool makes:

- is attached to one managed bucket and limited to one folder (or the whole bucket), read or read-write;
- has every Block Public Access switch on (S3 cannot turn them off later), and with --vpc takes requests only
  from that VPC (S3 fixes a point's network origin when it is made);
- carries its own record as tags on the point (ManagedBy, TwBucket, TwFolder, TwMode, TwVpc, and one TwGrant...
  tag per grant: "principal mode"), so its policy can always be rebuilt and a change by hand is seen;
- has a policy made only from that record: TLS only, nothing outside its folder, no writes on a read point, and
  one statement per grant (the same statements as a bucket grant, aimed at the point).

The bucket's own policy delegates to access points of this account (AWS's recommended pattern): one statement
(DELEGATE_SID, in grants.py) allowing object reads, writes and listing only when the request comes through an
access point owned by this account (s3:DataAccessPointAccount). Each point's policy then decides who gets what.
The bucket keeps the tag TwAccessPoints=on while it has points of the tool's, so every plan that rewrites its policy
keeps the statement. Never: a public point, a point on an unmanaged bucket, a point the tool did not make changed
or removed. Multi-Region Access Points are listed read-only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from . import mark as MARK
from . import shown as NAMES
from . import trouble as TR
from . import point_words as PW
from . import tags as TAGS
from . import policy_size as SIZE
from . import unread as UNREAD
from .grants import (DELEGATE_SID, PREFIX as GRANT_PREFIX, TAG_ACCESS_POINTS, Grant, another_level, delegate_of, deletes_note, fresh_mode,
                     level_name, policy, same_level, stays_note,
                     policy_call, policy_statements, grants as bucket_grants)
from .network import rule_of, statement_for as network_statement
from .who_list import USER_NOTE
from .plan import Call, Plan, same
from .recipe import PlanRefused, TAG_MANAGED_BY, TAG_ENVIRONMENT, TAG_OWNER, TAG_PROJECT, TAG_SCOPE
from .settings import Settings
from .systemtags import own, read_set
from .verify import error_code

TAG_BUCKET = "TwBucket"
TAG_FOLDER = "TwFolder"
TAG_MODE = "TwMode"
TAG_VPC = "TwVpc"
# What a point lets through at most; each grant on it is at most its point's mode.
# By a grant's saved word (grants.MODES): the older words and today's (r, w, rw) of the same levels.
POINT_MODES = {"read": ("read", "r"), "read-write": ("read", "r", "write", "w", "read-write", "rw")}
# The levels a person types or picks for a grant on a point of each kind.
POINT_LEVELS = {"read": ("read",), "read-write": ("read", "write", "read-write")}
DOS = ("add", "remove", "grant", "revoke")
CONTROL_READS = ("ListAccessPoints", "GetAccessPoint", "GetAccessPointPolicy", "ListTagsForResource",
                 "ListMultiRegionAccessPoints")
CONTROL_CHANGES = ("CreateAccessPoint", "DeleteAccessPoint", "PutAccessPointPolicy", "TagResource", "UntagResource")
OPS = frozenset(CONTROL_CHANGES)
# Calls an access-point plan may make: the point's own, and the bucket's policy and tags (delegation on or off).
PLAN_OPS = OPS | {"PutBucketPolicy", "PutBucketTagging"}
ALL_ON = {"BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True}
# S3's rule for access point names: 3 to 50 characters, lower case letters, digits and hyphens, starting and
# ending with a letter or digit; never ending in -s3alias or --ol-s3, never starting with xn--.
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,48}[a-z0-9]")
MAX_NAME = 50
SHORT_PATTERN = "^(?!.*--)[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?$"      # the form checks it too (point_form.py)
POINT_RE = re.compile(SHORT_PATTERN[1:-1])
SHORT_MISSING = "Enter a short name, like loader."
SHORT_WRONG = "Use up to 30 lowercase letters, digits and single dashes, like loader."
FOLDER_WRONG = "Enter one folder without * or ?, like exports/daily."
# The names of new points: project and environment. Points made by an earlier version have the owner's name in front and keep
# their names, and a bucket without a project or environment still gets such a name.
NEW_PATTERN = Settings.access_point_pattern
OLD_PATTERN = "{owner}-{point}"
_WORD = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# S3 keeps an access point's network as it was made (no call changes VpcConfiguration): said in view on its plan,
# since the form's help is one short sentence.
FIXED_NETWORK = "That can't be changed later: to change it, make a new access point."
VPC_RE = re.compile(r"vpc-([0-9a-f]{8}|[0-9a-f]{17})")
FOLDER_PART = re.compile(r"[A-Za-z0-9_.=-]+")
MAX_TAGS = 50
# Multi-Region Access Points are run from one region, whatever regions their buckets are in.
MRAP_REGION = "us-west-2"
MULTI_REGION_NOTE = ("Multi-Region Access Points are listed only; this tool does not make, change or remove them "
                     "yet.")
OTHER_ACCOUNTS_NOTE = "Points that other AWS accounts made on this bucket are not listed: S3 shows them only to their owner."
NOBODY = "No one can be given access through it."
# On the point's page, in place of its Give access button.
OWN_KEY_POINT = "This bucket has its own encryption key. Add access on the bucket's page also lets them use the key."
NOT_READ = "not read"
REFUSED = ("AccessDenied", "AccessDeniedException")


def control_ops(service: str, op: str) -> bool:
    """Whether this is one of the S3 Control calls a plan for access points may hold."""
    return service == "s3control" and op in OPS


# ------------------------------------------------------------ names, folders, arns

def check_short(point: Any) -> None:
    """Refuse a short name (what a person types for a new point) that is missing or not allowed."""
    if point in (None, ""):
        raise PlanRefused({"point": SHORT_MISSING})
    if not isinstance(point, str) or not POINT_RE.fullmatch(point):
        raise PlanRefused({"point": SHORT_WRONG})


def _values(bucket: str, tags: dict[str, str]) -> dict[str, str]:
    """What the bucket gives a point's name. A personal bucket's project is its owner."""
    owner = tags.get(TAG_OWNER, "")
    return {"owner": owner, "environment": tags.get(TAG_ENVIRONMENT, ""), "bucket": bucket,
            "project": owner if tags.get(TAG_SCOPE) == "personal" else tags.get(TAG_PROJECT, "")}


def _filled(pattern: str, values: dict[str, str], point: str) -> str:
    return pattern.format(**{**values, "point": point}).lower()


def _usable(pattern: str, values: dict[str, str]) -> bool:
    """The bucket has a value for each part, each can stand in a name, and they leave room for a short name."""
    return all(_WORD.fullmatch(values[k].lower()) for k in re.findall(r"{([a-z_]+)}", pattern) if k != "point") and \
        len(_filled(pattern, values, "")) < MAX_NAME


def pattern_for(settings: Any, bucket: str, tags: dict[str, str]) -> str:
    """The pattern a new point of this bucket is named by: the person's own, or the default. A bucket the default does not
    fit (no project or environment) goes by the earlier one, and one without an owner too by the short name alone. The
    person's own pattern is never replaced: PlanRefused when the bucket lacks a value for it."""
    pattern, values = settings.access_point_pattern, _values(bucket, tags)
    if pattern == NEW_PATTERN:
        return next((p for p in (NEW_PATTERN, OLD_PATTERN) if _usable(p, values)), "{point}")
    for key in re.findall(r"{([a-z_]+)}", pattern):
        if key != "point" and not values.get(key):
            raise PlanRefused({"point": f"the setting access_point_pattern uses {{{key}}}, which this bucket has no "
                                        "value for"})
    return pattern


def point_name(settings: Any, bucket: str, tags: dict[str, str], point: str) -> str:
    """The full name of a new point from its short name (pattern_for), or PlanRefused."""
    check_short(point)
    name = _filled(pattern_for(settings, bucket, tags), _values(bucket, tags), point)
    if len(name) > MAX_NAME:
        raise PlanRefused({"point": f"The full name has {len(name)} characters. AWS allows {MAX_NAME}. Use a shorter one."})
    if name.endswith("-s3alias"):
        raise PlanRefused({"point": "AWS keeps names that end with -s3alias for itself. Use another one."})
    if problem := name_problem(name):
        raise PlanRefused({"point": f"{name}: {problem}"})
    return name


def name_template(settings: Any, bucket: str, tags: dict[str, str]) -> tuple[str, bool]:
    """(the full name of a new point with {answer} where its short name goes, whether it is by project and environment)."""
    pattern = pattern_for(settings, bucket, tags)
    return _filled(pattern, _values(bucket, tags), "{answer}"), pattern == NEW_PATTERN


def short_of(settings: Any, bucket: str, tags: dict[str, str], name: str) -> str | None:
    """The short name this full name was made from: by today's pattern, else by the default or the earlier one, as a point
    keeps the name it was made with. None when none of them gives it."""
    values = _values(bucket, tags)
    try:
        now = [pattern_for(settings, bucket, tags)]
    except PlanRefused:
        now = []
    for pattern in dict.fromkeys((*now, NEW_PATTERN, OLD_PATTERN)):
        if pattern.count("{point}") != 1 or not all(values[k] for k in re.findall(r"{([a-z_]+)}", pattern) if k != "point"):
            continue
        head, tail = (_filled(part, values, "") for part in pattern.split("{point}"))
        short = name[len(head):len(name) - len(tail)]
        if POINT_RE.fullmatch(short) and head + short + tail == name and not name_problem(name):
            return short
    return None


def name_problem(name: str) -> str | None:
    """Why S3 would not take this full name for an access point; None when it would."""
    if not NAME_RE.fullmatch(name) or "--" in name:
        return "an access point name is 3 to 50 lower case letters, digits and single hyphens"
    if name.startswith("xn--") or name.endswith(("-s3alias", "--ol-s3")):
        return "S3 keeps names starting xn-- or ending -s3alias for itself"
    return None


def check_full(name: str) -> None:
    """Refuse what cannot be the full name of a point that is there already."""
    if name_problem(name):
        raise PlanRefused({"point": "the access point's full name, as tw-s3 access-point NAME list shows it"})


def check_folder(folder: Any) -> str:
    """"" (the whole bucket) or "a/b/", or PlanRefused."""
    if not isinstance(folder, str):
        raise PlanRefused({"folder": FOLDER_WRONG})
    folder = folder.strip().strip("/")
    if not folder:
        return ""
    parts = folder.split("/")
    if any(p in (".", "..") or not FOLDER_PART.fullmatch(p) for p in parts):
        if other := NAMES.folder_not_taken(folder):      # a letter or space this tool does not take: said by its name
            raise PlanRefused({"folder": "use a literal folder path without wildcards" + other})
        raise PlanRefused({"folder": FOLDER_WRONG})
    if len(folder) > 255:                        # with its slash it is kept in the point's TwFolder tag
        raise PlanRefused({"folder": "use a folder path up to 255 characters without a leading slash"})
    return "/".join(parts) + "/"


def check_vpc(vpc: Any) -> str:
    """The VPC's id, "" for none; refused when it is not one."""
    if vpc in (None, ""):
        return ""
    if not isinstance(vpc, str) or not VPC_RE.fullmatch(vpc.strip()):
        raise PlanRefused({"vpc": "a VPC id, like vpc-0a1b2c3d4e5f60718"})
    return vpc.strip()


def point_arn(region: str, account: str, name: str) -> str:
    """The access point's ARN, which its policy names in place of the bucket's."""
    return f"arn:aws:s3:{region}:{account}:accesspoint/{name}"


# ------------------------------------------------------------ one point's record and policy

@dataclass(frozen=True)
class Point:
    """An access point as this tool makes it. Its tags and policy both come from these fields, so a change by hand shows."""
    name: str
    bucket: str
    folder: str
    mode: str
    vpc: str = ""
    grants: tuple[Grant, ...] = ()

    def record(self, settings: Any) -> dict[str, str]:
        """The point's tags: what it is for, and its grants."""
        tags = {TAG_MANAGED_BY: settings.managed_by, TAG_BUCKET: self.bucket, TAG_FOLDER: self.folder or "/",
                TAG_MODE: self.mode, **({TAG_VPC: self.vpc} if self.vpc else {})}
        tags.update({g.sid: f"{g.principal} {g.mode}" for g in self.grants})
        return tags

    def policy(self, region: str, account: str) -> dict[str, Any]:
        """The point's whole policy: HTTPS only, nothing outside its folder, no file changes on a read point, then its grants."""
        arn = point_arn(region, account, self.name)
        objects = f"{arn}/object/{self.folder}*"
        statements: list[dict[str, Any]] = [
            {"Sid": "TwApTlsOnly", "Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "s3:*",
             "Resource": [arn, f"{arn}/object/*"], "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]
        if self.folder:
            statements += [
                {"Sid": "TwApFolderOnly", "Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "s3:*",
                 "NotResource": [arn, objects]},
                {"Sid": "TwApListFolderOnly", "Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "s3:ListBucket",
                 "Resource": arn, "Condition": {"StringNotLike": {"s3:prefix": [self.folder, self.folder + "*"]}}}]
        if self.mode == "read":
            statements.append({"Sid": "TwApReadOnly", "Effect": "Deny", "Principal": {"AWS": "*"},
                               "Action": ["s3:PutObject", "s3:PutObjectTagging", "s3:DeleteObject",
                                          "s3:DeleteObjectVersion", "s3:AbortMultipartUpload", "s3:RestoreObject"],
                               "Resource": f"{arn}/object/*"})
        # In the order point_from() reads grants back (by tag key), so a point read back is judged as made.
        for g in sorted(self.grants, key=lambda g: g.sid):
            statements += [_aimed(s, self.bucket, arn) for s in g.statements(self.bucket)]
        return {"Version": "2012-10-17", "Statement": statements}

    def expected(self, region: str, account: str, settings: Any) -> dict[str, Any]:
        """The point as read_point() should find it."""
        return {"exists": True, "bucket": self.bucket, "network": "VPC" if self.vpc else "Internet",
                "vpc": self.vpc, "public_access_block": dict(ALL_ON), "policy": self.policy(region, account),
                "tags": self.record(settings)}

    def words(self) -> str:
        """The point in one line: its name, what it allows, where, and from which VPC."""
        where = f"folder {self.folder}" if self.folder else "the whole bucket"
        how = "read only" if self.mode == "read" else "read and write"
        net = f", only from {self.vpc}" if self.vpc else ""
        return f"{self.name}: {how}, {where}{net}"


def _aimed(statement: dict[str, Any], bucket: str, arn: str) -> dict[str, Any]:
    """A bucket grant's statement aimed at the access point: its objects and its listing."""
    out = dict(statement)

    def at(resource: str) -> str:
        if resource == f"arn:aws:s3:::{bucket}":
            return arn
        return arn + "/object/" + resource.removeprefix(f"arn:aws:s3:::{bucket}/")
    out["Resource"] = at(out["Resource"]) if isinstance(out["Resource"], str) else [at(r) for r in out["Resource"]]
    actions = out["Action"] if isinstance(out["Action"], list) else [out["Action"]]
    actions = [a for a in actions if a != "s3:GetBucketLocation"]   # not asked through an access point
    out["Action"] = actions[0] if len(actions) == 1 else actions
    return out


def point_from(found: dict[str, Any], settings: Any) -> Point | None:
    """The point its tags describe, or None when it is not the tool's; PlanRefused when its record was changed
    by hand so far that it cannot be read."""
    tags = found.get("tags") or {}
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        return None
    mode, folder = tags.get(TAG_MODE, ""), tags.get(TAG_FOLDER, "")
    changed = PlanRefused({"point": f"{found.get('name')}: its record (tags) was changed by hand"})
    if mode not in POINT_MODES or not folder:
        raise changed
    folder = "" if folder == "/" else folder
    try:
        literal = check_folder(folder) == folder   # never a wildcard or .. from a hand-edited tag into a policy
    except PlanRefused:
        literal = False
    if not literal:
        raise changed
    items = []
    for key in sorted(tags):
        if not key.startswith(GRANT_PREFIX):
            continue
        principal, _, gmode = tags[key].partition(" ")
        try:
            g = Grant.parse(principal, gmode, folder)
        except PlanRefused:
            g = None
        # A grant is at most its point's mode (a read point never records a write grant).
        if g is None or g.sid != key or g.mode not in POINT_MODES[mode]:
            raise PlanRefused({"point": f"{found.get('name')}: a grant tag was changed by hand"})
        items.append(g)
    return Point(found.get("name", ""), tags.get(TAG_BUCKET, ""), folder, mode, tags.get(TAG_VPC, ""),
                 tuple(items))


# ------------------------------------------------------------ reading points

def _policy(text: Any) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return {"unreadable": str(text)[:200]}


def list_points(control: Any, account: str, bucket: str = "") -> list[dict[str, Any]]:
    """The account's access points in the client's region (of one bucket when named): name, bucket, arn, network."""
    out: list[dict[str, Any]] = []
    token = None
    for _ in range(1000):   # 1,000 points a page: far more than any account has
        args: dict[str, Any] = {"AccountId": account, "MaxResults": 1000}
        if bucket:
            args["Bucket"] = bucket
        if token:
            args["NextToken"] = token
        got = control.list_access_points(**args)
        for p in got.get("AccessPointList") or []:
            out.append({"name": p.get("Name", ""), "bucket": p.get("Bucket", ""), "arn": p.get("AccessPointArn", ""),
                        "network": p.get("NetworkOrigin", ""),
                        "vpc": (p.get("VpcConfiguration") or {}).get("VpcId", "")})
        token = got.get("NextToken")
        if not token:
            break
    return sorted(out, key=lambda p: p["name"])


def read_point(control: Any, account: str, region: str, name: str) -> dict[str, Any]:
    """One point as it is now (exists False when there is none)."""
    try:
        got = control.get_access_point(AccountId=account, Name=name)
    except Exception as e:
        if error_code(e) in ("NoSuchAccessPoint", "NotFound"):
            return {"exists": False}
        raise
    try:
        doc = _policy(control.get_access_point_policy(AccountId=account, Name=name).get("Policy"))
    except Exception as e:
        if error_code(e) not in ("NoSuchAccessPointPolicy",):
            raise
        doc = None
    arn = got.get("AccessPointArn") or point_arn(region, account, name)
    tags = own(read_set(   # AWS's own aws: tags left out (systemtags.py)
        control.list_tags_for_resource(AccountId=account, ResourceArn=arn).get("Tags")))
    return {"exists": True, "bucket": got.get("Bucket", ""), "network": got.get("NetworkOrigin", ""),
            "vpc": (got.get("VpcConfiguration") or {}).get("VpcId", ""),
            "public_access_block": dict(got.get("PublicAccessBlockConfiguration") or {}), "policy": doc, "tags": tags}


def describe_points(control: Any, account: str, region: str, bucket: str, settings: Any,
                    block_of: Callable[[], dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Every point on the bucket, read whole, with what is wrong with each: made by hand (not the tool's),
    or the tool's but changed by hand (its policy, network, public access switches or record). One that this role may
    not read is listed as that, with the network S3's list gives; when none can be read, the refusal is raised.
    block_of: reads the bucket's Block Public Access, asked only when a point's own switches let anyone in."""
    out: list[dict[str, Any]] = []
    refused = None
    for listed in list_points(control, account, bucket):
        try:
            found = {**read_point(control, account, region, listed["name"]), "name": listed["name"]}
        except Exception as e:
            if error_code(e) not in REFUSED:
                raise
            refused = e
            out.append({**_entry(listed), "status": NOT_READ, "problems": [f"could not be read: {TR.why(e).rstrip('.')}"]})
            continue
        if found["exists"]:     # else removed since the list was read
            out.append(judge(found, region, account, settings))
    if refused is not None and all(p["status"] == NOT_READ for p in out):
        raise refused
    return settle_open(out, block_of)


def settle_open(points: list[dict[str, Any]], block_of: Callable[[], dict[str, Any]] | None) -> list[dict[str, Any]]:
    """A point whose own switches let anyone in is still stopped by the bucket's, or by the account's own (bucket_block)."""
    if block_of is not None and any(p["anyone"] == PW.YES for p in points):
        try:
            stopped = block_of().get(PW.STOPS) is True
        except Exception:
            stopped = False     # cannot tell: say it is open, so somebody looks
        for p in points:
            if stopped and p["anyone"] == PW.YES:
                p["anyone"] = PW.BLOCKED
    return points


def bucket_block(client: Any, bucket: str, account: str, control: Any = None) -> Callable[[], dict[str, Any]]:
    """Reads the Block Public Access that counts for the bucket's points. control (S3 Control): the account's own block
    is read too when the bucket's does not stop a policy for anyone, and S3 takes the stricter, switch by switch. An
    account block that cannot be read is never taken as blocking."""
    def read() -> dict[str, Any]:
        try:
            own = client.get_public_access_block(Bucket=bucket, ExpectedBucketOwner=account).get(
                "PublicAccessBlockConfiguration") or {}
        except Exception:
            if control is None:
                raise
            own = {}
        if control is None or own.get(PW.STOPS) is True:
            return own
        from .public_why import account_block
        off = account_block(control, account).off
        return own if off is None else {**own, **{k: True for k in ALL_ON if k not in off}}
    return read


def _entry(found: dict[str, Any]) -> dict[str, Any]:
    return {"name": found["name"], "network": found.get("network", ""), "vpc": found.get("vpc", ""),
            "managed": False, "status": "by hand", "problems": [], "folder": "", "mode": "", "grants": [],
            "allows": [], "anyone": PW.NO}


def judge(found: dict[str, Any], region: str, account: str, settings: Any) -> dict[str, Any]:
    """What a point is, next to what its own tags say it should be: ok, changed by hand, or not made by this tool."""
    entry = {**_entry(found), "allows": PW.allows(found, point_arn(region, account, found["name"])),
             "anyone": PW.anyone(found)}
    try:
        point = point_from(found, settings)
    except PlanRefused as e:
        return {**entry, "managed": True, "status": "changed", "problems": [next(iter(e.problems.values()))]}
    if point is None:
        entry["problems"] = ["not made by this tool"]
        return entry
    want = point.expected(region, account, MARK.as_it_is(settings, found.get("tags") or {}))
    problems = fixed_problems(found, point)
    if not same(found.get("policy"), want["policy"]):
        problems.append("its policy was changed by hand")
    return {**entry, "managed": True, "status": "changed" if problems else "ok", "problems": problems,
            "folder": point.folder, "mode": point.mode,
            "grants": [{"principal": g.principal, "mode": g.mode, "who": g.who} for g in point.grants]}


def fixed_problems(found: dict[str, Any], point: Point) -> list[str]:
    """What differs from the point's record that no plan can put back: S3 fixes a point's bucket, network and
    Block Public Access switches when it is made (only removing it and adding it again changes them)."""
    problems = []
    if found.get("public_access_block") != ALL_ON:
        problems.append("a Block Public Access switch is off")
    if found.get("network") != ("VPC" if point.vpc else "Internet") or found.get("vpc", "") != point.vpc:
        problems.append("its network is not as recorded")
    if found.get("bucket") != point.bucket:
        problems.append("its record names another bucket")
    return problems


def multi_region(control_for: Callable[[str], Any], account: str, bucket: str = "") -> list[dict[str, Any]]:
    """Multi-Region Access Points (read only): name, status, and the buckets and regions behind each."""
    control = control_for(MRAP_REGION)
    out, token = [], None
    for _ in range(100):
        args: dict[str, Any] = {"AccountId": account, "MaxResults": 100}
        if token:
            args["NextToken"] = token
        got = control.list_multi_region_access_points(**args)
        for p in got.get("AccessPoints") or []:
            regions = [{"bucket": r.get("Bucket", ""), "region": r.get("Region", "")} for r in p.get("Regions") or []]
            if bucket and not any(r["bucket"] == bucket for r in regions):
                continue
            pab = p.get("PublicAccessBlock") or {}
            out.append({"name": p.get("Name", ""), "status": p.get("Status", ""), "regions": regions,
                        "public_blocked": bool(pab) and all(pab.get(k) for k in ALL_ON)})
        token = got.get("NextToken")
        if not token:
            break
    return sorted(out, key=lambda p: p["name"])


# ------------------------------------------------------------ plans

def plan_access_point(aws: Any, account: str, settings: Any, bucket: str, do: str, point: str = "",
                      folder: str = "", mode: str = "read", vpc: str = "", principal: str = "",
                      grant_mode: str = "", as_saved: bool = False, keep: bool = False, full: str = "", who: str = "") -> Plan:
    """add, remove, grant or revoke (a grant on a point). point: the short name for add (named by the setting
    access_point_pattern), the full name otherwise. full: for add, the name a removed point had, to give it again. grant_mode: the level as typed or picked, or with as_saved a
    grant's saved word, used as it is. keep: access at another level they have on the point stays beside the new one
    (without it the new level replaces it, as on the bucket). who: the person or group as the pages show them."""
    from .change import locate
    if do not in DOS:
        raise PlanRefused({"do": f"one of {', '.join(DOS)}"})
    region, client = locate(aws.s3, settings, bucket, account)
    control = aws.client("s3control", region)
    return access_point_plan(control, client, account, settings, bucket, region, {
        "do": do, "point": full or point, **({"short": point} if full else {}), "folder": folder, "mode": mode, "vpc": vpc, "principal": principal,
        "grant_mode": grant_mode, **({"as_saved": True} if as_saved else {}), **({"keep": True} if keep else {}), **({"who": who} if who else {})})


def access_point_plan(control: Any, client: Any, account: str, settings: Any, bucket: str, region: str,
                      request: dict[str, Any]) -> Plan:
    """Also rebuilt at apply: what changed since the plan was made refuses it."""
    from .change import bucket_tags
    from .verify import describe
    do = request.get("do")
    if do not in DOS:
        raise PlanRefused({"do": f"one of {', '.join(DOS)}"})
    tags = bucket_tags(client, bucket, account)
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "access points are made only on a managed bucket (adopt it first)"})
    if do == "add":
        short = str(request.get("short") or request.get("point") or "")
        check_short(short)
        given = str(request.get("point") or "")
        # A plan made before today's pattern, or one that puts a removed point back, keeps the name it says.
        name = given if request.get("short") and short_of(settings, bucket, tags, given) == short else \
            point_name(settings, bucket, tags, short)
        req = {"do": do, "point": name, "short": short, "folder": check_folder(request.get("folder", "")),
               "mode": request.get("mode") or "read", "vpc": check_vpc(request.get("vpc"))}
        if not isinstance(req["mode"], str) or req["mode"] not in POINT_MODES:
            raise PlanRefused({"mode": "read or read-write"})
    else:
        name = str(request.get("point") or "")
        check_full(name)
        req = {"do": do, "point": name}
        if do == "remove" and (short := short_of(settings, bucket, tags, name)):
            req["short"] = short      # so the undo note can say how to add it again
    listed = list_points(control, account, bucket)
    others = [p["name"] for p in listed if p["name"] != name]
    found = {**read_point(control, account, region, name), "name": name}
    before: dict[str, Any] = {"tags": tags, "point": found}
    owner = {"Bucket": bucket, "ExpectedBucketOwner": account}
    calls: list[Call] = []
    notes: list[str] = []
    expected: dict[str, Any] = {}
    others_ours = [n for n in others if _ours(control, account, region, n, settings)]

    def bucket_side(on: bool) -> None:
        """Delegation on (first point) or off (last point gone): the bucket's policy and tags."""
        if (tags.get(TAG_ACCESS_POINTS) == "on") == on:
            if not on:
                # Nothing on the bucket's side changes and no point needs it: its policy is left as it is, so the
                # read-back does not hold it to the recipe (a point half made by a stopped add, removed again).
                return
            doc = policy(bucket, bucket_grants(tags), delegate_of(tags, account), network_statement(bucket, tags, account, settings), tags)
            found_policy = describe(client, bucket, account)["policy"]
            if _delegates(found_policy):
                expected["bucket_policy"] = UNREAD.or_as_is(doc, found_policy)
            else:
                # Recorded, but the statement is not in the policy: an apply stopped between the bucket's tag and
                # policy calls. Put it in.
                doc, unread = UNREAD.keep(doc, found_policy)
                expected["bucket_policy"] = doc
                notes.extend(UNREAD.kept_note(found_policy, unread))
                before["policy"] = found_policy
                put = policy_call(bucket, account, doc, bucket_grants(tags))
                calls.append(Call(put.operation, put.parameters, "Let access points of this account reach the bucket"))
                notes.append("The bucket's record says it has access points, but its policy lacks their statement "
                             "(an earlier apply stopped part-way); this puts it back.")
            return
        new_tags = {**tags, TAG_ACCESS_POINTS: "on"} if on else {k: v for k, v in tags.items() if k != TAG_ACCESS_POINTS}
        TAGS.check_room(new_tags, "bucket", "the access point record")
        found_bucket = describe(client, bucket, account)
        before["policy"] = found_bucket["policy"]
        doc = policy(bucket, bucket_grants(tags), account if on else "", network_statement(bucket, tags, account, settings), tags)
        doc, unread = UNREAD.keep(doc, found_bucket["policy"])
        previous = UNREAD.also(policy(bucket, bucket_grants(tags), delegate_of(tags, account),
                                      network_statement(bucket, tags, account, settings), tags), unread)
        if not same(found_bucket["policy"], previous):
            notes.append("The bucket's policy was changed by hand; this puts back TLS only, the recorded grants"
                         + (" and the access point statement." if on else "."))
            notes.extend(UNREAD.lost_note(found_bucket["policy"], previous, doc))
        notes.extend(UNREAD.kept_note(found_bucket["policy"], unread))
        tag_call = Call("PutBucketTagging", {**owner, "Tagging": {"TagSet": [{"Key": k, "Value": v} for k, v in
                                                                            sorted(new_tags.items())]}},
                        "Record that the bucket has access points" if on else "Remove the access point record")
        put = policy_call(bucket, account, doc, bucket_grants(tags))
        put = Call(put.operation, put.parameters,
                   "Let access points of this account reach the bucket" if on else
                   "Take the access point statement out of the bucket's policy")
        calls.extend([tag_call, put] if on else [put, tag_call])
        if on and (filling := SIZE.near(doc, bucket_grants(tags))):
            notes.append(filling)
        expected["bucket_policy"] = doc
        expected["bucket_tags"] = new_tags

    def who_gets_in() -> str:
        """How access through the new point is given; on a bucket with its own key it never is (see "grant" below)."""
        if (describe(client, bucket, account).get("encryption") or {}).get("kms_key"):
            return f"{NOBODY} {OWN_KEY_POINT}"
        return ("No one gets anything through it until they are granted it "
                f"(tw-s3 grant {bucket} WHO MODE --access-point {name}).")

    if do == "add":
        half = _half_made(found, settings, bucket, req) if found["exists"] else None
        delegating = tags.get(TAG_ACCESS_POINTS) == "on" and half is not None and _delegates(
            describe(client, bucket, account).get("policy"))
        if half is not None and (not delegating or not same(found.get("policy"), half.policy(region, account))):
            # An earlier add stopped after CreateAccessPoint: the same
            # point asked for again is finished, not refused: its policy, then the bucket's side, as a new add does.
            if not same(found.get("policy"), half.policy(region, account)):
                calls.append(Call("PutAccessPointPolicy", {"AccountId": account, "Name": name,
                                                           "Policy": json.dumps(half.policy(region, account),
                                                                                separators=(",", ":"))},
                                  "Limit it to its folder and mode, TLS only", "s3control"))
            bucket_side(True)
            expected["point"] = half.expected(region, account, MARK.as_it_is(settings, found.get("tags") or {}))
            notes.append(f"Access point {half.words()} is already there, made by an earlier apply that stopped "
                         f"part-way; this finishes it. {who_gets_in()}")
            return Plan(bucket, region, account, req, tuple(calls), expected, tuple(notes), action="access-point",
                        before=before)
        if found["exists"]:
            raise PlanRefused({"point": f"You already have an access point named {name}. Use another short name."})
        p = Point(name, bucket, req["folder"], req["mode"], req["vpc"])
        create = {"AccountId": account, "Name": name, "Bucket": bucket, "BucketAccountId": account,
                  "PublicAccessBlockConfiguration": dict(ALL_ON),
                  "Tags": [{"Key": k, "Value": v} for k, v in sorted(p.record(settings).items())]}
        if p.vpc:
            create["VpcConfiguration"] = {"VpcId": p.vpc}
        calls.append(Call("CreateAccessPoint", create, f"Make access point {name}", "s3control"))
        calls.append(Call("PutAccessPointPolicy", {"AccountId": account, "Name": name,
                                                   "Policy": json.dumps(p.policy(region, account), separators=(",", ":"))},
                          "Limit it to its folder and mode, TLS only", "s3control"))
        bucket_side(True)
        expected["point"] = p.expected(region, account, settings)
        notes.append(f"Access point {p.words()}. {who_gets_in()}")
        notes.append("Block Public Access is on for the point and can never be turned off; the bucket stays private.")
        if p.vpc:
            notes.append(f"Only requests from {p.vpc} reach it (through a gateway or interface endpoint for S3); "
                         "the AWS console and people at home cannot use it. " + FIXED_NETWORK)
        if not tags.get(TAG_ACCESS_POINTS):
            notes.append("The bucket's policy gains one statement: object reads, writes and listing through access "
                         "points of this account only. Each point's own policy then says who gets what.")
    else:
        if not found["exists"]:
            if do == "remove" and tags.get(TAG_ACCESS_POINTS) == "on" and not others_ours:
                # The point went, then the bucket's side failed:
                # removing it again finishes, taking the statement no point needs out of the bucket's policy.
                expected["point"] = {"exists": False}
                bucket_side(False)
                notes.append(f"{name} is gone already: an earlier remove stopped part-way. This finishes it: the "
                             "bucket's policy loses the access point statement and the bucket its record. The bucket "
                             "name must be typed back to apply.")
                return Plan(bucket, region, account, req, tuple(calls), expected, tuple(notes),
                            action="access-point", before=before)
            raise PlanRefused({"point": f"there is no access point {name} in {region}"})
        if found.get("bucket") != bucket:
            raise PlanRefused({"point": f"{name} is on another bucket"})
        try:
            point = point_from(found, settings)
        except PlanRefused:
            if do != "remove":
                raise
            # The tool's own point whose record was changed by hand: removing it is the way back (then add it again).
            point = Point(name, bucket, "", "read")
            notes.append(f"{name}'s record (tags) was changed by hand; it is removed as it is.")
        if point is None:
            raise PlanRefused({"point": f"{name} was not made by this tool; it is listed, never changed"})
        if do == "remove":
            calls.append(Call("DeleteAccessPoint", {"AccountId": account, "Name": name},
                              f"Remove access point {name}", "s3control"))
            expected["point"] = {"exists": False}
            if not others_ours:
                bucket_side(False)
            else:
                expected["bucket_policy"] = UNREAD.or_as_is(
                    policy(bucket, bucket_grants(tags), delegate_of(tags, account), network_statement(bucket, tags, account, settings), tags),
                    describe(client, bucket, account)["policy"])
            people = len(point.grants)
            notes.append(f"Programs and people using {name} lose that way in"
                         + (f" ({people} grant{'s' if people != 1 else ''} go with it)." if people else ".")
                         + " Objects and the bucket are not touched. The bucket name must be typed back to apply.")
        else:
            if fixed := fixed_problems(found, point):
                # The plan would rewrite the policy and then read back a point still not as recorded.
                raise PlanRefused({"point": f"{name}: {'; '.join(fixed)}. S3 fixes these when a point is made: "
                                            "remove it and add it again"})
            gmode = str(request.get("grant_mode") or "")
            principal = request.get("principal")
            from .grants import principals_for
            principal = principals_for(principal, account)[0] if isinstance(principal, str) else principal
            if gmode not in POINT_MODES[point.mode]:
                raise PlanRefused({"level": "This access point is read only. Choose Read, or give the access on the bucket itself."
                                   if point.mode == "read" else
                                   f"on a {point.mode} point: {', '.join(POINT_LEVELS[point.mode])}"})
            g = Grant.parse(principal, gmode, point.folder)
            # The level as typed or picked: a grant is made at today's level of that name; a removal takes the grant
            # recorded with exactly that word when there is one, else today's (grants.plan_access does the same). A
            # plan's own request holds the saved word and says so (as_saved), so apply and a taking back rebuild
            # the very same grant: an older grant put back never gains a right.
            if not request.get("as_saved") and not (do == "revoke" and g in point.grants):
                g = Grant.parse(principal, fresh_mode(g.principal, gmode), point.folder)
            # The grants that go with this plan. The same level in its other shape always does, on a removal too: a grant
            # that stopped part-way leaves the older record beside today's, and removing one would leave the other in force.
            keep = do == "grant" and request.get("keep") is True
            twins = [x for x in point.grants if same_level(x, g) or (do == "grant" and not keep and another_level(x, g))]
            req.update({"principal": g.principal, "grant_mode": g.mode, "as_saved": True, **({"keep": True} if keep else {})})
            if shown := str(request.get("who") or ""):
                req["who"] = shown
            found_bucket = describe(client, bucket, account)
            key_of = (found_bucket.get("encryption") or {}).get("kms_key")
            if key_of and do == "grant":
                raise PlanRefused({"kms": "This bucket has its own encryption key, so give access with Add access on the "
                                          "bucket's page, not on an access point. That also lets them use the key."})
            if do == "grant":
                g.validate(account, settings)
                recorded = g in point.grants
                as_recorded = same(found.get("policy"), point.policy(region, account))
                if recorded and as_recorded and not twins:
                    raise PlanRefused({"principal": "that grant is already on the point"})
                # Every tag on the point counts, its own record and any added by hand.
                if not recorded and len({**(found.get("tags") or {}), **point.record(settings)}) + 1 > MAX_TAGS:
                    raise PlanRefused({"principal": "the point has no tag space left for another grant"})
                if recorded:
                    # A grant that stopped between its record and the policy: the record says they get in, the policy does
                    # not let them. The policy call finishes it, and what the grant
                    # was replacing goes too.
                    if not as_recorded:
                        notes.append("This grant is recorded on the point already, but the point's policy is not as its record "
                                     "says, as after a grant that stopped part-way; this puts the policy right.")
                else:
                    calls.append(Call("TagResource", {"AccountId": account, "ResourceArn": point_arn(region, account, name),
                                                      "Tags": [{"Key": g.sid, "Value": f"{g.principal} {g.mode}"}]},
                                      "Record the grant on the point", "s3control"))
                new = Point(point.name, point.bucket, point.folder, point.mode, point.vpc,
                            (*(x for x in point.grants if x not in twins and x != g), g))
                notes.append(g.words(shown).removesuffix(".") + f", through access point {name}.")
                if ":user/" in g.principal:
                    notes.append(USER_NOTE)
                if g.mode in ("r", "w", "rw") and not g.is_identity:
                    from .grants import _role_note
                    notes.append(_role_note(g).replace("in the whole bucket", "the point covers"))
                elif g.mode == "w":
                    notes.append("Write lets them see the names of the files there, as it always has for people and "
                                 "groups; they cannot open them.")
                if said := deletes_note(g, found_bucket):
                    # Compared again at apply: the note must still be true then.
                    before.update({k: found_bucket.get(k) for k in ("versioning", "lifecycle")})
                    notes.append(said)
                for x in twins:
                    notes.append(f"This replaces {shown or x.who}'s {x.level} access through the point.")
            else:
                if g not in point.grants:
                    raise PlanRefused({"principal": "no matching grant on the point"})
                new = Point(point.name, point.bucket, point.folder, point.mode, point.vpc,
                            tuple(x for x in point.grants if x != g and x not in twins))
                calls.append(Call("UntagResource", {"AccountId": account,
                                                    "ResourceArn": point_arn(region, account, name),
                                                    "TagKeys": [x.sid for x in (g, *twins)]},
                                  "Remove the grant's record", "s3control"))
                for x in (g, *twins):
                    notes.append(f"{shown or x.who} loses {x.level} access through access point {name}.")
            notes += filter(None, (stays_note(x, g, shown, revoked=do == "revoke") for x in new.grants))
            rules = new.policy(region, account)
            if do == "grant":
                # A point's policy has the same limit as a bucket's.
                sent = SIZE.checked(rules, new.grants, "principal")
                if filling := SIZE.near(rules, new.grants):
                    notes.append(filling.replace("bucket policy", f"policy of {name}", 1))
            else:
                sent = SIZE.body(rules)
            put = Call("PutAccessPointPolicy", {"AccountId": account, "Name": name, "Policy": sent},
                       "Rewrite the point's policy from its record", "s3control")
            # A grant is recorded first, then allowed; a revoke is taken out of the policy first, then forgotten.
            if do == "grant":
                calls.append(put)
                if twins:
                    calls.append(Call("UntagResource", {"AccountId": account, "ResourceArn": point_arn(region, account, name),
                                                        "TagKeys": [x.sid for x in twins]},
                                      "Remove the replaced grant's record", "s3control"))
            else:
                calls.insert(0, put)
            expected["point"] = new.expected(region, account, MARK.as_it_is(settings, found.get("tags") or {}))
            expected["bucket_policy"] = UNREAD.or_as_is(
                policy(bucket, bucket_grants(tags), delegate_of(tags, account), network_statement(bucket, tags, account, settings), tags),
                found_bucket["policy"])
            if not same(found.get("policy"), point.policy(region, account)) and not (do == "grant" and recorded):
                notes.append("The point's policy was changed by hand; this puts back the policy its record says.")
            notes.append("Block Public Access stays on for the point; the bucket stays private.")
    return Plan(bucket, region, account, req, tuple(calls), expected, tuple(notes), action="access-point",
                before=before)


def _half_made(found: dict[str, Any], settings: Any, bucket: str, req: dict[str, Any]) -> Point | None:
    """The point asked for, when it is there as this tool's add makes it (same bucket, folder, mode and network,
    no grants yet, Block Public Access on): what an add that stopped after CreateAccessPoint leaves."""
    try:
        point = point_from(found, settings)
    except PlanRefused:
        return None
    want = Point(found["name"], bucket, req["folder"], req["mode"], req["vpc"])
    if point is None or point != want or fixed_problems(found, want):
        return None
    return want


def _delegates(doc: Any) -> bool:
    """The bucket policy holds the access point statement."""
    return any(s.get("Sid") == DELEGATE_SID for s in policy_statements(doc))


def _ours(control: Any, account: str, region: str, name: str, settings: Any) -> bool:
    try:
        arn = point_arn(region, account, name)
        tags = read_set(control.list_tags_for_resource(AccountId=account, ResourceArn=arn).get("Tags"))
    except Exception:
        return True   # cannot tell: keep the bucket's statement (never cut a point off by mistake)
    return tags.get(TAG_MANAGED_BY) in settings.marks


def needs_name(plan: Plan) -> bool:
    """Only taking a point away needs the bucket's name typed back."""
    return plan.request.get("do") == "remove"


def read_back(control: Any, client: Any, plan: Plan) -> dict[str, Any]:
    """The point, and the bucket's policy and tags where the plan changes them, read again after an apply."""
    from .change import bucket_tags
    from .verify import describe
    found: dict[str, Any] = {}
    point = read_point(control, plan.account_id, plan.region, plan.request["point"])
    found["point"] = point if point["exists"] else {"exists": False}
    if "bucket_policy" in plan.expected:
        found["bucket_policy"] = describe(client, plan.bucket, plan.account_id)["policy"]
    if "bucket_tags" in plan.expected:
        found["bucket_tags"] = bucket_tags(client, plan.bucket, plan.account_id)
    return found


# ------------------------------------------------------------ the list (command line and console)

def listing(aws: Any, account: str, settings: Any, bucket: str) -> dict[str, Any]:
    """The bucket's access points and Multi-Region Access Points, for tw-s3 access-point NAME list. Reads only."""
    from .change import bucket_tags, locate
    region, client = locate(aws.s3, settings, bucket, account)
    control = aws.client("s3control", region)
    points = describe_points(control, account, region, bucket, settings, bucket_block(client, bucket, account, control))
    rule = bucket_rule(bucket_tags(client, bucket, account)) if points else None
    for p in points:
        p["bucket_network"] = PW.with_bucket_rule(p, rule)
    try:
        multi = multi_region(lambda r: aws.client("s3control", r), account, bucket)
        multi_error = ""
    except Exception as e:
        multi, multi_error = [], error_code(e)
    return {"bucket": bucket, "region": region, "access_points": points, "multi_region": multi,
            **({"multi_region_error": multi_error, "multi_region_why": TR.code_words(multi_error)} if multi_error else {}),
            "multi_region_note": MULTI_REGION_NOTE}


def bucket_rule(tags: dict[str, str]) -> Any:
    """The bucket's recorded network rule, or None (also when its tag was changed by hand: the check says so)."""
    try:
        return rule_of(tags)
    except PlanRefused:
        return None


def point_line(p: dict[str, Any]) -> str:
    """One point in a line of the listing."""
    if p["status"] == NOT_READ:
        return f"{p['name']}: {PW.network(p)}; {'; '.join(p['problems'])}"
    if not p["managed"]:
        return f"{p['name']}: made by hand, {PW.network(p)} (listed only)"
    if p["status"] == "changed" and not p["mode"]:
        return f"{p['name']}: {'; '.join(p['problems'])}; {PW.network(p)}"
    where = f"folder {p['folder']}" if p["folder"] else "whole bucket"
    how = "read only" if p["mode"] == "read" else "read and write"
    line = (f"{p['name']}: {how}, {where}, {PW.network(p)}, "
            f"{len(p['grants'])} grant{'' if len(p['grants']) == 1 else 's'}")
    return line + (f" (changed by hand: {'; '.join(p['problems'])})" if p["problems"] else "")


def text(doc: dict[str, Any]) -> str:
    """listing() as the command prints it."""
    lines = [f"Access points of {doc['bucket']} ({doc['region']}):"]
    points = doc["access_points"]
    if not points:
        lines.append("  none")
    for p in points:
        lines.append("  " + point_line(p))
        if p["anyone"] != PW.NO:
            lines.append(f"    Look at this first: {PW.ANYONE_WORDS[p['anyone']]}.")
        for g in p.get("grants") or []:
            lines.append(f"    {g['who']}: {level_name(g['mode'], g.get('principal', ''))}")
        if p["status"] != "ok":     # one as recorded is said by its folder, mode and grants
            lines += [f"    Policy: {a}" for a in PW.shown(p["allows"])]
        if p.get("bucket_network"):
            lines.append(f"    {p['bucket_network']}")
    for means, there in ((PW.VPC_MEANS, any(p["network"] == "VPC" for p in points)),
                         (PW.ANY_MEANS, any(p["network"] == "Internet" for p in points))):
        if there:
            lines.append(means)
    if doc["multi_region"]:
        lines.append("Multi-Region Access Points with this bucket (listed only):")
        for m in doc["multi_region"]:
            lines.append("  " + m["name"] + ": " + multi_line(m))
    if doc.get("multi_region_error"):
        lines.append(f"Multi-Region Access Points could not be read. {doc.get('multi_region_why') or TR.code_words(doc['multi_region_error'])}")
    lines += [OTHER_ACCOUNTS_NOTE, doc["multi_region_note"]]
    return "\n".join(lines)


def multi_line(m: dict[str, Any]) -> str:
    """One Multi-Region Access Point in a line: its status and the buckets behind it."""
    return (f"{m['status']}, " + ", ".join(f"{r['bucket']} ({r['region']})" for r in m["regions"])
            + ("" if m["public_blocked"] else "; its Block Public Access is not fully on"))


def check_points(control: Any, account: str, region: str, bucket: str, settings: Any,
                 tags: dict[str, str], listed: list[dict[str, Any]] | None = None,
                 seen: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """For the nightly check: a difference per point made or changed by hand, and the bucket's record when it no
    longer matches the points there. listed: the region's points (list_points with no bucket), read once a region.
    seen: when given, the points as read are added to it (the Exposure score counts those open to anyone)."""
    diffs = []
    if listed is not None:
        names = [p["name"] for p in listed if p["bucket"] == bucket]
        read = [{**read_point(control, account, region, n), "name": n} for n in names]
        points = [judge(found, region, account, settings) for found in read if found["exists"]]
    else:
        points = describe_points(control, account, region, bucket, settings)
    if seen is not None:
        seen.extend(points)
    for p in points:
        # The bucket's own switches are not looked at here, so the words speak of the point's only.
        open_words = [PW.ANYONE_WORDS[p["anyone"]]] if p["anyone"] != PW.NO else []
        if p["status"] == NOT_READ:
            diffs.append({"setting": f"Access point {p['name']}", "expected": "readable by this tool",
                          "found": "; ".join(p["problems"])})
        elif not p["managed"]:
            diffs.append({"setting": f"Access point {p['name']}", "expected": "made by this tool",
                          "found": "; ".join(["made by hand", *open_words])})
        elif p["problems"]:
            diffs.append({"setting": f"Access point {p['name']}", "expected": "as its record says",
                          "found": "; ".join([*p["problems"], *open_words])})
    ours = [p for p in points if p["managed"]]
    if ours and tags.get(TAG_ACCESS_POINTS) != "on":
        diffs.append({"setting": "Access points", "expected": "the bucket's access point record",
                      "found": "no record (TwAccessPoints tag missing)"})
    return diffs
