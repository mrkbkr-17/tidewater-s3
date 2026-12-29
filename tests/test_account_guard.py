"""The account guard: a sign-in for another account than the settings' is
refused on every command and page before anything but "who am I" is asked of AWS. Offline, made-up accounts."""

from __future__ import annotations

import ast
import io
import json
from dataclasses import replace
from pathlib import Path

import pytest
from tidewater_toolkit.serve import HttpError, Person

from tidewater_s3 import account_guard as G
from tidewater_s3.aws import AwsAccess
from tidewater_s3.cli import main
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings, SettingsError, from_dict
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

LAB, SANDBOX, MANAGEMENT = "111122223333", "444455556666", "777788889999"
ROLE = f"arn:aws:iam::{LAB}:role/tidewater-buckets"
SRC = Path(G.__file__).parent
PERSON = Person("dana", "Dana", ("admin",))
NAMED = {"account_id": {"account_id": LAB}, "role_arn": {"role_arn": ROLE}}


class OnlyWho:
    """Says whose account it is; anything else asked of AWS fails the test."""

    sample, profile = False, None

    def __init__(self, account: str = SANDBOX) -> None:
        self.account = account

    def account_id(self) -> str:
        return self.account

    def _asked(self, *a, **kw):
        raise AssertionError(f"AWS was asked {a} {kw} on another account's sign-in")

    client = s3 = cloudwatch = report_reader = inventory_reader = log_reader = _asked


class OnlyWhoFiles(OnlyWho):
    def who(self):
        return {"arn": f"arn:aws:sts::{self.account}:assumed-role/Me/dana", "account": self.account}


def settings_file(tmp_path, **values) -> str:
    path = tmp_path / "settings.toml"
    path.write_text("".join(f"{k} = {json.dumps(v)}\n" for k, v in {"state_dir": str(tmp_path / "state"), **values}.items()))
    return str(path)


def run(tmp_path, argv, aws=None, files=None, **values):
    out, err = io.StringIO(), io.StringIO()
    code = main([*argv, "--settings", settings_file(tmp_path, **values)], aws=aws, files=files, out=out, err=err,
                inp=io.StringIO())
    return code, out.getvalue() + err.getvalue()


def plan_for(account):
    req = BucketRequest(owner="dana", purpose="", environment="dev", sensitivity="internal", retention_days=30,
                        scope="personal")
    return build_plan(req, Settings(), account, code="k3x9")


NAME = "crm-prod-use1-k3x9"
NEW = ["new", "--owner", "dana", "--environment", "dev", "--sensitivity", "internal", "--retention", "30"]
COMMANDS = [
    NEW, [*NEW, "--apply"], ["check"], ["check", "--save"], ["change", NAME, "--owner", "lee"],
    ["change", NAME, "--owner", "lee", "--apply"], ["adopt", NAME, "--owner", "dana", "--environment", "dev",
                                                    "--sensitivity", "internal", "--retention", "30", "--apply"],
    ["delete", NAME, "--confirm", NAME], ["empty", NAME, "--apply"], ["access", NAME], ["who", NAME],
    ["limit", NAME, "5", "--apply"], ["network", NAME], ["storage", NAME], ["scan", NAME, "on", "--apply"],
    ["access-point", NAME, "list"], ["tables", "list"], ["export", NAME],
    ["grant", NAME, "user:lee", "read", "--apply"],
    ["setup"], ["setup", "--apply"], ["setup", "--cost-tags", "--apply"],
]


@pytest.mark.parametrize("named", NAMED.values(), ids=NAMED)
@pytest.mark.parametrize("argv", COMMANDS, ids=" ".join)
def test_every_command_refuses_before_asking_aws_anything_else(tmp_path, argv, named):
    code, said = run(tmp_path, argv, OnlyWho(), **named)
    assert code == 1 and "this sign-in is for the AWS account ending 6666" in said, said
    assert "ending 3333" in said and "--profile NAME" in said and "Nothing was read or changed" in said
    assert LAB not in said and SANDBOX not in said, "whole account numbers are not shown"


def test_a_plan_file_is_refused_too_also_one_for_the_signed_in_account(tmp_path):
    for account in (LAB, SANDBOX, None):      # None: an --offline plan, its account filled in at apply
        path = tmp_path / "plan.json"
        path.unlink(missing_ok=True)
        plan_for(account).write(path)
        code, said = run(tmp_path, ["apply", str(path)], OnlyWho(), account_id=LAB)
        assert code == 1 and "ending 6666" in said
    assert not (tmp_path / "state" / "undo").exists(), "no undo note: no apply was begun"


def test_json_says_it_as_a_refusal(tmp_path):
    code, said = run(tmp_path, ["who", NAME, "--json"], OnlyWho(), account_id=LAB)
    doc = json.loads(said)
    assert code == 1 and doc["error"] == "refused" and list(doc["problems"]) == ["account"]


@pytest.mark.parametrize("argv", [["files", NAME], ["put", NAME, "x.txt"], ["rm", NAME, "x.txt", "--confirm", "x.txt"],
                                  ["link", NAME, "x.txt"]], ids=" ".join)
def test_files_on_the_own_sign_in_are_refused(tmp_path, argv):
    code, said = run(tmp_path, argv, files=OnlyWhoFiles(), account_id=LAB)
    assert code == 1 and "ending 6666" in said


def test_the_owner_list_is_not_read_from_another_account(tmp_path):
    code, said = run(tmp_path, ["owners", "--refresh"], OnlyWho(), account_id=LAB, owner_directory="identity-center")
    assert code == 1 and "ending 6666" in said


def test_a_saved_check_keeps_the_last_buckets_and_says_why(tmp_path):
    state = State(str(tmp_path / "state"))
    state.save_check({"status": "clean", "counts": {"ok": 1}, "buckets": [
        {"bucket": NAME, "region": "us-east-1", "status": "ok", "message": "", "differences": []}]})
    run(tmp_path, ["check", "--save"], OnlyWho(), account_id=LAB)
    kept = State(str(tmp_path / "state")).last_check()
    assert [b["bucket"] for b in kept["result"]["buckets"]] == [NAME]
    assert "ending 6666" in json.dumps(kept)


def test_the_right_account_and_settings_naming_none_pass():
    for s, account in ((Settings(account_id=LAB), LAB), (Settings(role_arn=ROLE), LAB), (Settings(), SANDBOX)):
        assert G.signed_in(OnlyWho(account), s) == account


def test_the_org_role_is_for_the_management_account(tmp_path):
    s = Settings(account_id=LAB, org_role_arn=f"arn:aws:iam::{MANAGEMENT}:role/org-read")
    assert G.signed_in(OnlyWho(MANAGEMENT), s, org=True) == MANAGEMENT
    with pytest.raises(G.WrongAccount, match="org_role_arn"):
        G.signed_in(OnlyWho(LAB), s, org=True)
    assert G.signed_in(OnlyWho(MANAGEMENT), Settings(account_id=LAB), org=True) == MANAGEMENT
    code, said = run(tmp_path, ["setup", "--org-role", "--apply"], OnlyWho(LAB), account_id=LAB,
                     org_role_arn=f"arn:aws:iam::{MANAGEMENT}:role/org-read")
    assert code == 1 and "ending 9999 (org_role_arn)" in said


# ------------------------------------------------------------ the pages


def tool(tmp_path, **values) -> BucketsTool:
    s = Settings(state_dir=str(tmp_path / "state"), **(values or {"account_id": LAB}))
    return BucketsTool(s, OnlyWho(), State(s.state_dir))


def refused(call):
    with pytest.raises(HttpError) as e:
        call()
    assert e.value.status == 409 and "another AWS account" in e.value.message
    assert "Nothing was read or changed" in e.value.message and LAB not in e.value.message


PAGES = [f"buckets/{NAME}", f"buckets/{NAME}/access", f"buckets/{NAME}/who", f"buckets/{NAME}/storage",
         f"buckets/{NAME}/access-points", f"buckets/{NAME}/export", "tables", "tables/lake"]


@pytest.mark.parametrize("named", NAMED.values(), ids=NAMED)
@pytest.mark.parametrize("key", PAGES)
def test_every_live_page_refuses(tmp_path, key, named):
    refused(lambda: tool(tmp_path, **named).page(key, {}, PERSON))


# Fields a plan needs to get as far as AWS: a missing or bad one is refused before the account is asked for.
FIELDS = {"create": {"owner": "sales", "environment": "dev", "sensitivity": "internal", "retention": "90"},
          "grant": {"principal": f"arn:aws:iam::{LAB}:role/reader", "mode": "read"}, "tables": {"do": "delete"}}


@pytest.mark.parametrize("action", ["create", "change", "delete", "grant", "empty", "lock", "scan", "lens", "tables"])
def test_every_plan_refuses(tmp_path, action):
    refused(lambda: tool(tmp_path).plan({"action": action, "bucket": NAME, "fields": FIELDS.get(action, {})}, PERSON))


def test_apply_refuses_even_a_plan_shown_here(tmp_path):
    t = tool(tmp_path)
    for account in (LAB, SANDBOX):
        plan = plan_for(account)
        t.state.remember_preview(plan.checksum)
        refused(lambda: t.apply({"plan": plan.to_dict(), "confirm": plan.bucket}, PERSON))
    assert not (tmp_path / "state" / "undo").exists()


@pytest.mark.parametrize("named", NAMED.values(), ids=NAMED)
@pytest.mark.parametrize("source", ["settings", "organizations"])
def test_all_accounts_refuses_a_sign_in_for_another_account(tmp_path, monkeypatch, named, source):
    """The sandbox's sign-in with the lab's settings: no page, form, plan or apply reaches a listed account through it, the
    sandbox's own organization is not read, and no list of it is kept for later."""
    def reached(*a, **kw):
        raise AssertionError("a role was switched to, or an organization read, on another account's sign-in")
    monkeypatch.setattr("tidewater_s3.web.AwsAccess", reached)
    t = tool(tmp_path, **named, org_accounts={"other": MANAGEMENT}, org_accounts_from=source)
    where = {"account": "other"}
    refused(lambda: t.page("accounts", {}, PERSON))
    for part in ("", "/access", "/who", "/storage", "/access-points", "/export"):
        refused(lambda part=part: t.page(f"buckets/{NAME}{part}", dict(where), PERSON))
    refused(lambda: t.form("s3_bucket", dict(where), PERSON))
    refused(lambda: t.plan({**where, "action": "create", "fields": FIELDS["create"]}, PERSON))
    plan = plan_for(MANAGEMENT)
    t.state.remember_preview(plan.checksum)
    refused(lambda: t.apply({"plan": plan.to_dict(), "confirm": plan.bucket}, PERSON))
    assert not t.state.org_accounts() and not (tmp_path / "state" / "accounts").exists()


class Organization(OnlyWho):
    """A sign-in that may also list the accounts of the organization it is in."""

    def __init__(self, account: str, listed: str) -> None:
        super().__init__(account)
        self.listed, self.reads = listed, 0

    def client(self, service, region):
        assert service == "organizations"
        return self

    def list_accounts(self, **kw):
        self.reads += 1
        return {"Accounts": [{"Id": self.listed, "Name": "Listed one", "State": "ACTIVE"}]}


LISTED = "123456789012"
ORG_ON = {"org_accounts_from": "organizations"}
ORG_ROLE = f"arn:aws:iam::{MANAGEMENT}:role/org-read"


def kept_list(tmp_path) -> dict:
    return State(str(tmp_path / "state")).org_accounts()


@pytest.mark.parametrize("named", NAMED.values(), ids=NAMED)
@pytest.mark.parametrize("argv", [["accounts"], ["accounts", "--refresh"]], ids=" ".join)
def test_the_accounts_command_refuses_a_sign_in_for_another_account(tmp_path, argv, named):
    code, said = run(tmp_path, argv, OnlyWho(), **named, **ORG_ON)
    assert code == 1 and "ending 6666" in said and "ending 3333" in said and "Nothing was read or changed" in said
    assert "set org_role_arn" in said and "tw-s3 setup --org-role" in said, "the way for the management account"
    assert LAB not in said and SANDBOX not in said and kept_list(tmp_path) == {}


def test_a_refused_refresh_leaves_the_right_list_as_it_was(tmp_path):
    right = Organization(LAB, LISTED)
    code, said = run(tmp_path, ["accounts", "--refresh"], right, account_id=LAB, **ORG_ON)
    before = kept_list(tmp_path)
    assert code == 0 and "listed-one" in said and right.reads == 1 and before["for"] == LAB
    code, _ = run(tmp_path, ["accounts", "--refresh"], OnlyWho(), account_id=LAB, **ORG_ON)
    assert code == 1 and kept_list(tmp_path) == before
    code, said = run(tmp_path, ["accounts"], right, account_id=LAB, **ORG_ON)
    assert code == 0 and "listed-one" in said and right.reads == 1, "the kept list is used, not read again"


def test_a_list_kept_from_a_wrong_sign_in_before_is_not_used(tmp_path):
    wrong = Organization(SANDBOX, MANAGEMENT)
    assert run(tmp_path, ["accounts", "--refresh"], wrong, **ORG_ON)[0] == 0      # as before the guard: no mark is kept
    assert "for" not in kept_list(tmp_path)
    t = tool(tmp_path, account_id=LAB, **ORG_ON)
    t.aws = OnlyWho(LAB)
    t._read_org = lambda: [{"id": LISTED, "name": "Right one", "state": "ACTIVE"}]
    assert list(t._org_listing().accounts) == ["right-one"]
    run(tmp_path, ["accounts", "--refresh"], wrong, **ORG_ON)
    right = Organization(LAB, LISTED)
    code, said = run(tmp_path, ["accounts"], right, account_id=LAB, **ORG_ON)
    assert code == 0 and right.reads == 1 and MANAGEMENT not in said


def test_with_no_account_named_any_sign_in_refreshes_as_before(tmp_path):
    aws = Organization(SANDBOX, MANAGEMENT)
    code, said = run(tmp_path, ["accounts", "--refresh"], aws, **ORG_ON)
    assert code == 0 and "listed-one" in said and aws.reads == 1


def test_the_management_account_the_settings_name_may_refresh(tmp_path):
    aws = Organization(MANAGEMENT, LISTED)
    code, said = run(tmp_path, ["accounts", "--refresh"], aws, account_id=LAB, org_role_arn=ORG_ROLE, **ORG_ON)
    assert code == 0 and "listed-one" in said and aws.reads == 1
    code, said = run(tmp_path, ["accounts", "--refresh"], OnlyWho(), account_id=LAB, org_role_arn=ORG_ROLE, **ORG_ON)
    assert code == 1 and "ending 6666" in said and "set org_role_arn" not in said, "a third account is still refused"


def test_background_readings_keep_nothing_from_another_account(tmp_path):
    t = tool(tmp_path)
    t.s = replace(t.s, owner_directory="identity-center", group_grants=True)
    assert t._refresh_stats([{"bucket": NAME, "region": "us-east-1"}], []) is None
    assert t.state.stats() is None
    t._sign_in_roles()
    t._directory_kept()


# ------------------------------------------------------------ settings, sample, renewed sign-in (the install button: test_image.py)


@pytest.mark.parametrize("bad", ["12", "11112222333a", "1111-2222-3333"])
def test_account_id_is_twelve_digits(bad):
    with pytest.raises(SettingsError, match="account_id"):
        from_dict({"account_id": bad})


def test_settings_that_name_two_accounts_are_refused():
    assert from_dict({"account_id": LAB, "role_arn": ROLE}).account_id == LAB
    with pytest.raises(SettingsError, match="role_arn is a role in another account"):
        from_dict({"account_id": SANDBOX, "role_arn": ROLE})


def test_sample_mode_never_carries_the_account():
    sample = Sample(Settings(account_id=SANDBOX))
    try:
        assert sample.settings.account_id == "" and G.signed_in(sample.aws, sample.settings)
    finally:
        sample.close()


def test_a_profile_changed_to_another_account_while_serving_is_noticed(monkeypatch):
    """The own sign-in is read again while the service runs; its account was looked up only once."""
    now = {"key": "AKIDLAB", "account": LAB}

    class Frozen:
        secret_key, token = "made-up", None

        @property
        def access_key(self):
            return now["key"]

    class Own:
        def get_credentials(self):
            return self

        def get_frozen_credentials(self):
            return Frozen()

    class Session:
        """Reads the own sign-in again whenever it is asked for keys, as the real one does when due."""

        def __init__(self, access):
            self.access = access

        def get_credentials(self):
            return self

        def get_frozen_credentials(self):
            return self.access.own_keys()

        def client(self, service, **kw):
            self.access.own_keys()
            return self

        def get_caller_identity(self):
            return {"Account": now["account"]}

    access = AwsAccess()
    monkeypatch.setattr(access, "own_session", Own)
    access._session = Session(access)
    s = Settings(account_id=LAB)
    assert G.signed_in(access, s) == LAB
    now.update(key="AKIDSANDBOX", account=SANDBOX)
    with pytest.raises(G.WrongAccount):
        G.signed_in(access, s)


def test_no_command_or_page_finds_its_account_past_the_guard():
    """cli.py and web.py ask for the account only through account_guard. web.py has two other lookups, each allowed in its
    own function only: _member compares a member account with the number it was listed under, and _is_own picks which
    copy of the account's permissions such a member uses (the test below)."""
    found = []

    def look(name, node, inside):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inside = node.name
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
                (node.func.attr == "account_id" or ast.unparse(node.func) == "TR.account"):
            found.append((name, inside, ast.unparse(node)))
        for child in ast.iter_child_nodes(node):
            look(name, child, inside)

    for name in ("cli.py", "web.py"):
        look(name, ast.parse((SRC / name).read_text()), "")
    assert found == [("web.py", "_member", "aws.account_id()"), ("web.py", "_is_own", "self.aws.account_id()")]
    calls = [ast.unparse(node) for node in ast.walk(ast.parse((SRC / "web.py").read_text()))
             if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("._is_own")]
    assert calls == ["self._is_own(number)"], "only _member asks it, after the member's own account was checked"


def test_the_own_account_question_lets_no_other_account_in(tmp_path, monkeypatch):
    """_is_own with a sign-in for the sandbox and the lab's settings: the sandbox never gets the lab's copy of the
    permissions, the own pages stay refused, and a role that answers for another account is refused before it is asked."""
    answers = {LAB: LAB, SANDBOX: SANDBOX, MANAGEMENT: SANDBOX}
    monkeypatch.setattr("tidewater_s3.web.AwsAccess", lambda profile, role, **kw: OnlyWho(answers[role.split(":")[4]]))
    t = tool(tmp_path, account_id=LAB, org_accounts={"lab": LAB, "sandbox": SANDBOX, "other": MANAGEMENT})
    assert t._member("lab", LAB).who_state is t.state
    sandbox = t._member("sandbox", SANDBOX)
    assert sandbox.who_state is sandbox.state and sandbox.who_state.folder != t.state.folder
    refused(lambda: t.page(f"buckets/{NAME}/who", {}, PERSON))
    asked = []
    monkeypatch.setattr(BucketsTool, "_is_own", lambda self, number: asked.append(number))
    with pytest.raises(HttpError) as e:
        t._member("other", MANAGEMENT)
    assert e.value.status == 502 and asked == []
