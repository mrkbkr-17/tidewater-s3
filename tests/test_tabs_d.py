"""The Buckets, Regions and Table buckets tabs: the header pills, and a row's words and size (tabs_d.py). Their cards and
rows: test_tabs_needs.py. Made-up buckets only; nothing reaches AWS."""

from __future__ import annotations

from dataclasses import replace

from test_overview_d import NOW, hist, inputs
from tidewater_s3 import overview as OV
from tidewater_s3 import tabs_d as T
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

ME = Person(id="mark")


def make(tmp_path, **changes):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path)
    return BucketsTool(replace(sm.settings, **changes), sm.aws, sm.state, clock=lambda: NOW.timestamp())


def test_an_incomplete_check_is_the_same_amber_pill_on_every_tab(tmp_path):
    tool = make(tmp_path)
    tool.state.save_outside("us-east-1", None)
    pills = [tool.page(p, {}, ME)["head"]["check"] for p in ("overview", "buckets", "regions")]
    assert pills[0] == pills[1] == pills[2]
    assert pills[0]["tone"] == "attention" and ("Check not complete: AWS's change history (CloudTrail) could not all be "
                                                "read") in pills[0]["text"]
    result = tool.state.last_check()["result"]
    tool.state.save_check({**result, "buckets": [{**b, "status": "ok"} for b in result["buckets"]]})
    for head in (tool._overview()["head"], tool._list()["head"]):
        assert head["check"]["tone"] == "attention" and head["check"]["text"] == ("Check not complete: AWS's change history (CloudTrail) could "
                                                                                  "not all be read")


def test_an_unmeasured_bucket_is_never_a_zero():
    i = inputs({"buckets": {}}, ["a", "b"])
    c = OV.counts(i.result, i.history)
    assert T.size_words(T.bucket_gb(i.history, c, "a")) == "not measured yet"


def test_an_empty_bucket_is_a_zero_once_measured():
    i = inputs(hist({"a": (0, 0, 0.02)}), ["a"])
    assert T.size_words(T.bucket_gb(i.history, OV.counts(i.result, i.history), "a")) == "0 B"


def test_row_line_leaves_out_what_is_not_known():
    assert T.row_line(" a\nb ", None, "", 5, "us-east-1") == "a b · us-east-1"
