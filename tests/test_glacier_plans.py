"""Plans that touch archived files say a restore is needed first, with days and cost, and a one-time copy does not fail half way.
Stand-in AWS only."""
import botocore.session
import pytest
from botocore.validate import ParamValidator

from tidewater_s3 import archive as ARCH
from tidewater_s3.apply import apply_plan
from tidewater_s3.backups import cost_note, plan_backup
from tidewater_s3.change import plan_change
from tidewater_s3.empty import plan_empty
from tidewater_s3.replication import cost_note as copy_cost, plan_replication
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings

COLD = {"size_gb": 150.0, "objects": 1000, "standard_gb": 30.0,
        "types": {"StandardStorage": 30.0, "GlacierStorage": 100.0, "DeepArchiveStorage": 20.0}}
WARM = {"size_gb": 30.0, "objects": 1000, "standard_gb": 30.0, "types": {"StandardStorage": 30.0}}
TIERS = {"size_gb": 50.0, "objects": 10, "types": {"IntelligentTieringFAStorage": 10.0, "IntelligentTieringAAStorage": 40.0}}


@pytest.fixture
def sample(tmp_path):
    return Sample(Settings(), folder=tmp_path)


@pytest.fixture
def names(sample):
    def find(part):
        return next(n for n in sorted(sample.aws.world.buckets) if part in n)
    return {"from": find("crm-prod"), "to": find("shop-prod")}


@pytest.fixture
def account(sample):
    return sample.aws.world.account


def copy(sample, names, account, overview, **kw):
    return plan_replication(sample.aws, account, sample.settings, names["from"], names["to"], overview=overview,
                            **{"existing": True, **kw})


def said(plan):
    return "\n".join(plan.notes)


def job_of(plan):
    return next(c.parameters for c in plan.calls if c.operation == "CreateJob")


def run_job(job, files):
    """S3 Batch Operations as its guide has it: an archived file fails; from 1,000 tasks on, over half failed stops the job."""
    wanted = job["ManifestGenerator"]["S3JobManifestGenerator"]["Filter"].get("MatchAnyStorageClass")
    done = failed = 0
    for cls in files:
        if wanted and cls not in wanted:
            continue
        done += 1
        failed += cls in ARCH.COLD
        if done >= 1000 and failed / done > 0.5:
            return "Failed", done - failed
    return "Complete", done - failed


# ------------------------------------------------------------ the one-time copy

def test_the_one_time_copy_does_not_stop_half_way(sample, names, account):
    job = job_of(copy(sample, names, account, COLD))
    files = ["DEEP_ARCHIVE"] * 900 + ["GLACIER"] * 900 + ["STANDARD"] * 500 + ["GLACIER_IR"] * 100
    assert run_job(job, files) == ("Complete", 600)
    job["ManifestGenerator"]["S3JobManifestGenerator"]["Filter"].pop("MatchAnyStorageClass")
    assert run_job(job, files) == ("Failed", 0)     # what happened without the filter


def test_s3_takes_the_job(sample, names, account):
    shape = botocore.session.get_session().get_service_model("s3control").operation_model("CreateJob").input_shape
    job = job_of(copy(sample, names, account, COLD))
    assert not ParamValidator().validate(job, shape).has_errors()
    filters = shape.members["ManifestGenerator"].members["S3JobManifestGenerator"].members["Filter"]
    known = set(filters.members["MatchAnyStorageClass"].member.enum)
    assert known - set(ARCH.READABLE) == set(ARCH.COLD)


def test_the_copy_says_restore_first_with_days_and_cost(sample, names, account):
    text = said(copy(sample, names, account, COLD))
    assert "120 GB in this bucket is archived (100 GB in Glacier Flexible Retrieval, 20 GB in Glacier Deep Archive)" in text
    assert "restore it first" in text and "3 to 5 hours" in text and "up to 12 hours" in text
    assert "about $1.40 for all of it" in text and "7 say" in text
    assert f"tw-s3 class {names['from']} KEY STANDARD --apply" in text
    assert "folder's own share" not in text
    assert "folder's own share is not known" in said(copy(sample, names, account, COLD, folder="raw"))


def test_sizes_not_known_still_say_it_and_nothing_archived_says_nothing(sample, names, account):
    text = said(copy(sample, names, account, None))
    assert "leaves out files in Glacier Flexible Retrieval or Glacier Deep Archive" in text
    assert "about $0.01 per GB from Glacier Flexible Retrieval and about $0.02 per GB from Glacier Deep Archive" in text
    assert "restore" not in said(copy(sample, names, account, WARM)).lower()
    assert "restore" not in said(copy(sample, names, account, COLD, existing=False)).lower()     # only new files are copied


def test_archive_tiers_of_intelligent_tiering_are_restored_before_the_plan(sample, names, account):
    text = said(copy(sample, names, account, TIERS))
    assert "Restore first: 40 GB" in text and "more than half" in text and "costs nothing" in text


def test_a_class_the_job_cannot_name_is_said_to_be_left_out(sample, names, account):
    old = {"size_gb": 2.0, "objects": 3, "types": {"ReducedRedundancyStorage": 2.0}}
    assert "Files in Reduced Redundancy are left out" in said(copy(sample, names, account, old))
    assert "Reduced Redundancy" not in said(copy(sample, names, account, WARM))


@pytest.mark.parametrize("cls,days,hours", [("GLACIER", 90, "3 to 5 hours"), ("DEEP_ARCHIVE", 180, "up to 12 hours")])
def test_copies_kept_archived_say_so(sample, names, account, cls, days, hours):
    text = said(copy(sample, names, account, WARM, existing=False, storage_class=cls))
    assert "no one can open one until it is restored" in text and hours in text and f"at least {days} days" in text
    assert "no one can open" not in said(copy(sample, names, account, WARM, existing=False, storage_class="GLACIER_IR"))


def test_the_plan_applies_with_no_sizes_at_apply(sample, names, account):
    """The sizes are in the notes only: apply makes the plan again without them and it is still the same plan."""
    plan = copy(sample, names, account, COLD)
    result = apply_plan(plan, sample.aws.s3(plan.region), account, confirm=plan.bucket, settings=sample.settings,
                        target_for=sample.aws.client)
    assert result.status == "done", result.message


def test_transfer_cost_leaves_archived_files_out():
    s = Settings()
    assert "for the 30 GB there now that is not archived" in copy_cost(s, COLD, True)
    assert "for all 30 GB there now" in copy_cost(s, WARM, True)


# ------------------------------------------------------------ backups

def test_backups_leave_archived_files_out_of_the_words_and_the_price(sample, names, account):
    def text(overview):
        return said(plan_backup(sample.aws, account, sample.settings, names["from"], "weekly", 35, overview))
    cold = text(COLD)
    assert "AWS Backup leaves those files out" in cold and "about $1.40" in cold and "The next backup then takes it." in cold
    assert "one full copy of 30 GB (Overview size, without the archived files)" in cold
    assert "archived" not in text(WARM) and "one full copy of 30 GB (Overview size)." in text(WARM)
    assert "AWS does not say whether" in text(TIERS)
    only = {"size_gb": 5.0, "objects": 3, "types": {"GlacierStorage": 5.0}}
    assert "nothing to back up now" in cost_note(Settings(), only, 35)


# ------------------------------------------------------------ storage moves and emptying

def test_storage_moves_to_the_archive_and_away_from_it(sample, names, account):
    def plan(spec, overview):
        return plan_change(sample.aws.s3, account, sample.settings, names["from"], transitions=(spec,), overview=overview)
    there = plan("GLACIER:90", WARM)
    assert "must be restored before reading" in said(there) and "stay readable for the days asked for" in said(there)
    assert "Files archived already" not in said(there)
    assert "Files archived already stay archived" in said(plan("STANDARD_IA:60", COLD)) and "$1.40" in said(plan("STANDARD_IA:60", COLD))
    done = apply_plan(there, sample.aws.s3(there.region), account, confirm=there.bucket, settings=sample.settings,
                      target_for=sample.aws.client)
    assert done.status == "done", done.message
    back = said(plan("STANDARD_IA:60", None))       # no sizes known, but the rules it had archive files
    assert "Files archived already stay archived" in back and "about $0.01 per GB" in back
    kept = plan_change(sample.aws.s3, account, sample.settings, names["from"], retention_days=500, overview=COLD)
    assert "Files archived already" not in said(kept)     # the moves stay as they are
    assert "no restore is needed" in said(plan_empty(sample.aws.s3, account, sample.settings, names["from"]))
    assert "leaves out files in Glacier" in said(copy(sample, names, account, WARM))     # they will be, by the rule


# ------------------------------------------------------------ odd readings

@pytest.mark.parametrize("overview,want", [
    (None, None), ("x", None), ({}, None), ({"types": None, "size_gb": 3}, None), ({"size_gb": 0.0}, {}), ({"size_gb": False}, None),
    ({"types": {"GlacierStorage": True, "DeepArchiveStorage": float("nan")}}, {}),
    ({"types": {"GlacierStorage": -1, "DeepArchiveStorage": "2"}}, {}),
    ({"types": {"GlacierInstantRetrievalStorage": 9.0}}, {}), ({"types": {"DeepArchiveStorage": 2}}, {"DEEP_ARCHIVE": 2.0})])
def test_sizes_that_cannot_be_read_are_not_known(overview, want):
    assert ARCH.held(overview) == want


def test_only_the_two_archive_classes_count_as_moves_there():
    assert [ARCH.moves_there(t) for t in ("GLACIER_IR:90", "", None, "logs=GLACIER:90", "STANDARD_IA:30+DEEP_ARCHIVE:180")] == \
        [False, False, False, True, True]
