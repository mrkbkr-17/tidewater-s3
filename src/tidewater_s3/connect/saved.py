"""After the tests said yes: this computer's sign-in and the settings, as tw-s3 setup writes them. No AWS call."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .. import identity as ID
from .. import mark as MARK
from .. import settings as SETTINGS
from . import tpl as T
from .checks import fit
from .level import FULL, LOOK
from .value import STACK, Connection

# The stack's own name, kept in the state folder for Disconnect from AWS (leave.py): the sign-in file has no place for it.
# Always written. Earlier versions wrote it only when it was not "tidewater", so no note means that name.
# A second line, JOINT, says that the stack holds all tools and not S3 alone. A last line says the level View: LOOK, or T.LOOK_KEY when
# the stack has the key. None: Manage.
STACK_FILE = "connect-stack"
JOINT = "joint"


def _stack_file(settings: Any) -> Path:
    return Path(settings.state_dir).expanduser() / STACK_FILE


def keep_stack(settings: Any, stack: str, joint: bool = False, level: str = FULL, key: bool = True) -> None:
    """Remember the stack's name, whichever it is, whether it holds all tools, and its level."""
    from ..keep import write_whole
    path = _stack_file(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_whole(path, "".join(line + "\n" for line in (stack, *([JOINT] if joint else []),
                                                       *([] if level == FULL else [T.LOOK_KEY if key else LOOK]))))


def _note(settings: Any) -> tuple[str, bool, str]:
    try:
        name, *more = _stack_file(settings).read_text(encoding="ascii").strip().split("\n")
    except (OSError, ValueError):  # no saved name, or one that can't be read: connected before names were always kept
        return T.OLD_STACK_NAME, False, ""
    joint = more[:1] == [JOINT]
    last = more[joint:]
    if not STACK.fullmatch(name) or last not in ([], [LOOK], [T.LOOK_KEY]):
        return T.OLD_STACK_NAME, False, ""
    return name, joint, "".join(last)


def kept_stack(settings: Any) -> tuple[str, bool]:
    """(the name save() kept, whether the stack holds all tools); the old name, tidewater, and S3's own stack when there is no
    note or the file is not one save() writes."""
    return _note(settings)[:2]


def kept_level(settings: Any) -> tuple[str, bool]:
    """(the level, whether the stack has the key), as save() kept them. Without a word about it: Manage, the only one there was."""
    last = _note(settings)[2]
    return (LOOK, last == T.LOOK_KEY) if last else (FULL, True)


def forget_stack(settings: Any) -> None:
    """Drop the kept name of the stack. No error when it cannot be deleted, as the name only names a link."""
    try:
        _stack_file(settings).unlink(missing_ok=True)
    except OSError:  # nothing kept to take away, or it can't be: the stack name only names a link
        pass


# What Disconnect from AWS leaves in AWS, by name: kept in the state folder so that apt can say it when the package goes
# (uninstall.py). No account number and no secret. apt purge deletes it with the folder.
LEFT_FILE = "left-in-aws.json"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9/._-]{0,255}")


def _left_file(settings: Any) -> Path:
    return Path(settings.state_dir).expanduser() / LEFT_FILE


def _left_entry(given: Any) -> dict[str, Any] | None:
    """An entry of the note as keep_left wrote it, or None: its names go into commands a person copies."""
    from ..change import possible_name
    if not isinstance(given, dict):
        return None
    # key is "" for a stack without one (the level View).
    shapes = {"stack": STACK, "region": ID.REGION_RE, "role": _NAME, "sign_in": _NAME, "key": re.compile(f"(?:{_NAME.pattern})?"),
              "on": re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")}
    if not all(isinstance(given.get(k), str) and shape.fullmatch(given[k]) for k, shape in shapes.items()):
        return None
    buckets = given.get("buckets")
    return {**{k: given[k] for k in shapes}, **({"joint": True} if given.get("joint") is True else {}),
            "buckets": [b for b in buckets if isinstance(b, str) and possible_name(b)] if isinstance(buckets, list) else []}


def left(settings: Any) -> list[dict[str, Any]] | None:
    """What earlier disconnects left in AWS, one entry a stack; [] when there was none, None when the note is damaged."""
    try:
        text = _left_file(settings).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, ValueError):  # there, but not readable: the caller says so
        return None
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return None
    given = doc.get("left") if isinstance(doc, dict) else None
    entries = [_left_entry(e) for e in given] if isinstance(given, list) else [None]
    return None if None in entries else entries


def keep_left(settings: Any, connection: Connection) -> None:
    """Note what the connection leaves in AWS. The buckets are the last check's."""
    from ..keep import write_whole
    from ..state import State
    path = _left_file(settings)
    result = (State(path.parent).last_check() or {}).get("result") or {}
    buckets = [b["bucket"] for b in result.get("buckets") or [] if b.get("status") != "missing"]
    before = left(settings) or []
    same = [e for e in before if (e["stack"], e["region"]) == (connection.stack, connection.region)]
    entry = {"stack": connection.stack, "region": connection.region, "role": connection.role_arn.rsplit("/", 1)[-1],
             "sign_in": connection.computer_name, "key": SETTINGS.Settings().kms_alias if connection.key else "",
             "on": time.strftime("%Y-%m-%d", time.gmtime()),
             **({"joint": True} if connection.joint else {}),
             "buckets": list(dict.fromkeys([*buckets, *(b for e in same for b in e["buckets"])]))}
    write_whole(path, json.dumps({"version": 1, "left": [*(e for e in before if e not in same), entry]}, indent=1) + "\n")


def lines(connection: Connection) -> dict[str, Any]:
    """The settings lines: the ones tw-s3 setup --machine-identity --kms gives for the same account and region. No key where the
    stack has none (the level View)."""
    return {"role_arn": connection.role_arn, "account_id": connection.account,
            **({"kms_keys": {connection.region: T.key_alias_arn(connection.account, connection.region)}} if connection.key else {})}


def save(connection: Connection, settings: Any = None, *, path: Any = None, aws_config: Any = None) -> dict[str, Any]:
    """Write this computer's sign-in file, then the service's own AWS config and the settings file, with the writer
    setup uses (setup_steps.write_machine_files). path, aws_config: the settings file and the service's AWS config;
    left out, the Debian package's when that is the install, else the settings file in use (and no service file).
    Returns what was written, by name."""
    from .. import setup_steps as STEPS
    s = SETTINGS.load_settings() if settings is None else settings
    fit(s, connection)
    folder = ID.folder_of(s)
    MARK.forget(s, connection.role_arn)      # what this stack's role allows is asked again
    keep_stack(s, connection.stack, connection.joint, connection.level, connection.key)     # before the sign-in: one without a name is taken for the old stack's
    own = ID.write_aws_config(folder, connection.region, connection.trust_anchor_arn, connection.profile_arn,
                              connection.role_arn)
    wanted = T.settings_for(connection.account, connection.region, s, connection.key)
    used = path if path is not None else SETTINGS.settings_path()
    out: dict[str, Any] = {"sign_in": str(own), "settings": None, "service_sign_in": None,
                           "lines": lines(connection)}
    if used is None:
        return out
    if aws_config is None and STEPS.packaged(used):
        aws_config = STEPS.service_aws_config()
    if aws_config is not None:
        STEPS.write_machine_files(wanted, lines(connection), Path(used), Path(aws_config))
        out["service_sign_in"] = str(aws_config)
    else:
        STEPS.add_settings(Path(used), {**lines(connection), "regions": list(wanted.regions)})
    out["settings"] = str(used)
    return out
