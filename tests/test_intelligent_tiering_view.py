"""Intelligent-Tiering archive tiers as the bucket page and plans show them: per bucket, folder, start of a name and tag.

Runs on the made-up account of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1). Moto holds the bucket there;
it has no Intelligent-Tiering configurations, so those calls alone go to the sample (supplement_moto). Offline either way.
"""

import io
import json
from types import SimpleNamespace

import pytest
from botocore import xform_name
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import tiering as TI
from tidewater_s3.aws import AwsAccess
from tidewater_s3.cli import main
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.sample import SampleAws
from tidewater_s3.settings import Settings
from tidewater_s3.state import State
from tidewater_s3.web import BucketsTool

from test_s3_round_trip import backend, supplement_moto  # noqa: F401  (backend: Moto, or the sample with no network)

REGION = "us-east-1"
S = Settings(regions=(REGION,))
HAND = " (not made by this tool)"
TAG = {"Key": "keep", "Value": "no"}
NOTHING_MOVES = "put nothing in Intelligent-Tiering"


def config(ident="by-hand", archive=90, deep=None, status="Enabled", **flt):
    tiers = [{"Days": d, "AccessTier": t} for d, t in ((archive, TI.ARCHIVE), (deep, TI.DEEP)) if d]
    return {"Id": ident, "Status": status, "Tierings": tiers, **({"Filter": flt} if flt else {})}


def made(tmp_path, monkeypatch, backend, *moves):  # noqa: F811
    account = "123456789012" if backend is None else ACCOUNT      # Moto's own account
    plan = build_plan(BucketRequest("sales", "reports", "dev", "internal", 900, REGION, transitions=moves), S, account)
    name = plan.bucket
    aws = AwsAccess() if backend is None else SampleAws(backend)
    if backend is None:
        supplement_moto(monkeypatch, account, name)
    else:
        aws.sample = False
    client = aws.s3(REGION)
    for call in plan.calls:
        getattr(client, xform_name(call.operation))(**call.parameters)
    settings = tmp_path / "settings.toml"
    settings.write_text(f'regions = ["{REGION}"]\nstate_dir = "{tmp_path.as_posix()}/state"\n')
    monkeypatch.setenv("TW_S3_SETTINGS", str(settings))
    tool = BucketsTool(S, aws, State(tmp_path / "pages"))

    def put(*configs):
        for c in configs:
            client.put_bucket_intelligent_tiering_configuration(Bucket=name, Id=c["Id"], IntelligentTieringConfiguration=c)

    def run(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main([*argv, "--json"], aws=aws, out=out, err=err)
        return code, json.loads(out.getvalue() or "{}"), err.getvalue()

    def fact():
        [found] = [f for f in tool.page(f"buckets/{name}", {}, None)["facts"] if f["label"] == "Archive tiers"]
        return found

    return SimpleNamespace(name=name, put=put, run=run, fact=fact, tiering=lambda *a: run("tiering", name, *a),
                           configs=lambda: TI.tiering_configs(client, name, account), undo=tmp_path / "state" / "undo")


@pytest.fixture
def bucket(backend, tmp_path, monkeypatch):  # noqa: F811
    """A bucket whose storage moves put every file in Intelligent-Tiering."""
    return made(tmp_path, monkeypatch, backend, "INTELLIGENT_TIERING:0")


@pytest.fixture
def standard(backend, tmp_path, monkeypatch):  # noqa: F811
    """A bucket that keeps its files in Standard."""
    return made(tmp_path, monkeypatch, backend)


# ------------------------------------------------------------ the bucket page

def test_off(bucket):
    found = bucket.fact()
    assert found["value"] == "off" and "archives no Intelligent-Tiering files here" in found["details"]


def test_the_tools_own_tiers_are_explained(bucket):
    assert bucket.tiering("on", "--folder", "raw", "--apply", "--confirm", bucket.name)[0] == 0
    found = bucket.fact()
    assert found["value"] == "on: archive after 90 days, deep archive after 180 days (folder raw/)"
    assert "cannot be read until it is restored (archive 3 to 5 hours, deep archive up to 12 hours)" in found["details"]
    assert "128 KB or more in Intelligent-Tiering" in found["details"] and NOTHING_MOVES not in found["details"]


@pytest.mark.parametrize("flt, words", [
    ({}, "whole bucket"), ({"Prefix": "raw/"}, "folder raw/"), ({"Prefix": "raw"}, "names starting with raw"),
    ({"Tag": TAG}, "files tagged keep=no"), ({"Tag": {"Key": "old", "Value": ""}}, "files tagged old"),
    ({"And": {"Prefix": "raw/", "Tags": [TAG]}}, "folder raw/, files tagged keep=no"),
    ({"And": {"Tags": [TAG, {"Key": "team", "Value": "a"}]}}, "files tagged keep=no and team=a"),
])
def test_each_filter_in_words(bucket, flt, words):
    bucket.put(config(**flt))
    assert bucket.fact()["value"] == f"on: archive after 90 days ({words}){HAND}"


def test_only_the_tiers_in_use_are_explained(bucket):
    bucket.put(config(archive=None, deep=200))
    found = bucket.fact()
    assert found["value"] == f"on: deep archive after 200 days (whole bucket){HAND}"
    assert "(deep archive up to 12 hours)" in found["details"] and "3 to 5 hours" not in found["details"]


def test_paused(bucket):
    bucket.put(config(status="Disabled"))
    assert bucket.fact()["value"] == f"archive after 90 days (whole bucket) (paused){HAND}"
    assert bucket.fact()["details"].startswith("Paused: S3 archives no more files.")
    bucket.put(config("other", Prefix="raw/"))
    assert bucket.fact()["value"].startswith("on: ") and "A paused one archives nothing." in bucket.fact()["details"]


def test_the_tools_own_changed_by_hand_says_so(bucket):
    bucket.put(config(TI.TIERING_ID, Tag=TAG))
    assert bucket.fact()["value"] == "on: archive after 90 days (files tagged keep=no) (changed by hand)"


def test_tiers_that_have_nothing_to_archive_are_pointed_out(standard):
    standard.put(config(Prefix="raw/"), config("second", Prefix="raw/"))
    details = standard.fact()["details"]
    assert details.count(NOTHING_MOVES) == 1 and "folder raw/" in details


def test_many_are_shortened_those_turned_on_first(bucket):
    bucket.put(*(config(f"a{i:02}", status="Disabled", Prefix=f"a{i}/") for i in range(30)), config("z", Prefix="z/"))
    found = bucket.fact()
    assert found["value"].startswith("on: 31 configurations: archive after 90 days (folder z/)")
    assert found["value"].endswith(f"; and {31 - TI.SHOWN} more") and len(found["value"]) < 600


def test_many_warnings_are_shortened(standard):
    standard.put(*(config(f"a{i:02}", Prefix=f"a{i}/") for i in range(30)))
    details = standard.fact()["details"]
    assert details.count(NOTHING_MOVES) == TI.SHOWN - 2 and details.endswith("And 27 more like this.")


def test_storage_moves_that_cannot_be_read_do_not_hide_the_tiers():
    tags = {"ManagedBy": S.managed_by, "TwTransitions": "nonsense:::"}
    assert "until it is restored" in TI.tiering_details([config()], tags, REGION)


# ------------------------------------------------------------ plans

def notes(answer):
    code, doc, err = answer
    assert code == 0, (doc, err)
    return " ".join(doc["plan"]["notes"])


def test_a_plan_says_what_a_hand_made_one_covers(bucket):
    bucket.put(config(archive=None, deep=365, And={"Prefix": "raw/", "Tags": [TAG]}))
    text = notes(bucket.tiering("on", "--folder", "raw"))
    assert "made by hand (by-hand)" in text and "folder raw/, files tagged keep=no" in text and "earliest tier" in text
    assert "made by hand" not in notes(bucket.tiering("on", "--folder", "logs"))       # another folder: not its files


def test_a_plan_says_a_paused_one_does_nothing(bucket):
    bucket.put(config(status="Disabled"))
    text = notes(bucket.tiering("on"))
    assert "paused, so it archives nothing now" in text and "earliest tier" not in text


def test_off_says_what_goes_on_archiving(bucket):
    bucket.put(config(Tag=TAG), config(TI.tiering_id("raw/"), Prefix="raw/"), config("paused", status="Disabled"))
    text = notes(bucket.tiering("off"))
    assert "Nothing to do" in text and text.count("Still on afterwards") == 2
    assert "It is left as it is (by-hand)." in text and "Turn it off for its own folder." in text
    text = notes(bucket.tiering("off", "--folder", "raw"))
    assert "Set now: archive after 90 days (folder raw/). This plan removes it." in text
    assert text.count("Still on afterwards") == 1


def test_replacing_one_changed_by_hand_says_what_it_was(bucket):
    bucket.put(config(TI.TIERING_ID, archive=120, status="Disabled"))
    text = notes(bucket.tiering("on"))
    assert "Set now: archive after 120 days (whole bucket) (paused). This plan replaces it." in text


# ------------------------------------------------------------ undo never archives more than before

@pytest.mark.parametrize("before", [config(TI.TIERING_ID, status="Disabled"), config(TI.TIERING_ID, Tag=TAG),
                                    config(TI.TIERING_ID, archive=None)], ids=["paused", "by tag", "no tier"])
def test_undo_refuses_to_widen_tiers_changed_by_hand(bucket, before):
    bucket.put(before)
    assert bucket.tiering("off", "--apply")[0] == 0 and bucket.configs() == []
    [saved] = bucket.undo.glob("*.json")
    code, doc, err = bucket.run("undo", str(saved), "--apply", "--confirm", bucket.name)
    assert code != 0 and "changed by hand" in json.dumps(doc) + err
    assert bucket.configs() == []
