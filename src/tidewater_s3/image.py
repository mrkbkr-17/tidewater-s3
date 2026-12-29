"""The container image's entry point (install contract v1 of the free console's Install button).

The console's host helper runs the released image three ways (tidewater-console, docs/install.md):

    setup plan    one JSON object on standard input (the admin's short-lived AWS credentials); writes the
                  plan as JSON: numbered lines, the cost, and the plan itself. Makes nothing.
    setup apply   the same input plus the plan; makes exactly that plan (refused if what is in the account
                  changed since), reads it back, and keeps in /data what serve needs.
    serve         the /v1/ service on port 8080, with the console's token at /run/tidewater/console.token.

What setup makes: the tool's narrow role (as tw-s3 setup does), and a runner: an IAM user whose only
permission is to switch to that role, with one access key. The key goes to /data/aws/credentials (owner
only) and never into an answer or a log; serve signs in with it and switches to the role for every call.
The admin's credentials are used only inside the one setup run and never written anywhere.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import IO, Any, Callable, Sequence

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.files import write_private as save_private
from tidewater_toolkit.plan import canonical
from tidewater_toolkit.strict_json import too_deep

from . import __version__
from . import mark as MARK
from . import partitions as PARTITIONS
from . import plan_words as WORDS
from . import trouble as TR
from .account_guard import WrongAccount, check_account
from .retries import unclear
from .settings import REGION_RE, Settings, SettingsError, load_settings
from .setup import IAM_REGION, SetupAccess, SetupCall, SetupPlan, _doc, apply_setup, plan_setup

CONTRACT = "v1"
PLAN_KIND = "tidewater-s3/install"
PORT = 8080
TOKEN_FILE = "/run/tidewater/console.token"
RUNNER_POLICY = "tidewater-s3-runner"
CLOUD_KEYS = ("access_key_id", "secret_access_key", "session_token", "region")
MAX_INPUT = 1_000_000
IMAGE_USAGE = ("usage: tw-s3-image {setup plan | setup apply | serve | --version}\n\n"
               "The container image's entry point, run by the console's install helper.\n"
               "  setup plan    read the install request (JSON) on standard input; print the setup plan\n"
               "  setup apply   make the setup plan's calls; print the result (JSON)\n"
               "  serve         run the /v1/ service the console plugs into\n"
               "  --version     print the version and install contract\n")
COST = ("No monthly AWS cost for setup: IAM roles, users and keys are free. "
        "Buckets you make later are charged by AWS as usual, and each plan shows its cost first.")


class SetupFailed(Exception):
    """Plain words for the console; never a credential."""


# ------------------------------------------------------------ settings inside the container

def container_env(data: Path) -> dict[str, str]:
    """The settings fixed by the container (they win over the settings file), and where AWS reads the key."""
    return {
        "TW_S3_PLUGIN_ID": "s3", "TW_S3_SERVE_HOST": "0.0.0.0", "TW_S3_SERVE_PORT": str(PORT),
        "TW_S3_TOKEN_FILE": TOKEN_FILE, "TW_S3_STATE_DIR": str(data / "state"),
        "AWS_SHARED_CREDENTIALS_FILE": str(data / "aws" / "credentials"),
        "AWS_CONFIG_FILE": str(data / "aws" / "config"), "AWS_EC2_METADATA_DISABLED": "true",
    }


def settings_file(data: Path) -> Path:
    """The settings file in the data folder."""
    return data / "settings.toml"


def load(data: Path, region: str) -> Settings:
    """The settings in /data (written by the first apply; the admin may edit them), else the defaults
    for the region the admin signed in to."""
    path = settings_file(data)
    os.environ.update({k: v for k, v in container_env(data).items() if k.startswith("TW_S3_")})
    if path.is_file():
        return load_settings(str(path))
    os.environ["TW_S3_REGIONS"] = region
    try:
        return load_settings(None)
    finally:
        del os.environ["TW_S3_REGIONS"]


def write_private(path: Path, text: str) -> None:
    """Owner-only, written aside then renamed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    save_private(path, text, wait=False, error=lambda e: e)


def saved_key_id(data: Path) -> str:
    """The id of the runner's access key kept in the data folder (never its secret); "" when none is."""
    path = data / "aws" / "credentials"
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "aws_access_key_id":
            return value.strip()
    return ""


# ------------------------------------------------------------ the plan

def runner_name(settings: Settings) -> str:
    """The name of the IAM user the container signs in as."""
    return settings.runner_user_name


def runner_policy(role_arn: str) -> dict[str, Any]:
    """The runner's only permission: to switch to the tool's role."""
    return {"Version": "2012-10-17", "Statement": [
        {"Sid": "SwitchToTheNarrowRoleOnly", "Effect": "Allow", "Action": "sts:AssumeRole", "Resource": role_arn}]}


# Plan options the install input may name ("options": {...}); each is false unless given as true.
OPTIONS = ("machine_identity",)


def options_of(doc: dict[str, Any]) -> dict[str, bool]:
    """The install input's plan options: {"options": {"machine_identity": true}} asks for the machine's own sign-in
    (IAM Roles Anywhere, identity.py) in place of the runner user and its access key."""
    given = doc.get("options", {})
    if given is None:
        given = {}
    if not isinstance(given, dict) or any(k not in OPTIONS or not isinstance(v, bool) for k, v in given.items()):
        raise SetupFailed("setup options may only be machine_identity, as true or false")
    return {k: bool(given.get(k, False)) for k in OPTIONS}


def plan_install(settings: Settings, client: Callable[[str, str], Any], account: str, key_id: str,
                 machine_identity: bool = False, machine_id: str = "") -> SetupPlan:
    """tw-s3 setup's role plan, then the runner user, its one permission and (when /data has no working
    key for it) a new access key. machine_identity: the machine's own sign-in instead (no user, no access key);
    machine_id: the id the shown plan gave this machine."""
    if machine_identity:
        return plan_setup(settings, client, account, machine_identity=True, machine_id=machine_id)
    plan = plan_setup(settings, client, account)
    role_arn = plan.settings_lines["role_arn"]
    name = runner_name(settings)
    iam = client("iam", IAM_REGION)
    tags = [{"Key": "ManagedBy", "Value": MARK.setup_mark(settings)}]
    user = None
    try:
        user = iam.get_user(UserName=name)["User"]
    except Exception as e:
        if error_code(e) != "NoSuchEntity":
            raise
    if user is None:
        plan.calls.append(SetupCall("CreateUser", {"UserName": name, "Tags": tags},
                                    f"make {name}, a sign-in for the tool (an IAM user) that can only switch to the tool's role", "iam"))
    else:
        plan.already.append(f"runner {name}: there")
    policy, current = runner_policy(role_arn), None
    if user is not None:
        try:
            current = iam.get_user_policy(UserName=name, PolicyName=RUNNER_POLICY)["PolicyDocument"]
        except Exception as e:
            if error_code(e) != "NoSuchEntity":
                raise
    if current is not None and canonical(_doc(current)) == canonical(policy):
        plan.already.append(f"runner {name}: may only switch to the role")
    else:
        plan.calls.append(SetupCall("PutUserPolicy", {"UserName": name, "PolicyName": RUNNER_POLICY,
                                                      "PolicyDocument": json.dumps(policy)},
                                    f"let {name} switch to the tool's role, and nothing else", "iam"))
    keys = [] if user is None else [k["AccessKeyId"] for k in
                                    iam.list_access_keys(UserName=name).get("AccessKeyMetadata", [])]
    if key_id and key_id in keys:
        plan.already.append(f"runner {name}: its key is kept in this tool's data folder")
    elif len(keys) >= 2:
        plan.refused.append(f"{name} already has two access keys, the most AWS allows. In IAM, delete the one this tool "
                            "does not use. Then show the plan again")
    else:
        plan.calls.append(SetupCall("CreateAccessKey", {"UserName": name},
                                    f"make one access key for {name}, kept only in this tool's data folder", "iam"))
    return plan


def plan_doc(plan: SetupPlan, region: str) -> dict[str, Any]:
    """The setup plan as JSON. The console hands it back for apply, which compares it with a plan made anew."""
    return {"kind": PLAN_KIND, "version": __version__, "account_id": plan.account_id, "region": region,
            "calls": [c.to_dict() for c in plan.calls], "already": plan.already, "refused": plan.refused}


def summary(plan: SetupPlan) -> list[str]:
    """What setup will make in plain words, then the exact calls under Details."""
    lines = [WORDS.STEPS_HEAD, *WORDS.steps(plan.calls)] if plan.calls else []
    lines += [f"Already there: {a}" for a in plan.already]
    lines += [f"Will not do: {r}" for r in plan.refused]
    if plan.calls:
        lines += ["", WORDS.DETAILS_HEAD, *WORDS.details(plan.calls)]
    return lines or ["Nothing to make: everything is there."]


# ------------------------------------------------------------ setup plan / apply

def read_input(stdin: IO[str], step: str) -> dict[str, Any]:
    """The console's request from standard input, checked: the contract, the step and a whole sign-in. SetupFailed otherwise."""
    text = stdin.read(MAX_INPUT + 1)[:MAX_INPUT + 1]
    if too_deep(text):
        raise SetupFailed("setup needs one JSON object on standard input")
    try:
        doc = json.loads(text or "null")
    except ValueError:
        raise SetupFailed("setup needs one JSON object on standard input") from None
    if not isinstance(doc, dict) or doc.get("contract") != CONTRACT or doc.get("step") != step:
        raise SetupFailed(f"setup {step} needs install contract {CONTRACT} input for the {step} step")
    cloud = doc.get("cloud")
    if not isinstance(cloud, dict) or not all(isinstance(cloud.get(k), str) and cloud[k] for k in CLOUD_KEYS):
        raise SetupFailed("Tidewater S3 needs the AWS sign-in first")
    if apart := PARTITIONS.region_refusal(cloud["region"]):
        raise SetupFailed(f"the sign-in's region is outside the standard AWS regions: {apart}")
    if not REGION_RE.fullmatch(cloud["region"]):
        raise SetupFailed("the sign-in's region is not a commercial AWS region")
    return doc


def access_from(cloud: dict[str, str]) -> SetupAccess:
    """The admin's short-lived credentials, for this run only (never in the environment or on disk)."""
    def session(**_: Any) -> Any:
        import boto3
        return boto3.Session(aws_access_key_id=cloud["access_key_id"], aws_secret_access_key=cloud["secret_access_key"],
                             aws_session_token=cloud["session_token"], region_name=cloud["region"])
    return SetupAccess(session_factory=session)


def _account(access: Any, cloud: dict[str, Any]) -> str:
    try:
        account = access.account_id()
    except Exception as e:
        raise SetupFailed(TR.with_words(e, "AWS could not confirm the sign-in.")) from None
    wanted = cloud.get("account_id")
    if isinstance(wanted, str) and wanted and wanted != account:
        raise SetupFailed("the credentials are for another AWS account than the one picked")
    return account


def _plan(doc: dict[str, Any], data: Path, access: Any) -> tuple[SetupPlan, Settings, str]:
    cloud = doc["cloud"]
    settings = load(data, cloud["region"])
    account = _account(access, cloud)
    try:
        check_account(settings, account)
    except WrongAccount:
        raise SetupFailed("the sign-in is for another AWS account than the one this install's settings name "
                          "(account_id or role_arn). Nothing was changed. Pick that account instead") from None
    try:
        machine = options_of(doc)["machine_identity"]
        plan = plan_install(settings, access.client, account, saved_key_id(data),
                            **({"machine_identity": True, "machine_id": _shown_id(doc.get("plan"))} if machine else {}))
    except SetupFailed:
        raise
    except Exception as e:
        code = error_code(e)
        reason = TR.words(e)
        if not reason or code in ("AccessDenied", "AccessDeniedException", "403"):
            reason = "Sign in with a role that may manage IAM."
        raise SetupFailed(f"could not read what is in the account. {reason}") from None
    return plan, settings, account


def _shown_id(plan: Any) -> str:
    """The machine id in the plan that was shown (plan and apply are two runs, and the id is random); "" when none."""
    from .identity import ID_RE
    calls = plan.get("calls") if isinstance(plan, dict) else None
    for call in calls if isinstance(calls, list) else []:
        params = call.get("parameters") if isinstance(call, dict) else None
        found = params.get("MachineId") if isinstance(params, dict) else None
        if isinstance(found, str) and ID_RE.fullmatch(found):
            return found
    return ""


def setup_plan(doc: dict[str, Any], data: Path, access: Any) -> dict[str, Any]:
    """The answer to setup plan: what would be made, the cost and the plan. Changes nothing."""
    plan, _, _ = _plan(doc, data, access)
    return {"summary": summary(plan), "cost": COST, "plan": plan_doc(plan, doc["cloud"]["region"])}


def setup_apply(doc: dict[str, Any], data: Path, access: Any,
                check_key: Callable[[str, str, str, str], str] | None = None,
                check_machine: Callable[[Path, str, str, str, str], str] | None = None) -> dict[str, Any]:
    """Make the plan that was shown, keep in the data folder what serve needs, and try the new sign-in. SetupFailed when the account changed
    since or a call failed."""
    plan, settings, account = _plan(doc, data, access)
    region = doc["cloud"]["region"]
    given = doc.get("plan")
    fresh = plan_doc(plan, region)
    if not isinstance(given, dict) or canonical(given.get("calls")) != canonical(fresh["calls"]) \
            or given.get("account_id") != account:
        raise SetupFailed("what is in the account changed since the plan was shown: show the plan again")
    if plan.refused:
        raise SetupFailed(plan.refused[0])
    key_call = [c for c in plan.calls if c.operation == "CreateAccessKey"]
    rest = SetupPlan(plan.account_id, [c for c in plan.calls if c.operation != "CreateAccessKey"], trust_read=plan.trust_read,
                     policies_read=plan.policies_read)
    result = apply_setup(rest, access.client, account)
    if result.status != "done":
        raise SetupFailed(result.message)
    if options_of(doc)["machine_identity"]:
        return _machine_done(settings, data, region, account, check_machine)
    role_arn = plan.settings_lines["role_arn"]
    if not settings_file(data).is_file():
        write_private(settings_file(data), f'role_arn = "{role_arn}"\nregions = ["{region}"]\n')
    if key_call:
        try:
            key = access.client("iam", IAM_REGION).create_access_key(UserName=runner_name(settings))["AccessKey"]
        except Exception as e:
            if unclear(error_code(e)):
                raise SetupFailed(f"Stopped at making the runner's access key. {TR.MAYBE_MADE} Look at the runner's "
                                  "access keys in IAM and delete a new one before running setup again: its secret "
                                  "was never received.") from None
            raise SetupFailed(TR.with_words(e, "Stopped at making the runner's access key. "
                                             "Run setup again: it goes on from what is there.")) from None
        write_private(data / "aws" / "credentials", "[default]\n"
                      f"aws_access_key_id = {key['AccessKeyId']}\naws_secret_access_key = {key['SecretAccessKey']}\n")
        write_private(data / "aws" / "config", f"[default]\nregion = {region}\n")
    (data / "state").mkdir(exist_ok=True)
    problem = (check_key or check_runner)(str(data / "aws" / "credentials"), role_arn, region, account)
    if problem:
        return {"status": "differs", "read_back": problem}
    return {"status": "done", "read_back": "The role and the runner are there; the runner's key switches to the "
                                           f"role in account {account}. Settings: /data/settings.toml."}


def _machine_done(settings: Settings, data: Path, region: str, account: str,
                  check: Callable[[Path, str, str, str, str], str] | None) -> dict[str, Any]:
    """After a machine identity apply: the settings (account_id, no role_arn: the machine signs in as the role
    itself), /data/aws/config's default profile from the identity's own file, and a read-back sign-in."""
    from . import identity as ID
    folder = ID.folder_of(settings)
    arns = ID.config_arns(folder)
    if arns is None:
        raise SetupFailed("the machine's sign-in file was not written: run setup again")
    if not settings_file(data).is_file():
        write_private(settings_file(data), f'account_id = "{account}"\nregions = ["{region}"]\n')
    write_private(data / "aws" / "config", ID.aws_config_text(folder, arns["region"], arns["trust_anchor_arn"],
                                                              arns["profile_arn"], arns["role_arn"], profile="default"))
    (data / "state").mkdir(exist_ok=True)
    problem = (check or check_machine)(folder, arns["region"], arns["trust_anchor_arn"], arns["profile_arn"],
                                       arns["role_arn"])
    if problem:
        return {"status": "differs", "read_back": problem}
    return {"status": "done", "read_back": "The role is there and this machine signed in as it with its own key "
                                           f"in account {account}. Settings: /data/settings.toml."}


def check_machine(folder: Path, region: str, trust_anchor_arn: str, profile_arn: str, role_arn: str,
                  wait: float = 60) -> str:
    """Read back: this machine signs in as the role with its own key (a new trust takes a few seconds to work).
    The keys it gets are thrown away at once; never shown."""
    from . import identity as ID
    last, until = "", time.monotonic() + wait
    while True:
        try:
            ID.credentials(folder, region, trust_anchor_arn, profile_arn, role_arn)
            return ""
        except ID.IdentityError as e:
            last = str(e)
        if time.monotonic() > until:
            return f"this machine could not sign in as the role yet; serve tries again on each call. {last}"
        time.sleep(5)


def check_runner(credentials_file: str, role_arn: str, region: str, account: str, wait: float = 60) -> str:
    """Read back: the saved key signs in and may switch to the role (a new key takes a few seconds to work)."""
    import boto3
    from configparser import ConfigParser
    cp = ConfigParser()
    cp.read(credentials_file)
    if not cp.has_section("default"):
        return "the runner's key is not in the data folder"
    s = boto3.Session(aws_access_key_id=cp["default"]["aws_access_key_id"],
                      aws_secret_access_key=cp["default"]["aws_secret_access_key"], region_name=region)
    last, until = "", time.monotonic() + wait
    while True:
        try:
            s.client("sts").assume_role(RoleArn=role_arn, RoleSessionName="tidewater-s3-setup-check")
            return ""
        except Exception as e:
            last = error_code(e)
        if time.monotonic() > until:
            return f"the runner's key could not switch to the role yet; serve tries again on each call. {TR.code_words(last)}"
        time.sleep(5)


# ------------------------------------------------------------ serve

def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):  # no file, or not text: "" means none, and the caller says so
        return ""


def serve(data: Path) -> int:
    """Run the service with the container's own settings. Returns 1 when setup was not run yet."""
    signed = (data / "aws" / "credentials").is_file() or "credential_process" in _text(data / "aws" / "config")
    if not signed or not settings_file(data).is_file():
        sys.stderr.write("Tidewater S3 is not set up yet: run its setup from the console's Install button.\n")
        return 1
    os.environ.update(container_env(data))
    from .cli import main as cli_main
    return cli_main(["serve", "--settings", str(settings_file(data))])


# ------------------------------------------------------------ the entry point

def drop_to_data_owner(data: Path) -> None:
    """Started as root by Docker: run as whoever owns the data folder (the person whose helper made it),
    so what is written there stays theirs and the console's token (owner-only) can be read."""
    if os.geteuid() != 0 or not data.is_dir():
        return
    st = data.stat()
    if st.st_uid == 0:
        return
    os.setgroups([])
    os.setgid(st.st_gid)
    os.setuid(st.st_uid)
    os.environ["HOME"] = str(data)


def main(argv: Sequence[str] | None = None, stdin: IO[str] | None = None, stdout: IO[str] | None = None,
         data: Path | None = None, access_for: Callable[[dict[str, str]], Any] | None = None,
         check_key: Callable[[str, str, str, str], str] | None = None,
         check_machine: Callable[[Path, str, str, str, str], str] | None = None) -> int:
    """The container's command: setup plan, setup apply or serve. The arguments after data are stand-ins for tests. Returns the exit code."""
    args = list(sys.argv[1:] if argv is None else argv)
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    data = data or Path(os.environ.get("TW_S3_DATA", "/data"))
    if args in (["--help"], ["-h"], ["help"]):
        # Plain words for a person, before anything else is touched.
        stdout.write(IMAGE_USAGE)
        return 0
    if args in (["--version"], ["version"]):
        stdout.write(f"tw-s3 {__version__} (install contract {CONTRACT})\n")
        return 0
    if argv is None:
        drop_to_data_owner(data)
    if args == ["serve"]:
        return serve(data)
    if len(args) != 2 or args[0] != "setup" or args[1] not in ("plan", "apply"):
        stdout.write(json.dumps({"message": "use: setup plan | setup apply | serve"}) + "\n")
        return 2
    try:
        doc = read_input(stdin, args[1])
        access = (access_for or access_from)(doc["cloud"])
        answer = setup_plan(doc, data, access) if args[1] == "plan" else setup_apply(doc, data, access, check_key, check_machine)
    except SetupFailed as e:
        stdout.write(json.dumps({"message": str(e)}) + "\n")
        return 1
    except SettingsError as e:
        stdout.write(json.dumps({"message": f"the settings file in the data folder: {e}"}) + "\n")
        return 1
    except Exception as e:  # noqa: BLE001 - plain words only, never a stack trace that could hold a credential
        stdout.write(json.dumps({"message": f"setup failed ({e.__class__.__name__})"}) + "\n")
        return 1
    stdout.write(json.dumps(answer) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
