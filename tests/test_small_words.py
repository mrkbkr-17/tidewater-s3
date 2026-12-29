"""Three small wordings: an access plan and its done card name the bucket, a public bucket's Details
name a button and no command, and Express is said once. Made-up account, offline."""

import json

from test_access_tab import PERSON, add, apply, plain, sample, tool  # noqa: F401
from test_acl_ownership_view import OFF, B, bucket, fact  # noqa: F401
from test_public_why import OPEN, here  # noqa: F401
from test_s3_round_trip import backend  # noqa: F401

from kept_people import who as who_is
from tidewater_s3 import reach as R
from tidewater_s3.metrics_card import NOT_EXPRESS
from tidewater_s3.page_words import explain

ROLE = "arn:aws:iam::111122223333:role/service/nightly-export"


def test_an_access_plan_and_its_done_card_name_the_bucket(tool, sample):  # noqa: F811
    name = plain(sample)
    given = add(tool, name, who_is("hana.sato"), "read-write", "reports")
    assert given["notes"][0] == f"This is for the bucket {name}."
    assert apply(tool, given)["result"]["message"] == (
        f"Access given on the bucket {name}, read back and every setting is as planned.")
    fields = {"principal": ROLE, "mode": "read", "folder": ""}
    apply(tool, tool.plan({"action": "grant", "bucket": name, "fields": fields}, PERSON))
    taken = tool.plan({"action": "revoke", "bucket": name, "fields": {**fields, "mode": "r"}}, PERSON)
    assert taken["notes"][0] == f"This is for the bucket {name}."
    assert apply(tool, taken)["result"]["message"].startswith(f"Access removed on the bucket {name}, read back")
    # Only these: other plans' notes start as before.
    other = tool.plan({"action": "change", "bucket": name, "fields": {"description": "Made up"}}, PERSON)
    assert other["steps"] and not any("This is for the bucket" in n for n in other["notes"])


def test_a_public_buckets_details_name_the_button_and_no_command(here):  # noqa: F811
    for block in (None, OFF):       # the bucket's block stops the policy; nothing stops it
        if block:
            here.put("BucketOwnerEnforced", block=block)
        here.policy(OPEN)
        page = here.page()
        details = fact(page, "Who can reach it")["details"]
        assert f"{R.REPAIR_BUTTON} on the bucket's page" in details
        assert "tw-s3 " not in details and "tw-s3 " not in fact(page, "Network")["details"]
        assert R.REPAIR_BUTTON in [a["label"] for a in page["actions"]]


def test_the_terminal_keeps_its_commands_and_the_account_block_note_drops_its_own():
    found = {"policy": {"Statement": [OPEN]}, "public_access_block": OFF, "tags": {}}
    from tidewater_s3.settings import Settings
    doc = R.reach_from(found, B, "us-east-1", Settings(), None)
    said = " ".join(R.for_pages(doc)["notes"])
    assert "tw-s3 check --fix-plan" in " ".join(doc["notes"]) and "tw-s3 setup" in " ".join(doc["notes"])
    assert "tw-s3 check" not in said and "tw-s3 setup" not in said
    assert "the account's own Block Public Access may still stop public access" in said


def test_express_is_said_once_on_the_page_and_on_the_request_numbers_card(tool, sample):  # noqa: F811
    rows = tool.page("buckets", {}, PERSON)["rows"]
    row = next(r for r in rows if r["key"].endswith("--x-s3"))
    assert row["details"].count("Express") == 1
    page = explain(tool.page(f"buckets/{row['key']}", {}, PERSON))
    assert json.dumps(page["facts"]).count("Express") == 1
    # The card is a form now (finding 1): one sentence with the name, then the word explained, without the name again.
    help = explain(tool._metrics_form())["fields"][0]["help"]
    assert help == (f"{NOT_EXPRESS} Express: the fastest storage, kept in one data center")
    assert help.count("S3 Express One Zone") == 1 and "Express" not in json.dumps(explain(tool._metrics_page()))
