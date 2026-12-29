"""Websites through CloudFront (plan G6) were taken out, as opening a bucket to the web is too risky. Nothing of them is left to
reach: no command, no plan action, no allowed AWS call, no role permission, no setting.
And no file mentions them any more: this file is
the one place that names them. "Website" alone is fine: CORS rules name the websites that may read a bucket."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from tidewater_s3 import goback
from tidewater_s3.aws import ALLOWED
from tidewater_s3.plan import ACTIONS, Plan, PlanError
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.settings import Settings, load_settings
from tidewater_s3.setup import role_policy
from tidewater_toolkit import plan as kit

from make_old_state import load

RETIRED = ["website_sensitivities", "website_price_class", "website_cents_per_hundred_gb",
           "website_cents_per_million_requests", "website_wait_minutes"]

ROOT = Path(__file__).resolve().parents[1]
# Dated records of what was done, kept as they were written.
RECORDS = ("docs/handoff/", "docs/live/", "docs/decisions.md", "docs/status.md", "tests/test_website_removed.py")
# The old settings' names, only where an older settings file is made to load without them.
OLD_NAMES = {"src/tidewater_s3/settings.py", "tests/fixtures/upgrade/settings-unreleased.toml",
             "tests/test_settings_migration.py", "tests/test_settings_file_fuzz.py"}
LEFTOVER = re.compile("|".join((
    r"cloud[ _-]?front", r"origin access (control|identity)", r"\bacm\b", r"\bcertificate_problem\b",
    r"\w*bucket_?website", r"tw_?website", r"\bwebsite_\w+", r"tw-s3 website", r"tw-s3-site", r"-website\.toml",
    r"static (web ?)?sites?\b", r"websites? (hosting|through|feature|form|fact|plan|action|permission|statement|part|logs?)\b",
    r"""["']website["']""", r"\bwebsite (NAME|on|off)\b", r"websites? (\(G6\) )?(was|were) (taken out|removed|dropped)",
)), re.IGNORECASE)


def leftovers(name: str, text: str) -> list[str]:
    """Each place in one file that still speaks of the feature, as file:line: words."""
    if name.startswith(RECORDS):
        return []
    found = [f"{name}: {m[0]} (in the file's name)" for m in LEFTOVER.finditer(name)]
    for number, line in enumerate(text.splitlines(), 1):
        found += [f"{name}:{number}: {m[0]}" for m in LEFTOVER.finditer(line)
                  if not (name in OLD_NAMES and m[0] in RETIRED)]
    return found


def test_no_file_mentions_the_feature():
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                            capture_output=True, check=True).stdout.decode().split("\0")
    files = [n for n in listed if n and (ROOT / n).is_file()]
    assert {"README.md", "src/tidewater_s3/setup.py", "docs/settings.md", "tests/test_b4.py"} <= set(files)
    found = []
    for name in files:
        raw = (ROOT / name).read_bytes()
        found += leftovers(name, "" if b"\0" in raw else raw.decode("utf-8", "replace"))
    assert not found, "the removed website feature is still mentioned:\n" + "\n".join(found)


@pytest.mark.parametrize("name, line", [
    ("src/tidewater_s3/setup.py", '"Action": ["cloudfront:CreateDistribution"]'),
    ("src/tidewater_s3/setup.py", '"Action": "acm:DescribeCertificate"'),
    ("src/tidewater_s3/undo.py", 'off = {"website": "scan"}'),
    ("src/tidewater_s3/web.py", 'form("s3_bucket_website")'),
    ("src/tidewater_s3/web.py", "website_price_class = 1"),
    ("src/tidewater_s3/grants.py", 'TAG = "TwWebsite"'),
    ("README.md", "Run tw-s3 website shop on."),
    ("docs/user-gaps.md", "Static website, bucket kept private"),
    ("tests/test_new.py", "client.get_bucket_website(Bucket=b)"),
    ("tests/fixtures/upgrade/settings-website.toml", ""),
])
def test_a_mention_is_found(name, line):
    assert leftovers(name, line)


@pytest.mark.parametrize("name, line", [
    ("src/tidewater_s3/cors.py", "name at least one website, like https://app.example.com"),
    ("README.md", "`*` (any website) lets every website read the bucket"),
    ("src/tidewater_s3/sample.py", "old-website-backup-2019"),
    ("src/tidewater_s3/settings.py", '"website_wait_minutes"'),
    ("docs/decisions.md", "Drop the static website feature"),
])
def test_cors_websites_old_setting_names_and_records_are_fine(name, line):
    assert leftovers(name, line) == []


def test_no_website_action_or_call():
    assert "website" not in ACTIONS
    assert not {"cloudfront", "acm", "logs"} & set(ALLOWED)


def test_the_role_gets_no_website_permission():
    text = json.dumps(role_policy(Settings()))
    assert "cloudfront:" not in text and "acm:" not in text and "logs:" not in text and "Website" not in text


@pytest.mark.parametrize("key", RETIRED)
@pytest.mark.parametrize("group", ["", "[s3]\n"])
def test_an_old_website_setting_is_left_out(tmp_path, key, group):
    path = tmp_path / "s.toml"
    path.write_text(f"{group}{key} = 20\n")
    assert load_settings(path, environ={}) == Settings()


def test_an_old_website_plan_file_is_refused():
    doc = {"kind": "tidewater-buckets/plan", "version": 1, "bucket": "b", "region": "us-east-1",
           "account_id": "111122223333", "action": "website", "request": {}, "calls": [], "expected": {}, "notes": []}
    with pytest.raises(PlanError, match="does not make this kind of plan .website.: another version made the file"):
        Plan.from_dict(doc, check_sum=False)


def test_an_old_website_undo_file_is_refused_with_a_way_on(tmp_path):
    """Versions of 2026-12-18 wrote these."""
    old = load("2026-12-18")
    row = old["cases"]["cors-on"]
    plan = kit.seal({**{k: v for k, v in old["plans"][row["steps"][-1]].items() if k != "checksum"}, "action": "website"})
    (tmp_path / "undo").mkdir()
    (tmp_path / "undo" / row["note_name"]).write_text(json.dumps({**row["note"], "action": "website", "plan": plan}))
    with pytest.raises(PlanRefused) as e:
        goback.read_note(row["note_name"], str(tmp_path))
    words = str(e.value.problems["file"])
    assert "of a kind of apply (website) this version does not make" in words and "put them back in the AWS console" in words


def test_no_website_subcommand(capsys):
    from tidewater_s3.cli import main
    with pytest.raises(SystemExit) as e:
        main(["website", "b", "on"])
    assert e.value.code == 2
