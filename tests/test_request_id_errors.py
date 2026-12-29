"""AWS's request ID and time stay with every refusal, under details, for a support case.
The main words never hold them; --json keeps them in "details" (words) and "support"
(fields), the console service's error answers and apply results too. Offline, on the made-up sample and the stand-in
AWS, whose refusals carry made-up IDs as AWS's do."""

from __future__ import annotations

import io
import json
import re

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from test_exit_codes import B, COMMANDS, argv_for, places, run  # noqa: F401
from test_cli_output_coverage import no_aws, sample  # noqa: F401
from test_partial_failure_replay import NOW, made  # noqa: F401
from test_refusal_next_step import ADDRESSES, Walk, _service

from tidewater_s3 import cli
from tidewater_s3 import trouble as TR
from tidewater_s3.apply import ApplyResult, _supported
from tidewater_s3.sample import SampleError
from tidewater_s3.web import BucketsTool

RID = "4442587FB7D0A2F9"
HOST = "vlR7PnpV2Ce81l0PRw6jlUpck7Jo5ZsQjryTjKlc5aLWGVHPZLj5NeC6qMa0emYBDXOo6QBU0Wo="
DATE = "Mon, 21 Dec 2026 18:25:22 GMT"
ID = re.compile(r"STANDIN[0-9A-F]{9}")


def refusal(code="AccessDenied", meta=None):
    response = {"Error": {"Code": code, "Message": "made-up refusal"}}
    if meta is not None:
        response["ResponseMetadata"] = meta
    return ClientError(response, "GetBucketPolicy")


def s3_meta(date=DATE):
    headers = {"x-amz-request-id": RID, "x-amz-id-2": HOST}
    if date:
        headers["date"] = date
    return {"RequestId": RID, "HostId": HOST, "HTTPStatusCode": 403, "HTTPHeaders": headers}


# ------------------------------------------------------------ reading an AWS answer

def test_request_id_extended_id_and_aws_time_are_read():
    assert TR.support(refusal(meta=s3_meta())) == {"request_id": RID, "extended_request_id": HOST,
                                                     "at": "2026-12-21T18:25:22Z"}


def test_headers_alone_are_enough_and_other_services_have_no_extended_id():
    e = refusal(meta={"HTTPHeaders": {"x-amzn-requestid": "a1b2c3d4-0000-4e5f-9a8b-7c6d5e4f3a2b"}})
    found = TR.support(e, now=lambda: 1_798_000_000.0)
    assert found == {"request_id": "a1b2c3d4-0000-4e5f-9a8b-7c6d5e4f3a2b", "at": "2026-12-23T04:26:40Z"}


def test_without_aws_date_the_time_is_when_the_answer_came():
    assert TR.support(refusal(meta=s3_meta(date="")), now=lambda: 0.0)["at"] == "1970-01-01T00:00:00Z"
    assert TR.support(refusal(meta=s3_meta(date="not a date")), now=lambda: 0.0)["at"] == "1970-01-01T00:00:00Z"


def test_found_through_the_causes_of_the_tools_own_errors():
    try:
        try:
            raise refusal(meta=s3_meta())
        except ClientError as e:
            raise ValueError("could not read the bucket") from e
    except ValueError as outer:
        assert TR.support(outer)["request_id"] == RID


@pytest.mark.parametrize("e", [refusal(), refusal(meta={}), refusal(meta={"RequestId": ""}),
                               EndpointConnectionError(endpoint_url="https://s3.amazonaws.com"), ValueError("x"), None])
def test_nothing_when_no_aws_answer_named_one(e):
    assert TR.support(e) is None and TR.support_words(TR.support(e)) == ""


@pytest.mark.parametrize("odd", ["has space", "line\nbreak", "x" * 300, "<b>", "AccessDenied: who@example.com", 12])
def test_only_an_ids_own_letters_are_taken(odd):
    assert TR.support(refusal(meta={"RequestId": odd})) is None
    found = TR.support(refusal(meta={"RequestId": RID, "HostId": odd}))
    assert found["request_id"] == RID and "extended_request_id" not in found


def test_the_words():
    assert TR.support_words(TR.support(refusal(meta=s3_meta()))) == (
        f"For a support case: AWS request ID {RID}, extended request ID {HOST}, 2026-12-21 18:25:22 UTC.")
    assert TR.with_support({"message": "m"}, None) == {"message": "m"}


def test_the_sample_refuses_with_made_up_ids_as_aws_does():
    found = TR.support(SampleError("AccessDenied"))
    assert ID.fullmatch(found["request_id"]) and found["extended_request_id"]
    assert TR.support(SampleError("X"))["request_id"] != TR.support(SampleError("X"))["request_id"]


def test_noting_keeps_the_last_refusal_until_a_call_works():
    class Client:
        region = "us-east-1"

        def refuse(self):
            raise refusal(meta=s3_meta())

        def works(self):
            return {"ok": True}
    noted = TR.Noting(Client())
    assert noted.region == "us-east-1" and noted.last is None
    with pytest.raises(ClientError):
        noted.refuse()
    assert noted.last == ("AccessDenied", TR.support(refusal(meta=s3_meta())))
    assert noted.works() == {"ok": True} and noted.last is None


# ------------------------------------------------------------ apply results

def test_a_failed_apply_keeps_them_on_the_result_and_the_refused_calls_row():
    noted = type("N", (), {"last": ("AccessDenied", {"request_id": RID, "at": "2026-12-21T18:25:22Z"})})()
    result = ApplyResult("b", "us-east-1", "failed", "Setting the bucket's access rules failed. Your sign-in may not do that.",
                         calls=[{"operation": "PutBucketTagging", "ok": True},
                                {"operation": "PutBucketPolicy", "ok": False, "error": "AccessDenied"}])
    doc = _supported(result, noted).to_dict()
    assert doc["support"]["request_id"] == RID and doc["calls"][1]["support"]["request_id"] == RID
    assert "support" not in doc["calls"][0] and RID not in doc["message"] and RID in doc["details"]
    text = cli.result_text(result)
    assert text.splitlines()[-1] == "  For a support case: AWS request ID 4442587FB7D0A2F9, 2026-12-21 18:25:22 UTC."
    assert RID not in text.splitlines()[0]


def test_a_done_apply_names_none():
    noted = type("N", (), {"last": ("NoSuchBucket", {"request_id": RID, "at": "x"})})()
    assert "support" not in _supported(ApplyResult("b", "r", "done"), noted).to_dict()
    assert "support" not in _supported(ApplyResult("b", "r", "failed"), None).to_dict()


# ------------------------------------------------------------ the command line, every command and call refused in turn

class Ids(Walk):
    """Walk, and the IDs of every refusal it gave."""

    def __init__(self, inner):
        super().__init__(inner)
        self.given: set[str] = set()

    def client(self, service, region):
        inner, me = super().client(service, region), self

        class Kept:
            def __getattr__(self, name):
                fn = getattr(inner, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    try:
                        return fn(*a, **k)
                    except SampleError as e:
                        me.given.add(e.response["ResponseMetadata"]["RequestId"])
                        raise
                return call
        return Kept()


def _no_id_in_words(doc, said):
    """No request ID in a text people read, only under details and support."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k not in ("details", "support"):
                _no_id_in_words(v, said)
    elif isinstance(doc, list):
        for v in doc:
            _no_id_in_words(v, said)
    elif isinstance(doc, str) and ID.search(doc):
        said.append(doc)
    return said


@pytest.mark.parametrize("name", sorted(n for n in COMMANDS if n not in ("serve", "install", "uninstall")))
def test_every_command_keeps_the_id_under_details(name, places):  # noqa: F811
    aws = Ids(places.sample.aws)
    run([*argv_for(name, places), "--json"], aws)
    wrong, named = [], 0
    for call in sorted(aws.seen):
        aws.fail, aws.given = (call, "AccessDenied"), set()
        code, out, err = run([*argv_for(name, places), "--json"], aws)
        doc = json.loads(out)
        wrong += [(name, call, t) for t in _no_id_in_words(doc, [])]
        if doc.get("status") == "error" and doc.get("error") == "aws" and aws.given:
            named += 1
            if doc.get("support", {}).get("request_id") not in aws.given or doc["details"] != TR.support_words(doc["support"]):
                wrong.append((name, call, "no support details", doc))
        aws.given = set()
        code, out, err = run(argv_for(name, places), aws)
        aws.fail = None
        lines = err.splitlines()
        for i, line in enumerate(lines):
            if ID.search(line) and not (line.startswith("  For a support case: AWS request ID ") and i > 0):
                wrong.append((name, call, line))
        if lines and lines[0].startswith("Error (aws): ") and aws.given:
            if not any(line.startswith("  For a support case: ") for line in lines[1:]):
                wrong.append((name, call, "no details line", err))
    assert wrong == []


def test_an_error_document_names_the_refusal_it_ended_on(places):  # noqa: F811
    aws = Ids(places.sample.aws)
    aws.fail = (("s3", "get_bucket_policy"), "AccessDenied")
    code, out, _ = run(["who", B, "--json"], aws)
    doc = json.loads(out)
    assert doc["status"] == "error" and doc["error"] == "aws"
    assert set(doc) == {"status", "error", "message", "details", "support"}
    assert doc["support"]["request_id"] in aws.given and not ID.search(doc["message"])
    code, out, err = run(["who", B], aws)
    first, second = err.splitlines()[:2]
    assert first.startswith("Error (aws): ") and not ID.search(first)
    assert second.startswith("  For a support case: AWS request ID STANDIN") and second.endswith(" UTC.")


def test_no_network_has_no_details(places):  # noqa: F811
    class Offline(Walk):
        def client(self, service, region):
            class Down:
                def __getattr__(self, name):
                    def call(*a, **k):
                        raise EndpointConnectionError(endpoint_url="https://s3.us-east-1.amazonaws.com")
                    return call
            return Down()
    code, out, _ = run(["who", B, "--json"], Offline(places.sample.aws))
    doc = json.loads(out)
    assert doc["status"] == "error" and "details" not in doc and "support" not in doc


def test_an_apply_on_the_command_line_names_the_refused_call(places):  # noqa: F811
    aws = Ids(places.sample.aws)
    aws.fail = (("s3", "put_bucket_tagging"), "AccessDenied")
    code, out, err = run(["limit", B, "7", "--apply", "--json"], aws)
    doc = json.loads(out)
    result = doc["result"]
    assert result["status"] == "failed" and result["support"]["request_id"] in aws.given
    refused = [c for c in result["calls"] if not c["ok"]]
    assert refused and refused[-1]["support"] == result["support"] and not ID.search(result["message"])
    code, out, err = run(["limit", B, "8", "--apply"], aws)
    lines = out.splitlines()
    said = next(line for line in lines if line.startswith("Result: failed."))
    assert not ID.search(said) and not any(ID.search(line) for line in lines[:-1])
    assert lines[-1].startswith("  For a support case: AWS request ID STANDIN")


# ------------------------------------------------------------ the console's pages and plans

@pytest.mark.parametrize("address", ADDRESSES)
def test_every_page_refused_keeps_the_id_under_details(made, address):  # noqa: F811
    wrong, named = [], 0
    if True:
        path, _, query = address.partition("?")
        sm, _aws, _tool = made("probe")
        aws = Ids(sm.aws)
        aws.sample = False
        svc = _service(BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp()), sm.settings)
        svc.handle("GET", address, {}, b"")
        for call in sorted(aws.seen):
            aws.fail, aws.given = (call, "AccessDenied"), set()
            status, doc = svc.handle("GET", path + (f"?{query}" if query else ""), {}, b"")
            aws.fail = None
            wrong += [(address, call, t) for t in _no_id_in_words(doc, [])]
            if status >= 500 and aws.given and isinstance(doc, dict):
                named += 1
                if doc.get("support", {}).get("request_id") not in aws.given:
                    wrong.append((address, call, status, doc))
    assert wrong == []


def test_a_service_error_answer_has_details_and_support(made):  # noqa: F811
    sm, _aws, _tool = made("one")
    aws = Ids(sm.aws)
    aws.sample = False
    svc = _service(BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp()), sm.settings)
    page = "/v1/pages/buckets/chen-li-dev-use1-a9r4/who"
    aws.fail = (("s3", "get_bucket_policy"), "AccessDenied")
    status, doc = svc.handle("GET", page, {}, b"")
    assert status == 502, doc
    assert doc["support"]["request_id"] in aws.given and doc["details"] == TR.support_words(doc["support"])
    assert not ID.search(doc["message"])
    aws.fail = None
    status, doc = svc.handle("GET", page, {}, b"")
    assert status == 200 and '"support"' not in json.dumps(doc)


@pytest.mark.parametrize("case", ["access-point-add", "change", "grant"])
def test_a_console_plan_refused_keeps_the_id(made, case):  # noqa: F811
    from test_plan_tamper import ALL
    setup, body = ALL[case]
    sm, _aws, tool = made("plan")
    if setup:
        setup(tool)
    aws = Ids(sm.aws)
    svc = _service(BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp()), sm.settings)
    ask = json.dumps({"type": "s3_bucket", **body}).encode()
    svc.handle("POST", "/v1/plan", {"content-type": "application/json"}, ask)
    named = 0
    for call in sorted(aws.seen):
        aws.fail, aws.given = (call, "AccessDenied"), set()
        status, doc = svc.handle("POST", "/v1/plan", {"content-type": "application/json"}, ask)
        assert _no_id_in_words(doc, []) == []
        if status >= 400 and aws.given:
            named += 1
            assert doc["support"]["request_id"] in aws.given, (call, doc)
    assert named


def test_a_refusal_of_the_tools_own_carries_none(made):  # noqa: F811
    sm, _aws, _tool = made("own")
    svc = _service(BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp()), sm.settings)
    status, doc = svc.handle("POST", "/v1/plan", {"content-type": "application/json"}, b"{not json")
    assert status >= 400 and "support" not in doc and "details" not in doc


# ------------------------------------------------------------ a part that could not be read, while the rest still shows:
# the lines of a bucket's page, and the error rows of check and reads.

CASE = f"For a support case: AWS request ID {RID}, extended request ID {HOST}, 2026-12-21 18:25:22 UTC."


def test_a_page_lines_details_end_with_the_case_line():
    e = refusal(meta=s3_meta())
    assert TR.with_case("AWS Backup; restores are made there", e) == f"AWS Backup; restores are made there. {CASE}"
    assert TR.with_case("Set it in settings.", e) == f"Set it in settings. {CASE}"
    assert TR.with_case(None, e) == CASE and TR.with_case("", e) == CASE
    assert TR.with_case("as it was", ValueError("x")) == "as it was" and TR.with_case(None, None) is None


def test_an_error_row_keeps_them_beside_awss_code():
    row = TR.row_support({"bucket": "b", "region": "us-east-1", "error": "AccessDenied"}, refusal(meta=s3_meta()))
    assert row == {"bucket": "b", "region": "us-east-1", "error": "AccessDenied", "details": CASE,
                   "support": {"request_id": RID, "extended_request_id": HOST, "at": "2026-12-21T18:25:22Z"}}
    plain = {"bucket": "b", "region": "", "error": "EndpointConnectionError"}
    assert TR.row_support(dict(plain), EndpointConnectionError(endpoint_url="https://s3.amazonaws.com")) == plain


PAGE = "/v1/pages/buckets/chen-li-dev-use1-a9r4"
# The call refused -> the line of the bucket's page that then says why.
PARTS = {("backup", "list_backup_plans"): "Backups", ("s3", "get_bucket_cors"): "CORS",
         ("s3", "get_bucket_replication"): "Replication",
         ("s3", "get_bucket_notification_configuration"): "Event notifications",
         ("s3", "get_bucket_request_payment"): "Requester Pays",
         ("s3", "get_bucket_accelerate_configuration"): "Transfer acceleration",
         ("s3", "list_bucket_intelligent_tiering_configurations"): "Archive tiers",
         ("s3", "list_bucket_inventory_configurations"): "Inventory",
         ("s3control", "get_storage_lens_configuration"): "Storage Lens",
         ("s3control", "get_public_access_block"): "Public: account block",
         ("s3", "get_bucket_policy"): "Read"}


@pytest.fixture
def page(made):  # noqa: F811
    sm, _aws, _tool = made("part")
    aws = Ids(sm.aws)
    aws.sample = False
    svc = _service(BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp()), sm.settings)
    return aws, svc


@pytest.mark.parametrize("call", sorted(PARTS))
def test_a_part_of_the_buckets_page_that_could_not_be_read_names_the_refusal_in_its_details(page, call):
    aws, svc = page
    status, before = svc.handle("GET", PAGE, {}, b"")
    assert status == 200 and not ID.search(json.dumps(before))
    aws.fail, aws.given = (call, "AccessDenied"), set()
    status, doc = svc.handle("GET", PAGE, {}, b"")
    assert status == 200, doc
    fact = next(f for f in doc["facts"] if f["label"] == PARTS[call])
    found = ID.search(fact["details"])
    assert found and found[0] in aws.given and re.search(r"For a support case: AWS request ID STANDIN[0-9A-F]{9}, "
                                                         r"extended request ID \S+, \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC\.",
                                                         fact["details"])
    assert not ID.search(fact["value"])
    # Nowhere else on the page: not in another line, its title, status or history.
    rest = {**doc, "facts": [{**f, "details": ""} if f is fact else f for f in doc["facts"]]}
    assert not ID.search(json.dumps(rest))


def test_every_call_of_the_buckets_page_refused_keeps_ids_to_details_of_lines(page):
    aws, svc = page
    svc.handle("GET", PAGE, {}, b"")
    for call in sorted(aws.seen):
        aws.fail, aws.given = (call, "InternalError"), set()
        status, doc = svc.handle("GET", PAGE, {}, b"")
        aws.fail = None
        if status != 200:
            continue
        for f in doc["facts"]:
            assert not ID.search(f["label"] + str(f["value"])), (call, f)
            for said in ID.findall(f.get("details") or ""):
                assert said in aws.given and "For a support case: AWS request ID " + said in f["details"], (call, f)
        assert not ID.search(json.dumps({**doc, "facts": []})), call


def test_a_part_out_of_reach_has_no_case_line(page):
    aws, svc = page
    inner = aws.client

    def client(service, region):
        got = inner(service, region)
        if service != "backup":
            return got

        class Down:
            def __getattr__(self, name):
                def call(*a, **k):
                    raise EndpointConnectionError(endpoint_url="https://backup.us-east-1.amazonaws.com")
                return call
        return Down()
    aws.client = client
    status, doc = svc.handle("GET", PAGE, {}, b"")
    fact = next(f for f in doc["facts"] if f["label"] == "Backups")
    assert status == 200 and fact["details"] == "AWS Backup; restores are made there"
    assert fact["value"].startswith("Could not reach AWS")


@pytest.mark.parametrize("call, key", [(("s3", "get_public_access_block"), "errors"),
                                       (("s3", "list_directory_buckets"), "errors"),
                                       (("s3control", "list_tags_for_resource"), "errors"),
                                       (("s3", "get_bucket_tagging"), "refused")])
def test_check_rows_name_the_refusal_under_details(places, call, key):  # noqa: F811
    aws = Ids(places.sample.aws)
    aws.fail = (call, "AccessDenied")
    code, out, _ = run(["check", "--json"], aws)
    doc = json.loads(out)
    rows = doc[key]
    assert rows and _no_id_in_words(doc, []) == []
    for row in rows:
        assert row["support"]["request_id"] in aws.given and row["details"] == TR.support_words(row["support"])
        assert set(row) == {"bucket", "region", "error", "why", "details", "support"}
    assert len({row["support"]["request_id"] for row in rows}) == len(rows)      # each row its own refused call
    if key == "errors":
        code, out, _ = run(["check"], aws)
        lines = out.splitlines()
        at = [i for i, line in enumerate(lines) if line.endswith(": could not check")]
        assert len(at) == len(rows)
        for i in at:
            assert lines[i + 1].startswith("      For a support case: AWS request ID STANDIN") and not ID.search(lines[i])
        assert [line for line in lines if ID.search(line)] == [lines[i + 1] for i in at]


def test_a_kept_check_keeps_the_rows_details(places):  # noqa: F811
    aws = Ids(places.sample.aws)
    aws.fail = (("s3", "get_public_access_block"), "InternalError")
    code, out, _ = run(["check", "--save", "--json"], aws)
    shown = json.loads(out)["errors"]
    aws.fail = None
    kept = places.sample.state.last_check()["result"]["errors"]
    assert kept and [r["support"] for r in kept] == [r["support"] for r in shown]
    assert all(r["support"]["request_id"] in aws.given for r in kept)


def test_a_check_row_without_an_aws_answer_is_as_before(places):  # noqa: F811
    class Offline(Walk):
        def client(self, service, region):
            inner = super().client(service, region)

            class Down:
                def __getattr__(self, name):
                    if name != "get_public_access_block":
                        return getattr(inner, name)

                    def call(*a, **k):
                        raise EndpointConnectionError(endpoint_url="https://s3.us-east-1.amazonaws.com")
                    return call
            return Down()
    code, out, _ = run(["check", "--json"], Offline(places.sample.aws))
    rows = json.loads(out)["errors"]
    assert rows and all(set(r) == {"bucket", "region", "error", "why"} for r in rows)
    code, out, _ = run(["check"], Offline(places.sample.aws))
    assert "For a support case" not in out


def test_reads_rows_name_the_refusal_under_details():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from tidewater_s3 import forgotten as FG

    def reader_for(region, log):
        raise refusal(meta=s3_meta())
    now = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)
    settings = SimpleNamespace(forgotten_after_days=90, access_log_buckets={"us-east-1": "logs"})
    buckets = [{"bucket": "one", "region": "us-east-1", "status": "ok"}, {"bucket": "two", "region": "eu-west-1", "status": "ok"}]
    kept = FG.read_logs(reader_for, buckets, settings, None, now)
    assert kept["errors"] == [{"bucket": "one", "region": "us-east-1", "error": "AccessDenied", "details": CASE,
                               "support": {"request_id": RID, "extended_request_id": HOST, "at": "2026-12-21T18:25:22Z"}}]
    found = FG.summary(json.loads(json.dumps(kept)), buckets, now)
    row, = found["errors"]
    assert row["support"]["request_id"] == RID and row["details"] == CASE and RID not in row["why"]
    lines = FG.text(found).splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("  one: access logs could not be read. "))
    assert RID not in lines[at] and lines[at + 1] == f"      {CASE}"
    assert [line for line in lines if RID in line] == [lines[at + 1]]
    # Without an AWS answer (a kept file of before, or no network): the row and the text as they were.
    old = {**kept, "errors": [{"bucket": "one", "region": "us-east-1", "error": "AccessDenied"}]}
    assert "For a support case" not in FG.text(FG.summary(old, buckets, now))


def test_the_kms_key_line_that_could_not_be_read_has_the_case_line_as_its_details(page, monkeypatch):
    from tidewater_s3 import web as WEB
    aws, svc = page

    def look(*a, **k):
        raise refusal("InternalError", meta=s3_meta())
    monkeypatch.setattr(WEB.KEYS, "look", look)
    status, doc = svc.handle("GET", PAGE, {}, b"")
    fact = next(f for f in doc["facts"] if f["label"] == WEB.KEYS.SETTING)
    assert status == 200 and fact["details"].startswith(CASE) and RID not in fact["value"]
