"""Disconnect from AWS: where the stack is in AWS, and taking this computer's sign-in away. No AWS call.

The stack holds what Connect made. It is named tidewater-s3; one made by an earlier version is named tidewater, and
someone who uploads the setup file may choose another name. Only its owner deletes it, on AWS's own page: stack_link() is the
address of that page. disconnect() takes away what save() wrote on this computer, and the computer's keys with it, so
this computer cannot sign in again even while the stack is still there. Nothing here deletes a bucket, a file or the
key in AWS.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import mark as MARK
from .. import identity as ID
from .. import kept_reads as READS
from .. import paused as PAUSED
from .. import settings as SETTINGS
from ..keep import write_whole
from . import tpl as T
from .checks import settings_in_use
from .errors import ConnectError
from .quick import BAD_REGION as BAD_REGION, region_checked
from .saved import forget_stack, keep_left, kept_level, kept_stack, left, lines
from .value import STACK, Connection, parse

ANOTHER_WAY = ("This computer signs in to AWS another way, not through a stack Tidewater made, so nothing was "
               "changed. tw-s3 setup --remove-machine-identity takes that sign-in away.")
ANOTHER_WAY_STATE = ("This computer signs in to AWS another way, not through a stack Tidewater made. "
                     "tw-s3 setup --remove-machine-identity takes that sign-in away.")
BAD_STACK = "That is not a name a stack can have."


def id_of(arn: str) -> str:
    """The last part of an ARN: the id of a trust anchor or a profile, the name of a role."""
    return arn.rsplit("/", 1)[-1]


def _saved(folder: Path, stack: str = T.OLD_STACK_NAME, joint: bool = False) -> tuple[Connection | None, bool]:
    """(the connection this computer's sign-in file names, whether there is a sign-in file at all)."""
    arns = ID.config_arns(folder)
    if arns is None:
        return None, False
    parts = arns["trust_anchor_arn"].split(":")
    account = parts[4] if len(parts) > 5 else ""
    try:
        found = parse(":".join((T.VALUE_START, T.VALUE_VERSION, account, arns["region"],
                                id_of(arns["trust_anchor_arn"]), id_of(arns["profile_arn"]), stack)), joint)
    except ConnectError:
        return None, True
    # The stack's own marks: its ARNs, and a computer whose id is the start of the profile's id (checks.fit). A
    # sign-in made by tw-s3 setup has an id of its own, and no stack to delete.
    ours = ((found.trust_anchor_arn, found.profile_arn, found.role_arn)
            == (arns["trust_anchor_arn"], arns["profile_arn"], arns["role_arn"])
            and ID.machine_id(folder) == found.computer_id)
    return (found if ours else None), True


def _at_level(settings: Any, found: Connection | None) -> Connection | None:
    if found is None:
        return None
    level, key = kept_level(settings)
    return replace(found, level=level, key=key)


def connected(settings: Any = None) -> Connection | None:
    """The connection this computer is saved with, when Connect made it; None when it is not connected, or signs in
    another way (tw-s3 setup's own machine identity)."""
    s = settings_in_use(settings)
    return _at_level(s, _saved(ID.folder_of(s), *kept_stack(s))[0])


def another_way(settings: Any = None) -> bool:
    """Whether this computer has a sign-in to AWS that Connect did not make."""
    s = settings_in_use(settings)
    found, signs_in = _saved(ID.folder_of(s), *kept_stack(s))
    return signs_in and found is None


def stack_link(region: str, stack: str) -> str:
    """AWS's page that lists the stack in that region: where its owner chooses Delete. stack: the name kept
    for this connection."""
    region = region_checked(region)
    if not isinstance(stack, str) or not STACK.fullmatch(stack):
        raise ConnectError(BAD_STACK)
    return (f"https://{region}.console.aws.amazon.com/cloudformation/home?region={region}"
            f"#/stacks?filteringText={stack}&filteringStatus=active&viewNested=true")


def _take_out(path: Path, wrote: dict[str, Any]) -> bool:
    """Take the lines save() wrote out of the settings file, each only while it still holds what save() wrote. The
    file is copied beside it first. The regions stay: they are where the buckets are."""
    from .. import setup_steps as STEPS
    data = SETTINGS.read_toml(path)
    changed = False
    for key in ("role_arn", "account_id"):
        table = STEPS._holder(data, key)
        if table is not None and table[key] == wrote[key]:
            del table[key]
            changed = True
    table = STEPS._holder(data, "kms_keys")
    if table is not None and isinstance(table["kms_keys"], dict):
        for region, arn in wrote.get("kms_keys", {}).items():
            if table["kms_keys"].get(region) == arn:
                del table["kms_keys"][region]
                changed = True
        if changed and not table["kms_keys"]:
            del table["kms_keys"]
    if not changed:
        return False
    copy = SETTINGS.backup_file(path)
    body = SETTINGS.toml_text(data).split("\n", 2)[2]
    write_whole(path, f"# Written by Disconnect from AWS. The file as it was, with its comments: {copy.name}\n{body}",
                mode=path.stat().st_mode & 0o777)
    return True


def disconnect(settings: Any = None, *, path: Any = None, aws_config: Any = None) -> dict[str, Any]:
    """Take this computer's connection away: the settings lines and the service's sign-in save() wrote, then the
    computer's sign-in file, its keys and its certificates. Nothing in AWS is touched: "link" is where the stack's
    owner deletes it. path, aws_config: as for save(). A computer that is not connected is left as it is; one that
    signs in another way is refused (ConnectError). Returns what was taken away, by name.
    Last, once the key is gone, what S3 read from AWS and keeps here goes too (kept_reads.py): "read_deleted" is False when
    some of it could not be deleted, and running this again tries once more; None when nothing was ever connected."""
    from .. import setup_steps as STEPS
    from .. import who_read as WHO_READ
    s = settings_in_use(settings)
    folder = ID.folder_of(s)
    was, signs_in = _saved(folder, *kept_stack(s))
    was = _at_level(s, was)
    out: dict[str, Any] = {"was": None, "link": "", "stack": T.STACK_NAME, "settings": None,
                           "service_sign_in": None, "removed": [], "read_deleted": None}
    if was is None:
        if signs_in:
            raise ConnectError(ANOTHER_WAY)
        PAUSED.clear(s)         # nothing to keep off any more
        if READS.ON and left(s) != []:      # disconnected before: what could not be deleted then
            out["read_deleted"] = READS.delete(s.state_dir)
        return out
    out["was"], out["link"], out["stack"] = was.to_dict(), stack_link(was.region, was.stack), was.stack
    keep_left(s, was)       # first: once the sign-in is gone nothing here knows what is in AWS (tw-s3 uninstall says it)
    used = path if path is not None else SETTINGS.settings_path()
    if used is not None and Path(used).is_file() and _take_out(Path(used), lines(was)):
        out["settings"] = str(used)
    if aws_config is None and STEPS.packaged(used):
        aws_config = STEPS.service_aws_config()
    if aws_config is not None and STEPS.remove_service_sign_in(Path(aws_config)):
        out["service_sign_in"] = str(aws_config)
    STEPS.forget_setup(s)
    if not READS.ON:
        WHO_READ.forget(s.state_dir)        # who may do what in the account is not kept without a sign-in to it
    out["removed"] = ID.remove(folder)      # last: until here a failed run can be run again
    forget_stack(s)
    MARK.forget(s, was.role_arn)
    PAUSED.clear(s)                         # after the key: a run that failed before this leaves S3 off for now
    if READS.ON:
        out["read_deleted"] = READS.delete(s.state_dir)
    return out
