"""tw-s3 doctor: what this machine and the settings still need, each with its next step.

It only looks: no file is made, nothing is changed, and the one thing asked of AWS is whose account the sign-in is
for (with role_arn, through the role too); --offline leaves that out. It also runs when the settings cannot be read,
as that is one of the things it is for. A part is "ok", "missing" (commands that use AWS stop without it), "not set
up" (the tool works without it) or "not checked". Never shows a secret; an account by its last four digits only.

With the Debian package (packaged) it looks at the package's service, plug-in and settings too. The service signs in to
AWS by itself, so the person's own sign-in is only for commands they type. What only the service's user may read is said
to be so: sudo -u tidewater-s3 tw-s3 doctor looks at that.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from . import __version__
from . import account_guard as GUARD
from . import door as DOOR
from . import settings as SETTINGS
from .settings import SETTINGS_ENV, Settings, region_table
from .keep import NO_ROOM, StateFolderError, why
from .state import CLOCK_MOVED, State, is_ahead, when_text
from .trouble import clock_words

KIND = "tidewater-s3/doctor"
OK, MISSING, NOT_SET_UP, NOT_CHECKED = "ok", "missing", "not set up", "not checked"
UNIT = "tidewater-s3.service"
SHIPPED_PLUGINS, PLUGINS = Path("/usr/share/tidewater/console-plugins"), Path("/etc/tidewater/console/plugins.d")
AS_SERVICE = "sudo -u tidewater-s3 tw-s3 doctor"
REINSTALL = "sudo apt install --reinstall tidewater-s3"
AWS_CLI = "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"


@dataclass
class Part:
    """One thing looked at: how it is, in plain words, and the steps when something is to be done."""

    id: str
    what: str
    state: str
    words: str
    steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """The part for the --json answer."""
        return {"id": self.id, "what": self.what, "state": self.state, "words": self.words, "steps": self.steps}


def _cannot_write(folder: Path) -> str:
    """Why no files can be kept in the folder; "" when they can. A folder that is there gets a small file, removed again,
    as only that shows a full disk; one that is not is not made."""
    if folder.is_dir():
        try:
            State(folder).room()
        except StateFolderError as e:
            return e.why
        return ""
    for p in (folder, *folder.parents):
        if p.exists():
            return "" if p.is_dir() and os.access(p, os.W_OK | os.X_OK) else \
                "permission denied" if p.is_dir() else "part of the path is a file, not a folder"
    return "no folder on its path is there"


def _sign_in(settings: Settings, aws: Callable[[bool], Any], explain: Callable[[Exception], str],
             again: str, by_computer: bool = False) -> list[Part]:
    """The own sign-in, then the role it switches to. aws(role): the access, through the role or not.
    by_computer: with sudo it is this computer, not the person, that signs in as the role."""
    what, role_what = "AWS sign-in", "The tool's role"
    unchecked = Part("role", role_what, NOT_CHECKED, "the sign-in comes first")
    try:
        account = GUARD.signed_in(aws(False), settings)
    except GUARD.WrongAccount as e:
        return [Part("sign-in", what, MISSING, e.words + "."), unchecked]
    except Exception as e:
        words = explain(e)
        if clock_words(e):          # signing in again would not help either
            return [Part("sign-in", what, MISSING, words, [f"Set this computer's clock right, then run {again} again"]), unchecked]
        if "no network" in words:   # a sign-in there may be; signing in again would not help
            return [Part("sign-in", what, MISSING, words, [f"Check the network, then run {again} again"]), unchecked]
        return [Part("sign-in", what, MISSING, words,
                     ["aws configure sso   # the first time: makes a profile, and asks you to name it",
                      "aws sso login --profile NAME   # when you have a profile",
                      f"{again} --profile NAME"]), unchecked]
    signed = Part("sign-in", what, OK, f"signed in to the account ending {account[-4:]}")
    if not settings.role_arn:
        return [signed, Part(
            "role", role_what, NOT_SET_UP, "no role_arn in the settings, so commands use all your own sign-in may do",
            ["tw-s3 setup   # a dry run: shows the role it would make",
             "tw-s3 setup --apply   # makes it, and prints the role_arn line for your settings file"])]
    try:
        GUARD.signed_in(aws(True), settings)
    except Exception as e:
        return [signed, Part("role", role_what, MISSING, f"could not switch to the role in role_arn. {explain(e)}",
                             ["tw-s3 setup   # a dry run: shows what the role lacks"])]
    return [signed, Part("role", role_what, OK, "this computer signs in with the role in role_arn" if by_computer else
                         "your sign-in can switch to the role in role_arn")]


def _regions(settings: Settings) -> list[Part]:
    table = [r for r in region_table(settings) if r["new_buckets"]]
    no_key = [r["region"] for r in table if not r["kms_key"]]
    no_logs = [r["region"] for r in table if not r["access_log_bucket"]]
    need = " or ".join(settings.kms_sensitivities)
    return [
        Part("kms-keys", "Encryption keys", NOT_SET_UP,
             f"no KMS key named for {', '.join(no_key)}" + (f": {need} buckets cannot be made there" if need else ""),
             ["tw-s3 setup --kms   # a dry run"]) if no_key else
        Part("kms-keys", "Encryption keys", OK, "every region has a KMS key"),
        Part("log-buckets", "Access logs", NOT_SET_UP,
             f"no access-log bucket named for {', '.join(no_logs)}: new buckets there keep no access logs",
             ["tw-s3 setup --log-buckets   # a dry run"]) if no_logs else
        Part("log-buckets", "Access logs", OK, "every region has an access-log bucket"),
    ]


def _console(settings: Settings, env: Mapping[str, str]) -> Part:
    # Loaded here, not at the top: it would slow the start of every command.
    from tidewater_toolkit import console as kit_console
    folder = Path(kit_console.local_plugins_dir("", dict(env)) or kit_console.DEFAULT_PLUGINS_DIR).expanduser()
    lacks = [words for words, path in (("its token file", Path(settings.token_file).expanduser()),
                                       ("the console's plug-in file", folder / f"{settings.plugin_id}.json"))
             if not path.is_file()]
    if not lacks:
        return Part("console", "Console pages", OK, "plugged in; they show while tw-s3 serve runs")
    return Part("console", "Console pages", NOT_SET_UP,
                f"not plugged in here ({' and '.join(lacks)} not found). Only for the pages; commands work without",
                ["tw-s3 install   # a dry run", "tw-s3 install --apply   # once the free console runs"])


# ------------------------------------------------------------ the Debian package

def _systemctl() -> dict[str, str] | None:
    """How systemd has the service: {"ActiveState", "UnitFileState", ...}; None when it cannot say (a container)."""
    try:
        done = subprocess.run(["systemctl", "show", "--property=LoadState,ActiveState,UnitFileState", UNIT],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):  # no systemd here: the caller says the service's state is not known
        return None
    return dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line) if done.returncode == 0 else None


def _service() -> Part:
    what, found = "Service", _systemctl()
    if not found or "ActiveState" not in found:
        return Part("service", what, NOT_CHECKED, "systemd does not answer here", [f"systemctl status {UNIT}"])
    if found.get("LoadState") == "not-found":
        return Part("service", what, MISSING, f"{UNIT} is not there, though the package's settings are", [REINSTALL])
    on = found.get("UnitFileState") == "enabled"
    if found["ActiveState"] == "active":
        return Part("service", what, OK, "runs, and starts with this computer") if on else \
            Part("service", what, NOT_SET_UP, "runs, but does not start with this computer", [f"sudo systemctl enable {UNIT}"])
    return Part("service", what, MISSING, f"does not run ({found['ActiveState']}), so the console has no S3 pages and there "
                "is no nightly check", [f"sudo systemctl enable --now {UNIT}", f"sudo journalctl -u {UNIT} -n 50   # why it stopped"])


def _machine(settings: Settings) -> Part:
    """The sign-in the service has for itself. Whether AWS takes it is asked only as the service's own user."""
    what = "This computer's sign-in"
    if settings.role_arn:
        return Part("machine", what, OK, f"AWS is set up: the service works as the role {settings.role_arn.rsplit('/', 1)[-1]}")
    if os.path.isdir(SETTINGS.SERVICE_STATE / "aws"):        # a folder closed to this person: no
        return Part("machine", what, NOT_CHECKED, "the service has AWS files of its own, but the settings name no role", [AS_SERVICE])
    return Part("machine", what, MISSING, "S3 is not connected to AWS yet: that is done in the console, in your browser",
                ["sudo tidewater-console address   # where the console is; open it and finish the setup"])


def _own_sign_in(parts: list[Part], by_computer: bool = False) -> list[Part]:
    """A person's own sign-in on a packaged install: nothing on the pages needs it. by_computer: with sudo S3's settings don't
    either, so there a role that can't be used is this computer's trouble and stays missing."""
    out = []
    for p in parts:
        if p.id == "sign-in":
            p.what = "Your own AWS sign-in"
        if p.id == "role" and p.state == NOT_SET_UP:        # the console's setup makes it, and writes the settings
            p = Part("role", p.what, NOT_CHECKED, "the setup in the console makes it")
        elif p.state == MISSING and not (by_computer and p.id == "role"):
            p.state = NOT_SET_UP
            p.words = p.words.rstrip(".") + (". Only needed for files and tw-s3 setup. Everything else works without it." if by_computer else
                                             ". Only for tw-s3 commands you type yourself; the console works without")
        out.append(p)
    return out


def _package_console(settings: Settings) -> Part:
    what, name = "Console pages", f"{settings.plugin_id}.json"
    if not (SHIPPED_PLUGINS / name).is_file():
        return Part("console", what, MISSING, "the package's plug-in file is not there", [REINSTALL])
    try:
        (PLUGINS / name).stat()
    except PermissionError:         # the console's folder is closed to everyone else
        return Part("console", what, OK, "the package plugs them in by itself")
    except OSError:
        return Part("console", what, MISSING, "not plugged in to the console", [REINSTALL])
    return Part("console", what, OK, "plugged in by the package")


def _package_check(settings: Settings, now: datetime, own: bool) -> Part:
    every = f"the service checks every night at {settings.check_time}"
    if not own:
        return Part("check", "Nightly check", NOT_CHECKED, f"{every}; the console shows the last one", [AS_SERVICE])
    if not settings.role_arn and State(settings.state_dir).last_check() is None:
        return Part("check", "Nightly check", NOT_CHECKED, "the first one runs by itself once AWS is set up")
    found = _check(settings, now)
    if found.state != OK:
        found.steps = [f"systemctl status {UNIT}   # {every} while it runs"]
    return found


def _check(settings: Settings, now: datetime) -> Part:
    last = State(settings.state_dir).last_check()
    steps = ["tw-s3 check --save   # check now and keep the result", "tw-s3 schedule   # shows the files that run it every night"]
    if last is None:
        return Part("check", "Nightly check", NOT_SET_UP, "no check kept yet", steps)
    if last.get("error"):
        return Part("check", "Nightly check", NOT_SET_UP, f"the last one ({when_text(last['at'])}) did not finish", steps)
    if is_ahead(last["at"], now.timestamp()):
        return Part("check", "Nightly check", NOT_SET_UP, f"the last one is dated {when_text(last['at'])}, {CLOCK_MOVED}", steps)
    try:
        hours = (now - datetime.fromisoformat(str(last["at"]).replace("Z", "+00:00"))).total_seconds() / 3600
    except (TypeError, ValueError):
        hours = 0.0
    if hours > settings.stale_check_hours:
        return Part("check", "Nightly check", NOT_SET_UP,
                    f"the last one is old ({when_text(last['at'])}), so it may not run every night", steps)
    return Part("check", "Nightly check", OK, f"last ran {when_text(last['at'])}")


def examine(args: argparse.Namespace, settings: Settings | None, problem: str, aws: Callable[[bool], Any],
            explain: Callable[[Exception], str], environ: Mapping[str, str] | None = None,
            now: datetime | None = None, packaged: bool = False, service_user: bool = False,
            by_computer: bool = False) -> dict[str, Any]:
    """Every part in the order to see to them. settings: None when they cannot be read (problem says why).
    packaged: the Debian package's settings are the ones in use. service_user: this is run as its service's user.
    by_computer: run with sudo on a connected computer, where S3's settings go through the computer's own sign-in."""
    env = os.environ if environ is None else environ
    s = settings or Settings()
    again = "tw-s3 doctor"
    parts = [Part("program", "Program", OK, f"tw-s3 {__version__} on Python {platform.python_version()}")]
    parts.append(Part("path", "Command", OK, "your shell finds tw-s3") if shutil.which("tw-s3", path=env.get("PATH")) else
                 Part("path", "Command", NOT_SET_UP, "your shell does not find tw-s3 by its name",
                      [REINSTALL] if packaged else ["uv tool update-shell   # then open a new terminal"]))

    chosen = args.settings or env.get(SETTINGS_ENV)
    if settings is None:
        parts.append(Part("settings", "Settings", MISSING, problem))
    elif chosen:
        parts.append(Part("settings", "Settings", OK, f"read from {chosen}"))
    elif packaged:
        parts.append(Part("settings", "Settings", OK, f"the package's, {SETTINGS.PACKAGED}"))
    else:
        parts.append(Part("settings", "Settings", NOT_SET_UP,
                          f"no settings file named, so the defaults count (region {', '.join(s.regions)})",
                          ["Save the lines tw-s3 setup prints in a file, like tw-s3.toml",
                           f"Give it with --settings tw-s3.toml, or name it once in {SETTINGS_ENV}"]))

    if packaged:
        parts.append(_service())
        if settings is not None:
            parts.append(_machine(s))
    if args.offline:
        signs = [Part("sign-in", "AWS sign-in", NOT_CHECKED, "left out (--offline)"),
                 Part("role", "The tool's role", NOT_CHECKED, "left out (--offline)")]
    elif DOOR.is_off():
        signs = [Part("sign-in", "AWS sign-in", NOT_CHECKED, DOOR.OFF.rstrip(".")),
                 Part("role", "The tool's role", NOT_CHECKED, "S3 is off for now")]
    else:
        signs = _sign_in(s, aws, explain, again, by_computer)
    if settings is None:
        signs = [signs[0]]
    if packaged and not service_user:
        signs = _own_sign_in(signs, by_computer)
    if packaged and service_user:       # the service's own: no person signs in here, and none needs the AWS CLI
        for p in signs:
            if p.id == "sign-in" and p.state == MISSING:
                p.steps = [f"systemctl status {UNIT}", "sudo tidewater-console address   # Connect AWS is in the console's setup"]
            elif p.id == "role" and p.state == NOT_SET_UP:
                p.steps = []
    elif shutil.which("aws", path=env.get("PATH")):
        parts.append(Part("aws-cli", "AWS CLI", OK, "your shell finds aws"))
    elif signs[0].state == OK:
        parts.append(Part("aws-cli", "AWS CLI", NOT_SET_UP, "not found, but the sign-in works without it"))
    elif packaged:
        parts.append(Part("aws-cli", "AWS CLI", NOT_SET_UP, "not found; only for signing in yourself, to type tw-s3 commands",
                          [f"Install version 2: {AWS_CLI}"]))
    else:
        parts.append(Part("aws-cli", "AWS CLI", MISSING, "not found: the aws command signs you in",
                          [f"Install version 2: {AWS_CLI}"]))
    parts += signs

    if settings is None:
        parts.append(Part("rest", "Everything else", NOT_CHECKED, "the settings come first"))
    else:
        parts += _regions(s)
        folder = Path(s.state_dir).expanduser()
        bad = _cannot_write(folder)
        parts.append(Part("state", "State folder", OK, f"{folder} can be written") if not bad else
                     Part("state", "State folder", MISSING, f"{folder} cannot be written ({bad}), and undo notes go there",
                          ["Make room on that disk, or name a folder on another in the setting state_dir"]
                          if bad in (why(OSError(n, "")) for n in NO_ROOM) else
                          ["Make that folder yours, or name another in the setting state_dir"]))
        now = now or datetime.now(timezone.utc)
        parts.append(_package_console(s) if packaged else _console(s, env))
        parts.append(_package_check(s, now, service_user) if packaged else _check(s, now))

    missing = [p.id for p in parts if p.state == MISSING]
    return {"kind": KIND, "status": "missing" if missing else "ready", "missing": missing,
            "not_set_up": [p.id for p in parts if p.state == NOT_SET_UP], "parts": [p.to_dict() for p in parts]}


def text(doc: dict[str, Any]) -> str:
    """One line a part, its steps under it, then what to do first."""
    lines = ["What tw-s3 has here and what it still needs. Nothing is changed.", ""]
    for p in doc["parts"]:
        mark = p["state"].upper() if p["state"] == MISSING else p["state"]
        lines.append(f"{mark:<12} {p['what']}: {p['words']}")
        lines += [f"{'':<15}{step}" for step in p["steps"]]
    lines.append("")
    names = {p["id"]: p["what"] for p in doc["parts"]}
    if doc["missing"]:
        lines.append(f"Missing: {', '.join(names[i] for i in doc['missing'])}. Start with the first, then run "
                     "tw-s3 doctor again.")
        lines.append("Until then, this works without AWS: tw-s3 setup --offline (a preview).")
    elif DOOR.is_off():
        lines.append("Nothing is missing on this machine. AWS was not asked: S3 is off for now.")
    elif any(p["id"] == "sign-in" and p["state"] == NOT_CHECKED for p in doc["parts"]):
        lines.append("Nothing is missing on this machine. Run it without --offline to check the AWS sign-in too.")
    else:
        lines.append("Ready: nothing is missing." + (" What is not set up can wait." if doc["not_set_up"] else ""))
    return "\n".join(lines)
