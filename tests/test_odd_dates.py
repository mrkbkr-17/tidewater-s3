"""Files and versions with odd dates: 1970, far in the future, the same second, other time zones, or none at all. They are listed,
sorted, found with --at and counted right.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Offline either way. The dates are
put into the answer S3 (or its stand-in) gives, version by version.
"""

import time
from datetime import datetime, timedelta, timezone

import pytest

from tidewater_s3 import dates as D
from tidewater_s3 import files as F
from tidewater_s3 import next_days as N
from tidewater_s3 import old_versions as O
from tidewater_s3.archive import of_listing
from tidewater_s3.copy_status import is_late
from tidewater_s3.state import when_text

from test_files import BUCKET
from test_multipart_abort_edges import look as look_uploads
from test_multipart_abort_edges import rule
from test_multipart_resume import upload
from test_next_days import BUCKET as LISTED
from test_next_days import NOW as LISTED_NOW
from test_next_days import OWNER, Listing, count, expire, move, old, plan, v
from test_old_versions import Bucket
from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)
from test_versioned_objects import KEY, ok, store, tw  # noqa: F401  (store is a fixture)

UTC = timezone.utc
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
FAR = datetime(2099, 1, 1, tzinfo=UTC)
END = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
DAY = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
NONE = object()          # S3 gives no date


class Through:
    """Everything of another object, but for what a subclass has itself."""

    def __init__(self, real, dates):
        self._real, self._dates = real, dates

    def __getattr__(self, name):
        return getattr(self._real, name)


class Client(Through):
    def _dated(self, answer):
        for part in ("Versions", "DeleteMarkers", "Contents"):
            for e in answer.get(part) or ():
                when = self._dates.get(e.get("VersionId"), self._dates.get(e["Key"]))
                if when is NONE:
                    del e["LastModified"]
                elif when is not None:
                    e["LastModified"] = when
        return answer

    def list_object_versions(self, **kw):
        return self._dated(self._real.list_object_versions(**kw))

    def list_objects_v2(self, **kw):
        return self._dated(self._real.list_objects_v2(**kw))


class Files(Through):
    def client(self, service, region):
        real = self._real.client(service, region)
        return Client(real, self._dates) if service == "s3" else real


@pytest.fixture
def dated(store):  # noqa: F811
    """dated(date, date, ...): one file with these versions, the oldest first; the sign-in that lists them, and their IDs."""
    def make(*dates):
        made = [store.put(b"x" * (i + 1)) for i in range(len(dates))]
        return Files(store.files, dict(zip(made, dates))), made
    return make


@pytest.fixture
def zone(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("this system cannot change its time zone in a test")

    def to(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield to
    monkeypatch.undo()
    time.tzset()


def listed(files, *argv):
    return ok(files, "versions", BUCKET, KEY, *argv)


def ids(doc):
    return [e["version_id"] for e in doc["entries"]]


# ------------------------------------------------------------ shown and sorted

def test_1970_and_the_far_future_are_shown_as_they_are(dated):
    files, (first, second, third) = dated(EPOCH, DAY, FAR)
    doc = listed(files)
    assert ids(doc) == [third, second, first]
    assert [e["modified"] for e in doc["entries"]] == ["2099-01-01T00:00:00Z", "2026-12-01T10:00:00Z", "1970-01-01T00:00:00Z"]
    assert doc["entries"][0]["days"] < -20_000 and doc["entries"][2]["days"] > 20_000
    lines = tw(files, "versions", BUCKET, KEY)[1].splitlines()
    ahead, ago = (next(x for x in lines if x.startswith(f"  {i} ")) for i in (third, first))
    assert "2099-01-01 00:00 UTC (" in ahead and "days ahead of today)" in ahead and "(today)" not in ahead
    assert "1970-01-01 00:00 UTC (" in ago and "days ago)" in ago


@pytest.mark.parametrize("when", [EPOCH, FAR, NONE])
def test_the_current_version_comes_first_whatever_its_date(dated, when):
    files, (first, second, now) = dated(DAY, DAY + timedelta(days=1), when)
    doc = listed(files)
    assert ids(doc) == [now, second, first] and doc["entries"][0]["latest"]
    assert doc["pick"] == second            # the newest older one
    [f] = ok(files, "files", BUCKET, "notes", "--versions")["files"]
    assert [x["version_id"] for x in f["versions"]] == [now, second, first]
    assert (f["size"], f["modified"]) == (3, doc["entries"][0]["modified"])


def test_the_same_second_keeps_the_order_s3_lists_them_in(dated):
    files, made = dated(*[DAY] * 6)
    raw = files.client("s3", "us-east-1").list_object_versions(Bucket=BUCKET, Prefix=KEY)["Versions"]
    want = [e["VersionId"] for e in sorted(raw, key=lambda e: not e["IsLatest"])]
    assert ids(listed(files)) == ids(listed(files)) == want and sorted(want) == sorted(made)
    [f] = ok(files, "files", BUCKET, "notes", "--versions")["files"]
    assert [x["version_id"] for x in f["versions"]] == want


def test_parts_of_a_second_count_where_they_are_given(dated):
    files, (a, b, c, now) = dated(DAY + timedelta(milliseconds=700), DAY + timedelta(milliseconds=100), DAY + timedelta(milliseconds=400),
                                  DAY + timedelta(seconds=1))
    assert ids(listed(files)) == [now, a, c, b]


def test_time_zones_are_compared_as_moments(dated):
    tokyo, newyork = timezone(timedelta(hours=9)), timezone(timedelta(hours=-5))
    files, (first, second, third) = dated(datetime(2026, 12, 2, 1, 0, tzinfo=tokyo),              # 16:00 UTC, the day before
                                          datetime(2026, 12, 1, 12, 0, tzinfo=newyork),           # 17:00 UTC
                                          datetime(2026, 12, 1, 18, 0, tzinfo=UTC))
    doc = listed(files)
    assert ids(doc) == [third, second, first]
    assert [e["modified"][11:16] for e in doc["entries"]] == ["18:00", "17:00", "16:00"]
    assert listed(files, "--at", "2026-12-01T16:30:00Z")["pick"] == first
    assert listed(files, "--at", "2026-12-01T17:30:00Z")["pick"] == second


def test_a_missing_date_comes_last_and_is_said(dated):
    files, (first, second, third, now) = dated(DAY, NONE, DAY + timedelta(days=1), DAY + timedelta(days=2))
    doc = listed(files)
    assert ids(doc) == [now, third, first, second]
    assert (doc["entries"][3]["modified"], doc["entries"][3]["days"]) == ("", None)
    text = tw(files, "versions", BUCKET, KEY)[1]
    assert f"  {second}  no date given  2 bytes" in text and "earlier" not in text
    assert "no date given" in tw(files, "files", BUCKET, "notes", "--versions")[1]


def test_the_plain_listing_stays_by_name(store):  # noqa: F811
    for key in ("notes/a", "notes/b", "notes/c", "notes/d"):
        store.put(b"x", key)
    files = Files(store.files, {"notes/a": FAR, "notes/b": NONE, "notes/c": EPOCH, "notes/d": DAY})
    doc = ok(files, "files", BUCKET, "notes")
    assert [(f["name"], f["modified"][:4]) for f in doc["files"]] == [("a", "2099"), ("b", ""), ("c", "1970"), ("d", "2026")]
    lines = [x for x in tw(files, "files", BUCKET, "notes")[1].splitlines() if x[:4] in ("  a ", "  b ", "  c ", "  d ")]
    assert [next(w for w in ("2099-01-01", "no date given", "1970-01-01", "2026-12-01") if w in x) for x in lines] == [
        "2099-01-01", "no date given", "1970-01-01", "2026-12-01"]


# ------------------------------------------------------------ found with --at

def test_at_finds_the_version_of_1970_and_passes_over_the_future(dated):
    files, (first, second, third) = dated(EPOCH, DAY, FAR)
    assert listed(files, "--at", "1970-01-01")["pick"] == first
    assert listed(files, "--at", "1999-12-31")["pick"] == first
    assert listed(files, "--at", "2026-12-22")["pick"] == second
    late = listed(files, "--at", "2099-01-01")
    assert (late["pick"], late["restore_command"]) == (third, None)
    assert listed(files, "--at", "1969-12-31")["state_then"] == "not yet"


@pytest.mark.parametrize("dates", [(DAY, NONE), (NONE, DAY), (NONE, NONE)])
def test_at_does_not_guess_when_a_date_is_missing(dated, dates):
    files, _ = dated(*dates)
    code, out, err = tw(files, "versions", BUCKET, KEY, "--at", "2026-12-10")
    assert code == 1 and not out and "S3 gives no date for" in err and f"tw-s3 versions {BUCKET} {KEY}" in err


# ------------------------------------------------------------ old versions and what rules would do

def test_old_versions_are_oldest_first_with_the_undated_last(dated):
    files, (a, b, c, now) = dated(EPOCH, NONE, DAY, DAY + timedelta(days=1))
    doc = O.look(files.client("s3", "us-east-1"), BUCKET, files.who()["account"], "us-east-1", days=30, now=NOW)
    # c was replaced by now, a by c; when b was replaced is not known.
    assert [(r["version_id"], r["replaced_at"][:10], r["days"]) for r in doc["old_versions"]] == [
        (a, "2026-12-01", 21), (c, "2026-12-02", 20), (b, "", None)]
    assert (doc["count"], sum(x["count"] for x in doc["by_age"]), doc["trim"]["next_run"]["count"]) == (3, 3, 0)
    text = O.text(doc)
    assert "no date given for when it was replaced or deleted, version " + b in text
    assert tw(files, "old-versions", BUCKET, "--limit", "5")[0] == 0


def old_ones(*rows, **kw):
    """old-versions of a made-up listing, in which a row marked undated has no date."""
    made = Bucket(*rows, **kw)
    for r in rows:
        if r.pop("undated", False):
            del r["LastModified"]
    return O.look(made, LISTED, OWNER, "us-east-1", days=30, now=LISTED_NOW)


def test_what_an_undated_version_replaced_is_not_said_to_go_early():
    doc = old_ones({**v("a", 1), "undated": True}, v("a", 900, latest=False))
    [r] = doc["old_versions"]
    assert (r["replaced_at"], r["days"], doc["trim"]["next_run"]["count"]) == ("", None, 0)


def test_a_version_was_not_replaced_before_it_was_written():
    """The current version is dated 1970, the one it replaced last week."""
    doc = old_ones({**v("a", 0), "LastModified": EPOCH}, v("a", 7, latest=False))
    assert doc["old_versions"][0]["days"] == 7 and doc["trim"]["next_run"]["count"] == 0


def test_an_old_version_replaced_in_the_future_is_counted_and_not_due():
    doc = old_ones({**v("a", 0), "LastModified": FAR}, v("a", 900, latest=False))
    assert doc["old_versions"][0]["days"] < -20_000 and doc["trim"]["next_run"]["count"] == 0
    assert [x["count"] for x in doc["by_age"]] == [0, 0, 0, 0, 1]
    assert "days ahead of today)" in O.text(doc)


@pytest.mark.parametrize("when", [FAR, END])
def test_rules_leave_a_file_from_the_future_alone(when):
    said = count(plan(expire(30), move(("STANDARD_IA", 30)), old(30)), {**v("a", 0), "LastModified": when})
    assert said[0] == "In the next 30 days nothing that is in the bucket now moves or expires."


def test_rules_take_a_file_from_1970_at_once():
    assert "1 file (1.0 GB) expires" in count(plan(expire(30)), {**v("a", 0), "LastModified": EPOCH})[0]


def test_an_early_delete_fee_is_never_more_than_the_whole_minimum():
    rule = {"ID": "on", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Date": datetime(2026, 12, 25, tzinfo=UTC)}}
    fees = []
    for when in (LISTED_NOW, FAR):
        rules = N.Rules({"lifecycle": plan(rule).expected["lifecycle"], "versioning": "off"}, "us-east-1", LISTED_NOW)
        rules.version("a", 1024 ** 3, "GLACIER", when, None, 0)
        fees.append(rules.tally.early)
    assert 0 < fees[0] <= fees[1] < fees[0] * 1.2


def test_a_plan_counts_files_without_a_date_as_new():
    class Undated(Listing):
        def list_object_versions(self, **kw):
            page = super().list_object_versions(**kw)
            return {**page, "Versions": [{k: x for k, x in r.items() if k != "LastModified"} for r in page["Versions"]],
                    "DeleteMarkers": [{k: x for k, x in r.items() if k != "LastModified"} for r in page["DeleteMarkers"]]}

    rows = [v("a", 900), v("a", 950, latest=False), v("b", 900, marker=True), v("b", 950, latest=False)]
    assert "nothing that is in the bucket now" in N.count(plan(expire(60), old(60)), Undated(*rows), OWNER, LISTED_NOW)[0]


def test_unfinished_uploads_with_odd_dates():
    dates = {"u1": EPOCH, "u2": FAR, "u3": END, "u4": None}
    made = [{**upload(i + 1), "Initiated": when} for i, when in enumerate(dates.values())]
    doc, text = look_uploads(made, [rule(7)])
    found = {u["upload_id"]: u for u in doc["uploads"]}
    assert [found[u]["overdue"] for u in dates] == [True, False, False, False]
    assert (found["u3"]["clears_at"], found["u4"]["clears_at"]) == ("9999-12-31T23:59:59Z", None)
    assert found["u1"]["days"] > 20_000 and found["u2"]["days"] < -20_000 and found["u4"]["days"] is None
    assert "started 1970-01-01 00:00 UTC (" in text and "days ahead of today)" in text and "no date given" in text


# ------------------------------------------------------------ the parts all of these use

def test_a_date_without_a_zone_is_utc_not_this_machines(zone):
    zone("America/New_York")
    assert F._iso(datetime(2026, 12, 1, 10, 0)) == "2026-12-01T10:00:00Z"
    assert D.moment("2026-12-01T10:00:00") == DAY and D.moment("no date") is None is D.moment(None)


@pytest.mark.parametrize("name, epoch, end", [("America/New_York", "1969-12-31 19:00 ET", "9999-12-31 18:59 ET"),
                                              ("Asia/Tokyo", "1970-01-01 09:00 JST", "9999-12-31 23:59 UTC")])
def test_the_ends_of_the_calendar_are_shown_in_every_zone(zone, name, epoch, end):
    zone(name)
    assert when_text("1970-01-01T00:00:00Z") == epoch and when_text("9999-12-31T23:59:59Z") == end


def test_an_archived_files_end_is_said_in_utc():
    until = datetime(2026, 12, 2, 1, 0, tzinfo=timezone(timedelta(hours=9)))
    entry = {"StorageClass": "GLACIER", "RestoreStatus": {"IsRestoreInProgress": False, "RestoreExpiryDate": until}}
    assert of_listing(entry) == {"state": "restored", "until": "2026-12-01T16:00:00Z"}


def test_days_since_allows_for_clocks_that_differ():
    assert [D.days_since(NOW + timedelta(seconds=s), NOW) for s in (0, 60, -60, 86_399, 86_400, -86_400)] == [0, 0, 0, 0, -1, 1]
    assert D.with_age("2026-12-23T12:00:00Z", -1) == "2026-12-23 12:00 UTC (1 day ahead of today)"


def test_years_before_1000_still_sort_as_text():
    early = D.utc_text(datetime(987, 1, 1, tzinfo=UTC))
    assert early == "0987-01-01T00:00:00Z" and early < D.utc_text(EPOCH) < D.utc_text(NOW) < D.utc_text(END)


def test_a_waiting_copy_with_an_odd_date():
    assert [is_late(F._iso(t), NOW) for t in (EPOCH, NOW, FAR, None)] == [True, False, False, False]
