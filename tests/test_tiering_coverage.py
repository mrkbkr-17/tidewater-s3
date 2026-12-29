"""Storage tiers and Intelligent-Tiering coverage: storage class rules
(parsing, folders, expiry), savings and cost estimates on made-up storage readings, catches, archive tiers and
inventory plans on a made-up S3 (botocore Stubber), and the forms. Offline: no AWS calls."""

from __future__ import annotations

import json

import pytest

from conftest import ACCOUNT, owner, stub_calls
from test_tiering import BASE, BUCKET, HAND_TIERING, LOG, LOG_POLICY, REGION, S, read_inventory, read_tiering
from tidewater_s3 import storage_card as SC
from tidewater_s3 import tiering as TI
from tidewater_s3 import transitions as T
from tidewater_s3.apply import apply_plan, needs_name
from tidewater_s3.recipe import BucketRequest, PlanRefused, storage_notes
from tidewater_s3.settings import Settings, from_dict
from tidewater_s3.stats import STORAGE_TYPES
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool
from tidewater_toolkit.serve import Person

ARCHIVE_INSTANT = STORAGE_TYPES["IntelligentTieringAIAStorage"][1]     # Intelligent-Tiering, unread 90 days

FOLDER_RE = __import__("re").compile(r"[a-z0-9][a-z0-9/_-]*")


def tags_with(moves: str | None) -> dict:
    """The bucket's tags with its storage moves (TwTransitions) replaced; None: Standard only."""
    tags = dict(BASE.expected["tags"])
    tags.pop("TwTransitions", None)
    if moves:
        tags["TwTransitions"] = moves
    return {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}


def rule(spec):
    return next(T.rules([spec]))


# ------------------------------------------------------------ storage class rules

@pytest.mark.parametrize("value,steps", [
    ("INTELLIGENT_TIERING:0", (("INTELLIGENT_TIERING", 0),)),
    ("STANDARD_IA:30", (("STANDARD_IA", 30),)),
    ("GLACIER_IR:1", (("GLACIER_IR", 1),)),
    ("GLACIER:90", (("GLACIER", 90),)),
    ("DEEP_ARCHIVE:180", (("DEEP_ARCHIVE", 180),)),
    ("STANDARD_IA:30+GLACIER:60", (("STANDARD_IA", 30), ("GLACIER", 60))),
    ("STANDARD_IA:30+INTELLIGENT_TIERING:60", (("STANDARD_IA", 30), ("INTELLIGENT_TIERING", 60))),
    ("INTELLIGENT_TIERING:0+GLACIER_IR:10+DEEP_ARCHIVE:200",
     (("INTELLIGENT_TIERING", 0), ("GLACIER_IR", 10), ("DEEP_ARCHIVE", 200))),
    (" STANDARD_IA:30 + GLACIER_IR:90 ", (("STANDARD_IA", 30), ("GLACIER_IR", 90))),
    ("GLACIER:00090", (("GLACIER", 90),)),
])
def test_chains_taken(value, steps):
    assert T.parse_chain(value) == steps
    assert T.parse_chain(T.chain_text(steps)) == steps


@pytest.mark.parametrize("value,words", [
    ("", "choose"), ("STANDARD:30", "choose"), ("ONEZONE_IA:30", "choose"), ("glacier:90", "choose"),
    ("GLACIER", "choose"), ("GLACIER:", "choose"), ("GLACIER:-1", "choose"), ("GLACIER:1.5", "choose"),
    ("GLACIER:123456", "choose"), ("GLACIER:90+", "choose"), ("GLACIER:0", "at least 1 day"),
    ("DEEP_ARCHIVE:0", "at least 1 day"), ("STANDARD_IA:29", "at least 30 days"),
    ("GLACIER:90+STANDARD_IA:120", "cannot follow"), ("GLACIER:90+GLACIER:120", "cannot follow"),
    ("GLACIER_IR:90+GLACIER:90", "more days"), ("GLACIER_IR:90+GLACIER:60", "more days"),
    ("STANDARD_IA:30+GLACIER:59", "30 days before the next step"),
])
def test_chains_refused(value, words):
    with pytest.raises(ValueError, match=words):
        T.parse_chain(value)


def test_presets_resolve_and_builtin_smart():
    assert T.preset("smart", {}) == "INTELLIGENT_TIERING:0"
    assert T.preset("smart", {"smart": "GLACIER:90"}) == "GLACIER:90"     # the settings' own name wins
    assert T.preset("GLACIER:90", {}) == "GLACIER:90"
    assert T.resolve(("cold",), {"cold": "STANDARD_IA:30+GLACIER:90"}, 365, (), FOLDER_RE) == (
        "STANDARD_IA:30+GLACIER:90",)
    with pytest.raises(ValueError, match="choose"):
        T.resolve(("nosuchpreset",), {}, 365, (), FOLDER_RE)


def test_resolve_scopes():
    presets = {"cold": "STANDARD_IA:30+GLACIER:90"}
    assert T.resolve(("logs=cold", "raw=smart"), presets, 365, (), FOLDER_RE) == (
        "logs=STANDARD_IA:30+GLACIER:90", "raw=INTELLIGENT_TIERING:0")
    with pytest.raises(ValueError, match="whole bucket's moves already cover"):
        T.resolve(("smart", "logs=cold"), presets, 365, (), FOLDER_RE)
    with pytest.raises(ValueError, match="cover the same files"):
        T.resolve(("raw=smart", "raw/2026=cold"), presets, 365, (), FOLDER_RE)
    assert T.resolve(("raw=smart", "raw2=cold"), presets, 365, (), FOLDER_RE)       # raw2/ is not under raw/
    for bad in ("Logs=smart", "a:b=smart", "x" * 61 + "=smart", "=smart"):
        with pytest.raises(ValueError):
            T.resolve((bad,), presets, 365, (), FOLDER_RE)


def test_resolve_moves_must_come_before_expiry():
    with pytest.raises(ValueError, match="before expiry"):
        T.resolve(("GLACIER:365",), {}, 365, (), FOLDER_RE)
    assert T.resolve(("GLACIER:364",), {}, 365, (), FOLDER_RE)
    with pytest.raises(ValueError, match="before expiry"):
        T.resolve(("logs=GLACIER:90",), {}, 365, (("logs", 60),), FOLDER_RE)
    with pytest.raises(ValueError, match="before expiry"):      # a folder under an expiring folder
        T.resolve(("logs/old=GLACIER:90",), {}, 365, (("logs", 60),), FOLDER_RE)
    assert T.resolve(("logs=GLACIER:90",), {}, 365, (("logs", None), ("other", 30)), FOLDER_RE)


def test_resolve_keeps_the_tag_under_256_characters():
    many = tuple(f"folder{i:02d}=STANDARD_IA:30+GLACIER_IR:90+DEEP_ARCHIVE:300" for i in range(6))
    with pytest.raises(ValueError, match="256"):
        T.resolve(many, {}, 400, (), FOLDER_RE)


def test_rules_and_words():
    assert rule("raw=STANDARD_IA:30+GLACIER:120") == {
        "ID": "transition:raw", "Status": "Enabled", "Filter": {"Prefix": "raw/"},
        "Transitions": [{"StorageClass": "STANDARD_IA", "Days": 30}, {"StorageClass": "GLACIER", "Days": 120}]}
    assert rule("INTELLIGENT_TIERING:0")["ID"] == "transition:/"
    assert T.describe_spec("INTELLIGENT_TIERING:0") == "Whole bucket: Intelligent-Tiering from day 0"
    assert T.describe_spec("logs=STANDARD_IA:30+DEEP_ARCHIVE:200") == (
        "logs/: Standard-IA after 30 days, then Deep Archive after 200 days")
    assert T.only_smart([rule("INTELLIGENT_TIERING:0")]) and T.only_smart([])
    assert not T.only_smart([rule("INTELLIGENT_TIERING:0+GLACIER:90")])


# ------------------------------------------------------------ savings and sizes

STD = 0.023


@pytest.mark.parametrize("spec,per_gb", [
    ("STANDARD_IA:30", STD - 0.0125), ("GLACIER_IR:30", STD - 0.004), ("GLACIER:30", STD - 0.0036),
    ("DEEP_ARCHIVE:30", STD - 0.00099), ("INTELLIGENT_TIERING:0", STD - ARCHIVE_INSTANT),
    ("STANDARD_IA:30+DEEP_ARCHIVE:200", STD - 0.00099), ("STANDARD_IA:30+INTELLIGENT_TIERING:60", STD - ARCHIVE_INSTANT),
])
def test_ceiling_is_standard_less_the_last_class(spec, per_gb):
    assert T.ceiling(rule(spec), {"standard_gb": 100.0}) == pytest.approx(100 * per_gb)
    assert T.ceiling(rule(spec), None) is None and T.ceiling(rule(spec), {}) is None


def test_saving_sentence_words():
    r = rule("GLACIER_IR:30")
    assert T.saving_sentence(r, None) == "Could save money; how much shows once the Overview has storage numbers."
    assert T.saving_sentence(r, {"standard_gb": 0.1}) == "Could save less than a cent a month."
    assert T.saving_sentence(r, {"standard_gb": 0.0}) == "Could save nothing yet: nothing is in Standard now."
    assert T.saving_sentence(r, {"standard_gb": 100_000.0}) == "Could save up to $1,900.00 a month."
    assert T.saving_sentence(rule("raw=GLACIER_IR:30"), None).startswith("raw/ could save money")


@pytest.mark.parametrize("gb,text", [(2_000_000.0, "2,000,000 GB"), (1536.4, "1,536 GB"), (100.0, "100 GB"),
                                     (12.5, "12.5 GB"), (10.0, "10 GB"), (0.0001234, "0.0001 GB"), (0.0, "0 GB")])
def test_savings_size_never_in_e_notation(gb, text):
    line = T.savings(rule("GLACIER_IR:30"), {"standard_gb": gb, "standard_day": "2026-12-16"})
    assert f": {text} in Standard (2026-12-16)." in line and "e+" not in line


def test_savings_move_fee_and_monitoring():
    line = T.savings(rule("STANDARD_IA:30+GLACIER:120"), {"standard_gb": 10.0, "objects": 2_000_000})
    assert "Moving costs $0.04 per 1,000 objects once (about $80.00 for 2,000,000 objects at most)." in line
    line = T.savings(rule("INTELLIGENT_TIERING:0"), {"standard_gb": 10.0, "objects": 4_000_000})
    assert "about $40.00 for 4,000,000 objects" in line and "monitoring at most $10.00 a month" in line
    line = T.savings(rule("INTELLIGENT_TIERING:0"), {"standard_gb": 1.0, "objects": 5})
    assert "about less than a cent for 5 objects" in line and "monitoring at most less than a cent" in line
    assert "$0.00" not in line.split("Moving")[1]
    for objects in (None, 0, 1.5, "many"):
        line = T.savings(rule("DEEP_ARCHIVE:30"), {"standard_gb": 1.0, "objects": objects})
        assert line.endswith("Moving costs $0.05 per 1,000 objects, once.")


def test_savings_words_per_class():
    smart = T.savings(rule("INTELLIGENT_TIERING:0"), {"standard_gb": 100.0})
    assert "Intelligent-Tiering at once" in smart and "if nothing is read for 90 days" in smart
    assert "Overview ceiling $1.90/month" in smart
    cold = T.savings(rule("logs=GLACIER:90"), None)
    assert cold.startswith("logs/ to Glacier Flexible after 90 days. Saves $0.01940")
    assert "unknown until the Overview has storage numbers" in cold and "Folder size unknown" in cold


# ------------------------------------------------------------ catches

@pytest.mark.parametrize("spec,end,billed", [("STANDARD_IA:30", 50, "removed 20 days"),
                                             ("GLACIER_IR:30", 100, "removed 70 days"),
                                             ("GLACIER:30", 100, "removed 70 days"),
                                             ("DEEP_ARCHIVE:30", 200, "removed 170 days")])
def test_catches_minimum_billed_days(spec, end, billed):
    lines = T.catches(spec, end)
    assert any(billed in line and "S3 bills" in line for line in lines)
    assert not any("S3 bills" in line for line in T.catches(spec, 1000))


def test_catches_between_steps_and_reading():
    lines = T.catches("GLACIER_IR:30+DEEP_ARCHIVE:60", 1000)
    assert any("moved on 30 days after reaching Glacier Instant" in line for line in lines)
    assert "Glacier Instant: reading costs $0.03 per GB." in lines
    assert any(line.startswith("Deep Archive: objects must be restored") for line in lines)
    assert not any("Intelligent-Tiering adds" in line for line in lines)
    smart = T.catches("INTELLIGENT_TIERING:0", 30, old_version_days=1)
    assert any("Intelligent-Tiering adds $0.0025" in line for line in smart)
    assert not any("S3 bills" in line or "still bills" in line for line in smart)     # no minimum days


def test_catches_old_versions_and_lock():
    lines = T.catches("GLACIER:30", 1000, old_version_days=30)
    assert any("kept 30 days; S3 still bills it for 90 days in Glacier Flexible" in line for line in lines)
    assert not any("still bills" in line for line in T.catches("GLACIER:30", 1000, old_version_days=90))
    assert any("Object lock keeps each version 60 days" in line
               for line in T.catches("GLACIER:30", 1000, old_version_days=30, lock_days=60))
    assert not any("Object lock" in line for line in T.catches("GLACIER:30", 1000, old_version_days=30, lock_days=10))


def _req(folders, moves, retention=365):
    return BucketRequest("sales", "reports", "dev", "internal", retention, REGION, folders=folders, transitions=moves)


@pytest.mark.parametrize("folders", [("raw:365", "raw/2026:100"), ("raw/2026:100", "raw:365"),
                                     ("raw:100", "raw/2026:365")])
def test_catches_use_the_earliest_expiry_over_a_folder(folders):
    lines = storage_notes(_req(folders, ("raw/2026=GLACIER_IR:30",)), Settings())
    # Expire 70 days after the move, then kept 7 days as old versions (versioning is always on): 77 in all.
    assert any("In raw/2026/, objects are removed 77 days after reaching Glacier Instant (they expire after 70 days"
               in line for line in lines)


def test_catches_for_the_whole_bucket_use_its_retention_and_say_each_line_once():
    lines = storage_notes(_req(("raw:40",), ("GLACIER_IR:30", )), Settings())
    assert not any("In this bucket" in line for line in lines)    # bucket keeps 365 days
    # raw/ expires 10 days after the whole bucket's move.
    assert any(line.startswith("In raw/, objects are removed 17 days") for line in lines)
    lines = storage_notes(_req((), ("logs=GLACIER_IR:30", "raw=GLACIER_IR:40"), 100), Settings())
    assert len(lines) == len(set(lines)) and sum("reading costs" in line for line in lines) == 1


# ------------------------------------------------------------ archive tiers

def _tiering(aws, moves, *args, configs=(), **kw):
    read_tiering(aws, configs, tags=tags_with(moves))
    aws.stub().add_response("list_bucket_intelligent_tiering_configurations",
                            {"IsTruncated": False, "IntelligentTieringConfigurationList": list(configs)}, owner(BASE))
    return TI.plan_tiering(aws, ACCOUNT, S, BUCKET, *args, **kw)


@pytest.mark.parametrize("moves", [None, "GLACIER_IR:90", "STANDARD_IA:30+GLACIER:120", "logs=INTELLIGENT_TIERING:0"])
def test_archive_tiers_warn_when_nothing_reaches_intelligent_tiering(aws, moves):
    plan = _tiering(aws, moves, "on", "raw")
    assert any("put nothing in Intelligent-Tiering" in n and "Storage card" in n for n in plan.notes), plan.notes
    assert plan.calls        # still planned: objects may be uploaded as INTELLIGENT_TIERING


@pytest.mark.parametrize("moves,folder", [("INTELLIGENT_TIERING:0", ""), ("INTELLIGENT_TIERING:0", "raw"),
                                          ("raw=INTELLIGENT_TIERING:0", "raw/2026"),
                                          ("raw/2026=INTELLIGENT_TIERING:0", ""),
                                          ("STANDARD_IA:30+INTELLIGENT_TIERING:60", "")])
def test_archive_tiers_quiet_when_moves_reach_intelligent_tiering(aws, moves, folder):
    plan = _tiering(aws, moves, "on", folder)
    assert not any("put nothing" in n or "never archived" in n for n in plan.notes)


def test_archive_tiers_warn_when_moves_leave_intelligent_tiering_first(aws):
    plan = _tiering(aws, "INTELLIGENT_TIERING:0+GLACIER:60", "on")
    assert any("out of Intelligent-Tiering to Glacier Flexible after 60 days, before any is 90 days unread" in n
               for n in plan.notes)
    plan = _tiering(aws, "INTELLIGENT_TIERING:0+GLACIER:400", "on")
    assert not any("never archived" in n for n in plan.notes)
    plan = _tiering(aws, "INTELLIGENT_TIERING:0+GLACIER:200", "on", deep_days=365)
    assert any("before any is 365 days unread" in n for n in plan.notes)


def test_archive_tiers_on_a_bucket_whose_recipe_tags_are_gone(aws):
    bare = {"TagSet": [{"Key": "ManagedBy", "Value": S.managed_by}]}
    read_tiering(aws, tags=bare)
    aws.stub().add_response("list_bucket_intelligent_tiering_configurations",
                            {"IsTruncated": False, "IntelligentTieringConfigurationList": []}, owner(BASE))
    plan = TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "on")
    assert plan.calls and not any("put nothing" in n for n in plan.notes)


def test_archive_tiers_off_has_no_moves_notes(aws):
    plan = _tiering(aws, None, "off")
    assert plan.calls == () and not any("Intelligent-Tiering (Storage" in n for n in plan.notes)


@pytest.mark.parametrize("change", [{"Status": "Disabled"}, {"Tierings": [{"Days": 120, "AccessTier": "ARCHIVE_ACCESS"}]},
                                    {"Filter": {"Prefix": "other/"}}, {"Filter": {"Tag": {"Key": "a", "Value": "b"}}},
                                    {"Tierings": []}])
def test_the_tools_config_changed_by_hand_is_put_back(aws, change):
    mine = {"Id": TI.TIERING_ID, "Status": "Enabled", "Tierings": [{"Days": 90, "AccessTier": "ARCHIVE_ACCESS"},
                                                                     {"Days": 180, "AccessTier": "DEEP_ARCHIVE_ACCESS"}]}
    read_tiering(aws, [{**mine, **change}])
    plan = TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "on")
    assert [c.operation for c in plan.calls] == ["PutBucketIntelligentTieringConfiguration"]
    read_tiering(aws, [mine])
    assert TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "on").calls == ()


def test_tier_order_and_filter_spelling_do_not_matter(aws):
    same = {"Id": TI.TIERING_ID, "Status": "Enabled", "Filter": {"Prefix": ""},
            "Tierings": [{"Days": 180, "AccessTier": "DEEP_ARCHIVE_ACCESS"}, {"Days": 90, "AccessTier": "ARCHIVE_ACCESS"}]}
    read_tiering(aws, [same])
    assert TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "on").calls == ()


def test_overlap_rules(aws):
    raw = {"Id": TI.tiering_id("raw/"), "Status": "Enabled", "Filter": {"Prefix": "raw/"},
           "Tierings": [{"Days": 90, "AccessTier": "ARCHIVE_ACCESS"}]}
    for folder in ("", "raw/2026"):
        read_tiering(aws, [raw])
        with pytest.raises(PlanRefused, match="overlaps the archive tiers already set for raw/"):
            TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "on", folder)
    read_tiering(aws, [raw])
    assert TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "on", "raw2").calls     # a sibling folder is not under raw/
    read_tiering(aws, [raw])
    assert TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "off").calls == ()      # off: nothing to turn off there
    tagged = {"Id": "by-tag", "Status": "Enabled", "Filter": {"Tag": {"Key": "k", "Value": "v"}},
              "Tierings": [{"Days": 100, "AccessTier": "ARCHIVE_ACCESS"}]}
    read_tiering(aws, [tagged])
    plan = TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "on", "logs")
    assert any("made by hand (by-tag)" in n for n in plan.notes)


def test_folder_off_deletes_its_own_id(aws):
    raw = {"Id": TI.tiering_id("raw/"), "Status": "Enabled", "Filter": {"Prefix": "raw/"}, "Tierings": []}
    read_tiering(aws, [raw])
    plan = TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "off", "raw/")
    assert [(c.operation, c.parameters["Id"]) for c in plan.calls] == [
        ("DeleteBucketIntelligentTieringConfiguration", TI.tiering_id("raw/"))]
    assert "Stop archiving folder raw/" in repr(plan.calls[0])


@pytest.mark.parametrize("archive,deep,tiers", [(None, None, [(90, "ARCHIVE_ACCESS"), (180, "DEEP_ARCHIVE_ACCESS")]),
                                                (90, None, [(90, "ARCHIVE_ACCESS")]),
                                                (730, None, [(730, "ARCHIVE_ACCESS")]),
                                                (None, 180, [(180, "DEEP_ARCHIVE_ACCESS")]),
                                                (None, 730, [(730, "DEEP_ARCHIVE_ACCESS")]),
                                                (179, 180, [(179, "ARCHIVE_ACCESS"), (180, "DEEP_ARCHIVE_ACCESS")])])
def test_days_taken(aws, archive, deep, tiers):
    read_tiering(aws)
    plan = TI.plan_tiering(aws, ACCOUNT, S, BUCKET, "on", archive_days=archive, deep_days=deep)
    config = plan.calls[0].parameters["IntelligentTieringConfiguration"]
    assert [(t["Days"], t["AccessTier"]) for t in config["Tierings"]] == tiers
    assert plan.request["archive_days"] == (tiers[0][0] if tiers[0][1] == "ARCHIVE_ACCESS" else None)
    assert needs_name(plan)


@pytest.mark.parametrize("archive,deep", [(0, None), (None, 0), (-1, None), (90.0, None), ("90", None),
                                          (None, 731), (400, 300), (False, 200)])
def test_days_refused_before_aws(archive, deep):
    with pytest.raises(PlanRefused):
        TI.plan_tiering(None, ACCOUNT, S, BUCKET, "on", archive_days=archive, deep_days=deep)


def test_settings_defaults_used_when_no_days_given(aws):
    s = from_dict({"access_log_buckets": {REGION: LOG}, "tiering_archive_days": 120, "tiering_deep_days": 400})
    read_tiering(aws)
    config = TI.plan_tiering(aws, ACCOUNT, s, BUCKET, "on").calls[0].parameters["IntelligentTieringConfiguration"]
    assert config["Tierings"] == [{"Days": 120, "AccessTier": "ARCHIVE_ACCESS"}, {"Days": 400, "AccessTier": "DEEP_ARCHIVE_ACCESS"}]


def test_configs_read_over_pages(aws):
    stub = aws.stub()
    stub.add_response("list_bucket_intelligent_tiering_configurations",
                      {"IsTruncated": True, "NextContinuationToken": "t1",
                       "IntelligentTieringConfigurationList": [{**HAND_TIERING, "Id": "zz"}]}, owner(BASE))
    stub.add_response("list_bucket_intelligent_tiering_configurations",
                      {"IsTruncated": False, "IntelligentTieringConfigurationList": [HAND_TIERING]},
                      {**owner(BASE), "ContinuationToken": "t1"})
    assert [c["Id"] for c in TI.tiering_configs(aws.s3(REGION), BUCKET, ACCOUNT)] == ["by-hand", "zz"]
    stub.add_response("list_bucket_inventory_configurations",
                      {"IsTruncated": True, "InventoryConfigurationList": [{**MINE_INV, "Id": "b"}]}, owner(BASE))   # no token
    with pytest.raises(PlanRefused, match="only part of the Inventory settings"):
        TI.inventory_configs(aws.s3(REGION), BUCKET, ACCOUNT)
    stub.assert_no_pending_responses()


def test_describe_tiering_words():
    paused_tag = {"Id": "x", "Status": "Disabled", "Filter": {"And": {"Prefix": "a/", "Tags": []}}, "Tierings": []}
    assert TI.describe_tiering([paused_tag]) == "no archive tier (folder a/) (paused) (not made by this tool)"
    both = {"Id": TI.tiering_id("raw/"), "Status": "Enabled", "Filter": {"Prefix": "raw/"},
            "Tierings": [{"Days": 90, "AccessTier": "ARCHIVE_ACCESS"}, {"Days": 200, "AccessTier": "DEEP_ARCHIVE_ACCESS"}]}
    assert TI.describe_tiering([both, paused_tag]) == (
        "on: archive after 90 days, deep archive after 200 days (folder raw/); "
        "no archive tier (folder a/) (paused) (not made by this tool)")
    assert TI.tiering_summary(None) is None and TI.tiering_summary({}) is None


def test_tiering_ids_are_stable_and_short():
    assert TI.tiering_id("") == TI.TIERING_ID
    assert TI.tiering_id("raw/") == TI.tiering_id("raw/") != TI.tiering_id("raw2/")
    assert all(len(TI.tiering_id(f"{'a' * 200}{i}/")) <= 64 for i in range(3))


# ------------------------------------------------------------ inventory

MINE_INV = {"Id": TI.INVENTORY_ID, "IsEnabled": True, "IncludedObjectVersions": "Current",
            "Schedule": {"Frequency": "Weekly"}, "OptionalFields": list(TI.INVENTORY_FIELDS),
            "Destination": {"S3BucketDestination": {"AccountId": ACCOUNT, "Bucket": f"arn:aws:s3:::{LOG}", "Format": "CSV",
                                                    "Prefix": "inventory", "Encryption": {"SSES3": {}}}}}


@pytest.mark.parametrize("overview,words", [
    (None, "the object count is not known yet"), ({}, "the object count is not known yet"),
    ({"objects": None}, "the object count is not known yet"),
    ({"objects": 0}, "Cost: nothing a month for 0 objects"),
    ({"objects": 1000}, "Cost: less than a cent a month for 1,000 objects"),
    ({"objects": 4_000_000}, "Cost: about $0.04 a month for 4,000,000 objects"),
    ({"objects": 2_000_000_000}, "Cost: about $21.75 a month for 2,000,000,000 objects"),
])
def test_inventory_cost_estimate(aws, overview, words):
    read_inventory(aws)
    plan = TI.plan_inventory(aws, ACCOUNT, S, BUCKET, "weekly", overview=overview)
    assert any(words in n for n in plan.notes), plan.notes
    assert not any("$0.00 a month" in n for n in plan.notes)


def test_inventory_daily_cost_is_30_runs(aws):
    read_inventory(aws)
    plan = TI.plan_inventory(aws, ACCOUNT, S, BUCKET, "daily", overview={"objects": 10_000_000})
    assert any("about $0.75 a month" in n for n in plan.notes)


@pytest.mark.parametrize("change", [
    {"IsEnabled": False}, {"IncludedObjectVersions": "All"}, {"Schedule": {"Frequency": "Daily"}},
    {"OptionalFields": ["Size"]}, {"Filter": {"Prefix": "raw/"}},
    {"Destination": {"S3BucketDestination": {**MINE_INV["Destination"]["S3BucketDestination"], "Format": "Parquet"}}},
    {"Destination": {"S3BucketDestination": {**MINE_INV["Destination"]["S3BucketDestination"], "Prefix": "x"}}},
    {"Destination": {"S3BucketDestination": {**MINE_INV["Destination"]["S3BucketDestination"],
                                             "Bucket": "arn:aws:s3:::elsewhere"}}},
    {"Destination": {"S3BucketDestination": {**MINE_INV["Destination"]["S3BucketDestination"],
                                             "Encryption": {"SSEKMS": {"KeyId": "k"}}}}},
    {"Destination": {"S3BucketDestination": {k: v for k, v in MINE_INV["Destination"]["S3BucketDestination"].items()
                                             if k != "Encryption"}}},
])
def test_inventory_changed_by_hand_is_put_back(aws, change):
    read_inventory(aws, [{**MINE_INV, **change}])
    plan = TI.plan_inventory(aws, ACCOUNT, S, BUCKET, "weekly")
    assert [c.operation for c in plan.calls] == ["PutBucketInventoryConfiguration"]
    read_inventory(aws, [MINE_INV])
    assert TI.plan_inventory(aws, ACCOUNT, S, BUCKET, "weekly").calls == ()


def test_inventory_read_back_catches_a_report_without_encryption(aws):
    read_inventory(aws)
    plan = TI.plan_inventory(aws, ACCOUNT, S, BUCKET, "weekly")
    aws.stub().add_response("get_bucket_location", {}, owner(BASE))
    read_inventory(aws, located=False)
    stub_calls(aws.stub(), plan)
    plain = {k: v for k, v in MINE_INV["Destination"]["S3BucketDestination"].items() if k != "Encryption"}
    aws.stub().add_response("list_bucket_inventory_configurations",
                            {"IsTruncated": False, "InventoryConfigurationList": [
                                {**MINE_INV, "Destination": {"S3BucketDestination": plain}}]}, owner(BASE))
    result = apply_plan(plan, aws.s3(REGION), ACCOUNT, settings=S)
    assert result.status == "differs"


def test_the_log_bucket_does_not_report_on_itself(aws):
    s = from_dict({"access_log_buckets": {REGION: BUCKET}})
    read_inventory(aws, policy=None)
    with pytest.raises(PlanRefused, match="does not report on itself"):
        TI.plan_inventory(aws, ACCOUNT, s, BUCKET, "daily")


def test_unreadable_log_bucket_policy_refused(aws):
    read_inventory(aws, policy=None)
    aws.stub().add_client_error("get_bucket_policy", service_error_code="AccessDenied", http_status_code=403,
                                expected_params={"Bucket": LOG, "ExpectedBucketOwner": ACCOUNT})
    with pytest.raises(PlanRefused, match=r"cannot read the access-log bucket .*missing a permission"):
        TI.plan_inventory(aws, ACCOUNT, S, BUCKET, "daily")


def _st(**kw):
    return {"Effect": "Allow", "Principal": {"Service": "s3.amazonaws.com"}, "Action": "s3:PutObject",
            "Resource": f"arn:aws:s3:::{LOG}/inventory/*", **kw}


@pytest.mark.parametrize("statement,ok", [
    (_st(), True), (_st(Action=["s3:GetObject", "s3:PutObject"]), True), (_st(Action="s3:*"), True),
    (_st(Resource=f"arn:aws:s3:::{LOG}/*"), True), (_st(Principal={"Service": ["logging.s3.amazonaws.com",
                                                                               "s3.amazonaws.com"]}), True),
    (_st(Effect="Deny"), False), (_st(Principal="*"), False), (_st(Principal={"AWS": "x"}), False),
    (_st(Action="s3:GetObject"), False), (_st(Resource=f"arn:aws:s3:::{LOG}/other/*"), False),
    (_st(Resource="arn:aws:s3:::someone-else/*"), False), ({}, False),
])
def test_inventory_allowed(statement, ok):
    assert TI.inventory_allowed({"Statement": [statement]}, LOG, "inventory") is ok
    assert TI.inventory_allowed({}, LOG, "inventory") is False


def test_inventory_summary_and_words():
    assert TI.inventory_summary(None) is None
    s = TI.inventory_summary(MINE_INV)
    assert s["bucket"] == LOG and s["encryption"] == ["SSES3"] and s["fields"] == sorted(TI.INVENTORY_FIELDS)
    paused = {**MINE_INV, "Id": "x", "IsEnabled": False}
    assert TI.describe_inventory([paused]) == f"weekly to {LOG}/inventory, CSV, current versions (paused) (x, not made by this tool)"
    assert TI.describe_inventory([{"Id": "y"}]) == "schedule missing to destination missing, format missing, versions unknown (status unknown) (y, not made by this tool)"
    assert TI.describe_inventory([]) == "off"


# ------------------------------------------------------------ console form and storage card helpers

def test_tiering_form_with_both_days_empty_is_refused(aws, tmp_path):
    tool = BucketsTool(S, aws, State(tmp_path / "state"))
    with pytest.raises(PlanRefused, match="choose off"):
        tool.plan({"type": "s3_bucket", "action": "tiering", "bucket": BUCKET,
                   "fields": {"choice": "on", "folder": "", "archive_days": "", "deep_days": ""}}, Person("pat"))
    read_tiering(aws)       # left out (an API caller): the settings' days
    doc = tool.plan({"type": "s3_bucket", "action": "tiering", "bucket": BUCKET, "fields": {"choice": "on"}},
                    Person("pat"))
    assert '"Days": 90' in json.dumps(doc) and '"Days": 180' in json.dumps(doc)
    read_tiering(aws)       # off with both empty is fine
    tool.plan({"type": "s3_bucket", "action": "tiering", "bucket": BUCKET,
               "fields": {"choice": "off", "archive_days": "", "deep_days": ""}}, Person("pat"))
    with pytest.raises(PlanRefused, match="whole days"):
        tool.plan({"type": "s3_bucket", "action": "tiering", "bucket": BUCKET,
                   "fields": {"choice": "on", "archive_days": "ninety"}}, Person("pat"))


def test_storage_choices_and_labels():
    s = from_dict({"transition_presets": {"cold": "STANDARD_IA:30+GLACIER:90", "ia": "STANDARD_IA:30",
                                          "ia2": "STANDARD_IA:30", "smart": "GLACIER:90"}})
    values = [(c["value"], c["label"]) for c in SC.choices(s, keep=True)]
    assert values[0] == ("keep", "Leave as it is") and values[1] == ("smart", "Intelligent-Tiering")
    assert ("cold", "Standard-IA at 30, then Glacier Flexible at 90 days") in values
    assert ("ia", "Standard-IA after 30 days") in values and ("ia2", "Standard-IA after 30 days (ia2)") in values
    assert values[-2:] == [("standard", "Standard only (no moves)"), ("custom", "Custom steps")]
    assert SC.choices(s, keep=False)[0]["value"] == "smart"
    assert SC.short_label([("INTELLIGENT_TIERING", 0)]) == "Intelligent-Tiering"


def test_scope_value_and_new_bucket_moves():
    assert SC.scope_value("", "") is None and SC.scope_value("keep", "x") is None
    assert SC.scope_value("custom", "STANDARD_IA:30 + GLACIER:90") == "STANDARD_IA:30+GLACIER:90"
    with pytest.raises(PlanRefused, match="type the steps"):
        SC.scope_value("custom", "")
    s = Settings()
    assert SC.new_bucket_moves(None, "", s) == ("smart",)
    assert SC.new_bucket_moves("keep", "", s) == ("smart",)
    for none in ("standard", "off", "none"):
        assert SC.new_bucket_moves(none, "", s) == ()
    assert SC.new_bucket_moves("custom", "GLACIER:90", s) == ("GLACIER:90",)
    assert SC.new_bucket_moves(None, "", from_dict({"default_storage": "standard"})) == ()
