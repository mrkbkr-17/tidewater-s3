"""Setup's and a new bucket's previews in plain words, and --details for the exact calls: the calls
alone were too hard to read."""

from __future__ import annotations

import io
import json

from tidewater_s3 import plan_words as WORDS
from tidewater_s3.cli import main
from tidewater_s3.settings import Settings
from tidewater_s3.setup import DENIED


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue()


def test_setups_first_screen_is_short_and_names_no_aws_call():
    code, text = run("setup", "--offline")
    assert code == 0 and len(text.splitlines()) < 30
    for jargon in ("CreateRole", "PutRolePolicy", '"Statement"', "arn:aws"):
        assert jargon not in text
    assert "This makes:" in text and "What it can never do:" in text and "add --details" in text


def test_details_shows_every_call():
    _, text = run("setup", "--offline", "--details")
    doc = json.loads(run("setup", "--offline", "--json")[1])
    for call in doc["plan"]["calls"]:
        assert call["operation"] in text


def test_what_the_role_can_never_do_is_what_its_policy_denies():
    """The words promise that the role cannot read, add, change or delete files: the policy must deny each."""
    text = run("setup", "--offline")[1]
    assert "Read, add, change or delete your files itself" in text
    assert {"s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*"} <= set(DENIED)
    doc = json.loads(run("setup", "--offline", "--json")[1])
    policy = next(c["parameters"]["PolicyDocument"] for c in doc["plan"]["calls"] if c["operation"] == "PutRolePolicy")
    policy = json.loads(policy) if isinstance(policy, str) else policy
    denied = [a for s in policy["Statement"] if s["Effect"] == "Deny" for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])]
    assert {"s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*"} <= set(denied)


def test_brief_leaves_out_only_the_details():
    calls = [{"service": "s3", "operation": "CreateBucket", "purpose": "Create the bucket", "parameters": {"Bucket": "b"}}]
    full = "\n".join(["Before", *WORDS.plan_lines(calls), "After"])
    short = WORDS.brief(full)
    assert "To see the exact AWS call, add --details." in short and "parameters" not in short
    assert short.startswith("Before") and short.endswith("After")
    assert WORDS.brief(short) == short


def test_a_plan_the_plain_lines_cannot_say_is_shown_step_by_step():
    base = ("new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--offline")
    lock = run(*base, "--object-lock", "governance", "--lock-days", "30")[1]
    assert WORDS.STEPS_HEAD in lock and "Object lock" in lock
    assert WORDS.STEPS_HEAD not in run(*base)[1]


def test_a_storage_choice_of_ones_own_keeps_its_notes():
    text = run("new", "--owner", "sales", "--environment", "dev", "--sensitivity", "internal", "--offline",
               "--storage", "GLACIER:90")[1]
    assert "must be restored before reading" in text


def test_settings_default():
    assert Settings().never_delete is True
