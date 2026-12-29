"""Disconnect from AWS, the S3 side (src/tidewater_s3/connect/leave.py): where the stack is on AWS's page, and taking
this computer's sign-in away.

Offline: the account is AWS's documentation account, the ids are made up, and the real openssl command works on files
in a temporary folder. Nothing here was run in AWS."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import pytest
from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3 import setup_steps as STEPS
from tidewater_s3.connect import leave as LEAVE
from tidewater_s3.settings import from_dict, load_settings
from tidewater_toolkit import testing as kit

ACCOUNT = kit.ACCOUNT
REGION = "eu-west-1"
ANCHOR_ID = "3f9c2a71-5b0e-4c1d-9a62-e0d4b7a81c55"
PROFILE_ID = "b81d04ce-7a23-4f6e-8c90-2d5f1e63a9b7"
VALUE_TEXT = f"tidewater-connect:2:{ACCOUNT}:{REGION}:{ANCHOR_ID}:{PROFILE_ID}:tidewater"

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")


def saved(tmp_path: Path, text: str = "") -> tuple:
    """A computer that connected and saved: its settings, the connection, the settings file, the service's file."""
    s = from_dict({"state_dir": str(tmp_path / "state")})
    C.certificate(s)
    connection = C.parse(VALUE_TEXT)
    path, aws_config = tmp_path / "settings.toml", tmp_path / "aws" / "config"
    path.write_text(text or f'# mine\nstate_dir = "{tmp_path / "state"}"\n', encoding="utf-8")
    C.save(connection, s, path=path, aws_config=aws_config)
    return s, connection, path, aws_config


# ------------------------------------------------------------ where the stack is

def test_the_link_lists_the_stack_named_tidewater_in_its_region():
    link = C.stack_link(REGION, "tidewater")
    parts = urlsplit(link)
    assert parts.scheme == "https" and parts.hostname == f"{REGION}.console.aws.amazon.com"
    assert parts.path == "/cloudformation/home" and parts.query == f"region={REGION}"
    assert parts.fragment.startswith("/stacks?filteringText=tidewater&")
    assert ACCOUNT not in link      # nothing of the account goes into the address


@pytest.mark.parametrize("region", ["", None, "cn-north-1", "us-gov-west-1", "eu-west-1#/x", "EU-WEST-1", 7])
def test_the_link_refuses_what_is_not_a_region(region):
    with pytest.raises(C.ConnectError) as e:
        C.stack_link(region, "tidewater")
    assert str(e.value) == LEAVE.BAD_REGION


# ------------------------------------------------------------ whether this computer is connected

def test_a_computer_that_saved_is_connected(tmp_path):
    s, connection, _, _ = saved(tmp_path)
    assert C.connected(s) == connection


def test_before_save_nothing_is_connected(tmp_path):
    s = from_dict({"state_dir": str(tmp_path / "state")})
    assert C.connected(s) is None
    C.certificate(s)        # the page before AWS made the certificate; nothing came back yet
    assert C.connected(s) is None


def test_a_sign_in_tw_s3_setup_made_is_not_the_stacks(tmp_path):
    """Setup's own machine identity has an id of its own; there is no stack to delete for it."""
    s = from_dict({"state_dir": str(tmp_path / "state")})
    C.certificate(s)
    folder = ID.folder_of(s)
    connection = C.parse(VALUE_TEXT)
    ID.write_aws_config(folder, REGION, connection.trust_anchor_arn, connection.profile_arn, connection.role_arn)
    assert ID.machine_id(folder) != connection.computer_id
    assert C.connected(s) is None
    before = sorted(p.name for p in folder.iterdir())
    with pytest.raises(C.ConnectError) as e:
        C.disconnect(s, path=tmp_path / "none.toml")
    assert str(e.value) == LEAVE.ANOTHER_WAY
    assert sorted(p.name for p in folder.iterdir()) == before       # left alone


# ------------------------------------------------------------ taking the sign-in away

def test_disconnect_takes_away_what_save_wrote(tmp_path):
    s, connection, path, aws_config = saved(tmp_path)
    folder = ID.folder_of(s)
    (Path(s.state_dir) / STEPS.RECORD).write_text("{}", encoding="utf-8")
    out = C.disconnect(s, path=path, aws_config=aws_config)
    assert out["was"] == connection.to_dict() and out["link"] == C.stack_link(REGION, "tidewater") and out["stack"] == "tidewater"
    assert out["settings"] == str(path) and out["service_sign_in"] == str(aws_config)
    # The sign-in file, the keys and the certificates are gone: this computer cannot sign in, stack or no stack.
    assert {ID.CA_KEY, ID.MACHINE_KEY} <= set(out["removed"]) and ID.AWS_CONFIG in out["removed"]
    assert not folder.exists() and not aws_config.exists()
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and "PRIVATE KEY" in p.read_text(errors="replace")]
    assert not (Path(s.state_dir) / STEPS.RECORD).exists()         # the tool's setup starts over
    after = load_settings(path, environ={})
    assert after.role_arn == "" and after.account_id == "" and after.kms_keys == {}
    assert after.regions == (REGION,)                              # where the buckets are stays
    assert C.connected(s) is None


def test_the_settings_file_as_it_was_is_kept_beside_it(tmp_path):
    s, _, path, aws_config = saved(tmp_path)
    before = path.read_text(encoding="utf-8")
    C.disconnect(s, path=path, aws_config=aws_config)
    copies = [p for p in tmp_path.glob("settings.toml.backup-*") if p.read_text(encoding="utf-8") == before]
    assert len(copies) == 1 and copies[0].name in path.read_text(encoding="utf-8")


def test_lines_someone_changed_since_are_left(tmp_path):
    s, _, path, aws_config = saved(tmp_path)
    other = f"arn:aws:iam::{ACCOUNT}:role/someone-elses"
    text = path.read_text(encoding="utf-8")
    assert f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets" in text
    path.write_text(text.replace(f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets", other), encoding="utf-8")
    C.disconnect(s, path=path, aws_config=aws_config)
    after = load_settings(path, environ={})
    assert after.role_arn == other and after.kms_keys == {}


def test_a_service_file_made_by_hand_is_left(tmp_path):
    s, _, path, aws_config = saved(tmp_path)
    by_hand = "[default]\nregion = eu-west-1\n[profile mine]\nregion = eu-west-1\n"
    aws_config.write_text(by_hand, encoding="utf-8")
    out = C.disconnect(s, path=path, aws_config=aws_config)
    assert out["service_sign_in"] is None and aws_config.read_text(encoding="utf-8") == by_hand


def test_disconnect_twice_changes_nothing_the_second_time(tmp_path):
    s, _, path, aws_config = saved(tmp_path)
    C.disconnect(s, path=path, aws_config=aws_config)
    text = path.read_text(encoding="utf-8")
    assert C.disconnect(s, path=path, aws_config=aws_config) == {
        "was": None, "link": "", "stack": "tidewater-s3", "settings": None, "service_sign_in": None, "removed": [],
        "read_deleted": True}
    assert path.read_text(encoding="utf-8") == text


def test_with_no_settings_file_the_sign_in_still_goes(tmp_path):
    s, _, path, _ = saved(tmp_path)
    path.unlink()
    out = C.disconnect(s, path=path)
    assert out["settings"] is None and out["removed"] and C.connected(s) is None


def test_a_certificate_made_before_aws_is_left_when_nothing_is_connected(tmp_path):
    s = from_dict({"state_dir": str(tmp_path / "state")})
    first = C.certificate(s)
    assert C.disconnect(s, path=tmp_path / "none.toml")["removed"] == []
    assert C.certificate(s) == first


def test_connecting_again_after_disconnect_makes_a_new_certificate(tmp_path):
    s, _, path, aws_config = saved(tmp_path)
    old = ID.ca_pem(ID.folder_of(s))
    C.disconnect(s, path=path, aws_config=aws_config)
    assert C.certificate(s) != old      # the old stack's trust anchor does not know this one: a new stack is needed


# ------------------------------------------------------------ connecting again, when an older setup file's role has more

class Stacks:
    """The account's stacks, as CloudFormation keeps them: a stack's name, and the role's and the key's names, which the
    setup file fixes, can each be there once. A stack that is refused leaves nothing."""

    def __init__(self) -> None:
        self.there: dict[str, dict] = {}

    def make(self, name: str, doc: dict) -> None:
        def names(d: dict) -> set:
            return {p[k] for r in d["Resources"].values() for p in (r["Properties"],) for k in ("RoleName", "AliasName") if k in p}
        if name in self.there or any(names(doc) & names(d) for d in self.there.values()):
            raise FileExistsError(name)
        self.there[name] = doc

    def may_read_the_budget(self) -> bool:
        return "budgets:ViewBudget" in str(self.there["tidewater"]["Resources"]["TidewaterRole"])


def test_an_older_connections_budget_permission_goes_only_with_its_stack(tmp_path):
    """Disconnect alone changes nothing in AWS: the older stack stays, and no new one can be made beside it."""
    older = C.document()
    [policy] = older["Resources"]["TidewaterRole"]["Properties"]["Policies"]
    policy["PolicyDocument"]["Statement"].append({"Sid": "ReadTidewaterBudget", "Effect": "Allow", "Action": [
        "budgets:ViewBudget"], "Resource": {"Fn::Sub": "arn:aws:budgets::${AWS::AccountId}:budget/tidewater-*"}})
    aws = Stacks()
    aws.make("tidewater", older)
    aws.make("tidewater-budget", {"Resources": {"Budget": {"Properties": {}}}})        # the console's file: its own stack
    s, _, path, aws_config = saved(tmp_path)
    C.disconnect(s, path=path, aws_config=aws_config)
    for name in ("tidewater", "another-name"):
        with pytest.raises(FileExistsError):
            aws.make(name, C.document())
    assert aws.may_read_the_budget()
    del aws.there["tidewater"]          # its owner, on AWS's page
    aws.make("tidewater", C.document())
    assert not aws.may_read_the_budget() and "tidewater-budget" in aws.there
    assert not [r for r in older["Resources"].values() if r["Type"].startswith(("AWS::S3", "AWS::Budgets"))]


# ------------------------------------------------------------ what deleting the stack leaves

def test_the_key_outlives_the_stack():
    """"The key stays too, so files locked with it can still be read." A try that failed leaves no key behind."""
    key = C.document()["Resources"]["BucketKey"]
    assert key["DeletionPolicy"] == "RetainExceptOnCreate" and key["UpdateReplacePolicy"] == "Retain"
    text = C.template()
    assert 'DeletionPolicy: "RetainExceptOnCreate"' in text and 'UpdateReplacePolicy: "Retain"' in text
    # Everything else goes with the stack: the role, this computer's sign-in and the key's other name.
    assert [n for n, r in C.document()["Resources"].items() if "DeletionPolicy" in r] == ["BucketKey"]


def test_the_open_code_says_agree_not_the_other_word():
    for p in (Path(LEAVE.__file__), Path(__file__)):
        text = p.read_text(encoding="utf-8").lower()
        assert "appro" + "ve" not in text and "appro" + "val" not in text, p.name
