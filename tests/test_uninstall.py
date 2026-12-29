"""tw-s3 uninstall: a list of what setup and install made, and how to remove each. Never deletes, never reaches
AWS. Made-up names and a temporary home folder only."""

import io
import json
import re
from pathlib import Path

import pytest

from tidewater_s3 import setup as SETUP
from tidewater_s3 import uninstall as U
from tidewater_s3.cli import main
from tidewater_s3.image import RUNNER_POLICY
from tidewater_s3.malware import ROLE as SCAN_ROLE
from tidewater_s3.settings import Settings

ACCOUNT = "111122223333"


class NoAws:
    """Any use of AWS fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"uninstall reached AWS ({name})")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("TW_S3_SETTINGS", "TIDEWATER_CONSOLE_PLUGINS_DIR", "TIDEWATER_TAGS_FILE", "TIDEWATER_CONSOLE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name in [n for n in __import__("os").environ if n.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def run(argv, settings_text=None, home=None):
    if settings_text is not None:
        path = Path(home) / "s3.toml"
        path.write_text(settings_text, encoding="utf-8")
        argv = [*argv, "--settings", str(path)]
    out, err = io.StringIO(), io.StringIO()
    code = main(["uninstall", *argv], aws=NoAws(), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def make_installed(home: Path) -> list[Path]:
    """The files install and serve leave on a machine (made-up content)."""
    files = [home / ".config/systemd/user/buckets-serve.service", home / ".config/systemd/user/buckets-check.timer",
             home / ".config/tidewater-console/plugins.d/buckets.json",
             home / ".config/tidewater-console/plugins.d/tokens/buckets.token",
             home / ".config/tidewater-console/tokens/buckets.token",
             home / ".local/state/tidewater-buckets/console-settings.toml",
             home / ".local/state/tidewater-buckets/history.json",
             home / ".config/tidewater/tags/tags.toml"]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("# made-up-secret\n", encoding="utf-8")
    return files


def parts(doc):
    return {p["id"]: p for p in doc["parts"]}


# ------------------------------------------------------------ never deletes, never reaches AWS

def test_lists_and_removes_nothing(home):
    files = make_installed(home)
    before = snapshot(home)
    code, out, _ = run([], home=home)
    assert code == 0
    assert snapshot(home) == before and all(f.exists() for f in files)
    assert "This removes nothing" in out and "Nothing was read from AWS" in out


def test_json_says_it_removes_nothing(home):
    code, out, _ = run(["--json"], home=home)
    doc = json.loads(out)
    assert code == 0 and doc["kind"] == "tidewater-s3/uninstall" and doc["status"] == "listed"
    assert doc["removes_nothing"] is True


def test_has_no_apply():
    with pytest.raises(SystemExit) as e:
        main(["uninstall", "--apply"], aws=NoAws(), out=io.StringIO(), err=io.StringIO())
    assert e.value.code == 2


def test_module_has_no_way_to_delete_or_call_aws():
    source = Path(U.__file__).read_text(encoding="utf-8")
    for word in ("unlink(", "rmtree", "os.remove", "rmdir(", "boto3", "client(", "subprocess", ".write_text(",
                 "open("):
        assert word not in source, word


# ------------------------------------------------------------ everything setup and install make is listed

def test_every_part_in_the_safe_order(home):
    doc = json.loads(run(["--json"], home=home)[1])
    ids = [p["id"] for p in doc["parts"]]
    assert ids == ["service", "console", "storage-lens", "cost-tags", "public-access-block",
                   "replication-role", "backups", "runner-user", "role", "org-role", "kms-keys", "log-buckets",
                   "settings", "state", "tag-rules", "program"]
    # Stop the service before any role goes; roles that act on buckets before the tool's own role; data last.
    assert ids.index("service") < ids.index("role") and ids.index("program") == len(ids) - 1
    assert ids.index("role") < ids.index("kms-keys") < ids.index("log-buckets")


def test_names_match_what_setup_makes(home):
    p = parts(json.loads(run(["--json"], home=home)[1]))
    s = Settings()
    steps = lambda key: "\n".join(p[key]["steps"])
    assert f"--role-name {s.role_name} --policy-name {SETUP.POLICY_NAME}" in steps("role")
    assert f"--role-name {s.replication_role_name} --policy-name {SETUP.REPLICATION_POLICY_NAME}" in steps("replication-role")
    assert f"--role-name {s.org_role_name} --policy-name {SETUP.ORG_POLICY_NAME}" in steps("org-role")
    for arn in SETUP.BACKUP_POLICIES:
        assert f"--role-name {s.backup_role_name} --policy-arn {arn}" in steps("backups")
    assert f"--backup-vault-name {s.backup_vault} --region us-east-1" in steps("backups")
    assert f"--policy-name {RUNNER_POLICY}" in steps("runner-user")
    assert "--config-id tw-s3-free" in steps("storage-lens")
    assert "TagKey=Owner,Status=Inactive TagKey=Project,Status=Inactive" in steps("cost-tags")
    assert "delete-public-access-block" in steps("public-access-block")
    assert f"delete-alias --alias-name {s.kms_alias} --region us-east-1" in steps("kms-keys")
    assert "uv tool uninstall tidewater-s3" in steps("program")


def test_setup_and_uninstall_agree_on_names_from_an_offline_setup_plan(home):
    """Every role, vault, key alias and log bucket an offline setup with every option plans is in the list."""
    s = Settings(regions=("us-east-1", "eu-west-1"), scan_buckets=("made-up-uploads",))
    plan = SETUP.plan_setup(s, None, ACCOUNT, kms=True, log_buckets=True, block_public_access=True, backups=True,
                            cost_tags=True, replication=True)
    org = SETUP.plan_org_role(Settings(role_trusted=(f"arn:aws:iam::{ACCOUNT}:role/made-up",)), None, ACCOUNT)
    doc = U.plan_uninstall(s, ACCOUNT, environ={})
    listed = json.dumps(doc)
    for call in plan.calls + org.calls:
        params = call.parameters
        for key in ("RoleName", "BackupVaultName", "AliasName", "Bucket", "ConfigId"):
            if key in params:
                assert params[key] in listed, (call.operation, params[key])
        if "PolicyName" in params:
            assert f"--policy-name {params['PolicyName']}" in listed
        if call.operation == "AttachRolePolicy":
            assert params["PolicyArn"] in listed
    assert {c.operation for c in plan.calls} >= {"CreateRole", "CreateKey", "CreateBucket", "CreateBackupVault",
                                                 "PutPublicAccessBlock", "UpdateCostAllocationTagsStatus"}


def test_scan_role_only_when_scanning_is_set(home):
    assert "scan-role" not in parts(json.loads(run(["--json"], home=home)[1]))
    p = parts(json.loads(run(["--json"], 'scan_buckets = ["made-up-uploads"]\n', home)[1]))
    steps = "\n".join(p["scan-role"]["steps"])
    assert "tw-s3 scan made-up-uploads off" in steps and f"--role-name {SCAN_ROLE}" in steps
    assert steps.index("tw-s3 scan") < steps.index("delete-role ")


def test_no_cost_tags_part_when_the_setting_names_none(home):
    assert "cost-tags" not in parts(json.loads(run(["--json"], "cost_tags = []\n", home)[1]))


# ------------------------------------------------------------ names come from the settings

SETTINGS = f'''
regions = ["us-east-1", "eu-west-1"]
role_arn = "arn:aws:iam::{ACCOUNT}:role/made-up-role"
role_name = "made-up-role"
backup_role_name = "made-up-backup"
backup_vault = "made-up-vault"
replication_role_name = "made-up-copier"
kms_alias = "alias/made-up"
kms_keys = {{ "eu-west-1" = "arn:aws:kms:eu-west-1:{ACCOUNT}:key/made-up-key" }}
access_log_buckets = {{ "eu-west-1" = "made-up-own-logs" }}
plugin_id = "made-up-s3"
'''


def test_renamed_parts_and_the_account_from_role_arn(home):
    code, out, _ = run(["--json"], SETTINGS, home)
    doc = json.loads(out)
    p = parts(doc)
    assert code == 0 and doc["account_id"] == ACCOUNT and doc["regions"] == ["us-east-1", "eu-west-1"]
    assert "--role-name made-up-role --policy-name" in "\n".join(p["role"]["steps"])
    assert "made-up-backup" in p["backups"]["names"] and "made-up-vault (eu-west-1)" in p["backups"]["names"]
    assert "--role-name made-up-copier" in "\n".join(p["replication-role"]["steps"])
    keys = "\n".join(p["kms-keys"]["steps"])
    assert f"--key-id alias/made-up --region us-east-1" in keys
    assert f"--key-id arn:aws:kms:eu-west-1:{ACCOUNT}:key/made-up-key --region eu-west-1" in keys
    assert "delete-alias --alias-name alias/made-up --region us-east-1" in keys
    aliases = [s for s in p["kms-keys"]["steps"] if "delete-alias" in s]
    assert aliases == ["aws kms delete-alias --alias-name alias/made-up --region us-east-1"]   # by ARN: no alias
    logs = p["log-buckets"]
    assert logs["names"] == [f"s3-access-logs-{ACCOUNT}-us-east-1", "made-up-own-logs"]
    assert "only if setup made it" in "\n".join(logs["steps"])
    assert "made-up-s3-serve.service" in p["service"]["names"]
    assert "made-up-s3" in p["console"]["names"]


def test_account_id_option_wins(home):
    doc = json.loads(run(["--json", "--account-id", "444455556666"], SETTINGS, home)[1])
    assert doc["account_id"] == "444455556666"
    assert "s3-access-logs-444455556666-us-east-1" in parts(doc)["log-buckets"]["names"]


def test_without_role_arn_the_account_is_a_placeholder_to_fill_in(home):
    code, out, _ = run([], home=home)
    assert "Fill in <account-id>" in out
    # Quoted, so a pasted command with the placeholder left in cannot be read by the shell as a redirect.
    assert "--account-id '<account-id>'" in out and "'s3://s3-access-logs-<account-id>-us-east-1'" in out


# ------------------------------------------------------------ what is found on this machine

def test_local_parts_say_found_or_not(home):
    doc = json.loads(run(["--json"], home=home)[1])
    for key in ("service", "console", "settings", "state", "tag-rules"):
        assert parts(doc)[key]["found"] is False, key
    for key in ("role", "kms-keys", "log-buckets", "backups"):
        assert parts(doc)[key]["found"] is None, key   # AWS is never read
    make_installed(home)
    doc = json.loads(run(["--json"], home=home)[1])
    for key in ("service", "console", "settings", "state", "tag-rules"):
        assert parts(doc)[key]["found"] is True, key


def test_settings_file_named_and_paths_written_with_tilde(home):
    p = parts(json.loads(run(["--json"], SETTINGS, home)[1]))
    assert p["settings"]["paths"][0] == "~/s3.toml" and p["settings"]["found"] is True
    assert p["settings"]["steps"][0].startswith("vi ~/s3.toml")
    assert p["state"]["steps"] == ["rm -r ~/.local/state/tidewater-buckets"]


def test_a_folder_with_a_space_is_one_word_and_the_home_folder_still_opens(home, monkeypatch):
    """Typed as printed, each command reaches the tool's own file or folder and no other."""
    monkeypatch.setenv("TIDEWATER_CONSOLE_PLUGINS_DIR", str(home / "my plugins"))
    p = parts(json.loads(run(["--json"], 'state_dir = "~/my state"\n', home)[1]))
    assert p["state"]["steps"] == ["rm -r ~/'my state'"]
    assert "rm -f ~/'my plugins/buckets.json'" in p["console"]["steps"]
    assert "rm -f ~/'my state/console-settings.toml'" in p["settings"]["steps"]
    assert p["state"]["paths"] == ["~/my state"]        # as people read it


def test_plugins_folder_from_the_environment(home, monkeypatch):
    monkeypatch.setenv("TIDEWATER_CONSOLE_PLUGINS_DIR", str(home / "made-up-plugins"))
    steps = parts(json.loads(run(["--json"], home=home)[1]))["console"]["steps"]
    assert "rm -f ~/made-up-plugins/buckets.json" in steps
    assert "rm -f ~/made-up-plugins/tokens/buckets.token" in steps


# ------------------------------------------------------------ warnings where data is lost

def test_parts_holding_data_are_marked_and_warn(home):
    code, out, _ = run(["--json"], home=home)
    p = parts(json.loads(out))
    assert {k for k, v in p.items() if v["holds_data"]} == {"backups", "kms-keys", "log-buckets", "state"}
    assert "ever be read again" in p["kms-keys"]["note"] and "cancel-key-deletion" in p["kms-keys"]["note"]
    assert "--pending-window-in-days 30" in "\n".join(p["kms-keys"]["steps"])
    assert "Keep it if unsure" in p["backups"]["note"]
    assert "Best left on" in p["public-access-block"]["note"]
    text = run([], home=home)[1]
    assert text.count("HOLDS DATA") == 4


def test_turn_off_before_the_role_goes(home):
    p = parts(json.loads(run(["--json"], home=home)[1]))
    for key, first in (("replication-role", "tw-s3 replicate NAME off"), ("backups", "tw-s3 backup NAME off")):
        assert p[key]["steps"][0].startswith(first)
    doc = json.loads(run(["--json"], home=home)[1])
    assert "Your buckets" in doc["not_listed"] and "stay" in doc["not_listed"]
    assert "scanning" in doc["not_listed"]      # not connected with the setup file: scanning is offered


def test_reads_only_steps_are_marked(home):
    doc = json.loads(run(["--json"], home=home)[1])
    for p in doc["parts"]:
        for step in p["steps"]:
            if re.search(r"\b(list-|describe-|get-)", step.split("#")[0]):
                assert "reads only" in step, step


def test_text_numbers_every_part_and_prints_no_secrets(home):
    make_installed(home)
    out = run([], home=home)[1]
    assert re.findall(r"^(\d+)\. ", out, re.M) == [str(n) for n in range(1, 17)]
    assert "made-up-secret" not in out   # file contents (the token's among them) are never read or printed
