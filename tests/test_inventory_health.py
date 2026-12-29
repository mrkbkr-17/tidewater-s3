"""Inventory reports that do not come, come late or cannot be read, named on the bucket page with what to do and the date of the
last good one, which is kept when the reports are gone or cannot be looked at.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. Moto has no
inventory settings, so those come from the sample there; the reports themselves are files in Moto's log bucket.
"""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase

import pytest

from tidewater_s3 import inventory_health as H
from tidewater_s3.apply import apply_plan
from tidewater_s3.check import CheckStopped, check
from tidewater_s3.cli import _check_text
from tidewater_s3.recipe import BucketRequest, access_log_statement, build_plan
from tidewater_s3.settings import Settings
from tidewater_s3.setup import role_policy
from tidewater_s3.tiering import INVENTORY_ID, inventory_statement, plan_inventory
from tidewater_s3.web import REPORTS_STATUS

from test_page_api import get, service  # noqa: F401  (the fixture: the service over Moto or the sample account)
from test_s3_round_trip import backend, supplement_moto  # noqa: F401  (the fixture: Moto, or the sample with no network)

REGION, NAME, LOG = "us-east-1", "lists-dev-use1-a7f3", "example-log-bucket"
FOLDER = f"inventory/{NAME}/{INVENTORY_ID}/"
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "AWS's own words, never shown"}}


def run_name(days_ago):
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT01-00Z")


def day(days_ago):
    return run_name(days_ago)[:10]


class Account:
    """The service, a managed bucket with a report set, its log bucket, and a clock that stands at NOW."""

    def __init__(self, service, backend, monkeypatch):
        self.service, self.tool, self.world = service, service.tool, backend
        self.tool.s = replace(self.tool.s, access_log_buckets={REGION: LOG})
        self.now = NOW
        self.number = self.tool.aws.account_id()      # Moto has its own
        self.tool.state.clock = lambda: self.now.timestamp()
        plan = build_plan(BucketRequest("ana", "", "dev", "internal", 30, REGION, scope="personal"), self.tool.s, self.number, name=NAME)
        self.s3 = self.tool.aws.s3(REGION)
        self.s3.create_bucket(Bucket=LOG)
        self.allow(True)
        assert apply_plan(plan, self.s3, self.number, sleep=lambda _: None, settings=self.tool.s).status == "done"
        self.raw = None
        if backend is None:
            import boto3
            self.raw = boto3.client("s3", region_name=REGION)
            supplement_moto(monkeypatch, self.number, NAME)

    def allow(self, yes):
        statement = inventory_statement(LOG, self.number, "inventory") if yes else {
            "Sid": "Other", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{self.number}:root"},
            "Action": "s3:ListBucket", "Resource": f"arn:aws:s3:::{LOG}"}
        policy = {"Version": "2012-10-17", "Statement": [statement, access_log_statement(LOG, self.number)]}
        self.s3.put_bucket_policy(Bucket=LOG, Policy=json.dumps(policy))

    def set(self, frequency="daily", **changes):
        config = {"Id": INVENTORY_ID, "IsEnabled": True, "IncludedObjectVersions": "Current",
                  "Schedule": {"Frequency": frequency.capitalize()},
                  "Destination": {"S3BucketDestination": {"AccountId": self.number, "Bucket": f"arn:aws:s3:::{LOG}", "Format": "CSV",
                                                          "Prefix": "inventory", "Encryption": {"SSES3": {}}}}, **changes}
        self.s3.put_bucket_inventory_configuration(Bucket=NAME, Id=config["Id"], InventoryConfiguration=config)

    def put(self, key, body):
        if self.raw:
            self.raw.put_object(Bucket=LOG, Key=key, Body=body)
        else:
            self.world.report_files.setdefault(LOG, {})[key] = body

    def remove(self, key):
        if self.raw:
            self.raw.delete_object(Bucket=LOG, Key=key)
        else:
            del self.world.report_files[LOG][key]

    def report(self, days_ago, manifest=None, **changes):
        """A whole report as S3 writes one; changes go into its manifest, manifest (bytes) takes its place."""
        data = f"{FOLDER}data/{days_ago:04d}.csv.gz"
        self.put(data, b"not read")
        doc = {"sourceBucket": NAME, "destinationBucket": f"arn:aws:s3:::{LOG}", "version": "2016-11-30", "fileFormat": "CSV",
               "files": [{"key": data, "size": 8, "MD5checksum": "0"}], **changes}
        self.put(f"{FOLDER}{run_name(days_ago)}/manifest.json", json.dumps(doc).encode() if manifest is None else manifest)
        self.put(f"{FOLDER}{run_name(days_ago)}/manifest.checksum", b"0")
        self.put(f"{FOLDER}hive/dt={run_name(days_ago)}/symlink.txt", b"x")
        return data

    def page(self):
        doc = get(self.service, f"buckets/{NAME}", 200)
        return doc, {f["label"]: f for f in doc["facts"]}

    def line(self):
        return self.page()[1][H.LABEL]["value"]


@pytest.fixture
def account(service, backend, monkeypatch):  # noqa: F811
    return Account(service, backend, monkeypatch)


# ------------------------------------------------------------ what the page says

def test_no_report_set_says_nothing_and_asks_nothing(account, monkeypatch):
    monkeypatch.setattr(type(account.tool.aws), "inventory_reader", lambda *a: pytest.fail("asked"))
    doc, facts = account.page()
    assert facts["Inventory"]["value"] == "off" and H.LABEL not in facts and doc["tone"] == "ok"
    assert account.tool.state.inventory(NAME) == {}


def test_a_good_report_is_dated(account):
    account.set()
    account.report(2)
    account.report(1)
    doc, facts = account.page()
    assert facts[H.LABEL]["value"] == f"Last good one: {day(1)}."
    assert doc["tone"] == "ok" and doc["status"] != REPORTS_STATUS
    assert account.tool.state.inventory(NAME)["good"] == run_name(1)


def test_the_first_report_is_waited_for_then_missing(account):
    account.set()
    doc, facts = account.page()
    assert facts[H.LABEL]["value"] == "None there yet: one should be here by 2026-12-22." and doc["tone"] == "ok"
    account.now = NOW + timedelta(days=2, hours=23)
    assert account.line().startswith("None there yet: one should be here by 2026-12-22.")     # counted from the first look
    account.now = NOW + timedelta(days=3, hours=1)
    doc, facts = account.page()
    assert facts[H.LABEL]["value"] == ("Missing: no report is in the access-log bucket; one was due by 2026-12-22. "
                                       "No good one has been seen.")
    assert "policy still lets S3 write" in facts[H.LABEL]["details"]
    assert (doc["tone"], doc["status"]) == ("attention", REPORTS_STATUS)
    assert "repair" not in {a["key"] for a in doc["actions"]}


@pytest.mark.parametrize("frequency,fine,late", [("daily", 2, 4), ("weekly", 8, 10)])
def test_a_late_report_is_named(account, frequency, fine, late):
    account.set(frequency)
    account.report(late)
    doc, facts = account.page()
    due = (datetime.strptime(run_name(late), "%Y-%m-%dT%H-%MZ") + H.EVERY[frequency] + H.GRACE).strftime("%Y-%m-%d")
    assert facts[H.LABEL]["value"] == f"Late: a {frequency} report was due by {due}. Last good one: {day(late)}."
    assert doc["status"] == REPORTS_STATUS
    account.report(fine)
    assert account.line() == f"Last good one: {day(fine)}."


def test_a_log_bucket_that_no_longer_lets_s3_write_is_the_reason(account):
    account.set()
    account.report(6)
    account.allow(False)
    assert "does not let S3 write inventory reports any more: run tw-s3 setup --log-buckets" in account.page()[1][H.LABEL]["details"]


BROKEN = {
    "not JSON": ({"manifest": b"{"}, "its manifest is damaged"),
    "not text": ({"manifest": b"\xff\xfe\x00"}, "its manifest is damaged"),
    "a list": ({"manifest": b"[]"}, "its manifest is damaged"),
    "no files named": ({"files": None}, "its manifest is damaged"),
    "file without a size": ({"files": [{"key": "x"}]}, "its manifest is damaged"),
    "file without a name": ({"files": [{"key": 5, "size": 1}]}, "its manifest is damaged"),
    "other bucket": ({"sourceBucket": "another"}, "its manifest is for another bucket"),
    "list gone": ({"files": [{"key": f"{FOLDER}data/none.csv.gz", "size": 8}]}, "a list file it names is gone"),
    "list cut": ({"files": [{"key": f"{FOLDER}data/0001.csv.gz", "size": 9}]}, "a list file is not the size S3 wrote"),
}


@pytest.mark.parametrize("case", BROKEN)
def test_an_unreadable_report_is_named_with_the_last_good_one(account, case):
    changes, says = BROKEN[case]
    account.set()
    account.report(2)
    account.report(1, **changes)
    doc, facts = account.page()
    assert facts[H.LABEL]["value"] == f"Unreadable: the report of {day(1)}, {says}. Last good one: {day(2)}."
    assert doc["status"] == REPORTS_STATUS and "own words" not in str(doc)


def test_a_manifest_too_big_is_not_fetched(account, monkeypatch):
    account.set()
    account.report(1)
    monkeypatch.setattr(H, "MAX_MANIFEST", 10)
    monkeypatch.setattr(H.InventoryReader, "get", lambda *a: pytest.fail("fetched"))
    assert "its manifest is too big to be one" in account.line()


def test_a_run_without_a_manifest_is_waited_for_then_named(account):
    account.set()
    account.report(2)
    account.report(1)
    account.remove(f"{FOLDER}{run_name(1)}/manifest.json")
    assert account.line() == f"Last good one: {day(2)}."        # S3 may still be writing it
    account.now = NOW + timedelta(days=1, hours=2)
    assert account.line().startswith(f"Unreadable: the report of {day(1)}, S3 did not finish it")


def test_a_list_outside_the_folder_is_not_looked_for_and_no_alarm(account):
    """The role may list only the bucket's own report folder."""
    account.set()
    account.report(1, files=[{"key": "inventory/elsewhere/a.csv.gz", "size": 1}])
    assert account.line() == f"Last good one: {day(1)}."


def test_an_empty_buckets_report_names_no_files_and_is_good(account):
    account.set()
    account.report(1, files=[])
    assert account.line() == f"Last good one: {day(1)}."


# ------------------------------------------------------------ the last good date is kept

def empty_folder(account):
    for key in [f"{FOLDER}{run_name(1)}/manifest.json", f"{FOLDER}{run_name(1)}/manifest.checksum"]:
        account.remove(key)


def test_the_last_good_date_is_said_when_the_reports_are_gone(account):
    account.set()
    account.report(1)
    account.line()
    empty_folder(account)
    account.now = NOW + timedelta(days=5)
    assert account.line() == ("Missing: no report is in the access-log bucket; one was due by 2026-12-21. "
                              f"Last good one: {day(1)}.")


def test_a_report_damaged_after_it_was_good_is_no_longer_the_last_good_one(account):
    account.set()
    account.report(2)
    account.report(1)
    assert day(1) in account.line()
    account.report(1, manifest=b"{")
    assert account.line().endswith(f"Last good one: {day(2)}.")
    assert account.tool.state.inventory(NAME)["good"] == run_name(2)


@pytest.mark.parametrize("code,details", [("AccessDenied", "run tw-s3 setup"), ("Throttling", "says nothing about the reports")])
def test_reports_that_cannot_be_looked_at_raise_no_alarm(account, monkeypatch, code, details):
    account.set()
    account.report(1)
    account.line()

    def refuse(*a, **kw):
        raise Refused(code)
    monkeypatch.setattr(H.InventoryReader, "list", refuse)
    doc, facts = account.page()
    assert facts[H.LABEL]["value"].startswith("Could not look. ")
    assert facts[H.LABEL]["value"].endswith(f"Last good one: {day(1)}.") and details in facts[H.LABEL]["details"]
    assert doc["tone"] == "ok" and "own words" not in str(doc) and code not in str(doc)
    assert account.tool.state.inventory(NAME)["good"] == run_name(1)


def test_a_log_bucket_that_is_gone_is_named(account, monkeypatch):
    account.set()
    account.report(1)
    account.line()

    def gone(*a, **kw):
        raise Refused("NoSuchBucket")
    monkeypatch.setattr(H.InventoryReader, "list", gone)
    doc, facts = account.page()
    assert facts[H.LABEL]["value"] == f"Missing: the access-log bucket {LOG} is gone. Last good one: {day(1)}."
    assert doc["status"] == REPORTS_STATUS


def test_a_state_folder_that_cannot_be_written_does_not_take_the_page_away(account, monkeypatch):
    account.set()
    account.report(1)

    def full(*a):
        raise OSError("no space")
    monkeypatch.setattr(account.tool.state, "_write", full)
    assert account.line() == f"Last good one: {day(1)}."


def test_a_damaged_state_file_is_started_again(account):
    account.set()
    account.report(1)
    account.tool.state.folder.mkdir(parents=True, exist_ok=True)
    for text in ("[]", "{", json.dumps({NAME: 5}), json.dumps({NAME: {"seen": "yesterday"}})):
        (account.tool.state.folder / "inventory-reports.json").write_text(text)
        assert account.line() == f"Last good one: {day(1)}."


# ------------------------------------------------------------ set, off and on again, paused, elsewhere

def test_a_report_set_again_is_waited_for_from_then(account):
    """Old reports still lie there: the new one is not late at once."""
    account.set()
    account.report(30)
    assert account.line().startswith("Late:")
    account.tool.state.set_inventory(NAME, True)
    assert account.line() == f"Last good one: {day(30)}."
    account.now = NOW + timedelta(days=4)
    assert account.line().startswith("Late: a daily report was due by 2026-12-22.")
    account.tool.state.set_inventory(NAME, False)
    assert account.tool.state.inventory(NAME) == {"good": run_name(30)}


def test_an_apply_on_the_command_line_starts_the_wait(account, tmp_path):
    from tidewater_s3.cli import _wait_for_report
    plan = plan_inventory(account.tool.aws, account.number, account.tool.s, NAME, "daily")
    settings = Settings(state_dir=str(tmp_path))
    _wait_for_report(plan, "refused", settings)
    assert account.tool.state.inventory(NAME) == {}
    _wait_for_report(plan, "done", settings)
    assert set(account.tool.state.inventory(NAME)) == {"since"}


def test_a_paused_report_is_no_alarm(account):
    account.set()
    account.report(1)
    account.line()
    account.set(IsEnabled=False)
    account.now = NOW + timedelta(days=60)
    doc, facts = account.page()
    assert facts[H.LABEL]["value"] == f"Paused. Last good one: {day(1)}." and doc["tone"] == "ok"


def test_reports_this_tool_does_not_look_at_are_said(account):
    account.set(Id="by-hand")
    _, facts = account.page()
    assert H.LABEL not in facts and H.NOT_CHECKED in facts["Inventory"]["details"]
    account.tool.s = replace(account.tool.s, access_log_buckets={REGION: "another-log"})
    account.set()
    _, facts = account.page()
    assert H.LABEL not in facts and H.NOT_CHECKED in facts["Inventory"]["details"]


# ------------------------------------------------------------ only manifests are ever read

def test_the_reader_fetches_manifests_only_and_in_one_folder(account):
    account.set()
    data = account.report(1)
    reader = account.tool.aws.inventory_reader(REGION, LOG, FOLDER)
    assert json.loads(reader.get(f"{FOLDER}{run_name(1)}/manifest.json"))["sourceBucket"] == NAME
    for key in (data, "s3/other/manifest.json", f"{FOLDER}../x/manifest.json"):
        with pytest.raises(PermissionError):
            reader.get(key)
    with pytest.raises(PermissionError):
        reader.list("inventory/")


def test_the_role_may_read_the_manifests_and_not_the_lists():
    policy = role_policy(Settings(access_log_buckets={REGION: LOG}))
    st = {s.get("Sid"): s for s in policy["Statement"]}
    [manifests] = st["ReadInventoryManifests"]["Resource"]
    root = f"arn:aws:s3:::{LOG}/{FOLDER}"
    assert fnmatchcase(f"{root}{run_name(1)}/manifest.json", manifests)
    for key in ("data/0001.csv.gz", f"{run_name(1)}/manifest.checksum"):
        assert not any(fnmatchcase(root + key, r) for r in st["NeverReadObjects"]["NotResource"])
    assert "ReadInventoryManifests" not in str(role_policy(Settings()))


# ------------------------------------------------------------ the check, and so the Buckets list

def run_check(account, state=True, **kw):
    """tw-s3 check --save as the nightly timer runs it (state=False: without --save, nothing kept)."""
    tool = account.tool
    reports = H.Checker(tool.aws.inventory_reader, tool.state if state else None, clock=lambda: account.now.timestamp())
    result = check(tool.aws.s3, account.number, tool.s, reports=reports, **kw)
    return result, {b["bucket"]: b for b in result.buckets}[NAME]


def row(account, result):
    """The bucket's row in the Buckets list after that check was kept, as the nightly check keeps it."""
    account.tool.state.save_check({"status": "clean" if result.clean else "differences", **result.to_dict()})
    return json.dumps({r["key"]: r for r in get(account.service, "buckets", 200)["rows"]}[NAME])


def test_a_good_report_leaves_the_check_clean_and_its_date_is_kept(account):
    account.set()
    account.report(1)
    result, entry = run_check(account)
    assert result.clean and entry["message"] == "As the recipe says." and "In sync" in row(account, result)
    assert account.tool.state.inventory(NAME)["good"] == run_name(1)


def test_a_bucket_without_a_report_asks_for_no_report_folder(account, monkeypatch):
    monkeypatch.setattr(type(account.tool.aws), "inventory_reader", lambda *a: pytest.fail("asked"))
    result, entry = run_check(account)
    assert result.clean and entry["differences"] == [] and account.tool.state.inventory(NAME) == {}


def test_a_report_that_never_came_is_a_difference_in_the_check_and_the_list(account):
    account.set()
    result, entry = run_check(account, fix_plans=True)
    assert result.clean and entry["message"] == "As the recipe says."      # waited for from the first check
    account.now = NOW + timedelta(days=3, hours=1)
    result, entry = run_check(account, fix_plans=True)
    assert not result.clean and entry["status"] == "differs" and not result.plans   # no repair plan brings a report
    assert entry["differences"] == [{"setting": "Inventory reports", "expected": "a report that arrives and can be read",
                                     "found": "missing"}]
    assert entry["message"].startswith("Its settings are as the recipe says, but its inventory reports need a look. Inventory "
                                       "reports: Missing: no report is in the access-log bucket; one was due by 2026-12-22. "
                                       "No good one has been seen. ")
    assert "policy still lets S3 write" in entry["message"]
    text = _check_text({"status": "differences", **result.to_dict()})
    assert 'Inventory reports: expected "a report that arrives and can be read", found "missing"' in text
    assert "Differences found" in text
    shown = row(account, result)
    assert "In sync" not in shown and "No longer matches your rules" in shown
    doc, facts = account.page()                                             # and the bucket's page says the same
    assert doc["status"] == REPORTS_STATUS and facts[H.LABEL]["value"] in entry["message"]


def test_a_late_report_is_a_difference_also_without_a_state_folder(account):
    account.set()
    account.report(4)
    result, entry = run_check(account, state=False)
    assert [d["found"] for d in entry["differences"]] == ["late"] and not result.clean
    assert f"Late: a daily report was due by {day(1)}. Last good one: {day(4)}." in entry["message"]
    assert account.tool.state.inventory(NAME) == {}                         # nothing is kept without --save
    account.report(1)
    assert run_check(account, state=False)[0].clean


def test_a_report_that_never_came_is_not_found_without_a_state_folder(account):
    account.set()
    account.now = NOW + timedelta(days=30)
    assert run_check(account, state=False)[0].clean


def test_an_unreadable_report_is_a_difference_with_the_last_good_one(account):
    account.set()
    account.report(2)
    account.report(1, manifest=b"{")
    _, entry = run_check(account)
    assert [d["found"] for d in entry["differences"]] == ["unreadable"]
    assert f"Unreadable: the report of {day(1)}, its manifest is damaged. Last good one: {day(2)}." in entry["message"]


def test_a_paused_report_and_one_not_looked_at_are_no_difference(account, monkeypatch):
    account.set()
    account.report(30)
    account.set(IsEnabled=False)
    assert run_check(account)[0].clean
    account.s3.delete_bucket_inventory_configuration(Bucket=NAME, Id=INVENTORY_ID)
    account.set(Id="by-hand")
    monkeypatch.setattr(type(account.tool.aws), "inventory_reader", lambda *a: pytest.fail("asked"))
    assert run_check(account)[0].clean


@pytest.mark.parametrize("code,words", [("AccessDenied", "run tw-s3 setup"), ("Throttling", "says nothing about the reports")])
def test_reports_the_check_cannot_look_at_are_said_and_are_no_difference(account, monkeypatch, code, words):
    account.set()
    account.report(1)
    run_check(account)

    def refuse(*a, **kw):
        raise Refused(code)
    monkeypatch.setattr(H.InventoryReader, "list", refuse)
    account.now = NOW + timedelta(days=9)
    result, entry = run_check(account)
    assert result.clean and entry["status"] == "ok" and entry["differences"] == []
    assert entry["message"].startswith("As the recipe says. Its inventory reports could not be looked at. ")
    assert words in entry["message"] and code not in entry["message"]
    assert account.tool.state.inventory(NAME)["good"] == run_name(1)


def test_a_sign_in_that_ran_out_at_the_reports_stops_the_check(account, monkeypatch):
    account.set()

    def out(*a, **kw):
        raise Refused("ExpiredToken")
    monkeypatch.setattr(H.InventoryReader, "list", out)
    with pytest.raises(CheckStopped):
        run_check(account)


def test_the_check_does_not_look_unless_asked_to(account):
    account.set()
    account.report(30)
    assert check(account.tool.aws.s3, account.number, account.tool.s).clean


class Settings_:
    """A client whose inventory settings give one answer."""

    def __init__(self, answer):
        self.answer = answer

    def list_bucket_inventory_configurations(self, **kw):
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"InventoryConfigurationList": self.answer}


def entry_of(answer, entry=None, reader_for=None, stops=lambda e: False):
    entry = entry or {"status": "ok", "message": "As the recipe says.", "differences": []}
    reports = H.Checker(reader_for or (lambda *a: pytest.fail("asked")), clock=NOW.timestamp)
    H.check_entry(entry, reports, Settings_(answer), NAME, REGION, "111122223333", LOG, "inventory", stops)
    return entry


@pytest.mark.parametrize("code,words", [("AccessDenied", ": the tool's role may not read the bucket's inventory settings."),
                                        ("SlowDown", " just now.")])
def test_inventory_settings_that_cannot_be_read_are_said_and_are_no_difference(code, words):
    entry = entry_of(Refused(code))
    assert entry == {"status": "ok", "message": "As the recipe says. Its inventory reports could not be looked at" + words,
                     "differences": []}
    with pytest.raises(Refused):
        entry_of(Refused(code), stops=lambda e: True)


def test_a_bucket_that_differs_already_keeps_its_count_and_gains_the_report(account):
    account.set()
    account.report(9)
    config = H.ours(account.s3.list_bucket_inventory_configurations(Bucket=NAME)["InventoryConfigurationList"])
    before = {"status": "differs", "message": "1 setting differs from the recipe.", "differences": [{"setting": "versioning"}]}

    class Log(Settings_):
        def get_bucket_policy(self, **kw):
            return account.s3.get_bucket_policy(**kw)
    reports = H.Checker(account.tool.aws.inventory_reader, clock=NOW.timestamp)
    H.check_entry(before, reports, Log([config]), NAME, REGION, account.number, LOG, "inventory", lambda e: False)
    assert len(before["differences"]) == 2 and before["status"] == "differs"
    assert before["message"].startswith("1 setting differs from the recipe. Inventory reports: Late: ")


class Call:
    def __init__(self, operation):
        self.operation = operation


class APlan:
    def __init__(self, *operations):
        self.calls = [Call(o) for o in operations]


def test_an_applied_plan_keeps_the_report_until_the_next_check_unless_it_touched_it():
    mine = {"setting": "Inventory reports", "expected": "a report that arrives and can be read", "found": "late"}
    before = {"differences": [mine, {"setting": "KMS key"}]}
    assert H.kept_difference(before, APlan("PutBucketTagging")) == [mine]
    assert H.kept_difference(before, APlan("PutBucketInventoryConfiguration")) == []
    assert H.kept_difference(before, APlan("DeleteBucketInventoryConfiguration")) == [] and H.kept_difference({}, APlan()) == []
