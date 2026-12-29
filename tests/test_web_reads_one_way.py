"""The pages of one bucket that read it from AWS first: what each answers when that read fails, at each read and for each
kind of failure, and when the bucket is not one to show; and the buttons of another account's bucket, each with that
account. Held in fixtures/web_reads.json, written on the code from before the shared read.
After a change people are meant to see: TW_S3_WRITE_WAYS=1 pytest tests/test_web_reads_one_way.py, and read the diff.
Made-up account; offline."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_partial_failure_replay import CHEN, NOW, PERSON, SampleAws, SampleError, _sample
from test_partial_failure_replay import no_aws  # noqa: F401  (a fixture)
from test_web_coverage import MEMBER_BUCKET

from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import HttpError

KEPT = Path(__file__).parent / "fixtures" / "web_reads.json"
WRITE = os.environ.get("TW_S3_WRITE_WAYS") == "1"
NOT_OURS, NOT_THERE, EXPRESS = "old-website-backup-2019", "no-such-bucket-here", "example-cache--use1-az4--x-s3"
READS = 4       # the first reads of a page: where the bucket is, and its settings

PAGES = {
    "mfa-delete": lambda t, b: t.page(f"buckets/{b}/mfa-delete", {}, PERSON),
    "access-points": lambda t, b: t.page(f"buckets/{b}/access-points", {}, PERSON),
    "access-point": lambda t, b: t.page(f"buckets/{b}/access-points/some-point", {}, PERSON),
    "who": lambda t, b: t.page(f"buckets/{b}/who", {}, PERSON),
    "storage": lambda t, b: t.page(f"buckets/{b}/storage", {}, PERSON),
    "access": lambda t, b: t.page(f"buckets/{b}/access", {}, PERSON),
    "files": lambda t, b: t._files(b, {}),
    "a files call": lambda t, b: t._file_bucket(b),
}


class Failing(SampleAws):
    """The made-up AWS whose n-th read is refused with a code (n 0: none is)."""

    def __init__(self, inner):
        super().__init__(inner.world, inner.members)
        self.n, self.code, self.seen = 0, "", 0

    def client(self, service, region):
        real, me = super().client(service, region), self

        class Client:
            def __getattr__(self, name):
                fn = getattr(real, name)
                if not callable(fn) or name.startswith("_") or name in ("get_paginator", "can_paginate"):
                    return fn

                def call(*a, **k):
                    me.seen += 1
                    if me.seen == me.n:
                        raise SampleError(me.code, "made-up refusal")
                    return fn(*a, **k)
                return call
        return Client()


def _answer(page, tool, bucket):
    try:
        doc = page(tool, bucket)
    except HttpError as e:
        return [type(e).__name__, e.status, str(e)]
    except Exception as e:
        return [type(e).__name__, str(e)[:200]]
    return ["a page", doc.get("title") if isinstance(doc, dict) else doc]


def _raising(error):
    def account():
        raise error
    return account


def _all(tool, aws):
    out = {}
    for name, page in PAGES.items():
        for bucket in (CHEN, NOT_OURS, NOT_THERE, EXPRESS, "Not A Name"):
            aws.n = 0
            out[f"{name}, {bucket}"] = _answer(page, tool, bucket)
        for code in ("NoSuchBucket", "AccessDenied", "SlowDown", "SomethingNew"):
            for n in range(1, READS + 1):
                aws.n, aws.code, aws.seen = n, code, 0
                out[f"{name}, {code} at read {n}"] = _answer(page, tool, CHEN)
        aws.n = 0
        for why, error in (("not signed in", HttpError(503, "made-up")), ("no answer", SampleError("SlowDown", "made-up"))):
            tool._account = _raising(error)
            out[f"{name}, account: {why}"] = _answer(page, tool, CHEN)
            del tool._account
    # Another account's bucket: every button carries the account.
    aws.n = 0
    for part in ("", "/who", "/storage", "/access-points"):
        doc = tool.page(f"buckets/{MEMBER_BUCKET}{part}", {"account": "analytics"}, PERSON)
        out[f"buttons{part}"] = [[a["key"], a.get("form"), (a.get("plan") or {}).get("account")] for a in doc.get("actions", [])]
    return out


def test_a_page_of_a_bucket_answers_as_it_did(no_aws, tmp_path):  # noqa: F811
    sm = _sample(tmp_path)
    try:
        aws = Failing(sm.aws)
        found = json.loads(json.dumps(_all(BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp()), aws)))
    finally:
        sm.close()
    if WRITE:
        rows = ",\n".join(f" {json.dumps(k)}: {json.dumps(v)}" for k, v in found.items())
        KEPT.write_text(f"{{\n{rows}\n}}\n", encoding="utf-8")
        return
    kept = json.loads(KEPT.read_text(encoding="utf-8"))
    assert found.keys() == kept.keys()
    assert {k: (kept[k], v) for k, v in found.items() if v != kept[k]} == {}
