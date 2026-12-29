"""The security review of the first check, the nightly check and the package in doctor and uninstall.
Offline: made-up folders and names."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import pytest
from conftest import ACCOUNT
from test_on_package import NoAws, package  # noqa: F401 (fixture)

from tidewater_s3 import denies as DENY
from tidewater_s3 import identity as ID
from tidewater_s3 import reach as REACH
from tidewater_s3.state import CHECK_FILE

on_linux = pytest.mark.skipif(os.name == "nt", reason="the Debian package is for Linux")
ANCHOR = f"arn:aws:rolesanywhere:us-east-1:{ACCOUNT}:trust-anchor/11111111-2222-3333-4444-aaaaaaaaaaaa"
PROFILE = f"arn:aws:rolesanywhere:us-east-1:{ACCOUNT}:profile/66666666-7777-8888-9999-bbbbbbbbbbbb"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/tidewater-buckets"


def stays(pkg) -> str:
    return pkg.run("uninstall", "--stays-in-aws", aws=NoAws())[1]


# ------------------------------------------------------------ finding 1: a policy that keeps the service busy for good

@pytest.mark.parametrize("call", [
    "from tidewater_s3.denies import judge; print(judge({'Effect': 'Deny', 'Principal': '*', 'Action': 's3:PutBucketTagging', "
    "'Resource': '*a' * 40 + 'b'}, 's3:PutBucketTagging', 'arn:aws:s3:::' + 'a' * 50, '', '1' * 12))",
    "from tidewater_s3.reach import _like; print(_like('*a' * 40 + 'b', 'a' * 60))"])
def test_a_bucket_policy_full_of_stars_is_read_at_once(call):
    # In a process of its own: the old matcher never came back, and could not be stopped from a thread.
    done = subprocess.run([sys.executable, "-c", call], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and done.stdout.strip() == "False", done.stderr


def test_the_wildcards_mean_what_they_meant():
    from tidewater_s3.openness import like
    texts = ["", "a", "ab", "abc", "aab", "s3:getobject", "a*c", "a[b]c", "a\nb"]
    patterns = ["", "*", "**", "?", "a", "a*", "*b", "a*c", "a?c", "*a*b*", "s3:*object", "s3:get*", "??", "a[b]c", "*?", "?*b", "a.c"]
    for text in texts:
        for pattern in patterns:
            body = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
            want = re.fullmatch(body, text, re.DOTALL) is not None
            assert like(text, pattern) is want, (text, pattern)
            assert DENY._like(text, pattern) is want and REACH._like(pattern, text) is want


# ------------------------------------------------------------ findings 2 to 5: what is said to stay in AWS

@on_linux
def test_a_person_is_never_told_that_nothing_is_there(package):  # noqa: F811
    out = stays(package)
    assert "never set up" not in out and "sudo -u tidewater-s3 tw-s3 uninstall --stays-in-aws" in out
    package.as_service()
    assert "never set up here" in stays(package) and "sudo -u" not in stays(package)


@on_linux
def test_what_a_half_made_setup_left_has_its_commands(package):  # noqa: F811
    package.as_service()
    keys = package.data / "state" / ID.FOLDER_NAME
    keys.mkdir()
    (keys / ID.MACHINE_ID).write_text("ab12cd34\n")
    (package.data / "state" / "setup-steps.json").write_text(json.dumps({
        "version": 1, "stage": "changes", "account": ACCOUNT, "region": "eu-west-1", "made": ["The role tidewater-buckets"],
        "choices": {"confidential": "yes", "access_logs": "no"}}))
    doc, parts = package.uninstall("--stays-in-aws")
    assert list(parts) == ["buckets", "machine", "role", "kms-keys"] and doc["account_id"] == ACCOUNT
    machine = " ".join(parts["machine"]["steps"])
    assert "list-trust-anchors --region eu-west-1" in machine and "ab12cd34" in machine and "us-east-1" not in machine
    assert any("--region eu-west-1" in s for s in parts["kms-keys"]["steps"])
    assert "a command for one that is not fails and changes nothing" in stays(package)


@on_linux
def test_every_role_the_settings_name_is_listed_without_the_tool(package):  # noqa: F811
    package.set_up(f'replication_role_arn = "arn:aws:iam::{ACCOUNT}:role/tidewater-s3-replication"\n'
                   f'backup_role_arn = "arn:aws:iam::{ACCOUNT}:role/tidewater-buckets-backup"\n'
                   f'org_role_arn = "arn:aws:iam::{ACCOUNT}:role/tidewater-buckets-org-read"\n'
                   'scan_buckets = ["made-up-dev-use1-ab12"]\n')
    package.as_service()
    parts = package.uninstall("--stays-in-aws")[1]
    ids = list(parts)
    assert {"replication-role", "backups", "org-role", "scan-role"} <= set(ids)
    assert ids.index("scan-role") < ids.index("role") > ids.index("backups")
    assert not [s for p in parts.values() for s in p["steps"] if s.startswith("tw-s3")]
    assert "delete-malware-protection-plan" in " ".join(parts["scan-role"]["steps"])
    assert "list-backup-plans" in " ".join(parts["backups"]["steps"])


@on_linux
def test_the_key_that_stays_after_a_remove_is_named(package):  # noqa: F811
    package.set_up()
    package.as_service()
    parts = package.uninstall()[1]
    assert "apt remove leaves that key" in parts["machine"]["note"]
    assert "the key" in next(s for s in parts["program"]["steps"] if "apt remove" in s)


# ------------------------------------------------------------ findings 6 and 7: the service's files, read by root or damaged

@on_linux
def test_only_the_services_own_user_reads_its_notes(package):  # noqa: F811
    """Root is not that user either, and would follow a link that user put there."""
    package.set_up()
    keys = package.data / "state" / ID.FOLDER_NAME
    keys.mkdir()
    (keys / ID.MACHINE_ID).write_text("ab12cd34\n")
    assert "ab12cd34" not in stays(package)
    package.as_service()
    assert "ab12cd34" in stays(package)


@on_linux
def test_the_services_files_cannot_steer_the_terminal(package):  # noqa: F811
    package.set_up()
    package.as_service()
    state = package.data / "state"
    (state / "setup-steps.json").write_text(json.dumps({"stage": "changes", "made": ["The role\x1b[2J\nsudo made-up"]}))
    (state / CHECK_FILE).write_text(json.dumps({"at": "2026-12-22T02:30:00Z", "result": {"buckets": [
        {"bucket": "ok-dev-use1-ab12", "status": "ok"}, {"bucket": "x\x1b[2J\nrm -r made-up", "status": "ok"}]}}))
    out = stays(package)
    assert "\x1b" not in out and "\nsudo made-up" not in out and "rm -r made-up" not in out and "ok-dev-use1-ab12" in out


@on_linux
@pytest.mark.parametrize("text", [
    b"credential_process = tidewater_s3 'never ends\n", b"\xff\n",
    f"region = us-east-1\ncredential_process = x --region us-east-1 --trust-anchor-arn {ANCHOR} "
    f"--profile-arn '{PROFILE}\x1b[2J' --role-arn {ROLE}\n".encode()], ids=["open quote", "not text", "control character"])
def test_a_damaged_sign_in_file_does_not_stop_the_list(package, text):  # noqa: F811
    package.set_up()
    package.as_service()
    keys = package.data / "state" / ID.FOLDER_NAME
    keys.mkdir()
    (keys / ID.AWS_CONFIG).write_bytes(text)
    out = stays(package)
    assert "PROFILE-ID" in out and "\x1b" not in out
