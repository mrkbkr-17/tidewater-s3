"""Setup, then uninstall, then setup again, against a stand-in AWS.

The person's side is played by running each step tw-s3 uninstall lists, in its order, against an in-memory account
(the one tests/test_setup_coverage.py uses, plus the deletes a person makes with the aws command line). After the
uninstall nothing setup or install made is left; setup again plans exactly what it planned the first time and ends
in the same account (no drift). Offline: no AWS, made-up names, a temporary home folder."""

from __future__ import annotations

import copy
import json
import shlex
from pathlib import Path
from typing import Any

import pytest
from test_setup_coverage import ACCOUNT, FakeAws, _Client, err
from tidewater_toolkit.aws import GuardedClient

from tidewater_s3 import image as IMAGE
from tidewater_s3 import setup as SETUP
from tidewater_s3 import uninstall as U
from tidewater_s3.settings import from_dict

try:
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib

REGIONS = ["us-east-1", "eu-west-1"]
BASE = {"regions": REGIONS, "scan_buckets": ["made-up-uploads"], "cost_tags": ["Owner", "Project"],
        "role_trusted": [f"arn:aws:iam::{ACCOUNT}:role/made-up-service"]}
EVERY = dict(kms=True, log_buckets=True, block_public_access=True, backups=True, cost_tags=True, replication=True)


# ------------------------------------------------------------ the stand-in account, with what a person deletes

class World(FakeAws):
    """FakeAws plus IAM users, an organization, objects in buckets, recovery points in vaults and key states."""

    def __init__(self) -> None:
        super().__init__()
        self.users: dict[str, dict[str, Any]] = {}
        self.key_state: dict[str, str] = {}
        self.points: dict[tuple[str, str], list[str]] = {}

    def client(self, service: str, region: str) -> Any:
        return GuardedClient(_World(self, service, region), service, self.allowed[service])

    def state(self) -> dict[str, Any]:
        """What is in the account, keys by their alias (a new key has a new id); keys being deleted count as gone."""
        live = {k for k, s in self.key_state.items() if s != "PendingDeletion"}
        named = {(r, a): k for r, m in self.aliases.items() for a, k in m.items()}
        return copy.deepcopy({
            "roles": {n: {"trust": json.loads(r["trust"]), "inline": {p: json.loads(d) for p, d in r["inline"].items()},
                          "attached": sorted(r["attached"])} for n, r in self.roles.items()},
            "users": {n: {"inline": u["inline"], "keys": len(u["keys"])} for n, u in self.users.items()},
            "buckets": {n: {k: v for k, v in b.items() if k != "objects"} for n, b in self.buckets.items()},
            "public_block": self.public_block, "lens": self.lens,
            "keys": sorted(f"{r} {a}" for (r, a), k in named.items() if k in live),
            "unnamed_live_keys": sorted(k for k in live if k not in named.values()),
            "vaults": sorted(self.vaults), "cost_tags": self.cost_tags})


class _World(_Client):
    def _kms_create_key(self, **kw: Any) -> dict[str, Any]:
        out = super()._kms_create_key(**kw)
        self.aws.key_state[out["KeyMetadata"]["KeyId"]] = "Enabled"
        return out

    def _kms_list_aliases(self, Marker: str | None = None) -> dict[str, Any]:
        return super()._kms_list_aliases(Marker)

    def _iam_get_user(self, UserName: str) -> dict[str, Any]:
        if UserName not in self.aws.users:
            raise err("NoSuchEntity")
        return {"User": {"UserName": UserName}}

    def _iam_create_user(self, UserName: str, **_: Any) -> dict[str, Any]:
        self.aws.users[UserName] = {"inline": {}, "keys": []}
        return {"User": {"UserName": UserName}}

    def _iam_get_user_policy(self, UserName: str, PolicyName: str) -> dict[str, Any]:
        doc = self.aws.users[UserName]["inline"].get(PolicyName)
        if doc is None:
            raise err("NoSuchEntity")
        return {"PolicyDocument": doc}

    def _iam_put_user_policy(self, UserName: str, PolicyName: str, PolicyDocument: str) -> dict[str, Any]:
        self.aws.users[UserName]["inline"][PolicyName] = json.loads(PolicyDocument)
        return {}

    def _iam_list_access_keys(self, UserName: str) -> dict[str, Any]:
        return {"AccessKeyMetadata": [{"AccessKeyId": k} for k in self.aws.users[UserName]["keys"]]}

    def _iam_create_access_key(self, UserName: str) -> dict[str, Any]:
        keys = self.aws.users[UserName]["keys"]
        keys.append(f"MADEUPKEY{len(keys) + 1}")
        return {"AccessKey": {"AccessKeyId": keys[-1], "SecretAccessKey": "made-up"}}

    def _organizations_describe_organization(self) -> dict[str, Any]:
        return {"Organization": {"MasterAccountId": self.aws.account}}


class Person:
    """Runs uninstall's steps as written, one at a time, against the World and a temporary home folder. A step
    the World refuses is noted (as the aws command line would print it) and the person goes on."""

    def __init__(self, world: World, root: Path, managed_by: str) -> None:
        self.world, self.root, self.managed_by = world, root, managed_by
        self.errors: list[tuple[str, str]] = []
        self.ran: list[str] = []
        self.key_id: str | None = None
        self.setup_made = False

    def run(self, doc: dict[str, Any]) -> None:
        for part in doc["parts"]:
            self.key_id, self.setup_made = None, False
            for step in part["steps"]:
                try:
                    self.step(step)
                except Exception as e:   # the World's ClientError: the person reads it and goes on
                    code = getattr(e, "response", {}).get("Error", {}).get("Code")
                    if code is None:
                        raise
                    self.errors.append((step, code))

    def step(self, step: str) -> None:
        comment = step.split("   # ", 1)[1] if "   # " in step else ""
        if "only if setup made it" in comment and not self.setup_made:
            return
        argv = shlex.split(step, comments=True)
        self.ran.append(step)
        if argv[0] == "aws":
            self.aws(argv[1], argv[2], argv[3:])
        elif argv[0] == "rm":
            for p in argv[1:]:
                if not p.startswith("-"):
                    self.remove(p)
        elif argv[0] == "vi":
            if argv[1] != "SETTINGS-FILE":   # no settings file named: the person picks their own
                self.remove(argv[1])   # "take out the lines setup printed, or delete it"
        elif argv[0] in ("tw-s3", "systemctl", "crontab", "uv"):
            assert argv[0] != "tw-s3" or argv[-1] == "off", step   # tw-s3 here only turns things off
        else:
            raise AssertionError(f"a step this test does not know: {step}")

    def remove(self, shown: str) -> None:
        path = Path(shown.replace("~", str(Path.home()), 1) if shown.startswith("~") else shown)
        assert path.resolve().is_relative_to(self.root), f"removes only under the test's folder: {path}"
        if path.is_dir():
            for f in sorted(path.rglob("*"), reverse=True):
                f.rmdir() if f.is_dir() else f.unlink()
            path.rmdir()
        elif path.exists():
            path.unlink()

    def aws(self, service: str, op: str, args: list[str]) -> None:
        o: dict[str, list[str]] = {}
        key = None
        for a in args:
            if a.startswith("--"):
                key = a[2:]
                o.setdefault(key, [])
            else:
                o[key].append(a)
        one = {k: (v[0] if v else True) for k, v in o.items()}
        w = self.world
        assert "<" not in json.dumps(one), f"a placeholder left in aws {service} {op}: {one}"
        if one.get("account-id") not in (None, True):
            assert one["account-id"] == w.account
        for name in ("key-id", "access-key-id"):
            if one.get(name) == "KEY-ID":
                if self.key_id is None:   # the read step before found nothing: no id to fill in, so not run
                    self.ran.pop()
                    return
                one[name] = self.key_id
        handler = getattr(self, f"_{service}_{op}".replace("-", "_"), None)
        assert handler is not None, f"aws {service} {op}: not modelled here (add it, so the round trip covers it)"
        handler(**{k.replace("-", "_"): v for k, v in one.items()}, **({"many": o[key]} if service == "ce" else {}))

    # ---- iam
    def _role(self, name: str) -> dict[str, Any]:
        if name not in self.world.roles:
            raise err("NoSuchEntity")
        return self.world.roles[name]

    def _iam_delete_role_policy(self, role_name: str, policy_name: str) -> None:
        if self._role(role_name)["inline"].pop(policy_name, None) is None:
            raise err("NoSuchEntity")

    def _iam_detach_role_policy(self, role_name: str, policy_arn: str) -> None:
        attached = self._role(role_name)["attached"]
        if policy_arn not in attached:
            raise err("NoSuchEntity")
        attached.discard(policy_arn)

    def _iam_list_attached_role_policies(self, role_name: str) -> None:
        self._role(role_name)

    def _iam_delete_role(self, role_name: str) -> None:
        r = self._role(role_name)
        if r["inline"] or r["attached"]:
            raise err("DeleteConflict")
        del self.world.roles[role_name]

    def _user(self, name: str) -> dict[str, Any]:
        if name not in self.world.users:
            raise err("NoSuchEntity")
        return self.world.users[name]

    def _iam_list_access_keys(self, user_name: str) -> None:
        self.key_id = None
        keys = self._user(user_name)["keys"]
        self.key_id = keys[0] if keys else None

    def _iam_delete_access_key(self, user_name: str, access_key_id: str) -> None:
        self._user(user_name)["keys"].remove(access_key_id)

    def _iam_delete_user_policy(self, user_name: str, policy_name: str) -> None:
        if self._user(user_name)["inline"].pop(policy_name, None) is None:
            raise err("NoSuchEntity")

    def _iam_delete_user(self, user_name: str) -> None:
        u = self._user(user_name)
        if u["inline"] or u["keys"]:
            raise err("DeleteConflict")
        del self.world.users[user_name]

    # ---- s3control, ce
    def _s3control_delete_storage_lens_configuration(self, config_id: str, account_id: str, region: str) -> None:
        if self.world.lens is None or self.world.lens["Id"] != config_id:
            raise err("NoSuchConfiguration")
        self.world.lens = None

    def _s3control_get_public_access_block(self, account_id: str) -> None:
        pass

    def _s3control_delete_public_access_block(self, account_id: str) -> None:
        self.world.public_block = None

    def _ce_update_cost_allocation_tags_status(self, cost_allocation_tags_status: str, many: list[str]) -> None:
        for item in many:
            fields = dict(f.split("=", 1) for f in item.split(","))
            self.world.cost_tags[fields["TagKey"]] = fields["Status"]

    # ---- backup
    def _backup_list_recovery_points_by_backup_vault(self, backup_vault_name: str, region: str) -> None:
        if (region, backup_vault_name) not in self.world.vaults:
            raise err("ResourceNotFoundException")

    def _backup_delete_backup_vault(self, backup_vault_name: str, region: str) -> None:
        if (region, backup_vault_name) not in self.world.vaults:
            raise err("ResourceNotFoundException")
        if self.world.points.get((region, backup_vault_name)):
            raise err("InvalidRequestException")   # AWS deletes only an empty vault
        self.world.vaults.discard((region, backup_vault_name))

    # ---- kms
    def _kms_describe_key(self, key_id: str, region: str) -> None:
        self.key_id = None
        aliases = self.world.aliases.get(region, {})
        name = key_id.rsplit(":", 1)[1] if key_id.startswith("arn:") and ":alias/" in key_id else key_id
        found = aliases.get(name) or (key_id if key_id in self.world.keys.get(region, []) else None)
        if found is None:
            raise err("NotFoundException")
        self.key_id = found

    def _kms_schedule_key_deletion(self, key_id: str, pending_window_in_days: str, region: str) -> None:
        if key_id not in self.world.keys.get(region, []):
            raise err("NotFoundException")
        self.world.key_state[key_id] = "PendingDeletion"

    def _kms_delete_alias(self, alias_name: str, region: str) -> None:
        if self.world.aliases.get(region, {}).pop(alias_name, None) is None:
            raise err("NotFoundException")

    # ---- s3
    def _s3api_get_bucket_tagging(self, bucket: str) -> None:
        b = self.world.buckets.get(bucket)
        if b is None:
            raise err("NoSuchBucket")
        self.setup_made = b["tags"].get("ManagedBy") == f"{self.managed_by}/setup"

    def _s3_rm(self, recursive: bool = False, **kw: Any) -> None:
        raise AssertionError("aws s3 rm takes the bucket as an argument")

    def _s3api_delete_bucket(self, bucket: str, region: str | None = None) -> None:
        b = self.world.buckets.get(bucket)
        if b is None:
            raise err("NoSuchBucket")
        if b.get("objects"):
            raise err("BucketNotEmpty")
        if region is not None:
            assert region == b["region"]
        del self.world.buckets[bucket]


def _s3_rm_fixed(self: Person, service: str, op: str, args: list[str]) -> bool:
    """aws s3 rm s3://NAME --recursive: its target is an argument, not an option."""
    if (service, op) != ("s3", "rm"):
        return False
    target = [a for a in args if a.startswith("s3://")]
    assert target and "--recursive" in args, args
    b = self.world.buckets.get(target[0][5:])
    if b is None:
        raise err("NoSuchBucket")
    b["objects"] = []
    return True


_aws = Person.aws
Person.aws = lambda self, service, op, args: _s3_rm_fixed(self, service, op, args) or _aws(self, service, op, args)


# ------------------------------------------------------------ setup as the person runs it

def settings_with(base: dict[str, Any], lines: dict[str, Any]):
    """The settings once the person has added the lines setup printed (written and read as TOML, as they would)."""
    text = "\n".join(SETUP.settings_text(lines))
    return from_dict({**base, **tomllib.loads(text)})


def apply(world: World, plan: SETUP.SetupPlan) -> None:
    assert not plan.refused, plan.refused
    result = SETUP.apply_setup(plan, world.client, world.account)
    assert result.status == "done", result.message


def full_setup(world: World, base: dict[str, Any]):
    """setup with every option, setup --org-role, the image's runner; then the printed lines go into the settings
    and setup runs again (as plan.then asks). Returns the plans of the first run and the installed settings."""
    s0 = from_dict(base)
    first = SETUP.plan_setup(s0, world.client, world.account, **EVERY)
    org = SETUP.plan_org_role(s0, world.client, world.account)
    apply(world, first)
    apply(world, org)
    runner = IMAGE.plan_install(s0, world.client, world.account, "")
    apply(world, runner)
    s1 = settings_with(base, {**first.settings_lines, **org.settings_lines})
    second = SETUP.plan_setup(s1, world.client, world.account, **EVERY)
    apply(world, second)
    again = SETUP.plan_setup(s1, world.client, world.account, **EVERY)
    assert again.calls == [], [c.operation for c in again.calls]
    # The account in use: access logs arrive in each log bucket.
    for name in s1.access_log_buckets.values():
        world.buckets[name]["objects"] = ["made-up-log-1", "made-up-log-2"]
    return {"first": first, "org": org, "runner": runner, "second": second}, s1


def calls(plan: SETUP.SetupPlan) -> list[tuple[str, str, str]]:
    return [(c.operation, c.region, json.dumps(c.parameters, sort_keys=True)) for c in plan.calls]


def install_files(doc: dict[str, Any]) -> list[Path]:
    """The local files and folders the list names, as install and serve leave them (made-up content)."""
    made = []
    for part in doc["parts"]:
        for shown in part["paths"]:
            path = Path(shown.replace("~", str(Path.home()), 1) if shown.startswith("~") else shown)
            if part["id"] == "state":
                (path / "history").mkdir(parents=True, exist_ok=True)
                (path / "history" / "made-up.json").write_text("{}", encoding="utf-8")
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("# made-up\n", encoding="utf-8")
            made.append(path)
    return made


@pytest.fixture
def root(tmp_path_factory) -> Path:
    return tmp_path_factory.getbasetemp().resolve()


# ------------------------------------------------------------ the round trip

def test_setup_uninstall_setup_leaves_nothing_and_no_drift(root):
    world = World()
    empty = world.state()
    plans, installed = full_setup(world, BASE)
    after_first = world.state()
    assert after_first != empty

    settings_file = Path.home() / "made-up-s3.toml"
    doc = U.plan_uninstall(installed, settings_file=str(settings_file), environ={})
    local = install_files(doc)
    assert all(p["found"] in (None, True) for p in U.plan_uninstall(installed, settings_file=str(settings_file),
                                                                    environ={})["parts"])
    person = Person(world, root, installed.managed_by)
    person.run(doc)

    # Nothing left: the account is as it was before setup (keys are only waiting out AWS's 30 days).
    assert person.errors == []
    assert world.state() == empty
    assert set(world.key_state.values()) == {"PendingDeletion"} and len(world.key_state) == len(REGIONS)
    assert not any(p.exists() for p in local)

    # Setup again (the person took setup's lines out of the settings): the very same plan, the same account.
    replay, reinstalled = full_setup(world, BASE)
    for name in ("first", "org", "runner", "second"):
        assert calls(replay[name]) == calls(plans[name]), name
        assert replay[name].settings_lines == plans[name].settings_lines, name
    assert reinstalled == installed
    assert world.state() == after_first
    assert len(world.key_state) == 2 * len(REGIONS)   # two new keys; the old two still waiting to go


def test_uninstall_lists_every_role_key_bucket_and_vault_setup_made(root):
    """Checked against what is in the account after the setup, not against the plan."""
    world = World()
    _, installed = full_setup(world, BASE)
    doc = U.plan_uninstall(installed, environ={})
    listed = {p["id"]: p for p in doc["parts"]}
    text = json.dumps(doc)
    names = [n for p in doc["parts"] for n in p["names"]]
    for role, r in world.roles.items():
        assert any(n == role for n in names), role
        for policy in r["inline"]:
            assert f"--role-name {role} --policy-name {policy}" in text, (role, policy)
        for arn in r["attached"]:
            assert f"--role-name {role} --policy-arn {arn}" in text, (role, arn)
    for user, u in world.users.items():
        assert user in listed["runner-user"]["names"]
        for policy in u["inline"]:
            assert f"--user-name {user} --policy-name {policy}" in text
    for name, b in world.buckets.items():
        assert name in listed["log-buckets"]["names"] and b["region"] in REGIONS
    for region, aliases in world.aliases.items():
        for alias in aliases:
            assert f"{alias} ({region})" in listed["kms-keys"]["names"]
            assert f"delete-alias --alias-name {alias} --region {region}" in text
    for region, vault in world.vaults:
        assert f"{vault} ({region})" in listed["backups"]["names"]
    assert world.lens["Id"] in listed["storage-lens"]["names"]
    assert set(k for k, v in world.cost_tags.items() if v == "Active") == set(listed["cost-tags"]["names"])
    assert world.public_block and "public-access-block" in listed


def test_installed_settings_still_remove_the_key_alias(root):
    """Once setup's kms_keys line (the alias ARN) is in the settings, the alias still goes with the key; before the
    fix only the key was scheduled, so the next setup found the alias on a key being deleted and made none."""
    world = World()
    _, installed = full_setup(world, BASE)
    assert all(v.endswith(":" + installed.kms_alias) for v in installed.kms_keys.values())
    Person(world, root, installed.managed_by).run(U.plan_uninstall(installed, environ={}))
    assert world.aliases == {r: {} for r in REGIONS}
    again = SETUP.plan_setup(from_dict(BASE), world.client, world.account, kms=True)
    assert [c.operation for c in again.calls].count("CreateKey") == len(REGIONS)


def test_a_key_of_your_own_in_kms_keys_is_never_deleted(root):
    world = World()
    world.keys["eu-west-1"] = ["made-up-own-key"]
    world.key_state["made-up-own-key"] = "Enabled"
    own = f"arn:aws:kms:eu-west-1:{ACCOUNT}:key/made-up-own-key"
    s = from_dict({**BASE, "kms_keys": {"eu-west-1": own}})
    apply(world, SETUP.plan_setup(s, world.client, world.account, kms=True))
    doc = U.plan_uninstall(s, ACCOUNT, environ={})
    keys = {p["id"]: p for p in doc["parts"]}["kms-keys"]
    assert f"{own} (eu-west-1, yours: kept)" in keys["names"]
    person = Person(world, root, s.managed_by)
    person.run(doc)
    assert world.key_state["made-up-own-key"] == "Enabled"
    assert [k for k, v in world.key_state.items() if v == "PendingDeletion"] == world.keys["us-east-1"]
    assert not any("made-up-own-key" in step and "schedule-key-deletion" in step for step in person.ran)


def test_after_a_plain_setup_the_steps_for_parts_never_made_only_miss(root):
    """Setup with no options makes only the role; the other steps find nothing (the aws command line says so),
    nothing is deleted that setup did not make, and nothing is left."""
    world = World()
    world.buckets["made-up-own-bucket"] = {"owner": ACCOUNT, "region": "us-east-1", "tags": {}, "policy": None,
                                           "ownership": "BucketOwnerEnforced", "objects": ["made-up"]}
    empty = world.state()
    s = from_dict({"regions": REGIONS})
    apply(world, SETUP.plan_setup(s, world.client, world.account))
    assert set(world.roles) == {s.role_name}
    person = Person(world, root, s.managed_by)
    person.run(U.plan_uninstall(s, ACCOUNT, environ={}))
    assert world.state() == empty
    assert world.buckets["made-up-own-bucket"]["objects"] == ["made-up"]
    assert {code for _, code in person.errors} <= {"NoSuchEntity", "NoSuchConfiguration", "ResourceNotFoundException",
                                                   "NotFoundException", "NoSuchBucket"}
    assert f"aws iam delete-role --role-name {s.role_name}" in person.ran
    assert not any(step.endswith(f"delete-role --role-name {s.role_name}") for step, _ in person.errors)


def test_a_vault_holding_backups_is_left_and_named(root):
    """AWS deletes only an empty vault: with a backup in it the vault stays, and so does everything else in the
    backups part that the person may still want; the rest of the account is clean."""
    world = World()
    _, installed = full_setup(world, BASE)
    world.points[("eu-west-1", installed.backup_vault)] = ["made-up-recovery-point"]
    person = Person(world, root, installed.managed_by)
    person.run(U.plan_uninstall(installed, environ={}))
    assert world.vaults == {("eu-west-1", installed.backup_vault)}
    assert [code for step, code in person.errors] == ["InvalidRequestException"]
    left = world.state()
    assert left["roles"] == {} and left["buckets"] == {} and left["keys"] == []
