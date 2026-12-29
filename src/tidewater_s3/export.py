"""Read-only infrastructure exports. Each document stands alone in its bucket's region."""

import errno
import json
import os
from pathlib import Path
import shutil
import tempfile

from . import unread as UNREAD
from .change import bucket_tags, check_name, locate
from .check import list_buckets
from .cors import cors_rules
from .events import notifications
from .plan import Plan
from .recipe import PlanRefused, TAG_MANAGED_BY
from .replication import replication
from .settings import AS_FOUND_TAG
from .verify import describe, error_code

FORMATS = ("tofu", "terraform", "cloudformation")
NOTE = "Excludes objects and retention already set on objects. Review before import."
# Buckets managed with only their tags (as_found.py): --all leaves them out and names them.
LEFT_OUT = "Left out, because Tidewater manages only the tags: {names}."
NOTHING = "Nothing was exported and no file was made. Tidewater manages only the tags of all its buckets: {names}."
OUT_TAKEN = "already exists; export never overwrites, so name a new file or folder"
# Replication settings export writes in both formats; anything else is refused rather than left out unsaid.
RULE_KEYS = {"ID", "Priority", "Prefix", "Filter", "Status", "SourceSelectionCriteria", "ExistingObjectReplication",
             "Destination", "DeleteMarkerReplication"}
DEST_KEYS = {"Bucket", "Account", "StorageClass", "AccessControlTranslation", "EncryptionConfiguration",
             "ReplicationTime", "Metrics"}
BLOCK = {"BlockPublicAcls": "block_public_acls", "IgnorePublicAcls": "ignore_public_acls",
         "BlockPublicPolicy": "block_public_policy", "RestrictPublicBuckets": "restrict_public_buckets"}


def read(aws, settings, account, name, *, for_all=False):
    """(region, settings). for_all: None for a bucket this tool does not manage, (region, None) for one managed with only its tags."""
    region, client = locate(aws.s3, settings, name, account)
    if for_all:
        tags = bucket_tags(client, name, account)
        if tags.get(TAG_MANAGED_BY) not in settings.marks:
            return None
        if AS_FOUND_TAG in tags:
            return region, None
    data = describe(client, name, account)
    UNREAD.refuse_unsendable(data["policy"])     # the template would not make this bucket again
    if data["tags"].get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "export requires a managed bucket"})
    data.update(cors=cors_rules(client, name, account), notifications=notifications(client, name, account),
                replication=replication(client, name, account))
    return region, data


def present(**fields):
    """The fields that have a value: an exported file says nothing about what is not set."""
    return {k: v for k, v in fields.items() if v is not None}


def lifecycle(data, cf):
    """The clean-up rules, one by one, in CloudFormation's names (cf) or Terraform's. A rule with a part that would be lost in the
    file is refused."""
    for ident, r in data["lifecycle"].items():
        if (r["prefix"] is None or r.get("filter") or r.get("expire_date") or r.get("old_version_moves")
                or any("Days" not in move for move in r.get("transitions", []))):
            raise PlanRefused({"lifecycle": "unsupported lifecycle rule, review before exporting"})
        expire, marker = r["expire_days"], r["remove_delete_markers"]
        old, abort = r["old_version_days"], r["unfinished_upload_days"]
        moves = r.get("transitions", [])
        newer = r.get("newer_versions_kept")
        if cf:
            yield present(Id=ident, Status=r["status"], Prefix=r["prefix"], ExpirationInDays=expire,
                          ExpiredObjectDeleteMarker=marker,
                          Transitions=[dict(StorageClass=t["StorageClass"], TransitionInDays=t["Days"])
                                       for t in moves] or None,
                          NoncurrentVersionExpiration=present(NoncurrentDays=old, NewerNoncurrentVersions=newer)
                          if old else None,
                          AbortIncompleteMultipartUpload=dict(DaysAfterInitiation=abort) if abort else None)
        else:
            yield present(id=ident, status=r["status"], filter=[dict(prefix=r["prefix"])],
                          expiration=[present(days=expire, expired_object_delete_marker=marker)]
                          if expire or marker else None,
                          transition=[dict(storage_class=t["StorageClass"], days=t["Days"]) for t in moves] or None,
                          noncurrent_version_expiration=[present(noncurrent_days=old, newer_noncurrent_versions=newer)]
                          if old else None,
                          abort_incomplete_multipart_upload=[dict(days_after_initiation=abort)] if abort else None)


def events(config, cf):
    """The notifications in CloudFormation's names (cf) or Terraform's. CloudFormation takes one event an entry, so there an entry
    with more becomes several."""
    result = {}
    if "EventBridgeConfiguration" in config:
        if cf:
            result["EventBridgeConfiguration"] = {"EventBridgeEnabled": True}
        else:
            result["eventbridge"] = True
    for kind, resource, target in (("Queue", "queue", "queue_arn"), ("Topic", "topic", "topic_arn"),
                                   ("LambdaFunction", "lambda_function", "lambda_function_arn")):
        for entry in config.get(kind + "Configurations", []):
            arn = entry[kind + "Arn"]
            # S3 answers "Prefix"/"Suffix"; Terraform has only filter_prefix/filter_suffix, CloudFormation either.
            rules = [dict(Name=r["Name"].lower(), Value=r["Value"])
                     for r in entry.get("Filter", {}).get("Key", {}).get("FilterRules", [])]
            if cf:
                field = "Function" if kind == "LambdaFunction" else kind
                for event in entry["Events"]:
                    item = {field: arn, "Event": event}
                    if rules:
                        item["Filter"] = {"S3Key": {"Rules": rules}}
                    result.setdefault(kind + "Configurations", []).append(item)
            else:
                item = {target: arn, **present(id=entry.get("Id")), "events": entry["Events"]}
                item.update({"filter_" + r["Name"]: r["Value"] for r in rules})
                result.setdefault(resource, []).append(item)
    return result


def replica(rule, cf):
    """One replication rule in CloudFormation's names (cf) or Terraform's. A rule with a part that would be lost is refused."""
    dest = rule["Destination"]
    if set(rule.get("Filter", {})) - {"Prefix"}:
        raise PlanRefused({"replication": "only bucket and folder rules can be exported"})
    if set(rule) - RULE_KEYS or set(dest) - DEST_KEYS or set(rule.get("SourceSelectionCriteria", {})) - {
            "SseKmsEncryptedObjects", "ReplicaModifications"}:
        raise PlanRefused({"replication": "a rule has settings export cannot write, review before exporting"})
    if cf:
        return {("Id" if k == "ID" else k): v for k, v in rule.items()}
    target = present(bucket=dest["Bucket"], account=dest.get("Account"), storage_class=dest.get("StorageClass"))
    if translation := dest.get("AccessControlTranslation"):
        target["access_control_translation"] = [dict(owner=translation["Owner"])]
    if encryption := dest.get("EncryptionConfiguration"):
        target["encryption_configuration"] = [dict(replica_kms_key_id=encryption["ReplicaKmsKeyID"])]
    if timing := dest.get("ReplicationTime"):
        target["replication_time"] = [present(status=timing["Status"], time=[dict(minutes=timing["Time"]["Minutes"])]
                                              if timing.get("Time") else None)]
    if metrics := dest.get("Metrics"):
        target["metrics"] = [present(status=metrics["Status"],
                                     event_threshold=[dict(minutes=metrics["EventThreshold"]["Minutes"])]
                                     if metrics.get("EventThreshold") else None)]
    item = present(id=rule.get("ID"), status=rule["Status"], priority=rule.get("Priority"),
                   destination=[target], prefix=rule.get("Prefix"))
    if "Filter" in rule:
        item["filter"] = [dict(prefix=rule["Filter"].get("Prefix", ""))]
    if deletes := rule.get("DeleteMarkerReplication"):
        item["delete_marker_replication"] = [dict(status=deletes["Status"])]
    if existing := rule.get("ExistingObjectReplication"):
        item["existing_object_replication"] = [dict(status=existing["Status"])]
    criteria = rule.get("SourceSelectionCriteria", {})
    selection = present(sse_kms_encrypted_objects=[dict(status=criteria["SseKmsEncryptedObjects"]["Status"])]
                        if criteria.get("SseKmsEncryptedObjects") else None,
                        replica_modifications=[dict(status=criteria["ReplicaModifications"]["Status"])]
                        if criteria.get("ReplicaModifications") else None)
    if selection:
        item["source_selection_criteria"] = [selection]
    return item


def cloudformation(name, region, data):
    """The bucket as a CloudFormation template, as a dict. Deleting the stack keeps the bucket and its policy."""
    enc = data["encryption"]
    default = present(SSEAlgorithm=enc["algorithm"], KMSMasterKeyID=enc["kms_key"])
    props = dict(BucketName=name, Tags=[dict(Key=k, Value=v) for k, v in sorted(data["tags"].items())],
                 PublicAccessBlockConfiguration=data["public_access_block"],
                 OwnershipControls=dict(Rules=[dict(ObjectOwnership=data["object_ownership"])]),
                 VersioningConfiguration=dict(Status=data["versioning"]),
                 BucketEncryption=dict(ServerSideEncryptionConfiguration=[
                     present(ServerSideEncryptionByDefault=default, BucketKeyEnabled=data.get("bucket_key"))]))
    if data["lifecycle"]:
        props["LifecycleConfiguration"] = dict(Rules=list(lifecycle(data, True)))
    if log := data.get("logging"):
        props["LoggingConfiguration"] = dict(DestinationBucketName=log["bucket"], LogFilePrefix=log["prefix"])
    if lock := data.get("object_lock"):
        props["ObjectLockEnabled"] = True
        retention = present(Mode=lock["mode"], Days=lock["days"], Years=lock.get("years"))
        props["ObjectLockConfiguration"] = present(ObjectLockEnabled="Enabled",
                                                   Rule=dict(DefaultRetention=retention) if retention else None)
    if cors := data.get("cors"):
        props["CorsConfiguration"] = dict(CorsRules=[
            present(Id=r.get("ID"), AllowedMethods=r["AllowedMethods"], AllowedOrigins=r["AllowedOrigins"],
                    AllowedHeaders=r.get("AllowedHeaders"), ExposedHeaders=r.get("ExposeHeaders"),
                    MaxAge=r.get("MaxAgeSeconds")) for r in cors])
    if config := data.get("notifications"):
        props["NotificationConfiguration"] = events(config, True)
    if rep := data.get("replication"):
        props["ReplicationConfiguration"] = dict(Role=rep["Role"], Rules=[replica(r, True) for r in rep["Rules"]])
    resources = {"Bucket": dict(Type="AWS::S3::Bucket", Properties=props)}
    if data["policy"]:
        resources["Policy"] = dict(Type="AWS::S3::BucketPolicy",
                                   Properties=dict(Bucket={"Ref": "Bucket"}, PolicyDocument=data["policy"]))
    for resource in resources.values():
        resource.update(DeletionPolicy="Retain", UpdateReplacePolicy="Retain")
    return dict(AWSTemplateFormatVersion="2010-09-09", Description=f"{region}. {NOTE}", Resources=resources)


def terraform(name, region, data):
    """The bucket as Terraform's JSON, as a dict, with import blocks so that Terraform takes over the bucket that is there."""
    resources = {}
    imports = []

    def add(suffix="", **fields):
        kind = "aws_s3_bucket" + suffix
        resources[kind] = {"this": {"bucket": name, **fields}}
        imports.append({"to": kind + ".this", "id": name})

    add(tags=data["tags"], lifecycle={"prevent_destroy": True})
    add("_public_access_block", **{v: data["public_access_block"][k] for k, v in BLOCK.items()})
    add("_ownership_controls", rule=[dict(object_ownership=data["object_ownership"])])
    add("_versioning", versioning_configuration=[dict(status=data["versioning"])])
    enc = data["encryption"]
    default = present(sse_algorithm=enc["algorithm"], kms_master_key_id=enc["kms_key"])
    add("_server_side_encryption_configuration", rule=[
        present(apply_server_side_encryption_by_default=[default], bucket_key_enabled=data.get("bucket_key"))])
    if data["policy"]:
        add("_policy", policy=json.dumps(data["policy"], sort_keys=True))
    if data["lifecycle"]:
        add("_lifecycle_configuration", rule=list(lifecycle(data, False)))
    if log := data.get("logging"):
        add("_logging", target_bucket=log["bucket"], target_prefix=log["prefix"])
    if lock := data.get("object_lock"):
        retention = present(mode=lock["mode"], days=lock["days"], years=lock.get("years"))
        add("_object_lock_configuration", **present(object_lock_enabled="Enabled",
            rule=[dict(default_retention=[retention])] if retention else None))
    if cors := data.get("cors"):
        add("_cors_configuration", cors_rule=[
            present(id=r.get("ID"), allowed_methods=r["AllowedMethods"], allowed_origins=r["AllowedOrigins"],
                    allowed_headers=r.get("AllowedHeaders"), expose_headers=r.get("ExposeHeaders"),
                    max_age_seconds=r.get("MaxAgeSeconds")) for r in cors])
    if config := data.get("notifications"):
        add("_notification", **events(config, False))
    if rep := data.get("replication"):
        add("_replication_configuration", role=rep["Role"], rule=[replica(r, False) for r in rep["Rules"]])
    return {"//": NOTE, "provider": {"aws": {"region": region}}, "resource": resources, "import": imports}


def render(name, region, data, fmt):
    """One bucket's file as text, in the format asked for. Refused when a setting every managed bucket has is missing."""
    check_name(name)
    required = ("object_ownership", "versioning", "policy")
    if (not data.get("tags", {}).get(TAG_MANAGED_BY) or "lifecycle" not in data
            or not all(data.get(k) for k in required) or not data.get("encryption", {}).get("algorithm")
            or not BLOCK.keys() <= (data.get("public_access_block") or {}).keys()):
        raise PlanRefused({"bucket": "export needs a complete managed bucket configuration"})
    cf = fmt == "cloudformation"
    doc = (cloudformation if cf else terraform)(name, region, data)
    text = json.dumps(doc, indent=2, sort_keys=True)
    # HCL JSON strings are templates, including embedded policy JSON.
    if not cf:
        text = text.replace("${", "$${").replace("%{", "%%{")
    return text + "\n"


def gone(e):
    """S3 says the bucket does not exist (it was removed after the list was read)."""
    return "NoSuchBucket" in (error_code(e), error_code(e.__cause__))


def named(e, name):
    """The refusal with the bucket it is about, so one bucket in a long --all list can be found."""
    return PlanRefused({f"{field} ({name})": words for field, words in e.problems.items()})


def say_left_out(text, words):
    """The document with who was left out in its opening lines, where neither format reads it as a setting. CloudFormation
    allows a Description only 1,024 bytes, so there it is the Metadata, which stands before the resources."""
    doc = json.loads(text)
    if "//" in doc:
        doc["//"] += " " + words
    else:
        doc["Metadata"] = {"LeftOut": words}
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def modules(args, aws, settings, account):
    """({bucket: document}, what to say about the buckets --all left out, or "")."""
    if args.plan_file:
        plan = Plan.read(args.plan_file)
        return {plan.bucket: render(plan.bucket, plan.region, plan.expected, args.format)}, ""
    if not args.all:
        return {args.bucket: render(args.bucket, *read(aws, settings, account, args.bucket), args.format)}, ""
    result, left = {}, []
    for name in sorted(b["name"] for b in list_buckets(aws.s3(settings.default_region))):
        try:
            check_name(name)
        except PlanRefused:
            continue    # an older name S3 still keeps (capitals, underscores): never one this tool made
        try:
            found = read(aws, settings, account, name, for_all=True)
            if found and found[1] is None:
                left.append(name)
            elif found:
                result[name] = render(name, *found, args.format)
        except PlanRefused as e:
            if gone(e):
                continue
            raise named(e, name) from e
        except Exception as e:
            if gone(e):
                continue
            raise
    if not left:
        return result, ""
    words = (LEFT_OUT if result else NOTHING).format(names=", ".join(left))
    return {name: say_left_out(text, words) for name, text in result.items()}, words


def check_out(path):
    """Refused before anything is read: export never overwrites, and needs the folder it writes into."""
    root = Path(path)
    if os.path.lexists(root):
        raise PlanRefused({"out": OUT_TAKEN})
    if not root.parent.is_dir():
        raise FileNotFoundError(errno.ENOENT, "no such folder", str(root))
    return root


def write_new(dest, content):
    """Write a file only its owner can read. Fails when there is one of that name."""
    with open(dest, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        stream.write(content)


def save(path, documents, fmt, multiple):
    """All or nothing: written under a hidden name beside --out, then moved into place, so a run that fails part
    way leaves nothing behind and the same --out can be used again."""
    root = check_out(path)
    filename = "template.json" if fmt == "cloudformation" else "main.tf.json"
    stage = Path(tempfile.mkdtemp(prefix=f".{root.name}.", suffix=".partial", dir=root.parent))   # mode 0700
    try:
        if multiple:
            for name, content in documents.items():
                check_name(name)    # one folder per bucket, never a path outside --out
                (stage / name).mkdir(mode=0o700)
                write_new(stage / name / filename, content)
            if os.path.lexists(root):
                raise PlanRefused({"out": OUT_TAKEN})
            os.rename(stage, root)
        else:
            (content,) = documents.values()
            write_new(stage / filename, content)
            try:
                os.link(stage / filename, root)     # fails, never replaces, when --out appeared meanwhile
            except FileExistsError as e:
                raise PlanRefused({"out": OUT_TAKEN}) from e
            except OSError:
                write_new(root, content)            # a file system without hard links: still never replaces
    finally:
        shutil.rmtree(stage, ignore_errors=True)
