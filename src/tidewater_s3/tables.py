"""Table buckets: S3 Tables, Apache Iceberg tables kept by S3.

tw-s3 tables makes and manages table buckets; it never reads or writes table data (no table, no metadata
location, no rows: those calls are not in the allowed list, and the role is never given them).

- new: a table bucket with encryption (SSE-S3, or the region's KMS key for the sensitivities that need one; the key's
  policy gains one statement letting S3 Tables maintenance use it for this account's table buckets), its storage
  class for new tables, unreferenced-file removal (the bucket-level maintenance: files no table refers to are marked
  noncurrent after N days and deleted N days later), namespaces, and the tool's tags (ManagedBy, Owner,
  Environment, DataSensitivity, and the file-removal record TwFileRemoval).
- namespace NAME add NS: namespaces (Iceberg databases) in a managed table bucket.
- maintenance NAME on|off: unreferenced-file removal. Compaction and snapshot expiry are table-level settings that
  S3 turns on for every new table; they are shown, never changed (a table belongs to the engine that made it).
- analytics on|off: the AWS analytics services integration in a region, the Glue Data Catalog's federated
  catalog s3tablescatalog over every table bucket of the account in that region, in IAM access mode (Lake
  Formation grants not used). It reaches beyond one bucket, so the plan says so; no typed name, as it can be turned
  back at any time.
- delete: an empty table bucket only (no tables in any namespace; its empty namespaces go first), name typed back.

A plan is the usual Plan (action "tables"), sealed and applied by apply.py; apply makes the plan again from what is
there now and refuses when it changed, then reads the bucket back.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Callable

from tidewater_toolkit.apply import method_name
from tidewater_toolkit.aws import RepeatedPage, every_page

from . import key_health as KEYS
from . import mark as MARK
from . import shown as NAMES
from . import tag_list as TAG_LIST
from . import trouble as TR
from .grants import normal_statement, policy_statements
from .plan import Call, Plan, check_again, same
from .recipe import (PlanRefused, SCOPES, SLUG_WORDS, TAG_ENVIRONMENT, TAG_MANAGED_BY, TAG_OWNER, TAG_PROJECT, TAG_SCOPE, TAG_SENSITIVITY, is_normal_name,
                     tag_count_problem)
from .settings import ANY_REGION
from .systemtags import own
from .verify import error_code

SERVICE = "s3tables"
CATALOG = "s3tablescatalog"
# The one plain line under the Tables tab's title (README "What a table bucket is").
WHAT = ("A table bucket holds Apache Iceberg tables that Athena, Redshift and EMR can query; "
        "S3 manages their files for you.")
CONNECTION = "aws:s3tables"
MAINTENANCE_TYPE = "icebergUnreferencedFileRemoval"
MAINTENANCE_PRINCIPAL = "maintenance.s3tables.amazonaws.com"
KEY_SID = "TwS3TablesMaintenance"
TAG_FILE_REMOVAL = "TwFileRemoval"          # "UNREFERENCED/NONCURRENT" days, or "off"
DOS = ("new", "namespace", "maintenance", "analytics", "delete")
CHOICES = ("on", "off")
STORAGE_CLASSES = {"standard": "STANDARD", "intelligent-tiering": "INTELLIGENT_TIERING"}
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", re.ASCII)
RESERVED_PREFIXES = ("xn--", "sthree-", "amzn-s3-demo-", "aws")
RESERVED_SUFFIXES = ("-s3alias", "--ol-s3", "--x-s3", "--table-s3")
NS_RE = re.compile(r"[a-z0-9]([a-z0-9_]{0,253}[a-z0-9])?", re.ASCII)
OWNER_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}", re.ASCII)
MAX_NAMESPACES = 20                         # added in one plan
MAX_DAYS = 3650
MAX_TABLES_COUNTED = 10_000                 # a bucket with more says "10,000 or more"
NOT_FOUND = ("NotFoundException", "EntityNotFoundException", "NoSuchTableBucket", "ResourceNotFoundException")
# The calls a tables plan may make (apply refuses any other in a tables plan, and these in any other plan).
PLAN_OPS = frozenset({("s3tables", "CreateTableBucket"), ("s3tables", "DeleteTableBucket"),
                      ("s3tables", "PutTableBucketMaintenanceConfiguration"), ("s3tables", "CreateNamespace"),
                      ("s3tables", "DeleteNamespace"), ("s3tables", "TagResource"), ("glue", "CreateCatalog"),
                      ("glue", "DeleteCatalog"), ("kms", "PutKeyPolicy")})
# Calls on table data or on tables themselves: never allowed (a test keeps them out of aws.ALLOWED and the role).
DATA_OPS = ("GetTableData", "PutTableData", "PutRows", "CreateTable", "DeleteTable", "RenameTable",
            "GetTableMetadataLocation", "UpdateTableMetadataLocation", "PutTableMaintenanceConfiguration",
            "PutTablePolicy", "PutTableBucketPolicy", "DeleteTableBucketPolicy")


def bucket_arn(region: str, account: str, name: str) -> str:
    """A table bucket's ARN."""
    return f"arn:aws:s3tables:{region}:{account}:bucket/{name}"


def catalog_input(region: str, account: str, settings: Any) -> dict[str, Any]:
    """The federated catalog over this account's table buckets in the region, IAM access mode."""
    everyone = [{"Principal": {"DataLakePrincipalIdentifier": "IAM_ALLOWED_PRINCIPALS"}, "Permissions": ["ALL"]}]
    return {"Description": "S3 table buckets of this account in " + region + " (made by tw-s3)",
            "FederatedCatalog": {"Identifier": f"arn:aws:s3tables:{region}:{account}:bucket/*",
                                 "ConnectionName": CONNECTION},
            "CreateDatabaseDefaultPermissions": everyone, "CreateTableDefaultPermissions": everyone,
            "Parameters": {TAG_MANAGED_BY: settings.managed_by}}


def key_statement(region: str, account: str) -> dict[str, Any]:
    """Lets S3 Tables maintenance (compaction, snapshot expiry, file removal) use the key, for this account's table
    buckets in the key's region only."""
    return {"Sid": KEY_SID, "Effect": "Allow", "Principal": {"Service": MAINTENANCE_PRINCIPAL},
            "Action": ["kms:Decrypt", "kms:GenerateDataKey"], "Resource": "*",
            "Condition": {"StringEquals": {"aws:SourceAccount": account},
                          "StringLike": {"kms:EncryptionContext:aws:s3:arn":
                                         f"arn:aws:s3tables:{region}:{account}:bucket/*"}}}


# ------------------------------------------------------------ the request

# Not setup.regions_of: that drops a region named twice; here each shows as often as it is named, as people see it now.
def regions(settings: Any) -> list[str]:
    """The regions the settings name, without "*": the ones looked at for table buckets."""
    return [r for r in settings.regions if r != ANY_REGION]


def name_problem(name: str) -> str | None:
    """Why AWS would not take this table bucket name; None when it would."""
    if not NAME_RE.fullmatch(name or ""):
        return "3 to 63 lower case letters, digits and hyphens, starting and ending with a letter or digit"
    if name.startswith(RESERVED_PREFIXES):
        return f"may not start with {', '.join(RESERVED_PREFIXES)}"
    if name.endswith(RESERVED_SUFFIXES):
        return f"may not end with {', '.join(RESERVED_SUFFIXES)}"
    return None


def _days(value: Any, field: str) -> int:
    """Whole days as a number or as digits 0-9 only: int() alone would take "1_0", "+5" and other scripts' digits."""
    words = f"whole days, 1 to {MAX_DAYS}"
    if isinstance(value, int) and not isinstance(value, bool):
        n = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}", value.strip(), re.ASCII):
        n = int(value.strip())
    else:
        raise PlanRefused({field: words})
    if not 1 <= n <= MAX_DAYS:
        raise PlanRefused({field: words})
    return n


def file_removal(choice: str, unreferenced: Any, noncurrent: Any, settings: Any) -> dict[str, Any]:
    """The removal of files no table uses, from a form's answers: on with its days (the settings' when left empty), or off."""
    if choice not in CHOICES:
        raise PlanRefused({"choice": "on or off"})
    if choice == "off":
        return {"status": "disabled"}
    return {"status": "enabled",
            "unreferenced_days": _days(settings.tables_unreferenced_days if unreferenced in (None, "") else unreferenced,
                                       "unreferenced_days"),
            "noncurrent_days": _days(settings.tables_noncurrent_days if noncurrent in (None, "") else noncurrent,
                                     "noncurrent_days")}


def removal_tag(removal: dict[str, Any]) -> str:
    """The file removal as the bucket's tag records it: "off" or "3/10"."""
    return "off" if removal["status"] != "enabled" else f"{removal['unreferenced_days']}/{removal['noncurrent_days']}"


def removal_from_tag(value: str | None) -> dict[str, Any] | None:
    """The file removal the tag records; None when the tag is missing or not one of ours."""
    if value == "off":
        return {"status": "disabled"}
    m = re.fullmatch(r"([0-9]{1,4})/([0-9]{1,4})", value or "")
    if not m:
        return None
    return {"status": "enabled", "unreferenced_days": int(m[1]), "noncurrent_days": int(m[2])}


def removal_words(removal: dict[str, Any] | None) -> str:
    """The file removal in plain words, for a plan or a page."""
    if removal is None:
        return "not set (S3's default: on, 3 and 10 days)"
    if removal["status"] != "enabled":
        return "off"
    if removal.get("unreferenced_days") is None or removal.get("noncurrent_days") is None:
        return "on (its days could not be read)"
    return (f"on: files no table refers to are marked noncurrent after {removal['unreferenced_days']} days and "
            f"deleted {removal['noncurrent_days']} days later")


def _namespaces(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    items = value if isinstance(value, (list, tuple)) else re.split(r"[\s,]+", str(value))
    out: list[str] = []
    for item in items:
        ns = str(item).strip()
        if not ns:
            continue
        if not NS_RE.fullmatch(ns) or ns.startswith("aws"):
            raise PlanRefused({"namespaces": f"{ns!r}: 1 to 255 lower case letters, digits and underscores, starting "
                                             "and ending with a letter or digit, not starting with aws"})
        if ns not in out:
            out.append(ns)
    if len(out) > MAX_NAMESPACES:
        raise PlanRefused({"namespaces": f"at most {MAX_NAMESPACES} in one plan"})
    return out


def region_problem(region: str, settings: Any) -> str | None:
    """None for a region in service ("*" in the settings lets any well-formed region in, never "*" itself)."""
    if region == ANY_REGION or not settings.allows_region(region):
        return f"{region} is not a region in service ({', '.join(regions(settings))})"
    return None


def check_request(do: str, settings: Any, name: str = "", region: str = "", *, owner: str = "", environment: str = "",
                  sensitivity: str = "", storage: str = "", choice: str = "on", unreferenced_days: Any = None,
                  noncurrent_days: Any = None, namespaces: Any = None, analytics: bool = False, scope: str = "",
                  project: str = "", short_name: str = "", tags: dict[str, str] | None = None) -> dict[str, Any]:
    """The request as the plan keeps it, or PlanRefused. Checked before anything is read from AWS.

    scope, project, short_name (who a personal one is for) and tags (the person's own, already checked by tags.check) are kept only
    when given: a request without them reads, and is tagged, as before there were any."""
    if do not in DOS:
        raise PlanRefused({"do": f"one of {', '.join(DOS)}"})
    region = str(region or "").strip()
    if region and (problem := region_problem(region, settings)):
        raise PlanRefused({"region": problem})
    if do == "analytics":
        if choice not in CHOICES:
            raise PlanRefused({"choice": "on or off"})
        return {"do": do, "choice": choice, "region": region or regions(settings)[0]}
    name = str(name or "").strip()
    problem = name_problem(name)
    problems: dict[str, str] = {"name": f"{name!r}: {problem}" if name else "name the table bucket"} if problem else {}
    if problems and do != "new":
        raise PlanRefused(problems)
    req: dict[str, Any] = {"do": do, "name": name, "region": region}
    if do == "new":
        if not OWNER_RE.fullmatch(owner or ""):
            problems["owner"] = "who owns it: lower case letters, digits and hyphens, like sales"
        if TAG_LIST.problem(environment, settings):
            problems["environment"] = f"one of {', '.join(TAG_LIST.environments(settings))}"
        if sensitivity not in settings.sensitivities:
            problems["sensitivity"] = f"one of {', '.join(settings.sensitivities)}"
        store = storage or settings.tables_storage_class
        if store not in STORAGE_CLASSES:
            problems["storage"] = f"one of {', '.join(STORAGE_CLASSES)}"
        if scope not in ("", *SCOPES):
            problems["scope"] = "pick Project or Personal"
        if scope == "project" and not is_normal_name(project):
            problems["project"] = SLUG_WORDS if project else "name the project, like crm"
        for read in (lambda: file_removal(choice, None, noncurrent_days, settings),      # each day's problem on its own field
                     lambda: file_removal(choice, unreferenced_days, None, settings), lambda: _namespaces(namespaces)):
            try:
                read()
            except PlanRefused as e:
                problems.update(e.problems)
        if problems:
            raise PlanRefused(problems)
        removal, spaces = file_removal(choice, unreferenced_days, noncurrent_days, settings), _namespaces(namespaces)
        req.update(region=region or regions(settings)[0], owner=owner, environment=environment, sensitivity=sensitivity,
                   storage=store, removal=removal, namespaces=spaces, analytics=bool(analytics))
        if scope:
            req["scope"] = scope
            req.update({"project": project} if scope == "project" else {"short_name": short_name} if short_name else {})
        if tags:
            req["tags"] = dict(tags)
        if why := tag_count_problem(tags, tags_for(req, settings)):
            raise PlanRefused({"tags": why})
    elif do == "namespace":
        req["namespaces"] = _namespaces(namespaces)
        if not req["namespaces"]:
            raise PlanRefused({"namespaces": "name one or more namespaces, like sales"})
    elif do == "maintenance":
        req["removal"] = file_removal(choice, unreferenced_days, noncurrent_days, settings)
    return req


# ------------------------------------------------------------ reading

def _pages(call: Callable[..., dict[str, Any]], key: str, limit: int | None = None, **kw: Any) -> tuple[list[Any], bool]:
    """Every item of a paged S3 Tables list (and whether it stopped at the limit)."""
    out: list[Any] = []
    try:
        for page in every_page(lambda **asked: call(**asked) or {}, sent="continuationToken", **kw):
            out += page.get(key) or []
            if limit is not None and len(out) >= limit:
                return out[:limit], bool(page.get("continuationToken")) or len(out) > limit
    except RepeatedPage:            # what was read is shown, as a list that is not whole
        return out, True
    return out, False


def find(client_for: Callable[[str], Any], settings: Any, name: str, region: str = "") -> str:
    """The region the table bucket is in (given, or looked for in the regions in service), or PlanRefused."""
    for r in ([region] if region else regions(settings)):
        found, _ = _pages(client_for(r).list_table_buckets, "tableBuckets", prefix=name, type="customer")
        if any(b.get("name") == name for b in found):
            return r
    raise PlanRefused({"name": f"there is no table bucket {name} in " + (region or ", ".join(regions(settings)))})


def tags_of(client: Any, arn: str) -> dict[str, str]:
    """A table bucket's tags, without those AWS keeps itself."""
    return own(dict((client.list_tags_for_resource(resourceArn=arn) or {}).get("tags") or {}))   # aws: tags left out


def _optional(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception as e:
        if error_code(e) not in NOT_FOUND:
            raise
        return None


def read_bucket(client: Any, arn: str) -> dict[str, Any] | None:
    """A table bucket's settings, namespaces and how many tables it holds; None when there is none. Reads names
    only, never what is in a table."""
    got = _optional(lambda: client.get_table_bucket(tableBucketARN=arn))
    if got is None:
        return None
    enc = (client.get_table_bucket_encryption(tableBucketARN=arn) or {}).get("encryptionConfiguration") or {}
    maint = ((_optional(lambda: client.get_table_bucket_maintenance_configuration(tableBucketARN=arn)) or {})
             .get("configuration") or {}).get(MAINTENANCE_TYPE)
    removal = None
    if isinstance(maint, dict):
        values = ((maint.get("settings") or {}).get(MAINTENANCE_TYPE)) or {}
        removal = ({"status": "enabled", "unreferenced_days": values.get("unreferencedDays"),
                    "noncurrent_days": values.get("nonCurrentDays")} if maint.get("status") == "enabled"
                   else {"status": "disabled"})
    store = ((_optional(lambda: client.get_table_bucket_storage_class(tableBucketARN=arn)) or {})
             .get("storageClassConfiguration") or {}).get("storageClass", "")
    namespaces = sorted(n for item in _pages(client.list_namespaces, "namespaces", tableBucketARN=arn)[0]
                        for n in (item.get("namespace") or [])[:1])
    tables, more = _pages(client.list_tables, "tables", MAX_TABLES_COUNTED, tableBucketARN=arn)
    created = got.get("createdAt")
    return {"name": got.get("name", arn.rsplit("/", 1)[-1]), "arn": arn,
            "created": created.isoformat() if isinstance(created, datetime) else str(created or ""),
            "tags": tags_of(client, arn),
            "encryption": {"algorithm": enc.get("sseAlgorithm", ""), "key": enc.get("kmsKeyArn", "")},
            "storage_class": store, "removal": removal, "namespaces": namespaces,
            "tables": len(tables), "tables_more": more, "tables_by_namespace": _by_namespace(tables)}


def _by_namespace(tables: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for t in tables:
        ns = (t.get("namespace") or [""])[0]
        out[ns] = out.get(ns, 0) + 1
    return dict(sorted(out.items()))


def read_catalog(glue: Any) -> dict[str, Any] | None:
    """The Glue catalog that connects a region's table buckets to Athena and others; None when it is not there."""
    got = _optional(lambda: glue.get_catalog(CatalogId=CATALOG))
    if got is None:
        return None
    cat = got.get("Catalog") or {}
    return {"name": cat.get("Name", CATALOG), "managed_by": (cat.get("Parameters") or {}).get(TAG_MANAGED_BY, ""),
            "identifier": (cat.get("FederatedCatalog") or {}).get("Identifier", "")}


def catalog_words(cat: dict[str, Any] | None, settings: Any) -> str:
    """Whether the connection is on, and who made it."""
    if cat is None:
        return "off"
    if cat["managed_by"] in settings.marks:
        return "on (made by this tool)"
    return "on (made outside this tool)"


def key_state(kms: Any, key: str, region: str, account: str) -> dict[str, Any]:
    """The region key's ARN and whether its policy already lets S3 Tables maintenance use it."""
    arn = kms.describe_key(KeyId=key)["KeyMetadata"]["Arn"] if ":alias/" in key or not key.startswith("arn:") else key
    doc = json.loads(kms.get_key_policy(KeyId=arn, PolicyName="default")["Policy"])
    want = normal_statement(key_statement(region, account))
    statements = policy_statements(doc)          # one statement object or a list, read the same
    has = any(normal_statement(s) == want for s in statements)
    return {"key": arn, "policy": doc, "statements": statements, "has": has}


# ------------------------------------------------------------ the plan

def plan_tables(aws: Any, account: str, settings: Any, do: str, name: str = "", region: str = "",
                **kw: Any) -> Plan:
    """The plan for a change to table buckets. The request is checked, and the bucket's region found, first."""
    req = check_request(do, settings, name, region, **kw)    # refuse a bad request before reaching AWS
    if do not in ("new", "analytics") and not req["region"]:
        req["region"] = find(lambda r: aws.client(SERVICE, r), settings, req["name"])
    r = req["region"]
    return tables_plan(lambda service: aws.client(service, r), account, settings, req)


def tables_plan(client_for: Callable[[str], Any], account: str, settings: Any, req: dict[str, Any]) -> Plan:
    """The plan for a checked request, from what AWS has now. Apply makes it again to see that nothing changed."""
    req = dict(req)
    region = req["region"]
    if req["do"] == "analytics":
        return _analytics_plan(client_for("glue"), account, settings, req)
    tables = client_for(SERVICE)
    arn = bucket_arn(region, account, req["name"])
    found = read_bucket(tables, arn)
    if req["do"] == "new":
        return _new_plan(client_for, account, settings, req, arn, found)
    if found is None:
        raise PlanRefused({"name": f"there is no table bucket {req['name']} in {region}"})
    if found["tags"].get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"name": f"{req['name']} was not made by this tool (its ManagedBy tag); it is listed only"})
    calls: list[Call] = []
    notes: list[str] = []
    before = {"bucket": _comparable(found)}
    expected: dict[str, Any] = {}
    if req["do"] == "namespace":
        new = [ns for ns in req["namespaces"] if ns not in found["namespaces"]]
        notes += [f"Namespace {ns} is already there." for ns in req["namespaces"] if ns in found["namespaces"]]
        for ns in new:
            calls.append(Call("CreateNamespace", {"tableBucketARN": arn, "namespace": [ns]},
                              f"Add namespace {ns} (an Iceberg database; tables in it are made by your engine)",
                              SERVICE))
        expected = {"bucket": {**before["bucket"], "namespaces": sorted({*found["namespaces"], *new})}}
    elif req["do"] == "maintenance":
        removal = req["removal"]
        tag = removal_tag(removal)
        if found["removal"] != removal:
            calls.append(_maintenance_call(arn, removal))
        if found["tags"].get(TAG_FILE_REMOVAL) != tag:
            calls.append(Call("TagResource", {"resourceArn": arn, "tags": {TAG_FILE_REMOVAL: tag}},
                              "Record the file removal setting in the bucket's tags", SERVICE))
        notes.append("Unreferenced file removal: " + removal_words(removal) + ".")
        if removal["status"] == "enabled":
            notes.append("Deleted files cannot be brought back; a file an older snapshot still needs is kept as long "
                         "as the snapshot is (snapshot expiry, per table).")
        else:
            notes.append("Off: files no table refers to any more stay, and are billed, until it is on again.")
        expected = {"bucket": {**before["bucket"], "removal": removal,
                               "tags": {**before["bucket"]["tags"], TAG_FILE_REMOVAL: tag}}}
    else:   # delete
        if found["tables"]:
            more = " or more" if found["tables_more"] else ""
            raise PlanRefused({"name": f"{req['name']} still holds {found['tables']:,}{more} table"
                                       f"{'s' if found['tables'] != 1 else ''}; only an empty table bucket is deleted. "
                                       "Drop them with your engine first (this tool never touches table data)"})
        for ns in found["namespaces"]:
            calls.append(Call("DeleteNamespace", {"tableBucketARN": arn, "namespace": ns},
                              f"Remove the empty namespace {ns}", SERVICE))
        calls.append(Call("DeleteTableBucket", {"tableBucketARN": arn}, "Delete the empty table bucket", SERVICE))
        notes.append(f"Deletes the table bucket {req['name']}: it holds no tables. The name must be typed back.")
        expected = {"bucket": None}
    if not calls:
        notes.insert(0, "Nothing to do: the table bucket is already as asked.")
    return Plan(req["name"], region, account, req, tuple(calls), expected, tuple(notes), action="tables", before=before)


def _maintenance_call(arn: str, removal: dict[str, Any]) -> Call:
    value: dict[str, Any] = {"status": removal["status"]}
    if removal["status"] == "enabled":
        value["settings"] = {MAINTENANCE_TYPE: {"unreferencedDays": removal["unreferenced_days"],
                                                "nonCurrentDays": removal["noncurrent_days"]}}
    return Call("PutTableBucketMaintenanceConfiguration", {"tableBucketARN": arn, "type": MAINTENANCE_TYPE,
                                                           "value": value},
                "Turn unreferenced file removal " + ("on" if removal["status"] == "enabled" else "off"), SERVICE)


def _comparable(found: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a plan compares (apply refuses when it changed; read-back proves it)."""
    if found is None:
        return None
    return {**{k: found[k] for k in ("encryption", "storage_class", "removal", "namespaces", "tags")},
            "tables": found["tables"]}


def tags_for(req: dict[str, Any], settings: Any) -> dict[str, str]:
    """Every tag of a new table bucket: the person's own, then the tool's, which win. The settings' extra_tags go with a scope, as on a
    bucket: a request without one is tagged as it always was."""
    return {**(req.get("tags") or {}),
            **({**{k: NAMES.composed(v) for k, v in settings.extra_tags.items()}, TAG_SCOPE: req["scope"]} if req.get("scope") else {}),
            **({TAG_PROJECT: req["project"]} if req.get("project") else {}),
            TAG_MANAGED_BY: settings.managed_by, TAG_OWNER: req["owner"], TAG_ENVIRONMENT: req["environment"],
            TAG_SENSITIVITY: req["sensitivity"], TAG_FILE_REMOVAL: removal_tag(req["removal"])}


def _new_plan(client_for: Callable[[str], Any], account: str, settings: Any, req: dict[str, Any],
              arn: str, found: dict[str, Any] | None) -> Plan:
    region = req["region"]
    taken = PlanRefused({"name": f"a table bucket {req['name']} is already in {region} in this account"})
    if found is not None and found["tags"].get(TAG_MANAGED_BY) not in settings.marks:
        raise taken
    calls: list[Call] = []
    notes: list[str] = []
    before: dict[str, Any] = {"bucket": None}
    kms_needed = req["sensitivity"] in settings.kms_required
    if kms_needed:
        key = settings.kms_keys.get(region)
        if not key:
            raise PlanRefused({"sensitivity": f"{req['sensitivity']} data needs a KMS key, and none is set for {region} "
                                              "(tw-s3 setup --kms, then the settings line it prints)"})
        state = key_state(client_for("kms"), key, region, account)
        before["key_has_statement"] = state["has"]
        encryption = {"sseAlgorithm": "aws:kms", "kmsKeyArn": state["key"]}
        if not state["has"]:
            # An older statement under this tool's Sid (another account or region, edited by hand) is replaced:
            # KMS refuses a policy with the same Sid twice.
            doc = {**state["policy"], "Statement": [*(s for s in state["statements"] if s.get("Sid") != KEY_SID),
                                                    key_statement(region, account)]}
            calls.append(Call("PutKeyPolicy", {"KeyId": state["key"], "PolicyName": "default",
                                               "Policy": json.dumps(doc)},
                              f"Let S3 Tables maintenance use the {region} key, for this account's table buckets only",
                              "kms"))
            notes.append(f"The {region} KMS key's policy gains one statement ({KEY_SID}): S3 Tables maintenance "
                         "(compaction, snapshot expiry, file removal) may use the key for this account's table "
                         "buckets in the region, nothing else. Without it, maintenance stops on encrypted tables.")
    else:
        encryption = {"sseAlgorithm": "AES256"}
    tags = tags_for(req, MARK.as_it_is(settings, (found or {}).get("tags") or {}))
    calls.append(Call("CreateTableBucket", {"name": req["name"], "encryptionConfiguration": encryption,
                                            "storageClassConfiguration": {"storageClass": STORAGE_CLASSES[req["storage"]]},
                                            "tags": tags},
                      "Make the table bucket (" + ("the region's KMS key" if kms_needed else "S3-managed encryption")
                      + f", {req['storage']} storage for new tables, the tool's tags)", SERVICE))
    calls.append(_maintenance_call(arn, req["removal"]))
    for ns in req["namespaces"]:
        calls.append(Call("CreateNamespace", {"tableBucketARN": arn, "namespace": [ns]}, f"Add namespace {ns}", SERVICE))
    expected: dict[str, Any] = {"bucket": {
        "encryption": {"algorithm": encryption["sseAlgorithm"], "key": encryption.get("kmsKeyArn", "")},
        "storage_class": STORAGE_CLASSES[req["storage"]], "removal": req["removal"],
        "namespaces": sorted(req["namespaces"]), "tags": tags, "tables": 0}}
    notes.insert(0, f"A table bucket for Apache Iceberg tables in {region}, owned by {req['owner']}. This tool never "
                    "reads or writes table data: make tables with your engine (Athena, Spark, EMR, Redshift).")
    notes.append("Unreferenced file removal: " + removal_words(req["removal"]) + ".")
    notes.append("Compaction and snapshot expiry are set per table; S3 turns both on for every new table.")
    notes.append(cost_note(settings))
    if req["analytics"]:
        cat = read_catalog(client_for("glue"))
        before["catalog"] = cat
        if cat is None:
            calls.append(_catalog_call(region, account, settings))
            notes += analytics_notes(region)
            expected["catalog"] = "on"
        else:
            notes.append(f"The analytics services integration in {region} is already {catalog_words(cat, settings)}; "
                         "the new bucket shows there on its own.")
    if found is not None:
        return _finish_plan(req, region, account, found, calls, expected, notes, before, taken)
    return Plan(req["name"], region, account, req, tuple(calls), expected, tuple(notes), action="tables", before=before)


def _finish_plan(req: dict[str, Any], region: str, account: str, found: dict[str, Any], calls: list[Call],
                 expected: dict[str, Any], notes: list[str], before: dict[str, Any], taken: PlanRefused) -> Plan:
    """The tool's own table bucket, made as asked by an earlier New that stopped part-way:
    the same New again makes only what is missing. Anything else is taken."""
    want = expected["bucket"]
    if (found["encryption"] != want["encryption"] or found["storage_class"] != want["storage_class"]
            or any(found["tags"].get(k) != v for k, v in want["tags"].items() if k != TAG_FILE_REMOVAL)):
        raise taken
    rest = [c for c in calls if c.operation not in ("CreateTableBucket", "PutTableBucketMaintenanceConfiguration",
                                                     "CreateNamespace")]
    if found["removal"] != req["removal"]:
        rest.append(_maintenance_call(bucket_arn(region, account, req["name"]), req["removal"]))
    if found["tags"].get(TAG_FILE_REMOVAL) != want["tags"][TAG_FILE_REMOVAL]:
        rest.append(Call("TagResource", {"resourceArn": bucket_arn(region, account, req["name"]),
                                         "tags": {TAG_FILE_REMOVAL: want["tags"][TAG_FILE_REMOVAL]}},
                         "Record the file removal setting in the bucket's tags", SERVICE))
    rest += [c for c in calls if c.operation == "CreateNamespace" and c.parameters["namespace"][0] not in found["namespaces"]]
    if not rest:
        raise taken
    expected = {**expected, "bucket": {**want, "namespaces": sorted({*found["namespaces"], *req["namespaces"]}),
                                       "tags": {**found["tags"], **want["tags"]}, "tables": found["tables"]}}
    notes = [f"The table bucket {req['name']} is already there, made by an earlier New that stopped part-way; this "
             "makes only what it is missing.", *notes[1:]]
    return Plan(req["name"], region, account, req, tuple(rest), expected, tuple(notes), action="tables",
                before={**before, "bucket": _comparable(found)})


def _catalog_call(region: str, account: str, settings: Any) -> Call:
    return Call("CreateCatalog", {"Name": CATALOG, "CatalogInput": catalog_input(region, account, settings)},
                f"Turn on the analytics services integration in {region}", "glue")


def analytics_notes(region: str) -> list[str]:
    """What the plan says about connecting a region: it reaches every table bucket, and IAM decides who may read."""
    return ["The analytics services integration reaches beyond one bucket: every table bucket of this account in "
            f"{region}, now and later, shows in the Glue Data Catalog, so Athena, Redshift, EMR and "
            "QuickSight can query them for anyone IAM allows.",
            "Lake Formation: the catalog is made in IAM access mode (IAM_ALLOWED_PRINCIPALS on new databases and "
            "tables), so who may read a table is decided by IAM policies alone, not Lake Formation grants. Moving it "
            "to Lake Formation access control later cuts off IAM access until grants are made; that is done outside "
            "this tool."]


def analytics_off_notes(region: str) -> list[str]:
    """What off does. The second line: AWS removes the Lake Formation grants on the catalog with it, and turning it on
    again makes a new one without them (S3 user guide, "Integrating Amazon S3 Tables with AWS analytics services")."""
    return [f"Athena, Redshift and other AWS services will stop seeing this account's table buckets in {region}. Your "
            "table buckets, tables and data stay as they are. You can turn it on again at any time.",
            "If anyone gave Lake Formation permissions on these tables, those are removed and have to be given again."]


def _analytics_plan(glue: Any, account: str, settings: Any, req: dict[str, Any]) -> Plan:
    region = req["region"]
    cat = read_catalog(glue)
    calls: list[Call] = []
    notes: list[str] = []
    if req["choice"] == "on":
        if cat is None:
            calls.append(_catalog_call(region, account, settings))
            notes += analytics_notes(region)
        else:
            notes.append(f"Nothing to do: the integration in {region} is already {catalog_words(cat, settings)}.")
        expected: dict[str, Any] = {"catalog": "on"}
    else:
        if cat is not None and cat["managed_by"] not in settings.marks:
            raise PlanRefused({"choice": f"the integration in {region} was turned on outside this tool; it is left as "
                                         "it is (turn it off where it was turned on)"})
        if cat is not None:
            calls.append(Call("DeleteCatalog", {"CatalogId": CATALOG},
                              f"Turn off the analytics services integration in {region}", "glue"))
            notes += analytics_off_notes(region)
        else:
            notes.append(f"Nothing to do: the integration in {region} is already off.")
        expected = {"catalog": "off"}
    return Plan(CATALOG, region, account, req, tuple(calls), expected, tuple(notes), action="tables",
                before={"catalog": cat})


def cost_note(settings: Any) -> str:
    """What a table bucket costs, for its plan."""
    price = "$" + f"{settings.tables_cents_per_hundred_gb_month / 10_000:.4f}"
    return (f"Cost: table storage about {price} per GB a month (S3 Tables list price, setting "
            "tables_cents_per_hundred_gb_month), plus requests and the maintenance S3 runs (compaction is billed per object "
            "and GB processed); an empty table bucket costs nothing.")


def needs_name(plan: Plan) -> bool:
    """Only a delete needs the name typed: the analytics integration can be turned on and off again at any time."""
    return any(c.operation == "DeleteTableBucket" for c in plan.calls)


def only_tables_calls(plan: Plan) -> bool:
    """Whether a plan holds only calls that plans for table buckets make."""
    return all((c.service, c.operation) in PLAN_OPS for c in plan.calls)


def tables_call(call: Call) -> bool:
    """A call only a tables plan may make."""
    return call.service in (SERVICE, "glue")


# ------------------------------------------------------------ apply

def _policy_meaning(text: Any) -> Any:
    """A key policy as KMS means it: its statements in any order, each read with normal_statement (a list's values in
    any order, a one-value list as the value, condition keys in any case). Text that is not a policy stays as it is."""
    try:
        doc = json.loads(text)
    except (TypeError, ValueError):
        return text
    if not isinstance(doc, dict):
        return text
    statements = sorted((normal_statement(s) for s in policy_statements(doc)),
                        key=lambda s: json.dumps(s, sort_keys=True, default=str))
    return {**{k: v for k, v in doc.items() if k != "Statement"}, "Statement": statements}


def _comparable_calls(calls: Any) -> list[Any]:
    """The calls of a tables plan as they mean: a PutKeyPolicy's policy by _policy_meaning (KMS may hand the policy
    the plan was built from back in another order or shape from one read to the next),
    every other call as it is."""
    out: list[Any] = []
    for c in calls:
        if c.service == "kms" and c.operation == "PutKeyPolicy":
            c = Call(c.operation, {**dict(c.parameters), "Policy": _policy_meaning(c.parameters.get("Policy"))},
                     c.purpose, c.service)
        out.append(c)
    return out


def apply_tables(plan: Plan, target_for: Callable[[str, str], Any], account: str, settings: Any, result: Any,
                 on_call: Callable[[dict[str, Any]], None] | None = None) -> Any:
    """Make the plan again from what is there now (refused if it changed), make the calls, read back."""
    def client_for(service: str) -> Any:
        return target_for(service, plan.region)

    def record(entry: dict[str, Any]) -> None:
        result.calls.append(entry)
        if on_call:
            on_call(entry)

    try:
        rebuilt = tables_plan(client_for, account, settings, plan.request)
        check_again(rebuilt, plan, _comparable_calls)
    except Exception as e:
        result.status = "refused"
        result.message = TR.recheck(e,
            "The table bucket, the key or the analytics integration changed after the plan was made, or "
            "could not be read. Nothing was changed; make the plan again and review it.")
        return result
    for call in plan.calls:
        try:
            getattr(client_for(call.service), method_name(call.operation))(**call.parameters)
        except Exception as e:
            record({"operation": call.operation, "ok": False, "error": error_code(e)})
            result.message = TR.stopped(call.operation, error_code(e), "Calls before it were made; plan again to finish.",
                                        len(result.calls) > 1,
                                        reason=TR.why(e) if error_code(e) == "RoleSwitchFailed" else "")
            return result
        record({"operation": call.operation, "ok": True})
    try:
        diffs = read_back(plan, client_for, account)
    except Exception as e:
        result.message = TR.with_words(e,
            "The calls were made but the table bucket could not be read back.")
        return result
    result.differences = diffs
    if diffs:
        result.status = "differs"
        result.message = "Read back, and it is not as planned: " + ", ".join(d["setting"] for d in diffs) + "."
        return result
    result.status = "done"
    result.message = {"new": f"Table bucket {plan.bucket} made and read back: every setting is as planned.",
                      "namespace": "Namespaces added and read back.",
                      "maintenance": "File removal set and read back.",
                      "delete": f"Table bucket {plan.bucket} deleted.",
                      "analytics": f"Analytics services integration {plan.request.get('choice')} in {plan.region}, "
                                   "read back.",
                      }.get(plan.request.get("do", ""), "Done and read back.")
    return result


def read_back(plan: Plan, client_for: Callable[[str], Any], account: str) -> list[dict[str, Any]]:
    """What differs between AWS and what the plan promised, read after the calls. An empty list: all as planned."""
    diffs: list[dict[str, Any]] = []
    if "bucket" in plan.expected:
        now = _comparable(read_bucket(client_for(SERVICE), bucket_arn(plan.region, account, plan.request["name"])))
        want = plan.expected["bucket"]
        if want is None or now is None:
            if (want is None) != (now is None):
                diffs.append({"setting": "table bucket", "expected": "gone" if want is None else "there",
                              "found": "there" if now is not None else "gone"})
        else:
            for key in ("encryption", "storage_class", "removal", "namespaces"):
                if now[key] != want[key]:
                    diffs.append({"setting": key.replace("_", " "), "expected": want[key], "found": now[key]})
            for k, v in want["tags"].items():
                if now["tags"].get(k) != v:
                    diffs.append({"setting": f"tag {k}", "expected": v, "found": now["tags"].get(k)})
    if "catalog" in plan.expected:
        cat = read_catalog(client_for("glue"))
        if (cat is not None) != (plan.expected["catalog"] == "on"):
            diffs.append({"setting": "analytics integration", "expected": plan.expected["catalog"],
                          "found": "on" if cat is not None else "off"})
    return diffs


# ------------------------------------------------------------ list, show and the check

def differences(found: dict[str, Any], settings: Any) -> list[dict[str, Any]]:
    """A managed table bucket against its record: tags, encryption for its sensitivity, file removal as recorded."""
    tags = found["tags"]
    out: list[dict[str, Any]] = []
    for key in (TAG_OWNER, TAG_ENVIRONMENT, TAG_SENSITIVITY, TAG_FILE_REMOVAL):
        if not tags.get(key):
            out.append({"setting": f"tag {key}", "expected": "a value", "found": "no such tag"})
    sensitivity = tags.get(TAG_SENSITIVITY, "")
    if sensitivity in settings.kms_required and found["encryption"]["algorithm"] != "aws:kms":
        out.append({"setting": "encryption", "expected": f"a KMS key (its sensitivity is {sensitivity})",
                    "found": found["encryption"]["algorithm"] or "not read"})
    want = removal_from_tag(tags.get(TAG_FILE_REMOVAL))
    if TAG_FILE_REMOVAL in tags and want is None:
        out.append({"setting": f"tag {TAG_FILE_REMOVAL}", "expected": "off or DAYS/DAYS", "found": tags[TAG_FILE_REMOVAL]})
    elif want is not None and found["removal"] != want:
        out.append({"setting": "file removal", "expected": removal_words(want), "found": removal_words(found["removal"])})
    return out


def key_look(aws: Any, enc: dict[str, Any], region: str, account: str) -> KEYS.Key | None:
    """The table bucket's own KMS key as KMS has it now (key_health.py: off, being deleted, gone, in another region,
    another account's); None when it has none. One read (kms:DescribeKey), and never a reason not to show the bucket."""
    key = str(enc.get("key") or "")
    if enc.get("algorithm") != "aws:kms" or not key:
        return None
    try:
        found = KEYS.look(lambda r: aws.client("kms", r), {"algorithm": "aws:kms", "kms_key": key}, region, account)
    except Exception:
        # No answer from KMS just now: said on the key's line, and the rest of the bucket is still shown.
        return KEYS.Key(key, None, "Could not be looked at just now", unread=True)
    return KEYS.of_kind(found, "table")


def key_words(doc: dict[str, Any]) -> str:
    """The KMS key line of tables show: what is wrong with the key and what to do; "" when there is nothing to say."""
    said = doc.get("key_trouble") or {}
    if not said.get("says"):
        return ""
    fix = said.get("fix") or ""
    return said["says"] + (f" {fix}" + ("" if "aws kms" in fix else ".") if fix else "")   # a command is copied as it is


def listing(aws: Any, account: str, settings: Any, region: str = "") -> dict[str, Any]:
    """Every table bucket in the regions in service (or one region): name, region, made by this tool or by hand, owner,
    and whether the analytics integration is on there. Tags are read per bucket; settings only on show."""
    if region and (problem := region_problem(region, settings)):
        raise PlanRefused({"region": problem})
    out: dict[str, Any] = {"buckets": [], "analytics": {}, "errors": {}}
    for r in ([region] if region else regions(settings)):
        client = aws.client(SERVICE, r)
        try:
            found, _ = _pages(client.list_table_buckets, "tableBuckets", type="customer")
        except Exception as e:
            out["errors"][r] = error_code(e) or "not read"      # for scripts; reasons says it in words
            out.setdefault("reasons", {})[r] = TR.why(e)
            continue
        for b in sorted(found, key=lambda b: b.get("name", "")):
            unread = ""
            try:
                tags = tags_of(client, b["arn"])
            except Exception as e:
                # Without its tags nobody knows who made it: said as not read, never as "by hand".
                tags, unread = {}, TR.why(e) or "its tags could not be read"
            created = b.get("createdAt")
            out["buckets"].append({
                "name": b.get("name", ""), "region": r, "arn": b.get("arn", ""),
                "created": created.isoformat() if isinstance(created, datetime) else str(created or ""),
                "managed": tags.get(TAG_MANAGED_BY) in settings.marks, "owner": tags.get(TAG_OWNER, ""),
                "environment": tags.get(TAG_ENVIRONMENT, ""), "sensitivity": tags.get(TAG_SENSITIVITY, ""),
                **({"unread": unread} if unread else {})})
        try:
            out["analytics"][r] = catalog_words(read_catalog(aws.client("glue", r)), settings)
        except Exception:
            # Said as "not read" in the list and in --json.
            out["analytics"][r] = "not read"
    return out


def show(aws: Any, account: str, settings: Any, name: str, region: str = "") -> dict[str, Any]:
    """Everything the tool shows of one table bucket: settings, tags, namespaces, and what differs from how it was made."""
    problem = name_problem(name)
    if problem:
        raise PlanRefused({"name": f"{name!r}: {problem}"})
    if region and (problem := region_problem(region, settings)):
        raise PlanRefused({"region": problem})
    r = region or find(lambda x: aws.client(SERVICE, x), settings, name)
    found = read_bucket(aws.client(SERVICE, r), bucket_arn(r, account, name))
    if found is None:
        raise PlanRefused({"name": f"there is no table bucket {name} in {r}"})
    managed = found["tags"].get(TAG_MANAGED_BY) in settings.marks
    try:
        analytics = catalog_words(read_catalog(aws.client("glue", r)), settings)
    except Exception:
        # Said as "not read" on the page and in --json.
        analytics = "not read"
    diffs = differences(found, settings) if managed else []
    key = key_look(aws, found["encryption"], r, account)
    if managed and KEYS.counts(key, settings.kms_keys.get(r)):
        diffs.append({"setting": KEYS.SETTING, "expected": KEYS.WANTED, "found": key.short})
    said = ({"key_trouble": {"trouble": key.short or "", "says": f"{key.says}.", "fix": key.fix or ""}}
            if key is not None and key.says else {})
    return {"name": name, "region": r, "arn": found["arn"], "created": found["created"], "managed": managed,
            "status": ("ok" if not diffs else "differs") if managed else "by hand",
            "owner": found["tags"].get(TAG_OWNER, ""), "environment": found["tags"].get(TAG_ENVIRONMENT, ""),
            "sensitivity": found["tags"].get(TAG_SENSITIVITY, ""),
            "encryption": found["encryption"], **said, "storage_class": found["storage_class"],
            "file_removal": found["removal"], "namespaces": found["namespaces"],
            "tables": found["tables"], "tables_more": found["tables_more"],
            "tables_by_namespace": found["tables_by_namespace"], "analytics": analytics,
            "differences": diffs, "tags": found["tags"]}


def encryption_words(enc: dict[str, str]) -> str:
    """The encryption in plain words."""
    if enc.get("algorithm") == "aws:kms":
        return "KMS key " + (enc.get("key") or "")
    return "S3-managed (SSE-S3)" if enc.get("algorithm") == "AES256" else "not read"


def tables_words(doc: dict[str, Any]) -> str:
    """How many tables there are; "or more" when they were not all counted."""
    n = doc["tables"]
    return f"{n:,}{' or more' if doc.get('tables_more') else ''} table{'s' if n != 1 else ''}"


STATUS_WORDS = {"ok": "as recorded", "differs": "differs from its record", "by hand": "made by hand (listed only)"}


UNREAD_MADE = "who made it could not be read"


def made_words(b: dict[str, Any]) -> str:
    """For a bucket of the list that is not this tool's: by hand, or that its tags could not be read and why."""
    return f"{UNREAD_MADE} ({str(b['unread']).rstrip('.')})" if b.get("unread") else "by hand (listed only)"


def list_text(doc: dict[str, Any]) -> str:
    """The list of table buckets as the command line prints it."""
    lines = []
    for b in doc["buckets"]:
        made = "this tool" if b["managed"] else made_words(b)
        lines.append(f"{b['name']}  {b['region']}  {made}" + (f"  owner {b['owner']}" if b["owner"] else ""))
    if not lines:
        lines.append("No table buckets in " + (", ".join(doc["analytics"]) or "the regions in service") + ".")
    for r, words in doc["analytics"].items():
        lines.append(f"Analytics services integration in {r}: {words}.")
    for r, code in doc["errors"].items():
        lines.append(f"{r}: could not be read. {(doc.get('reasons') or {}).get(r) or TR.code_words(code, r)}")
    return "\n".join(lines)


def show_text(doc: dict[str, Any]) -> str:
    """One table bucket as the command line prints it."""
    lines = [f"{doc['name']} in {doc['region']}: {STATUS_WORDS[doc['status']]}",
             f"  Owner: {doc['owner'] or 'not tagged'}; environment {doc['environment'] or '-'}; sensitivity "
             f"{doc['sensitivity'] or '-'}",
             f"  Encryption: {encryption_words(doc['encryption'])}",
             *([f"  KMS key: {key_words(doc)}"] if key_words(doc) else []),
             f"  Storage class for new tables: {doc['storage_class'] or 'not read'}",
             f"  Unreferenced file removal: {removal_words(doc['file_removal'])}",
             f"  Namespaces: {', '.join(doc['namespaces']) or 'none'}",
             f"  Tables: {tables_words(doc)} (names only; the tool never reads table data)",
             f"  Analytics services integration in {doc['region']}: {doc['analytics']}"]
    for d in doc["differences"]:
        lines.append(f"  Differs: {d['setting']}: expected {d['expected']}, found {d['found']}")
    return "\n".join(lines)
