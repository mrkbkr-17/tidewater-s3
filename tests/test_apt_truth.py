"""What apt says is still in AWS when the package goes, after Connect AWS and after Disconnect from AWS.
Offline: AWS's documentation account, made-up ids, the package's folders in a temporary folder."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from conftest import ACCOUNT
from test_on_package import RESULT, NoAws, package  # noqa: F401 (fixture)

from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3 import uninstall as UNINSTALL
from tidewater_s3.connect import saved as SAVED
from tidewater_s3.settings import load_settings
from tidewater_s3.state import State

ROOT = Path(__file__).resolve().parents[1]
ANCHOR_ID = "3f9c2a71-5b0e-4c1d-9a62-e0d4b7a81c55"
PROFILE_ID = "b81d04ce-7a23-4f6e-8c90-2d5f1e63a9b7"
SIGN_IN = "tidewater-buckets-machine-b81d04ce"
NEVER = "never set up"

pytestmark = [pytest.mark.skipif(os.name == "nt", reason="the Debian package is for Linux"),
              pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")]


def connect(pkg, region="eu-west-1", stack="tidewater"):
    pkg.as_service()
    s = load_settings(pkg.etc, environ={})
    C.certificate(s)
    C.save(C.parse(f"tidewater-connect:2:{ACCOUNT}:{region}:{ANCHOR_ID}:{PROFILE_ID}:{stack}"), s, path=pkg.etc,
           aws_config=pkg.data / "aws" / "config")
    return load_settings(pkg.etc, environ={})


def disconnect(pkg):
    return C.disconnect(load_settings(pkg.etc, environ={}), path=pkg.etc, aws_config=pkg.data / "aws" / "config")


def note(pkg) -> Path:
    return pkg.data / "state" / SAVED.LEFT_FILE


def stays(pkg) -> str:
    code, out = pkg.run("uninstall", "--stays-in-aws", aws=NoAws())
    assert code == 0
    assert out.isascii() and len(out) < 8000        # postrm shows no other character and no more than this
    return out


@pytest.fixture
def connected(package):  # noqa: F811
    connect(package)
    State(package.data / "state").save_check(RESULT)
    return package


# ------------------------------------------------------------ connected: the stack is named

def test_the_list_names_the_stack_and_what_it_holds(connected):
    doc, parts = connected.uninstall("--stays-in-aws")
    assert list(parts) == ["buckets", "stack", "kms-keys"] and "about" not in doc
    assert parts["stack"]["names"] == ["stack tidewater (eu-west-1)", "role tidewater-buckets", "profile tidewater-buckets-connect",
                                       f"trust anchor {SIGN_IN}", "alias/tidewater-buckets"]
    assert parts["stack"]["steps"] == ["aws cloudformation delete-stack --stack-name tidewater --region eu-west-1"]
    assert "apt remove leaves that key" in parts["stack"]["note"]
    text = stays(connected)
    assert f"profile {SIGN_IN}" not in text and "delete-role" not in text and "delete-profile" not in text


def test_scanning_is_named_only_where_it_can_be_on(connected):
    assert "scanning" not in connected.uninstall()[0]["not_listed"] and "canning" not in stays(connected)
    disconnect(connected)
    assert "scanning" not in connected.uninstall()[0]["not_listed"] and "canning" not in stays(connected)
    connected.etc.write_text('scan_buckets = ["crm-dev-use1-ab12"]\n' + connected.etc.read_text(encoding="utf-8"), encoding="utf-8")
    assert "scanning" in connected.uninstall()[0]["not_listed"]


def test_the_names_are_the_ones_the_setup_file_makes(connected):
    made = C.document()["Resources"]
    names = " ".join(connected.uninstall("--stays-in-aws")[1]["stack"]["names"])
    for resource, key in (("TidewaterRole", "RoleName"), ("ThisComputerProfile", "Name"), ("BucketKeyAlias", "AliasName")):
        assert made[resource]["Properties"][key] in names
    assert json.dumps(made["ThisComputer"]["Properties"]["Name"]).count("tidewater-buckets-machine-") == 1


def test_the_list_with_the_tool_still_here_names_the_stack_too(connected):
    parts = connected.uninstall()[1]
    assert "machine" not in parts and "role" not in parts
    ids = list(parts)
    assert ids[:2] == ["service", "buckets"] and ids[-1] == "program" and ids.index("backups") < ids.index("stack")
    assert "tidewater-buckets-connect" in " ".join(parts["stack"]["names"])


def test_a_stack_with_another_name(package):  # noqa: F811
    connect(package, stack="my-own-name")
    assert "--stack-name my-own-name " in stays(package)
    disconnect(package)
    assert "--stack-name my-own-name " in stays(package) and "named tidewater" not in stays(package)


def test_a_key_in_another_region_is_listed_beside_the_stacks(connected):
    text = connected.etc.read_text(encoding="utf-8")
    arn = f'"arn:aws:kms:eu-west-1:{ACCOUNT}:alias/tidewater-buckets"'
    assert text.count(arn) == 1
    connected.etc.write_text(text.replace(arn, arn + ', us-east-1 = ' + arn.replace("eu-west-1", "us-east-1")), encoding="utf-8")
    parts = connected.uninstall("--stays-in-aws")[1]
    assert parts["other-kms-keys"]["names"] == ["alias/tidewater-buckets (us-east-1)"]


# ------------------------------------------------------------ after a disconnect

def test_after_a_disconnect_the_same_things_are_named(connected):
    before = connected.uninstall("--stays-in-aws")[1]
    disconnect(connected)
    doc, after = connected.uninstall("--stays-in-aws")
    assert list(after) == list(before) and after["buckets"] == before["buckets"]
    assert after["stack"]["names"] == before["stack"]["names"] and after["kms-keys"] == before["kms-keys"]
    assert "whoever has this computer's key" not in after["stack"]["note"]      # the disconnect deleted it
    assert re.search(r"disconnected from AWS on \d{4}-\d\d-\d\d\. That deleted nothing in AWS", doc["about"])
    text = stays(connected)
    assert NEVER not in text and "crm-dev-use1-ab12" in text and "gone-dev-use1-ab12" not in text
    assert "tw-s3 " not in " ".join(connected.uninstall()[1]["buckets"]["steps"])


def test_the_note_holds_names_only_and_only_its_owner_reads_it(connected):
    disconnect(connected)
    text = note(connected).read_text(encoding="utf-8")
    assert ACCOUNT not in text and "arn:" not in text and "PRIVATE" not in text
    assert note(connected).stat().st_mode & 0o077 == 0
    assert json.loads(text)["left"][0]["buckets"] == ["crm-dev-use1-ab12"]


def test_the_buckets_are_named_when_the_last_check_is_gone(connected):
    disconnect(connected)
    (connected.data / "state" / "last-check.json").unlink(missing_ok=True)      # Disconnect deletes it itself (kept_reads.py)
    assert "s3://crm-dev-use1-ab12" in stays(connected)


def test_a_disconnect_that_cannot_keep_the_note_takes_nothing_away(connected, monkeypatch):
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr("tidewater_s3.connect.leave.keep_left", full)
    with pytest.raises(OSError):
        disconnect(connected)
    assert C.connected(load_settings(connected.etc, environ={})) is not None


def test_connected_again_the_stack_is_listed_once_and_the_earlier_one_is_said(connected):
    disconnect(connected)
    connect(connected)
    State(connected.data / "state").save_check({**RESULT, "buckets": [{"bucket": "new-dev-use1-ab12", "status": "ok"}]})
    doc, parts = connected.uninstall("--stays-in-aws")
    assert "about" not in doc and len(parts["stack"]["steps"]) == 1
    assert "in another AWS account" in parts["stack"]["note"] and "Its buckets then: crm-dev-use1-ab12." in parts["stack"]["note"]
    assert "crm-dev-use1-ab12" not in " ".join(parts["buckets"]["names"])


def test_two_disconnects_in_two_regions_are_both_listed(connected):
    disconnect(connected)
    connect(connected, region="us-east-1")
    disconnect(connected)
    steps = connected.uninstall("--stays-in-aws")[1]["stack"]["steps"]
    assert [s.rsplit(" ", 1)[1] for s in steps] == ["eu-west-1", "us-east-1"]


@pytest.mark.parametrize("raw", [b"{", b"[]", b'{"left": [{}]}', b'{"left": [{"stack": "x; rm -r made-up"}]}', bytes([255])])
def test_a_damaged_note_is_said_and_never_read_as_nothing(connected, raw):
    disconnect(connected)
    note(connected).write_bytes(raw)
    out = stays(connected)
    assert "note of what is there is damaged" in out and NEVER not in out and "rm -r" not in out


def test_a_bucket_name_in_the_note_cannot_steer_the_terminal(connected):
    disconnect(connected)
    doc = json.loads(note(connected).read_text(encoding="utf-8"))
    doc["left"][0]["buckets"].append(chr(27) + "[2J" + chr(10) + "rm -r made-up")
    note(connected).write_text(json.dumps(doc), encoding="utf-8")
    assert chr(27) not in stays(connected) and "rm -r" not in stays(connected)


@pytest.mark.parametrize("state", ["connected", "disconnected"])
def test_the_printed_list_word_for_word(package, state):  # noqa: F811
    """The same list a purge of the built package printed in a throwaway container (the job's handoff folder)."""
    package.as_service()
    s = load_settings(package.etc, environ={})
    C.certificate(s)
    C.save(C.parse(f"tidewater-connect:2:{ACCOUNT}:us-east-1:346e6f4e-165b-4549-9580-d8477b64ea1f:"
                   "6a3d0f21-81b0-4a9a-8790-0f0f4877e66f:tidewater"), s, path=package.etc)
    names = ("payroll-dev-use1-n6y8", "photos-dev-use1-7584", "sales-dev-use1-b7vk")
    State(package.data / "state").save_check({**RESULT, "buckets": [{"bucket": b, "status": "ok"} for b in names]})
    if state == "disconnected":
        disconnect(package)
    out = re.sub(r"on \d{4}-\d\d-\d\d\.", "on DATE.", stays(package))
    assert out.strip() == (ROOT / "tests" / "fixtures" / "apt-stays" / f"{state}.txt").read_text(encoding="utf-8").strip()


# ------------------------------------------------------------ neither

def test_a_connection_begun_and_not_finished_is_not_never(package):  # noqa: F811
    package.as_service()
    C.certificate(load_settings(package.etc, environ={}))
    out = stays(package)
    assert "begun on this computer and not finished" in out and NEVER not in out


def test_a_person_who_may_not_read_the_ids_is_told_about_the_stack(package):  # noqa: F811
    package.set_up()
    assert UNINSTALL.WHICH_STACK in package.uninstall("--stays-in-aws")[1]["machine"]["note"]


def test_where_the_stack_is_not_known_only_s3s_own_is_named(package):  # noqa: F811
    """The one sentence names the stack S3's setup file makes, and never the older one that may hold all tools."""
    from tidewater_s3.connect import tpl
    package.as_service()
    C.certificate(load_settings(package.etc, environ={}))
    said = stays(package)
    assert UNINSTALL.WHICH_STACK in said and UNINSTALL.WHICH_STACK in UNINSTALL.LEFT_DAMAGED
    assert f"named {tpl.STACK_NAME}." in UNINSTALL.WHICH_STACK and f"named {tpl.OLD_STACK_NAME}." not in said


# ------------------------------------------------------------ what stays on this computer, and AWS's own bucket

@pytest.mark.parametrize("state", ["never", "connected", "disconnected"])
def test_what_stays_on_this_computer_ends_the_list(package, state):  # noqa: F811
    package.as_service()
    if state != "never":
        connect(package)
    if state == "disconnected":
        disconnect(package)
    for out in (stays(package), package.run("uninstall", aws=NoAws())[1]):
        end = out[out.index("This stays on this computer:"):]
        assert "sudo userdel tidewater" in end and "system log" in end and "account number" in end
        assert "sudo apt purge tidewater-s3 deletes them" in end and "[AWS]" not in end
        assert ACCOUNT not in end
    assert (NEVER in stays(package)) == (state == "never")


def test_the_bucket_aws_made_for_the_setup_file_is_named_with_the_stack_only(connected):
    assert stays(connected).count("cf-templates-") == 1
    disconnect(connected)
    assert stays(connected).count("cf-templates-") == 1
    assert "`cf-templates-`" in (ROOT / "docs" / "connect-aws.md").read_text(encoding="utf-8")


def test_the_list_deletes_no_note_and_no_settings(connected):
    disconnect(connected)
    before = {p: p.read_bytes() for p in connected.data.rglob("*") if p.is_file()}
    stays(connected)
    assert before == {p: p.read_bytes() for p in connected.data.rglob("*") if p.is_file()} and connected.etc.is_file()


# ------------------------------------------------------------ the documents

def test_a_second_stack_stops_and_both_documents_say_so():
    """The role's and the key's names are fixed in the setup file, and an account holds one of each name."""
    made = C.document()["Resources"]
    assert made["TidewaterRole"]["Properties"]["RoleName"] == "tidewater-buckets"
    assert made["BucketKeyAlias"]["Properties"]["AliasName"] == "alias/tidewater-buckets"
    for name in ("README.md", "docs/connect-aws.md"):
        text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
        assert "AWS refuses a second stack in the same account, because the role `tidewater-buckets` already exists" in text, name
        assert "never clash" not in text and "tidewater-this-computer" not in text, name
        assert "`tidewater-buckets-connect`" in text and "`tidewater-buckets-machine-…`" in text, name
