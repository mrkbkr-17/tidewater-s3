"""Partial failure replay: live run 4's bug shape, a call that
fails half-way after an earlier call made something (GuardDuty's plan made, then the tag write refused), replayed on
every apply that makes more than one call, at every call after the first, with stand-in AWS (sample mode's made-up
account behind a wrapper that fails the chosen write). For each: the state is clear (what was made, what failed, what
was never made, in the result and the undo note, and no call after the failed one); the note's undo puts the account
back as it was; and planning again (or applying the same plan again, for a new bucket) finishes the job, ending as a
run that never failed. Offline: boto3 and the network fail the tests."""

from __future__ import annotations

import copy
import io
from collections import Counter
import json
import re
import shlex
import shutil
import socket
from datetime import datetime, timezone

import pytest

import tidewater_s3.cli as cli
from tidewater_s3 import undo as UNDO
from tidewater_s3.plan import ACTIONS
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import ACCOUNT, Sample, SampleAws, SampleError
from tidewater_s3.settings import Settings
from tidewater_s3.step_names import step_start
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
PERSON = Person("someone", "admin")
WRITES = ("put_", "create_", "delete_", "update_", "revoke_", "retire_", "start_", "tag_", "untag_")
ROLE = f"arn:aws:iam::{ACCOUNT}:role/made-up-reader"
SUPPORT = "prod-support-attachments-111122223333-eu-west-1"
CHEN, CRM, LEDGER, CAMPAIGNS = ("chen-li-dev-use1-a9r4", "crm-prod-use1-k3x9", "ledger-prod-use1-f2a8",
                                "campaigns-qa-use1-m4q1")
NEW = {"owner": "sales", "scope": "project", "project": "exports", "environment": "dev", "sensitivity": "internal",
       "retention": "90", "region": "us-east-1", "code": "t3st"}
LAKE = {"do": "new", "name": "web-lake", "region": "us-east-1", "owner": "web", "environment": "dev",
        "namespaces": "a, b", "file_removal": "on"}
# What the world holds that an apply can change (the made-up account's own records).
PARTS = ("buckets", "backup_plans", "grants", "key_policies", "jobs", "scans", "access_points", "table_buckets",
         "catalogs", "lens_configs")


class Faulty(SampleAws):
    """The made-up AWS with a recorder; fail = (n, code): the n-th write (1-based) is refused with code."""

    def __init__(self, inner: SampleAws) -> None:
        super().__init__(inner.world, inner.members)
        self.seen: list[tuple[str, str]] = []
        self.fail: tuple[int, str] | None = None

    def client(self, service, region):
        real, me = super().client(service, region), self

        class Watched:
            def __getattr__(self, name):
                fn = getattr(real, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    if name.startswith(WRITES):
                        me.seen.append((service, name))
                        if me.fail and me.fail[0] == len(me.writes()):
                            raise SampleError(me.fail[1], "made-up refusal")
                    return fn(*a, **k)
                return call
        return Watched()

    def writes(self) -> list[str]:
        return [m for _, m in self.seen if m.startswith(WRITES)]


# ------------------------------------------------------------ the applies that make more than one call

def _apply_first(body):
    def setup(tool):
        doc = tool.plan({"type": "s3_bucket", **body}, PERSON)
        assert tool.apply({"plan": doc["plan"], "confirm": doc["confirm_name"]}, PERSON)["status"] == "done"
    return setup


def _drift(tool):
    """A hand-made drift for the repair plan to put back: encryption gone, versioning suspended."""
    config = tool.aws.world.buckets[CHEN]["config"]
    config.pop("encryption")
    config["versioning"] = {"Status": "Suspended"}


GRANT = {"action": "grant", "bucket": LEDGER, "fields": {"principal": ROLE, "mode": "read"}}
POINT = {"action": "access-point", "bucket": CHEN, "fields": {"do": "add", "point": "team", "folder": "reports/2026/",
                                                               "mode": "read"}}
SCAN = {"action": "scan", "bucket": CAMPAIGNS, "fields": {"choice": "on"}}

# id: (setup before the plan, the plan's body, its calls in order)
CASES = {
    "create": (None, {"action": "create", "fields": NEW},
               ["CreateBucket", "PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketEncryption",
                "PutBucketVersioning", "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketTagging",
                "PutBucketLogging"]),
    "create-directory": (None, {"action": "create", "fields": {**NEW, "kind": "express", "zone": "use1-az4"}},
                         ["CreateBucket", "PutBucketPolicy", "PutBucketEncryption", "PutBucketLifecycleConfiguration"]),
    "adopt": (None, {"action": "adopt", "bucket": "old-website-backup-2019",
                     "fields": {"owner": "chen-li", "environment": "prod", "sensitivity": "internal", "retention": "90"}},
              ["PutPublicAccessBlock", "PutBucketOwnershipControls", "PutBucketEncryption", "PutBucketVersioning",
               "PutBucketLifecycleConfiguration", "PutBucketPolicy", "PutBucketTagging", "PutBucketLogging"]),
    "stop-managing": (None, {"action": "stop-managing", "bucket": CAMPAIGNS}, ["PutBucketTagging"]),
    "fix": (_drift, {"action": "fix", "bucket": CHEN}, ["PutBucketEncryption", "PutBucketVersioning"]),
    "change": (None, {"action": "change", "bucket": CRM, "fields": {"description": "Made-up", "retention": "60"}},
               ["PutBucketTagging", "PutBucketLifecycleConfiguration"]),
    "change-sensitivity": (None, {"action": "change", "bucket": CHEN, "fields": {"sensitivity": "confidential"}},
                           ["PutBucketTagging", "PutBucketEncryption"]),
    "storage": (None, {"action": "storage", "bucket": CRM, "fields": {"storage": "GLACIER:90"}},
                ["PutBucketTagging", "PutBucketLifecycleConfiguration"]),
    "grant": (None, GRANT, ["PutBucketTagging", "CreateGrant", "PutBucketPolicy"]),
    "revoke": (_apply_first(GRANT), {**GRANT, "action": "revoke"}, ["PutBucketPolicy", "RevokeGrant", "PutBucketTagging"]),
    "backup-on": (None, {"action": "backup", "bucket": CAMPAIGNS, "fields": {"schedule": "weekly"}},
                  ["CreateBackupPlan", "CreateBackupSelection"]),
    "backup-off": (None, {"action": "backup", "bucket": LEDGER, "fields": {"schedule": "off"}},
                   ["DeleteBackupSelection", "DeleteBackupPlan"]),
    "replicate": (None, {"action": "replicate", "bucket": CHEN, "fields": {"destination": SUPPORT, "existing": True}},
                  ["PutBucketReplication", "CreateJob"]),
    "empty": (None, {"action": "empty", "bucket": CHEN}, ["PutBucketLifecycleConfiguration", "PutBucketTagging"]),
    "lock": (None, {"action": "lock", "bucket": CHEN, "fields": {"object_lock": "governance", "lock_days": "5"}},
             ["PutObjectLockConfiguration", "PutBucketTagging"]),
    "access-point-add": (None, POINT, ["CreateAccessPoint", "PutAccessPointPolicy", "PutBucketTagging",
                                       "PutBucketPolicy"]),
    "access-point-remove": (_apply_first(POINT), {"action": "access-point", "bucket": CHEN,
                                                  "fields": {"do": "remove", "point": "chen-li-dev-team"}},
                            ["DeleteAccessPoint", "PutBucketPolicy", "PutBucketTagging"]),
    "network-only": (None, {"action": "network", "bucket": CRM,
                            "fields": {"choice": "only", "kind": "vpce", "ids": "vpce-0a1b2c3d4e5f60718"}},
                     ["PutBucketTagging", "PutBucketPolicy"]),
    "network-any": (None, {"action": "network", "bucket": LEDGER, "fields": {"choice": "any"}},
                    ["PutBucketPolicy", "PutBucketTagging"]),
    "scan-on": (None, SCAN, ["CreateMalwareProtectionPlan", "PutBucketTagging"]),
    "scan-off": (_apply_first(SCAN), {**SCAN, "fields": {"choice": "off"}},
                 ["DeleteMalwareProtectionPlan", "PutBucketTagging"]),
    "tables-new": (None, {"action": "tables", "fields": {**LAKE, "sensitivity": "internal"}},
                   ["CreateTableBucket", "PutTableBucketMaintenanceConfiguration", "CreateNamespace", "CreateNamespace"]),
    "tables-new-kms": (None, {"action": "tables", "fields": {**LAKE, "sensitivity": "confidential", "namespaces": "a"}},
                       ["PutKeyPolicy", "CreateTableBucket", "PutTableBucketMaintenanceConfiguration",
                        "CreateNamespace"]),
}
# Applies of one call: nothing can be left half-way.
ONE_CALL = {"notify", "cors", "tiering", "inventory", "limit", "metrics", "lens", "delete"}
STEPS = [pytest.param(case, k, id=f"{case}-fails-at-call-{k}")
         for case, (_s, _b, ops) in CASES.items() for k in range(2, len(ops) + 1)]


@pytest.fixture
def no_aws(monkeypatch):
    import boto3

    def refused(*a, **k):
        raise AssertionError("reached for AWS or the network")
    monkeypatch.setattr(boto3, "Session", refused)
    monkeypatch.setattr(boto3, "client", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


def _sample(folder):
    sm = Sample(Settings(token_file=str(folder / "console.token"), tag_rules_file=str(folder / "tags.toml"),
                         state_dir=str(folder / "state")), now=lambda: NOW, folder=folder / "state")
    shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)   # the sample's own seeding notes
    return sm


@pytest.fixture
def made(no_aws, tmp_path, monkeypatch):
    """A fresh made-up account per call: (sample, faulty aws, the service's tool)."""
    samples = []

    def make(name="a"):
        folder = tmp_path / name
        folder.mkdir()
        sm = _sample(folder)
        samples.append(sm)
        aws = Faulty(sm.aws)
        monkeypatch.setattr(cli.LAST_GOOD, "load", lambda path=None, **k: (sm.settings, "", []))
        return sm, aws, BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp())
    yield make
    for sm in samples:
        sm.close()


def plan(tool, body):
    return tool.plan({"type": "s3_bucket", **body}, PERSON)


def apply(tool, doc):
    answer = tool.apply({"plan": doc["plan"], "confirm": doc.get("confirm_name")}, PERSON)
    if doc["plan"].get("action", "create") == "create" and (bucket := tool.aws.world.buckets.get(doc["bucket"])):
        bucket["created"] = datetime.now(timezone.utc)      # the undo notes have the real clock's time, and are compared with it
    return answer


def world(sm):
    """The made-up account's records; a tag set by its tags, as S3 keeps no order."""
    w = copy.deepcopy({k: getattr(sm.aws.world, k) for k in PARTS})
    for b in w["buckets"].values():
        b.pop("created", None)
        tagging = (b.get("config") or {}).get("tagging")
        if isinstance(tagging, dict) and isinstance(tagging.get("TagSet"), list):
            tagging["TagSet"] = {t["Key"]: t["Value"] for t in tagging["TagSet"]}
    return w


def notes(sm):
    return sorted(UNDO.folder_for(sm.settings.state_dir).glob("*.json"))


def failed_half_way(make, case, k):
    """The case's plan, its k-th call refused as AWS refused live run 4's tag write. Returns what a test needs."""
    setup, body, ops = CASES[case]
    sm, aws, tool = make()
    if setup:
        setup(tool)
        shutil.rmtree(UNDO.folder_for(sm.settings.state_dir), ignore_errors=True)   # the setup's own notes
    before = world(sm)
    doc = plan(tool, body)
    assert [c["operation"] for c in doc["plan"]["calls"]] == ops
    aws.seen.clear()
    aws.fail = (k, "AccessDenied")
    answer = apply(tool, doc)
    aws.fail = None
    return sm, aws, tool, before, doc, answer


def finished(make, case):
    """The world after the same plan applied with nothing failing."""
    setup, body, _ops = CASES[case]
    sm, _aws, tool = make("clean")
    if setup:
        setup(tool)
    assert apply(tool, plan(tool, body))["status"] == "done"
    return world(sm)


def differences(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for key in sorted(set(a) | set(b), key=str):
            if key not in a or key not in b:
                out.append(f"{path}/{key}: {'added' if key not in a else 'gone'}")
            else:
                out += differences(a[key], b[key], f"{path}/{key}")
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, f"{path}[{i}]")]
    return [] if a == b else [f"{path}: {str(a)[:120]} -> {str(b)[:120]}"]


def test_every_apply_of_more_than_one_call_is_replayed():
    covered = {CASES[c][1]["action"] for c in CASES}
    assert covered | ONE_CALL == set(ACTIONS) and not covered & ONE_CALL


# ------------------------------------------------------------ a clear state

@pytest.mark.parametrize("case, k", STEPS)
def test_a_call_failing_half_way_leaves_a_clear_state(made, case, k):
    sm, aws, _tool, _before, doc, answer = failed_half_way(made, case, k)
    ops = CASES[case][2]
    result = answer["result"]
    assert answer["status"] == "failed", result["message"]
    assert len(aws.writes()) == k                               # nothing after the refused call
    assert [c["operation"] for c in result["calls"]] == ops[:k]
    assert [c["ok"] for c in result["calls"]] == [True] * (k - 1) + [False]
    assert (result.get("not_made") or []) == ops[k:]
    assert result["message"].startswith(f"{step_start(ops[k - 1])} failed") or "the one-time copy did not start" in result["message"]
    [path] = notes(sm)
    note = json.loads(path.read_text())
    assert "missing a permission" in result["message"] and "AccessDenied" not in result["message"]
    assert note["status"] == "failed" and note["message"] == result["message"] and note["finished"]
    assert [c["operation"] for c in note["calls"]] == ops
    assert [c["made"] for c in note["calls"]] == ["yes"] * (k - 1) + ["failed"] + ["no"] * (len(ops) - k)
    assert note["calls"][k - 1]["error"] == "AccessDenied"
    assert note["plan_checksum"] == doc["plan"]["checksum"]
    assert note["undo"] and note["undo"] != ["Nothing was changed, so there is nothing to undo."]
    page = _tool.page("overview", {}, PERSON)       # the pages still draw, the failure on record
    assert page


# ------------------------------------------------------------ the undo in the note works

def _runnable(line, bucket):
    """The tw-s3 command an undo line gives, as arguments (the name typed back where the line says so)."""
    found = re.search(r"tw-s3 (.+?)(?: \(|\.$|\. )", line)
    if not found or "--apply" not in found.group(1) and "typed back" not in line:
        return None
    argv = shlex.split(found.group(1))
    if "--apply" not in argv:      # tw-s3 delete applies with the name typed back
        argv += ["--confirm", bucket]
    return argv


def run(argv, aws):
    out = io.StringIO()
    code = cli.main(argv, aws=aws, out=out, err=out, inp=io.StringIO(""))
    return code, out.getvalue()


# Undo lines that are a plan to review rather than one command: the note keeps what that plan needs.
PLAN_BACK = {"adopt", "stop-managing", "fix", "change", "change-sensitivity", "storage", "network-any", "backup-off", "scan-off"}
NO_UNDO = {"lock"}     # object lock can never be turned off: the note says so


@pytest.mark.parametrize("case, k", STEPS)
def test_the_notes_undo_puts_the_account_back(made, case, k):
    sm, aws, _tool, before, doc, _answer = failed_half_way(made, case, k)
    [path] = notes(sm)
    note = json.loads(path.read_text())
    if case in NO_UNDO:
        assert "cannot be turned off again" in note["undo"][0]
        return
    if case in PLAN_BACK:
        assert note["before"] == doc["plan"]["before"] and note["before"]
        assert note["plan"]["checksum"] == doc["plan"]["checksum"]
        return
    argv = _runnable(note["undo"][0], doc["bucket"])
    assert argv, note["undo"]
    code, text = run(argv, aws)
    left = differences(before, world(sm))
    if case == "tables-new-kms":
        # The key policy statement stays (other table buckets of the region may need it), and the note says so.
        assert "keeps its statement for S3 Tables maintenance" in note["undo"][1]
        assert left == ["/key_policies/us-east-1: added"] or left[0].startswith("/key_policies/us-east-1:"), left
        if k == 2:      # CreateTableBucket itself was refused: there is no table bucket to delete
            assert code != 0 and "there is no table bucket web-lake" in text
            return
        left = []
    assert code == 0, text
    assert left == []


# ------------------------------------------------------------ planning again finishes

@pytest.mark.parametrize("case, k", STEPS)
def test_planning_again_finishes_as_if_nothing_had_failed(made, case, k):
    sm, aws, tool, _before, doc, _answer = failed_half_way(made, case, k)
    body = CASES[case][1]
    if body["action"] == "create":
        again = doc     # the same plan: its note says the bucket was made, so the service finishes it
    else:
        if body["action"] == "adopt" and k == len(CASES[case][2]):
            body = {"action": "fix", "bucket": body["bucket"]}   # tags written: the bucket is managed, repaired
        again = plan(tool, body)
        assert again["status"] == "planned"
        # What was made is not made again: a create or delete already done is left out of the new plan.
        planned = Counter(c["operation"] for c in doc["plan"]["calls"])
        done = Counter(op for op in CASES[case][2][:k - 1] if op.startswith(("Create", "Delete")))
        now = Counter(c["operation"] for c in again["plan"]["calls"])
        assert all(now[op] <= planned[op] - n for op, n in done.items()), (done, now)
    aws.seen.clear()
    answer = apply(tool, again)
    assert answer["status"] == "done", answer["result"]["message"]
    assert differences(finished(made, case), world(sm)) == []


@pytest.mark.parametrize("case, k", STEPS)
def test_the_old_plan_applied_again_changes_nothing_or_finishes(made, case, k):
    sm, aws, tool, _before, doc, _answer = failed_half_way(made, case, k)
    aws.seen.clear()
    if CASES[case][1]["action"] == "create":
        assert apply(tool, doc)["status"] == "done"
        return
    with pytest.raises(PlanRefused, match="this plan was already applied.*Nothing was changed"):
        apply(tool, doc)
    assert aws.writes() == []


# ------------------------------------------------------------ the new paths, one by one

def test_a_lock_on_but_not_recorded_is_recorded_only_when_the_same_lock_is_asked(made):
    sm, _aws, tool, _before, _doc, _answer = failed_half_way(made, "lock", 2)
    other = {**CASES["lock"][1], "fields": {"object_lock": "governance", "lock_days": "7"}}
    with pytest.raises(PlanRefused, match="already on .*but not recorded; ask for that same lock"):
        plan(tool, other)
    again = plan(tool, CASES["lock"][1])
    assert [c["operation"] for c in again["plan"]["calls"]] == ["PutBucketTagging"]
    assert "already on" in again["notes"][0] and "only adds the record" in again["notes"][0]
    assert apply(tool, again)["status"] == "done"
    with pytest.raises(PlanRefused, match="already on"):       # recorded now: a lock is never set again
        plan(tool, CASES["lock"][1])


def test_a_lock_turned_on_by_hand_is_still_refused_not_recorded(made):
    sm, _aws, tool, _before, _doc, _answer = failed_half_way(made, "lock", 2)
    for p in notes(sm):          # no note of this tool's lock apply: the lock is someone else's
        p.unlink()
    with pytest.raises(PlanRefused, match="already on .*cannot be set again here"):
        plan(tool, CASES["lock"][1])


def test_a_new_bucket_deleted_by_its_undo_is_made_anew_by_the_same_plan(made):
    sm, aws, tool, _before, doc, _answer = failed_half_way(made, "create", 3)
    code, text = run(["delete", doc["bucket"], "--confirm", doc["bucket"]], aws)
    assert code == 0, text
    assert doc["bucket"] not in sm.aws.world.buckets
    answer = apply(tool, doc)
    assert answer["status"] == "done", answer["result"]["message"]
    assert aws.writes()[-9:][0] == "create_bucket"


def test_delete_trusts_only_a_note_for_this_bucket_account_and_region(made, tmp_path):
    sm, _aws, _tool, _before, doc, _answer = failed_half_way(made, "create", 2)
    folder = UNDO.folder_for(sm.settings.state_dir)
    name, region = doc["bucket"], doc["region"]
    assert UNDO.made_here(folder, name, ACCOUNT, region)
    assert not UNDO.made_here(folder, name, "444455556666", region)
    assert not UNDO.made_here(folder, name, ACCOUNT, "eu-west-1")
    assert not UNDO.made_here(folder, "another-bucket", ACCOUNT, region)
    assert not UNDO.made_here(tmp_path / "nowhere", name, ACCOUNT, region)
    [path] = notes(sm)
    note = json.loads(path.read_text())
    note["calls"][0]["made"] = "failed"          # CreateBucket refused: the bucket is not this tool's
    path.write_text(json.dumps(note))
    assert not UNDO.made_here(folder, name, ACCOUNT, region) and not UNDO.made_bucket(folder, note["plan_checksum"])
    note["calls"][0]["made"] = "yes"
    note["status"] = "done"                      # a finished apply wrote the tags: no evidence needed or taken
    path.write_text(json.dumps(note))
    assert not UNDO.made_here(folder, name, ACCOUNT, region)
    path.write_text("not json")
    assert not UNDO.made_here(folder, name, ACCOUNT, region)


def test_an_unmanaged_bucket_with_no_note_is_still_never_deleted(made):
    _sm, aws, _tool = made()
    code, text = run(["delete", "old-website-backup-2019", "--confirm", "old-website-backup-2019"], aws)
    assert code != 0 and "deletes only buckets it manages" in text


def test_the_command_line_resumes_a_directory_bucket(made, tmp_path):
    sm, aws, tool, _before, doc, _answer = failed_half_way(made, "create-directory", 3)
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(doc["plan"]))
    code, text = run(["apply", str(f)], aws)
    assert code != 0 and "apply again with resume" in text
    code, text = run(["apply", str(f), "--resume"], aws)
    assert code == 0, text
    assert [m for m in aws.writes()][-3:] == ["put_bucket_policy", "put_bucket_encryption",
                                              "put_bucket_lifecycle_configuration"]


def test_resume_never_takes_over_a_directory_bucket_this_plan_did_not_make(made, tmp_path):
    """The same half-made bucket without its undo note: nothing says whose it is."""
    sm, aws, _tool, _before, doc, _answer = failed_half_way(made, "create-directory", 3)
    for path in notes(sm):
        path.unlink()
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(doc["plan"]))
    before = len(aws.writes())
    code, text = run(["apply", str(f), "--resume"], aws)
    assert code != 0 and "No undo note says that this plan made it" in text and len(aws.writes()) == before


def test_stopping_an_emptying_whose_record_failed_says_so(made):
    _sm, _aws, tool, _before, _doc, _answer = failed_half_way(made, "empty", 2)
    stop = plan(tool, {"action": "empty", "bucket": CHEN, "fields": {"stop": True}})
    assert "do not record it" in " ".join(stop["notes"])
    assert apply(tool, stop)["status"] == "done"


def test_removing_a_point_names_how_to_add_it_back_as_it_was(made):
    _sm, _aws, tool, _before, doc, _answer = failed_half_way(made, "access-point-remove", 2)
    assert doc["plan"]["request"]["short"] == "team"
    [path] = notes(_sm)
    assert json.loads(path.read_text())["undo"][0].startswith(
        f"Add the point again with tw-s3 access-point {CHEN} add team --folder reports/2026/ --mode read --apply.")


def test_a_point_whose_record_is_on_but_statement_gone_gets_the_statement_back(made):
    _sm, _aws, tool, _before, _doc, _answer = failed_half_way(made, "access-point-remove", 3)
    again = plan(tool, POINT)
    assert [c["operation"] for c in again["plan"]["calls"]] == ["CreateAccessPoint", "PutAccessPointPolicy",
                                                                "PutBucketPolicy"]
    assert any("lacks their statement" in n for n in again["notes"])
    assert apply(tool, again)["status"] == "done"
