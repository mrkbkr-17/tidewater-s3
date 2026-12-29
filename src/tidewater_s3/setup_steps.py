"""What setup writes on this machine for a packaged install, and how the running service goes on with it.

Connect AWS (connect/) and tw-s3 setup write the same files: the settings, and the service's own AWS config, which signs in
with this machine's key (identity.py): no IAM user, no access key. SetupSteps is the running service's side of it: it picks
up what was written, and drops its AWS access when S3 is disconnected or turned off.
"""

from __future__ import annotations

import configparser
import json
import os
import shlex
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from . import budget as BUDGET
from . import door as DOOR
from . import identity as ID
from . import settings as SETTINGS
from . import sudo_sign_in as SUDO
from .keep import write_whole
from .setup import settings_text

RECORD = "setup-steps.json"     # what the setup pages of an earlier version made (names only); nothing writes it any more


class SetupStopped(Exception):
    """Setup cannot go on: plain words for the page."""


# ------------------------------------------------------------ files on this machine

def packaged(path: Any) -> bool:
    """Whether the settings file in use is the Debian package's."""
    return SETTINGS.is_packaged(path)


def packaged_path() -> Path:
    """Where the Debian package keeps its settings file."""
    return SETTINGS.PACKAGED


def is_service_user() -> bool:
    """Whether this runs as the user the packaged service runs as (settings.is_service_user)."""
    return SETTINGS.is_service_user()


def is_own_machine(settings: Any, machine: str | None) -> bool:
    """Whether a machine id means this computer; none given does."""
    return not machine or machine == ID.machine_id(ID.folder_of(settings))


def service_aws_config(environ: Any = None) -> Path:
    """The AWS config file the packaged service reads."""
    env = os.environ if environ is None else environ
    named = env.get("AWS_CONFIG_FILE")
    if named == SUDO.made:      # the person's sign-in behind sudo, never the service's
        named = None
    return Path(named or SETTINGS.SERVICE_STATE / "aws" / "config")


# What makes a profile of AWS's files a sign-in; a region or an output format alone does not.
_SIGNS_IN = SUDO.SIGNS_IN


def _signs_in_with(path: Path, section: str) -> bool:
    found = configparser.ConfigParser(strict=False, interpolation=None, default_section="")
    try:
        found.read_string(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, configparser.Error):   # not there or not readable: no sign-in in it
        return False
    return found.has_section(section) and not _SIGNS_IN.isdisjoint(found[section])


def has_sign_in(settings: Any, aws_config: Path, profile: str | None = None, environ: Any = None) -> bool:
    """Whether a sign-in to AWS was saved for the packaged service: by Connect AWS, by tw-s3 setup, or by its owner (a
    role in the settings, the service's own AWS files, keys in its environment). Read from what is saved, so it is the
    same after a restart; AWS is not asked. The role of the cloud machine this runs on is nobody's choice and does not
    count, unless the settings or the AWS files say to use it. LocalStack and sample mode have no need of one."""
    if settings.role_arn or settings.endpoint_url or settings.sample:
        return True
    env = os.environ if environ is None else environ
    if env.get("AWS_ACCESS_KEY_ID") and env.get("AWS_SECRET_ACCESS_KEY"):
        return True
    name = profile or env.get("AWS_PROFILE") or env.get("AWS_DEFAULT_PROFILE") or "default"
    keys = Path(env.get("AWS_SHARED_CREDENTIALS_FILE") or aws_config.with_name("credentials"))
    return _signs_in_with(aws_config, name if name == "default" else f"profile {name}") or _signs_in_with(keys, name)


def _ours(text: str) -> bool:
    """A file with one profile in it that signs in through this tool's own command."""
    return text.count("\n[") + text.startswith("[") == 1 and "tidewater_s3" in text and "credential_process" in text


def computers_sign_in(environ: Any = None) -> str:
    """For root on a computer that Tidewater connected: an AWS config that signs in as this computer, as the service does; ""
    when there is none, or when somebody chose a sign-in by hand. AWS trusts this computer and not the person at it, so without
    this an administrator's commands for S3's settings would be refused. They can read the computer's key anyway."""
    env = os.environ if environ is None else environ
    service = SETTINGS._owner(str(SETTINGS.SERVICE_STATE))
    if os.geteuid() != 0 or not service or SUDO.chosen(env) or env.get("AWS_PROFILE") or env.get("AWS_DEFAULT_PROFILE"):
        return ""
    path = service_aws_config(env)
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except (OSError, UnicodeDecodeError):       # not readable: as when there is none
        return ""
    names = ID.arns_in(text) if _ours(text) else None
    if names is None:
        return ""
    try:        # made again from the names in it, never copied: root doesn't run what the service's user wrote there
        command = ID.credential_command(SETTINGS.SERVICE_STATE / ID.FOLDER_NAME, **names)
    except ID.IdentityError:
        return ""
    return SUDO.as_user(service, names["region"], shlex.split(command))


def write_service_sign_in(settings: Any, path: Path) -> None:
    """The service's own AWS config: its default sign-in is this machine's identity. A file made by hand is copied
    beside it first."""
    folder = ID.folder_of(settings)
    arns = ID.config_arns(folder)
    if arns is None:
        raise SetupStopped("This computer's sign-in file was not written. Try again.")
    text = ID.aws_config_text(folder, arns["region"], arns["trust_anchor_arn"], arns["profile_arn"], arns["role_arn"],
                              profile="default")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists():
        now = path.read_text(encoding="utf-8", errors="replace")
        if now == text:
            return
        if now.strip() and not _ours(now):
            SETTINGS.backup_file(path)
    write_whole(path, text)


def remove_service_sign_in(path: Path) -> bool:
    """Take the machine's sign-in out of the service's AWS config, when that is all there is in it."""
    try:
        if not _ours(path.read_text(encoding="utf-8")):
            return False
        path.unlink()
    except (OSError, UnicodeDecodeError):  # can't be read or removed: False, and the caller says it was not undone
        return False
    return True


def _holder(data: dict[str, Any], key: str) -> dict[str, Any] | None:
    """The table of a settings file that sets key: the file itself, or one of its group tables."""
    if key in data:
        return data
    return next((v for k, v in data.items() if isinstance(v, dict) and key in v
                 and k not in SETTINGS.Settings.__dataclass_fields__), None)


def add_settings(path: Path, values: dict[str, Any]) -> None:
    """Set values in the settings file. New settings are lines of their own and everything else, comments too, stays
    as it is. When one the file already sets must change, the file is copied beside it first and written anew."""
    text = path.read_text(encoding="utf-8")
    data = SETTINGS.read_toml(path)
    fresh: dict[str, Any] = {}
    rewrite = False
    for key, value in values.items():
        table = _holder(data, key)
        if table is None:
            fresh[key] = value
            continue
        want = {**table[key], **value} if isinstance(value, dict) and isinstance(table[key], dict) else value
        rewrite = rewrite or want != table[key]
        table[key] = want
    if not fresh and not rewrite:
        return
    wanted = {**data, **fresh}
    lines = text.split("\n")
    if not rewrite:
        at = next((i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
        added = settings_text(fresh)
        new = "\n".join([*lines[:at], "# Added by setup", *added, "", *lines[at:]]).rstrip("\n") + "\n"
        try:
            rewrite = SETTINGS._parse_toml(new) != wanted
        except (ValueError, SETTINGS.SettingsError):
            rewrite = True
    if rewrite:
        copy = SETTINGS.backup_file(path)
        body = SETTINGS.toml_text(wanted).split("\n", 2)[2]
        new = f"# Written by setup. The file as it was, with its comments: {copy.name}\n{body}"
    mode = path.stat().st_mode & 0o777
    write_whole(path, new, mode=mode)       # as the package made it, or as an administrator chose


def write_machine_files(settings: Any, lines: dict[str, Any], path: Path, aws_config: Path) -> None:
    """After the changes: the service's AWS config, then the settings file (and the regions the pages saved)."""
    write_service_sign_in(settings, aws_config)
    values = {**lines, "regions": list(settings.regions)}
    saved = SETTINGS.read_console_file(settings.state_dir)
    if "regions" in saved:
        if list(saved["regions"]) != values["regions"]:
            SETTINGS.write_console_file(settings.state_dir, {**saved, "regions": values["regions"]})
        del values["regions"]
    add_settings(path, values)


# ------------------------------------------------------------ the running service

def _service_access(old: Any, settings: Any) -> Any:
    from .aws import AwsAccess
    return AwsAccess(getattr(old, "profile", None), settings.role_arn or None,
                     **({"endpoint_url": settings.endpoint_url} if settings.endpoint_url else {}))


class SetupSteps:
    """A packaged install's setup. tool: web.BucketsTool, given the new settings and AWS access when setup is done. path: the
    settings file; aws_config: the service's AWS config. service_access is the way to AWS (tests hand in a stand-in)."""

    def __init__(self, tool: Any, path: Path, aws_config: Path,
                 service_access: Callable[[Any, Any], Any] = _service_access) -> None:
        self.tool, self.path, self.aws_config = tool, Path(path), Path(aws_config)
        self.service_access = service_access
        self._lock = threading.RLock()
        self._stage = self._read_stage()
        self.budget = BUDGET.Kept()                     # the monthly budget as last read, for this connection only
        self.on_done: Callable[[], None] = lambda: None     # the service's first check starts (nightly.Nightly.now)

    @property
    def s(self) -> Any:
        """The settings in effect now (a request keeps those it began with, and setup changes them meanwhile)."""
        return getattr(self.tool, "_settings", None) or self.tool.s

    def _read_stage(self) -> str:
        """How far the setup pages of an earlier version came on this machine; "" when they never ran."""
        try:
            doc = json.loads((Path(self.s.state_dir) / RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):  # no record, or a damaged one: as on a new machine
            return ""
        if not isinstance(doc, dict) or doc.get("version") != 1 or doc.get("stage") not in ("changes", "check", "done") \
                or SETTINGS.region_problem(doc.get("region")):
            return ""
        return doc["stage"]

    def ready(self) -> bool:
        """Whether the service has an AWS sign-in to work with, without asking AWS: setup finished, or one put there by
        hand (has_sign_in). Not after a setup of an earlier version that stopped halfway."""
        if self._stage:
            settings = self.s
            return self._stage == "done" and bool(settings.role_arn) and ID.config_arns(ID.folder_of(settings)) is not None
        return self.saved()

    def saved(self) -> bool:
        """Whether a sign-in is saved for the service, setup under way or not: without one nothing goes to AWS (door.py)."""
        return has_sign_in(self.s, self.aws_config, getattr(self.tool.aws, "profile", None))

    def _pick_up(self) -> None:
        """The running service goes on with the settings and the sign-in just written."""
        settings = SETTINGS.load_settings(self.path)
        if settings.state_dir != self.s.state_dir:
            settings = replace(settings, state_dir=self.s.state_dir)
        DOOR.open_again()       # after Disconnect from AWS: this is the next connection
        self.tool.aws = self.service_access(self.tool.aws, settings)
        self.tool.s = settings
        self.budget = BUDGET.Kept()     # last: emptied before the access changes, it could be filled by the old one again

    def drop_access(self) -> None:
        """After Turn off for now: the running service drops the AWS access it held, with the keys in it. The
        settings and what was set up stay, for Connect again."""
        with self._lock:
            self.tool.aws = self.service_access(self.tool.aws, self.s)

    def let_go(self) -> None:
        """After Disconnect from AWS: the running service drops the AWS access it held, with the keys in it, and what
        it remembers of an earlier setup, and goes on with the settings as the file has them now. The door is shut
        already (door.py), so the access put in its place sends nothing either."""
        try:
            settings = replace(SETTINGS.load_settings(self.path), state_dir=self.s.state_dir)
        except (SETTINGS.SettingsError, OSError):   # the file cannot be read: at least without the role
            settings = replace(self.s, role_arn="")
        with self._lock:
            self._stage = ""
            self.tool.aws = self.service_access(self.tool.aws, settings)
            self.tool.s = settings
            self.budget = BUDGET.Kept()
            forget = getattr(self.tool, "forget_readings", None)
            if callable(forget):
                forget()


def forget_setup(settings: Any) -> None:
    """An earlier version's record goes (this machine's sign-in was taken away)."""
    (Path(settings.state_dir) / RECORD).unlink(missing_ok=True)
