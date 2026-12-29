"""tw-s3 uninstall: what setup and install made, and how to remove each.

A list only. It never deletes, changes or reads anything in AWS, and it never deletes a file: it reads the settings
and looks whether the local files are there. Names come from the settings, so a renamed role or vault is listed by
its own name. The commands are for a person to run one at a time, in the order given (the safe order: stop the
service, unplug it, turn off what uses a role before the role, and the parts holding data last).

With the Debian package (packaged) apt removes what is on this machine, so the list has the service, what is in AWS and
the package. stays: only what stays in AWS once the package is gone, with commands that do not need it. apt shows that
when it removes the package.

A computer connected with Connect AWS has one stack in AWS that holds the role, the sign-in and the key's name, so the
list names the stack in their place. After Disconnect from AWS the names come from the note it kept (connect/saved.py).
"""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

from tidewater_toolkit.measure import and_words
from tidewater_toolkit.plan import ACCOUNT_PLACEHOLDER
from tidewater_toolkit.tags import rules_path

from . import identity as ID
from . import mark as MARK
from . import offered as OFFERED
from . import settings as SETTINGS
from . import shown as NAMES
from .change import possible_name
from .lens import LENS_ID, LENS_SID, lens_region
from .malware import ROLE as SCAN_ROLE
from .sample import sample_plugin_id
from .settings import SETTINGS_ENV, Settings, console_path
from .setup import (BACKUP_POLICIES, ORG_POLICY_NAME, POLICY_NAME, REPLICATION_POLICY_NAME,
                    log_bucket_name, machine_name, machine_sid, regions_of)
from .state import State, plural
from .tiering import INVENTORY_SID
from .image import RUNNER_POLICY

SCAN_POLICY_NAME = "UploadScanning"   # setup._plan_scan_role's inline policy
KIND = "tidewater-s3/uninstall"
PACKAGE = "tidewater-s3"
# Run as the user the packaged service runs as, with the person's own AWS sign-in passed on.
AS_THE_SERVICE = ("sudo --preserve-env=AWS_ACCESS_KEY_ID,AWS_SECRET_ACCESS_KEY,AWS_SESSION_TOKEN -u tidewater-s3 "
                  "tw-s3 setup {flags}")
MAX_NAMES = 10      # buckets named one by one
NOT_SEEN = ("Only the service's own user may read what setup and the checks noted, so this list may not have everything. "
            "See it whole with: sudo -u tidewater-s3 tw-s3 uninstall --stays-in-aws")
# apt shows plain ASCII characters only: no curly quotes in what follows.
CONNECT = "Connect AWS, in the console's setup"
LEFT = ("This computer was disconnected from AWS on {on}. That deleted nothing in AWS: what was there then is listed below. "
        "Skip what you have deleted since.")
# Which stack is S3's own, where this computer doesn't know its name.
WHICH_STACK = "Delete the stack named tidewater-s3. Your buckets and files stay."
LEFT_DAMAGED = ("This computer was connected to AWS before, but its note of what is there is damaged. Look in AWS for the stack "
                "(on the CloudFormation page), for the key it made and for your buckets: they stay until you delete them. " + WHICH_STACK)
BEGUN = ("Connecting to AWS was begun on this computer and not finished. If you uploaded the setup file to AWS, its stack may be "
         "there, on AWS's CloudFormation page. " + WHICH_STACK + " The key it made stays after that.")

UPLOADED = ("When the setup file was uploaded, AWS made a bucket to hold it, with a name that starts with cf-templates-. It stays "
            "too. Files uploaded for other stacks are in the same bucket, so look before you delete it.")
# One stack for all tools (connect/part.py): the command that deletes it is not only about S3.
JOINT = "The stack named {stack} holds all your Tidewater tools: deleting it disconnects every one."
# What a purge leaves on this computer, and what only a purge takes (the package's postrm). Words only: nothing here is deleted.
STAYS_HERE = (
    "The system user tidewater, which the console and other Tidewater packages use. Once none is left, remove it with: sudo userdel tidewater",
    "Lines about Tidewater in the system log. Some name a bucket. The system clears them as they get old.",
    f"Until a purge: the settings and the notes of past checks and changes, with your AWS account number in them. sudo apt purge "
    f"{PACKAGE} deletes them. The console's own setup note goes with sudo apt purge tidewater-console.")


@dataclass
class Part:
    """One thing setup or install made: where it is, what it is, how it came, and how to remove it."""

    id: str
    where: str            # "this machine", "AWS" or "AWS (management account)"
    what: str
    names: list[str]
    made_by: str
    steps: list[str]
    note: str = ""
    holds_data: bool = False
    found: bool | None = None   # local files only: True/False; None for AWS (never read)
    paths: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """The part as --json gives it."""
        return {"id": self.id, "where": self.where, "what": self.what, "names": self.names, "made_by": self.made_by,
                "steps": self.steps, "note": self.note, "holds_data": self.holds_data, "found": self.found,
                "paths": self.paths}


def account_of(settings: Settings, given: str | None = None) -> str:
    """The account the commands name: --account-id, else the settings' own (account_id, role_arn), else a placeholder to fill in."""
    if given or settings.account_id:
        return given or settings.account_id
    m = re.match(r"arn:aws[\w-]*:iam::(\d{12}):", settings.role_arn or "")
    return m.group(1) if m else ACCOUNT_PLACEHOLDER


def _q(value: str) -> str:
    return shlex.quote(str(value))


def _home_path(path: str | Path) -> Path:
    return Path(path).expanduser()


def _shown(path: Path) -> str:
    """A path as written for the person: ~ for the home folder."""
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def _typed(path: Path) -> str:
    """A path as a word of a command: quoted where the shell needs it, with ~/ outside the quotes, or it would not be
    the home folder."""
    text = _shown(path)
    return "~/" + _q(text[2:]) if text.startswith("~/") else text if text == "~" else _q(text)


def _any_there(paths: list[Path]) -> bool:
    return any(p.exists() for p in paths)


def _role_steps(role: str, inline: list[str] = (), attached: list[str] = ()) -> list[str]:
    steps = [f"aws iam delete-role-policy --role-name {_q(role)} --policy-name {_q(p)}" for p in inline]
    steps += [f"aws iam detach-role-policy --role-name {_q(role)} --policy-arn {_q(a)}" for a in attached]
    steps.append(f"aws iam list-attached-role-policies --role-name {_q(role)}   # reads only: detach any others first")
    steps.append(f"aws iam delete-role --role-name {_q(role)}")
    return steps


def _state(settings: Settings) -> Path:
    """The state folder in use. On a packaged install only the service's own user reads the service's: another person may
    not, and root would follow a link that user put in it (settings.own_state)."""
    return Path(settings.state_dir).expanduser()


def _sees_all(settings: Settings) -> bool:
    """Whether the packaged service's own notes are the ones read, so that nothing found means nothing made."""
    return SETTINGS.PEOPLE not in _state(settings).parents


def _log_bucket_steps(settings: Settings, name: str, region: str = "", unless: str = "") -> list[str]:
    """Look whose a log bucket is, empty it, delete it. region: named only for a bucket setup gave its name; one named in the
    settings may be somewhere else. unless: a note behind the two commands that delete."""
    where = f" --region {_q(region)}" if region else ""
    return [f"aws s3api get-bucket-tagging --bucket {_q(name)}   # reads only: ManagedBy = {' or '.join(MARK.setup_marks(settings))}?",
            f"aws s3 rm {_q('s3://' + name)} --recursive{unless}",
            f"aws s3api delete-bucket --bucket {_q(name)}{where}{unless}"]


def _machine_part(settings: Settings, stays: bool) -> Part:
    """This computer's own sign-in: its trust statement on the role, its Roles Anywhere profile and trust anchor. Their
    IDs are in files only the service's user may read."""
    from .connect.leave import id_of        # here: connect is slow to load, and most commands never need it
    folder = _state(settings) / ID.FOLDER_NAME
    arns, own = ID.config_arns(folder), ID.machine_id(folder)
    if arns and not (ID.REGION_RE.fullmatch(arns["region"]) and all(
            ID.ARN_RE.fullmatch(arns[k]) for k in ("profile_arn", "trust_anchor_arn"))):
        arns = None         # damaged: these go into commands to copy
    name = machine_name(settings, own or "ID")
    region = arns["region"] if arns else settings.default_region
    profile = id_of(arns["profile_arn"]) if arns else "PROFILE-ID"
    anchor = id_of(arns["trust_anchor_arn"]) if arns else "ANCHOR-ID"
    role = _q(settings.role_name)
    at = f"--region {_q(region)}"
    by_hand = [
        *([] if arns else [
            f"aws rolesanywhere list-profiles {at}   # reads only: the profileId of {name}",
            f"aws rolesanywhere list-trust-anchors {at}   # reads only: the trustAnchorId of {name}"]),
        f"aws iam get-role --role-name {role} --query Role.AssumeRolePolicyDocument > trust.json   # reads only",
        f"vi trust.json   # take out only the statement {machine_sid(own or 'ID')}",
        f"aws iam update-assume-role-policy --role-name {role} --policy-document file://trust.json",
        f"aws rolesanywhere delete-profile --profile-id {_q(profile)} {at}",
        f"aws rolesanywhere delete-trust-anchor --trust-anchor-id {_q(anchor)} {at}"]
    if stays:
        steps = by_hand
    else:
        steps = [AS_THE_SERVICE.format(flags="--remove-machine-identity") + "   # shows what goes",
                 AS_THE_SERVICE.format(flags="--remove-machine-identity --apply") + "   # takes all three away",
                 "tw-s3 uninstall --stays-in-aws   # the same by hand, as aws commands that work without the package"]
    return Part(
        "machine", "AWS", ("this computer's own sign-in. It has three parts in AWS: a line that lets it use the role (a "
                           "statement in the role's trust), a profile and a trust anchor"),
        [f"statement {machine_sid(own or 'ID')}", f"profile {name}", f"trust anchor {name}"],
        "the setup in the console, or tw-s3 setup --machine-identity", steps,
        note="Free. Until it is gone, whoever has this computer's key can sign in as the role, and apt remove leaves that key on "
             "this computer (apt purge deletes it). Other computers' own entries have other names: leave them."
             + ("" if _sees_all(settings) else " If Connect AWS in the console made it, it is in a stack, with the role: use AWS's "
                "CloudFormation page instead of these commands. " + WHICH_STACK)
             + ("" if own else " ID is the end of this computer's name in AWS. While tw-s3 is still here, "
                                  "sudo -u tidewater-s3 tw-s3 uninstall shows it."))


@dataclass
class _Connect:
    """What Connect AWS made, as this computer knows it. now: the connection it is saved with; left: what earlier
    disconnects noted; about: the sentence that says so."""

    now: dict[str, Any] | None = None
    left: list[dict[str, Any]] = field(default_factory=list)
    about: str = ""

    @property
    def stacks(self) -> list[dict[str, Any]]:
        """Each stack once: the one in use, then the ones left."""
        here = [self.now] if self.now else []
        return here + [e for e in self.left if not self.now or not _same_stack(e, self.now)]


def _same_stack(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (a["stack"], a["region"]) == (b["stack"], b["region"])


def _connect(settings: Settings) -> _Connect:
    from . import connect as CONNECT_AWS
    from .connect import saved as SAVED
    from .connect.leave import id_of
    own = replace(settings, state_dir=str(_state(settings)))
    found, noted = CONNECT_AWS.connected(own), SAVED.left(own)
    now = {"stack": found.stack, "region": found.region, "role": id_of(found.role_arn),
           "sign_in": found.computer_name, "key": Settings().kms_alias if found.key else "", **({"joint": True} if found.joint else {})} if found else None
    if noted is None:
        return _Connect(now, about=LEFT_DAMAGED)
    folder = _state(settings) / ID.FOLDER_NAME
    signs_in = (folder / ID.AWS_CONFIG).is_file()
    about = ""
    if noted and not now:
        about = LEFT.format(on=max(e["on"] for e in noted))
    elif not signs_in and not settings.role_arn and (folder / ID.CA_CERT).is_file():
        about = BEGUN
    return _Connect(now, noted, about)


def _stack_part(made: _Connect, checked: list[str]) -> Part:
    from .connect.tpl import PROFILE_NAME
    names, steps, notes = [], [], []
    for e in made.stacks:
        names += [f"stack {e['stack']} ({e['region']})", f"role {e['role']}", f"profile {PROFILE_NAME}",
                  f"trust anchor {e['sign_in']}", *([e["key"]] if e["key"] else [])]
        steps.append(f"aws cloudformation delete-stack --stack-name {_q(e['stack'])} --region {_q(e['region'])}"
                     + ("   # disconnects all your Tidewater tools, not only S3" if e.get("joint") else ""))
        if e.get("joint"):
            notes.append(JOINT.format(stack=e["stack"]))
        notes.append(f"On AWS's own page: CloudFormation, region {e['region']}, the stack named {e['stack']}, Delete.")
    if made.now:
        notes.append("Until it is gone, whoever has this computer's key can sign in as the role, and apt remove leaves that "
                     "key on this computer (apt purge deletes it).")
        for e in made.left:
            others = [b for b in e["buckets"] if b not in checked]
            notes.append(f"This computer was disconnected from a stack named {e['stack']} in {e['region']} on {e['on']}: if "
                         "that was in another AWS account, what it made is still there unless you deleted it."
                         + (f" Its buckets then: {and_words(others, most=MAX_NAMES, commas_only=True)}."
                            if others else ""))
    notes.append("Any other computer that uses the role is cut off too.")
    notes.append(UPLOADED)
    many = len(made.stacks) > 1
    what = ("the stacks " + " and ".join(dict.fromkeys(e["stack"] for e in made.stacks)) if many
            else f"the stack named {made.stacks[0]['stack']}")
    return Part("stack", "AWS", f"{what}: the role" + (", this computer's own sign-in and the key's name" if any(e["key"] for e in made.stacks)
                                                    else " and this computer's own sign-in"), list(dict.fromkeys(names)),
                CONNECT, steps, note="Free. " + " ".join(notes))


def _stack_key_part(made: _Connect) -> Part:
    """The keys the stacks made: none for one at the level View."""
    with_key = [e for e in made.stacks if e["key"]]
    regions = list(dict.fromkeys(e["region"] for e in with_key))
    steps = [step for r in regions for step in (
        f"aws resourcegroupstaggingapi get-resources --resource-type-filters kms:key --tag-filters "
        f"Key=ManagedBy,Values={_q(','.join(MARK.setup_marks(Settings())))} --region {_q(r)}   # reads only: the key's ARN",
        f"aws kms schedule-key-deletion --key-id KEY-ARN --pending-window-in-days 30 --region {_q(r)}")]
    return Part("kms-keys", "AWS", "the key for buckets marked confidential or restricted",
                [f"{with_key[0]['key']} ({r})" for r in regions], CONNECT, steps,
                note="About $1 a month. Deleting the stack takes this name away and leaves the key, so files locked with it can "
                     "still be read. Files locked with a key can never be read again once the key is deleted: only for a key no "
                     "bucket or backup uses. AWS waits 30 days; aws kms cancel-key-deletion undoes it until then.",
                holds_data=True)


def _checked(settings: Settings) -> list[str]:
    """The buckets the last check found."""
    result = (State(_state(settings)).last_check() or {}).get("result") or {}
    return [b["bucket"] for b in result.get("buckets") or [] if b.get("status") != "missing" and possible_name(b["bucket"])]


def _bucket_part(settings: Settings, stays: bool, noted: list[str] = ()) -> Part:
    """noted: the buckets a disconnect noted, when nothing here can look any more."""
    names = list(dict.fromkeys([*_checked(settings), *noted]))
    shown = names[:MAX_NAMES] or ["NAME"]
    more = [f"and {len(names) - MAX_NAMES} more"] if len(names) > MAX_NAMES else []
    steps = [step for n in shown for step in (
        [f"aws s3 rb {_q('s3://' + n)}   # only an empty bucket goes, earlier versions counted too"] if stays else
        [f"tw-s3 empty {_q(n)}   # shows what would be deleted for good", f"tw-s3 delete {_q(n)}   # once it is empty"])]
    return Part("buckets", "AWS", "your buckets and the files in them",
                [*names[:MAX_NAMES], *more] or ["every bucket you made with tw-s3"], "you, with tw-s3 or in the console",
                steps, note="They are yours: keep them unless you want the files gone. AWS charges for them as long as "
                "they are there." + (f" As the last check found them ({plural(len(names), 'bucket')})." if names else ""),
                holds_data=True)


def _begun(settings: Settings) -> dict[str, Any]:
    """The note of a console setup that stopped partway: made (in its own words), region, account and choices; {} for none."""
    from .setup_steps import RECORD
    try:
        doc = json.loads((_state(settings) / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # no record, or a damaged one: nothing is known to undo, which the caller says
        return {}
    if not isinstance(doc, dict) or doc.get("stage") == "done" or not isinstance(doc.get("made"), list):
        return {}
    made = [NAMES.visible(m) for m in doc["made"] if isinstance(m, str)]
    region, account, choices = doc.get("region"), doc.get("account"), doc.get("choices")
    return {"made": made, "choices": choices if isinstance(choices, dict) else {},
            "region": region if isinstance(region, str) and ID.REGION_RE.fullmatch(region) else "",
            "account": account if isinstance(account, str) and re.fullmatch(r"[0-9]{12}", account) else ""} if made else {}


# Roles tw-s3 setup makes when asked: what to do about each once the tool is gone.
STAYS_NOTES = {
    "scan-role": "GuardDuty's scanning plans use this role, and cost money, until they are deleted: delete those first.",
    "replication-role": "A bucket still copying with this role goes on copying until its replication rule or the role is gone.",
    "backups": "Holds your backups, and backup plans still using the role go on making them: delete those plans first. AWS "
               "deletes a vault only once it is empty. Keep it if unsure.",
    "org-role": "Free. Signed in to the organization's management account."}


def _without_the_tool(part: Part, settings: Settings) -> Part:
    """A part as it is removed once tw-s3 is gone."""
    steps = [s for s in part.steps if not s.startswith("tw-s3 ")]
    for r in reversed(regions_of(settings)):
        at = f"--region {_q(r)}"
        if part.id == "scan-role":
            steps[:0] = [f"aws guardduty list-malware-protection-plans {at}   # reads only: the plans' IDs",
                         f"aws guardduty delete-malware-protection-plan --malware-protection-plan-id PLAN-ID {at}   # each that uses the role"]
        elif part.id == "backups":
            steps[:0] = [f"aws backup list-backup-plans {at}   # reads only: the plans still making backups"]
    return replace(part, steps=steps, note=STAYS_NOTES[part.id])


def _with_the_stack(parts: list[Part], made: _Connect, settings: Settings) -> list[Part]:
    """The parts, with the stack and its key in the place of the ones the stack holds. The role and the sign-in tw-s3
    setup made stay in the list when this computer has those too."""
    if not made.stacks:
        return parts
    ours = [_stack_part(made, _checked(settings)), *([_stack_key_part(made)] if any(e["key"] for e in made.stacks) else [])]
    others = [r for r in settings.kms_keys if r not in {e["region"] for e in made.stacks if e["key"]}]
    keys = [replace(_key_part(settings, others), id="other-kms-keys")] if others else []
    gone = {"kms-keys", *(("machine", "role") if made.now or not settings.role_arn else ())}
    at = next((n for n, p in enumerate(parts) if p.id in ("role", "kms-keys")), len(parts))
    keep = [[p for p in some if p.id not in gone] for some in (parts[:at], parts[at:])]
    return [*keep[0], *ours, *keys, *keep[1]]


def _on_package(parts: list[Part], settings: Settings, stays: bool, begun: dict[str, Any], made: _Connect) -> list[Part]:
    """The list of a packaged install, from the list of every part. begun: a setup that stopped partway (_begun); its
    parts are not in the settings yet. made: what Connect AWS made."""
    by_id = {p.id: p for p in parts}
    noted = [] if made.now else [b for e in made.left for b in e["buckets"]]
    if stays:
        by_id["role"] = replace(by_id["role"], note="Free. Last of the sign-in: no computer can use tw-s3 with it afterwards.")
        logs = bool(settings.access_log_buckets) or begun.get("choices", {}).get("access_logs") == "yes"
        asked = {"scan-role": settings.scan_buckets, "org-role": settings.org_role_arn,
                 "replication-role": settings.replication_role_arn, "backups": settings.backup_role_arn}
        there = {"role": bool(settings.role_arn or begun),
                 "kms-keys": bool(settings.kms_keys) or begun.get("choices", {}).get("confidential") == "yes",
                 "log-buckets": logs, "storage-lens": logs and settings.storage_lens_report}
        kept = [_without_the_tool(by_id[i], settings) for i, is_there in asked.items() if is_there] + [
            by_id[i] for i, is_there in there.items() if is_there]
        known = (_state(settings) / ID.FOLDER_NAME / ID.AWS_CONFIG).is_file()
        if not (kept or known or made.stacks):
            return []
        return _with_the_stack([_bucket_part(settings, True, noted), _machine_part(settings, True), *kept], made, settings)
    service = Part("service", "this machine", "the service, which also runs the nightly check", [f"{PACKAGE}.service"],
                   f"sudo apt install {PACKAGE}", [f"sudo systemctl disable --now {PACKAGE}.service"],
                   note="Stop it first, so nothing uses the role while you remove it.")
    people = SETTINGS.PEOPLE
    package = Part("program", "this machine", "the package: the program, its settings, its notes and this computer's key",
                   [PACKAGE], f"sudo apt install {PACKAGE}",
                   [f"sudo apt remove {PACKAGE}   # keeps the settings, the notes and the key, for installing it again",
                    f"sudo apt purge {PACKAGE}   # also deletes {SETTINGS.PACKAGED.parent}, {SETTINGS.SERVICE_STATE.parent} "
                    f"and {people}"],
                   note="Last: the steps above use tw-s3. Neither deletes anything in AWS. The console stays until you "
                        "remove tidewater-console.", holds_data=True)
    gone = {"service", "console", "runner-user", "settings", "state", "tag-rules", "program"}
    signs_in = made.now or not made.left or settings.role_arn       # else tw-s3 can empty and delete nothing there
    return [service, *_with_the_stack([_bucket_part(settings, not signs_in, noted), _machine_part(settings, False),
                                       *(p for p in parts if p.id not in gone)], made, settings), package]


def _key_part(settings: Settings, regions: list[str]) -> Part:
    """The keys tw-s3 setup made, and the ones of your own the settings name, in these regions."""
    alias = settings.kms_alias
    key_steps, key_names = [], []
    for r in regions:
        given = settings.kms_keys.get(r) or ""
        # Setup's own key is the alias; setup prints it as the alias ARN, so once that line is in the settings the
        # key is still setup's and its alias must go too, or the next setup finds the alias on a key being deleted
        # (round-trip test).
        if not given or given == alias or given.endswith(":" + alias):
            key_names.append(f"{alias} ({r})")
            key_steps.append(f"aws kms describe-key --key-id {_q(alias)} --region {_q(r)}   # reads only: its KeyId")
            key_steps.append(f"aws kms schedule-key-deletion --key-id KEY-ID --pending-window-in-days 30 --region {_q(r)}")
            key_steps.append(f"aws kms delete-alias --alias-name {_q(alias)} --region {_q(r)}")
        else:   # a key of your own, named in kms_keys: setup did not make it, so it is never deleted here
            key_names.append(f"{given} ({r}, yours: kept)")
            key_steps.append(f"aws kms describe-key --key-id {_q(given)} --region {_q(r)}   # reads only: kms_keys names "
                             "this key; setup did not make it: keep it")
    return Part(
        "kms-keys", "AWS", "the encryption key in each region (KMS)", key_names, "tw-s3 setup --kms",
        key_steps,
        note="A bucket set up by an earlier version may name the key by its alias: repair it on its page before the alias goes, "
             "or new uploads to it fail. Once a key is deleted, nothing encrypted with it can ever be read again. Delete only a key "
             "that no bucket, backup or log uses. AWS waits 30 days first. Until then, aws kms cancel-key-deletion stops "
             "it. A key of your own, named in kms_keys, is never deleted here.",
        holds_data=True)


def plan_uninstall(settings: Settings, account_id: str | None = None, settings_file: str | None = None,
                   environ: Mapping[str, str] | None = None, packaged: bool = False, stays: bool = False) -> dict[str, Any]:
    """Every part, in the order to remove them. Reads no AWS; looks only whether local files are there."""
    env = dict(os.environ if environ is None else environ)
    begun = _begun(settings) if packaged and stays else {}
    if begun.get("region"):         # the settings do not have it before setup is done
        settings = replace(settings, regions=(begun["region"], *(r for r in settings.regions if r != begun["region"])))
    account = account_of(settings, account_id or begun.get("account") or None)
    regions = regions_of(settings)
    pid = settings.plugin_id
    parts: list[Part] = []

    # ---------------------------------------------------------------- this machine: stop the service first
    units = Path.home() / ".config" / "systemd" / "user"
    unit_files = [units / f"{pid}-serve.service", units / f"{pid}-check.service", units / f"{pid}-check.timer"]
    parts.append(Part(
        "service", "this machine", "the service and the nightly check (systemd user units)",
        [f.name for f in unit_files], "tw-s3 install --dir (and tw-s3 schedule), installed by you",
        [f"systemctl --user disable --now {pid}-serve.service",
         f"systemctl --user disable --now {pid}-check.timer",
         *[f"rm -f {_typed(f)}" for f in unit_files],
         "systemctl --user daemon-reload",
         "crontab -e   # only if you used tw-s3 schedule --kind cron: delete the line that runs tw-s3 check"],
        note="Stop these first, so nothing uses the role while you remove it.",
        found=_any_there(unit_files), paths=[_shown(f) for f in unit_files]))

    # Loaded here, not at the top: it would slow the start of every command.
    from tidewater_toolkit import console as kit_console
    plugins = Path(kit_console.local_plugins_dir("", env) or kit_console.DEFAULT_PLUGINS_DIR).expanduser()
    ids = list(dict.fromkeys([pid, sample_plugin_id(settings)]))
    console_files = [plugins / f"{i}.json" for i in ids] + [
        plugins / kit_console.TOKENS_FOLDER / f"{i}.token" for i in ids]
    token = _home_path(settings.token_file)
    if token not in console_files:
        console_files.append(token)
    parts.append(Part(
        "console", "this machine", "the console plug-in files and the shared token",
        ids, "tw-s3 install --apply (and install --sample for the sample's id)",
        [f"rm -f {_typed(f)}" for f in console_files],
        note="The console drops the Amazon S3 menu when it next reads its plug-ins folder (or restart it). "
             "The token is a secret: delete it, never print it.",
        found=_any_there(console_files), paths=[_shown(f) for f in console_files]))

    # ---------------------------------------------------------------- AWS: account-wide switches
    lens = lens_region(settings)
    parts.append(Part(
        "storage-lens", "AWS", "S3 Storage Lens's free daily report", [LENS_ID],
        "tw-s3 setup --log-buckets (setting storage_lens_report, on by default)",
        [f"aws s3control delete-storage-lens-configuration --config-id {LENS_ID} --account-id {_q(account)} "
         f"--region {_q(lens)}"],
        note="Free. Reports already written stay in the log bucket until it is removed."))
    if settings.cost_tags:
        tags = " ".join(f"TagKey={_q(k)},Status=Inactive" for k in settings.cost_tags)
        parts.append(Part(
            "cost-tags", "AWS", "cost allocation tags in billing", list(settings.cost_tags),
            "tw-s3 setup --cost-tags",
            [f"aws ce update-cost-allocation-tags-status --cost-allocation-tags-status {tags}"],
            note="Optional: other tools and your bills may use these tags. Bills already split stay split."))
    parts.append(Part(
        "public-access-block", "AWS", "the account's switch that keeps the public out (Block Public Access)", ["all four switches"],
        "tw-s3 setup --block-public-access",
        [f"aws s3control get-public-access-block --account-id {_q(account)}   # reads only: is it on?",
         f"aws s3control delete-public-access-block --account-id {_q(account)}"],
        note="Best left on: it is a safety switch, not part of the tool, and turning it off can make buckets "
             "public again."))

    # ---------------------------------------------------------------- AWS: roles that act on buckets
    if settings.scan_buckets:
        parts.append(Part(
            "scan-role", "AWS", "the role for checking new files for malware (GuardDuty, AWS's scanner)", [SCAN_ROLE],
            "tw-s3 setup (when the setting scan_buckets names buckets)",
            [*[f"tw-s3 scan {_q(b)} off   # while the tool's role is still there" for b in settings.scan_buckets],
             *_role_steps(SCAN_ROLE, [SCAN_POLICY_NAME])],
            note="Turn scanning off on each bucket first. If you do not, GuardDuty's plans go on using the role."))
    parts.append(Part(
        "replication-role", "AWS", "the replication role S3 copies objects with", [settings.replication_role_name],
        "tw-s3 setup --replication",
        ["tw-s3 replicate NAME off   # for each bucket that copies, while the tool's role is still there",
         *_role_steps(settings.replication_role_name, [REPLICATION_POLICY_NAME])],
        note="A bucket still copying with this role stops copying when it goes."))
    vaults = [f"{settings.backup_vault} ({r})" for r in regions]
    parts.append(Part(
        "backups", "AWS", "the backup vault in each region and the backup role",
        [*vaults, settings.backup_role_name], "tw-s3 setup --backups",
        ["tw-s3 backup NAME off   # for each backed-up bucket, while the tool's role is still there",
         *[f"aws backup list-recovery-points-by-backup-vault --backup-vault-name {_q(settings.backup_vault)} "
           f"--region {_q(r)}   # reads only: the backups it holds" for r in regions],
         *[f"aws backup delete-backup-vault --backup-vault-name {_q(settings.backup_vault)} --region {_q(r)}"
           for r in regions],
         *_role_steps(settings.backup_role_name, attached=list(BACKUP_POLICIES))],
        note="Holds your backups. AWS deletes a vault only once it is empty, so removing it means deleting every "
             "backup in it first (aws backup delete-recovery-point, one by one). Keep it if unsure.",
        holds_data=True))
    parts.append(Part(
        "runner-user", "AWS", "the tool's own user in AWS and its access key (container image only)",
        [settings.runner_user_name], "the console's Install button (tw-s3-image setup apply)",
        [f"aws iam list-access-keys --user-name {_q(settings.runner_user_name)}   # reads only: its key id",
         f"aws iam delete-access-key --user-name {_q(settings.runner_user_name)} --access-key-id KEY-ID",
         f"aws iam delete-user-policy --user-name {_q(settings.runner_user_name)} --policy-name {RUNNER_POLICY}",
         f"aws iam delete-user --user-name {_q(settings.runner_user_name)}"],
        note="Only if you installed from the console's Install button. Also delete the image's data folder "
             "(its saved key is there)."))
    parts.append(Part(
        "role", "AWS", "the tool's role, the one every command works as", [settings.role_name],
        "tw-s3 setup",
        _role_steps(settings.role_name, [POLICY_NAME]),
        note="Remove it after the steps above that still use tw-s3. Then take role_arn out of the settings."))
    parts.append(Part(
        "org-role", "AWS (management account)", "the read-only role that lists the organization's accounts",
        [settings.org_role_name], "tw-s3 setup --org-role, in the management account",
        _role_steps(settings.org_role_name, [ORG_POLICY_NAME]),
        note="Signed in to the organization's management account. Also take org_role_arn and org_accounts_from "
             "out of the settings."))

    # ---------------------------------------------------------------- AWS: parts holding data, last
    parts.append(_key_part(settings, regions))
    logs, log_steps, named = [], [], []
    for r in regions:
        if r in settings.access_log_buckets:
            named.append(settings.access_log_buckets[r])
            continue
        name = log_bucket_name(settings, account, r)
        logs.append(name)
        log_steps += _log_bucket_steps(settings, name, r)
    for name in named:
        log_steps += _log_bucket_steps(settings, name, unless="   # only if setup made it")
    parts.append(Part(
        "log-buckets", "AWS", "the access-log bucket in each region", logs + named, "tw-s3 setup --log-buckets",
        log_steps,
        note="It holds the access logs, the lists of files (inventory) and S3's daily reports (Storage Lens). Your "
             "buckets keep sending logs to it, so the nightly check says logging is broken once it is gone. If setup "
             f"did not make this bucket, keep it. Setup only added two rules to its policy, {INVENTORY_SID} and "
             f"{LENS_SID}; remove those.",
        holds_data=True))

    # ---------------------------------------------------------------- this machine: settings, data, the program
    chosen = settings_file or env.get(SETTINGS_ENV) or ""
    saved = console_path(settings.state_dir)
    setting_paths = ([_home_path(chosen)] if chosen else []) + [saved]
    parts.append(Part(
        "settings", "this machine", "the settings file and the values saved from the console",
        [_shown(p) for p in setting_paths], "you (settings file); the console's Settings > S3 (saved values)",
        [f"vi {_typed(_home_path(chosen))}   # take out role_arn, kms_keys, access_log_buckets and the other lines "
         "setup printed, or delete the file" if chosen else
         "vi SETTINGS-FILE   # the file you pass with --settings: take out the lines setup printed, or delete it",
         f"rm -f {_typed(saved)}"],
        found=_any_there(setting_paths), paths=[_shown(p) for p in setting_paths]))
    state = _home_path(settings.state_dir)
    parts.append(Part(
        "state", "this machine", "the state folder (last checks, kept daily history, owner list)",
        [_shown(state)], "tw-s3 check --save and tw-s3 serve",
        [f"rm -r {_typed(state)}"],
        note="The kept history (months of sizes and costs) cannot be read again from AWS. Copy it first if unsure.",
        holds_data=True, found=state.exists(), paths=[_shown(state)]))
    rules = rules_path(settings.tag_rules_file or None, env)
    parts.append(Part(
        "tag-rules", "this machine", "the shared tag rules file", [_shown(rules)],
        "tw-s3 install --apply, when it was the first Tidewater tool on this machine",
        [f"rm -f {_typed(rules)}   # only if no other Tidewater tool is left"],
        note="Shared by every Tidewater tool: keep it while another one is installed.",
        found=rules.exists(), paths=[_shown(rules)]))
    parts.append(Part(
        "program", "this machine", "the tw-s3 program", ["tidewater-s3"], "uv tool install",
        ["uv tool uninstall tidewater-s3"],
        note="Last: the steps above use tw-s3."))

    about, scans = "", OFFERED.scans(settings)
    if packaged:
        made = _connect(settings)
        scans = scans and (bool(settings.scan_buckets) or not made.stacks)     # after a disconnect too
        about, parts = made.about, _on_package(parts, settings, stays, begun, made)
    elif stays:
        parts = [p for p in parts if p.where != "this machine"]
    extra = {"stays": True, "half_made": begun.get("made", []),
             **({} if not packaged or _sees_all(settings) else {"may_be_missing": NOT_SEEN})} if stays else {}
    extra = {**extra, **({"about": about} if about else {}), **({"stays_here": list(STAYS_HERE)} if packaged else {})}
    return {"kind": KIND, "status": "listed", "removes_nothing": True, **extra, "account_id": account,
            "regions": regions, "parts": [p.to_dict() for p in parts],
            "not_listed": "Your buckets stay, with what tw-s3 made on them: access you gave, access points, notifications, "
                          f"backup plans{', scanning' if scans else ''} and table buckets. They are yours. To turn one off or "
                          "delete it, use its own tw-s3 command while the role is still there."}


def _here_lines(doc: dict[str, Any]) -> list[str]:
    """What stays on this computer: last, so a list too long for apt's screen loses this and not what is in AWS."""
    said = doc.get("stays_here")
    return ["This stays on this computer:", "", *(f"- {s}" for s in said)] if said else []


def stays_text(doc: dict[str, Any]) -> str:
    """What stays in AWS, and on this computer with the package, short enough to end what apt prints."""
    lines = ["Tidewater S3: removing it from this computer deletes nothing in AWS.", ""]
    if doc["half_made"]:
        lines += [f"The AWS setup stopped partway. It had made: {', '.join(doc['half_made'])}.", ""]
        lines += ["Not every part below may be there: a command for one that is not fails and changes nothing.", ""]
    lines += [said for key in ("may_be_missing", "about") if doc.get(key) for said in (doc[key], "")]
    if not doc["parts"]:
        if len(lines) == 2:     # nothing above says otherwise
            lines += ["As far as this computer knows, nothing was made there: AWS was never set up here.", ""]
        return "\n".join([*lines, *_here_lines(doc)]).rstrip()
    lines += ["This stays in your AWS account until you delete it. The commands need AWS's command-line tool (the AWS "
              "CLI) and a sign-in that may change permissions (IAM). Run them one at a time.", ""]
    lines += _part_lines(doc["parts"])
    return "\n".join([*lines, *_here_lines(doc)]).rstrip()


def uninstall_text(doc: dict[str, Any]) -> str:
    """The list as the terminal prints it: every part in the order to remove it, each with its commands."""
    if doc.get("stays"):
        return stays_text(doc)
    lines = ["What setup and install made, and how to remove each. This removes nothing: run the commands "
             "yourself, one at a time, in this order. Nothing was read from AWS.",
             ""]
    if doc["account_id"] == ACCOUNT_PLACEHOLDER:
        lines += [f"Fill in {ACCOUNT_PLACEHOLDER} (role_arn is not set; or give --account-id).", ""]
    if doc.get("about"):
        lines += [doc["about"], ""]
    lines += ["Before you start: " + doc["not_listed"], ""]
    return "\n".join([*lines, *_part_lines(doc["parts"]), *_here_lines(doc)]).rstrip()


def _part_lines(parts: list[dict[str, Any]]) -> list[str]:
    lines = []
    for n, p in enumerate(parts, 1):
        found = "" if p["found"] is None else (" (found here)" if p["found"] else " (not found here)")
        data = "  HOLDS DATA" if p["holds_data"] else ""
        lines.append(f"{n}. {p['what']} [{p['where']}]{found}{data}")
        lines.append(f"   {', '.join(p['names'])}; made by {p['made_by']}")
        if p["note"]:
            lines.append(f"   {p['note']}")
        lines += [f"     {s}" for s in p["steps"]]
        lines.append("")
    return lines
