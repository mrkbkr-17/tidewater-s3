"""The rename (0.5.0): tidewater_buckets is now tidewater_s3 and the command buckets is now tw-s3. The old command, import and
BUCKETS_ variables are gone; plan files made by 0.4 are still read."""

import json
import subprocess
import sys
from importlib.metadata import entry_points, version
from importlib.util import find_spec

from conftest import ACCOUNT
from tidewater_s3.plan import LEGACY_PLAN_KIND, PLAN_KIND, Plan
from tidewater_s3.recipe import BucketRequest, build_plan
from tidewater_s3.settings import Settings, load_settings

import tidewater_s3

REQ = BucketRequest("sales", "exports", "dev", "internal", 90)


def test_versions_agree():
    assert tidewater_s3.__version__ == version("tidewater-s3")


def test_only_the_new_names_are_installed():
    assert find_spec("tidewater_buckets") is None
    scripts = {e.name: e.value for e in entry_points(group="console_scripts") if e.value.startswith("tidewater_s3.")}
    assert scripts == {"tw-s3": "tidewater_s3.start:main", "tw-s3-image": "tidewater_s3.image:main"}


def test_version_names_the_new_command():
    result = subprocess.run([sys.executable, "-m", "tidewater_s3.cli", "--version"], capture_output=True, text=True)
    assert result.stdout.strip() == f"tw-s3 {tidewater_s3.__version__}"


def test_the_old_variables_are_not_read(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text('managed_by = "from-file"\n')
    old = {"BUCKETS_SETTINGS": str(f), "BUCKETS_MANAGED_BY": "old"}
    assert load_settings(environ=old).managed_by == Settings().managed_by
    assert load_settings(environ={**old, "TW_S3_MANAGED_BY": "new"}).managed_by == "new"


def test_new_plans_say_tidewater_s3():
    d = build_plan(REQ, Settings(), ACCOUNT).to_dict()
    assert (d["kind"], d["created_by"]) == (PLAN_KIND, "tidewater-s3") == ("tidewater-s3/plan", "tidewater-s3")


def test_a_plan_file_from_0_4_is_still_read_and_keeps_its_seal(tmp_path):
    new = build_plan(REQ, Settings(), ACCOUNT)
    old = Plan(**{**new.__dict__, "kind": LEGACY_PLAN_KIND, "created_by": "tidewater-buckets"})
    f = old.write(tmp_path / "old.json")
    back = Plan.read(f)
    assert back.kind == LEGACY_PLAN_KIND and back.to_dict() == json.loads(f.read_text())
    assert back.with_account(ACCOUNT).kind == LEGACY_PLAN_KIND
