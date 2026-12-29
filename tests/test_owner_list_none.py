"""An account with no Identity Center says so. Offline, made-up names.

The setup file's role may read the Owner list now, so an account that has no Identity Center is asked and answers
with none. Before, that read "Identity Center did not answer the last time ... 0 people and 0 groups" with the words
for an unknown fault. Now the kept list is marked, and Settings > S3 and tw-s3 owners say it in one plain sentence.
The sentences wait for the owner's approval.
"""

from __future__ import annotations

import argparse
import io

from test_directory import NOW, Err, Pages, Raw, access, on
from test_naming_coverage import St
from tidewater_s3 import cli
from tidewater_s3 import console_settings as CS
from tidewater_s3 import directory as D
from tidewater_s3 import trouble as TR
from tidewater_s3.settings import from_dict
from tidewater_s3.state import State

SENTENCE = "No Identity Center was found for this AWS account, so there are no people or groups to list."


class NoStore(Raw):
    def get_paginator(self, name):
        self.log.append(name)
        return Pages([{"Instances": []}])


def none_for(service):
    return NoStore([])


def test_the_sentence_is_the_one_in_the_wording_table():
    assert D.NO_DIRECTORY == SENTENCE


def test_no_identity_center_is_kept_as_that_and_not_as_a_fault(tmp_path):
    state = State(tmp_path, clock=lambda: NOW)
    doc = D.refresh(on(tmp_path), state, none_for)
    assert doc["none"] is True and doc["why"] == SENTENCE and doc["error"] == "could not read Identity Center"
    assert doc["people"] == [] and doc["groups"] == {} and "at" not in doc
    assert D.cached(state)["none"] is True
    assert TR.UNKNOWN not in doc["why"]
    # Only the three list calls were tried, and nothing past the first: no store, so nothing to read.
    log = []
    D.refresh(on(tmp_path), State(tmp_path / "second", clock=lambda: NOW),
              lambda service: (log.append(service), NoStore(log))[1])
    assert log == ["sso-admin", "list_instances"]


def test_a_real_fault_is_still_a_fault_and_takes_the_mark_off(tmp_path):
    clock = [NOW]
    state = State(tmp_path, clock=lambda: clock[0])
    s = on(tmp_path)
    assert D.refresh(s, state, none_for)["none"] is True
    clock[0] += 25 * 3600
    bad = access([], fail=Err())
    doc = D.refresh(s, state, lambda x: bad.client(x, "us-east-1"))
    assert "none" not in doc and doc["error"] == "could not read Identity Center" and doc["why"] != SENTENCE
    clock[0] += 25 * 3600
    good = access([])
    doc = D.refresh(s, state, lambda x: good.client(x, "us-east-1"))
    assert "none" not in doc and "error" not in doc and doc["groups"]


def test_settings_says_it_plainly_and_names_where_it_looked():
    s = from_dict({"owner_directory": "identity-center", "regions": ["eu-west-1"]})
    kept = {"people": {}, "groups": {}, "error": "could not read Identity Center", "why": SENTENCE, "none": True}
    line = {x["label"]: x for x in CS.status_lines(s, St(), directory=kept)}["Owner list"]
    assert line["tone"] == "attention" and line["line"] == SENTENCE
    assert line["details"] == ("Tidewater looked in eu-west-1. If Identity Center is in another AWS region, enter that region in "
                               "the setting identity_center_region. If you have no Identity Center, switch off “Owner list from "
                               "Identity Center”.")
    assert "did not answer" not in line["line"] and "ReadOwnerDirectory" not in line["details"]
    there = from_dict({"owner_directory": "identity-center", "regions": ["eu-west-1"], "identity_center_region": "us-east-2"})
    assert {x["label"]: x for x in CS.status_lines(there, St(), directory=kept)}["Owner list"]["details"].startswith(
        "Tidewater looked in us-east-2.")
    # A fault that is not this one reads as before, and a mark that is not true (a file changed by hand) counts for nothing.
    for other in ({**kept, "none": "yes"}, {k: v for k, v in kept.items() if k != "none"}):
        line = {x["label"]: x for x in CS.status_lines(s, St(), directory=other)}["Owner list"]
        assert line["line"].startswith("Identity Center, AWS's sign-in service for people, did not answer the last time")
    # Switched off, nothing is said at all.
    assert "Owner list" not in {x["label"] for x in CS.status_lines(from_dict({}), St(), directory=kept)}


def test_tw_s3_owners_says_it_too(tmp_path, monkeypatch):
    class Aws:
        def client(self, service, region=None):
            return NoStore([])
    monkeypatch.setattr(cli.GUARD, "guarded", lambda aws, settings: aws)
    out = io.StringIO()
    assert cli._owners(argparse.Namespace(json=False), on(tmp_path), out, io.StringIO(), Aws()) == 0
    assert out.getvalue().startswith(f"Note: could not read Identity Center; showing the list from never. {SENTENCE}\n")
