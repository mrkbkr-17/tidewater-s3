"""Directory buckets use regional control calls. No CreateSession or object access."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re

from . import mark as MARK
from . import prices as PRICES
from .express_name import is_express
from .plan import ACCOUNT_PLACEHOLDER, Call, Plan
from .encryption import uses_kms
from .settings import NEVER, named_regions
from .recipe import PlanRefused, TAG_MANAGED_BY, day_words, lifecycle_summary, request_from_tags
from .systemtags import own, read_set
from .verify import default_encryption, differences, error_code

# S3's four switches that keep the public out: always on for these buckets.
SWITCHES = ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
ZONE_RE = re.compile(r"([a-z]{2,5}[0-9]+)-az[1-9][0-9]*")
# Zone IDs start with the region's short form: us-east-1 is use1, ap-northeast-1 is apne1, us-gov-west-1 is usgw1.
_WORDS = {"east": "e", "west": "w", "north": "n", "south": "s", "central": "c", "northeast": "ne",
          "northwest": "nw", "southeast": "se", "southwest": "sw", "gov": "g"}
# The zones AWS's page lists for high-speed buckets ("S3 Express One Zone Availability Zones and Regions",
# docs.aws.amazon.com/AmazonS3/latest/userguide/s3-express-Endpoints.html, read 2026-12-25). For examples and help only: AWS adds
# zones, so a zone that is not here is not refused, and a region that is not here gets words without an example.
ZONES = {
    "us-east-1": ("use1-az4", "use1-az5", "use1-az6"), "us-east-2": ("use2-az1", "use2-az2"), "us-west-1": ("usw1-az1",),
    "us-west-2": ("usw2-az1", "usw2-az3", "usw2-az4"), "ap-east-1": ("ape1-az1",), "ap-south-2": ("aps2-az2",),
    "ap-southeast-3": ("apse3-az1",), "ap-southeast-4": ("apse4-az2",), "ap-south-1": ("aps1-az1", "aps1-az3"),
    "ap-northeast-3": ("apne3-az3",), "ap-northeast-2": ("apne2-az3",), "ap-southeast-1": ("apse1-az1",),
    "ap-southeast-2": ("apse2-az1",), "ap-southeast-7": ("apse7-az1",), "ap-northeast-1": ("apne1-az1", "apne1-az4"),
    "eu-central-1": ("euc1-az1", "euc1-az2"), "eu-west-1": ("euw1-az1", "euw1-az3"), "eu-west-2": ("euw2-az1",),
    "eu-south-1": ("eus1-az3",), "eu-west-3": ("euw3-az1",), "eu-north-1": ("eun1-az1", "eun1-az2", "eun1-az3"),
    "il-central-1": ("ilc1-az1",), "ca-central-1": ("cac1-az1",), "sa-east-1": ("sae1-az1",), "af-south-1": ("afs1-az1",),
}
ZONE_NAME_RE = re.compile(r"[a-z]{2,5}(-[a-z]+)+-[0-9]+[a-z]")       # us-east-1a: a name, which differs per account
KEY_ARN_RE = re.compile(r"arn:aws[a-z-]*:kms:([a-z0-9-]+):[0-9]{12}:key/[A-Za-z0-9-]+")
# On the bucket's page, before Delete is pressed.
NO_EMPTY = ("S3 deletes only an empty bucket, and this version cannot empty a high-speed bucket: remove its files first.")


def storage_price(settings, region):
    """What 100 GB costs a month in this region, or the setting's number once it is changed: whole dollars from $10 up
    (half a dollar goes up), else with cents."""
    cents = round(PRICES.price(region, PRICES.EXPRESS, settings.storage_prices) * 10_000)
    return f"${(cents + 50) // 100:,}" if cents >= 1000 else f"${cents / 100:.2f}"


def own_key_offered(settings):
    """Whether a new high-speed bucket can have the person's own key: only when every key is set by its ARN, by hand."""
    return all(KEY_ARN_RE.fullmatch(key) for key in settings.kms_keys.values())


def zone_prefix(region):
    """The short form zone IDs in this region start with, or None for a region whose words are not known."""
    parts = region.split("-")
    if len(parts) < 3 or not parts[-1].isdigit() or any(p not in _WORDS for p in parts[1:-1]):
        return None
    return parts[0] + "".join(_WORDS[p] for p in parts[1:-1]) + parts[-1]


def zone_example(region):
    """A zone ID of this region that takes high-speed buckets, or "" for a region AWS's page does not list."""
    return ZONES.get(region, ("",))[0]


def zone_problem(zone, region):
    """Why this zone ID cannot hold a directory bucket in this region, or "" when it can."""
    such_as = f", such as {zone_example(region)}." if zone_example(region) else "."
    if zone is None or zone == "":
        return f"Enter the data center's zone ID{such_as}"
    if isinstance(zone, str) and ZONE_NAME_RE.fullmatch(zone):
        return f"Enter a zone ID{such_as} A name like {zone} is not the ID."
    if not isinstance(zone, str) or not ZONE_RE.fullmatch(zone):
        return f"Enter a zone ID{such_as}"
    prefix = zone_prefix(region)
    if prefix and ZONE_RE.fullmatch(zone).group(1) != prefix:
        return f"{zone} is not a zone of {region}. Enter one of its zone IDs{such_as}"
    return ""


def arn(bucket, region, account):
    """A directory bucket's ARN, which needs its region and account."""
    return f"arn:aws:s3express:{region}:{account}:bucket/{bucket}"


def tls_only(bucket_arn):
    """The rule every high-speed bucket Tidewater makes gets: nothing over plain HTTP."""
    return {"Sid": "DenyWithoutTLS", "Effect": "Deny", "Principal": "*", "Action": "s3express:*",
            "Resource": bucket_arn, "Condition": {"Bool": {"aws:SecureTransport": "false"}}}


def create(req, settings, account, base, zone, tags, encryption, rules):
    """The plan to make a high-speed bucket: made with its tags, then the TLS rule, encryption and clean-up rules. What this kind of
    bucket cannot do is refused before anything is planned."""
    if problem := zone_problem(zone, req.region):
        raise PlanRefused({"zone": problem})
    if req.transitions or req.old_version_days or req.object_lock or req.lock_days:
        raise PlanRefused({"storage": "Express has no transitions, earlier versions or Object Lock. Choose standard (no moves)."})
    key = encryption["ApplyServerSideEncryptionByDefault"].get("KMSMasterKeyID", "")
    if key:
        found = KEY_ARN_RE.fullmatch(key)
        if not found:
            # The settings hold the alias on every install the setup file or tw-s3 setup made. The ARN could be looked up, but
            # S3 then asks for kms:GenerateDataKey and kms:Decrypt on the key, which the role does not have.
            raise PlanRefused({"sensitivity": "This version cannot make a high-speed bucket with your own encryption key. "
                                              "Pick Standard encryption, or a standard bucket."})
        if found.group(1) != req.region:
            raise PlanRefused({"sensitivity": f"Express needs the KMS key ARN of a key in {req.region}, the bucket's region."})
    if req.region not in settings.regions:
        raise PlanRefused({"region": "List the region explicitly in settings so the regional check can find this bucket."})
    name = f"{base}--{zone}--x-s3"
    if len(name.replace(ACCOUNT_PLACEHOLDER, "0" * 12)) > 63:
        raise PlanRefused({"name": f"Choose a shorter base name. The zone suffix --{zone}--x-s3 counts toward 63 characters."})
    if name in settings.reserved_names:
        raise PlanRefused({"name": "that name is kept back in the settings; pick another"})
    config = {"Location": {"Type": "AvailabilityZone", "Name": zone},
              "Bucket": {"Type": "Directory", "DataRedundancy": "SingleAvailabilityZone"},
              "Tags": [{"Key": k, "Value": v} for k, v in sorted(tags.items())]}
    policy = {"Version": "2012-10-17", "Statement": [tls_only(arn(name, req.region, account))]}
    lifecycle = [r for r in rules if "NoncurrentVersionExpiration" not in r]
    calls = (
        Call("CreateBucket", {"Bucket": name, "CreateBucketConfiguration": config},
             f"Create a private S3 Express One Zone directory bucket in {zone} with tags"),
        Call("PutBucketPolicy", {"Bucket": name, "Policy": json.dumps(policy)}, "Require secure transport"),
        Call("PutBucketEncryption", {"Bucket": name, "ServerSideEncryptionConfiguration": {"Rules": [encryption]}},
             "Set " + encryption["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] + " encryption"),
        Call("PutBucketLifecycleConfiguration", {"Bucket": name, "LifecycleConfiguration": {"Rules": lifecycle}},
             ("Keep objects until deleted" if req.retention_days == NEVER else
              f"Expire objects after {day_words(req.retention_days)}") + " and abort unfinished uploads after "
            
             f"{day_words(req.upload_days or settings.unfinished_upload_days)}" +
             "".join(f", {r['Filter']['Prefix']} expires after {day_words(r['Expiration']['Days'])}"
                     for r in lifecycle if r["Filter"]["Prefix"])))
    expected = {"tags": tags, "encryption": encryption, "lifecycle": lifecycle, "policy": policy}
    return Plan(name, req.region, account, {**req.to_dict(), "kind": "express", "zone": zone}, calls, expected,
                ("One zone only. Public access blocked and ACLs disabled by S3. No versioning, Object Lock or server access logs.",
                 f"Storing 100 GB costs about {storage_price(settings, req.region)} a month, plus requests and transfer."))


def names(client):
    """The names of the directory buckets in the client's region."""
    return (b["Name"] for b in listed(client))


def listed(client):
    """Every directory bucket of the client's region, as S3 lists it."""
    params = {}
    seen = set()
    while True:
        page = client.list_directory_buckets(**params)
        # Only directory bucket names (BASE--ZONE--x-s3): an S3 stand-in such as Moto answers this call with
        # general purpose buckets too, which check then read as directory buckets and named NoSuchBucket.
        yield from (b for b in page.get("Buckets", []) if is_express(str(b.get("Name", ""))))
        if not page.get("ContinuationToken"):
            return
        if page["ContinuationToken"] in seen:
            raise ValueError("Repeated directory listing page")
        seen.add(page["ContinuationToken"])
        params = {"ContinuationToken": page["ContinuationToken"]}


def read_tags(control, name, region, account):
    """The bucket's own tags, without those AWS adds. They come from S3 Control, not from the bucket."""
    response = control.list_tags_for_resource(AccountId=account, ResourceArn=arn(name, region, account))
    return own(read_set(response.get("Tags")))   # AWS's own aws: tags left out


def inspect(client, name, tags):
    """The settings of a high-speed bucket as S3 has them; policy and lifecycle are left out when there is none."""
    rule = client.get_bucket_encryption(Bucket=name)["ServerSideEncryptionConfiguration"]["Rules"][0]
    if rule.get("ApplyServerSideEncryptionByDefault", {}).get("SSEAlgorithm") == "AES256":
        rule.pop("BucketKeyEnabled", None)
    found = {"tags": tags, "encryption": rule}
    try:
        found["policy"] = json.loads(client.get_bucket_policy(Bucket=name)["Policy"])
    except Exception as exc:
        if error_code(exc) != "NoSuchBucketPolicy":
            raise
    try:
        found["lifecycle"] = client.get_bucket_lifecycle_configuration(Bucket=name)["Rules"]
    except Exception as exc:
        if error_code(exc) != "NoSuchLifecycleConfiguration":
            raise
    return found


def as_described(found, name, region, account):
    """What inspect read, in the shape of verify.describe, so the pages and checks of the other buckets take it too. What S3
    fixes for this kind is not asked: public access blocked, ACLs off, no versions, no access logs."""
    encryption = default_encryption({"Rules": [found["encryption"]]})
    return {"arn": arn(name, region, account), "public_access_block": dict.fromkeys(SWITCHES, True),
            "object_ownership": "BucketOwnerEnforced", "encryption": encryption,
            **({"bucket_key": True} if uses_kms(encryption) else {}), "versioning": None,
            "lifecycle": lifecycle_summary(found.get("lifecycle", [])), "policy": found.get("policy"), "tags": found["tags"],
            "logging": None}


def describe(client, control, name, region, account):
    """The bucket's settings as S3 has them now (as_described)."""
    return as_described(inspect(client, name, read_tags(control, name, region, account)), name, region, account)


def regions_of(settings, regions=None):
    """The regions to look in, each once and in order, without the "*" that stands for any region."""
    return named_regions(regions or settings.regions)


def _half_made(client, settings, name, account, region, tags):
    """Made by this tool's own create, which stopped before the bucket was tagged (undo.made_this)."""
    from . import undo as UNDO
    created = next((b.get("CreationDate") for b in listed(client) if b["Name"] == name), None)
    return UNDO.made_this(UNDO.folder_for(settings.state_dir), name, account, region, tags, created)


COUNT_UNREAD = ("Could not ask CloudWatch how many files S3 last counted in it, so this plan cannot say whether it is "
                "empty. S3 says so at the delete.")


def held_note(aws, name, region, now=None):
    """What to say in a delete plan about files in the bucket, or "" when S3's daily count has nothing to say.

    The tool opens no data session (CreateSession), so it cannot list a directory bucket. S3's own daily file count in
    CloudWatch is read instead: a day or two old, so it warns and never refuses; S3 decides at the delete."""
    from . import stats as STATS
    try:
        found = STATS.newest_count(aws.cloudwatch(region), name, now or datetime.now(timezone.utc))
    except Exception:
        # The docstring's "warns and never refuses": a count that cannot be read is said in the plan, and the plan stands.
        return COUNT_UNREAD
    if not found or not found[0]:
        return ""
    files, day = found
    return (f"It is not empty, by S3's last daily count: {files:,} file{'' if files == 1 else 's'} on {day}. S3 refuses "
            "to delete a bucket that holds files, and this version cannot empty a high-speed bucket: remove the files first, "
            "then plan the delete again. The count can be a day or two old; this tool does not look inside a directory bucket.")


def delete_plan(aws, account, settings, name, now=None):
    """The plan to delete a high-speed bucket this tool made. S3 itself refuses one that is not empty."""
    for region in regions_of(settings):
        if name in names(aws.s3(region)):
            tags = read_tags(aws.client("s3control", region), name, region, account)
            if tags.get(TAG_MANAGED_BY) not in settings.marks and not _half_made(aws.s3(region), settings, name, account, region, tags):
                raise PlanRefused({"bucket": f"{name} is not managed by this tool. Delete it in the AWS console instead."})
            return Plan(name, region, account, {"kind": "express"}, (Call("DeleteBucket", {"Bucket": name},
                        "Delete only if empty. S3 refuses objects or unfinished uploads."),), {"exists": False},
                        (*filter(None, (held_note(aws, name, region, now),)),
                         "Deletion cannot be undone. Type the full name to confirm."), action="delete", before={"tags": tags})
    raise PlanRefused({"bucket": "No managed directory bucket by that name in the configured regions."})


def check_one(client, control, name, region, account, settings, keys=None, every=False):
    """keys: the check's key_health.Keys, when KMS may be asked; the bucket's own KMS key is then looked at too.
    every: one Tidewater did not make is read too, and nothing is compared with a recipe, as for the other buckets (check.py)."""
    from . import key_health as KEYS
    from .check import search_fields
    from .exposure import facts
    from .recipe import build_plan

    tags = read_tags(control, name, region, account)
    theirs = tags.get(TAG_MANAGED_BY) not in settings.marks
    if theirs and not every:
        return None
    settings = MARK.as_it_is(settings, tags)
    parts = name.rsplit("--", 2)
    base, zone = (parts[0], parts[1]) if len(parts) == 3 else (name, "")
    entry = {"bucket": name, "region": region, "kind": "express", "zone": zone, **search_fields(tags)}
    if theirs:
        found = as_described(inspect(client, name, tags), name, region, account)
        entry.pop("grants", None)
        entry.update(theirs=True, status="ok", differences=[], exposure=facts(found, account), message="As you found it.")
        if keys is not None:
            KEYS.add_to_entry(entry, KEYS.of_kind(keys.look(found["encryption"], region), "directory"), None)
        return entry
    req = request_from_tags(tags, region)
    try:
        if len(parts) != 3 or not base:
            raise PlanRefused({"name": "Not a directory bucket name of the form BASE--ZONE--x-s3. Check its ManagedBy tag in the AWS console."})
        if not req:
            raise PlanRefused({"tags": "Incomplete directory bucket tags"})
        plan = build_plan(req, settings, account, name=base, kind="express", zone=zone)
    except PlanRefused as exc:
        return {**entry, "status": "unreadable", "message": str(exc), "differences": []}
    found = inspect(client, name, tags)
    diff = differences(plan.expected, found)
    algorithm = "ApplyServerSideEncryptionByDefault"
    exposure = facts({"policy": found.get("policy"),
                      "encryption": {"algorithm": (found["encryption"].get(algorithm) or {}).get("SSEAlgorithm")}},
                     account, tags, plan.expected["encryption"][algorithm]["SSEAlgorithm"])
    # S3 permanently blocks public access. Any policy change needs investigation.
    exposure.update(public_off=[], tls_only=found.get("policy") == plan.expected["policy"])
    entry = {**entry, "status": "differs" if diff else "ok", "differences": diff, "exposure": exposure,
             "message": "Express settings differ" if diff else "As the recipe says."}
    if keys is not None:    # a key that is off or gone: the settings read as the recipe says, and S3 refuses every file
        default = found["encryption"].get(algorithm) or {}
        key = keys.look({"algorithm": default.get("SSEAlgorithm"), "kms_key": default.get("KMSMasterKeyID")}, region)
        KEYS.add_to_entry(entry, KEYS.of_kind(key, "directory"), settings.kms_keys.get(region))
    return entry
