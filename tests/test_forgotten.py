"""Forgotten buckets: the nightly pass over S3 server access logs for each
bucket's last read, counts and dates only, and the Forgotten tile's numbers. Made-up log files behind a made-up S3
that holds them in memory; no AWS calls."""

from __future__ import annotations

import io
import json
import types
from datetime import date, datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from conftest import ACCOUNT
from tidewater_toolkit import costs, unused
from tidewater_s3 import cli as CLI
from tidewater_s3 import forgotten as F
from tidewater_s3.cli import main
from tidewater_s3.sample import Sample
from tidewater_s3.settings import SettingsError, from_dict
from tidewater_s3.setup import role_policy
from tidewater_s3.state import State

NOW = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
TODAY = NOW.date()
LOG = "made-up-access-logs-use1"
LOG_EU = "made-up-access-logs-euw1"
B1, B2, B3 = "crm-prod-use1-k3x9", "ledger-old-use1-q2w8", "models-prod-euw1-t8n5"
S = from_dict({"regions": ["us-east-1", "eu-west-1"], "access_log_buckets": {"us-east-1": LOG, "eu-west-1": LOG_EU}})
PERSON = f"arn:aws:iam::{ACCOUNT}:user/made-up-person"
BACKUP = f"arn:aws:sts::{ACCOUNT}:assumed-role/{S.backup_role_name}/AWSBackup-made-up"
REPLICATION = f"arn:aws:sts::{ACCOUNT}:assumed-role/{S.replication_role_name}/s3-replication"
SECRET_KEY = "private/made-up-salaries-2026.csv"
SECRET_IP = "198.51.100.77"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def ago(n: int) -> date:
    return TODAY - timedelta(days=n)


def stamp(t: datetime, zone: str = "+0000") -> str:
    return f"[{t.day:02d}/{MONTHS[t.month - 1]}/{t.year}:{t:%H:%M:%S} {zone}]"


def line(bucket: str, when: datetime, op: str = "REST.GET.OBJECT", status: int | str = 200,
         requester: str = PERSON, key: str = SECRET_KEY, ip: str = SECRET_IP, zone: str = "+0000") -> str:
    """One S3 server access log line as S3 writes it (fields from AWS's documented format; values made up)."""
    method = {"REST.GET.OBJECT": "GET", "REST.PUT.OBJECT": "PUT", "REST.HEAD.OBJECT": "HEAD"}.get(op, "GET")
    return (f"79a59df900b949e55d96a1e698fbacedfd6e09d98eacf8f8d5218e7cd47ef2be {bucket} {stamp(when, zone)} {ip} "
            f"{requester} 3E57427F3EXAMPLE {op} {key} \"{method} /{bucket}/{key} HTTP/1.1\" {status} - 2662992 "
            f"3462992 70 10 \"-\" \"aws-cli/2.15.0 Python/3.11.6 Linux/6.5 made-up-agent\" - "
            f"s9lzHYrFp76ZVxRcpX9+5cjAnEH2ROuNkd2BHfIa6UkFVdtjf5mKR3/eTPFvsiP/XV/VLi31234= SigV4 "
            f"ECDHE-RSA-AES128-GCM-SHA256 AuthHeader {bucket}.s3.us-east-1.amazonaws.com TLSv1.2 - -")


def at(d: date, hour: int = 12) -> datetime:
    return datetime(d.year, d.month, d.day, hour, 5, 7, tzinfo=timezone.utc)


def log_key(bucket: str, d: date, n: int = 0) -> str:
    return f"s3/{bucket}/{d.isoformat()}-{n:02d}-15-00-{'ABCDEF0123456789'[n % 16]}{n:03d}E1"


class FakeLogs:
    """A made-up S3 holding log files in memory: list_objects_v2 (Prefix, StartAfter, MaxKeys, paging) and
    get_object, recording every call. fail: an error code every call answers with."""

    def __init__(self, files: dict[str, str] | None = None, fail: str | None = None, page: int = 1000):
        self.files = {k: v.encode() for k, v in (files or {}).items()}
        self.fail, self.page, self.calls = fail, page, []

    def _refuse(self, op: str) -> None:
        if self.fail:
            raise ClientError({"Error": {"Code": self.fail, "Message": f"made-up message naming {PERSON}"}}, op)

    def list_objects_v2(self, Bucket, Prefix, MaxKeys=1000, StartAfter=None, ContinuationToken=None):
        self.calls.append(("list", Bucket, Prefix, StartAfter, ContinuationToken))
        self._refuse("ListObjectsV2")
        after = ContinuationToken or StartAfter or ""
        keys = sorted(k for k in self.files if k.startswith(Prefix) and k > after)
        size = min(MaxKeys, self.page)
        out = {"Contents": [{"Key": k, "Size": len(self.files[k])} for k in keys[:size]]}
        if len(keys) > size:
            out["NextContinuationToken"] = keys[size - 1]
        return out

    def get_object(self, Bucket, Key):
        self.calls.append(("get", Bucket, Key))
        self._refuse("GetObject")
        return {"Body": io.BytesIO(self.files[Key])}


def readers(by_log: dict[str, FakeLogs]):
    made = []

    def reader_for(region, log):
        made.append((region, log))
        return F.LogReader(by_log[log], log)
    reader_for.made = made
    return reader_for


BUCKETS = [{"bucket": B1, "region": "us-east-1", "status": "ok"}, {"bucket": B2, "region": "us-east-1", "status": "ok"},
           {"bucket": B3, "region": "eu-west-1", "status": "differs"}]


# ------------------------------------------------------------------ one log file

def test_a_download_is_a_read_and_an_upload_a_write():
    text = "\n".join([line(B1, at(ago(3))), line(B1, at(ago(3)), "REST.PUT.OBJECT"),
                      line(B1, at(ago(2)), status=206), line(B1, at(ago(2)), status=304),
                      line(B1, at(ago(1)), "REST.COPY.OBJECT_GET"), line(B1, at(ago(1)), "REST.POST.UPLOAD")])
    days, skipped = F.parse(text, B1)
    assert days == {ago(3).isoformat(): [1, 1], ago(2).isoformat(): [2, 0], ago(1).isoformat(): [1, 1]}
    assert skipped == 0


@pytest.mark.parametrize("status", [400, 403, 404, 412, 500, 503])
def test_a_refused_or_failed_read_is_not_a_read(status):
    assert F.parse(line(B1, at(ago(1)), status=status), B1) == ({}, 0)


@pytest.mark.parametrize("op", ["REST.HEAD.OBJECT", "REST.GET.BUCKET", "REST.GET.ACL", "REST.GET.LOGGING_STATUS",
                                "REST.GET.OBJECT_TAGGING", "REST.DELETE.OBJECT", "S3.EXPIRE.OBJECT",
                                "S3.TRANSITION_SIA.OBJECT", "BATCH.DELETE.OBJECT"])
def test_looking_listing_settings_and_s3_s_own_work_are_neither(op):
    assert F.parse(line(B1, at(ago(1)), op), B1) == ({}, 0)


def test_the_tool_s_own_backup_and_replication_roles_do_not_count_as_reads():
    roles = F.own_roles(S)
    text = "\n".join([line(B1, at(ago(1)), requester=BACKUP), line(B1, at(ago(1)), requester=REPLICATION),
                      line(B1, at(ago(1)), requester=f"arn:aws:iam::{ACCOUNT}:role/{S.backup_role_name}")])
    assert F.parse(text, B1, roles) == ({}, 0)
    # A role whose name only starts the same is someone else; the backup role's writes (restores) still count.
    other = f"arn:aws:sts::{ACCOUNT}:assumed-role/{S.backup_role_name}-reader/made-up"
    text = "\n".join([line(B1, at(ago(1)), requester=other), line(B1, at(ago(1)), "REST.PUT.OBJECT", requester=BACKUP)])
    assert F.parse(text, B1, roles) == ({ago(1).isoformat(): [1, 1]}, 0)


def test_the_day_is_the_utc_day_whatever_zone_the_line_is_stamped_in():
    late = datetime(2026, 12, 16, 22, 30, tzinfo=timezone.utc)
    assert F.parse(line(B1, late, zone="-0500"), B1)[0] == {"2026-12-17": [1, 0]}
    assert F.parse(line(B1, late, zone="+0900"), B1)[0] == {"2026-12-16": [1, 0]}


@pytest.mark.parametrize("bad", [
    "", "   ", "not a log line", "only three fields",
    line(B1, at(ago(1))).replace(stamp(at(ago(1))), "[31/Feb/2026:10:00:00 +0000]"),
    line(B1, at(ago(1))).replace(stamp(at(ago(1))), "[17/Foo/2026:10:00:00 +0000]"),
    line(B1, at(ago(1))).replace(stamp(at(ago(1))), "yesterday"),
    line(B1, at(ago(1))).replace(" 200 - ", " ok - "),
    line(B1, at(ago(1))).replace(" 200 - ", " ２００ - "),
])
def test_lines_that_are_not_access_log_lines_are_skipped_not_counted(bad):
    days, skipped = F.parse(bad, B1)
    assert days == {} and skipped == (1 if bad.strip() else 0)


def test_lines_of_another_bucket_are_left_out():
    days, skipped = F.parse("\n".join([line(B2, at(ago(1))), line(B1, at(ago(1)))]), B1)
    assert days == {ago(1).isoformat(): [1, 0]} and skipped == 1


def test_crlf_line_ends_and_odd_bytes_still_read():
    raw = (line(B1, at(ago(1))) + "\r\n" + line(B1, at(ago(1))) + "\r\n").encode() + b"\xff\xfe broken\n"
    days, skipped = F.parse(raw.decode("utf-8", "replace"), B1)
    assert days == {ago(1).isoformat(): [2, 0]} and skipped == 1


# ------------------------------------------------------------------ the reader

@pytest.mark.parametrize("key", ["storage-lens/StorageLens/x.csv", "inventory/x.csv", "s3x/a", "S3/a",
                                 "s3/../inventory/x", "/s3/a", ""])
def test_the_reader_refuses_anything_outside_s3_before_aws_is_asked(key):
    fake = FakeLogs()
    reader = F.LogReader(fake, LOG)
    with pytest.raises(PermissionError):
        reader.get(key)
    with pytest.raises(PermissionError):
        list(reader.pages(key, key))
    assert fake.calls == []


def test_the_reader_follows_pages_in_key_order():
    files = {log_key(B1, ago(n), i): line(B1, at(ago(n))) for n in range(5) for i in range(3)}
    fake = FakeLogs(files, page=4)
    pages = list(F.LogReader(fake, LOG).pages(f"s3/{B1}/", f"s3/{B1}/"))
    keys = [k for p in pages for k, _ in p]
    assert keys == sorted(files) and len(pages) == 4
    assert fake.calls[0][3] == f"s3/{B1}/" and fake.calls[1][4] is not None and fake.calls[1][3] is None


# ------------------------------------------------------------------ the nightly pass

def files_for(bucket: str, days: dict[int, list[str]]) -> dict[str, str]:
    return {log_key(bucket, ago(n), i): text for n, texts in days.items() for i, text in enumerate(texts)}


def test_first_pass_reaches_back_the_forgotten_days_and_keeps_counts_and_dates_only():
    use1 = FakeLogs({**files_for(B1, {200: [line(B1, at(ago(200)))], 89: [line(B1, at(ago(89)))],
                                      2: [line(B1, at(ago(2))), line(B1, at(ago(2)), "REST.PUT.OBJECT")]}),
                     **files_for(B2, {80: [line(B2, at(ago(80)), "REST.PUT.OBJECT")], 1: [line(B2, at(ago(1)), "REST.HEAD.OBJECT")]})})
    euw1 = FakeLogs(files_for(B3, {0: [line(B3, at(ago(0), 1))]}))
    doc = F.read_logs(readers({LOG: use1, LOG_EU: euw1}), BUCKETS, S, None, NOW)
    # The first list starts the forgotten days back: the 200-day-old file is never read.
    assert use1.calls[0][3] == f"s3/{B1}/{ago(90).isoformat()}"
    b1 = doc["buckets"][B1]
    assert b1["days"] == {ago(89).isoformat(): [1, 0], ago(2).isoformat(): [1, 1]}
    assert (b1["from"], b1["through"], b1["last_read"], b1["last_write"]) == (
        ago(89).isoformat(), ago(2).isoformat(), ago(2).isoformat(), ago(2).isoformat())
    assert b1["after"] == log_key(B1, ago(2), 1)
    b2 = doc["buckets"][B2]
    assert "last_read" not in b2 and b2["last_write"] == ago(80).isoformat() and b2["from"] == ago(80).isoformat()
    assert doc["buckets"][B3]["last_read"] == TODAY.isoformat()
    assert doc["files"] == 6 and doc["errors"] == [] and "cut" not in doc
    # Counts and dates only: nothing from a line but the bucket's own name is kept.
    text = json.dumps(doc)
    for private in (SECRET_KEY, SECRET_IP, PERSON, ACCOUNT, "made-up-agent", "3E57427F3EXAMPLE", "SigV4", "79a59df9"):
        assert private not in text


def test_the_next_night_goes_on_from_the_last_file_and_counts_nothing_twice():
    fake = FakeLogs(files_for(B1, {3: [line(B1, at(ago(3)))]}))
    one = [b for b in BUCKETS if b["bucket"] == B1]
    first = F.read_logs(readers({LOG: fake}), one, S, None, NOW)
    fake.files.update({k: v.encode() for k, v in files_for(B1, {1: [line(B1, at(ago(1))), line(B1, at(ago(1)))]}).items()})
    second = F.read_logs(readers({LOG: fake}), one, S, json.loads(json.dumps(first)), NOW + timedelta(days=1))
    assert fake.calls[-3][3] == log_key(B1, ago(3))          # listed after the last file read
    assert second["buckets"][B1]["days"] == {ago(3).isoformat(): [1, 0], ago(1).isoformat(): [2, 0]}
    assert second["files"] == 2
    third = F.read_logs(readers({LOG: fake}), one, S, second, NOW + timedelta(days=2))
    assert third["files"] == 0 and third["buckets"][B1]["days"] == second["buckets"][B1]["days"]


def test_a_night_stops_at_its_limit_and_the_next_night_finishes():
    fake = FakeLogs(files_for(B1, {n: [line(B1, at(ago(n)))] for n in range(10, 0, -1)}))
    one = [b for b in BUCKETS if b["bucket"] == B1]
    first = F.read_logs(readers({LOG: fake}), one, S, None, NOW, max_files=4)
    assert first["cut"] is True and first["buckets"][B1]["cut"] is True and first["files"] == 4
    assert first["buckets"][B1]["through"] == ago(7).isoformat()
    second = F.read_logs(readers({LOG: fake}), one, S, first, NOW, max_files=100)
    assert "cut" not in second and "cut" not in second["buckets"][B1] and second["files"] == 6
    assert sum(v[0] for v in second["buckets"][B1]["days"].values()) == 10
    # A byte limit stops it the same way, before the file that would pass it.
    size = len(fake.files[log_key(B1, ago(10))])
    by_bytes = F.read_logs(readers({LOG: fake}), one, S, None, NOW, max_bytes=size * 2 + 1)
    assert by_bytes["files"] == 2 and by_bytes["cut"] is True


def test_files_s3_did_not_name_are_passed_over():
    files = {f"s3/{B1}/": "", f"s3/{B1}/notes.txt": line(B1, at(ago(1))),
             f"s3/{B1}/2026-13-40-00-00-00-ABC": line(B1, at(ago(1))),
             f"s3/{B1}/{ACCOUNT}/us-east-1/{B1}/2026/12/17/x": line(B1, at(ago(1))),
             **files_for(B1, {2: [line(B1, at(ago(2)))]})}
    fake = FakeLogs(files)
    doc = F.read_logs(readers({LOG: fake}), BUCKETS[:1], S, None, NOW)
    assert doc["files"] == 1 and doc["buckets"][B1]["days"] == {ago(2).isoformat(): [1, 0]}
    assert [c[2] for c in fake.calls if c[0] == "get"] == [log_key(B1, ago(2))]


def test_a_bucket_in_a_region_with_no_log_bucket_is_marked_not_logged_and_never_listed():
    s = from_dict({"regions": ["us-east-1", "eu-west-1"], "access_log_buckets": {"us-east-1": LOG}})
    fake = FakeLogs(files_for(B1, {1: [line(B1, at(ago(1)))]}))
    reader_for = readers({LOG: fake})
    doc = F.read_logs(reader_for, BUCKETS, s, None, NOW)
    assert doc["buckets"][B3] == {"days": {}, "logged": False}
    assert reader_for.made == [("us-east-1", LOG)]       # one reader per log bucket, none for eu-west-1


def test_aws_refusing_is_kept_as_its_code_and_what_was_kept_stays():
    fake = FakeLogs(files_for(B1, {5: [line(B1, at(ago(5)))]}))
    before = F.read_logs(readers({LOG: fake, LOG_EU: FakeLogs()}), BUCKETS, S, None, NOW)
    fake.fail = "AccessDenied"
    after = F.read_logs(readers({LOG: fake, LOG_EU: FakeLogs()}), BUCKETS, S, before, NOW + timedelta(days=1))
    assert {e["bucket"]: e["error"] for e in after["errors"]} == {B1: "AccessDenied", B2: "AccessDenied"}
    assert after["buckets"][B1]["last_read"] == ago(5).isoformat()
    assert PERSON not in json.dumps(after)                 # AWS's message is never kept
    # A reader that cannot be made at all (no sign-in) is kept the same way.

    def broken(region, log):
        raise RuntimeError("no sign-in")
    doc = F.read_logs(broken, BUCKETS, S, before, NOW)
    assert {e["error"] for e in doc["errors"]} == {"RuntimeError"}


def test_a_bucket_gone_from_the_check_is_dropped_and_a_missing_one_is_not_read():
    fake = FakeLogs({**files_for(B1, {1: [line(B1, at(ago(1)))]}), **files_for(B2, {1: [line(B2, at(ago(1)))]})})
    kept = F.read_logs(readers({LOG: fake, LOG_EU: FakeLogs()}), BUCKETS, S, None, NOW)
    gone = [{"bucket": B1, "region": "us-east-1", "status": "ok"}, {"bucket": B2, "region": "us-east-1", "status": "missing"}]
    doc = F.read_logs(readers({LOG: fake}), gone, S, kept, NOW)
    assert set(doc["buckets"]) == {B1}


def test_old_days_are_dropped_but_the_last_read_stays():
    kept = {"buckets": {B1: {"days": {ago(500).isoformat(): [3, 0], ago(10).isoformat(): [1, 0]},
                             "from": ago(600).isoformat(), "last_read": ago(10).isoformat(),
                             "after": log_key(B1, ago(10))}}}
    doc = F.read_logs(readers({LOG: FakeLogs()}), BUCKETS[:1], S, kept, NOW)
    assert doc["buckets"][B1]["days"] == {ago(10).isoformat(): [1, 0]}
    assert doc["buckets"][B1]["from"] == ago(600).isoformat()


@pytest.mark.parametrize("damaged", [None, [], "text", {"buckets": []}, {"buckets": {B1: "x"}},
                                     {"buckets": {B1: {"days": {"x": [1, 0], "2026-02-31": [1, 0],
                                                                ago(1).isoformat(): [-1, 0], ago(2).isoformat(): [True, 0],
                                                                ago(3).isoformat(): [1]},
                                                       "from": "yesterday", "last_read": 5,
                                                       "after": "s3/another-bucket/2026-12-01-00-00-00-A"}}}])
def test_a_damaged_kept_file_reads_as_nothing_kept(damaged):
    fake = FakeLogs(files_for(B1, {1: [line(B1, at(ago(1)))]}))
    doc = F.read_logs(readers({LOG: fake}), BUCKETS[:1], S, damaged, NOW)
    assert doc["buckets"][B1]["days"] == {ago(1).isoformat(): [1, 0]}
    assert doc["buckets"][B1]["from"] == ago(1).isoformat()


# ------------------------------------------------------------------ the tile

def kept(**entries) -> dict:
    return {"at": NOW.isoformat(), "buckets": entries, "errors": []}


def test_a_bucket_is_forgotten_after_its_days_without_a_read():
    k = kept(**{B1: {"from": ago(300).isoformat(), "last_read": ago(140).isoformat()},
                B2: {"from": ago(300).isoformat(), "last_read": ago(89).isoformat()},
                B3: {"from": ago(300).isoformat(), "last_read": ago(90).isoformat()}})
    f = F.summary(k, BUCKETS, NOW, 90, {B1: (159.0, 3.65), B2: (5.0, 0.12), B3: (4.6, 0.10)})
    assert f["forgotten"] == [B1, B3] and f["value"] == 2 and f["unit"] == "buckets"
    assert f["dollars"] == 3.75 and f["gb"] == 163.6
    assert f["line"] == "No reads in 90+ days · $3.75 a month"
    assert [r["line"] for r in f["rows"]] == ["Last read 140 days ago", "Last read 90 days ago", "Last read 89 days ago"]


def test_no_read_at_all_is_forgotten_only_once_the_logs_cover_the_days():
    k = kept(**{B1: {"from": ago(120).isoformat()}, B2: {"from": ago(12).isoformat()}})
    f = F.summary(k, BUCKETS[:2], NOW, 90)
    rows = {r["bucket"]: r for r in f["rows"]}
    assert rows[B1]["state"] == "forgotten" and rows[B1]["line"] == "No reads in the 120 days its logs cover"
    assert rows[B2]["state"] == "not-read-yet" and rows[B2]["line"] == "Not read yet (its logs cover 12 days)"
    assert f["value"] == 1 and f["unit"] == "bucket" and f["line"] == "No reads in 90+ days"   # no sizes known


def test_unknown_is_never_a_zero():
    f = F.summary(kept(**{B1: {"from": ago(12).isoformat()}, B2: {"from": TODAY.isoformat()}}), BUCKETS[:2], NOW, 90)
    assert f["value"] is None and f["line"] == "Not read yet: the access logs cover 12 days of 90"
    nothing = F.summary({}, BUCKETS, NOW, 90)
    assert nothing["value"] is None and nothing["line"] == "Read from the access logs each night, after the check"
    assert F.summary(None, [], NOW)["line"] == "No buckets yet"


def test_every_bucket_read_and_some_not_known_yet():
    k = kept(**{B1: {"from": ago(300).isoformat(), "last_read": ago(1).isoformat()},
                B2: {"from": ago(300).isoformat(), "last_read": TODAY.isoformat()}})
    assert F.summary(k, BUCKETS[:2], NOW)["line"] == "Every bucket read in the last 90 days"
    f = F.summary(k, BUCKETS, NOW)
    assert f["value"] == 0 and f["line"] == "2 buckets read in the last 90 days · 1 not known yet"


def test_errors_and_no_log_buckets_are_said():
    k = {"at": NOW.isoformat(), "buckets": {B1: {"days": {}}}, "errors": [{"bucket": B1, "region": "us-east-1", "error": "AccessDenied"}]}
    assert F.summary(k, BUCKETS[:1], NOW)["line"] == "The access logs could not be read. To see why, run tw-s3 reads."
    k = kept(**{B1: {"days": {}, "logged": False}})
    f = F.summary(k, BUCKETS[:1], NOW)
    assert f["line"] == "There is no log bucket yet. To make one, run tw-s3 setup --log-buckets." and f["rows"][0]["state"] == "not-logged"


def test_a_missing_bucket_is_left_out_and_days_are_never_negative():
    k = kept(**{B1: {"from": ago(-3).isoformat(), "last_read": ago(-2).isoformat()}})
    gone = [{"bucket": B2, "status": "missing"}, {"bucket": B1, "status": "ok"}, "junk", {"bucket": ""}]
    f = F.summary(k, gone, NOW)
    assert [r["bucket"] for r in f["rows"]] == [B1] and f["rows"][0]["days"] == 0
    assert f["rows"][0]["line"] == "Last read today"


def test_the_longest_forgotten_bucket_comes_first_and_money_reads_as_the_overview():
    k = kept(**{B1: {"from": ago(400).isoformat(), "last_read": ago(100).isoformat()},
                B2: {"from": ago(400).isoformat(), "last_read": ago(200).isoformat()}})
    f = F.summary(k, BUCKETS[:2], NOW, 90, {B1: (900.0, 20.7), B2: (10.0, 0.30)})
    assert f["rows"][0]["bucket"] == B2 and f["value"] == 2 and f["unit"] == "buckets"
    assert f["line"] == "No reads in 90+ days · $21 a month"


def test_sizes_come_from_each_bucket_s_newest_day():
    hist = {"buckets": {B1: {"days": {ago(3).isoformat(): [1.0, 5, 0.02], ago(1).isoformat(): [2.0, 6, 0.04]}},
                        B2: {"days": {}}}}
    assert F.sizes_from(hist) == {B1: (2.0, 0.04)}


# ------------------------------------------------------------------ settings and the role

@pytest.mark.parametrize("bad", [0, 6, 3651, True, "90", 90.5])
def test_forgotten_after_days_is_seven_to_ten_years(bad):
    with pytest.raises(SettingsError):
        from_dict({"forgotten_after_days": bad})
    assert from_dict({"forgotten_after_days": 7}).forgotten_after_days == 7


def test_the_role_reads_only_the_s3_folder_of_each_log_bucket_and_not_when_turned_off():
    st = {x.get("Sid"): x for x in role_policy(S)["Statement"]}
    assert st["ReadAccessLogs"]["Resource"] == [f"arn:aws:s3:::{LOG_EU}/s3/*", f"arn:aws:s3:::{LOG}/s3/*"]
    assert st["ListAccessLogs"]["Resource"] == [f"arn:aws:s3:::{LOG_EU}", f"arn:aws:s3:::{LOG}"]
    assert set(st["ReadAccessLogs"]["Resource"]) <= set(st["NeverReadObjects"]["NotResource"])
    off = from_dict({"regions": ["us-east-1"], "access_log_buckets": {"us-east-1": LOG}, "access_log_reads": False})
    st = {x.get("Sid"): x for x in role_policy(off)["Statement"]}
    assert "ReadAccessLogs" not in st and "ListAccessLogs" not in st
    assert st["NeverReadObjects"]["NotResource"] == [f"arn:aws:s3:::{LOG}/storage-lens/StorageLens/*",
                                                     f"arn:aws:s3:::{LOG}/inventory/*/tw-s3-inventory/*/manifest.json"]
    # No log bucket at all: no read of any object.
    st = {x.get("Sid"): x for x in role_policy(from_dict({}))["Statement"]}
    assert "ReadAccessLogs" not in st and st["NeverObjectsOrAcls"]["Resource"] == "*"


# ------------------------------------------------------------------ the nightly check and tw-s3 reads

class PassAws:
    """Stands in for AwsAccess: the account and a log reader over made-up log files."""

    def __init__(self, logs: dict[str, FakeLogs]):
        self.logs = logs

    def account_id(self):
        return ACCOUNT

    def s3(self, region):
        raise AssertionError("the check is stood in for")

    def client(self, service, region):
        raise AssertionError("no other client")

    def log_reader(self, region, bucket):
        return F.LogReader(self.logs[bucket], bucket)


def settings_file(tmp_path, **extra) -> str:
    path = tmp_path / "settings.toml"
    lines = [f'state_dir = "{tmp_path / "state"}"', 'regions = ["us-east-1", "eu-west-1"]',
             f'access_log_buckets = {{ us-east-1 = "{LOG}", eu-west-1 = "{LOG_EU}" }}']
    lines += [f"{k} = {json.dumps(v)}" for k, v in extra.items()]
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def stand_in_check(monkeypatch, buckets):
    result = types.SimpleNamespace(clean=True, plans={}, to_dict=lambda: {
        "clean": True, "managed": len(buckets), "counts": {"ok": len(buckets)}, "unmanaged_skipped": 0, "unmanaged": [],
        "buckets": [{**b, "message": "As the recipe says", "differences": [], "tags": {}} for b in buckets], "errors": []}, other_tags={})
    monkeypatch.setattr(CLI, "check", lambda *a, **k: result)


def run(argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, aws=aws, out=out, err=err, inp=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


def test_the_nightly_check_runs_the_pass_after_saving_and_its_output_does_not_change(tmp_path, monkeypatch):
    buckets = [{"bucket": B1, "region": "us-east-1", "status": "ok"}, {"bucket": B3, "region": "eu-west-1", "status": "ok"}]
    stand_in_check(monkeypatch, buckets)
    aws = PassAws({LOG: FakeLogs(files_for(B1, {1: [line(B1, at(ago(1)))]})), LOG_EU: FakeLogs(fail="AccessDenied")})
    settings = settings_file(tmp_path)
    code, out, err = run(["check", "--save", "--json", "--settings", settings], aws)
    assert code == 0 and err == ""
    assert set(json.loads(out)) == {"status", "clean", "managed", "counts", "unmanaged_skipped", "unmanaged", "buckets", "errors"}
    kept = State(tmp_path / "state").access_reads()
    assert kept["buckets"][B1]["days"][ago(1).isoformat()] == [1, 0]
    assert kept["errors"] == [{"bucket": B3, "region": "eu-west-1", "error": "AccessDenied"}]
    # Both kept files have the mark of the account that answered, never its number.
    assert kept["account"] == State(tmp_path / "state").last_check()["account"]
    assert unused.same_account(kept["account"], costs.fingerprint(ACCOUNT))
    assert not any(ACCOUNT in (tmp_path / "state" / f).read_text() for f in ("last-check.json", "access-reads.json"))
    # tw-s3 reads shows it, from the kept files only (the stand-in AWS would fail any call).
    code, out, _ = run(["reads", "--json", "--settings", settings], PassAws({}))
    doc = json.loads(out)
    assert code == 0 and doc["rows"][0]["bucket"] == B1 and doc["rows"][0]["last_read"] == ago(1).isoformat()
    assert doc["errors"][0]["error"] == "AccessDenied"
    code, out, _ = run(["reads", "--settings", settings], PassAws({}))
    assert code == 0 and out.startswith(
        "Forgotten (no reads in 90 days): 0 buckets. 1 bucket read in the last 90 days · 1 not known yet.\nAccess logs read ")
    assert f"  {B3}: waiting · Access logs not read yet" in out
    assert f"  {B3}: access logs could not be read" in out
    for private in (SECRET_KEY, SECRET_IP, PERSON):
        assert private not in out


def test_without_save_or_when_turned_off_no_log_is_read(tmp_path, monkeypatch):
    stand_in_check(monkeypatch, BUCKETS[:1])
    fake = FakeLogs(files_for(B1, {1: [line(B1, at(ago(1)))]}))
    assert run(["check", "--json", "--settings", settings_file(tmp_path)], PassAws({LOG: fake}))[0] == 0
    assert fake.calls == []
    off = settings_file(tmp_path, access_log_reads=False)
    assert run(["check", "--save", "--json", "--settings", off], PassAws({LOG: fake}))[0] == 0
    assert fake.calls == [] and State(tmp_path / "state").access_reads() == {}
    code, out, _ = run(["reads", "--settings", off])
    assert "Reading the access logs is turned off (setting access_log_reads)." in out


def test_a_pass_that_fails_outright_never_fails_the_check(tmp_path, monkeypatch):
    stand_in_check(monkeypatch, BUCKETS[:1])
    monkeypatch.setattr(F, "read_logs", lambda *a, **k: 1 / 0)
    assert run(["check", "--save", "--json", "--settings", settings_file(tmp_path)], PassAws({}))[0] == 0
    assert State(tmp_path / "state").access_reads() == {}


def test_no_pass_when_the_check_could_not_run_or_no_reader(tmp_path):
    state = State(tmp_path / "state")
    state.save_check(None, error="could not reach AWS")
    assert F.run_pass(state, S, PassAws({}), NOW) is None
    assert F.run_pass(state, S, object(), NOW) is None and state.access_reads() == {}


def test_the_text_names_each_bucket_s_cost():
    k = kept(**{B1: {"from": ago(400).isoformat(), "last_read": ago(100).isoformat()}})
    out = F.text(F.summary(k, BUCKETS[:1], NOW, 90, {B1: (159.0, 3.65)}))
    assert f"  {B1}: forgotten · Last read 100 days ago · logs from {ago(400).isoformat()} · $3.65 a month" in out


def test_the_live_reader_lists_and_gets_only(monkeypatch):
    from tidewater_s3.aws import AwsAccess
    fake = FakeLogs(files_for(B1, {1: [line(B1, at(ago(1)))]}))
    made = []
    session = types.SimpleNamespace(client=lambda service, region_name: made.append((service, region_name)) or fake)
    monkeypatch.setattr(AwsAccess, "session", lambda self: session)
    reader = AwsAccess().log_reader("eu-west-1", LOG)
    assert made == [("s3", "eu-west-1")] and reader.bucket == LOG
    assert [k for p in reader.pages(f"s3/{B1}/", f"s3/{B1}/") for k, _ in p] == [log_key(B1, ago(1))]
    with pytest.raises(Exception):
        reader._client.delete_object(Bucket=LOG, Key=log_key(B1, ago(1)))


def test_reads_with_nothing_kept_answers_empty(tmp_path):
    code, out, _ = run(["reads", "--json", "--settings", settings_file(tmp_path)])
    doc = json.loads(out)
    assert code == 0 and doc["value"] is None and doc["rows"] == [] and doc["line"] == "No buckets yet"


# ------------------------------------------------------------------ sample mode and the Overview

def test_sample_mode_shows_two_forgotten_buckets_on_the_overview(tmp_path):
    sample = Sample(from_dict({}), now=lambda: NOW, folder=tmp_path)
    reads = sample.state.access_reads()
    assert reads["buckets"] and all(set(e) <= {"from", "through", "days", "after", "last_read"} for e in reads["buckets"].values())
    from tidewater_s3.web import BucketsTool
    tool = BucketsTool(sample.settings, sample.aws, sample.state, clock=lambda: NOW.timestamp())
    board = tool._overview()["board"]
    card = next(p for r in board for p in r["panels"] if p.get("key") == "drifted")
    assert card["line"].endswith(" · 2 forgotten") and card["pop"]["aside"]["title"].startswith("No reads in 90+ days · $")
    # The pop-up, after the repair plans: one lane per bucket (the 90-day zone), a card per forgotten bucket with its storage page.
    lanes, cards = (r["panels"][0] for r in card["pop"]["rows"][1:])
    assert lanes["kind"] == "lanes" and lanes["zone"]["from"] == 90 and lanes["max"] >= 180
    assert all(r["ink"] in {f"c{n}" for n in range(1, 9)} | {"muted"} for r in lanes["rows"])
    assert cards["kind"] == "cards" and len(cards["items"]) == 2
    assert any(c["button"]["open"].startswith("/v1/pages/buckets/campaigns-") for c in cards["items"])


def test_a_bucket_whose_logs_were_not_read_is_not_counted_as_forgotten():
    old = {"from": ago(300).isoformat(), "last_read": ago(118).isoformat()}
    refused = {**kept(**{B1: old, B2: {**old, "last_read": TODAY.isoformat()}}), "errors": [{"bucket": B1, "region": "us-east-1", "error": "AccessDenied"}]}
    f = F.summary(refused, BUCKETS[:2], NOW, 90, {B1: (159.0, 3.65)})
    assert f["forgotten"] == [] and f["value"] == 0 and f["dollars"] is None
    assert f["line"] == "1 bucket read in the last 90 days · 1 not known yet"
    row = next(r for r in f["rows"] if r["bucket"] == B1)
    assert row["state"] == F.NOT_SURE and row["line"] == "Not sure: its newest access logs are not read yet. Last read 118 days ago"
    alone = F.summary(kept(**{B1: {**old, "cut": True}}), BUCKETS[:1], NOW)
    assert alone["value"] is None and alone["line"] == "Not sure yet: Tidewater couldn't read some access logs"


def test_a_busy_bucket_never_keeps_the_others_waiting_for_good():
    """More new files each night than a night reads: the bucket after it in the alphabet still has its turn."""
    busy, quiet = sorted((B1, B2))
    fake, doc, read = FakeLogs({}), None, []
    for night in range(4):
        n = 10 - night
        fake.files.update({k: v.encode() for k, v in {**files_for(busy, {n: [line(busy, at(ago(n)))] * 30}),
                                                      **files_for(quiet, {n: [line(quiet, at(ago(n)))]})}.items()})
        doc = F.read_logs(readers({LOG: fake}), [{"bucket": b, "region": "us-east-1"} for b in (busy, quiet)], S,
                          json.loads(json.dumps(doc)), NOW + timedelta(days=night), max_files=20)
        read.append(sum(v[0] for v in doc["buckets"][quiet]["days"].values()))
    assert read == [0, 2, 3, 4]
    assert len(doc["buckets"][busy]["days"]) > 1        # and the busy one goes on too


def test_the_reads_command_ends_its_line_once_and_does_not_send_people_to_itself():
    failed = {**kept(), "errors": [{"bucket": B1, "error": "AccessDenied"}]}
    found = F.summary(failed, BUCKETS[:1], NOW)
    assert found["line"].endswith("To see why, run tw-s3 reads.")       # on the Dashboard
    assert "run tw-s3 reads" not in F.text(found) and ".." not in F.text(found)
    nowhere = F.summary(kept(**{B1: {"days": {}, "logged": False}}), BUCKETS[:1], NOW)
    assert "run tw-s3 setup --log-buckets.\n" in F.text(nowhere)
