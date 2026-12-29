"""`sudo tw-s3 ...` signs in to AWS with the sign-in of the person who typed sudo.

An installed S3's settings are closed to the computer's other users, so its command runs as root, and root's home has no
AWS sign-in. The person's own files (~/.aws) must not simply be read as root: a config file can name a program to run,
a link in it can point at a file only root may read, and a renewed sign-in would be saved as root's, unreadable for the
person afterwards.

So root never opens them. A second process gives up root for good, becomes that person, and only then looks. It does two things:

  profiles   names the person's profiles, their regions, and which of them sign in
  keys       signs in with one profile, whatever kind it is, and prints its keys for the AWS SDK

Root gets an AWS config that lives in memory only, where each of those profiles signs in through "keys". So the SDK asks
again by itself when the keys run out, and --profile and AWS_PROFILE work as they always do.

A third thing, run, is for the sign-in of a service on this computer: it becomes the service's user and runs the command
that signs the service in, so root runs no program that user could have changed, and what the command renews stays that user's.

Nothing here knows S3: it can move to the toolkit as it is when a second tool needs it.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from typing import Any, Mapping, MutableMapping, Sequence

if os.name != "nt":
    import pwd      # Windows has no such list of users, and no sudo to come from

# Someone who gives one of these chose the sign-in: it stays. AWS_PROFILE is not here: it names one of the person's own.
CHOSEN = ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "AWS_ACCESS_KEY_ID", "AWS_WEB_IDENTITY_TOKEN_FILE",
          "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI")
# What makes a profile a sign-in; one with only a region or an output format is none.
SIGNS_IN = frozenset(("credential_process", "credential_source", "source_profile", "role_arn", "aws_access_key_id",
                      "sso_session", "sso_start_url", "web_identity_token_file", "login_session"))
# All that the person's process gets of root's environment: how to find programs, the way out, and the language.
PASSED_ON = ("PATH", "LANG", "LC_ALL", "TZ", "TERM", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy",
             "no_proxy", "AWS_CA_BUNDLE", "AWS_EC2_METADATA_DISABLED")
# These go into a file root reads, so a name or region with a line break or a quote in it is left out.
NAME = re.compile(r"[A-Za-z0-9_.@+=:/-]+")
REGION = re.compile(r"[a-z0-9-]+")
made = ""           # the config file use() made, once it did; the service's own files are never found through it
SECONDS = 20        # reading two small files; a home folder on a server that is gone would wait for ever


class NotRead(Exception):
    """The person has AWS files that cannot be read. Nothing was sent to AWS."""


def person(environ: Mapping[str, str]) -> Any:
    """Who typed sudo, from the computer's own list of users; None when this is not root through sudo."""
    if getattr(os, "geteuid", lambda: -1)() != 0 or not hasattr(os, "memfd_create"):
        return None
    number = environ.get("SUDO_UID", "")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", number):        # 0: root's own sudo, which has root's own sign-in
        return None
    try:
        return pwd.getpwuid(int(number))
    except (KeyError, OverflowError):       # no such user
        return None


def chosen(environ: Mapping[str, str]) -> bool:
    """Whether somebody gave an AWS sign-in by hand; what use() put there is none."""
    if made and environ.get("AWS_CONFIG_FILE") == made:
        return False
    return any(environ.get(name) for name in CHOSEN)


def as_user(uid: int, region: str, command: Sequence[str]) -> str:
    """The AWS config whose one sign-in is this command, run as that user and never as root."""
    return f"[default]\nregion = {region}\ncredential_process = {shlex.join(_command('run', str(uid), *command))}\n"


def held(text: str) -> str:
    """The path of a file with this text that is in memory only, so there is no file to clean up. It stays open for as long
    as this process runs: every AWS session reads it again."""
    number = os.memfd_create("tidewater-aws-config")
    with os.fdopen(os.dup(number), "w", encoding="utf-8") as f:
        f.write(text)
    return f"/proc/{os.getpid()}/fd/{number}"


def use(environ: MutableMapping[str, str] | None = None) -> None:
    """Before the first AWS session: point the AWS SDK at the sign-in of the person who typed sudo. Does nothing without
    sudo, with a sign-in chosen by hand, or for a person who has none."""
    global made
    env = os.environ if environ is None else environ
    if any(env.get(name) for name in CHOSEN):
        return
    who = person(env)
    if who is None:
        return
    text = config_text(who.pw_uid, _profiles(who.pw_uid))
    if text:
        env["AWS_CONFIG_FILE"] = made = held(text)
        env["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull      # else the SDK also reads the one in root's home


def _command(*words: str) -> list[str]:
    # -I: no module from the folder the person is in, nor from anybody's home
    return [sys.executable, "-I", "-m", __spec__.name, *words]


def _profiles(uid: int) -> dict[str, dict[str, Any]]:
    try:
        done = subprocess.run(_command("profiles", str(uid)), stdin=subprocess.DEVNULL, capture_output=True, timeout=SECONDS,
                              check=True)
        return {name: {"region": str(one["region"]), "signs_in": one["signs_in"] is True}
                for name, one in json.loads(done.stdout).items()}
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, KeyError, TypeError):
        raise NotRead("Your own AWS sign-in could not be read. Run aws configure list to see what is wrong with it, then "
                      "try again.") from None


def config_text(uid: int, profiles: Mapping[str, Mapping[str, Any]]) -> str:
    """The AWS config root reads: each profile's region, and the command that signs in as the person. "" when none signs in."""
    if not any(one["signs_in"] for one in profiles.values()):
        return ""
    out = []
    for name, one in profiles.items():
        if not NAME.fullmatch(name):
            continue
        out.append("[default]" if name == "default" else f"[profile {name}]")
        if REGION.fullmatch(one["region"]):
            out.append(f"region = {one['region']}")
        if one["signs_in"]:
            out.append(f"credential_process = {shlex.join(_command('keys', str(uid), name))}")
    return "\n".join(out) + "\n" if out else ""


# ------------------------------------------------------------ the second process

def become(uid: int) -> None:
    """Give up root for good and be this person: their groups, their home, and none of root's environment."""
    who = pwd.getpwuid(uid)
    os.initgroups(who.pw_name, who.pw_gid)
    os.setresgid(who.pw_gid, who.pw_gid, who.pw_gid)
    os.setresuid(uid, uid, uid)         # last: after it nothing here can be taken back
    kept = {name: os.environ[name] for name in PASSED_ON if name in os.environ}
    os.environ.clear()
    os.environ.update(kept, HOME=who.pw_dir, USER=who.pw_name, LOGNAME=who.pw_name)
    os.chdir("/")


def _found_profiles() -> dict[str, dict[str, Any]]:
    from botocore.session import Session
    return {name: {"region": str(values.get("region") or ""), "signs_in": not SIGNS_IN.isdisjoint(values)}
            for name, values in Session().full_config["profiles"].items()}


def _keys(profile: str) -> dict[str, Any] | None:
    """The profile's keys as the AWS SDK takes them from a command; None when it has none."""
    from botocore.session import Session
    found = Session(profile=profile).get_credentials()
    if found is None:
        return None
    keys = found.get_frozen_credentials()
    until = getattr(found, "_expiry_time", None)        # botocore has no public name for it
    return {"Version": 1, "AccessKeyId": keys.access_key, "SecretAccessKey": keys.secret_key,
            **({"SessionToken": keys.token} if keys.token else {}),
            **({"Expiration": until.isoformat()} if until else {})}


def main(argv: Sequence[str]) -> int:
    what, uid, *profile = argv
    become(int(uid))
    if what == "run":
        os.execv(profile[0], profile)       # its own words on what went wrong are for the AWS SDK to pass on
    try:
        answer = _found_profiles() if what == "profiles" else _keys(profile[0])
    except Exception as e:  # noqa: BLE001 - whatever is wrong with the sign-in: its kind only, as its words can hold a key
        sys.stderr.write(f"{type(e).__name__}\n")
        return 1
    if answer is None:
        sys.stderr.write("NoCredentialsError\n")
        return 1
    sys.stdout.write(json.dumps(answer) + "\n")
    return 0


if __name__ == "__main__":      # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
