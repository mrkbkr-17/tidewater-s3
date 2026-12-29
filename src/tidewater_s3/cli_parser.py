"""The command line of tw-s3: every command, its options and its help, and nothing else.

`tw-s3 --help` and `tw-s3 COMMAND --help` need only this module (start.py), so it loads none of the modules that do
the work: on a slow machine those take most of the time the command needs to start.
cli.py takes its parser from here.

The words a command accepts are written out below, and are not taken from the modules that own them, as taking them
would load those modules. tests/test_start_speed.py fails when one of them differs from its module's own.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from tidewater_toolkit.cli import common_arguments

from . import __version__
from . import help_examples as EXAMPLES

# The words the command line takes. name here -> (module, what there): the test reads this list.
OWN = {
    "LOCK_MODES": ("recipe", "LOCK_MODES"), "EVENTS": ("events", "EVENTS"), "CORS_CHOICES": ("cors", "CHOICES"),
    "TABLE_STORAGE": ("tables", "STORAGE_CLASSES"), "REPLICATION_CLASSES": ("replication", "STORAGE_CLASSES"),
    "TIERING_CHOICES": ("tiering", "TIERING_CHOICES"), "INVENTORY_CHOICES": ("tiering", "INVENTORY_CHOICES"),
    "INVENTORY_VERSIONS": ("tiering", "VERSIONS"), "BACKUP_CHOICES": ("backups", "CHOICES"), "MODES": ("grants", "TYPED"),
    "POINT_MODES": ("access_points", "POINT_MODES"), "NETWORK_CHOICES": ("network", "CHOICES"),
    "EXPORT_FORMATS": ("export", "FORMATS"), "HISTORY_METRICS": ("months", "METRICS"), "HISTORY_RANGES": ("months", "RANGES"),
    "PAGE_MAX": ("files", "PAGE_MAX"), "LINK_HOURS": ("files", "DEFAULT_LINK_HOURS"), "UPLOADS_LIMIT": ("uploads", "DEFAULT_LIMIT"),
    "VERSIONS_LIMIT": ("versions", "DEFAULT_LIMIT"), "OLD_VERSIONS_LIMIT": ("old_versions", "DEFAULT_LIMIT"),
    "CLASS_CHOICES": ("class_moves", "CHOICES"), "SETTINGS_ENV": ("settings", "SETTINGS_ENV"),
}
LOCK_MODES = ("governance", "compliance")


def _level(word: str) -> str:
    """A grant's saved word as tw-s3 check --json prints it (r, w, rw) is taken as its level, so a line copied from
    there removes that grant."""
    return {"r": "read", "w": "write", "rw": "read-write"}.get(word, word)


EVENTS = ("created", "removed")
CORS_CHOICES = ("read", "upload", "read-upload", "off")
TABLE_STORAGE = ("standard", "intelligent-tiering")
REPLICATION_CLASSES = ("STANDARD", "STANDARD_IA", "ONEZONE_IA", "INTELLIGENT_TIERING", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE")
TIERING_CHOICES = ("on", "off")
INVENTORY_CHOICES = ("daily", "weekly", "off")
INVENTORY_VERSIONS = ("current", "all")
BACKUP_CHOICES = ("daily", "weekly", "monthly", "off")
MODES = ("read", "write", "read-write", "replicate", "admin")
POINT_MODES = ("read", "read-write")
NETWORK_CHOICES = ("only", "any")
EXPORT_FORMATS = ("tofu", "terraform", "cloudformation")
HISTORY_METRICS = ("data", "cost", "objects", "requests")
HISTORY_RANGES = ("90d", "1y", "all")
PAGE_MAX = 1000
LINK_HOURS = 24
UPLOADS_LIMIT = 100
VERSIONS_LIMIT = 50
OLD_VERSIONS_LIMIT = 20
CLASS_CHOICES = ("STANDARD", "STANDARD_IA", "INTELLIGENT_TIERING", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE")
SETTINGS_ENV = "TW_S3_SETTINGS"


def storage_class(value: str) -> str:
    """The class as S3 writes it, from glacier_ir or glacier-ir too (as class_moves.choice; the test holds them together)."""
    return value.upper().replace("-", "_")


class UsageError(Exception):
    """argparse refusing the command line; main answers it."""

    def __init__(self, parser: argparse.ArgumentParser, message: str):
        super().__init__(message)
        from .redact import clean   # here, not at the top: --help needs none of it
        self.parser, self.message = parser, clean(message)


class _Parser(argparse.ArgumentParser):
    """argparse, but a wrong command line raises UsageError so main can answer --json with one JSON document.
    Subcommand parsers are made with the same class (argparse uses the parent's type)."""

    def error(self, message: str) -> Any:   # type: ignore[override]
        raise UsageError(self, message)

    def parse_known_args(self, args: Any = None, namespace: Any = None) -> Any:  # type: ignore[override]
        # Options and words in any order on Python 3.11 too: its argparse gives an optional word (files BUCKET
        # [FOLDER]) its default as soon as an option follows the bucket, so `tw-s3 files b --json notes/` was refused
        # ("unrecognized arguments: notes/"); 3.12 and later parse that themselves. 3.11's intermixed parsing loses
        # the words after "--" (a name that starts with a dash), so a command line with "--" keeps the plain way. The
        # top parser keeps it too (it holds the subcommands).
        words = sys.argv[1:] if args is None else list(args)
        if sys.version_info >= (3, 12) or getattr(self, "_intermixing", False) or "--" in words or any(
                a.nargs in (argparse.PARSER, argparse.REMAINDER) for a in self._actions if not a.option_strings):
            return super().parse_known_args(words, namespace)
        self._intermixing = True
        try:
            return super().parse_known_intermixed_args(words, namespace)
        finally:
            self._intermixing = False


PLAN_FILE_HELP = "save the plan to this file, for tw-s3 apply"
APPLY_HELP = "make the change now (without it: a dry run, nothing changes)"
COUNT_HELP = ("list every file version on your own sign-in and count what moves or expires in the next 30 days, and the money "
              "(without it: upper limits from the daily sizes)")
TABLE_COMMANDS = ("list", "show", "new", "namespace", "maintenance", "analytics", "delete")


def _parser() -> argparse.ArgumentParser:
    common = common_arguments(SETTINGS_ENV)
    common.add_argument("--details", action="store_true", help="with a plan: also show the exact AWS calls and policies")

    p = _Parser(prog="tw-s3", description="Safe S3 buckets: preview, create, prove, check.",
                epilog=EXAMPLES.epilog(""), formatter_class=EXAMPLES.HelpWithExamples)
    p.add_argument("--version", action="version", version=f"tw-s3 {__version__}")
    # One plain usage line ("usage: tw-s3 [-h] [--version] COMMAND ..."); the commands are listed below it.
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")
    add_parser = sub.add_parser

    def add_with_description(name: str, **kw: Any) -> argparse.ArgumentParser:
        # Each command's own --help says what it does under its usage line, in the words of the list.
        words = kw.get("help")
        if words and "description" not in kw:
            kw["description"] = words[0].upper() + words[1:] + "."
        kw.setdefault("epilog", EXAMPLES.epilog(name))
        kw.setdefault("formatter_class", EXAMPLES.HelpWithExamples)
        return add_parser(name, **kw)
    sub.add_parser = add_with_description  # type: ignore[method-assign]

    new = sub.add_parser("new", parents=[common], help="plan a new bucket (dry run unless --apply)")
    new.add_argument("--kind", choices=("general", "express"), default="general",
                     help="general (the default), or express: a fast directory bucket in one zone (needs --zone)")
    new.add_argument("--zone", default="", help="Express Availability Zone ID, like use1-az4")
    new.add_argument("--owner", required=True, help="who owns it, like sales")
    scope = new.add_mutually_exclusive_group()
    scope.add_argument("--project", default="", metavar="NAME",
                       help="a project bucket: the project's short name starts its name, like crm")
    scope.add_argument("--personal", action="store_true",
                       help="a personal bucket: the owner's name starts its name (the default)")
    new.add_argument("--description", default="", help="optional: what it holds, in a few words")
    new.add_argument("--purpose", default="", help="older: a short word for the Purpose tag (and an older name_pattern's {purpose})")
    new.add_argument("--code", default="", metavar="XXXX",
                     help="the suggested name's 4 random characters; give the ones a dry run showed to make that name")
    new.add_argument("--environment", required=True, help="where it is used: one of the settings' environments, like dev or prod")
    new.add_argument("--sensitivity", required=True,
                     help="how private its data is: one of the settings' sensitivities, like internal")
    new.add_argument("--retention", help="when files are deleted: never (the default), a number of days, or a preset name")
    new.add_argument("--region", default="", help="the AWS region it goes in (default: the first region in the settings)")
    new.add_argument("--name", default="", help="your own bucket name; default: the suggested one (name_pattern)")
    new.add_argument("--folder", action="append", default=[], metavar="F[=DAYS]",
                     help="a folder (prefix), optionally with its own shorter expiry; repeatable")
    new.add_argument("--layout", help="a folder layout named in the settings")
    new.add_argument("--storage", default=None, metavar="CHOICE",
                     help="where objects are kept: smart (Intelligent-Tiering from day 0), a transition preset, "
                          "CLASS:DAYS[+CLASS:DAYS] or standard (no moves); default: the settings' default_storage")
    new.add_argument("--old-version-days", type=int, default=0, metavar="DAYS",
                     help="days earlier versions are kept (default: the settings' old_version_days)")
    new.add_argument("--upload-days", type=int, default=0, metavar="DAYS",
                     help="days before unfinished uploads are cleared (default: the settings')")
    new.add_argument("--tag", action="append", default=[], metavar="KEY[=VALUE]",
                     help="a tag of your own, like env=dev; a bare word is a tag with no value; repeatable")
    new.add_argument("--object-lock", nargs="?", const="governance", choices=LOCK_MODES, metavar="MODE",
                     help="lock each object version so no one can delete it for a while: S3's governance mode (the "
                          "default) or compliance mode (cannot be undone, needs --confirm NAME); for an existing bucket use tw-s3 lock")
    new.add_argument("--lock-days", type=int, default=0, metavar="DAYS",
                     help="days each object version stays locked (default: as long as files are kept; needed if files are "
                          "never deleted)")
    new.add_argument("--confirm", metavar="NAME", help="for compliance mode: the bucket name, typed back")
    who = new.add_mutually_exclusive_group()
    who.add_argument("--account-id", help="the AWS account the bucket goes in (default: the signed-in one)")
    who.add_argument("--offline", action="store_true", help="do not reach AWS; the account ID is filled in at apply")
    new.add_argument("--plan-file", metavar="FILE", help="save the plan to this file")
    new.add_argument("--apply", action="store_true", help="make the bucket now")

    ap = sub.add_parser("apply", parents=[common], help="make the changes in a saved plan, exactly as previewed")
    ap.add_argument("plan_file", metavar="PLAN", help="the plan file to make, as --plan-file saved it")
    ap.add_argument("--resume", action="store_true", help="finish a bucket an interrupted apply of this plan made")
    ap.add_argument("--confirm", metavar="NAME", help="type the bucket name when the saved plan requires confirmation")

    ud = sub.add_parser("undo", parents=[common], help="plan the way back from one apply, from its undo file")
    ud.add_argument("file", metavar="FILE", help="the undo file an apply wrote: its path, or its name in the state folder")
    ud.add_argument("--plan-file", help="save the plan to this file")
    ud.add_argument("--apply", action="store_true", help=APPLY_HELP)
    ud.add_argument("--confirm", metavar="NAME", help="the bucket name, typed back, when the plan needs it")

    notify = sub.add_parser("notify", parents=[common], help="send a message to a queue, topic or function when files arrive or go")
    notify.add_argument("bucket", help="the bucket's name")
    notify.add_argument("event", choices=EVENTS, help="when to send: a file is created, or removed")
    notify.add_argument("target", help="queue, topic, function or default EventBridge rule ARN")
    notify.add_argument("--folder", default="", help="only files in this folder (default: the whole bucket)")
    notify.add_argument("--plan-file", help=PLAN_FILE_HELP)
    notify.add_argument("--apply", action="store_true", help=APPLY_HELP)
    notify.add_argument("--confirm", help="not needed; still taken from older scripts")

    co = sub.add_parser("cors", parents=[common], help="let named websites read or upload to a bucket from a browser")
    co.add_argument("bucket", help="the bucket's name")
    co.add_argument("shape", nargs="?", default="", choices=("", *CORS_CHOICES), metavar="read|upload|read-upload|off",
                    help="read (GET, HEAD), upload (PUT), read-upload, or off; leave out to show the rules")
    co.add_argument("origins", nargs="*", metavar="ORIGIN", help="a website, like https://app.example.com")
    co.add_argument("--plan-file", help=PLAN_FILE_HELP)
    co.add_argument("--apply", action="store_true", help=APPLY_HELP)
    co.add_argument("--confirm", help="for any origin (*) or replacing hand-made rules: the bucket name, typed back")

    scan = sub.add_parser("scan", parents=[common], help="scan new uploads for malware with GuardDuty, or stop")
    scan.add_argument("bucket", help="the bucket's name")
    scan.add_argument("choice", choices=("on", "off"), help="on: scan each new upload; off: stop scanning")
    scan.add_argument("--folder", default="", help="on: scan new uploads only in this folder (default: whole bucket)")
    scan.add_argument("--plan-file", help=PLAN_FILE_HELP)
    scan.add_argument("--apply", action="store_true", help=APPLY_HELP)
    scan.add_argument("--confirm", help="the bucket name, typed back to turn scanning on or off or change its scope")

    tb = sub.add_parser("tables", parents=[common],
                        help="make and manage table buckets (S3 Tables, which hold Iceberg tables)")
    tb.add_argument("do", choices=TABLE_COMMANDS, metavar="DO",
                    help="list, show, new, namespace, maintenance, analytics or delete")
    tb.add_argument("words", nargs="*", metavar="ARG",
                    help="show, new, delete: NAME; namespace: NAME add NS [NS ...]; maintenance: NAME on|off; "
                         "analytics: on|off")
    tb.add_argument("--region", default="", help="the AWS region (default: where the bucket is; new: the first region in the settings)")
    tb.add_argument("--owner", default="", help="new: who owns it, like sales")
    tb.add_argument("--project", default="", metavar="NAME",
                    help="new: the project's short name, like crm; NAME can then be left out for the suggested one")
    tb.add_argument("--code", default="", metavar="XXXX",
                    help="new: the suggested name's 4 random characters; give the ones a dry run showed to make that name")
    tb.add_argument("--tag", action="append", default=[], metavar="KEY[=VALUE]", help="new: a tag of your own, like team=data; repeatable")
    tb.add_argument("--environment", default="", help="new: one of the settings' environments")
    tb.add_argument("--sensitivity", default="", help="new: one of the settings' sensitivities (some need a KMS key)")
    tb.add_argument("--storage", default="", choices=("", *TABLE_STORAGE), metavar="CLASS",
                    help="new: standard or intelligent-tiering for new tables (default: tables_storage_class)")
    tb.add_argument("--unreferenced-days", default=None, metavar="DAYS",
                    help="new, maintenance on: days before files no table refers to are marked noncurrent")
    tb.add_argument("--noncurrent-days", default=None, metavar="DAYS",
                    help="new, maintenance on: days before noncurrent files are deleted")
    tb.add_argument("--no-file-removal", action="store_true", help="new: unreferenced file removal off")
    tb.add_argument("--namespace", action="append", default=[], metavar="NS", help="new: a namespace; repeatable")
    tb.add_argument("--analytics", action="store_true",
                    help="new: also turn on the analytics services integration in its region")
    tb.add_argument("--plan-file", help=PLAN_FILE_HELP)
    tb.add_argument("--apply", action="store_true", help=APPLY_HELP)
    tb.add_argument("--confirm", help="delete: the table bucket's name (analytics needs none)")

    rp = sub.add_parser("replicate", parents=[common], help="have S3 copy new files to another managed bucket, or stop")
    rp.add_argument("bucket", help="the bucket's name")
    rp.add_argument("destination", metavar="DEST", help="the managed bucket to copy to, or off")
    rp.add_argument("--folder", default="", help="only this folder (default: the whole bucket)")
    rp.add_argument("--account", default="", help="the destination's account, when it is another one")
    # CLASS in the usage line keeps it plain; the choices are listed in the option's help.
    rp.add_argument("--storage-class", default="STANDARD", choices=REPLICATION_CLASSES, metavar="CLASS",
                    help="storage class of the copies: " + ", ".join(REPLICATION_CLASSES) + " (default: STANDARD)")
    rp.add_argument("--deletes", action="store_true", help="copy delete markers too (default: deletes stay here)")
    rp.add_argument("--existing", action="store_true",
                    help="also copy what is already there, once (S3 Batch Replication, charged per object)")
    rp.add_argument("--plan-file", help=PLAN_FILE_HELP)
    rp.add_argument("--apply", action="store_true", help=APPLY_HELP)
    rp.add_argument("--confirm", help="for off, another account or replacing hand-made rules: the bucket name")

    so = sub.add_parser("storage", parents=[common],
                        help="show or change how a bucket's files move to cheaper storage over time")
    so.add_argument("bucket", help="the bucket's name")
    so.add_argument("choice", nargs="?", default="",
                    help="smart (Intelligent-Tiering from day 0), a transition preset, CLASS:DAYS[+CLASS:DAYS] or "
                         "standard (no moves); leave out to keep the moves")
    so.add_argument("--folder", default="", help="only this folder (default: the whole bucket)")
    so.add_argument("--old-version-days", type=int, metavar="DAYS", help="days earlier versions are kept; 0: the settings'")
    so.add_argument("--upload-days", type=int, metavar="DAYS",
                    help="days before unfinished uploads are cleared; 0: the settings'")
    so.add_argument("--count-files", action="store_true", help=COUNT_HELP)
    so.add_argument("--plan-file", help=PLAN_FILE_HELP)
    so.add_argument("--apply", action="store_true", help=APPLY_HELP)
    so.add_argument("--confirm", help="the bucket name, typed back, when the plan needs it")

    ti = sub.add_parser("tiering", parents=[common], help="move files no one reads to cheap archive storage (Intelligent-Tiering), or stop")
    ti.add_argument("bucket", help="the bucket's name")
    ti.add_argument("choice", choices=TIERING_CHOICES,
                    help="on: move files no one reads to the archive tiers; off: stop moving them")
    ti.add_argument("--folder", default="", help="only this folder (default: the whole bucket)")
    ti.add_argument("--archive", type=int, metavar="DAYS", help="Archive Access after DAYS unread (90-730)")
    ti.add_argument("--deep", type=int, metavar="DAYS", help="Deep Archive Access after DAYS unread (180-730)")
    ti.add_argument("--plan-file", help=PLAN_FILE_HELP)
    ti.add_argument("--apply", action="store_true", help=APPLY_HELP)
    ti.add_argument("--confirm", help="to turn archive tiers on: the bucket name, typed back")

    iv = sub.add_parser("inventory", parents=[common], help="have S3 write a daily or weekly list of a bucket's files to the log bucket")
    iv.add_argument("bucket", help="the bucket's name")
    iv.add_argument("frequency", choices=INVENTORY_CHOICES, help="how often S3 writes the report, or off to stop it")
    iv.add_argument("--versions", choices=INVENTORY_VERSIONS, default="current",
                    help="list only current files (the default), or all versions")
    iv.add_argument("--plan-file", help=PLAN_FILE_HELP)
    iv.add_argument("--apply", action="store_true", help=APPLY_HELP)
    iv.add_argument("--confirm", help=argparse.SUPPRESS)

    em = sub.add_parser("empty", parents=[common], help="have S3 delete everything in a bucket over a day or more, or stop it")
    em.add_argument("bucket", help="the bucket's name")
    em.add_argument("--stop", action="store_true", help="stop emptying: put the recipe's lifecycle back")
    em.add_argument("--plan-file", help=PLAN_FILE_HELP)
    em.add_argument("--apply", action="store_true", help=APPLY_HELP)
    em.add_argument("--confirm", metavar="NAME", help="to start emptying: the bucket name, typed back")

    lk = sub.add_parser("lock", parents=[common], help="turn object lock on for an existing managed bucket (never off again)")
    lk.add_argument("bucket", help="the bucket's name")
    lk.add_argument("mode", nargs="?", default="governance", choices=LOCK_MODES, metavar="MODE",
                    help="governance mode (the default), or compliance mode: no one can remove a lock")
    lk.add_argument("--lock-days", type=int, default=0, metavar="N",
                    help="days each new object version is locked (default: as long as files are kept; needed if files are "
                         "never deleted)")
    lk.add_argument("--plan-file", help=PLAN_FILE_HELP)
    lk.add_argument("--apply", action="store_true", help=APPLY_HELP)
    lk.add_argument("--confirm", metavar="NAME", help="the bucket name, typed back (object lock cannot be turned off)")

    lm = sub.add_parser("limit", parents=[common], help="set or remove a bucket's own size limit (alerts only, nothing blocked)")
    lm.add_argument("bucket", help="the bucket's name")
    lm.add_argument("limit", metavar="GB|off", help="whole GB, or off to remove the bucket's own limit")
    lm.add_argument("--plan-file", help=PLAN_FILE_HELP)
    lm.add_argument("--apply", action="store_true", help=APPLY_HELP)
    lm.add_argument("--confirm", help=argparse.SUPPRESS)

    bk = sub.add_parser("backup", parents=[common], help="turn AWS Backup on, change it or turn it off for a bucket")
    bk.add_argument("bucket", help="the bucket's name")
    bk.add_argument("schedule", choices=BACKUP_CHOICES, help="how often to back up, or off (backups already made stay)")
    bk.add_argument("--days", type=int, default=35, help="days each backup is kept (default 35)")
    bk.add_argument("--plan-file", help=PLAN_FILE_HELP)
    bk.add_argument("--apply", action="store_true", help=APPLY_HELP)
    bk.add_argument("--confirm", help="to turn backups off: the bucket name, typed back")

    for action, words in (("grant", "let a role, user or account read or write a bucket's files"),
                          ("revoke", "take back access given with tw-s3 grant")):
        access = sub.add_parser(action, parents=[common], help=words)
        access.add_argument("bucket", help="the bucket's name")
        access.add_argument("principal", help="role or user ARN, or account number")
        access.add_argument("mode", choices=MODES, type=_level, help="what they may do: read (list and open), write (add, replace and delete, not open), read-write (both) or admin "
                                 "(the whole bucket and its everyday settings, in this account only); the plan says how long a deleted file's earlier version is kept")
        access.add_argument("--folder", default="", help="only this folder (default: the whole bucket)")
        access.add_argument("--access-point", default="", metavar="AP",
                            help="on this access point of the bucket (read, write or read-write, its folder)")
        if action == "grant":
            access.add_argument("--keep-both", action="store_true",
                                help="keep access they have there at another level (default: the new level replaces it)")
        access.add_argument("--plan-file", help=PLAN_FILE_HELP)
        access.add_argument("--apply", action="store_true", help=APPLY_HELP)
    apt = sub.add_parser("access-point", parents=[common], help="add, remove or list a bucket's access points (extra ways in, each with its own limits)")
    apt.add_argument("bucket", help="the bucket's name")
    apt.add_argument("do", choices=("add", "remove", "list"), help="add a point, remove one, or list the bucket's points")
    apt.add_argument("point", nargs="?", default="", metavar="AP",
                     help="add: a short name (named by access_point_pattern); remove: the point's full name")
    apt.add_argument("--folder", default="", help="add: only this folder (default: the whole bucket)")
    apt.add_argument("--mode", choices=tuple(POINT_MODES), default="read", help="add: read (default) or read-write")
    apt.add_argument("--vpc", default="", metavar="VPC_ID", help="add: only requests from this VPC")
    apt.add_argument("--plan-file", help=PLAN_FILE_HELP)
    apt.add_argument("--apply", action="store_true", help=APPLY_HELP)
    apt.add_argument("--confirm", help="remove: the bucket name, typed back")
    net = sub.add_parser("network", parents=[common],
                         help="allow a bucket to be reached only from named private networks (VPCs), or any again")
    net.add_argument("bucket", help="the bucket's name")
    net.add_argument("choice", nargs="?", default="", choices=("", *NETWORK_CHOICES), metavar="only|any",
                     help="only: from --vpce or --vpc; any: take the rule off; leave out to show the rule")
    net.add_argument("--vpce", default="", metavar="ID[,ID]", help="only: VPC endpoint ids, like vpce-0a1b2c3d4e5f60718")
    net.add_argument("--vpc", default="", metavar="ID[,ID]", help="only: VPC ids (requests through their S3 endpoints)")
    net.add_argument("--plan-file", help=PLAN_FILE_HELP)
    net.add_argument("--apply", action="store_true", help=APPLY_HELP)
    net.add_argument("--confirm", help="only: the bucket name, typed back (it cuts off everyone else)")
    chg = sub.add_parser("change", parents=[common], help="change a managed bucket's settings, folders or tags (dry run unless --apply)")
    chg.add_argument("bucket", metavar="NAME", help="the bucket's name")
    chg.add_argument("--owner", help="a new owner for its Owner tag (the bucket's name stays)")
    chg.add_argument("--description", help="new words for its Description tag; \"\" removes it")
    chg.add_argument("--retention", help="never, days objects are kept, or a preset name")
    chg.add_argument("--sensitivity", help="a higher sensitivity (never a lower one)")
    chg.add_argument("--transition", action="append", default=[],
                     help="replace rules: [folder=]CLASS:DAYS or preset, repeatable. off clears all")
    chg.add_argument("--confirm", help="the bucket name, typed back, when the plan needs it")
    chg.add_argument("--old-version-days", type=int, metavar="DAYS",
                     help="days earlier versions are kept; 0: back to the settings' default")
    chg.add_argument("--upload-days", type=int, metavar="DAYS",
                     help="days before unfinished uploads are cleared; 0: back to the settings' default")
    chg.add_argument("--add-folder", action="append", default=[], metavar="F[=DAYS]",
                     help="add a folder, optionally with its own shorter expiry in days; repeatable")
    chg.add_argument("--remove-folder", action="append", default=[], metavar="F",
                     help="drop a folder's own expiry; its files stay, under the bucket's; repeatable")
    chg.add_argument("--tag", action="append", default=[], metavar="KEY[=VALUE]",
                     help="set a tag of your own, like env=dev; a bare word is a tag with no value; repeatable")
    chg.add_argument("--remove-tag", action="append", default=[], metavar="KEY",
                     help="remove a tag of your own; repeatable")
    chg.add_argument("--count-files", action="store_true", help=COUNT_HELP)
    chg.add_argument("--plan-file", metavar="FILE", help="save the plan to this file")
    chg.add_argument("--apply", action="store_true", help="make the change now")

    ad = sub.add_parser("adopt", parents=[common], help="bring a bucket made some other way under this tool's safe settings")
    ad.add_argument("bucket", metavar="NAME", help="the bucket's name")
    ad.add_argument("--owner", default="", help="who owns it, like sales")
    ad.add_argument("--purpose", default="", help="older: a short word for the Purpose tag")
    ad_scope = ad.add_mutually_exclusive_group()
    ad_scope.add_argument("--project", default="", metavar="NAME", help="a project bucket: the project's short name, like crm")
    ad_scope.add_argument("--personal", action="store_true", help="a personal bucket: its owner's own, no project")
    ad.add_argument("--description", default="", help="optional: what it holds, in a few words")
    ad.add_argument("--environment", default="", help="where it is used: one of the settings' environments, like prod")
    ad.add_argument("--sensitivity", default="",
                    help="how private its data is: one of the settings' sensitivities, like internal")
    ad.add_argument("--retention", help="never, days objects are kept, or a preset name")
    ad.add_argument("--folder", action="append", default=[], metavar="F[=DAYS]",
                    help="a folder (prefix), optionally with its own shorter expiry; repeatable")
    ad.add_argument("--layout", help="a folder layout named in the settings")
    ad.add_argument("--only-tags", action="store_true", help="only its tags change; its settings stay as they are")
    ad.add_argument("--plan-file", metavar="FILE", help="save the plan to this file")
    ad.add_argument("--apply", action="store_true", help="adopt it now")
    ad.add_argument("--confirm", metavar="NAME", help="the bucket name, typed back, when the plan needs it")

    st = sub.add_parser("stop-managing", parents=[common], help="stop managing a bucket: only Tidewater's own tags are removed")
    st.add_argument("bucket", metavar="NAME", help="the bucket's name")
    st.add_argument("--plan-file", metavar="FILE", help="save the plan to this file")
    st.add_argument("--apply", action="store_true", help="stop managing it now")

    de = sub.add_parser("delete", parents=[common], help="delete an empty managed bucket")
    de.add_argument("bucket", metavar="NAME", help="the bucket's name")
    de.add_argument("--confirm", metavar="NAME", help="the bucket name, typed back (for scripts)")
    de.add_argument("--plan-file", metavar="FILE", help="only save the plan; apply it later with --confirm")

    sub.add_parser("regions", parents=[common], help="show the regions in service and what each allows")

    ex = sub.add_parser("export", parents=[common], help="write a bucket's settings as OpenTofu, Terraform or CloudFormation code (reads only)")
    ex.add_argument("bucket", nargs="?", help="managed bucket name")
    ex.add_argument("--all", action="store_true", help="one module per managed bucket")
    ex.add_argument("--plan-file", help="read a complete saved plan offline")
    ex.add_argument("--format", choices=EXPORT_FORMATS, default="tofu", help="what to write it as (default: tofu, OpenTofu)")
    ex.add_argument("--out", help="new file or, with --all, new directory")

    ch = sub.add_parser("check", parents=[common], help="find managed buckets whose settings differ from what they should be (reads only)")
    ch.add_argument("--region", action="append", default=[], help="only this region (repeatable)")
    ch.add_argument("--fix-plan", action="store_true", help="show the calls that would repair each bucket")
    ch.add_argument("--plan-dir", metavar="DIR", help="with --fix-plan: save one plan file per bucket here")
    ch.add_argument("--save", action="store_true", help="keep the result for the service (setting state_dir)")

    sv = sub.add_parser("serve", parents=[common], help="run the local service the Tidewater console shows its S3 pages from")
    sv.add_argument("--host", help="the address to listen on (default: the setting serve_host, 127.0.0.1)")
    sv.add_argument("--port", type=int, help="the port to listen on (default: the setting serve_port)")
    sv.add_argument("--open", action="store_true",
                    help="no token: lab use on this machine only (refused unless the host is loopback)")
    sv.add_argument("--sample", action="store_true",
                    help="made-up data for demos, no AWS at all (also the setting sample = true)")
    sv.add_argument("--sample-buckets", type=int, default=0, metavar="N",
                    help="with --sample: N more made-up buckets (up to 5000), to try the console at scale")

    sc = sub.add_parser("schedule", parents=[common], help="show the timer files that run the check every night (installs nothing)")
    sc.add_argument("--kind", choices=("systemd", "cron"), default="systemd",
                    help="which scheduler the files are for (default: systemd)")
    sc.add_argument("--dir", metavar="DIR", help="write the files here (they are never installed for you)")

    sub.add_parser("openapi", parents=[common], help="print the description of the service's web API (OpenAPI, JSON)")

    su = sub.add_parser("setup", parents=[common], help="make the AWS role, and optional keys and log buckets, the tool needs (dry run unless --apply)")
    su.add_argument("--kms", action="store_true", help="also a KMS key in each region that has none in the settings")
    su.add_argument("--block-public-access", action="store_true",
                    help="block public access across the account, including existing public sites")
    su.add_argument("--backups", action="store_true",
                    help="also the backup role and a backup vault in each region (for tw-s3 backup)")
    su.add_argument("--replication", action="store_true",
                    help="also the role S3 copies objects with (for tw-s3 replicate)")
    su.add_argument("--org-role", action="store_true",
                    help="only the read-only role in the organization's management account that lists its accounts "
                         "(All accounts from AWS Organizations, setting org_accounts_from)")
    su.add_argument("--log-buckets", action="store_true",
                    help="also an access-log bucket in each region that has none in the settings")
    su.add_argument("--cost-tags", action="store_true",
                    help="also turn the setting cost_tags (Owner, Project) on as cost allocation tags in billing")
    smach = su.add_mutually_exclusive_group()
    smach.add_argument("--machine-identity", action="store_true",
                       help="also this computer's own sign-in as the role, with a key made here (IAM Roles Anywhere): no "
                            "IAM user and no access key")
    smach.add_argument("--remove-machine-identity", action="store_true",
                       help="only take this computer's own sign-in away again; other computers keep theirs")
    su.add_argument("--delete-machine-keys", action="store_true",
                    help="with --remove-machine-identity: also delete the key and certificates on this computer")
    su.add_argument("--disable-only", action="store_true",
                    help="with --remove-machine-identity: only turn the sign-in off in AWS (a lost computer, say)")
    su.add_argument("--machine", metavar="ID",
                    help="with --remove-machine-identity: another computer's, by the last 8 characters of its name")
    swho = su.add_mutually_exclusive_group()
    swho.add_argument("--account-id", help="plan for this account without reading it")
    swho.add_argument("--offline", action="store_true", help="do not reach AWS; plan as if nothing were there")
    su.add_argument("--apply", action="store_true", help=APPLY_HELP)

    doc = sub.add_parser("doctor", parents=[common],
                         help="show what is missing before the tool can be used, and the next step for each")
    doc.add_argument("--offline", action="store_true", help="do not reach AWS; the sign-in is left out")

    un = sub.add_parser("uninstall", parents=[common],
                        help="list what setup and install made and how to remove each (removes nothing, reads no AWS)")
    un.add_argument("--account-id", help="the account the commands name (default: the one in role_arn)")
    un.add_argument("--stays-in-aws", action="store_true",
                    help="only what stays when the tool is removed from this machine, in AWS first (apt shows it then)")

    ins = sub.add_parser("install", parents=[common], help="plug the tool into the free console")
    ins.add_argument("--console-url", help="the console's address (default: the setting console_url, then TIDEWATER_CONSOLE_URL)")
    ins.add_argument("--dir", metavar="DIR", help="write systemd units here for the service and, outside sample mode, the nightly check")
    ins.add_argument("--apply", action="store_true", help="plug it in now (without it: a dry run, nothing changes)")
    ins.add_argument("--sample", action="store_true",
                     help="plug in the sample (made-up data) service under its own id, as serve --sample serves it")

    cj = sub.add_parser("copy-jobs", parents=[common],
                        help="show why a bucket's replication fails or lags, and how its one-time copies are going (reads only)")
    cj.add_argument("bucket", help="the bucket's name")
    who = sub.add_parser("who", parents=[common], help="show who can reach a bucket (reads only)")
    who.add_argument("bucket", help="the bucket's name")
    who.add_argument("--check-again", action="store_true", help="read the account's permissions again now")
    acc = sub.add_parser("access", parents=[common], help="show how to reach a bucket: console link, address, command line, Python")
    acc.add_argument("bucket", help="the bucket's name")

    sub.add_parser("tips", parents=[common], help="show ways to save money, from the kept storage numbers (reads no AWS)")
    sub.add_parser("sizes", parents=[common], help="show each bucket's size against its size limit (reads no AWS)")
    sub.add_parser("reads", parents=[common], help="show when each bucket was last read, from the kept access-log counts (reads no AWS)")
    sub.add_parser("exposure", parents=[common], help="show the Exposure score from the last check (reads no AWS)")
    ac = sub.add_parser("accounts", parents=[common],
                        help="list the accounts All accounts covers, from the settings and AWS Organizations (changes nothing)")
    ac.add_argument("--refresh", action="store_true", help="read AWS Organizations' account list again now")
    hi = sub.add_parser("history", parents=[common], help="show month-end data, cost or objects from the kept daily history (reads no AWS)")
    hi.add_argument("--metric", choices=[m for m in HISTORY_METRICS], default="data", help="what to show (default data). Requests are not kept by month yet")
    hi.add_argument("--range", dest="span", choices=list(HISTORY_RANGES), default="1y",
                    help="how many months: 90d (3), 1y (12) or all (default 1y)")
    own = sub.add_parser("owners", parents=[common], help="list known owners from local data unless --refresh is given")
    own.add_argument("--refresh", action="store_true",
                     help="read the Identity Center list again now (setting owner_directory)")
    st = sub.add_parser("settings", parents=[common], help="show the settings in effect, or tidy a settings file from an earlier version")
    st.add_argument("--upgrade", action="store_true",
                    help="show the lines of the settings file this version no longer uses (dry run unless --apply)")
    st.add_argument("--apply", action="store_true",
                    help="with --upgrade: turn those lines into comments, after a copy of the file is made beside it")

    # Files: always on the person's own sign-in (--profile), never the tool's role.
    def files_parser(name: str, words: str) -> argparse.ArgumentParser:
        fp = sub.add_parser(name, parents=[common], help=words)
        fp.add_argument("bucket", help="the bucket's name")
        fp.add_argument("--sample", action="store_true", help="made-up files, no AWS (also the setting sample = true)")
        return fp
    fl = files_parser("files", "list a bucket's folders and files on your own sign-in")
    fl.add_argument("prefix", nargs="?", default="", metavar="FOLDER", help="a folder, like reports/ (default: the top)")
    fl.add_argument("--versions", action="store_true", help="every version and delete marker (needs version listing)")
    fl.add_argument("--encryption", action="store_true",
                    help="how each file is encrypted (one small request to S3 for each file or version listed)")
    fl.add_argument("--metadata", action="store_true",
                    help="show content type, encoding, cache control and user metadata for each file or version")
    fl.add_argument("--checksums", action="store_true",
                    help="show the checksum S3 keeps for each file or version (SHA-256, CRC32 or another), of the whole file or of its parts")
    fl.add_argument("--object-lock", action="store_true", help="show retention and legal holds for each file or version")
    fl.add_argument("--replication", action="store_true",
                    help="whether S3 copied each file to the other bucket, and what to do about failed copies")
    fl.add_argument("--acl", action="store_true",
                    help="show each file's own ACL where ACLs are on for the bucket, and flag the files open to anyone (one "
                    "small request to S3 for each file or version listed)")
    fl.add_argument("--limit", type=int, default=PAGE_MAX, metavar="N", help="at most N items a page (1-1000)")
    fl.add_argument("--after", default="", metavar="MARK", help="the next page: the mark the last page printed")
    fl.add_argument("--search", default="", metavar="WORDS", help="only names holding these letters (on this page)")
    fl.add_argument("--tag", action="append", default=[], metavar="KEY[=VALUE]",
                    help="only files with this tag (on this page; again for more, all must be there; one small request to S3 for "
                    "each file or version listed)")
    pay_words = ("for another account's Requester Pays bucket: agree that S3 charges your account for this command; OWNER is the "
                 "twelve-digit account that owns the bucket")
    fl.add_argument("--agree-to-pay", default="", metavar="OWNER", help=pay_words)
    fg = files_parser("get", "download a file on your own sign-in, checked (big files in byte ranges, carried on after a cut)")
    fg.add_argument("key", metavar="KEY", help="the file's name in the bucket, like reports/july.csv")
    fg.add_argument("dest", nargs="?", default=None, metavar="DEST", help="a file or folder (default: here)")
    fg.add_argument("--version", default="", metavar="ID", dest="version_id", help="an older version")
    fg.add_argument("--overwrite", action="store_true", help="replace a file already at DEST")
    fg.add_argument("--agree-to-pay", default="", metavar="OWNER", help=pay_words)
    fu = files_parser("put", "upload a file on your own sign-in (in parts when large; checksum checked)")
    fu.add_argument("file", metavar="FILE", help="the file on this machine to upload")
    fu.add_argument("key", nargs="?", default="", metavar="KEY", help="its name in the bucket (default: the file's name; "
                                                                     "ending in / puts it in that folder)")
    fu.add_argument("--resume", action="store_true", help="carry on an upload that was cut: the parts S3 has are compared "
                    "with the file, and only the rest is sent")
    fu.add_argument("--part-size", type=int, default=None, metavar="MB", help="size of each part in MB, 5 to 5120 (default "
                    "16, larger for files over 156 GB; S3 takes at most 10,000 parts)")
    fn = files_parser("uploads", "list uploads that were never finished, whose parts still cost storage")
    fn.add_argument("prefix", nargs="?", default="", metavar="FOLDER", help="a folder, like reports/ (default: the whole bucket)")
    fn.add_argument("--limit", type=int, default=UPLOADS_LIMIT, metavar="N", help="at most N uploads (1-1000)")
    fv = files_parser("versions", "list one file's versions a page at a time, newest first, and find the one to restore")
    fv.add_argument("key", metavar="KEY", help="the file's name in the bucket, like reports/july.csv")
    fv.add_argument("--at", default="", metavar="TIME", help="only the version that was the file then: a day like 2026-12-01 (its "
                    "end) or a time like \"2026-12-01 14:30\", in this machine's time zone")
    fv.add_argument("--limit", type=int, default=VERSIONS_LIMIT, metavar="N", help="at most N a page (1-1000)")
    fv.add_argument("--after", default="", metavar="MARK", help="the next page: the mark the last page printed")
    fo = files_parser("old-versions", "show what earlier versions cost a month, oldest first, and the rule that would trim them")
    fo.add_argument("prefix", nargs="?", default="", metavar="FOLDER", help="a folder, like reports/ (default: the whole bucket)")
    fo.add_argument("--file", default="", metavar="KEY", help="only this file's earlier versions, instead of a folder's")
    fo.add_argument("--days", type=int, default=None, metavar="N", help="try a rule that removes earlier versions after N days "
                    "(default: the settings' old_version_days); nothing is saved")
    fo.add_argument("--limit", type=int, default=OLD_VERSIONS_LIMIT, metavar="N", help="name the N oldest (1-1000); all are counted")
    fk = files_parser("link", "make a share link to one file that stops working after some hours (nothing is made public)")
    fk.add_argument("key", metavar="KEY", help="the file's name in the bucket, like reports/july.csv")
    fk.add_argument("--hours", type=int, default=None, metavar="N",
                    help=f"requested hours (default {LINK_HOURS} or the lower share_link_max_hours "
                         "limit, maximum 168). The link stops sooner if your sign-in expires.")
    fk.add_argument("--version", default="", metavar="ID", dest="version_id", help="an older version")
    fr = files_parser("rm", "delete a file: S3 adds a delete marker, every version stays (name typed back)")
    fr.add_argument("key", metavar="KEY", help="the file's name in the bucket, like reports/july.csv; with --folder a folder")
    fr.add_argument("--folder", action="store_true", help="delete every file in the folder KEY, up to 1,000 at a time, and write "
                    "an undo note (only where versioning is on)")
    fr.add_argument("--for-good", action="store_true", help="only where versioning is off or paused: delete the file "
                    "although it cannot be brought back (refused there without this)")
    fr.add_argument("--confirm", default=None, metavar="KEY", help="the file's or folder's name typed back")
    fs = files_parser("restore", "bring an older version of a file back (a copy of it becomes the newest)")
    fs.add_argument("key", nargs="?", default="", metavar="KEY", help="the file's name in the bucket, like reports/july.csv")
    fs.add_argument("version_id", nargs="?", default="", metavar="VERSION",
                    help="the older version's ID, as tw-s3 versions lists it")
    fs.add_argument("--for-good", action="store_true", help="only where versioning is paused: bring the version back although "
                    "its copy replaces the file's version without an ID, which cannot be brought back (refused without this)")
    fs.add_argument("--deleted", default="", metavar="NOTE", help="instead of KEY and VERSION: bring back every file an undo note "
                    "of rm --folder names (its path, or its name in the state folder)")
    fs.set_defaults(own_parser=fs)
    fc = files_parser("class", "move a file to another storage class, its minimum days and fees shown first (dry run unless --apply)")
    fc.add_argument("key", metavar="KEY", help="the file's name in the bucket, like reports/july.csv")
    fc.add_argument("to_class", metavar="CLASS", type=storage_class, choices=CLASS_CHOICES, help="the new class: " + ", ".join(CLASS_CHOICES))
    fc.add_argument("--apply", action="store_true", help="make the change now (without it: a dry run, nothing changes)")
    return p
