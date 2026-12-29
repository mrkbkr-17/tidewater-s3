"""What an install connected with the setup file offers (src/tidewater_s3/offered.py).
Offline, made-up buckets; nothing reaches AWS.

Three things are held here.

1. The list against the role audit's test (test_role_setup_file.py), both ways: a line offered on such an install
   whose calls the setup file's role does not allow fails; a line held back for the role whose calls are all allowed
   fails too (flip it); every call the tool can send belongs to a line, and every gap on the audit's lists belongs to
   a line that is held back.
2. The pages against the list, on both kinds of install: every place that shows a feature (PLACES) shows it exactly
   when offered() says so. A line with no place fails, so a new line cannot be added without its page.
3. An install made with tw-s3 setup keeps everything, and HIDE = False undoes all of it.

When the owner says yes to a right: change the role (setup.py), take the line out of the audit's KNOWN_GAPS, and set
the feature's line in offered.FILE_INSTALL to YES. Any one of the three alone fails here or there.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
import test_role_setup_file as AUDIT
from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3 import offered as O
from tidewater_s3 import web as WEB
from tidewater_s3.connect import tpl
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.web import BucketsTool, openapi_doc
from tidewater_toolkit import serve

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
HELD_FOR_ROLE = [f for f in O.FILE_INSTALL if f.offer == O.NO]
NEEDS_A_SETTING = [f for f in O.FILE_INSTALL if f.offer not in (O.YES, O.NO)]
WITH_REQUESTS = "crm-prod-use1-k3x9"        # the sample's one bucket with request numbers on; marked internal
PLAIN_BUCKET = "campaigns-qa-use1-m4q1"     # request numbers off
OWN_KEY = "ledger-prod-use1-f2a8"           # marked confidential: a key of its own


# ------------------------------------------------------------ 1. the list and the audit

def owned() -> dict[str, set[tuple[str, str]]]:
    """Each line's calls, out of every call the tool can send (the audit's reading of the source)."""
    out: dict[str, set[tuple[str, str]]] = {f.key: set() for f in O.FILE_INSTALL}
    for action, kind in AUDIT.asked():
        out[O.owner_of(action, kind).key].add((action, kind))
    return out


@pytest.fixture
def file_install(monkeypatch):
    monkeypatch.setattr(O, "by_setup_file", lambda settings: True)


@pytest.fixture
def setup_install(monkeypatch):
    monkeypatch.setattr(O, "by_setup_file", lambda settings: False)


def plain() -> Settings:
    """The settings of an install connected with the setup file, nothing else run."""
    return tpl.settings_for(AUDIT.ACCOUNT, AUDIT.REGION)


def test_the_list_has_each_feature_once_and_every_line_is_used():
    keys = [f.key for f in O.FILE_INSTALL]
    assert len(keys) == len(set(keys)) and set(O.BY_KEY) == set(keys)
    idle = sorted(f.key for f in O.FILE_INSTALL if f.calls and not owned()[f.key])
    assert idle == [], f"lines whose calls the tool no longer sends: {idle}"
    assert O.FILE_INSTALL[-1].calls == ("*",) and O.FILE_INSTALL[-1].offer == O.YES    # the last line takes the rest
    for f in NEEDS_A_SETTING:
        assert hasattr(Settings(), f.offer), f"{f.key}: no setting named {f.offer}"
        assert not getattr(plain(), f.offer), f"{f.key}: the setup file gives {f.offer}; offer it"


def test_a_feature_offered_on_a_setup_file_install_has_every_call_allowed_by_its_role(file_install):
    # The budget's answer for older connections is no feature of the pages: a later role gets a plain refusal.
    gaps = {k: v for k, v in AUDIT.not_allowed(AUDIT.file_role()).items() if k not in AUDIT.OLDER_CONNECTIONS_ONLY}
    wrong = sorted(f"{key}: {action} on a {kind} is {gaps[action, kind]}" for key, calls in owned().items()
                   if O.offered(plain(), key) for action, kind in calls if (action, kind) in gaps)
    assert wrong == [], ("offered on an install made with the setup file, but its role does not allow:\n"
                         + "\n".join(wrong) + "\nHold the feature back in offered.FILE_INSTALL until the right exists.")
    for mode in AUDIT.GRANT_MODES_REFUSED:
        lines = [f.key for f in O.FILE_INSTALL if mode in f.grant_modes]
        assert lines and not any(O.offered(plain(), k) for k in lines), f"a key grant in {mode} mode is refused, and offered"


def test_a_feature_held_back_for_the_role_has_a_call_the_role_does_not_allow():
    gaps = AUDIT.not_allowed(AUDIT.file_role())
    for f in HELD_FOR_ROLE:
        missing = owned()[f.key] & set(gaps)
        refused = set(f.grant_modes) & set(AUDIT.GRANT_MODES_REFUSED)
        assert missing or refused, (f"{f.key} is held back, but the setup file's role allows all of it now: set its "
                                    "line in offered.FILE_INSTALL to YES")


def test_the_audits_lists_and_this_list_name_the_same_gaps():
    """So the two cannot drift: a gap waiting for the owner is a line held back for the role, and the other way."""
    held = set().union(*(owned()[f.key] for f in HELD_FOR_ROLE))
    assert held == set(AUDIT.KNOWN_GAPS)
    assert {m for f in HELD_FOR_ROLE for m in f.grant_modes} == set(AUDIT.GRANT_MODES_REFUSED)
    on_setting = set().union(*(owned()[f.key] for f in NEEDS_A_SETTING))
    assert set(AUDIT.ON_PURPOSE) <= on_setting      # not allowed on purpose: never offered without the setup step


def test_request_numbers_is_one_line_of_its_own():
    """The owner's answer flipped this line, and the Owner list's; malware scanning and Replicate with a key wait."""
    line = O.BY_KEY["request-numbers"]
    assert line.offer == O.YES and line.calls == ("s3:PutMetricsConfiguration",)
    assert O.BY_KEY["identity-center-owners"].offer == O.YES
    assert [f.key for f in HELD_FOR_ROLE] == ["malware-scanning", "replicate-access-with-key"]
    assert owned()["request-numbers"] == {("s3:PutMetricsConfiguration", "bucket")}


# ------------------------------------------------------------ which kind of install

needs_openssl = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
VALUE_TEXT = (f"tidewater-connect:2:{AUDIT.ACCOUNT}:eu-west-1:3f9c2a71-5b0e-4c1d-9a62-e0d4b7a81c55:"
              "b81d04ce-7a23-4f6e-8c90-2d5f1e63a9b7:tidewater")


def connected_with_the_file(tmp_path) -> Settings:
    s = from_dict({"state_dir": str(tmp_path / "state")})
    C.certificate(s)
    path = tmp_path / "settings.toml"
    path.write_text(f'state_dir = "{tmp_path / "state"}"\n', encoding="utf-8")
    C.save(C.parse(VALUE_TEXT), s, path=path, aws_config=tmp_path / "aws" / "config")
    return s


def made_with_setup(tmp_path) -> Settings:
    """tw-s3 setup's own machine identity: the same sign-in file, an id of its own, no stack."""
    s = from_dict({"state_dir": str(tmp_path / "state")})
    C.certificate(s)
    c = C.parse(VALUE_TEXT)
    ID.write_aws_config(ID.folder_of(s), "eu-west-1", c.trust_anchor_arn, c.profile_arn, c.role_arn)
    return s


@needs_openssl
def test_an_install_connected_with_the_setup_file_is_told_by_its_own_sign_in_file(tmp_path):
    s = connected_with_the_file(tmp_path)
    assert C.connected(s) is not None and O.by_setup_file(s)
    assert [f.key for f in O.FILE_INSTALL if not O.offered(s, f.key)] == [
        "malware-scanning", "replicate-access-with-key", "replication", "backups", "inventory-reports", "storage-report", "access-logs"]


@needs_openssl
def test_an_install_made_with_tw_s3_setup_is_offered_everything(tmp_path):
    s = made_with_setup(tmp_path)
    assert not O.by_setup_file(s) and all(O.offered(s, f.key) for f in O.FILE_INSTALL)


def test_an_install_with_no_sign_in_of_its_own_is_offered_everything(tmp_path):
    s = from_dict({"state_dir": str(tmp_path / "state")})        # a person's own sign-in, or none yet
    assert not O.by_setup_file(s) and all(O.offered(s, f.key) for f in O.FILE_INSTALL)


@needs_openssl
def test_hide_off_undoes_it_in_one_place(tmp_path, monkeypatch):
    s = connected_with_the_file(tmp_path)
    monkeypatch.setattr(O, "HIDE", False)
    assert not O.by_setup_file(s) and all(O.offered(s, f.key) for f in O.FILE_INSTALL)


def test_a_setup_step_done_is_offered_again(file_install):
    """What ends in "run tw-s3 setup" comes back once the setting that step gives is in the settings."""
    s = plain()
    assert not O.offered(s, "replication") and O.offered(replace(s, replication_role_arn="arn:aws:iam::1:role/r"), "replication")
    assert not O.offered(s, "backups") and O.offered(replace(s, backup_role_arn="arn:aws:iam::1:role/b"), "backups")
    logs = replace(s, access_log_buckets={"eu-west-1": "logs-euw1"})
    for key in ("inventory-reports", "storage-report", "access-logs"):
        assert not O.offered(s, key) and O.offered(logs, key)
        assert O.offered(logs, key, "eu-west-1") and not O.offered(logs, key, "us-east-1")    # region by region
    for f in HELD_FOR_ROLE:     # no setting brings these back: the role is the stack's
        assert not O.offered(logs, f.key)


# ------------------------------------------------------------ 2. the pages, on both kinds

class NoMadeUpReport:
    """The sample's AWS without its made-up hidden cost, so the pages ask the settings, as on a real install."""

    def __init__(self, aws):
        self._aws = aws

    def __getattr__(self, name):
        if name == "hidden_cost":
            raise AttributeError(name)
        return getattr(self._aws, name)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("sample mode made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    monkeypatch.setattr(boto3, "client", no_session)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


def bare(sample) -> Settings:
    """The sample's settings as the setup file leaves them: no roles for copies or backups, no log bucket, the
    Identity Center list off."""
    return replace(sample.settings, access_log_buckets={}, backup_role_arn="", replication_role_arn="",
                   owner_directory=Settings().owner_directory, group_grants=False)


def whole(sample) -> Settings:
    """The same with every setup step done."""
    return replace(sample.settings, owner_directory=Settings().owner_directory, group_grants=False)


def pages(sample, settings) -> dict:
    """Every page a feature of the list shows on, as the service answers it."""
    tool = BucketsTool(settings, NoMadeUpReport(sample.aws), sample.state, clock=lambda: NOW.timestamp())
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())

    def get(path: str) -> dict:
        status, doc = service.handle("GET", path, {}, b"")
        assert status == 200, (path, doc)
        return json.loads(doc) if isinstance(doc, (str, bytes)) else doc
    out = {"bucket": get(f"/v1/pages/buckets/{PLAIN_BUCKET}"), "bucket-on": get(f"/v1/pages/buckets/{WITH_REQUESTS}"),
           "regions": get("/v1/pages/regions"), "tips": get("/v1/pages/tips"), "cleanup": get("/v1/pages/cleanup"),
           "request-metrics": get("/v1/pages/request-metrics"), "manifest": tool.manifest(),
           "settings": tool.settings_doc(),
           "grant": get(f"/v1/forms/s3_bucket_grant?bucket={OWN_KEY}"),
           "grant-plain": get(f"/v1/forms/s3_bucket_grant?bucket={WITH_REQUESTS}")}
    out["overview"] = get("/v1/pages/overview")
    try:
        tool._typed_who("Sam Okafor")
    except WEB.PlanRefused as e:
        out["who"] = e.problems["who"]
    return out


def _actions(page: dict) -> set[str]:
    return {a.get("key") for a in page.get("actions", [])}


def _facts(page: dict) -> set[str]:
    return {f["label"] for f in page.get("facts", [])}


def _fields(doc: dict) -> set[str]:
    return {f["key"] for sec in doc["manifest"]["settings"]["sections"] for f in sec["fields"]}


def _text(doc: dict, start: str) -> str:
    return json.dumps([v for k, v in doc.items() if k.startswith(start)])


NO_LOG_BUCKET_LINE = "Settings, the line about a region with no log bucket"
# feature: {place: whether the place shows it}. Every place of a feature must agree with offered().
PLACES = {
    "request-numbers": {
        "the bucket page's Turn on request metrics": lambda d: "metrics-on" in _actions(d["bucket"]),
        "the bucket page's Turn off request metrics": lambda d: "metrics-off" in _actions(d["bucket-on"]),
        "the Overview's Turn on for a bucket, in every look": lambda d: all(
            "/v1/forms/s3_bucket_metrics" in json.dumps(v) for k, v in d.items() if k.startswith("overview")),
        "the Overview's Turn on for a bucket, in any look": lambda d: "/v1/forms/s3_bucket_metrics" in _text(d, "overview"),
        "Request numbers, the button to the card": lambda d: bool(d["request-metrics"].get("actions")),
        "the Save money tip to turn them off": lambda d: any("Paid request numbers are on" in f["label"] for f in d["tips"]["facts"]),
        "its Plan it button": lambda d: any("tip-request-metrics" in str(a.get("key")) for a in d["tips"].get("actions", [])),
        "Settings, Offer request metrics": lambda d: "request_metrics_offer" in _fields(d),
    },
    "malware-scanning": {
        "the bucket page's Set malware scanning": lambda d: "scan" in _actions(d["bucket"]),
        "the bucket page's line that names the button": lambda d: "Malware scanning" in _facts(d["bucket"]),
    },
    "identity-center-owners": {
        "Settings, Owner list from Identity Center": lambda d: "owner_directory" in _fields(d),
        "Settings, A group stays one grant (a group is picked from that list)": lambda d: "group_grants" in _fields(d),
        "Give access, the words that send a person to that switch": lambda d: "Owner list from Identity Center" in d["who"],
    },
    "replicate-access-with-key": {
        "Grant access on a bucket with its own key, Replicate": lambda d: "replicate" in json.dumps(d["grant"]),
    },
    "replication": {"the bucket page's Set replication": lambda d: "replicate" in _actions(d["bucket"])},
    "backups": {"the bucket page's Set backups": lambda d: "backup" in _actions(d["bucket"])},
    "inventory-reports": {"the bucket page's Set inventory reports": lambda d: "inventory" in _actions(d["bucket"])},
    "storage-report": {
        "the Overview's Earlier versions, in every look": lambda d: all(
            "Earlier versions\"" in json.dumps(v) for k, v in d.items() if k.startswith("overview")),     # not "Earlier versions kept"
        "the Overview's Earlier versions, in any look": lambda d: any(
            "Earlier versions\"" in json.dumps(v) for k, v in d.items() if k.startswith("overview")),
        "the Overview's uploads tile, in any look": lambda d: any(w in _text(d, "overview") for w in (
            "Unfinished uploads", "Unfinished uploads")),
        "the clean-up plan's Earlier versions": lambda d: "Earlier versions" in _facts(d["cleanup"]),
        "the clean-up plan's Unfinished uploads": lambda d: "Unfinished uploads" in _facts(d["cleanup"]),
    },
    "access-logs": {
        "the Overview's Forgotten, in every look": lambda d: all(
            "orgotten" in json.dumps(v) for k, v in d.items() if k.startswith("overview")),
        "the Overview's Forgotten, in any look": lambda d: "orgotten" in _text(d, "overview"),
        "Regions, the Access logs tile, in every look": lambda d: all(
            '"key": "logs"' in json.dumps(v) for k, v in d.items() if k == "regions"),
        "Regions, the Access logs tile, in any look": lambda d: '"key": "logs"' in _text(d, "regions"),
        NO_LOG_BUCKET_LINE: lambda d: any(
            x.get("label") == "Regions" for x in d["settings"]["status"]),
    },
}
# Words that send a person to a step this install has no page for: on no page there.
DEAD_ENDS = ("Needs a log bucket. Setup makes it.", "tw-s3 setup --log-buckets", "Set up the access-log bucket",
             "the Set malware scanning button")


ROLE_HAS_THEM_NOW = {"request-numbers", "identity-center-owners"}      # held back until the setup file's role had the rights


def test_every_feature_that_can_be_held_back_has_its_places():
    assert set(PLACES) == {f.key for f in O.FILE_INSTALL if f.offer != O.YES} | ROLE_HAS_THEM_NOW
    assert all(O.BY_KEY[k].offer == O.YES for k in ROLE_HAS_THEM_NOW)
    assert all(PLACES[k] for k in PLACES)


def _shown(doc: dict) -> dict[str, dict[str, bool]]:
    return {key: {place: bool(look(doc)) for place, look in places.items()} for key, places in PLACES.items()}


def test_an_install_made_with_the_setup_file_shows_nothing_it_does_not_offer(sample, file_install):
    doc = pages(sample, bare(sample))
    wrong = [f"{key}: {place}" for key, places in _shown(doc).items() for place, there in places.items()
             if there and key not in ROLE_HAS_THEM_NOW]
    assert wrong == [], "shown on an install made with the setup file, and not offered there:\n" + "\n".join(wrong)
    lost = [f"{key}: {place}" for key in ROLE_HAS_THEM_NOW for place, there in _shown(doc)[key].items() if not there]
    assert lost == [], "offered on an install made with the setup file, and not shown there:\n" + "\n".join(lost)
    text = json.dumps(doc)
    assert [w for w in DEAD_ENDS if w in text] == []
    # What stays: every other button of the bucket page, in its order.
    assert [a["key"] for a in doc["bucket"]["actions"] if a["key"] not in ("empty", "empty-stop", "repair", "lock")] == [
        "change", "metrics-on", "delete", "stop-managing", "notify", "cors", "network", "tiering", "limit"]
    assert "replicate" in json.dumps(doc["grant-plain"])       # Replicate stays where no key grant is needed


def test_an_install_made_with_tw_s3_setup_shows_all_of_it_on_the_same_settings(sample, setup_install):
    """The same bare settings, the other kind of install: every place shows, with the words it had."""
    doc = pages(sample, bare(sample))
    wrong = [f"{key}: {place}" for key, places in _shown(doc).items() for place, there in places.items() if not there]
    assert wrong == [], "not shown on an install made with tw-s3 setup:\n" + "\n".join(wrong)
    text = json.dumps(doc)
    assert [w for w in DEAD_ENDS if w not in text and w != "tw-s3 setup --log-buckets"] == []
    assert "To make one, run tw-s3 setup --log-buckets" in text


def test_a_setup_file_install_with_the_steps_done_shows_them_again(sample, file_install):
    doc = pages(sample, whole(sample))
    shown = _shown(doc)
    for f in NEEDS_A_SETTING:
        there = {place: v for place, v in shown[f.key].items() if place != NO_LOG_BUCKET_LINE}   # no region lacks one now
        assert all(there.values()), (f.key, there)
    assert not shown["access-logs"][NO_LOG_BUCKET_LINE]
    for f in HELD_FOR_ROLE:
        assert not any(shown[f.key].values()), (f.key, shown[f.key])


def test_the_pages_are_the_same_on_a_setup_install_whether_hiding_is_on_or_off(sample, monkeypatch):
    """Nothing here reaches an install made with tw-s3 setup: its pages are the same answer for answer."""
    for settings in (bare(sample), whole(sample), sample.settings):
        with monkeypatch.context() as m:
            m.setattr(O, "HIDE", False)
            before = pages(sample, settings)
        assert pages(sample, settings) == before


@needs_openssl
def test_hide_off_gives_a_setup_file_install_its_pages_back(sample, tmp_path, monkeypatch):
    """The real marker, and the one place to undo: with HIDE off the connected install shows every place again."""
    s = connected_with_the_file(tmp_path)
    settings = replace(bare(sample), state_dir=s.state_dir)
    assert O.by_setup_file(settings)
    hidden = _shown(pages(sample, settings))
    assert all(there == (key in ROLE_HAS_THEM_NOW) for key, places in hidden.items() for there in places.values())
    monkeypatch.setattr(O, "HIDE", False)
    back = _shown(pages(sample, settings))
    assert all(there for places in back.values() for there in places.values())


def test_identity_center_has_its_switches_whatever_was_on_before(sample, file_install, monkeypatch):
    """The role may read the list now, so both switches are there; were the line held back again, one that is on would
    stay, so that it can be turned off."""
    for on in ({}, {"owner_directory": "identity-center"}, {"group_grants": True}):
        doc = pages(sample, replace(bare(sample), **on))
        assert {"owner_directory", "group_grants"} <= _fields(doc)
    held = tuple(replace(f, offer=O.NO) if f.key == "identity-center-owners" else f for f in O.FILE_INSTALL)
    monkeypatch.setattr(O, "BY_KEY", {f.key: f for f in held})
    doc = pages(sample, replace(bare(sample), owner_directory="identity-center"))
    assert {"owner_directory", "group_grants"} <= _fields(doc)
    doc = pages(sample, replace(bare(sample), group_grants=True))
    assert "group_grants" in _fields(doc) and "owner_directory" not in _fields(doc)


# ------------------------------------------------------------ by address: a form or a plan no page leads to

BY_ADDRESS = {"scan": {"choice": "on"}, "replicate": {"destination": WITH_REQUESTS}, "backup": {"schedule": "daily"},
              "inventory": {"frequency": "weekly"}, "lens": {"on": True}}


def ask(sample, settings, method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    tool = BucketsTool(settings, NoMadeUpReport(sample.aws), sample.state, clock=lambda: NOW.timestamp())
    service = serve.Service(tool, open=True, tool_id=sample.settings.plugin_id, openapi_doc=openapi_doc())
    status, doc = service.handle(method, path, {}, json.dumps(body).encode() if body else b"")
    return status, doc.decode() if isinstance(doc, bytes) else doc if isinstance(doc, str) else json.dumps(doc)


def plan_of(sample, settings, action: str) -> tuple[int, str]:
    return ask(sample, settings, "POST", "/v1/plan", {"type": "s3_bucket", "action": action, "bucket": PLAIN_BUCKET,
                                                     "fields": BY_ADDRESS[action]})


def test_every_action_on_the_list_is_one_the_service_plans():
    on_list = [a for f in O.FILE_INSTALL for a in f.actions]
    assert set(on_list) == set(BY_ADDRESS) <= set(WEB.ACTIONS) and len(on_list) == len(set(on_list))


@pytest.mark.parametrize("action", BY_ADDRESS)
def test_a_form_or_plan_not_offered_is_not_there_by_its_address_either(sample, file_install, action):
    """The answer is the one an action that does not exist gets: no call, and no word about tw-s3 setup."""
    status, text = plan_of(sample, bare(sample), action)
    assert status == 422 and "tw-s3 setup" not in text and "calls" not in text
    choices = json.loads(text)["problems"]["action"].split(" one of ")[1].split(", ")
    assert "change" in choices and not set(BY_ADDRESS) & set(choices)
    if action == "lens":
        return      # it has no form
    for where in (f"bucket={PLAIN_BUCKET}", f"bucket={PLAIN_BUCKET}&account=example-shop", ""):
        status, text = ask(sample, bare(sample), "GET", f"/v1/forms/s3_bucket_{action}?{where}")
        assert status == 404 and "no form" in text, where


@pytest.mark.parametrize("action", BY_ADDRESS)
def test_the_same_form_and_plan_are_there_on_an_install_made_with_tw_s3_setup(sample, setup_install, action):
    status, text = plan_of(sample, whole(sample), action)
    assert status == 200 and json.loads(text)["status"] == "planned"
    if action != "lens":
        assert ask(sample, whole(sample), "GET", f"/v1/forms/s3_bucket_{action}?bucket={PLAIN_BUCKET}")[0] == 200


# ------------------------------------------------------------ malware scanning: nothing offered, nothing asked

SCAN_WORDS = ("malware", "guardduty", "scanning", "scan new", "s3_bucket_scan")


def test_no_page_or_form_of_a_setup_file_install_says_anything_about_scanning(sample, file_install):
    """Every page and every form of a bucket nobody scans, in every look, read whole: not one word."""
    sample.aws.world.scans.clear()
    doc = pages(sample, bare(sample))
    for name in ("overview",):
        doc[name].pop("line")       # the sample's one bucket scanned already: held in the next test
        doc[name]["checks"] = [c for c in doc[name]["checks"] if c["label"] != "Malware"]
    for key in WEB.FORM_KEYS:
        doc[key] = ask(sample, bare(sample), "GET", f"/v1/forms/{key}?bucket={PLAIN_BUCKET}")[1]
    for part in WEB.BUCKET_PAGE_PARTS:
        doc[part] = ask(sample, bare(sample), "GET", f"/v1/pages/buckets/{PLAIN_BUCKET}/{part}")[1]
    found = [(name, w) for name, page in doc.items() for w in SCAN_WORDS
             if w in json.dumps(page).lower() and not (name == "s3_bucket_scan" and "no form" in page)]
    assert found == []


def test_a_bucket_scanned_already_shows_it_and_promises_no_count(sample, file_install):
    """What is so stays shown (its tag says so); the count that only a check with the scan rights brings is not promised."""
    name = next(n for n, b in sample.aws.world.buckets.items()
                if any(t["Key"] == "TwScan" for t in (b["config"].get("tagging") or {}).get("TagSet", [])))
    page = json.loads(ask(sample, bare(sample), "GET", f"/v1/pages/buckets/{name}")[1])
    assert "scan" not in _actions(page) and "Malware scanning" in _facts(page)
    assert WEB._scan_words("all", None, counted=False) == ("on, all uploads", None)
    assert WEB._scan_words("all", None) == ("on, all uploads", "Scan and threat counts come with the next check")


# ------------------------------------------------------------ no page left empty or oddly shaped

def test_no_row_is_left_empty_and_the_rows_keep_their_shape(sample, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(O, "by_setup_file", lambda settings: False)
        before = {sec["key"]: len(sec["fields"]) for sec in pages(sample, bare(sample))["manifest"]["settings"]["sections"]}
    monkeypatch.setattr(O, "by_setup_file", lambda settings: True)
    doc = pages(sample, bare(sample))
    for name, page in doc.items():
        if not name.startswith(("overview", "regions")):
            continue
        for row in page.get("board", []):
            assert row["panels"], f"{name}: a row with nothing in it"
            for panel in row["panels"]:
                for key in ("rows", "items"):
                    if key in panel and panel.get("kind") in ("figures", "kpis"):
                        assert panel[key], f"{name}: {panel.get('key')} has nothing in it"
    for sec in doc["manifest"]["settings"]["sections"]:
        assert len(sec["fields"]) >= min(2, before[sec["key"]]), f"Settings, {sec['label']}: one field or none left"
    assert doc["cleanup"]["facts"] and doc["request-metrics"]["facts"]
