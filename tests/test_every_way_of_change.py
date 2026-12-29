"""How every kind of plan is applied, held word for word: each kind's calls to AWS in their order (the reads too), and what
the result says when all goes well and when it does not. The plan is the same in each run; what AWS does differs:

  done            all goes well
  again           the same plan a second time, once it was made
  nothing         the plan made anew once it was made: nothing is left to do, or the reason no plan is made
  tag             somebody changed a tag of the bucket since the plan
  gone            the bucket went since the plan
  no-access       the program gave no way to the other AWS services
  refused K       AWS refuses the K-th change
  no-answer K     no answer comes to the K-th change
  not-ready K     the K-th change is told that the bucket is not there (yet), each time
  lost K          AWS says yes to the K-th change and does not make it, so reading back differs
  no-look         every read after the last change is refused
  read N          the N-th read is refused

The answers are in fixtures/every_way_of_change.json, written on the code from before the shared way of making a change.
After a change people are meant to see: TW_S3_WRITE_WAYS=1 pytest tests/test_every_way_of_change.py, and read the diff.
Made-up account (sample mode); offline."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import pytest
from test_partial_failure_replay import CASES, CHEN, NEW, NOW, PERSON, SampleAws, SampleError, WRITES, _sample
from test_partial_failure_replay import no_aws  # noqa: F401  (a fixture)

from tidewater_s3 import empty as EMPTY
from tidewater_s3 import undo as UNDO
from tidewater_s3.apply import apply_plan
from tidewater_s3.plan import ACTIONS, Plan
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.web import BucketsTool

DAY = "2026-12-28"     # the day the answers were written: some plans put the day in a tag, so in their calls too
KEPT = Path(__file__).parent / "fixtures" / "every_way_of_change.json"
WRITE = os.environ.get("TW_S3_WRITE_WAYS") == "1"
LETTERS = str.maketrans("0123456789", "ghijklmnop")     # a checksum of digits alone can look like an account's number

ONE_CALL = {
    "notify": {"action": "notify", "bucket": CHEN, "fields": {"target": "arn:aws:sqs:us-east-1:111122223333:incoming",
                                                               "event": "created"}},
    "cors": {"action": "cors", "bucket": CHEN, "fields": {"shape": "read", "origins": "https://www.example.com"}},
    "tiering": {"action": "tiering", "bucket": CHEN, "fields": {"choice": "on"}},
    "inventory": {"action": "inventory", "bucket": CHEN, "fields": {"frequency": "weekly"}},
    "limit": {"action": "limit", "bucket": CHEN, "fields": {"limit_gb": "50"}},
    "metrics": {"action": "metrics", "bucket": CHEN, "fields": {"on": True}},
    "lens": {"action": "lens", "fields": {"on": False}},
}
NEW_BUCKET = "exports-dev-use1-t3st"


def _new_bucket(tool):
    doc = tool.plan({"type": "s3_bucket", "action": "create", "fields": NEW}, PERSON)
    assert doc["bucket"] == NEW_BUCKET and tool.apply({"plan": doc["plan"]}, PERSON)["status"] == "done"


def _lens_is_on(tool):
    doc = tool.plan({"type": "s3_bucket", "action": "lens", "fields": {"on": True}}, PERSON)
    assert tool.apply({"plan": doc["plan"], "confirm": doc.get("confirm_name")}, PERSON)["status"] == "done"


BODIES = {name: (setup, body) for name, (setup, body, _ops) in CASES.items()} | {k: (None, b) for k, b in ONE_CALL.items()} | {
    "delete": (_new_bucket, {"action": "delete", "bucket": NEW_BUCKET}),
    # "lens" above turns off what is not on, so it makes no call; these two make theirs.
    "lens-on": (None, {"action": "lens", "fields": {"on": True}}), "lens-off": (_lens_is_on, {"action": "lens", "fields": {"on": False}})}


class ReadTimeoutError(Exception):
    """Named as botocore's: no answer came."""


class Watched(SampleAws):
    """The made-up AWS that keeps every call and does one thing wrong: way is (what, which)."""

    def __init__(self, inner, way):
        super().__init__(inner.world, inner.members)
        self.log, self.way, self.writes, self.reads = [], way, 0, 0

    def trouble(self, name):
        """Raise what this way asks for at this call; True when the call is to be said yes to and not made."""
        what, which = self.way
        write = name.startswith(WRITES)
        if write:
            self.writes += 1
            if which == self.writes or (what == "not-ready" and self.writes > which):
                if what == "refused":
                    raise SampleError("AccessDenied", "made-up refusal")
                if what == "no-answer":
                    raise ReadTimeoutError("made-up silence")
                if what == "not-ready":
                    raise SampleError("NoSuchBucket", "made-up delay")
                return what == "lost"
            return False
        self.reads += 1
        if (what == "read" and which == self.reads) or (what == "no-look" and self.writes == which):
            raise SampleError("SlowDown", "made-up refusal")
        return False

    def client(self, service, region):
        real, me = super().client(service, region), self

        class Client:
            def __getattr__(self, name):
                fn = getattr(real, name)
                if not callable(fn) or name.startswith("_") or name in ("get_paginator", "can_paginate"):
                    return fn

                def call(**params):
                    me.log.append([service, region, name, json.loads(json.dumps(params, default=str))])
                    return {} if me.trouble(name) else fn(**params)
                return call
        return Client()


def _clean(value, folder):
    """Without the names that differ on each run: the test's folder and the time in the undo note's name."""
    if isinstance(value, dict):     # an AWS request's number and time, for a support case: only that they are there
        value = {k: bool(v) if k in ("support", "details", "undo_file") else _clean(v, folder) for k, v in value.items()}
    elif isinstance(value, list):
        value = [_clean(v, folder) for v in value]
    text = json.dumps(value, sort_keys=True, default=str).replace(str(folder), "FOLDER").replace("sample-job-", "JOB")
    return json.loads(re.sub(r"\d{8}T\d{6}Z?|\d{4}-\d\d-\d\d[T ]\d\d:\d\d[\d:.+Z]*", "TIME", text))


class Case:
    """One kind of plan, planned once in a made-up account; every run starts from that account again."""

    def __init__(self, name, folder):
        self.folder, (setup, body) = folder, BODIES[name]
        self.sm = _sample(folder)
        self.tool = BucketsTool(self.sm.settings, self.sm.aws, self.sm.state, clock=lambda: NOW.timestamp())
        if setup:
            setup(self.tool)
        self.body = {"type": "s3_bucket", **body}
        doc = self.tool.plan(self.body, PERSON)
        self.plan, self.confirm = Plan.from_dict(doc["plan"]), doc.get("confirm_name")
        self.start = self.state()

    def state(self):
        return copy.deepcopy({k: v for k, v in vars(self.sm.aws.world).items() if k not in ("now", "one_call")})

    def back(self, state):
        vars(self.sm.aws.world).update(copy.deepcopy(state))

    def run(self, what="done", which=0, plan=None, access=True):
        """(what is kept of the result, the calls to AWS)."""
        shutil.rmtree(UNDO.folder_for(self.sm.settings.state_dir), ignore_errors=True)
        plan, aws = plan or self.plan, Watched(self.sm.aws, (what, which))
        sleeps, told = [], []
        result = apply_plan(plan, aws.client("s3", plan.region), self.sm.aws.account_id(), settings=self.tool.s, sleep=sleeps.append,
                            on_call=told.append, confirm=self.confirm, kms_for=lambda r: aws.client("kms", r),
                            target_for=(lambda service, r: aws.client(service, r)) if access else None)
        assert told == result.calls or result.status == "refused", "each call is told as it is made"
        doc = {**result.to_dict(), "kind": result.kind, "sleeps": sleeps}
        doc.pop("plan_checksum"), doc.pop("bucket"), doc.pop("region")
        log = _clean(aws.log, self.folder)
        if plan.action == "delete":     # whether other buckets still use it is asked of several at once, in no fixed order
            log.sort(key=json.dumps)
        doc["aws"] = [len(log), hashlib.sha256(json.dumps(log).encode()).hexdigest()[:16].translate(LETTERS)]
        return _clean(doc, self.folder), aws

    def ways(self):
        """Every way this plan can go, by name."""
        out = {}
        out["done"], aws = self.run()
        out["done"]["calls to AWS"] = [f"{s} {n}" for s, _r, n, _p in aws.log]
        made, writes, reads = self.state(), aws.writes, aws.reads
        out["again"] = self.run()[0]
        self.back(made)
        try:
            anew = Plan.from_dict(self.tool.plan(self.body, PERSON)["plan"])
        except PlanRefused as e:
            out["nothing"] = {"no plan": _clean(e.problems, self.folder)}
        else:
            out["nothing"] = self.run(plan=anew)[0] | {"planned": [c.operation for c in anew.calls]}
        bucket = self.plan.bucket
        for name, spoil in (("tag", self.other_tag), ("gone", lambda b: self.sm.aws.world.buckets.pop(b))):
            self.back(self.start)
            if bucket in self.sm.aws.world.buckets:
                spoil(bucket)
                out[name] = self.run()[0]
        self.back(self.start)
        out["no-access"] = self.run(access=False)[0]
        for what in ("refused", "no-answer", "not-ready", "lost"):
            for k in range(1, writes + 1):
                self.back(self.start)
                out[f"{what} {k}"] = self.run(what, k)[0]
        self.back(self.start)
        out["no-look"] = self.run("no-look", writes)[0]
        for n in range(1, reads + 1):
            self.back(self.start)
            out[f"read {n}"] = self.run("read", n)[0]
        return out

    def other_tag(self, bucket):
        tags = self.sm.aws.world.buckets[bucket]["config"].setdefault("tagging", {"TagSet": []})["TagSet"]
        tags.append({"Key": "ByHand", "Value": "yes"})


@pytest.mark.parametrize("name", BODIES)
def test_each_way_a_plan_can_go_is_as_it_was(name, no_aws, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(EMPTY, "today", lambda: DAY)
    case = Case(name, tmp_path)
    try:
        found = case.ways()
    finally:
        case.sm.close()
    kept = json.loads(KEPT.read_text(encoding="utf-8")) if KEPT.exists() else {}
    if WRITE:
        # A line for each way, so a change shows as the lines it is about.
        rows = ",\n".join(f' {json.dumps(k)}: {{\n' + ",\n".join(f"  {json.dumps(w)}: {json.dumps(d, sort_keys=True)}" for w, d in v.items())
                          + "}" for k, v in sorted({**kept, name: found}.items()))
        KEPT.write_text(f"{{\n{rows}\n}}\n", encoding="utf-8")
        return
    want = kept[name]
    assert list(found) and sorted(found) == sorted(want)
    for way, doc in found.items():
        assert doc == want[way], f"{name}, {way}"


def test_every_kind_of_plan_is_here():
    assert {body["action"] for _setup, body in BODIES.values()} == set(ACTIONS)
