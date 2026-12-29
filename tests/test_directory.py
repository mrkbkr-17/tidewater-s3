"""Owner list from AWS IAM Identity Center (directory.py): users and groups, names only, kept. Offline,
made-up names; the AWS side is a stub behind the real allow-list."""

from __future__ import annotations

import io
import json
import os
import stat
from datetime import datetime, timezone

import pytest
from kept_people import kept as kept_list
from tidewater_s3 import cli
from tidewater_s3 import directory as D
from tidewater_s3 import owners as O
from tidewater_s3.aws import AwsAccess
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.setup import role_policy
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.aws import CallRefused
from tidewater_toolkit.serve import Person

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc).timestamp()
USERS = [
    {"UserName": "ana.ruiz", "DisplayName": "Ana Ruiz", "UserId": "u-1", "Emails": [{"Value": "ana.ruiz-at-example"}]},
    {"UserName": "aruiz2", "DisplayName": "Ana Ruiz", "UserId": "u-2"},                  # a second Ana Ruiz
    {"UserName": "ben", "Name": {"GivenName": "Ben", "FamilyName": "Okafor"}, "UserId": "u-3"},
    {"UserName": "chen.li" + "@" + "example.invalid", "UserId": "u-4"},                                 # no names at all
    {"UserName": "x", "DisplayName": "<b>Zed</b> Quinn", "UserId": "u-5"},
    {"UserName": "y", "DisplayName": "42", "UserId": "u-6"},                              # makes no slug
]
GROUPS = [{"DisplayName": "Sales team", "GroupId": "g-1"}, {"DisplayName": "Finance", "GroupId": "g-2"},
          {"DisplayName": "Ana Ruiz", "GroupId": "g-3"}]


class Pages:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def paginate(self, **kw):
        self.calls.append(kw)
        return self.pages


class Raw:
    """A boto3 client stand-in: paginators for the three list calls, and a few calls the tool must not make."""

    def __init__(self, log, fail=None):
        self.log, self.fail = log, fail

    def get_paginator(self, name):
        self.log.append(name)
        if self.fail:
            raise self.fail
        return Pages({"list_instances": [{"Instances": [{"IdentityStoreId": "d-1234567890"}]}],
                      "list_users": [{"Users": USERS[:3]}, {"Users": USERS[3:]}],
                      "list_groups": [{"Groups": GROUPS}]}[name])

    def describe_user(self, **kw):
        raise AssertionError("sent")

    def list_group_memberships(self, **kw):
        raise AssertionError("sent")


class Session:
    def __init__(self, log, fail=None):
        self.log, self.fail = log, fail

    def client(self, service, region_name=None):
        self.log.append((service, region_name))
        return Raw(self.log, self.fail)


def access(log, fail=None):
    return AwsAccess(session_factory=lambda **kw: Session(log, fail))


def on(tmp_path, **kw):
    return Settings(state_dir=str(tmp_path), owner_directory="identity-center", **kw)


class Err(Exception):
    response = {"Error": {"Code": "AccessDeniedException", "Message": "no"}}


def test_reads_names_and_sign_in_names_and_no_address():
    log = []
    aws = access(log)
    doc = D.read_identity_center(lambda s: aws.client(s, "us-east-1"))
    assert doc["store"] == "d-1234567890" and doc["cut"] is False
    assert doc["groups"] == {"ana-ruiz": "Ana Ruiz", "finance": "Finance", "sales-team": "Sales team"}
    # Everybody stays, by their sign-in name; markup is dropped; the address is cut at @; a sign-in name that is too short
    # for a tag gives the name's, and one with no tag at all is kept for Who.
    assert [(p["name"], p["sign_in"], p["tag"]) for p in doc["people"]] == [
        ("42", "y", ""), ("Ana Ruiz", "ana.ruiz", "ana-ruiz"), ("Ana Ruiz", "aruiz2", "aruiz2"), ("Ben Okafor", "ben", "ben"),
        ("", "chen.li", "chen-li"), ("Zed Quinn", "x", "zed-quinn")]
    text = json.dumps(doc)
    assert "example" not in text and "u-1" not in text and "g-1" not in text and "<" not in text


def test_same_display_name_twice_gets_a_number():
    assert D.slugs_for(["Ana Ruiz", "Ana Ruiz", "Ana Ruiz"], {"ana-ruiz"}) == {
        "ana-ruiz-2": "Ana Ruiz", "ana-ruiz-3": "Ana Ruiz", "ana-ruiz-4": "Ana Ruiz"}
    long = D.slugs_for(["A very long display name indeed"] * 2, set())
    assert all(len(s) <= 20 for s in long) and len(long) == 2


def test_a_named_store_skips_the_lookup_and_none_found_is_plain():
    log = []
    aws = access(log)
    D.read_identity_center(lambda s: aws.client(s, "eu-west-1"), "d-1234567890")
    assert "list_instances" not in log and ("identitystore", "eu-west-1") in log

    class NoStore(Raw):
        def get_paginator(self, name):
            return Pages([{"Instances": []}])
    with pytest.raises(LookupError, match="no Identity Center"):
        D.read_identity_center(lambda s: NoStore([]))


def test_only_the_four_list_calls_are_allowed():
    aws = access([])
    ids = aws.client("identitystore", "us-east-1")
    for call in (lambda: ids.describe_user(IdentityStoreId="d-1234567890", UserId="u"),
                 lambda: ids.create_group(IdentityStoreId="d-1234567890", DisplayName="g"),
                 lambda: aws.client("sso-admin", "us-east-1").get_paginator("list_permission_sets")):
        with pytest.raises(CallRefused):
            call()


def test_refresh_keeps_the_list_and_reads_again_when_old(tmp_path):
    clock = [NOW]
    state = State(tmp_path, clock=lambda: clock[0])
    log = []
    aws = access(log)
    s = on(tmp_path)
    assert D.refresh(Settings(state_dir=str(tmp_path)), state, lambda x: aws.client(x, "us-east-1")) is None
    doc = D.refresh(s, state, lambda x: aws.client(x, "us-east-1"))
    assert doc["groups"]["sales-team"] == "Sales team" and doc["at"].startswith("2026-12-15T15:00")
    path = tmp_path / D.DIRECTORY_FILE
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and "example" not in path.read_text()
    calls = len(log)
    clock[0] += 23 * 3600
    assert D.refresh(s, state, lambda x: aws.client(x, "us-east-1")) == doc and len(log) == calls   # kept
    clock[0] += 2 * 3600
    assert D.refresh(s, state, lambda x: aws.client(x, "us-east-1"))["at"] != doc["at"]           # read again
    assert D.refresh(s, state, None)["groups"]                                                   # no AWS: kept


def test_a_failed_read_keeps_the_last_list_and_waits(tmp_path):
    clock = [NOW]
    state = State(tmp_path, clock=lambda: clock[0])
    s = on(tmp_path)
    good = access([])
    first = D.refresh(s, state, lambda x: good.client(x, "us-east-1"))
    clock[0] += 25 * 3600
    log = []
    bad = access(log, fail=Err())
    doc = D.refresh(s, state, lambda x: bad.client(x, "us-east-1"))
    assert doc["error"] == "could not read Identity Center"
    assert doc["people"] == first["people"] and doc["at"] == first["at"]
    tries = len(log)
    clock[0] += 3600
    assert D.refresh(s, state, lambda x: bad.client(x, "us-east-1"))["error"] and len(log) == tries   # waits
    ok = D.refresh(s, state, lambda x: good.client(x, "us-east-1"), force=True)
    assert "error" not in ok


def test_known_owners_merge_directory_settings_win(tmp_path):
    s = Settings(owner_groups={"finance": "Finance team"}, owner_people={"ana-ruiz": "Ana R."})
    directory = kept_list(("Ana Ruiz", "ana.ruiz"), ("Ben Okafor", "ben.okafor"),
                          groups={"finance": "Finance", "sales-team": "Sales team"})
    rows = O.known_owners(s, None, "Ben Okafor", "u-3", directory=directory)
    assert rows[0]["value"] == "ben-okafor" and rows[0]["you"]
    labels = {r["value"]: r["label"] for r in rows}
    assert labels["finance"] == "Finance team · group · finance"          # the settings' name wins
    assert labels["ana-ruiz"] == "Ana R. (ana.ruiz) · person"
    assert labels["sales-team"] == "Sales team · group · sales-team"


def test_new_bucket_form_lists_the_directory_you_first(tmp_path):
    clock = lambda: NOW  # noqa: E731
    log = []
    s = on(tmp_path)
    tool = BucketsTool(s, access(log), State(tmp_path, clock=clock), clock=clock)
    f = next(x for x in tool.form("s3_bucket", {}, Person("u-3", "Ben Okafor", ()))["fields"] if x["key"] == "owner")
    assert f["kind"] == "choice" and f["allow_other"] is True and f["default"] == "ben"
    values = [c["value"] for c in f["choices"]]
    assert values[0] == "ben" and {"sales-team", "finance", "aruiz2", "chen-li", "zed-quinn"} <= set(values)
    # The group Ana Ruiz and the person ana.ruiz save one tag: a row each, told apart by the row's own value.
    assert len([v for v in values if v.startswith("ana-ruiz--")]) == 2 and len(set(values)) == len(values)
    reads = len(log)
    tool.form("s3_bucket", {}, Person("u-3", "Ben Okafor", ()))
    assert len(log) == reads                                               # kept: no second read


def test_form_without_aws_or_with_a_failing_directory_still_works(tmp_path):
    s = on(tmp_path)
    tool = BucketsTool(s, access([], fail=Err()), State(tmp_path, clock=lambda: NOW), clock=lambda: NOW)
    f = next(x for x in tool.form("s3_bucket", {}, Person("u", "Ana Ruiz", ()))["fields"] if x["key"] == "owner")
    assert f["default"] == "ana-ruiz"                                       # the signed-in person, as before
    tool = BucketsTool(s, None, State(tmp_path / "other"))
    f = next(x for x in tool.form("s3_bucket", {}, Person("u", "", ()))["fields"] if x["key"] == "owner")
    assert f["kind"] == "text"


def test_role_policy_gains_the_read_only_statement_only_when_on(tmp_path):
    off = json.dumps(role_policy(Settings()))
    assert "identitystore" not in off and "sso:" not in off
    st = [x for x in role_policy(on(tmp_path))["Statement"] if x.get("Sid") == "ReadOwnerDirectory"]
    assert st == [{"Sid": "ReadOwnerDirectory", "Effect": "Allow", "Resource": "*",
                   "Action": list(D.IAM_ACTIONS)}]


def test_settings_are_checked():
    ok = from_dict({"owner_directory": "identity-center", "identity_store_id": "d-1234567890",
                    "identity_center_region": "eu-west-1", "directory_refresh_hours": 6})
    assert ok.owner_directory == "identity-center"
    for bad in ({"owner_directory": "ldap"}, {"identity_store_id": "store-1"},
                {"identity_center_region": "Europe"}, {"directory_refresh_hours": 0},
                {"directory_refresh_hours": 200}):
        with pytest.raises(SettingsError):
            from_dict(bad)


def test_cli_owners_refresh(tmp_path):
    toml = tmp_path / "s.toml"
    toml.write_text(f'state_dir = "{tmp_path}"\nowner_directory = "identity-center"\n')
    out = io.StringIO()
    assert cli.main(["owners", "--settings", str(toml), "--refresh", "--json"], aws=access([]), out=out) == 0
    values = [r["value"] for r in json.loads(out.getvalue())]
    assert {"sales-team", "ana-ruiz", "aruiz2", "ben"} <= set(values)
    out = io.StringIO()                                                    # without --refresh: the kept list, no AWS
    assert cli.main(["owners", "--settings", str(toml)], aws=None, out=out) == 0
    assert "Sales team · group · sales-team" in out.getvalue()
    plain = tmp_path / "p.toml"
    plain.write_text(f'state_dir = "{tmp_path / "p"}"\n')
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["owners", "--settings", str(plain), "--refresh"], aws=access([]), out=out, err=err) != 0
    assert out.getvalue() == "" and "owner_directory" in err.getvalue()   # an error, on standard error


def test_sample_mode_has_a_made_up_directory(tmp_path, monkeypatch):
    import boto3

    def no_session(*a, **k):
        raise AssertionError("made a boto3 session")
    monkeypatch.setattr(boto3, "Session", no_session)
    sm = Sample(Settings(), now=lambda: datetime.fromtimestamp(NOW, timezone.utc), folder=tmp_path / "state")
    try:
        tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW)
        f = next(x for x in tool.form("s3_bucket", {}, Person("u1", "Dana Kowal", ()))["fields"] if x["key"] == "owner")
        labels = {c["value"]: c["label"] for c in f["choices"]}
        assert labels["farah-haddad"] == "Farah Haddad (farah.haddad) · person"
        assert labels["platform-admins"] == "Platform admins · group · platform-admins"
        assert f["choices"][0]["value"] == "dana-kowal"
    finally:
        sm.close()


def test_giving_a_group_access_takes_everybody_in_it():
    """A person whose name makes no slug, or who has none, is in the group too: resolve names the same people as group_people."""
    class Live(Raw):
        def get_paginator(self, name):
            if name == "list_group_memberships":
                return Pages([{"GroupMemberships": [{"MemberId": {"UserId": u["UserId"]}} for u in USERS]}])
            return super().get_paginator(name)

    found = D.resolve(lambda service: Live([]), "d-1234567890", "group/finance")
    assert sorted(p["user_name"] for p in found["people"]) == sorted(u["UserName"] for u in USERS)
    assert sorted(p["user_name"] for p in D.group_people(lambda service: Live([]), "d-1234567890", "Finance")["people"]) == sorted(
        p["user_name"] for p in found["people"])
