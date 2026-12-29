"""Coverage gaps found by the offline review: refusals and dry
runs of S1 (grants), S2 (transitions), S3 (notifications) and E4 (backups) through the command line and the
console service, and the refusals every bucket form and plan share. Offline: every client is stubbed."""

import io
import json

import pytest

import test_backups as BK
import test_events as EV
import test_grants as GR
from conftest import ACCOUNT, FakeAws, owner
from tidewater_s3 import cli
from tidewater_s3.recipe import BucketRequest, PlanRefused, build_plan
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import ACTIONS, BucketsTool
from tidewater_toolkit.serve import Person

PERSON = Person("pat")
BUCKET_FORMS = ("notify", "cors", "replicate", "tiering", "inventory", "limit", "backup", "grant", "change")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    import os
    for k in list(os.environ):
        if k.startswith(("TW_S3_", "BUCKETS_")):
            monkeypatch.delenv(k)


def settings_file(tmp_path, text=""):
    path = tmp_path / "s.toml"
    path.write_text(f'state_dir = "{tmp_path}/state"\n' + text)
    return str(path)


def no_writes(stubber):
    """Only reads are ever stubbed here, so a write would have failed the test; and every read was used."""
    stubber.assert_no_pending_responses()


# ------------------------------------------------------------ every bucket form and plan

@pytest.mark.parametrize("form", BUCKET_FORMS)
def test_every_bucket_form_names_its_bucket_and_refuses_without_one(tmp_path, form):
    tool = BucketsTool(Settings(), FakeAws(), State(tmp_path / "state"))
    made = tool.form(f"s3_bucket_{form}", {"bucket": "example-bucket"}, PERSON)
    assert "example-bucket" in made["title"] and made["submit"]["plan"]["bucket"] == "example-bucket"
    with pytest.raises(PlanRefused) as e:
        tool.form(f"s3_bucket_{form}", {}, PERSON)
    assert "bucket" in e.value.problems


# tables: new and analytics name no bucket (tests/test_tables.py checks the others ask for one).
@pytest.mark.parametrize("action", [a for a in ACTIONS if a not in ("create", "lens", "tables")])
def test_every_plan_but_create_refuses_without_a_bucket_before_aws(tmp_path, action):
    aws = FakeAws()
    tool = BucketsTool(Settings(), aws, State(tmp_path / "state"))
    with pytest.raises(PlanRefused) as e:
        tool.plan({"type": "s3_bucket", "action": action, "fields": {}}, PERSON)
    assert "bucket" in e.value.problems
    aws.stub().assert_no_pending_responses()


def test_the_free_report_plan_needs_a_log_bucket_before_aws(tmp_path):
    aws = FakeAws()
    tool = BucketsTool(Settings(), aws, State(tmp_path / "state"))
    with pytest.raises(PlanRefused) as e:
        tool.plan({"type": "s3_bucket", "action": "lens", "on": True}, PERSON)
    assert "destination" in e.value.problems
    aws.stub().assert_no_pending_responses()


@pytest.mark.parametrize("body,field", [({"type": "ec2_instance"}, "type"), ({"action": "rename"}, "action"),
                                         ({"action": "change", "bucket": "b", "fields": "x"}, "fields")])
def test_other_requests_refused(tmp_path, body, field):
    tool = BucketsTool(Settings(), FakeAws(), State(tmp_path / "state"))
    with pytest.raises(PlanRefused) as e:
        tool.plan(body, PERSON)
    assert field in e.value.problems


# ------------------------------------------------------------ S1 access grants

def test_s1_cli_grant_dry_run_changes_nothing(aws, tmp_path):
    base = GR.recipe()
    GR.read(aws, base, base)
    out = io.StringIO()
    path = settings_file(tmp_path, f'kms_keys = {{ "us-east-1" = "{GR.KEY}" }}\n')
    assert cli.main(["grant", base.bucket, GR.ROLE, "read", "--folder", "data/in", "--details", "--settings", path],
                    aws=aws, out=out) == 0
    text = out.getvalue()
    assert text.startswith(f"Grant {base.bucket}") and "PutBucketPolicy" in text and "Dry run" in text
    no_writes(aws.stub())


def test_s1_cli_refuses_another_account_not_in_the_settings(aws, tmp_path):
    base = GR.recipe()
    GR.read(aws, base, base)
    out = io.StringIO()
    path = settings_file(tmp_path, f'kms_keys = {{ "us-east-1" = "{GR.KEY}" }}\n')
    code = cli.main(["grant", base.bucket, GR.OTHER, "read", "--apply", "--json", "--settings", path],
                    aws=aws, out=out, err=io.StringIO())
    assert code == 1 and json.loads(out.getvalue())["error"] == "refused"
    no_writes(aws.stub())


def test_s1_cli_refuses_a_bad_principal_before_aws(aws):
    code = cli.main(["grant", "example-bucket", "*", "read", "--apply"], aws=aws, out=io.StringIO(),
                    err=io.StringIO())
    assert code == 1
    aws.stub().assert_no_pending_responses()


def test_s1_console_grant_form_and_plans(aws, tmp_path):
    base = GR.recipe()
    tool = BucketsTool(GR.S, aws, State(tmp_path / "state"))
    form = tool.form("s3_bucket_grant", {"bucket": base.bucket}, PERSON)
    assert [f["key"] for f in form["fields"]] == ["principal", "mode", "folder", "other_levels"]
    GR.read(aws, base, base)
    doc = tool.plan({"type": "s3_bucket", "action": "grant", "bucket": base.bucket,
                     "fields": {"principal": GR.ROLE, "mode": "write"}}, PERSON)
    assert "PutBucketPolicy" in json.dumps(doc)
    GR.read(aws, base, base)
    with pytest.raises(PlanRefused):
        tool.plan({"type": "s3_bucket", "action": "grant", "bucket": base.bucket,
                   "fields": {"principal": GR.OTHER, "mode": "read"}}, PERSON)
    GR.read(aws, base, base)
    with pytest.raises(PlanRefused, match="no matching grant"):  # nothing granted, nothing to take away
        tool.plan({"type": "s3_bucket", "action": "revoke", "bucket": base.bucket,
                   "fields": {"principal": GR.ROLE, "mode": "write"}}, PERSON)
    no_writes(aws.stub())


# ------------------------------------------------------------ S2 storage class transitions

@pytest.mark.parametrize("spec", ["STANDARD_IA:29", "other", "*=ia"])
def test_s2_cli_refuses_a_bad_transition(spec):
    from test_b2 import at, made, run
    from conftest import stub_describe
    plan = made()
    aws = FakeAws()
    at(aws.stub(), plan)
    stub_describe(aws.stub(), plan)
    code, out, _ = run(["change", plan.bucket, "--transition", spec, "--apply", "--json"], aws=aws)
    assert code == 1 and json.loads(out)["error"] == "refused"


# ------------------------------------------------------------ S3 event notifications

def managed(aws):
    """The two reads before a notification target is checked: where the bucket is, and its tags."""
    aws.stub().add_response("get_bucket_location", {}, owner(EV.BASE))
    aws.stub().add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v}
                            for k, v in EV.BASE.expected["tags"].items()]}, owner(EV.BASE))


def test_s3_cli_refuses_a_target_in_another_account(aws):
    managed(aws)
    target = EV.TARGETS["sqs"].replace(ACCOUNT, "9" * 12)
    out = io.StringIO()
    code = cli.main(["notify", EV.BUCKET, "created", target, "--apply", "--json"], aws=aws, out=out,
                    err=io.StringIO())
    assert code == 1 and json.loads(out.getvalue())["error"] == "refused"
    no_writes(aws.stub())


def test_s3_cli_dry_run_changes_nothing(aws):
    EV.read(aws, old={})
    out = io.StringIO()
    assert cli.main(["notify", EV.BUCKET, "created", EV.TARGETS["sqs"]], aws=aws, out=out) == 0
    assert "Dry run" in out.getvalue()
    no_writes(aws.stub())


def test_s3_console_notify_form_and_plan(aws, tmp_path):
    tool = BucketsTool(EV.S, aws, State(tmp_path / "state"))
    form = tool.form("s3_bucket_notify", {"bucket": EV.BUCKET}, PERSON)
    assert [f["key"] for f in form["fields"]] == ["event", "folder", "target"]
    EV.read(aws, old={})
    doc = tool.plan({"type": "s3_bucket", "action": "notify", "bucket": EV.BUCKET,
                     "fields": {"event": "created", "target": EV.TARGETS["sqs"]}}, PERSON)
    assert "PutBucketNotificationConfiguration" in json.dumps(doc)
    with pytest.raises(PlanRefused):       # before AWS is asked anything
        tool.plan({"type": "s3_bucket", "action": "notify", "bucket": EV.BUCKET,
                   "fields": {"event": "created", "target": "*"}}, PERSON)
    no_writes(aws.stub())


# ------------------------------------------------------------ E4 backups

def test_e4_cli_refuses_without_the_backup_role(aws, tmp_path):
    BK.bucket(aws)
    out = io.StringIO()
    code = cli.main(["backup", BK.BUCKET, "daily", "--apply", "--json", "--settings", settings_file(tmp_path)],
                    aws=aws, out=out, err=io.StringIO())
    assert code == 1 and "backup_role_arn" in out.getvalue()


def test_e4_console_backup_form_and_plan_with_its_cost(aws, tmp_path):
    tool = BucketsTool(BK.S, aws, State(tmp_path / "state"))
    form = tool.form("s3_bucket_backup", {"bucket": BK.BUCKET}, PERSON)
    assert [f["key"] for f in form["fields"]] == ["schedule", "days"]
    BK.bucket(aws)
    BK.existing(aws, None)
    doc = tool.plan({"type": "s3_bucket", "action": "backup", "bucket": BK.BUCKET,
                     "fields": {"schedule": "weekly", "days": "60"}}, PERSON)
    assert "CreateBackupPlan" in json.dumps(doc)
    BK.bucket(aws)
    with pytest.raises(PlanRefused):
        tool.plan({"type": "s3_bucket", "action": "backup", "bucket": BK.BUCKET,
                   "fields": {"schedule": "hourly"}}, PERSON)
