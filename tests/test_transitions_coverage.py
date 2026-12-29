"""Storage class moves and their prices: steps and day counts, scopes,
refusals, the saving estimate (every class, region, sizes, move fees), the catches (S3's minimum days, old versions,
folders expiring sooner), the savings tip, the price table, which plans need the name typed back, the Storage card's
choices and the settings' presets. Pure functions on made-up readings; no AWS calls."""

from __future__ import annotations

import re

import pytest

from tidewater_s3 import prices as P
from tidewater_s3 import storage_card as SC
from tidewater_s3 import tips as TIPS
from tidewater_s3 import transitions as T
from tidewater_s3.apply import cold_moves, needs_name
from tidewater_s3.plan import Call, Plan
from tidewater_s3.recipe import BucketRequest, PlanRefused, storage_notes
from tidewater_s3.settings import FOLDER_SPEC_RE, SettingsError, from_dict

S = from_dict({})


def rule(spec):
    return next(T.rules([spec]))


def req(transitions, retention=365, folders=(), old=0, lock="", lock_days=0):
    return BucketRequest("ann", "", "dev", "internal", retention, "us-east-1", tuple(folders), tuple(transitions),
                         lock, lock_days, old_version_days=old)


# ------------------------------------------------------------ steps and day counts

@pytest.mark.parametrize("tier", list(T.TIERS))
def test_every_class_alone_at_its_first_allowed_day(tier):
    first = {"STANDARD_IA": 30, "INTELLIGENT_TIERING": 0}.get(tier, 1)
    assert T.parse_chain(f"{tier}:{first}") == ((tier, first),)
    if first:
        with pytest.raises(ValueError):
            T.parse_chain(f"{tier}:{first - 1}")


def test_the_whole_waterfall_in_one_chain():
    chain = "STANDARD_IA:30+INTELLIGENT_TIERING:60+GLACIER_IR:90+GLACIER:180+DEEP_ARCHIVE:365"
    assert [t for t, _ in T.parse_chain(chain)] == list(T.ORDER)
    assert T.chain_text(T.parse_chain(chain)) == chain


@pytest.mark.parametrize("value,words", [
    ("INTELLIGENT_TIERING:0+STANDARD_IA:30", "cannot follow"),        # S3 never moves back up
    ("GLACIER:90+GLACIER:180", "cannot follow"),                      # one step per class
    ("DEEP_ARCHIVE:180+GLACIER:365", "cannot follow"),
    ("GLACIER_IR:90+GLACIER:90", "more days"),                        # same day
    ("STANDARD_IA:30+INTELLIGENT_TIERING:59", "at least 30 days"),     # 30 days in IA before the next step
    ("standard_ia:30", "choose"),                                     # classes in capitals
    ("STANDARD_IA: 30", "choose"),
    ("STANDARD_IA :30", "choose"),
    ("STANDARD_IA", "choose"),
    ("STANDARD_IA:", "choose"),
    ("STANDARD_IA:-1", "choose"),
    ("STANDARD_IA:30.5", "choose"),
    ("STANDARD_IA:123456", "choose"),                                 # at most five digits
    ("STANDARD:30", "choose"),
    ("", "choose"),
    ("STANDARD_IA:30+", "choose"),
    ("GLACIER:0", "at least 1 day"),
    ("DEEP_ARCHIVE:0", "at least 1 day"),
])
def test_bad_steps_are_refused_in_plain_words(value, words):
    with pytest.raises(ValueError, match=words):
        T.parse_chain(value)


def test_spaces_around_the_plus_are_fine_and_ia_may_go_to_intelligent_tiering():
    assert T.parse_chain(" STANDARD_IA:30 + INTELLIGENT_TIERING:60 ") == (("STANDARD_IA", 30),
                                                                         ("INTELLIGENT_TIERING", 60))
    assert T.parse_chain("INTELLIGENT_TIERING:00000") == (("INTELLIGENT_TIERING", 0),)


def test_presets_settings_first_then_built_in_then_the_value():
    assert T.preset("smart", {}) == "INTELLIGENT_TIERING:0"
    assert T.preset("smart", {"smart": "STANDARD_IA:30"}) == "STANDARD_IA:30"
    assert T.preset("ia", S.transition_presets) == "STANDARD_IA:30"
    assert T.preset("GLACIER:90", {}) == "GLACIER:90"


# ------------------------------------------------------------ scopes

def resolve(specs, retention=365, expiries=(), presets=None):
    return T.resolve(specs, S.transition_presets if presets is None else presets, retention, list(expiries),
                     FOLDER_SPEC_RE)


def test_presets_are_resolved_sorted_and_folders_keep_their_name():
    assert resolve(["raw=archive", "logs=ia"]) == ("logs=STANDARD_IA:30", "raw=GLACIER:90")
    assert resolve(["smart"]) == ("INTELLIGENT_TIERING:0",)
    assert resolve([]) == ()


@pytest.mark.parametrize("specs", [
    ["STANDARD_IA:30", "logs=GLACIER:90"],             # whole bucket and a folder
    ["logs=GLACIER:90", "STANDARD_IA:30"],
    ["logs=GLACIER:90", "logs/app=STANDARD_IA:30"],    # folder inside a folder
    ["logs=GLACIER:90", "logs=STANDARD_IA:30"],        # the same folder twice
    ["STANDARD_IA:30", "GLACIER:90"],                  # the whole bucket twice
])
def test_overlapping_scopes_are_refused(specs):
    with pytest.raises(ValueError, match="cover the same files"):
        resolve(specs)


def test_sibling_folders_with_a_shared_start_do_not_overlap():
    assert resolve(["logs=GLACIER:90", "logs2=STANDARD_IA:30"]) == ("logs2=STANDARD_IA:30", "logs=GLACIER:90")


@pytest.mark.parametrize("spec", ["a:b=GLACIER:90", "x" * 61 + "=GLACIER:90", "Bad Folder=GLACIER:90",
                                  "=GLACIER:90"])
def test_bad_folder_names_are_refused(spec):
    with pytest.raises(ValueError, match="folder=CLASS:DAYS"):
        resolve([spec])


def test_the_last_step_must_come_before_the_bucket_or_folder_expiry():
    with pytest.raises(ValueError, match="before expiry"):
        resolve(["GLACIER:365"], retention=365)
    assert resolve(["GLACIER:364"], retention=365) == ("GLACIER:364",)
    with pytest.raises(ValueError, match="before expiry"):
        resolve(["logs=GLACIER:90"], expiries=[("logs", 90)])
    with pytest.raises(ValueError, match="before expiry"):
        resolve(["logs/app=GLACIER:90"], expiries=[("logs", 60)])      # inside an expiring folder
    assert resolve(["logs=GLACIER:90"], expiries=[("logs2", 30)]) == ("logs=GLACIER:90",)
    assert resolve(["logs=GLACIER:90"], expiries=[("logs", None)]) == ("logs=GLACIER:90",)


def test_the_tag_holds_256_characters_at_most():
    names = [f"f{i:02d}" + "x" * 20 for i in range(10)]
    specs = [f"{n}=GLACIER:90" for n in names]
    with pytest.raises(ValueError, match="256 character"):
        resolve(specs)
    fits = []
    for spec in specs:
        if len(" ".join([*fits, spec])) > 256:
            break
        fits.append(spec)
    assert len(" ".join(resolve(fits))) <= 256


def test_rules_ids_prefixes_and_only_smart():
    assert rule("GLACIER:90") == {"ID": "transition:/", "Status": "Enabled", "Filter": {"Prefix": ""},
                                  "Transitions": [{"StorageClass": "GLACIER", "Days": 90}]}
    assert rule("a/b=GLACIER:90")["ID"] == "transition:a/b" and rule("a/b=GLACIER:90")["Filter"]["Prefix"] == "a/b/"
    assert T.only_smart([rule("INTELLIGENT_TIERING:0")])
    assert not T.only_smart([rule("INTELLIGENT_TIERING:0"), rule("x=GLACIER:90")])
    assert not T.only_smart([rule("INTELLIGENT_TIERING:0+GLACIER_IR:90")])
    assert T.only_smart([{"ID": "expire-objects"}])


def test_described_in_plain_words():
    assert T.describe_spec("INTELLIGENT_TIERING:0") == "Whole bucket: Intelligent-Tiering from day 0"
    assert T.describe_spec("logs=STANDARD_IA:30+DEEP_ARCHIVE:180") == \
        "logs/: Standard-IA after 30 days, then Deep Archive after 180 days"


# ------------------------------------------------------------ the saving

PRICE = {"STANDARD_IA": 0.0125, "INTELLIGENT_TIERING": 0.004, "GLACIER_IR": 0.004, "GLACIER": 0.0036,
         "DEEP_ARCHIVE": 0.00099}
FIRST = {"STANDARD_IA": 30, "INTELLIGENT_TIERING": 0, "GLACIER_IR": 1, "GLACIER": 1, "DEEP_ARCHIVE": 1}


@pytest.mark.parametrize("tier", list(T.TIERS))
def test_ceiling_per_class_from_the_overviews_standard_gb(tier):
    r = rule(f"{tier}:{FIRST[tier]}")
    assert T.ceiling(r, {"standard_gb": 1000.0}) == pytest.approx(1000 * (0.023 - PRICE[tier]))
    assert T.ceiling(r, None) is None and T.ceiling(r, {}) is None
    assert T.ceiling(r, {"standard_gb": 0.0}) == 0.0


def test_a_chain_is_priced_at_its_last_class():
    assert T.ceiling(rule("STANDARD_IA:30+DEEP_ARCHIVE:180"), {"standard_gb": 100.0}) == \
        pytest.approx(100 * (0.023 - 0.00099))
    line = T.savings(rule("STANDARD_IA:30+DEEP_ARCHIVE:180"), {"standard_gb": 100.0, "objects": 1000})
    assert "Standard-IA after 30 days, then Deep Archive after 180 days" in line
    assert "$0.06 per 1,000 objects once (about $0.06 for 1,000 objects at most)" in line   # 0.01 + 0.05


@pytest.mark.parametrize("tier,fee", [("STANDARD_IA", "0.01"), ("INTELLIGENT_TIERING", "0.01"),
                                      ("GLACIER_IR", "0.02"), ("GLACIER", "0.03"), ("DEEP_ARCHIVE", "0.05")])
def test_move_fee_per_class(tier, fee):
    assert "Moving costs $" + fee + " per 1,000 objects, once." in T.savings(rule(f"{tier}:{FIRST[tier]}"), None)


def test_saving_sentence_rounds_and_says_less_than_a_cent():
    r = rule("GLACIER:90")
    assert T.saving_sentence(r, {"standard_gb": 1000.0}) == "Could save up to $19.40 a month."
    assert T.saving_sentence(r, {"standard_gb": 100_000.0}) == "Could save up to $1,940.00 a month."
    assert T.saving_sentence(r, {"standard_gb": 0.0}) == "Could save nothing yet: nothing is in Standard now."
    assert T.saving_sentence(rule("raw=GLACIER:90"), {"standard_gb": 0.2}) == "raw/ could save less than a cent a month."
    assert T.saving_sentence(rule("raw=GLACIER:90"), {"standard_gb": 0.3}) == "raw/ could save up to $0.01 a month."


@pytest.mark.parametrize("gb,shown", [(100.0, "100 GB"), (1_234_567.0, "1,234,567 GB"), (0.25, "0.25 GB"),
                                      (2.5e6, "2,500,000 GB"), (0.001, "0.001 GB"), (0.0, "0 GB"),
                                      (12.3456, "12.3456 GB")])
def test_sizes_read_as_numbers_never_in_exponent_form(gb, shown):
    line = T.savings(rule("GLACIER:90"), {"standard_gb": gb, "standard_day": "2026-12-16"})
    assert f"{shown} in Standard (2026-12-16)" in line
    assert not re.search(r"\de[+-]\d", line)


def test_saving_details_name_the_reading_folder_and_objects():
    reading = {"standard_gb": 100.0, "objects": 1_000_000}
    line = T.savings(rule("raw=STANDARD_IA:30"), reading)
    assert line.startswith("raw/ to Standard-IA after 30 days. Saves $0.01050 per eligible Standard GB a month.")
    assert "Overview ceiling $1.05/month if all of it qualifies: 100 GB in Standard (last reading)." in line
    assert "Folder size unknown: the ceiling is the bucket's." in line
    assert "(about $10.00 for 1,000,000 objects at most)." in line and "monitoring" not in line
    smart = T.savings(rule("INTELLIGENT_TIERING:0"), reading)
    assert smart.startswith("Whole bucket to Intelligent-Tiering at once. S3 moves each object by use: unread 30 "
                            "days costs $0.0125/GB-month, unread 90 days $0.004, read objects $0.023 (as Standard).")
    assert "; monitoring at most $2.50 a month." in smart
    for objects in (0, None, "many", 12.5):
        assert "per 1,000 objects, once." in T.savings(rule("GLACIER:90"), {"standard_gb": 1.0, "objects": objects})


def test_saving_uses_the_buckets_region_prices(monkeypatch):
    monkeypatch.setitem(P.PRICES, "ap-test-1", {**P.PRICES["us-east-1"], "StandardStorage": 0.025,
                                                "GlacierStorage": 0.005, "IntelligentTieringIAStorage": 0.0138,
                                                "IntelligentTieringAIAStorage": 0.005})
    here = {"standard_gb": 1000.0, "region": "ap-test-1"}
    assert T.ceiling(rule("GLACIER:90"), here) == pytest.approx(20.0)
    assert "Saves $0.02000 per eligible" in T.savings(rule("GLACIER:90"), here)
    smart = T.savings(rule("INTELLIGENT_TIERING:0"), here)
    assert "$0.0138/GB-month, unread 90 days $0.005, read objects $0.025" in smart
    # A region with no prices of its own is priced as us-east-1, as the Overview's cost estimate does.
    assert T.ceiling(rule("GLACIER:90"), {"standard_gb": 1000.0, "region": "xx-nowhere-9"}) == pytest.approx(19.4)


def test_a_region_where_the_class_costs_no_less_never_shows_a_negative_saving(monkeypatch):
    monkeypatch.setitem(P.PRICES, "ap-test-1", {**P.PRICES["us-east-1"], "GlacierStorage": 0.03})
    here = {"standard_gb": 1000.0, "region": "ap-test-1"}
    assert T.ceiling(rule("GLACIER:90"), here) == 0.0
    assert T.saving_sentence(rule("GLACIER:90"), here) == "Could save less than a cent a month."
    assert "ceiling $0.00/month" in T.savings(rule("GLACIER:90"), here)


# ------------------------------------------------------------ the catches

def catch_text(spec, retention=365, folder_expiry=None, old=None, lock=0):
    return " ".join(T.catches(spec, retention, folder_expiry, old, lock))


@pytest.mark.parametrize("tier,minimum", [(t, d) for t, d in T.MIN_DAYS.items() if d])
def test_minimum_days_before_expiry_counted_with_old_version_days(tier, minimum):
    start = FIRST[tier]
    retention = start + minimum - 10
    # Expired after minimum-10 days and kept 7 as an old version: still short of the minimum.
    words = catch_text(f"{tier}:{start}", retention, old=7)
    assert (f"objects are removed {minimum - 3} days after reaching {T.LABELS[tier]} (they expire after "
            f"{minimum - 10} days and are kept 7 more as earlier versions), but S3 bills {T.LABELS[tier]} for at least "
            f"{minimum} days.") in words
    # Kept 10 days as old versions: the minimum is reached before the old version goes, so no catch.
    assert "after reaching" not in catch_text(f"{tier}:{start}", retention, old=10)
    # Without old versions the expiry alone counts.
    assert f"removed {minimum - 10} days after reaching" in catch_text(f"{tier}:{start}", retention)


def test_middle_steps_count_to_the_next_step_only():
    words = catch_text("GLACIER_IR:60+GLACIER:100", 1000, old=365)
    assert "moved on 40 days after reaching Glacier Instant, but S3 bills Glacier Instant for at least 90 days" in words
    assert "after reaching Glacier Flexible" not in words


def test_a_folders_own_expiry_counts_not_the_buckets():
    words = catch_text("logs=GLACIER:30", 3650, folder_expiry=60, old=7)
    assert "In logs/, objects are removed 37 days after reaching Glacier Flexible" in words
    assert "after reaching" not in catch_text("logs=GLACIER:30", 3650, folder_expiry=200, old=7)


def test_intelligent_tiering_has_no_minimum_and_names_monitoring():
    words = catch_text("INTELLIGENT_TIERING:0", 1, old=0)
    assert "bills" not in words and "$0.0025 a month per 1,000 objects of 128 KB" in words


def test_old_versions_and_object_lock_lines():
    words = catch_text("STANDARD_IA:30", 365, old=7, lock=90)
    assert "kept 7 days; S3 still bills it for 30 days in Standard-IA" in words
    assert "Object lock keeps each version 90 days, so earlier versions stay that long, not 7." in words
    assert "Object lock" not in catch_text("STANDARD_IA:30", 365, old=90, lock=90)
    assert "kept 30 days" not in catch_text("STANDARD_IA:30", 365, old=30)


def test_storage_notes_catch_a_folder_that_expires_soon_after_the_whole_buckets_move():
    # The whole bucket moves to Glacier at 30 days; logs/ expires at 60: its objects sit 37 days in Glacier.
    notes = " ".join(storage_notes(req(["GLACIER:30"], folders=["logs=60", "raw"]), S))
    assert "In logs/, objects are removed 37 days after reaching Glacier Flexible" in notes
    assert "In this bucket" not in notes                           # the bucket's 365 days are long enough
    # A folder that expires before the move: its objects never move, so nothing to say.
    quiet = " ".join(storage_notes(req(["GLACIER:30"], folders=["logs=20"]), S))
    assert "logs/" not in quiet
    # Each line once, however many folders.
    lines = storage_notes(req(["GLACIER:30"], folders=["a=60", "b=60"]), S)
    assert len(lines) == len(set(lines))
    assert any(line.startswith("In a/") for line in lines) and any(line.startswith("In b/") for line in lines)


def test_storage_notes_use_the_buckets_own_old_version_days():
    assert "kept 3 days" in " ".join(storage_notes(req(["STANDARD_IA:30"], old=3), S))
    assert "kept 7 days" in " ".join(storage_notes(req(["STANDARD_IA:30"]), S))


# ------------------------------------------------------------ the savings tip

def entry(retention, old=None):
    return {"bucket": "b1", "region": "us-east-1", "retention_days": retention, "transitions": [],
            **({"old_version_days": old} if old else {})}


def tip(retention, old=None, settings=S):
    stats = {"per_bucket": {"b1": {"standard_gb": 1000.0, "region": "us-east-1"}}}
    return [t for t in TIPS.tips(stats, {"buckets": [entry(retention, old)]}, settings) if t["kind"] == "cold"]


def test_cold_tip_only_when_objects_stay_30_days_in_infrequent_access():
    # Moved at day 30, expired at 52 and kept 7 days as an old version: 29 days, under S3's 30 (costs more).
    assert tip(52) == []
    assert tip(53)[0]["saving"] == round(1000 * (0.023 - 0.0125), 2)
    # The bucket's own old-version days count.
    assert tip(40, old=20) and tip(40, old=19) == []
    assert tip(30, old=365) == []                                  # gone before it could move
    longer = from_dict({"transition_presets": {"ia60": "STANDARD_IA:60"}})
    assert tip(82, settings=longer) == []
    assert tip(83, settings=longer)[0]["how"].endswith("--transition ia60 --confirm b1")


# ------------------------------------------------------------ the price table

def test_price_table():
    assert P.price("us-east-1", "StandardStorage") == 0.023
    assert P.price("eu-west-1", "DeepArchiveStorage") == 0.00099
    assert P.price("xx-nowhere-9", "GlacierStorage") == 0.0036 and not P.known_region("xx-nowhere-9")
    assert P.known_region("us-east-1") and P.known_region("eu-west-1")
    assert P.price("us-east-1", "NoSuchStorage") == 0.0
    assert P.price("us-east-1", "GlacierS3ObjectOverhead") == 0.023        # billed at Standard's price
    assert P.price("us-east-1", "DeepArchiveObjectOverhead") == 0.00099
    assert P.price("us-east-1", "StandardStorage", {"StandardStorage": "0.03"}) == 0.03
    assert P.price("us-east-1", "GlacierS3ObjectOverhead", {"StandardStorage": 0.03}) == 0.03
    assert P.price("us-east-1", "GlacierStorage", {}) == 0.0036


@pytest.mark.parametrize("stype,price", [("StandardIAStorage", 0.0125), ("IntelligentTieringIAStorage", 0.0125),
                                         ("IntelligentTieringAIAStorage", 0.004), ("GlacierInstantRetrievalStorage", 0.004),
                                         ("GlacierStorage", 0.0036), ("DeepArchiveStorage", 0.00099)])
def test_every_class_is_cheaper_than_standard_in_every_listed_region(stype, price):
    for region in P.PRICES:
        assert P.price(region, stype) == price < P.price(region, "StandardStorage")


def test_minimum_days_and_fees_cover_every_class():
    assert set(T.MIN_DAYS) == set(T.MOVE_FEE) == set(T.READING) == set(T.LABELS) == set(T.TIERS)
    assert T.MIN_DAYS == {"STANDARD_IA": 30, "INTELLIGENT_TIERING": 0, "GLACIER_IR": 90, "GLACIER": 90,
                          "DEEP_ARCHIVE": 180}


# ------------------------------------------------------------ the name typed back

def lifecycle_plan(specs, before_specs=None):
    rules_ = [{"ID": "expire-objects", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": 365}},
              *T.rules(specs)]
    before = None
    if before_specs is not None:
        before = {"lifecycle": {"expire-objects": {"status": "Enabled", "prefix": "", "expire_days": 365},   # files go as before
                                **{r["ID"]: {"transitions": r["Transitions"], "prefix": r["Filter"]["Prefix"]}
                                   for r in T.rules(before_specs)}}}
    return Plan(bucket="b1", region="us-east-1", account_id="111122223333", request={}, expected={},
                calls=(Call("PutBucketLifecycleConfiguration",
                            {"Bucket": "b1", "LifecycleConfiguration": {"Rules": rules_}}, "lifecycle"),),
                action="change", before=before)


@pytest.mark.parametrize("specs,before,needs", [
    (["STANDARD_IA:30"], None, True),                     # a new cold move
    (["STANDARD_IA:30"], [], True),
    (["INTELLIGENT_TIERING:0"], [], False),               # Intelligent-Tiering only
    (["INTELLIGENT_TIERING:0+GLACIER_IR:90"], [], True),  # then on to Glacier
    (["STANDARD_IA:30"], ["STANDARD_IA:30"], False),      # already there
    (["STANDARD_IA:60"], ["STANDARD_IA:30"], True),       # other days
    (["logs=STANDARD_IA:30"], ["STANDARD_IA:30"], True),  # other scope
    ([], ["GLACIER:90"], False),                          # removing a move
    (["logs=GLACIER:90"], ["logs=GLACIER:90", "raw=GLACIER:90"], False),
])
def test_which_plans_need_the_name_typed_back(specs, before, needs):
    plan = lifecycle_plan(specs, before)
    assert bool(cold_moves(plan)) is needs and needs_name(plan) is needs


# ------------------------------------------------------------ the Storage card's choices

def test_choices_skip_broken_presets_and_name_twins():
    s = from_dict({})
    object.__setattr__(s, "transition_presets", {"ia": "STANDARD_IA:30", "ia2": "STANDARD_IA:30", "bad": "NOPE:1",
                                                 "smart": "GLACIER:90", "two": "STANDARD_IA:30+GLACIER:120"})
    got = [(c["value"], c["label"]) for c in SC.choices(s, keep=True)]
    assert got == [("keep", "Leave as it is"), ("smart", "Intelligent-Tiering"), ("ia", "Standard-IA after 30 days"),
                   ("ia2", "Standard-IA after 30 days (ia2)"),
                   ("two", "Standard-IA at 30, then Glacier Flexible at 120 days"),
                   ("standard", "Standard only (no moves)"), ("custom", "Custom steps")]
    assert SC.choices(s, keep=False)[0]["value"] == "smart"
    assert SC.short_label([("INTELLIGENT_TIERING", 0)]) == "Intelligent-Tiering"


def test_scope_values_and_new_bucket_defaults():
    assert SC.scope_value("", "") is None and SC.scope_value("keep", "") is None
    assert SC.scope_value("custom", "STANDARD_IA:30 + GLACIER:120") == "STANDARD_IA:30+GLACIER:120"
    with pytest.raises(PlanRefused):
        SC.scope_value("custom", "")
    assert SC.scope_value("archive", "") == "archive"
    assert SC.new_bucket_moves(None, "", S) == ("smart",)
    assert SC.new_bucket_moves("standard", "", S) == ()
    assert SC.new_bucket_moves("keep", "", S) == ("smart",)
    assert SC.new_bucket_moves("custom", "GLACIER:90", S) == ("GLACIER:90",)
    assert SC.new_bucket_moves(None, "", from_dict({"default_storage": "off"})) == ()


@pytest.mark.parametrize("value", ["STANDARD_IA:30", "STANDARD_IA:30+INTELLIGENT_TIERING:60+GLACIER_IR:90+GLACIER:180"
                                   "+DEEP_ARCHIVE:365", "INTELLIGENT_TIERING:0"])
def test_the_custom_box_pattern_takes_what_the_steps_take(value):
    assert re.fullmatch(SC.CUSTOM_RE.split("|", 1)[1], value)
    T.parse_chain(value)


# ------------------------------------------------------------ settings

@pytest.mark.parametrize("presets", [{"Bad": "GLACIER:90"}, {"off": "GLACIER:90"}, {"standard": "GLACIER:90"},
                                     {"custom": "GLACIER:90"}, {"x": "GLACIER:0"}, {"x": 90},
                                     {"x": "STANDARD_IA:30+GLACIER:40"}])
def test_bad_presets_are_refused_when_settings_load(presets):
    with pytest.raises(SettingsError):
        from_dict({"transition_presets": presets})


@pytest.mark.parametrize("value,ok", [("smart", True), ("standard", True), ("off", True), ("none", True),
                                      ("archive", True), ("GLACIER:90", True), ("nope", False),
                                      ("GLACIER:0", False), ("STANDARD_IA:10", False)])
def test_default_storage(value, ok):
    if ok:
        assert from_dict({"default_storage": value}).default_storage == value
    else:
        with pytest.raises(SettingsError, match="default_storage"):
            from_dict({"default_storage": value})
