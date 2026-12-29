"""The `tw-s3` command.

  tw-s3 new --owner sales --project crm --environment dev --sensitivity internal --retention 365
        (or --personal instead of --project; --description "words" is optional)
        Shows the exact plan (a dry run); the suggested name is like crm-dev-use1-a7f3. --plan-file p.json saves it; --apply makes it now.
        --kind express --zone use1-az4 selects a single-zone directory bucket without versioning.
        --folder landing=30 (repeatable) or --layout NAME adds folders, each with its own expiry.
        --tag env=dev (repeatable) adds a tag of your own; a bare word, like --tag test, is a tag with no value.
  tw-s3 apply p.json [--resume] [--confirm NAME]
        Makes exactly that plan, reads the bucket back and proves it.
  tw-s3 undo FILE [--plan-file FILE] [--apply] [--confirm NAME]
        Plans the way back from one apply, from the undo file it wrote (undo/ in the state folder; a path or just
        its name). Dry run unless --apply. Refused in one plain line when the file is damaged or old, when the
        bucket changed since, or when there is no way back (a deletion, object lock, an adoption, a repair).
  tw-s3 change NAME [--retention 90] [--sensitivity confidential] [--add-folder f=7] [--remove-folder f]
                      [--tag Key[=Value]] [--remove-tag Key]
        Plans a change to a managed bucket (dry run unless --apply). Loosening is refused.
  tw-s3 adopt NAME --owner ... [--project P | --personal] --environment ... --sensitivity ... --retention ...
        Plans bringing a bucket made some other way under the recipe (dry run unless --apply).
  tw-s3 stop-managing NAME [--apply]
        Plans removing Tidewater's own tags from a bucket, and nothing else: the bucket, its files and its
        settings stay in AWS (dry run unless --apply). Refused while access given with Tidewater is there.
  tw-s3 delete NAME [--confirm NAME]
        Deletes an empty managed bucket, after a preview and the name typed back. With no terminal (a script, a
        page) it asks nothing: --confirm NAME is needed, or it is refused at once.
  tw-s3 export NAME|--all|--plan-file FILE [--format tofu|terraform|cloudformation] [--out PATH]
        Exports managed bucket settings as infrastructure code. Reads only.
  tw-s3 check [--region us-east-1 ...] [--fix-plan [--plan-dir DIR]]
        Reads every managed bucket and lists what differs from the recipe. Never changes anything;
        --fix-plan shows the calls that would repair each one (and --plan-dir saves them as plans).
  tw-s3 regions
        Shows each region in service: its KMS key, its access-log bucket, what can be made there.
  tw-s3 settings [--upgrade [--apply]]
        Shows the settings in effect. --upgrade shows the lines of the settings file that only earlier versions
        used; with --apply they become comments, after a copy of the file is made beside it.
  tw-s3 serve [--host H] [--port P] [--open] [--sample [--sample-buckets N]]
        Runs the /v1/ service a console plugs into (contract v1). Needs the console's token file
        (setting token_file); --open runs without it, on this machine only, for lab use.
        --sample serves made-up data for demos (every tab, Needs you, plan and apply) with no AWS;
        --sample-buckets N adds N more made-up buckets (up to 5000) to try the console at scale.
  tw-s3 check --save
        As check, and keeps the result for the service's pages and Now box (setting state_dir).
  tw-s3 schedule [--kind systemd|cron] [--dir DIR]
        Shows the nightly check's timer files (--dir writes them there); never installs them.
  tw-s3 openapi
        Prints the service's OpenAPI document.
  tw-s3 backup NAME daily|weekly|monthly|off [--days N] [--confirm NAME]
        Plans an AWS Backup plan for a managed bucket, with its cost (dry run unless --apply).
        off removes it (recovery points already made are kept) and needs the name typed back.
  tw-s3 cors NAME read|upload|read-upload|off [ORIGIN ...] [--confirm NAME]
  tw-s3 cors NAME
        Plans the bucket's one CORS rule: websites named by https:// address, GET/HEAD to read,
        PUT to upload (dry run unless --apply). off removes it. With no choice, shows the bucket's
        CORS rules, every one whole, and plans nothing.
  tw-s3 access-point NAME add AP [--folder F] [--mode read|read-write] [--vpc VPC_ID]
  tw-s3 access-point NAME remove AP --confirm NAME
  tw-s3 access-point NAME list
        S3 Access Points on a managed bucket: add makes one limited to a folder (read or read-write,
        only from one VPC with --vpc; named by access_point_pattern), with Block Public Access on and
        the bucket's policy delegating to this account's points. Grant on it with tw-s3 grant ...
        --access-point AP. list shows them, with points made or changed by hand, and Multi-Region
        Access Points (listed only). Dry run unless --apply.
  tw-s3 grant|revoke NAME WHO read|write|read-write|admin [--folder F] [--access-point AP]
        Gives a role, user or account access to the bucket's files, or takes it back. Dry run unless --apply.
  tw-s3 notify NAME EVENT TARGET [--folder F]
        Sends a message to a queue, topic or function when files arrive or go. Dry run unless --apply.
  tw-s3 storage NAME [CHOICE] [--folder F] [--old-version-days N] [--upload-days N]
        How files move to cheaper storage and when old versions go; with no choice, shows it. Dry run unless --apply.
  tw-s3 lock NAME [governance|compliance] [--lock-days N] [--confirm NAME]
        Object lock on a bucket that is there already; it can never be turned off again. Dry run unless --apply.
  tw-s3 scan NAME on|off [--folder F] [--confirm NAME]
        GuardDuty malware scanning of new uploads. Dry run unless --apply.
  tw-s3 network NAME only --vpce ID[,ID] | --vpc ID[,ID] [--confirm NAME]
  tw-s3 network NAME any
  tw-s3 network NAME
        Network-only access: only requests through the named VPC endpoints (or VPCs) reach the bucket;
        the tool's, backup and replication roles and AWS services are never refused. only needs the
        name typed back; any takes the rule off. With no choice, shows the rule. Dry run unless --apply.
  tw-s3 tables list [--region R]
  tw-s3 tables show NAME
  tw-s3 tables new [NAME] [--project P] --owner O --environment E --sensitivity S [--region R] [--tag K=V] [--storage standard|intelligent-tiering]
                  [--unreferenced-days N] [--noncurrent-days N | --no-file-removal] [--namespace NS] [--analytics]
  tw-s3 tables namespace NAME add NS [NS ...]
  tw-s3 tables maintenance NAME on|off [--unreferenced-days N] [--noncurrent-days N]
  tw-s3 tables analytics on|off [--region R]
  tw-s3 tables delete NAME [--confirm NAME]
        Table buckets (S3 Tables, Apache Iceberg): encryption (the region's KMS key for the sensitivities that
        need one), unreferenced file removal, namespaces, the tool's tags; the AWS analytics services
        integration (Glue catalog s3tablescatalog, IAM access mode) per region; delete only
        empty, name typed back. The tool never reads or writes table data. Dry run unless --apply.
  tw-s3 replicate NAME DEST|off [--folder F] [--account ID] [--storage-class C] [--deletes] [--existing]
                [--confirm NAME]
        Plans the bucket's one replication rule: S3 copies new objects to DEST, a managed bucket
        (any region; another account only if replication_accounts lists it). --existing also
        starts a one-time S3 Batch Replication copy of what is there. off stops copying.
  tw-s3 copy-jobs NAME
        Why the bucket's replication fails or lags, and how its one-time copies are going (reads only).
  tw-s3 tiering NAME on|off [--folder F] [--archive DAYS] [--deep DAYS] [--confirm NAME]
        Plans Intelligent-Tiering archive tiers for the bucket or a folder: objects unread for DAYS
        move to Archive Access (90-730) or Deep Archive Access (180-730) and must be restored before
        reading. on needs the name typed back. Dry run unless --apply.
  tw-s3 inventory NAME daily|weekly|off [--versions current|all]
        Plans the bucket's S3 Inventory report, written as CSV to the region's access-log bucket
        (dry run unless --apply).
  tw-s3 empty NAME [--stop] [--confirm NAME]
        Plans emptying a managed bucket: S3 itself removes every object, old version, delete marker
        and unfinished upload by lifecycle within a few days (the tool never touches objects);
        needs the name typed back. --stop puts the recipe's lifecycle back. Then delete it as usual.
  tw-s3 limit NAME GB|off
        Plans the bucket's own size limit (its TwSizeLimitGB tag; dry run unless --apply). Over it,
        the Overview and Needs you say so; nothing is blocked (S3 has no size quota).
  tw-s3 sizes
        Each bucket with a size limit: its size against the limit (reads no AWS, changes nothing).
  tw-s3 owners [--refresh]
        The owners a bucket can have, from the settings, the last check and the kept Identity Center list; --refresh
        reads that list from AWS again.
  tw-s3 setup [--block-public-access] [--kms] [--log-buckets] [--backups] [--replication] [--cost-tags]
              [--org-role] [--offline] [--machine-identity] [--apply]
  tw-s3 setup --remove-machine-identity [--delete-machine-keys] [--disable-only] [--machine ID] [--apply]
        Plans what the tool needs in the account: its narrow role, and with --kms a KMS key per
        region, with --log-buckets an access-log bucket per region, with --replication the role
        S3 copies with, with --cost-tags the tags in
        the setting cost_tags turned on in billing. Dry run unless --apply; running
        it again makes only what is missing. Prints the settings lines to add. --org-role (alone, in
        the organization's management account) plans only the read-only role that lists its accounts.
        --machine-identity also makes this computer's own sign-in as the role (a key made here, IAM
        Roles Anywhere); --remove-machine-identity takes only this computer's away again.
  tw-s3 accounts [--refresh]
        The accounts the All accounts tab covers: the settings' org_accounts, and with org_accounts_from
        = "organizations" the organization's accounts from AWS Organizations (kept, read again daily or
        with --refresh); suspended and closed accounts are left out and named (changes nothing).
  tw-s3 who NAME [--check-again]
        Who can open the bucket, from the account's permissions as last read (kept; read again with the
        nightly check or --check-again), then who can reach it: the tool's grants, other bucket-policy
        statements and IAM Access Analyzer findings in its region (reads only, changes nothing).
  tw-s3 access NAME
        How to reach the bucket: its AWS console link, S3 URI, HTTPS address, AWS CLI and boto3 lines
        to copy, who can reach it and what its KMS key asks of readers (reads only, changes nothing).
  tw-s3 tips
        Savings tips from the kept storage numbers and the last check (reads no AWS, changes nothing).
  tw-s3 reads
        Each bucket's last read, from the access-log counts the nightly check keeps; buckets no one
        read in forgotten_after_days are forgotten (reads no AWS, changes nothing).
  tw-s3 exposure
        The Exposure score of 100 from the last check: per bucket, public access blocked, own account
        only, TLS only and encrypted, weighted by exposure_weights (reads no AWS, changes nothing).
  tw-s3 history [--metric data|cost|objects|requests] [--range 90d|1y|all]
        Month-end values for the History card from the kept daily history (13 months of days, then
        one row a month): the month's end value, the same month a year before, and four stats over
        12 months (reads no AWS, changes nothing).
  tw-s3 doctor [--offline]
        What this machine and the settings still need (AWS CLI, sign-in, role, keys, console, nightly check), each
        with its next step. Changes nothing; exit 1 while something is missing. --offline leaves the sign-in out.
  tw-s3 install [--console-url URL] [--dir DIR] [--sample] [--apply]
        Plugs the tool into the free console (console ensure): makes the token file, starts the
        console if none answers (its own command), writes the tool's plug-in file. Dry run unless
        --apply; running it again changes nothing. --dir writes a systemd unit for `tw-s3 serve`.
        --sample (or the setting sample) plugs in under the sample's id, s3-sample, as serve --sample.
  tw-s3 uninstall [--account-id ID] [--stays-in-aws]
        Lists what setup and install made and how to remove each (removes nothing, reads no AWS).
  tw-s3 files NAME [FOLDER] [--versions] [--encryption] [--metadata] [--checksums] [--object-lock] [--replication]
            [--acl] [--limit N] [--after MARK] [--search WORDS] [--tag KEY[=VALUE]]
  tw-s3 get NAME KEY [DEST] [--version ID] [--overwrite]
  tw-s3 put NAME FILE [KEY]
  tw-s3 versions NAME KEY [--at TIME] [--limit N] [--after MARK]
  tw-s3 old-versions NAME [FOLDER] [--file KEY] [--days N] [--limit N]
  tw-s3 uploads NAME [FOLDER] [--limit N]
  tw-s3 link NAME KEY [--hours N] [--version ID]
  tw-s3 rm NAME KEY [--for-good] [--confirm KEY]
  tw-s3 rm NAME FOLDER --folder [--confirm FOLDER]
  tw-s3 restore NAME KEY VERSION
  tw-s3 restore NAME --deleted NOTE
  tw-s3 class NAME KEY CLASS [--apply]
        Files on YOUR OWN sign-in (--profile), never the tool's role (refused if the sign-in is that role):
        list a folder (name, size, storage class, modified; --versions every version; --encryption how
        each file is encrypted, --metadata its content type, encoding, cache control and user metadata,
        --checksums the checksum S3 keeps for it,
        --replication whether S3 copied it to the other bucket, --tag only files with that tag, --acl each file's own
        ACL where ACLs are on, with those open to anyone flagged), download (checksum checked; in byte ranges when big, a cut one goes on from where it stopped), upload (in parts when large, checksum checked), a share link (presigned GET; 24 hours by
        default, at most share_link_max_hours; nothing is made public), delete (a delete marker only, the
        name typed back; refused where versioning is off or paused, unless --for-good) and bring an older version back (a copy).
        rm --folder deletes everything in a folder, says which files S3 refused and writes an undo note; restore
        --deleted brings the files of that note back. class moves one file to another storage class: minimum days, fees
        and the way back first, the change with --apply. --sample uses made-up files.

Every command takes --json (one JSON document on standard output), --settings FILE and
--profile NAME. Exit codes: 0 ok, 1 refused or failed, 2 wrong usage, 3 differences found.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shlex
import signal
from contextlib import suppress
from dataclasses import replace
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Sequence, TextIO

from tidewater_toolkit.cli import (
    EXIT_DIFFERS,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_USAGE,
    NoAws,
    apply_exit,
    ask_typed_name,
    emit as kit_emit,
)
from tidewater_toolkit.cli import result_text as kit_result_text
from tidewater_toolkit.cli import fail as kit_fail
from tidewater_toolkit import schedule as kit_schedule
from tidewater_toolkit import serve as kit_serve

from .express_name import is_express
from .redact import clean, diagnostic
from . import mark as MARK
from . import batch_jobs as JOBS
from . import check_log as CHECK_LOG
from . import copy_status as COPY_STATUS
from . import replication_health as COPIES
from . import doctor as DOCTOR
from . import door as DOOR
from . import paused as PAUSED
from . import nightly as NIGHTLY
from . import stopping as STOPPING
from . import express
from . import uninstall as UNINSTALL
from . import upgrade as UPGRADE


def result_text(result: Any) -> str:
    """The kit's lines, then the planned calls never made and where the undo note is."""
    # The kit ends a failed call's line with AWS's code; the Result line says why in words.
    lines = [re.sub(r"(?m)^(  \w+: failed) \([^()]*\)$", r"\1", kit_result_text(result))]
    lines += [f"  {op}: not made" for op in getattr(result, "not_made", [])]
    if getattr(result, "undo_file", ""):
        lines.append(f"Undo note (what was made, and how to go back): {result.undo_file}")
    if found := getattr(result, "support", None):     # under the result, never in its words
        lines.append(f"  {TR.support_words(found)}")
    return "\n".join(lines)
from . import refusals as REFUSALS
from .sample import SCALE_MAX, Sample, sample_plugin_id
from tidewater_toolkit.aws import SIGNED_OUT
from tidewater_toolkit.files import NotSaved
from tidewater_toolkit.measure import and_words
from . import trouble as TR
from . import account_guard as GUARD
from . import as_found as AS_FOUND
from . import view_only as VIEW
from . import stop_managing as STOP
from . import asked as ASKED
from . import shown as NAMES
from . import name_free as NAME_FREE
from . import plan_words as WORDS

from . import __version__
from .backups import plan_backup
from . import cors as CORS_VIEW
from .cors import plan_cors
from . import access_points as AP
from . import goback as GOBACK
from . import undo as UNDO
from . import network as NET
from . import tables as TABLES
from . import tag_filter as TAG_FILTER
from .replication import copy_roles, plan_replication
from .tiering import plan_inventory, plan_tiering
from .events import plan_notify
from .grants import plan_access
from .apply import GOES_ON, apply_plan, compliance_lock, needs_name
from .aws import AwsAccess
from .change import check_name, locate, plan_adopt, plan_change, plan_delete
from .empty import plan_empty
from .lock import plan_lock
from . import export
from .check import CheckStopped, check, list_buckets
from .plan import ACCOUNT_PLACEHOLDER, Plan, PlanError
from .recipe import (BucketRequest, CODE_RE, PlanRefused, bucket_name, build_plan, layout_folders, new_code, new_tag_problem,
                     parse_retention, tags_for)
from .keep import StateFolderError, why as why_not
from .state import CUT_SHORT, State, plural, when_text
from . import reach as REACH
from . import public_why as WHY
from . import access as ACCESS
from . import tips as TIPS
from . import acl as ACL
from . import exposure as EXPOSURE
from . import forgotten as FORGOTTEN
from . import outside
from . import history as HISTORY
from . import months as MONTHS
from . import limits as LIMITS
from . import class_moves as CLASSES
from . import next_days as NEXT
from . import not_in_use as UNUSED
from . import file_acl as FILE_ACL
from . import files as FILES
from . import denies as DENY
from . import key_health as KEYS
from . import region_keys as RK
from . import many as MANY
from . import plain_term as TERM
from . import last_good as LAST_GOOD
from .retries import passing
from .region_off import is_off, region_off, region_trouble
from . import old_versions as OLD
from . import versions as VERSIONS
from . import unread as UNREAD
from . import uploads as UPLOADS
from . import whose as WHOSE
from . import systemtags as SYSTEM
from . import tags as TAGS
from . import partitions as PARTITIONS
from . import storage_card as STORAGE
from .verify import default_encryption, describe, error_code, rules_text, tag_side
from . import setup_steps as SETUP_STEPS
from . import sudo_sign_in as SUDO
from .setup import (
    WOULD_STOP, AliasListingError, SetupAccess, apply_setup, plan_machine_undo, plan_org_role, plan_setup, settings_text,
)
from .setup_words import role_words, setup_parts
from .new_words import new_lines
from .settings import (ANY_REGION, REGION_RE, AdminOnly, Settings, SettingsError, close_saved_files, region_table,
                       settings_path)

# The command line itself (every command, option and help text) is in cli_parser.py, which loads none of the above:
# tw-s3 --help is answered from there, before this module is loaded (start.py).
from .cli_parser import UsageError, _parser

__all__ = ["EXIT_DIFFERS", "EXIT_FAILED", "EXIT_OK", "EXIT_USAGE", "main"]


def _usage(argv: Sequence[str] | None, out: TextIO, e: UsageError) -> int:
    """Exit 2 for a wrong command line. With --json, one JSON document {"status": "error", "error": "usage"} on
    standard output; otherwise argparse's own usage line and error on standard error."""
    words = list(sys.argv[1:] if argv is None else argv)
    if "--json" in words[:words.index("--")] if "--" in words else "--json" in words:
        doc = {"status": "error", "error": "usage",
               "message": REFUSALS.one_line(f"{e.message}. Run {e.parser.prog} --help to see how it is used.")}
        out.write(json.dumps(doc, indent=2) + "\n")
        raise SystemExit(EXIT_USAGE)
    if not words:   # just "tw-s3", as someone new types it: where to start, not only what was wrong
        sys.stderr.write(e.parser.format_usage() + START_HERE)
        raise SystemExit(EXIT_USAGE)
    argparse.ArgumentParser.error(e.parser, e.message)   # usage and the error on standard error, exit 2
    raise SystemExit(EXIT_USAGE)  # pragma: no cover (error exits)


START_HERE = """tw-s3 needs a command. New here? Start with one of these (none changes anything):
  tw-s3 doctor           what this machine still needs, and the next step
  tw-s3 setup --offline  a preview of what setup makes in AWS, with no sign-in
  tw-s3 serve --sample   the pages with made-up data, with no AWS
  tw-s3 --help           every command
"""


def _aws_message(args: argparse.Namespace, error: NoAws) -> str:
    # The toolkit wraps session errors, sometimes twice for a role switch.
    cause = error.__cause__
    if clock := TR.clock_words(error):      # else a clock that is off reads as a sign-in that ran out
        return clock
    while cause is not None:
        code = error_code(cause)
        if code == "ProfileNotFound":
            return FILES.profile_missing(args.profile)
        if TR.trouble_words(code) == SIGNED_OUT or code == "SignatureDoesNotMatch":
            profile = args.profile or os.getenv("AWS_DEFAULT_PROFILE") or os.getenv("AWS_PROFILE")
            if not profile and code == "NoCredentialsError":
                # setup and new can be previewed with no sign-in at all: said where that is what was asked for
                offline = args.command in ("setup", "new") and not args.apply
                return ("No AWS sign-in found. Run aws sso login --profile NAME then retry with --profile NAME. "
                        "First time here? tw-s3 doctor shows what is missing"
                        + ("; --offline previews without AWS" if offline else ""))
            profile = profile or "default"
            name = shlex.quote(profile) if profile.isprintable() else "NAME"
            return f"AWS sign-in is missing or expired. Run aws sso login --profile {name}"
        cause = cause.__cause__
    return str(error)


def _own_sign_in(args: argparse.Namespace, text: str, command_follows: bool = False) -> str:
    """The words for a sign-in that ran out, with the person's own profile in the command that renews it. Where the
    command that carries on follows, in the text or after it, that one comes next, not a second try of the same."""
    profile = args.profile or os.getenv("AWS_DEFAULT_PROFILE") or os.getenv("AWS_PROFILE")
    name = shlex.quote(profile) if profile and profile.isprintable() else "NAME"
    command_follows = command_follows or re.search(r"\b([Cc]arry on (with|from there)|to start over):", text)

    def said(m: re.Match[str]) -> str:
        words = m[0].removesuffix(m["then"]) if command_follows else m[0]
        return words.replace("--profile NAME", f"--profile {name}")
    return TR.SIGN_IN_RAN_OUT.sub(said, text)


def _options(args: argparse.Namespace) -> str:
    """--sample, --profile and --settings as the person gave them, for a command to copy; "" when none was."""
    return ("--sample " if args.sample else "") + (
        f"--profile {FILES.shell_word(args.profile)} " if args.profile else "") + (
        f"--settings {FILES.shell_word(args.settings)} " if args.settings else "")


def _same_command(args: argparse.Namespace, resume: bool = False) -> str:
    """The files command that carries on what this one began, whole and ready to copy. resume: an upload in parts goes on
    with --resume, which keeps the size of its parts."""
    word, flags, names = FILES.shell_word, "", [args.bucket]
    if args.command == "put":
        flags = "--resume " if resume else f"--part-size {args.part_size} " if args.part_size is not None else ""
        names += [args.file, *([args.key] if args.key else [])]
    elif args.command == "get":
        flags = ("--overwrite " if args.overwrite else "") + (
            f"{word('--version=' + args.version_id)} " if args.version_id else "") + (
            f"--agree-to-pay {word(args.agree_to_pay)} " if args.agree_to_pay else "")
        names += [args.key, *([args.dest] if args.dest else [])]
    elif args.command == "rm":
        flags = ("--folder " if args.folder else "") + ("--for-good " if args.for_good else "")
        names += [args.key]
    elif args.command == "class":
        flags = "--apply " if args.apply else ""
        names += [args.key, args.to_class]
    elif args.deleted:
        flags = f"--deleted {word(args.deleted)} "
    else:
        flags = "--for-good " if args.for_good else ""
        names += [args.key, args.version_id]
    return f"tw-s3 {args.command} {flags}{_options(args)}{FILES._names(*names)}"


NOT_DONE = {"get": "Nothing was downloaded.", "put": "Nothing was uploaded.", "rm": "Nothing was deleted.",
            "restore": "Nothing was changed.", "class": "Nothing was changed."}


def _nothing_done(args: argparse.Namespace, e: Exception) -> str:
    """A sign-in that ran out, or an AWS too busy or out of reach, before the command changed anything: that, and the
    command to run once it is over."""
    resume = args.command == "put" and args.resume
    nothing = "Nothing more was sent, and S3 keeps any parts it has." if resume else NOT_DONE[args.command]
    return f"{TR.own_why(e)}{TR.tries(e)} {nothing} Carry on with: {_same_command(args, resume)}"


def _shown(args: argparse.Namespace, text: str) -> str:
    """A plan's text as the person asked for it: the exact AWS calls only with --details."""
    return text if getattr(args, "details", False) else WORDS.brief(text)


def emit(args: argparse.Namespace, out: TextIO, doc: dict[str, Any], text: str) -> int:
    """Print a command's result as text or JSON. What reports a failure has secrets and account numbers taken out first."""
    text = _shown(args, text)
    # Some commands return a report on failure. A scheduled check also goes to the service log.
    if (doc.get("status") in ("failed", "refused", "stopped", "error", "needs-console", "unclear")
            or args.command == "doctor" or (args.command == "check" and args.save)
            or doc.get("problem") or (args.command == "setup" and args.apply and doc["plan"]["refused"])):
        if args.json:
            doc = diagnostic(doc)
        else:
            text = clean(text)
    return kit_emit(args, out, doc, text)


def fail(args: argparse.Namespace, out: TextIO, err: TextIO, kind: str, message: str,
         problems: dict[str, str] | None = None) -> int:
    """A refusal or error in one plain line: what went wrong, then how to fix it (refusals.plain). Field problems
    are one line each, "Refused: FIELD: WORDS. STEP"; other errors "Error (KIND): WORDS. STEP". --json: the
    same words as message, and the problems with their steps."""
    if getattr(args, "command", "") in FILE_COMMANDS:
        message = _own_sign_in(args, message)
    if problems:
        problems = diagnostic(REFUSALS.plain_problems(problems))
        message = REFUSALS.line(problems)
    else:
        message = clean(REFUSALS.plain(message, kind))
    # An AWS answer behind the error (the one being handled): its request ID and time go under details, for a support
    # case, never in the message.
    found = TR.support(sys.exc_info()[1])
    if found and getattr(args, "json", False):
        doc: dict[str, Any] = {"status": "error", "error": kind, "message": message}
        if problems:
            doc["problems"] = problems
        out.write(json.dumps(TR.with_support(doc, found), indent=2) + "\n")
        return EXIT_FAILED
    if getattr(args, "json", False) or not problems:
        code = kit_fail(args, out, err, kind, message, problems)
    else:
        err.write("".join(f"Refused: {k}: {v}\n" for k, v in problems.items()))
        code = EXIT_FAILED
    if found:
        err.write(f"  {TR.support_words(found)}\n")
    return code


def main(argv: Sequence[str] | None = None, aws: Any = None, out: TextIO | None = None,
         err: TextIO | None = None, inp: TextIO | None = None, files: Any = None) -> int:
    """aws: an object with account_id() and s3(region); tests pass a stubbed one. inp: where a typed
    confirmation is read from (standard input by default). files: the own sign-in for the files commands
    (a FilesAccess; tests pass a stubbed one)."""
    if out is not None and err is not None:
        return _main(argv, aws, out, err, inp, files)
    # The command's own output: readable in any locale, and never stopped by a closed pipe or a full disk (plain_term.py).
    out = TERM.Kept(sys.stdout) if out is None else out
    err = TERM.Kept(sys.stderr) if err is None else err
    try:
        code = _main(argv, aws, out, err, inp, files)
    except SystemExit as e:             # --help and --version end this way
        if e.code is None or isinstance(e.code, int):
            e.code = TERM.finish(e.code or 0, out, err, EXIT_FAILED)
        raise
    return TERM.finish(code, out, err, EXIT_FAILED)


def _main(argv: Sequence[str] | None, aws: Any, out: TextIO, err: TextIO, inp: TextIO | None, files: Any) -> int:
    inp = inp or sys.stdin
    try:
        args = _parser().parse_args(argv)
        if args.command == "restore":
            _restore_words(args)
    except UsageError as e:
        return _usage(argv, out, e)
    try:
        # What sets up, takes away or rewrites goes by the file itself; doctor names what is wrong with it.
        itself = args.command in ("doctor", "setup", "uninstall") or (args.command == "settings" and args.upgrade)
        settings, damage, copies = LAST_GOOD.load(args.settings, keep=not itself and not getattr(args, "sample", False))
        if damage and itself:
            raise SettingsError(damage)
    except AdminOnly as e:              # doctor too: it could look at nothing here, and sudo is the step
        return fail(args, out, err, "settings", str(e))
    except SettingsError as e:
        if args.command == "doctor":   # settings that cannot be read are one of the things it looks for
            _only_with_a_saved_sign_in(args, Settings())
            _off_for_now(args, Settings())
            return _doctor(args, None, REFUSALS.plain(str(e), "settings"), aws, out, err)
        return fail(args, out, err, "settings", str(e))
    except Exception as e:
        return _other_error(args, out, err, e)
    if not (args.command == "settings" and args.upgrade):
        err.write(clean(UPGRADE.notes(args.settings)))
    args.settings_damage = _damage_words(damage, copies) if damage else ""
    if damage:
        err.write(clean(args.settings_damage) + "\n")
    _only_with_a_saved_sign_in(args, settings)
    _off_for_now(args, settings)
    try:
        if args.command in FILE_COMMANDS:
            return _files(args, settings, files, out, err, inp)
        args.own_files = files
        return _run(args, settings, aws, out, err, inp)
    except FILES.FilesInterrupted as e:     # Ctrl-C in a download that keeps what came: said by the download itself
        return fail(args, out, err, "stopped", str(e))
    except FILES.FilesRefused as e:
        return fail(args, out, err, "refused", str(e))
    except (FILES.FilesUnclear, FILES.FilesStopped, FILES.FilesMismatch) as e:
        return fail(args, out, err, "aws", str(e))
    except PlanRefused as e:
        return fail(args, out, err, "refused", str(e), problems=e.problems)
    except PlanError as e:
        return fail(args, out, err, "plan", str(e))
    except DOOR.OffForNow as e:
        return fail(args, out, err, "off", str(e))
    except NoAws as e:
        if DOOR.off_in(e):
            return fail(args, out, err, "off", DOOR.OFF)
        message = _aws_message(args, e)
        if args.command == "link":
            message = message.rstrip(".") + ". No link was made."
        return fail(args, out, err, "aws", message)
    except StateFolderError as e:
        return fail(args, out, err, "file", f"The state folder {e.filename} cannot be written: {e.why}. Make room there or "
                    "correct the folder's permissions, then try again.")
    except OSError as e:
        if not e.filename:   # not a file or folder (a socket, say): as any other error below
            return _other_error(args, out, err, e)
        # A plan file, plan folder or --dir that cannot be written or read: one plain line (or the JSON error),
        # never a traceback.
        return fail(args, out, err, "file", file_message(e))
    except Exception as e:
        return _other_error(args, out, err, e)
    except KeyboardInterrupt as e:
        return _interrupted(args, out, err, e)


EXIT_INTERRUPTED = 130      # what a shell gives a command ended by Ctrl-C


def _interrupted(args: argparse.Namespace, out: TextIO, err: TextIO, e: KeyboardInterrupt) -> int:
    """Ctrl-C: where it stopped, in plain words, and never a traceback. said: put on the
    error by what was under way, which knows best. Its kind is stopped: no refusal, and no AWS error."""
    changes = args.command in ("apply", "put", "rm", "restore", "class", "delete") or getattr(args, "apply", False)
    words = getattr(e, "said", "") or ("What was under way may or may not have been made: look at what is there first." if changes
                                       else "Nothing was changed.")
    fail(args, out, err, "stopped", f"You stopped it (Ctrl-C). {words}")
    return EXIT_INTERRUPTED


def _damage_words(damage: str, copies: list[Path]) -> str:
    """One line: what is wrong with a settings file, and that its last good copy counts until it is put right."""
    return (f"{REFUSALS.one_line(damage).rstrip('. ')}. Until that is put right, tw-s3 goes on with the last good copy: "
            f"{' and '.join(str(p) for p in copies)}")


def _restore_words(args: argparse.Namespace) -> None:
    """restore takes KEY and VERSION, or --deleted alone; argparse cannot say that by itself."""
    missing = [word for word, given in (("KEY", args.key), ("VERSION", args.version_id)) if not given]
    if args.deleted and len(missing) < 2:
        raise UsageError(args.own_parser, f"argument {'--deleted'}: not allowed with argument {'KEY'}")
    if args.deleted and args.for_good:
        raise UsageError(args.own_parser, "argument --for-good: not allowed with argument --deleted")
    if missing and not args.deleted:
        raise UsageError(args.own_parser, f"the following arguments are required: {', '.join(missing)}")


FILE_COMMANDS = ("files", "get", "put", "uploads", "versions", "old-versions", "link", "rm", "restore", "class")
TABLE_USAGE = {"list": "tw-s3 tables list [--region R]", "show": "tw-s3 tables show NAME",
               "new": "tw-s3 tables new NAME --owner O --environment E --sensitivity S (NAME can be left out with --project P)",
               "namespace": "tw-s3 tables namespace NAME add NS [NS ...]",
               "maintenance": "tw-s3 tables maintenance NAME on|off", "analytics": "tw-s3 tables analytics on|off",
               "delete": "tw-s3 tables delete NAME"}
OWN_SIGN_IN_REFUSED = ("AccessDenied", "403", "AllAccessDisabled")


def _own_files(args: argparse.Namespace, settings: Settings, files: Any, made_up: bool) -> tuple[Any, Any]:
    """The person's own sign-in for files, and the sample to close afterwards (None outside sample mode)."""
    if files is not None:
        return files, None
    if not made_up:
        DOOR.check_off()
        _service_files(args)
        return FILES.FilesAccess(args.profile, settings), None
    sample = Sample(settings)
    world = sample.aws.world
    made = FILES.SampleFilesAccess(world.account, list(world.buckets), sample.now(),
                                   {n: p["files"] for n, p in world.profiles.items() if p.get("files")},
                                   {n: default_encryption(b["config"].get("encryption")) for n, b in world.buckets.items()},
                                   copy_roles({n: b["config"].get("replication") for n, b in world.buckets.items()}),
                                   {n: b["config"].get("lifecycle") for n, b in world.buckets.items()},
                                   key_states=world.key_states,
                                   regions={n: b["region"] for n, b in world.buckets.items()})
    made.files.requester_pays = {n for n, b in world.buckets.items()
                                 if (b["config"].get("request_payment") or {}).get("Payer") == "Requester"}
    made.files.acls_on = {n for n, b in world.buckets.items() if WHOSE.on(sample.aws.s3(b["region"]), n, world.account)}
    # A bucket whose versioning was paused by hand (the sample's scratch bucket) answers as S3 does then; its made-up
    # files were written while versioning was on, so they keep their IDs.
    made.files.versioning.update({n: "Suspended" for n, b in world.buckets.items()
                                  if (b["config"].get("versioning") or {}).get("Status") == "Suspended"})
    # A bucket with object lock on answers as S3 does then (an upload gets its default retention), and holds the
    # sample's one file under retention and a legal hold.
    for n, b in world.buckets.items():
        made.files.lock_as(n, b)
    # Block Public Access as the made-up buckets have it, and the sample's one file with an ACL open to anyone, in the
    # bucket found with ACLs on and no block of its own: files --acl flags it there.
    made.files.public_acls_let_in = {n for n, b in world.buckets.items()
                                     if not (b["config"].get("pab") or {}).get("IgnorePublicAcls")}
    if FILES.SAMPLE_OPEN_IN in made.files.acls_on:
        made.files.open_file(FILES.SAMPLE_OPEN_IN)
    return made, sample


def _next_days(args: argparse.Namespace, plan: Plan, aws: Any, settings: Settings) -> Plan:
    """The plan with what its lifecycle rules move or expire in the next 30 days, and the money, as its last notes."""
    asked = getattr(args, "count_files", False)
    if not NEXT.applies(plan):
        return NEXT.with_notes(plan, ["No files were counted: this plan changes no lifecycle rule."]) if asked else plan
    if not asked:
        return NEXT.with_limits(plan, settings.state_dir, datetime.now(timezone.utc).date())
    files, sample = _own_files(args, settings, getattr(args, "own_files", None), bool(getattr(aws, "sample", False)))
    try:
        owner = files.who()["account"]
        if owner != plan.account_id:
            raise FILES.FilesRefused("Your own sign-in is for another account than this bucket's, so its files cannot be counted. "
                                     "Nothing was changed. Sign in to the bucket's account, or leave out --count-files.")
        client = files.client("s3", plan.region)
        now = client.now if getattr(files, "sample", False) else datetime.now(timezone.utc)
        return NEXT.with_notes(plan, NEXT.count(plan, client, owner, now))
    finally:
        if sample is not None:
            sample.close()


def _files(args: argparse.Namespace, settings: Settings, files: Any, out: TextIO, err: TextIO, inp: TextIO) -> int:
    """tw-s3 files, get, put, uploads, versions, old-versions, link, rm, restore and class: always on the person's own sign-in."""
    if args.command == "rm" and args.confirm is None and not args.json and no_terminal(inp):
        # never asked where nobody can type (a page, a script): refused at once, before any sign-in or read
        raise FILES.FilesRefused(f"There is no terminal to type the {'folder' if args.folder else 'file'}'s name in, so nothing was deleted; "
                                 f"add --confirm {FILES.shell_word(args.key)} to delete it.")
    ASKED.file_bucket(args.bucket)
    if getattr(args, "folder", False):      # rm --folder: KEY is a folder
        ASKED.file_words(folder=args.key)
    else:
        ASKED.file_words(args.file if args.command == "old-versions" else getattr(args, "key", ""), getattr(args, "prefix", ""))
    if args.command == "files":
        args.tag = ASKED.file_tags(args.bucket, args.tag)
    ASKED.agree_to_pay(args.bucket, getattr(args, "agree_to_pay", ""))
    files, sample = _own_files(args, settings, files, args.sample or settings.sample)
    try:
        return _files_run(args, settings, files, out, err, inp)
    except FILES.FilesRefused:
        raise
    except (FILES.FilesUnclear, FILES.FilesStopped, FILES.FilesMismatch):
        raise
    except Exception as e:
        if args.command in NOT_DONE and not isinstance(e, NoAws) and FILES.sign_in_ended(e):
            return fail(args, out, err, "aws", _nothing_done(args, e))
        if reason := _key_refusal(args, files, e):
            return fail(args, out, err, "aws", reason)
        code = error_code(e)
        if args.command in NOT_DONE and not isinstance(e, NoAws) and passing(code):
            return fail(args, out, err, "aws", _nothing_done(args, e))
        response = getattr(e, "response", None)
        if args.command == "link":
            said = FILES.link_trouble(e)
            if said:
                return fail(args, out, err, "aws", said)
        if args.command in ("rm", "restore", "class") and (reason := FILES.lock_refusal(e)):
            return fail(args, out, err, "aws", reason)
        if isinstance(response, dict) and code in OWN_SIGN_IN_REFUSED:
            if reason := DENY.own_refusal(e, args.command):       # a grant would not help: say who can take it away
                return fail(args, out, err, "aws", reason)
            hint = _pays_hint(args, files)      # "" for a bucket of the person's own account
            if not hint and code in ("AccessDenied", "403") and (reason := _other_owner(args, files)):
                return fail(args, out, err, "aws", reason)
            if not hint and code == "AccessDenied" and args.command in ("get", "put", "restore", "class"):
                hint = _maybe_key(args, files)
            if args.command == "link":
                return fail(args, out, err, "aws", f"Your own sign-in may not do that on {args.bucket}. Ask "
                            "the bucket's owner for access (tw-s3 grant, or the Access card). No link was made."
                            + hint)
            return fail(args, out, err, "aws", f"Your own sign-in may not do that on {args.bucket}. Ask "
                        "the bucket's owner for access (tw-s3 grant, or the Access card). Nothing was changed."
                        + hint)
        raise
    finally:
        if sample is not None:
            sample.close()


def _key_refusal(args: argparse.Namespace, files: Any, e: Exception) -> str | None:
    """When a files command was refused because of the bucket's KMS key, one plain answer with the fix and what was not
    done. Best effort: whatever the key lookup meets, the AWS words
    in trouble.py still stand when S3 named a KMS code."""
    if not KEYS.is_kms_refusal(e):
        return None
    reason: str | None = None
    try:
        account = files.who()["account"]
        payer = getattr(args, "agree_to_pay", "")
        owner = payer if payer and payer != account else account
        region = FILES.bucket_region(files.client("s3", files.home_region()), args.bucket, owner)
        s3 = files.client("s3", region)
        reason = KEYS.explain(e, s3, args.bucket, owner, kms_for=lambda r: files.client("kms", r), region=region,
                             account=owner)
    except Exception:
        if KEYS.is_kms_refusal(e):
            reason = TR.code_words(KEYS.kms_code(e))
    if not reason:
        return None
    where = args.bucket
    key = FILES._visible(getattr(args, "key", "") or "")
    if args.command == "put":
        return f"The upload to {where} was refused, and nothing was uploaded: {reason}"
    if args.command == "get":
        return f"Could not download {key} from {where}, and nothing was downloaded: {reason}"
    if args.command == "restore":
        return f"Could not restore {key} in {where}, and nothing was changed: {reason}"
    if args.command == "class":
        return f"Could not change the storage class of {key} in {where}, and nothing was changed: {reason}"
    if args.command == "link":
        return f"No link was made for {key} in {where}, as it would not open: {reason}"
    return f"Could not read {where}: {reason}"


def _maybe_key(args: argparse.Namespace, files: Any) -> str:
    """For a refusal without a reason: the bucket's KMS key as a possible one, when it does not work; else ""."""
    if getattr(args, "agree_to_pay", ""):
        return ""
    try:
        owner = files.who()["account"]
        region = FILES.bucket_region(files.client("s3", files.home_region()), args.bucket, owner)
        return KEYS.maybe_key(files.client("s3", region), args.bucket, owner, lambda r: files.client("kms", r), region)
    except Exception:
        # The docstring: a possible reason only; without it the refusal is told as S3 gave it.
        return ""


def _other_owner(args: argparse.Namespace, files: Any) -> str:
    """For a file S3 refused to open: that it is another account's, when it is (whose.py); else ""."""
    if args.command not in ("get", "link", "restore", "class") or not args.key or getattr(args, "agree_to_pay", ""):
        return ""
    try:
        owner = files.who()["account"]
        region = FILES.bucket_region(files.client("s3", files.home_region()), args.bucket, owner)
        client = files.client("s3", region)
    except Exception:
        # The docstring: a possible reason only; without it the refusal is told as S3 gave it.
        return ""
    return WHOSE.why_refused(client, args.bucket, owner, args.key, getattr(args, "version_id", "") or "")


def _pays_hint(args: argparse.Namespace, files: Any) -> str:
    """For a refused listing or download: whether Requester Pays may be why, and the command that agrees to pay."""
    word = FILES.shell_word
    if getattr(args, "agree_to_pay", ""):
        return (" You agreed to pay, so that is not the reason: its owner has not let you in, or the bucket does not belong to the "
                "account you gave with --agree-to-pay.")
    if args.command == "files":
        command = "aws s3 ls " + word(f"s3://{args.bucket}/{args.prefix}")
    elif args.command == "get":
        dest = word(args.dest or args.key.rpartition("/")[2] or ".")
        command = f"aws s3 cp {word(f's3://{args.bucket}/{args.key}')} {dest}"
        if args.version_id:
            command = (f"aws s3api get-object --bucket {word(args.bucket)} {word('--key=' + args.key)} "
                       f"{word('--version-id=' + args.version_id)} {dest}")
    else:
        return ""
    return FILES.pays_hint(files, args.bucket, command + " --request-payer requester")


def _files_run(args: argparse.Namespace, settings: Settings, files: Any, out: TextIO, err: TextIO,
               inp: TextIO) -> int:
    if args.command == "link":
        FILES.link_hours(args.hours, settings)     # wrong hours refused before any AWS call
    if args.command == "versions" and args.at:
        VERSIONS.moment(args.at)
    deleted = None
    if args.command == "restore" and args.deleted:      # a note that cannot be used: before AWS is asked
        deleted = MANY.read_note(args.deleted, settings.state_dir)
        MANY.check_note(args.deleted, deleted, args.bucket)
    owner = files.who()["account"]
    if not getattr(files, "sample", False):
        GUARD.check_account(settings, owner)
    example = bool(getattr(files, "sample", False))
    payer = getattr(args, "agree_to_pay", "")
    agreed = bool(payer) and payer != owner      # the bucket's own account never needs to agree
    if agreed and example:
        raise FILES.FilesRefused("The made-up account has no bucket of another account to pay for: leave out --agree-to-pay.")
    owner = payer if agreed else owner
    region = FILES.bucket_region(files.client("s3", files.home_region()), args.bucket, owner)
    client = files.client("s3", region)
    if agreed:
        client = FILES.Agreed(client)
    FILES.remember_key_context(client, bucket=args.bucket, region=region,
                               kms_for=lambda r: files.client("kms", r))
    note = ("\n" + FILES.SAMPLE_NOTE) if example else ""
    if args.command == "files":
        if not 1 <= args.limit <= FILES.PAGE_MAX:
            raise FILES.FilesRefused(f"Give --limit from 1 to {FILES.PAGE_MAX}.")
        acls = None if agreed else WHOSE.on(client, args.bucket, owner)     # another account's setting is not ours to read
        doc = FILES.list_files(client, args.bucket, owner, args.prefix, versions=args.versions, limit=args.limit,
                               after=args.after, search=args.search, owners=bool(acls))
        doc["acls_on"] = acls
        if args.tag:
            TAG_FILTER.narrow(client, args.bucket, owner, doc, args.tag)     # first: the rest asks only about what is left
        if acls:
            WHOSE.mark(client, args.bucket, owner, doc)
        if args.encryption or args.metadata or args.checksums or args.object_lock or args.replication:
            FILES.add_details(client, args.bucket, owner, doc, encryption=args.encryption, object_lock=args.object_lock,
                              replication=args.replication, metadata=args.metadata, checksums=args.checksums)
            if args.replication:
                COPY_STATUS.mark_late(doc, client.now if example else datetime.now(timezone.utc))
        if args.acl:
            FILE_ACL.add(client, args.bucket, owner, doc, own=not agreed)
        doc.update({"region": region, "example": example, "searched": bool(args.search), "agreed_to_pay": agreed,
                    "requester_pays": client.charged if agreed else FILES.requester_pays(client, args.bucket, owner)})
        return emit(args, out, doc, FILES.list_text(doc, args.limit))
    if args.command == "get":
        doc = FILES.get_file(client, args.bucket, owner, args.key, args.dest, version_id=args.version_id,
                             overwrite=args.overwrite, again=_same_command(args))
        if agreed:
            doc.update({"agreed_to_pay": True, "requester_pays": client.charged})
        return emit(args, out, {**doc, "example": example}, FILES.get_text(doc) + note)
    if args.command == "put":
        doc = FILES.put_file(client, args.bucket, owner, args.file, args.key, part_mb=args.part_size, resume=args.resume,
                             again=_same_command(args, resume=True), start=_same_command(args), say=lambda line: None if args.json else err.write(clean(line) + "\n"))
        return emit(args, out, {**doc, "example": example}, FILES.put_text(doc) + note)
    if args.command == "versions":
        doc = VERSIONS.look(client, args.bucket, owner, region, args.key, limit=args.limit, after=args.after, at=args.at,
                            now=client.now if example else None)
        doc["example"] = example
        return emit(args, out, doc, VERSIONS.text(doc, args.limit))
    if args.command == "old-versions":
        doc = OLD.look(client, args.bucket, owner, region, args.prefix, key=args.file, limit=args.limit,
                       days=settings.old_version_days if args.days is None else args.days, now=client.now if example else None)
        doc["example"] = example
        return emit(args, out, doc, OLD.text(doc, args.limit))
    if args.command == "uploads":
        doc = UPLOADS.list_uploads(client, args.bucket, owner, region, args.prefix, limit=args.limit,
                                   now=client.now if example else None)
        doc["example"] = example
        return emit(args, out, doc, UPLOADS.uploads_text(doc, args.limit))
    if args.command == "link":
        doc = FILES.share_link(client, args.bucket, owner, args.key, args.hours, settings,
                               now=datetime.now(timezone.utc), sign_in_ends=files.sign_in_ends(),
                               version_id=args.version_id, kind=files.sign_in_kind())
        return emit(args, out, {**doc, "example": example}, FILES.link_text(doc) + note)
    if args.command == "rm" and args.folder:
        return _rm_folder(args, settings, client, owner, region, example, out, err, inp)
    # Made-up files are gone when the command ends, so there is no place in them to keep.
    keep = "" if args.sample or settings.sample else settings.state_dir
    if deleted is not None:
        doc = MANY.restore_files(client, args.bucket, owner, args.deleted, deleted, keep=keep,
                                 say=lambda line: None if args.json else err.write(clean(line) + "\n"))
        _how_to_go_on(args, doc, "restored")
        emit(args, out, {**doc, "example": example}, MANY.restore_text(doc) + note)
        return EXIT_OK if doc["status"] == "restored" else EXIT_FAILED
    if args.command == "rm":
        preview = FILES.delete_preview(client, args.bucket, owner, args.key, for_good=args.for_good)
        confirm = args.confirm
        if confirm is None:
            if args.json:
                raise FILES.FilesRefused(f"with --json, give --confirm {FILES.shell_word(args.key)}")
            out.write(preview["words"] + "\n")
            err.write(clean(f"Type the file's name to delete it{' for good' if args.for_good else ''} "
                            f"({FILES._visible(args.key)}), or press Enter to stop: "))
            err.flush()
            typed = (inp.readline() or "").rstrip("\r\n")
            # Spaces around a name count when the file has them; a control character is typed as it is shown.
            confirm = args.key if typed in (args.key, FILES._visible(args.key)) else typed.strip()
            if not confirm:
                out.write("Stopped: nothing was deleted.\n")
                return EXIT_FAILED
        if confirm != args.key:
            raise FILES.FilesRefused(f"The name typed back ({confirm}) is not {args.key}; nothing was deleted.")
        doc = FILES.delete_file(client, args.bucket, owner, args.key)
        if preview["lock_note"]:
            doc["notes"] = [preview["lock_note"]]
            if args.confirm is not None:
                note = " " + preview["lock_note"] + note
        if args.key.endswith("/"):
            note = " Files in the folder stay." + note
        look = FILES.look_command(args.bucket, args.key)
        kept = (f"a delete marker; every version is kept: {look} lists them"
                + ("" if preview.get("ssec") or preview.get("theirs") else
                   f", tw-s3 restore {FILES._names(args.bucket, args.key, preview['version_id'])} brings it back"
                   if preview.get("version_id") else ", tw-s3 restore brings one back")
                if FILES.has_id(doc["delete_marker"]) or preview.get("kept_all") else
                "versioning is not on for this bucket, so a version without an ID is gone for good")
        return emit(args, out, {**doc, "example": example},
                    f"Deleted {FILES._visible(args.key)} from {args.bucket} ({kept}).{note}")
    if args.command == "class":
        doc = CLASSES.preview(client, args.bucket, owner, args.key, args.to_class, region,
                              client.now if example else datetime.now(timezone.utc))
        if args.apply:
            doc = CLASSES.change(client, args.bucket, owner, doc, say=lambda line: None if args.json else err.write(clean(line) + "\n"),
                                 again=_same_command(args), keep=keep)
        again = f"tw-s3 class --apply {_options(args)}{FILES._names(args.bucket, args.key, args.to_class)}"
        shown = {k: v for k, v in doc.items() if k != "found"}
        return emit(args, out, {**shown, "region": region, "example": example}, CLASSES.text(doc, again) + note)
    doc = FILES.restore_file(client, args.bucket, owner, args.key, args.version_id, for_good=args.for_good,
                             say=lambda line: None if args.json else err.write(clean(line) + "\n"), again=_same_command(args), keep=keep)
    kept = ("nothing was removed" if FILES.has_id(doc["version_id"]) else
            "versioning is paused for this bucket, so the copy has no ID of its own; no version with bytes was replaced"
            if doc.get("replaced_without_id") is False else
            "versioning is paused for this bucket, so it replaced the version without an ID, for good"
            if doc.get("replaced_without_id") else
            "versioning is not on for this bucket, so it replaced any version without an ID")
    return emit(args, out, {**doc, "example": example},
                f"Restored {FILES._visible(args.key)} in {args.bucket} from version {args.version_id}: a copy of it is now the "
                f"newest version ({kept}).{''.join(chr(10) + n for n in doc['notes'])}{note}")


def _how_to_go_on(args: argparse.Namespace, doc: dict[str, Any], whole: str) -> None:
    """For many files at once: carry_on, the command that goes on with the rest (None when all is done), and a run-out
    sign-in's words with the person's own profile."""
    doc["carry_on"] = None if doc["status"] == whole else _same_command(args)
    if doc["stopped"]:
        doc["stopped"] = _own_sign_in(args, doc["stopped"], bool(doc["carry_on"]))


def _rm_folder(args: argparse.Namespace, settings: Settings, client: Any, owner: str, region: str, example: bool,
               out: TextIO, err: TextIO, inp: TextIO) -> int:
    """tw-s3 rm --folder: everything in one folder, after its name is typed back (many.py)."""
    if args.for_good:
        raise FILES.FilesRefused("--for-good deletes one file at a time, never a folder; nothing was deleted. Leave one of the "
                                 "two out.")
    gone: list[str] = []
    folder, files = MANY.find(client, args.bucket, owner, args.key, gone)
    confirm = args.confirm
    if confirm is None:
        if args.json:
            raise FILES.FilesRefused(f"with --json, give --confirm {FILES.shell_word(folder)}")
        out.write(MANY.preview_words(args.bucket, folder, files, len(gone)) + "\n")
        err.write(clean(f"Type the folder's name to delete everything in it ({FILES._visible(folder)}), or press Enter to stop: "))
        err.flush()
        typed = (inp.readline() or "").rstrip("\r\n")
        confirm = folder if typed and typed in (FILES._visible(folder), FILES._visible(folder)[:-1]) else typed
        if not confirm.strip():
            out.write("Stopped: nothing was deleted.\n")
            return EXIT_FAILED
    typed_folder = FILES.clean_prefix(confirm)
    if not typed_folder or (typed_folder not in (folder, "/" + folder)
                            and typed_folder.lstrip("/") != folder.lstrip("/")):
        raise FILES.FilesRefused(f"The name typed back ({confirm}) is not {folder}; nothing was deleted.")
    # Made-up files are gone when the command ends, so a note about them would bring nothing back.
    made_up = args.sample or settings.sample
    note = None if made_up else MANY.Note(MANY.folder_for(settings.state_dir), args.bucket, owner, region, folder, len(files))
    doc = MANY.delete_files(client, args.bucket, owner, folder, files, note,
                            say=lambda line: None if args.json else err.write(clean(line) + "\n"))
    _how_to_go_on(args, doc, "deleted")
    words = MANY.delete_text(doc, _options(args)) + ("\n" + FILES.SAMPLE_NOTE + " No undo note is written for them." if made_up else "")
    emit(args, out, {**doc, "example": example}, words)
    return EXIT_OK if doc["status"] == "deleted" else EXIT_FAILED


def file_message(e: OSError) -> str:
    """A file or folder the command could not use, in plain words (no errno, no Python names)."""
    if isinstance(e, NotSaved) and e.errno:      # the kit's one error for every reason: the kind Python has for this one
        e = OSError(e.errno, e.strerror, e.filename)
    why = ("it is a folder, not a file" if isinstance(e, IsADirectoryError) else
           "part of the path is a file, not a folder" if isinstance(e, (NotADirectoryError, FileExistsError)) else
           "permission denied" if isinstance(e, PermissionError) else
           "its folder does not exist" if isinstance(e, FileNotFoundError) else
           why_not(e))
    return f"Could not use {e.filename}: {why}."


def _other_error(args: argparse.Namespace, out: TextIO, err: TextIO, e: Exception) -> int:
    # Plain words for a run-out sign-in, no network, AWS busy or slow, a missing permission or a region refusing
    # (busy, slow and region answers were the bare code).
    if DOOR.off_in(e):
        return fail(args, out, err, "off", DOOR.OFF)
    words = TR.words(e)
    if words is not None and args.command in FILE_COMMANDS:
        words = TR.own_why(e)
    if not isinstance(getattr(e, "response", None), dict):
        if not words:   # not an AWS answer nor sign-in or network trouble: a bug, shown as one
            return fail(args, out, err, "internal", "tw-s3 stopped on an unexpected error "
                        f"({type(e).__name__}); nothing more was done. Report the command name and error type")
        # No answer at all (no network, no sign-in): AWS did not refuse anything.
        if args.command == "link":
            return fail(args, out, err, "aws", f"Could not make the share link. {words} No link was made.")
        return fail(args, out, err, "aws", f"Could not read from AWS. {words} "
                                         "Nothing was changed.")
    if args.command == "link":
        return fail(args, out, err, "aws", f"Could not make the share link. {words or TR.UNKNOWN} No link was made.")
    return fail(args, out, err, "aws", f"A read from AWS failed. {words or TR.UNKNOWN}{TR.tries(e)} Nothing was changed.")


def _computers_sign_in(args: argparse.Namespace, settings: Settings) -> str:
    """sudo on a connected computer: S3's settings through the computer's own sign-in, as on the web page. Files never do."""
    return (SETUP_STEPS.computers_sign_in() if settings.role_arn and not args.profile
            and SETUP_STEPS.packaged(settings_path(getattr(args, "settings", None))) else "")


def _aws(args: argparse.Namespace, settings: Settings, err: TextIO) -> AwsAccess:
    """The AWS access for a command; with the setting endpoint_url, every call goes to that address (said once)."""
    if settings.endpoint_url:
        err.write(clean(f"Using {settings.endpoint_url} instead of AWS (setting endpoint_url): for tests and development.\n"))
        return AwsAccess(args.profile, settings.role_arn or None, endpoint_url=settings.endpoint_url)
    if computer := _computers_sign_in(args, settings):
        with suppress(NoAws):        # only for what the person's own sign-in still does beside it
            _persons_sign_in()
        return AwsAccess(None, settings.role_arn, config_file=SUDO.held(computer))
    _service_files(args)
    return AwsAccess(args.profile, settings.role_arn or None)


def _as_the_service(args: argparse.Namespace) -> bool:
    """Whether this is the packaged service itself, or a command run as its user."""
    return SETUP_STEPS.packaged(settings_path(getattr(args, "settings", None))) and SETUP_STEPS.is_service_user()


def _persons_sign_in() -> None:
    """sudo tw-s3 ...: signs in as the person who typed sudo (sudo_sign_in.py)."""
    try:
        SUDO.use()
    except SUDO.NotRead as e:
        raise NoAws(str(e)) from None


def _service_files(args: argparse.Namespace) -> None:
    """sudo -u tidewater-s3 tw-s3 ...: signs in as the service does, with the service's own AWS files."""
    _persons_sign_in()
    if args.profile or not _as_the_service(args):
        return
    own = SETUP_STEPS.service_aws_config()
    for name, path in (("AWS_CONFIG_FILE", own), ("AWS_SHARED_CREDENTIALS_FILE", own.with_name("credentials"))):
        if path.is_file():
            os.environ.setdefault(name, str(path))


def _only_with_a_saved_sign_in(args: argparse.Namespace, settings: Settings) -> None:
    """The packaged service and its user never sign in with the role of the cloud machine they run on: only with what was
    saved for them (door.py). A person's own command line, Docker and a source install are left alone."""
    profile = getattr(args, "profile", None)
    DOOR.only_with((lambda: SETUP_STEPS.has_sign_in(settings, SETUP_STEPS.service_aws_config(), profile))
                   if _as_the_service(args) else None)


def _off_for_now(args: argparse.Namespace, settings: Settings) -> None:
    """Every command asks, whoever runs it and whatever it signs in with: Turn off for now holds for them all (paused.py).
    The made-up AWS of sample mode is no AWS."""
    sample = getattr(args, "sample", False) or settings.sample
    DOOR.off_when(None if sample else lambda: PAUSED.is_off(settings))


def _doctor(args: argparse.Namespace, settings: Settings | None, problem: str, aws: Any, out: TextIO,
            err: TextIO) -> int:
    """tw-s3 doctor: what is missing, each with its step. Exit 1 while something is."""
    s = settings or Settings()

    def access(role: bool) -> Any:
        return aws or _aws(args, s if role else replace(s, role_arn=""), err if role else io.StringIO())

    def explain(e: Exception) -> str:
        words = _aws_message(args, e) if isinstance(e, NoAws) else TR.why(e)
        # doctor's own steps follow, so it does not point at itself
        return words.split(" First time here?")[0].rstrip(".") + "."
    packaged = SETUP_STEPS.packaged(settings_path(args.settings))
    doc = DOCTOR.examine(args, settings, problem, access, explain, packaged=packaged,
                         service_user=packaged and SETUP_STEPS.is_service_user(),
                         by_computer=bool(_computers_sign_in(args, s)))
    emit(args, out, doc, DOCTOR.text(doc))
    return EXIT_FAILED if doc["missing"] else EXIT_OK


def _asked(args: argparse.Namespace, settings: Settings) -> None:
    """Refuses names, folders, ARNs and ids that could never be right, before AWS is asked even whose sign-in it is
    (asked.py). new, change, adopt and tables check theirs once their request is read, also before AWS."""
    if getattr(args, "account_id", None) is not None:
        ASKED.account_number(args.account_id)
    if getattr(args, "bucket", None) is None or (args.command == "export" and not args.bucket):
        return
    check_name(args.bucket)
    if args.command == "notify":
        ASKED.notify(args.target, args.folder)
    elif args.command == "scan":
        ASKED.scan(args.folder)
    elif args.command == "replicate":
        ASKED.replicate(args.destination, args.folder, args.account)
    elif args.command == "tiering":
        ASKED.tiering(args.folder)
    elif args.command == "storage":
        ASKED.storage(settings, args.folder.strip("/"), STORAGE.scope_value(args.choice, args.choice))
    elif args.command in ("grant", "revoke"):
        ASKED.grant(args.principal, args.mode, args.folder, args.access_point)
    elif args.command == "access-point" and args.point and args.do != "list":
        ASKED.access_point(args.do, args.point, args.folder, args.vpc)
    elif args.command == "network" and args.choice:
        ASKED.network(args.choice, args.vpce, args.vpc)


def _kept_sizes(args: argparse.Namespace, settings: Settings) -> Any:
    """The bucket's own daily numbers, as the last reading kept them; None without any."""
    return (State(settings.state_dir).stats() or {}).get("stats", {}).get("per_bucket", {}).get(args.bucket)


def _run(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO, inp: TextIO) -> int:
    _asked(args, settings)
    if args.command == "setup":
        if aws is None and not (args.offline or args.account_id):       # those two ask AWS nothing
            _persons_sign_in()
        return _setup(args, settings, aws or SetupAccess(args.profile), out)
    if args.command == "doctor":
        return _doctor(args, settings, "", aws, out, err)
    if args.command == "install":
        return _install(args, settings, out, err)
    if args.command == "uninstall":   # a list only: never deletes, never reaches AWS
        doc = UNINSTALL.plan_uninstall(settings, args.account_id, args.settings, stays=args.stays_in_aws,
                                       packaged=SETUP_STEPS.packaged(settings_path(args.settings)))
        return emit(args, out, doc, UNINSTALL.uninstall_text(doc))
    if args.command == "tips":
        return _tips(args, settings, out)
    if args.command == "reads":
        return _reads(args, settings, out)
    if args.command == "exposure":
        return _exposure(args, settings, out)
    if args.command == "accounts":
        return _accounts(args, settings, out, err, aws)
    if args.command == "history":
        found = MONTHS.card(HISTORY.History(settings.state_dir).read(), args.metric, args.span)
        return emit(args, out, found, MONTHS.text(found))
    if args.command == "sizes":
        return _sizes(args, settings, out)
    if args.command == "owners":
        if args.refresh:
            DOOR.check_off()
            return _owners(args, settings, out, err, aws or _aws(args, settings, err))
        return _owners(args, settings, out, err)
    if args.command == "export":
        if sum(map(bool, (args.bucket, args.all, args.plan_file))) != 1:
            raise PlanRefused({"bucket": "choose one bucket, --all or --plan-file FILE"})
        account = None
        if args.out:
            export.check_out(args.out)      # before any read: a taken --out is refused at once
        if not args.plan_file:
            aws = aws or _aws(args, settings, err)
            account = _account(aws, settings)
        docs, left_out = export.modules(args, aws, settings, account)
        doc = {"format": args.format, "modules": docs, "notes": [export.NOTE, *([left_out] if left_out else [])]}
        if args.out and left_out and not docs:
            text = left_out                 # every managed bucket was left out: no empty folder
        elif args.out:
            export.save(args.out, docs, args.format, args.all)
            doc["out"] = args.out
            text = f"Saved {len(docs)} export(s) to {args.out}. {export.NOTE}" + (f"\n{left_out}" if left_out else "")
        else:
            text = json.dumps(docs, indent=2) if args.all else next(iter(docs.values()))
            if left_out and not args.json:
                print(left_out, file=err)   # beside the JSON map, which a script may read
        return emit(args, out, doc, text)
    aws = aws or _aws(args, settings, err)
    settings = RK.naming(settings, lambda region: aws.client("kms", region))
    if args.command == "new":
        return _new(args, settings, aws, out, err)
    if args.command == "apply":
        return _apply(args, aws, out, err, settings)
    if args.command == "undo":
        return _undo(args, settings, aws, out, err)
    if args.command == "check":
        return _check(args, settings, aws, out, err)
    if args.command == "notify":
        plan = plan_notify(aws, _account(aws, settings), settings, args.bucket, args.target, args.event, args.folder)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "access":
        account = _account(aws, settings)
        region, client = locate(aws.s3, settings, args.bucket, account)
        found = describe(client, args.bucket, account)
        try:
            reach = REACH.reach_from(found, args.bucket, region, settings, aws.client("accessanalyzer", region),
                                     ACL.read_acl(client, args.bucket, account, found),
                                     WHY.account_off(aws, region, account))
        except Exception:
            # Access_doc says "the rest could not be read just now" when reach is None.
            reach = None
        doc = ACCESS.access_doc(found, args.bucket, region, settings, reach, sample=bool(getattr(aws, "sample", False)))
        return emit(args, out, doc, ACCESS.text(doc))
    if args.command == "copy-jobs":
        account = _account(aws, settings)
        region, client = locate(aws.s3, settings, args.bucket, account)
        doc = JOBS.listing(lambda: aws.client("s3control", region), account, args.bucket)
        doc["copying"] = COPIES.report(aws, client, args.bucket, region, account, settings.replication_role_name,
                                           datetime.now(timezone.utc), COPIES.aliases(settings))
        return emit(args, out, doc, "\n".join(COPIES.report_text(doc["copying"], args.bucket)) + "\n" + JOBS.text(doc))
    if args.command == "who":
        from . import who_read as WHO_READ, who_words as WHO_WORDS
        account, seen = _account(aws, settings), {}
        doc = REACH.who_can_reach(aws, account, settings, args.bucket, seen=seen)
        # The made-up account's reading is not kept: the state folder is the real one's.
        state = None if getattr(aws, "sample", False) else State(settings.state_dir)
        who = doc["identities"] = WHO_READ.listing(aws, account, settings, doc, seen, state, args.check_again)
        everyone = who["state"] == WHO_READ.READY and who["complete"]
        return emit(args, out, doc, WHO_WORDS.text(who, time.time()) + "\n\n" + REACH.text(doc, everyone))
    if args.command == "cors":
        if not args.shape:
            if args.apply or args.plan_file or args.confirm:
                raise PlanRefused({"shape": f"say what to plan: tw-s3 cors {args.bucket} read|upload|read-upload|off; "
                                            "with no choice the rules are only shown"})
            account = _account(aws, settings)
            region, client = locate(aws.s3, settings, args.bucket, account)
            doc = CORS_VIEW.show_doc(args.bucket, region, CORS_VIEW.cors_rules(client, args.bucket, account), settings)
            return emit(args, out, doc, CORS_VIEW.show_text(doc))
        plan = plan_cors(aws, _account(aws, settings), settings, args.bucket, args.shape, args.origins)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "scan":
        from .malware import plan_scan
        plan = plan_scan(aws, _account(aws, settings), settings, args.bucket, args.choice, args.folder)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "tables":
        return _tables(args, settings, aws, out, err)
    if args.command == "storage":
        overview = _kept_sizes(args, settings)
        if not args.choice and args.old_version_days is None and args.upload_days is None:
            if args.count_files:
                raise PlanRefused({"count_files": "name the change to count for, like smart or --old-version-days 30"})
            account = _account(aws, settings)
            region, client = locate(aws.s3, settings, args.bucket, account)
            doc = STORAGE.card(settings, describe(client, args.bucket, account), args.bucket, region, overview)
            doc = {"bucket": args.bucket, "region": region, "status": doc["status"],
                   "facts": [{"label": f["label"], "value": f["value"]} for f in doc["facts"]]}
            text = "\n".join([f"{args.bucket}: {doc['status']}"] +
                             [f"  {f['label']}: {f['value']}" for f in doc["facts"]])
            return emit(args, out, doc, text)
        value = STORAGE.scope_value(args.choice, args.choice)
        plan = plan_change(aws.s3, _account(aws, settings), settings, args.bucket,
                           storage_scope=None if value is None else (args.folder.strip("/"), value),
                           old_version_days=args.old_version_days, upload_days=args.upload_days, overview=overview)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "tiering":
        plan = plan_tiering(aws, _account(aws, settings), settings, args.bucket, args.choice, args.folder, args.archive, args.deep)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "inventory":
        overview = _kept_sizes(args, settings)
        plan = plan_inventory(aws, _account(aws, settings), settings, args.bucket, args.frequency, args.versions, overview)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "limit":
        gb = None if args.limit.strip().lower() == "off" else LIMITS.parse_limit(args.limit)
        if gb is None and args.limit.strip().lower() != "off":
            raise PlanRefused({"limit": f"whole GB from 1 to {LIMITS.MAX_LIMIT_GB}, or off"})
        plan = LIMITS.plan_limit(aws.s3, _account(aws, settings), settings, args.bucket, gb)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "lock":
        plan = plan_lock(aws.s3, _account(aws, settings), settings, args.bucket, args.mode, args.lock_days)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "empty":
        plan = plan_empty(aws.s3, _account(aws, settings), settings, args.bucket, args.stop)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "replicate":
        overview = _kept_sizes(args, settings)
        plan = plan_replication(aws, _account(aws, settings), settings, args.bucket, args.destination, args.folder,
                                args.account, args.storage_class, args.deletes, args.existing, overview)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "backup":
        overview = _kept_sizes(args, settings)
        plan = plan_backup(aws, _account(aws, settings), settings, args.bucket, args.schedule, args.days, overview)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "access-point":
        account = _account(aws, settings)
        if args.do == "list":
            doc = AP.listing(aws, account, settings, args.bucket)
            return emit(args, out, doc, AP.text(doc))
        if not args.point:
            raise PlanRefused({"point": f"name the access point: tw-s3 access-point {args.bucket} {args.do} AP"})
        plan = AP.plan_access_point(aws, account, settings, args.bucket, args.do, args.point, folder=args.folder,
                                    mode=args.mode, vpc=args.vpc)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "network":
        account = _account(aws, settings)
        if not args.choice:
            if args.vpce or args.vpc:
                raise PlanRefused({"choice": f"say only: tw-s3 network {args.bucket} only --vpce ID"})
            region, client = locate(aws.s3, settings, args.bucket, account)
            doc = NET.doc(args.bucket, region, describe(client, args.bucket, account), account, settings)
            return emit(args, out, doc, NET.text(doc))
        plan = NET.plan_network(aws, account, settings, args.bucket, args.choice, args.vpce, args.vpc)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command in ("grant", "revoke") and args.access_point:
        if args.folder:
            raise PlanRefused({"folder": "a grant on an access point covers the point's own folder; leave out --folder"})
        plan = AP.plan_access_point(aws, _account(aws, settings), settings, args.bucket, args.command, args.access_point,
                                    principal=args.principal, grant_mode=args.mode, keep=getattr(args, "keep_both", False))
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command in ("grant", "revoke"):
        plan = plan_access(aws.s3, _account(aws, settings), settings, args.bucket, args.principal,
                           args.mode, args.folder, args.command == "revoke", lambda r: aws.client("kms", r),
                           keep=getattr(args, "keep_both", False))
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "change":
        return _change(args, settings, aws, out, err)
    if args.command == "adopt":
        return _adopt(args, settings, aws, out, err)
    if args.command == STOP.ACTION:
        plan = STOP.plan_stop(aws.s3, _account(aws, settings), settings, args.bucket, aws.client)
        return _plan_or_apply(args, plan, aws, out, settings, err)
    if args.command == "delete":
        return _delete(args, settings, aws, out, err, inp)
    if args.command == "serve":
        return _serve(args, settings, aws, out, err)
    if args.command == "schedule":
        return _schedule(args, settings, out)
    if args.command == "openapi":
        from .web import openapi_doc    # as in _serve
        out.write(json.dumps(openapi_doc(), indent=2) + "\n")
        return EXIT_OK
    if args.command == "regions":
        return emit(args, out, {"regions": region_table(settings)}, _regions_text(settings))
    if args.upgrade:
        return _upgrade(args, out, err)
    if args.apply:
        raise PlanRefused({"apply": "only goes with --upgrade"})
    return emit(args, out, settings.to_dict(), _settings_text(settings))


def _upgrade(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    path = settings_path(args.settings)
    if not path:
        return fail(args, out, err, "settings", "no settings file is named, so there is none to upgrade")
    try:
        found = UPGRADE.plan_upgrade(path)
        if args.apply:
            found.apply()
    except SettingsError as e:
        return fail(args, out, err, "settings", str(e))
    return emit(args, out, found.to_dict(args.apply), UPGRADE.text(found, args.apply))


def _account(aws: Any, settings: Settings) -> str:
    """The signed-in account, refused when it is not the settings' own (account_guard.py)."""
    return GUARD.signed_in(aws, settings, "or use --offline / --account-id to plan without it")


def _new(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO) -> int:
    req = BucketRequest(owner=args.owner, purpose=args.purpose, environment=args.environment,
                        sensitivity=args.sensitivity, retention_days=parse_retention(args.retention or settings.new_retention, settings),
                        region=args.region, folders=_folders(args, settings),
                        object_lock=args.object_lock or "", lock_days=args.lock_days,
                        scope="project" if args.project else "personal", project=args.project,
                        description=args.description,
                        transitions=() if args.kind == "express" and not args.storage else STORAGE.new_bucket_moves(args.storage, "", settings),
                        old_version_days=args.old_version_days, upload_days=args.upload_days)
    if args.offline and args.apply:
        raise NoAws("--apply needs AWS; leave out --offline")
    code = args.code or ("" if args.name else new_code())
    listed = TAGS.listed(settings)
    if listed is not None:      # the one list, as the form checks it
        if bad := TAGS.list_check(settings, listed, TAGS.parse(args.tag), tags_for(req, settings), personal=not args.project)[0]:
            raise PlanRefused({f: f"{w} Use --{'tag KEY=VALUE' if f == 'tags' else f}." for f, w in bad.items()})
    own = TAGS.check(TAGS.parse(args.tag), settings)
    if listed is None and (missing := TAGS.missing_required(own, settings)):
        raise PlanRefused({"tags": TAGS.required_words(missing, settings) + ": add " +
                           " ".join(f"--tag {k}=VALUE" for k in missing)})
    final = {**own, **tags_for(req, settings)}
    if listed is None and (lost := TAGS.missing_tool_tags(final, settings)):
        raise PlanRefused({f: w + f": add --{f}" for f, w in lost.items()})
    if listed is None and (bad := TAGS.value_problems(final, settings)):
        raise PlanRefused(bad)
    tag_problems = {"tags": why} if (why := new_tag_problem(own, req, settings, args.kind)) else {}
    ASKED.new(settings, req, args.name.strip(), args.kind, tag_problems)
    account = None if args.offline else (args.account_id or _account(aws, settings))
    if not args.offline and not args.account_id:
        settings = MARK.learn(settings, aws, account)
    unasked = args.offline or args.account_id      # planned without AWS: apply fills the key's ARN in
    plan = build_plan(req, RK.as_written(settings) if unasked else settings, account, chosen_name=args.name, code=code,
                      own_tags=own, kind=args.kind, zone=args.zone)
    if RK.is_alias(plan.expected["encryption"].get("kms_key")):
        plan = replace(plan, notes=(*plan.notes, RK.FILLED_IN))
    if args.kind == "general":
        _name_is_free(plan, settings, aws, account, named=bool(args.name or args.code), other_account=bool(args.account_id),
                      asked_at_apply=args.apply)
    if not args.offline:
        plan = KEYS.note_plan(plan, lambda r: aws.client("kms", r))
    left = UNDO.stopped_new(UNDO.folder_for(settings.state_dir), plan) if args.apply else None
    if left:
        plan = Plan.from_dict(left.plan)        # the same bucket, under the name the earlier run gave it
    if args.plan_file:
        plan.write(args.plan_file)
    if not args.apply:
        doc = {"status": "planned", "plan": plan.shown(), "plan_file": args.plan_file}
        text = _new_text(plan, args)
        if code and not args.code and code in plan.bucket and not args.plan_file:
            text += (f"\nThe name's code {code} is new each run: add --code {code} with --apply to make this "
                     "same name.")
        emit(args, out, doc, text)
        return EXIT_OK
    if needs_name(plan) and args.confirm != plan.bucket:
        why = ("compliance mode cannot be undone" if compliance_lock(plan) else
               "objects moved to Standard-IA or Glacier cost more to read or need a restore")
        raise PlanRefused({"confirm": f"{why}; add --confirm {plan.bucket} to make it"})
    signed_in = _account(aws, settings)
    result = _going_on(args, err, left, lambda resume, goes_on: apply_plan(
        plan, aws.s3(plan.region), signed_in, resume=resume, confirm=args.confirm, settings=settings,
        target_for=aws.client if args.kind == "express" else None, goes_on=goes_on), new=True)
    doc = {"status": result.status, "plan": plan.shown(), "plan_file": args.plan_file, "result": result.to_dict()}
    emit(args, out, doc, _new_text(plan, args, dry_run=False) + "\n" + result_text(result))
    return apply_exit(result.status)


def _new_text(plan: Plan, args: argparse.Namespace, dry_run: bool = True) -> str:
    """A new bucket's plan in a few plain lines; every step, note and call with --details."""
    lines = None if args.details else new_lines(plan)
    if lines is None:
        return _plan_text(plan, args.plan_file, dry_run=dry_run)
    if dry_run:
        name = f" --confirm {plan.bucket}" if needs_name(plan) else ""   # files in cold storage cost to read back
        if args.plan_file:
            how = f"The plan is saved in {args.plan_file}. To make it: tw-s3 apply {args.plan_file}{name}"
        else:
            how = f"To make it, run the same command with --apply{name}."
        lines += ["", f"Nothing has been made yet. {how}",
                  "To see every step and the exact AWS calls, add --details."]
    return "\n".join(lines) + ("" if dry_run else "\n")


def _name_is_free(plan: Plan, settings: Settings, aws: Any, account: str | None, named: bool, other_account: bool,
                  asked_at_apply: bool) -> None:
    """A new bucket's name taken by this account, by another one, or deleted lately from another region by this tool, is
    refused before anything is made (name_free.py). A plan made offline is checked against the tool's own records only;
    one for another account (--account-id) only against that account's list, when the name was typed. With --apply, S3
    is asked once, by the apply itself, before its first call. named: the name (or its code) was typed."""
    if held := NAME_FREE.held_back(UNDO.folder_for(settings.state_dir), plan.bucket, account, plan.region):
        raise PlanRefused({"name": held})
    if account is None or (asked_at_apply and not other_account):
        return
    if other_account:
        if named and plan.bucket in {b["name"] for b in list_buckets(aws.s3(settings.default_region))}:
            raise PlanRefused({"name": NAME_FREE.MINE_TAKEN})
        return
    try:
        owner = NAME_FREE.whose(aws.s3(plan.region), plan.bucket, account)
    except Exception as e:
        if off := region_off(e, plan.region):       # nothing can be made there, whatever the name
            raise PlanRefused({"region": region_trouble(off)}) from e
        if named:
            raise       # a typed name: AWS's trouble is said as for any read
        return          # a suggested one: the apply asks again before anything is made
    if owner != NAME_FREE.FREE:
        raise PlanRefused({"name": NAME_FREE.MINE_TAKEN if owner == NAME_FREE.MINE else NAME_FREE.OTHER_TAKEN})


def _folders(args: argparse.Namespace, settings: Settings) -> tuple[str, ...]:
    layout = layout_folders(args.layout, settings) if getattr(args, "layout", None) else ()
    return (*layout, *args.folder)


def _apply(args: argparse.Namespace, aws: Any, out: TextIO, err: TextIO, settings: Settings) -> int:
    plan = Plan.read(args.plan_file)
    file_time = _file_time(args.plan_file)
    left = None
    if plan.account_known:              # refused before AWS is asked for the sign-in
        left = _stopped_before(args.plan_file, plan, settings)
    if plan.action == "delete" and not args.confirm:
        raise PlanRefused({"confirm": f"a delete plan needs --confirm {plan.bucket}"})
    _for_this_bucket(args.plan_file, plan, args.confirm)
    signed_in = _account(aws, settings)
    if not plan.account_known:          # its undo note has the account filled in, so it is known by that
        left = _stopped_before(args.plan_file, plan.with_account(signed_in), settings)
    result = _going_on(args, err, left, lambda resume, goes_on: apply_plan(
        plan, aws.s3(plan.region), signed_in, resume=resume, confirm=args.confirm, settings=settings,
        target_for=lambda service, r: aws.client(service, r), kms_for=lambda r: aws.client("kms", r),
        file_time=file_time, goes_on=goes_on), new=plan.action == "create", resume=args.resume)
    _wait_for_report(plan, result.status, settings)
    emit(args, out, {"status": result.status, "result": result.to_dict()}, result_text(result))
    return apply_exit(result.status)


def _going_on(args: argparse.Namespace, err: TextIO, left: UNDO.Stopped | None, make: Callable[..., Any], *, new: bool,
              resume: bool = False) -> Any:
    """Apply a plan, from where an earlier run of it was stopped (left) when there is one; that is said first. new: a new
    bucket, which is made from the beginning when the earlier run's is not there."""
    if left is None:
        return make(resume, None)
    if not args.json:
        err.write(clean(f"{left.words}. Going on from there.") + "\n")
        err.flush()
    result = make(new or resume, left)
    if new and not resume and result.status == "refused" and result.message.startswith("Resume needs"):
        result = make(False, None)
        result.message += " An earlier run of this was stopped, and no bucket of it is there now, so this one began at the first step."
    return result


def _stopped_before(path: str, plan: Plan, settings: Settings) -> UNDO.Stopped | None:
    """The earlier apply of this plan file that was stopped, to go on from; None when there is none. Refused when the file was
    made already, or is of a kind that is planned again to finish it."""
    saved = _file_time(path)
    left = None if saved is None else UNDO.stopped_before(UNDO.folder_for(settings.state_dir), plan, saved / 1e9, file_time=saved)
    if left is None:
        _not_again(path, plan, settings)
    elif plan.action not in GOES_ON:
        raise PlanRefused({"plan": f"{left.words[0].lower()}{left.words[1:]}. This kind of plan does not go on from its file: run the "
                                   "command that planned it again with --apply, which makes only what is left. This run changed "
                                   "nothing"})
    return left


def _for_this_bucket(path: str, plan: Plan, confirm: str | None) -> None:
    """The file of another bucket than the one named with --confirm is refused, also where the plan needs no name."""
    if confirm and confirm != plan.bucket:
        raise PlanRefused({"confirm": f"{path} is for the bucket {plan.bucket}, not {confirm}. Nothing was changed; give the file "
                                      f"of the bucket you mean, or --confirm {plan.bucket}"})


def _file_time(path: str) -> int | None:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        # No file time: the plan is then not checked against its file, as for a plan from a pipe.
        return None


def _not_again(path: str, plan: Plan, settings: Settings) -> None:
    """A plan file is made once. Once the change was taken back the bucket is again as the plan found it, so the checks
    before an apply would let an old file through. The same plan saved again
    since is a new one: the file's own time tells, and the undo note names the time of the file it was made from, for a
    clock that was set back in between."""
    saved, folder = _file_time(path), UNDO.folder_for(settings.state_dir)
    if saved is None:
        return
    if note := UNDO.spent(folder, plan.checksum, saved / 1e9, file_time=saved):
        if UNDO.ahead(folder, note, time.time()):
            raise PlanRefused({"plan": f"this plan was already applied (undo file {note}), at a time ahead of this computer's "
                                       "clock: the clock was changed since, so whether this file is newer cannot be told. "
                                       "Check that the clock is right; to make the change now, run the command that planned "
                                       "it again with --apply. Nothing was changed"})
        raise PlanRefused({"plan": f"this plan was already applied (undo file {note}), and a plan is made once; make it "
                                   "again from how things are now, review it, then apply. Nothing was changed"})


def _wait_for_report(plan: Plan, status: str, settings: Settings) -> None:
    """An inventory report just set (or turned off): the bucket page waits for the first one from now on."""
    if plan.action == "inventory" and status in ("done", "differs"):
        try:
            State(settings.state_dir).set_inventory(plan.bucket, bool(plan.expected.get("inventory")))
        except OSError:
            pass        # the change is made; only the page's waiting time is not kept


def _undo(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO) -> int:
    """The way back from one apply (goback.py): a plan like any other, with its own undo file when applied."""
    note, done = GOBACK.read_note(args.file, settings.state_dir)   # a file that cannot be used: before AWS is asked
    _for_this_bucket(args.file, done, args.confirm)
    plan = GOBACK.plan_undo(aws, _account(aws, settings), settings, note, done,
                            ended=GOBACK.has_ended(args.file, settings.state_dir))
    code = _plan_or_apply(args, plan, aws, out, settings, err)
    if args.apply and plan.calls and code in (EXIT_OK, EXIT_DIFFERS):
        # What the console's pages keep about these two, as the service does after its own applies.
        if plan.action == "metrics":
            keep, value = State(settings.state_dir).set_metrics, (plan.bucket, bool(plan.expected.get("request_metrics")))
        elif plan.action == "lens":
            keep, value = State(settings.state_dir).set_lens, (bool(plan.request.get("on")),)
        else:
            return code
        try:
            keep(*value)
        except StateFolderError as e:       # the change is made: never told as a failure
            err.write(clean(f"The change is made, but the pages do not know of it yet. {e.words}") + "\n")
    return code


def _keep_check(state: State, err: TextIO, result: dict[str, Any] | None, error: str | None = None, *,
                started: float | None = None, mark: str | None = None) -> str:
    """Keep a check for the pages. When the state folder takes no files: say so and go on, so what the check found, or
    why it could not run, is still told. Returns the words, "" when it is kept."""
    try:
        state.save_check(result, error=error, started=started, mark=mark)
        return ""
    except StateFolderError as e:
        err.write(clean(f"This check is not kept for the pages. {e.words}") + "\n")
        return clean(f"This check is not kept for the pages. {e.words}")


def _reports(aws: Any, state: State | None) -> Any:
    """What the check looks at the inventory reports with; None for an access that cannot read them."""
    from .inventory_health import Checker
    reader_for = getattr(aws, "inventory_reader", None)
    return Checker(reader_for, state) if reader_for is not None else None


def _check(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO) -> int:
    """tw-s3 check. One that is kept says so while it runs, for the pages (state.State.checking)."""
    if args.save:
        CHECK_LOG.shorten(settings.state_dir)       # first: a check that is refused writes to cron's log too
    DOOR.check_off()        # before anything is kept: the last check stays the last
    held = State(settings.state_dir).hold_checking() if args.save else None
    try:
        return _check_now(args, settings, aws, out, err)
    finally:
        if held is not None:
            held.release()


def _kept_check(args: argparse.Namespace) -> Any:
    """What the packaged service runs right after setup and every night: tw-s3 check --save, with the settings and the
    sign-in the service has at that moment. False when it could not run; why is kept for the pages."""
    check_args = argparse.Namespace(command="check", save=True, json=True, region=[], fix_plan=False, plan_dir=None,
                                    settings=args.settings, profile=getattr(args, "profile", None))

    def run(settings: Settings, aws: Any) -> bool:
        return _check(check_args, settings, aws, io.StringIO(), io.StringIO()) in (EXIT_OK, EXIT_DIFFERS)
    return run


def _check_now(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO) -> int:
    if args.plan_dir and not args.fix_plan:
        raise PlanRefused({"plan_dir": "--plan-dir goes with --fix-plan"})
    state = State(settings.state_dir) if args.save else None
    started = state.clock() if state else None
    if state and args.region:
        raise PlanRefused({"save": "--save keeps a check of every region; leave out --region"})
    # A mistyped region found no buckets and read as a clean check ("No managed buckets"), exit 0:
    # refused before AWS is asked.
    wrong = [r for r in args.region if not REGION_RE.fullmatch(r)]
    for r in wrong:
        if apart := PARTITIONS.region_refusal(r):      # AWS China, GovCloud and the like: said as that
            raise PlanRefused({"region": apart})
    if wrong:
        names = ", ".join(repr(r) for r in wrong)
        raise PlanRefused({"region": f"{names} is not an AWS region name, like us-east-1" if len(wrong) == 1
                           else f"{names} are not AWS region names, like us-east-1"})
    try:
        account = _account(aws, settings)
    except NoAws as e:
        if state:
            _keep_check(state, err, None, f"could not reach AWS: {TR.why(e)}", started=started)
        raise
    except GUARD.WrongAccount as e:
        if state:   # the pages keep the last full check's buckets, and say why the new one did not run
            _keep_check(state, err, None, e.words, started=started)
        raise
    regions = tuple(args.region) or None
    if args.plan_dir:   # made before the check, so a folder that cannot be made stops it before anything is kept
        Path(args.plan_dir).mkdir(parents=True, exist_ok=True)
    settings = MARK.learn(settings, aws, account, again=True)      # whether the AWS role allows the new mark by now
    try:
        result = check(aws.s3, account, settings, regions, fix_plans=args.fix_plan,
                       kms_for=lambda r: aws.client("kms", r), control_for=lambda r: aws.client("s3control", r),
                       scan_for=aws.client, copies_for=aws.client, reports=_reports(aws, state),
                       every=not getattr(aws, "sample", False) and VIEW.at_view(settings))
    except CheckStopped as e:
        # The sign-in ran out part-way: nothing after it could be read, so the check is kept as one that could not
        # run (the pages keep the last full check's buckets), not as every later bucket "could not check".
        if state:
            _keep_check(state, err, None, e.record(), started=started)
        raise NoAws(f"The check stopped part-way. {e.words}") from e
    except Exception as e:
        if state:
            _keep_check(state, err, None, f"could not list the buckets. {TR.why(e)}", started=started)
        raise NoAws(f"Could not list the buckets. {TR.why(e)}") from e
    saved: dict[str, str] = {}
    if args.plan_dir:
        folder = Path(args.plan_dir)
        for name, plan in result.plans.items():
            saved[name] = str(plan.write(folder / f"fix-{name}.json"))
    doc = {"status": "clean" if result.clean else "differences", **result.to_dict()}
    # State matches unread buckets by their exact names, including embedded account numbers.
    for key in ("errors", "refused"):
        for row in doc.get(key, []):
            row["why"] = TR.code_words(row["error"], row.get("region"))     # error is AWS's code, for scripts
            row["error"] = clean(row["error"])
    lost = ""
    if state:
        kept = {**doc, "buckets": [{k: v for k, v in b.items() if k != "fix_plan"} for b in doc["buckets"]]}
        mark = UNUSED.account_mark(account, state)
        lost = _keep_check(state, err, kept, started=started, mark=mark)
        if not lost:
            with suppress(StateFolderError):        # only the search by tag goes without
                state.save_other_tags(result.other_tags)
    if state and not lost:      # these read AWS only to keep what they find
        # The Forgotten tile's nightly pass: each bucket's new access-log files, counts and dates only. It never
        # changes the check's output or exit code; a failure is kept with the pass (tw-s3 reads shows it).
        FORGOTTEN.run_pass(state, settings, aws, datetime.fromtimestamp(state.clock(), timezone.utc), mark)
        outside.refresh(state, aws, doc["buckets"])
        if not getattr(aws, "sample", False):       # who may do what in the account, for "Who can open this bucket"
            from . import who_read as WHO_READ
            WHO_READ.refresh(state, aws, account, settings.default_region)
    if args.fix_plan:
        doc["plan_files"] = saved
    for key in ("errors", "refused"):
        if key in doc:      # the request ID and time are put back as they were: an ID is no account number
            doc[key] = [TR.with_support(diagnostic({k: v for k, v in row.items() if k not in ("details", "support")}),
                                        row.get("support")) for row in doc[key]]
    if lost:
        doc["not_kept"] = lost
    emit(args, out, doc, _check_text(doc, saved, tuple(dict.fromkeys(args.region)),
                                     {name for name, plan in result.plans.items() if needs_name(plan)}))
    if lost:
        return EXIT_FAILED      # asked to keep it and could not: the timer's log shows a failed run
    return EXIT_OK if result.clean else EXIT_DIFFERS


def run_server(server: Any) -> None:
    """Serves until stopped (Ctrl-C, or systemd's signal); a change under way finishes first (stopping.py). Tests replace it."""
    try:
        with STOPPING.on_signal(server):
            server.serve_forever()
    except KeyboardInterrupt:
        # Ctrl-C is how the service is stopped.
        pass
    finally:
        server.server_close()


def _stop_as_ctrl_c(number: int, frame: Any) -> None:
    """A plain stop signal (SIGTERM), taken as Ctrl-C. Once: a second one ends the process at once, as before."""
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    raise KeyboardInterrupt


def run_sample_server(server: Any) -> None:
    """run_server for sample mode: a plain stop signal (SIGTERM: kill, a container or systemd stopping it) stops it as
    Ctrl-C does, so the sample's temporary folder is removed and not left in the temp folder.
    Only the sample: the real service ends on that signal as it always did.
    A signal can only be taken in the main thread; elsewhere (tests) nothing is set."""
    if threading.current_thread() is not threading.main_thread():
        return run_server(server)
    before = signal.signal(signal.SIGTERM, _stop_as_ctrl_c)
    try:
        try:
            run_server(server)
        finally:
            if signal.getsignal(signal.SIGTERM) is _stop_as_ctrl_c:
                signal.signal(signal.SIGTERM, before)
    except KeyboardInterrupt:
        pass    # the signal came outside serve_forever (before it began, or as it closed): stopped all the same


def _serve(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO) -> int:
    # Loaded here, not at the top: the pages are the largest module, and only the service needs them.
    from .web import BucketsTool, S3Service, make_server, openapi_doc
    extra = getattr(args, "sample_buckets", 0) or 0
    if extra and not (args.sample or settings.sample):
        fail(args, out, err, "usage", "--sample-buckets adds made-up buckets to the sample: add --sample.")
        return EXIT_USAGE   # a wrong command line, as argparse's own
    if not 0 <= extra <= SCALE_MAX:
        fail(args, out, err, "usage", f"--sample-buckets takes 0 to {SCALE_MAX}, not {extra}.")
        return EXIT_USAGE
    host = args.host or settings.serve_host
    port = settings.serve_port if args.port is None else args.port
    secret = None
    if not args.open:
        try:
            secret = kit_serve.read_token(settings.token_file)
        except ValueError as e:
            return fail(args, out, err, "token",
                        f"{e}. tw-s3 install --apply makes it; for lab use on this machine only, add --open.")
    sample = None
    if args.sample or settings.sample:
        # Made-up data only: the real AWS access is never used, and the state is a new temporary folder.
        sample = Sample(settings, buckets=extra, people=True)
        settings, aws, state = sample.settings, sample.aws, sample.state
    else:
        state = State(settings.state_dir)
    try:
        tool = BucketsTool(settings, aws, state)
        # Only the service itself: what setup writes must belong to its user (a person's own tw-s3 serve, root's too, does not).
        if sample is None and _as_the_service(args):
            close_saved_files()
            tool.setup = SETUP_STEPS.SetupSteps(tool, settings_path(args.settings), SETUP_STEPS.service_aws_config())
            DOOR.only_with(tool.setup.saved)        # as saved at each moment: connecting and disconnecting change it
            tool.nightly = NIGHTLY.Nightly(tool, _kept_check(args))
            tool.setup.on_done = tool.nightly.now
        tool.settings_damage = getattr(args, "settings_damage", "")  # set while the settings load; absent when serve is called directly
        service = S3Service(tool, secret, open=args.open, tool_id=settings.plugin_id, openapi_doc=openapi_doc())
        try:
            server = make_server(service, host, port)
        except ValueError as e:
            return fail(args, out, err, "serve", str(e))
        except OSError as e:
            # "[Errno 98] Address already in use" in words.
            why = (e.strerror or e.__class__.__name__).lower()
            return fail(args, out, err, "serve", f"Could not listen on {host} port {port}: {why}. Stop what uses "
                        "it or pick another with --port")
        where = clean(f"http://{host}:{server.server_address[1]}", secret)
        mode = "open, this machine only" if args.open else "console token required"
        plugin_id = clean(settings.plugin_id, secret)
        data = f"; sample data (plug-in id {plugin_id}), no AWS" if sample else ""
        if args.json:   # one JSON document, as every command (it was the text line)
            out.write(json.dumps({"status": "serving", "url": f"{where}/v1/", "version": __version__,
                                  "open": bool(args.open), "sample": bool(sample), "plugin_id": plugin_id},
                                 indent=2) + "\n")
        else:
            out.write(f"Serving Tidewater S3 {__version__} at {where}/v1/ ({mode}{data}). Ctrl-C stops.\n")
        out.flush()
        # What a restart left half-done is found before the first request (web.BucketsTool.recover), and said here for
        # the service's log. Nothing is repeated.
        try:
            for cut in tool.recover():
                err.write(clean(f"Cut short earlier: {cut.get('action')} on {cut.get('bucket')}. {cut['message']} See Needs you.\n", secret))
            err.flush()
        except OSError as e:
            err.write(clean(f"Could not look for work a restart cut short: {why_not(e)}.\n"))
        # Storage numbers are read on their own schedule (stats_refresh_hours), not only when a page opens.
        stop = threading.Event()
        tool.keep_stats_fresh(stop, at_once=state.stats_problem() == CUT_SHORT)
        if tool.nightly is not None:
            tool.nightly.start()
        try:
            (run_sample_server if sample else run_server)(server)
        finally:
            stop.set()
            if tool.nightly is not None:
                tool.nightly.stop()
        return EXIT_OK
    finally:
        if sample is not None:
            sample.close()


def _check_command(args: argparse.Namespace) -> list[str]:
    """The nightly check as the timer runs it: the same settings file and AWS profile as this command."""
    command = ["tw-s3", "check", "--save", "--json"]
    if args.settings:
        command += ["--settings", str(Path(args.settings).expanduser().resolve())]
    if args.profile:
        command += ["--profile", args.profile]
    return command


def _check_units(args: argparse.Namespace, settings: Settings) -> dict[str, str]:
    return kit_schedule.systemd_units(f"{settings.plugin_id}-check", _check_command(args), settings.check_time,
                                      "Tidewater S3 nightly check", success_codes=(EXIT_DIFFERS,))


def _schedule(args: argparse.Namespace, settings: Settings, out: TextIO) -> int:
    command = _check_command(args)
    name = f"{settings.plugin_id}-check"
    if args.kind == "systemd":
        files = _check_units(args, settings)
    else:
        files = {f"{name}.cron": kit_schedule.cron_line(command, settings.check_time,
                                                         log_file=f"{settings.state_dir}/{CHECK_LOG.LOG_FILE}")}
    written = [str(p) for p in kit_schedule.write_files(args.dir, files)] if args.dir else []
    steps = kit_schedule.install_steps(name, args.kind)
    doc = {"kind": args.kind, "at": settings.check_time, "files": files, "written": written, "install": steps}
    lines = []
    for fname, text in files.items():
        lines += [f"--- {fname}", text.rstrip()]
    lines.append("Written to: " + ", ".join(written) if written else "Nothing written (add --dir DIR to write the files).")
    lines.append("To install them (nothing here installs anything), in the folder with the files:")
    lines += [f"  {s}" for s in steps]
    if args.kind == "cron":
        lines.append(f"The log, {settings.state_dir}/{CHECK_LOG.LOG_FILE}, keeps the last {CHECK_LOG.NIGHTS} nights. "
                     "A line you installed earlier keeps the same limit.")
    return emit(args, out, doc, "\n".join(lines))


AS_THE_SERVICE = UNINSTALL.AS_THE_SERVICE


# What tw-s3 setup can make besides the role, by its switches.
SETUP_PARTS = ("kms", "log_buckets", "block_public_access", "backups", "replication", "cost_tags")


def _setup_flags(args: argparse.Namespace) -> str:
    """The switches of a tw-s3 setup as they were given, for the same command run as another user."""
    given = [f"--{n.replace('_', '-')}" for n in ("machine_identity", "remove_machine_identity", "delete_machine_keys",
                                                  "disable_only") if getattr(args, n)]
    if args.machine:
        given += ["--machine", shlex.quote(args.machine)]
    given += [f"--{n.replace('_', '-')}" for n in (*SETUP_PARTS, "details", "json", "apply") if getattr(args, n, False)]
    return " ".join(given)


def _more_parts(args: argparse.Namespace) -> list[str]:
    """The switches given for parts besides the role: none of them goes with a setup of one thing only."""
    return [f"--{n.replace('_', '-')}" for n in SETUP_PARTS if getattr(args, n)]


def _machine_flags(args: argparse.Namespace) -> bool:
    """The machine identity switches checked. True: a packaged install, run as its service's user."""
    undo = args.remove_machine_identity
    if not undo and (args.delete_machine_keys or args.disable_only or args.machine):
        raise NoAws("--delete-machine-keys, --disable-only and --machine go with --remove-machine-identity")
    if args.delete_machine_keys and args.disable_only:
        raise NoAws("--disable-only keeps everything but the sign-in itself; leave out --delete-machine-keys")
    if not undo and not args.machine_identity:
        return False
    from . import identity as ID
    try:
        ID._not_on_windows()
    except ID.IdentityError as e:
        raise NoAws(str(e)) from None
    if args.org_role:
        raise NoAws("--org-role plans only the organization's read role; leave out the machine identity")
    if undo and (args.offline or args.account_id):
        raise NoAws("--remove-machine-identity looks at what is in AWS; leave out --offline and --account-id")
    if undo:
        others = _more_parts(args)
        if others:
            raise NoAws(f"--remove-machine-identity only takes this computer's sign-in away; leave out {' '.join(others)}")
    if not SETUP_STEPS.packaged(settings_path(args.settings)):
        return False
    if not SETUP_STEPS.is_service_user():
        raise NoAws("The key belongs to the user the service runs as, so run it as that user: "
                    + AS_THE_SERVICE.format(flags=_setup_flags(args)))
    return True


def _on_package(args: argparse.Namespace, settings: Settings, plan: Any, own: bool) -> list[str]:
    """A packaged install, after an apply: the service's own files follow what was made or taken away."""
    restart = ["", "Then restart the service, so that it goes on with this:", "  sudo systemctl restart tidewater-s3"]
    if args.machine_identity:
        SETUP_STEPS.write_machine_files(settings, plan.settings_lines, SETUP_STEPS.packaged_path(),
                                        SETUP_STEPS.service_aws_config())
        SETUP_STEPS.forget_setup(settings)
        return ["", f"Written: {SETUP_STEPS.packaged_path()} and the service's own AWS sign-in.", *restart]
    if args.disable_only or not own:
        return []
    SETUP_STEPS.forget_setup(settings)
    if SETUP_STEPS.remove_service_sign_in(SETUP_STEPS.service_aws_config()):
        return ["", "The service's own AWS sign-in was taken away too.", *restart]
    return []


def _role_line_unkept(e: OSError) -> str:
    """Setup's result for the console's Settings page could not be kept: said, as that page then shows an older one."""
    words = e.words if isinstance(e, StateFolderError) else f"The state folder cannot be written: {why_not(e)}."
    return clean(f"Note: the console's Settings page does not know of this run, so its role line may be out of date. {words}")


def _setup(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO) -> int:
    if args.offline and args.apply:
        raise NoAws("--apply needs AWS; leave out --offline")
    on_package = _machine_flags(args)
    if args.account_id and args.apply:
        raise NoAws("--apply makes the calls in the signed-in account; leave out --account-id")
    if args.offline or args.account_id:
        account, reader = args.account_id, None
    else:
        account = GUARD.signed_in(aws, settings, "or use --offline to see the full plan without it", org=args.org_role)
        reader = aws.client
    if args.org_role:
        others = _more_parts(args)
        if others:
            raise NoAws(f"--org-role plans only the organization's read role; leave out {' '.join(others)}")
    try:
        plan = plan_org_role(settings, reader, account) if args.org_role else plan_machine_undo(
                          settings, reader, account, remove_keys=args.delete_machine_keys, disable_only=args.disable_only,
                          machine=args.machine or "") if args.remove_machine_identity else plan_setup(
                          settings, reader, account, kms=args.kms, log_buckets=args.log_buckets,
                          block_public_access=args.block_public_access, backups=args.backups,
                          replication=args.replication,
                          cost_tags=args.cost_tags, machine_identity=args.machine_identity,
                          settled=on_package and args.machine_identity, named=True)
    except AliasListingError as e:
        raise NoAws(str(e)) from e
    except ValueError as e:
        if args.machine_identity or args.remove_machine_identity:   # setup's own words
            raise NoAws(str(e)) from e
        raise
    except Exception as e:  # a read that failed for a reason other than "not there"
        why = TR.words(e) or "Sign in as someone who may manage IAM."
        raise NoAws(f"Could not read what is there. {why}") from e
    plan.refused, plan.blocked = diagnostic(plan.refused), diagnostic(plan.blocked)
    doc: dict[str, Any] = {"status": "planned" if plan.calls else "nothing to do", "plan": plan.to_dict()}
    lines = _setup_text(plan, settings, args)
    unkept = ""
    if plan.role_check is not None:
        # Kept for the console's Settings > S3 role line (status only; reads nothing more).
        from .console_settings import save_role_check
        try:
            save_role_check(State(settings.state_dir), settings.role_name, **plan.role_check)
        except OSError as e:        # setup itself goes on: only the console's line is behind
            unkept = _role_line_unkept(e)
    code = EXIT_OK
    if args.apply and plan.blocked:
        # Something asked for cannot be done, or the role cannot be told: no call at all, as in the console's setup.
        # What the look found stays kept for the role line; it is never replaced by "nothing missing".
        result = apply_setup(plan, aws.client, account)
        doc["status"], doc["result"] = result.status, result.to_dict()
        lines = [lines[0], "", result.message]
    elif args.apply and plan.calls:
        own = SETUP_STEPS.is_own_machine(settings, args.machine)     # before its folder may go
        result = apply_setup(plan, aws.client, GUARD.signed_in(aws, settings, org=args.org_role))
        doc["status"], doc["result"] = result.status, result.to_dict()
        lines += ["", f"Result: {result.status}. {result.message}"]
        lines += [f"  {c['operation']} ({c['region']}): {'ok' if c['ok'] else 'failed'}"
                  for c in result.calls if args.details or not c["ok"]]
        if on_package and result.status == "done":
            lines += _on_package(args, settings, plan, own)
        else:
            lines += _setup_settings(plan)
        code = EXIT_OK if result.status == "done" else EXIT_FAILED
        if result.status == "done" and plan.role_check is not None:
            from .console_settings import save_role_check
            try:
                save_role_check(State(settings.state_dir), settings.role_name, exists=True, adds=[], drops=[],
                                others=plan.role_check.get("others", []))
            except OSError as e:    # the role is made: never told as a failure
                unkept = _role_line_unkept(e)
    elif plan.blocked:
        lines += ["", WOULD_STOP]
    elif plan.calls:
        if args.details:
            lines += _setup_settings(plan)
        lines += ["", "Dry run: nothing was changed. Add --apply to make it."]
        if plan.settings_lines:
            lines.append("It then prints the lines for your settings file.")
    else:
        lines += _setup_settings(plan)
    if plan.refused and args.apply:
        code = EXIT_FAILED  # the rest was made; what it would not touch needs the person
    if unkept:
        lines += ["", unkept]
    emit(args, out, doc, "\n".join(lines))
    return code


def _tips(args: argparse.Namespace, settings: Settings, out: TextIO) -> int:
    state = State(settings.state_dir)
    kept = state.stats() or {}
    found = TIPS.tips(kept.get("stats"), (state.last_check() or {}).get("result"), settings, state.metrics_on())
    doc = {"at": kept.get("at"), "total_saving": TIPS.total(found), "tips": found}
    return emit(args, out, doc, TIPS.text(found, kept.get("at")))


def _owners(args: argparse.Namespace, settings: Settings, out: TextIO, err: TextIO, aws: Any = None) -> int:
    """The people and groups in the settings, the kept Identity Center list and the owners on managed
    buckets (last check). --refresh (aws given) reads the Identity Center list again first."""
    from . import directory as DIR
    from .owners import known_owners
    state = State(settings.state_dir)
    if aws is not None and settings.owner_directory != DIR.IDENTITY_CENTER:
        return fail(args, out, err, "settings", '--refresh needs the setting owner_directory = "identity-center"')
    if aws is not None:
        GUARD.guarded(aws, settings)
    region = settings.identity_center_region or settings.regions[0]
    found = DIR.refresh(settings, state, (lambda service: aws.client(service, region)) if aws is not None else None,
                        force=aws is not None)
    rows = known_owners(settings, state.last_check(), directory=found)
    if found and found.get("error") and not args.json:
        out.write(f"Note: {clean(found['error'])}; showing the list from {when_text(found['at']) if found.get('at') else 'never'}. "
                  f"{found.get('why') or TR.UNKNOWN}\n")
    if aws is not None and settings.group_grants:
        # Settings > S3 > Groups: the account's sign-in roles, read again with the list.
        roles = DIR.refresh_roles(settings, state, lambda: aws.client("iam", "us-east-1"), force=True) or {}
        if not args.json:
            out.write(f"Note: {clean(roles['error'])}. {roles.get('why') or TR.UNKNOWN}\n" if roles.get("error") else
                      f"Sign-in roles: {len(roles.get('roles') or [])} read for Settings > S3 > Groups.\n")
    if args.json:
        out.write(json.dumps(rows, indent=2) + "\n")
        return 0
    if not rows:
        out.write("No known owners yet: name them in the settings owner_people and owner_groups, "
                  "or run a check to read the owners on managed buckets.\n")
        return 0
    # One column for the values: 20 wide, wider for a longer value up to 40 (a longer one pushes only its own label).
    width = min(max(20, *(len(r["value"]) for r in rows)), 40)
    for r in rows:
        out.write(f"{r['value']:<{width}}  {r['label']}\n")
    return 0


def _reads(args: argparse.Namespace, settings: Settings, out: TextIO) -> int:
    """The Forgotten tile's numbers as text or JSON, from what the nightly pass kept (no AWS)."""
    state = State(settings.state_dir)
    buckets = ((state.last_check() or {}).get("result") or {}).get("buckets") or []
    found = FORGOTTEN.summary(state.access_reads(), buckets, datetime.fromtimestamp(state.clock(), timezone.utc),
                              settings.forgotten_after_days,
                              FORGOTTEN.sizes_from(HISTORY.History(settings.state_dir).read()))
    return emit(args, out, found, FORGOTTEN.text(found, settings.access_log_reads))


def _exposure(args: argparse.Namespace, settings: Settings, out: TextIO) -> int:
    """The Exposure tile's numbers as text or JSON, from the last check (no AWS)."""
    last = State(settings.state_dir).last_check() or {}
    found = EXPOSURE.summary(((last.get("result") or {}).get("buckets") or []), EXPOSURE.weights(settings),
                             last.get("at") if isinstance(last.get("at"), str) else None)
    return emit(args, out, found, EXPOSURE.text(found))


def _accounts(args: argparse.Namespace, settings: Settings, out: TextIO, err: TextIO, aws: Any) -> int:
    """The All accounts list: the settings table, and the organization's accounts when org_accounts_from is
    "organizations" (read with org_role_arn, else the own sign-in; only ListAccounts). A sign-in for another account
    than the settings' is refused before the organization is read, and nothing is kept (account_guard.may_read_org)."""
    from . import org as ORG

    if args.refresh and settings.org_accounts_from == ORG.FROM_ORGANIZATIONS:
        DOOR.check_off()        # one that fails later is told beside the kept list

    def read() -> list[dict[str, str]]:
        tool = aws if aws is not None else _aws(args, settings, err)

        def through(role: str | None) -> Any:
            return aws if aws is not None else AwsAccess(
                args.profile, role, **({"endpoint_url": settings.endpoint_url} if settings.endpoint_url else {}))

        GUARD.may_read_org(tool, through(None), settings)
        access = through(settings.org_role_arn or None)
        return ORG.read_accounts(access.client("organizations", ORG.REGION))

    found = ORG.listing(settings.org_accounts, settings.org_accounts_from, State(settings.state_dir), read,
                        lambda: datetime.now(timezone.utc).timestamp(), settings.org_refresh_hours,
                        force=args.refresh, via=settings.org_role_arn, named=GUARD.settings_account(settings)[0])
    if args.refresh and found.source == ORG.FROM_SETTINGS:
        err.write('--refresh reads AWS Organizations only with org_accounts_from = "organizations"; nothing was read.\n')
    code = emit(args, out, found.to_dict(), ORG.text(found))
    return EXIT_FAILED if args.refresh and found.problem and found.source == ORG.FROM_ORGANIZATIONS else code


def _sizes(args: argparse.Namespace, settings: Settings, out: TextIO) -> int:
    state = State(settings.state_dir)
    kept = state.stats() or {}
    found = LIMITS.sizes(kept.get("stats"), (state.last_check() or {}).get("result"), settings)
    doc = {"at": kept.get("at"), "over": len(LIMITS.over(found)), "buckets": found}
    return emit(args, out, doc, LIMITS.text(found, kept.get("at")))


def _setup_text(plan: Any, settings: Settings, args: argparse.Namespace) -> list[str]:
    """Setup's preview: one short screen for the person deciding. The exact calls follow under Details, which emit()
    leaves out unless --details is given."""
    account = "" if plan.account_id == ACCOUNT_PLACEHOLDER else f" for account {plan.account_id}"
    lines = [f"Setup preview{account}" if not args.apply else f"Setup{account}", ""]
    if plan.calls:
        made, changed = setup_parts(plan, settings)
        if made:
            lines += ["This makes:", *(f"  - {x}" for x in made), ""]
        if changed:
            lines += ["This changes:", *(f"  - {x}" for x in changed), ""]
        lines += role_words(plan, settings)
    if plan.already:
        lines += ["Already there:", *(f"  - {a}" for a in plan.already), ""]
    if plan.refused:
        lines += ["Will not touch:", *(f"  - {r}" for r in plan.refused), ""]
    if plan.calls:
        lines += ["To undo it later: tw-s3 uninstall lists every part and how to remove it.", "",
                  f"Details, the exact AWS calls in order ({plural(len(plan.calls), 'call')}):",
                  *WORDS.details(plan.calls)]
    elif not plan.blocked:
        lines.append("Nothing to make: everything is there.")
    return lines


def _setup_settings(plan: Any) -> list[str]:
    """What to put in the settings file, shown once the parts are there (before that there is nothing to name)."""
    lines = []
    if plan.settings_lines:
        lines += ["", "Put these lines in your settings file, so the tool uses what setup made:"]
        lines += [f"  {s}" for s in settings_text(plan.settings_lines)]
    lines += [f"Then {t}." for t in plan.then]
    return lines


def _token_step(token_file: str, apply: bool) -> Any:
    """The kit keeps a token file that is there as it is, but serve and the console refuse one others can
    read or one too short. Install says so (never the token itself); with --apply a loose one is made
    owner-only. None when the file is missing (the kit makes it) or fine."""
    from tidewater_toolkit import console as kit_console    # as in _install
    path = Path(token_file).expanduser()
    if not path.is_file():
        return None
    try:
        short = len(path.read_text(encoding="utf-8").strip()) < kit_serve.MIN_TOKEN_CHARS
    except (OSError, UnicodeDecodeError) as e:
        return kit_console.Step("token file", "needs", f"{path} cannot be read ({e.__class__.__name__}): "
                                                         "delete the file and run install again")
    if short:
        return kit_console.Step("token file", "needs", f"the token in {path} is too short (at least "
                                f"{kit_serve.MIN_TOKEN_CHARS} characters): delete the file and run install again")
    if path.stat().st_mode & 0o077:
        if not apply:
            return kit_console.Step("token file", "would", f"make {path} readable by its owner only (others can read it)")
        os.chmod(path, 0o600)
        return kit_console.Step("token file", "done", f"made {path} readable by its owner only (others could read it)")
    return None


def _writable_folder(folder: str) -> None:
    """Make the folder (as write_files does) and raise PermissionError when files cannot be written in it."""
    path = Path(folder).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    if not os.access(path, os.W_OK | os.X_OK):
        raise PermissionError(13, "Permission denied", str(path))


def _install(args: argparse.Namespace, settings: Settings, out: TextIO, err: TextIO) -> int:
    # Loaded here, not at the top: only install needs it, and it would slow the start of every command.
    from tidewater_toolkit import console as kit_console
    sample = bool(args.sample or settings.sample)
    if sample:
        # Plug in under the id serve --sample answers as (s3-sample), so the console's token for it is accepted.
        settings = replace(settings, plugin_id=sample_plugin_id(settings))
    try:
        url = kit_console.console_url(args.console_url or settings.console_url)
        plug_in = kit_console.PlugIn(settings.plugin_id, settings.base_url, settings.token_file)
        if args.dir:   # before the console is touched: a folder the units cannot go in stops install first
            _writable_folder(args.dir)
        token = _token_step(settings.token_file, args.apply)   # before ensure, so a container copy is the fixed file
        result = kit_console.ensure(plug_in, url, apply=args.apply, start_command=settings.console_start)
    except kit_console.ConsoleError as e:
        return fail(args, out, err, "console", str(e))
    if token is not None:
        result.steps = [token if s.what == "token file" else s for s in result.steps]
        if token.state == "needs":
            result.status = "failed"
            result.message = f"The token file cannot be used: {token.detail}."
        elif token.state == "would" and result.status == "failed":
            # The kit stops at a file others can read and looks no further, but --apply makes it owner-only first.
            result.steps.append(kit_console.Step("console", "would", "look at it once the token file is fixed"))
            result.status = "planned"
            result.message = "Dry run: nothing changed. Add --apply to do this."
        elif result.status == "unchanged":
            result.status = "done" if args.apply else "planned"
            result.message = "Done." if args.apply else "Dry run: nothing changed. Add --apply to do this."
    command = ["tw-s3", "serve"] + (["--sample"] if args.sample else [])
    if args.settings:
        command += ["--settings", str(Path(args.settings).expanduser().resolve())]
    if args.profile:
        command += ["--profile", args.profile]
    name = f"{settings.plugin_id}-serve"
    unit = {n: STOPPING.unit(t) for n, t in
            kit_schedule.service_unit(name, command, "Tidewater S3 service (/v1/ for the console)").items()}
    # The nightly check goes with the service (same settings and profile): without it the last check
    # only gets older. Sample mode has no AWS to check.
    timer = {} if sample else _check_units(args, settings)
    check_name = f"{settings.plugin_id}-check"
    written = [str(p) for p in kit_schedule.write_files(args.dir, {**unit, **timer})] if args.dir else []
    steps = kit_schedule.install_steps(name, "service")
    check_steps = kit_schedule.install_steps(check_name, "systemd")[1:] if timer else []
    # The shared tag rules: the first tool installed on a machine starts the file with Owner required
    # (an existing file is never changed). Dry run unless --apply, like the rest of install.
    rules_file, seeded = TAGS.RULES.seed_rules(settings.tag_rules_file or None, apply=args.apply)
    doc = {**result.to_dict(), "service_unit": unit, "check_timer": timer, "check_install": check_steps,
           "written": written, "service_install": steps,
           "tag_rules": {"file": str(rules_file), "started": seeded and args.apply, "would_start": seeded and not args.apply}}
    tag_line = (f"Tag rules: {'started' if args.apply else 'would start'} {rules_file} with Owner required "
                "(every Tidewater tool reads it; the console's Settings > Tags page edits it)."
                if seeded else f"Tag rules: {rules_file} is there already; left as it is.")
    lines = [kit_console.steps_text(result), tag_line, "",
             f"The console reaches the tool at {settings.base_url}: keep `{' '.join(command)}` running."]
    if written:
        lines.append(("Units written: " if timer else "Unit written: ") + ", ".join(written)
                     + (". To install them, in that folder:" if timer else ". To install it, in that folder:"))
        lines += [f"  {s}" for s in steps + check_steps]
    elif timer:
        lines.append(f"Add --dir DIR to write a systemd unit ({name}.service) that keeps it running, and the "
                     f"nightly check's timer ({check_name}.timer).")
    else:
        lines.append(f"Add --dir DIR to write a systemd unit ({name}.service) that keeps it running.")
    emit(args, out, doc, "\n".join(lines))
    return EXIT_FAILED if result.status in ("needs-console", "failed") and args.apply else EXIT_OK


def _plan_or_apply(args: argparse.Namespace, plan: Plan, aws: Any, out: TextIO, settings: Settings, err: TextIO) -> int:
    """Shared by change and adopt: show (and save) the plan; with --apply, make it now."""
    plan = AS_FOUND.check(plan, aws.s3)
    plan = SYSTEM.note_plan(plan)
    plan = KEYS.note_plan(plan, lambda r: aws.client("kms", r))
    plan = DENY.note_plan(plan, settings, lambda: aws.s3(plan.region), lambda r: aws.client("kms", r))
    plan = _next_days(args, plan, aws, settings)
    if args.plan_file:
        plan.write(args.plan_file)
    left = UNDO.stopped_request(UNDO.folder_for(settings.state_dir), plan)
    if left and not args.json:
        err.write(clean(f"{left.words}. This plan is made from how things are now, so it holds only what is left"
                        f"{'' if plan.calls else ': nothing'}.") + "\n")
    if not args.apply or not plan.calls:
        status = "planned" if plan.calls else "nothing to do"
        doc = {"status": status, "plan": plan.shown(), "plan_file": args.plan_file}
        emit(args, out, doc, _plan_text(plan, args.plan_file, dry_run=bool(plan.calls), adds_apply=True))
        return EXIT_OK
    result = apply_plan(plan, aws.s3(plan.region), _account(aws, settings), settings=settings,
                        target_for=lambda service, r: aws.client(service, r),
                        confirm=getattr(args, "confirm", None), kms_for=lambda r: aws.client("kms", r))
    if result.status == "refused" and hasattr(args, "confirm") and args.confirm != plan.bucket and needs_name(plan):
        result.message += f" Give --confirm {plan.bucket} to make it."
    if left and result.status != "refused":
        result.message += f" {left.words}; this one made what was left."
    _wait_for_report(plan, result.status, settings)
    doc = {"status": result.status, "plan": plan.shown(), "plan_file": args.plan_file, "result": result.to_dict()}
    emit(args, out, doc, _plan_text(plan, args.plan_file, dry_run=False) + "\n" + result_text(result))
    return apply_exit(result.status)


def _table_name(args: argparse.Namespace, settings: Settings, code: str, account: str) -> str:
    """The suggested name of tw-s3 tables new --project P without NAME: the naming rule of buckets, without the ending of account
    regional names, which table buckets don't have."""
    req = BucketRequest(owner=args.owner, purpose="", environment=args.environment, sensitivity=args.sensitivity, retention_days=0,
                        region=args.region or TABLES.regions(settings)[0], scope="project", project=args.project)
    return bucket_name(req, replace(settings, account_regional_names=False), account, code)


def _table_tags(args: argparse.Namespace, settings: Settings, request: dict[str, Any]) -> dict[str, str]:
    """The person's own tags of a new table bucket, by the same list and required tags as tw-s3 new. No Description and no Purpose is
    asked, as a table bucket has neither."""
    listed, tool = TAGS.listed(settings), TABLES.tags_for(request, settings)
    if listed is not None and (bad := {
            f: w for f, w in TAGS.list_check(settings, listed, TAGS.parse(args.tag), tool, personal=not args.project)[0].items()
            if f not in ("description", "purpose")}):
        raise PlanRefused({f: f"{w} Use --{'tag KEY=VALUE' if f == 'tags' else f}." for f, w in bad.items()})
    own = TAGS.check(TAGS.parse(args.tag), settings)
    if listed is None and (missing := TAGS.missing_required(own, settings)):
        raise PlanRefused({"tags": TAGS.required_words(missing, settings) + ": add " + " ".join(f"--tag {k}=VALUE" for k in missing)})
    if listed is None and (bad := TAGS.value_problems({**own, **tool}, settings)):
        raise PlanRefused(bad)
    return own


def _tables(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO) -> int:
    """tw-s3 tables: list and show read only; the others plan (and with --apply make) one tables plan."""
    do, words = args.do, list(args.words)
    counts = {"list": (0, 0), "show": (1, 1), "new": (0 if args.project else 1, 1), "delete": (1, 1), "maintenance": (2, 2),
              "analytics": (1, 1), "namespace": (3, 3 + TABLES.MAX_NAMESPACES)}
    low, high = counts[do]
    if not low <= len(words) <= high or (do == "namespace" and words[1] != "add") or \
            (do == "maintenance" and words[1] not in TABLES.CHOICES) or (do == "analytics" and words[0] not in TABLES.CHOICES):
        raise PlanRefused({"usage": TABLE_USAGE[do]})
    removal = {"unreferenced_days": args.unreferenced_days, "noncurrent_days": args.noncurrent_days}
    name = words[0] if words and do != "analytics" else ""
    kw: dict[str, Any] = {}
    if do == "new":
        kw = dict(owner=args.owner, environment=args.environment, sensitivity=args.sensitivity, storage=args.storage,
                  choice="off" if args.no_file_removal else "on", namespaces=args.namespace, analytics=args.analytics,
                  **removal)
        if args.project:
            kw |= {"scope": "project", "project": args.project}
        kw["tags"] = _table_tags(args, settings, {**kw, "removal": {"status": "disabled"}})
        code = args.code or new_code()
        if args.code and not CODE_RE.fullmatch(args.code):
            raise PlanRefused({"code": "4 lowercase letters or digits"})
        if not words:
            name = _table_name(args, settings, code, ASKED.ANY_ACCOUNT)
    elif do == "namespace":
        kw = {"namespaces": words[2:]}
    elif do == "maintenance":
        kw = {"choice": words[1], **removal}
    elif do == "analytics":
        kw = {"choice": words[0]}
    ASKED.table_bucket(settings, do, name, args.region, **kw)
    account = _account(aws, settings)
    if do == "new" and not words:
        name = _table_name(args, settings, code, account)
    if do == "list":
        doc = TABLES.listing(aws, account, settings, args.region)
        return emit(args, out, doc, TABLES.list_text(doc))
    if do == "show":
        doc = TABLES.show(aws, account, settings, words[0], args.region)
        return emit(args, out, doc, TABLES.show_text(doc))
    plan = TABLES.plan_tables(aws, account, settings, do, name, args.region, **kw)
    return _plan_or_apply(args, plan, aws, out, settings, err)


def _change(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO) -> int:
    """With no option, the plan only brings logging, and anything found loosened, back in line."""
    retention = parse_retention(args.retention, settings) if args.retention is not None else None
    ASKED.change(settings, owner=args.owner, description=args.description, add_folders=args.add_folder,
                 remove_folders=args.remove_folder, transitions=args.transition, set_tags=args.tag or None,
                 remove_tags=args.remove_tag)
    plan = plan_change(aws.s3, _account(aws, settings), settings, args.bucket, retention_days=retention, owner=args.owner,
                       description=args.description,
                       sensitivity=args.sensitivity, add_folders=args.add_folder,
                       remove_folders=args.remove_folder, set_tags=args.tag or None,
                       transitions=args.transition,
                       old_version_days=args.old_version_days, upload_days=args.upload_days,
                       overview=_kept_sizes(args, settings),
                       remove_tags=args.remove_tag)
    return _plan_or_apply(args, plan, aws, out, settings, err)


def _adopt(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO) -> int:
    retention = parse_retention(args.retention, settings) if args.retention is not None else 0
    req = BucketRequest(owner=args.owner, purpose=args.purpose, environment=args.environment,
                        sensitivity=args.sensitivity, retention_days=retention, folders=_folders(args, settings),
                        scope="project" if args.project else ("personal" if args.personal else ""),
                        project=args.project, description=args.description)
    ASKED.adopt(settings, req)
    plan = plan_adopt(aws.s3, _account(aws, settings), settings, args.bucket, req, tags_only=args.only_tags)
    return _plan_or_apply(args, plan, aws, out, settings, err)


def no_terminal(inp: Any) -> bool:
    """True when nobody can type at inp: a pipe, a file, closed or no input at all (pages, scripts, services).
    A typed name is then never asked for."""
    try:
        return not inp.isatty()
    except (AttributeError, ValueError, OSError):
        # The docstring: closed or no input at all counts as nobody typing.
        return True


def _no_terminal_refusal(name: str, what: str) -> str:
    return (f"there is no terminal to type the {what} name in, so nothing was deleted; "
            f"add --confirm {name} to delete it")


def _delete(args: argparse.Namespace, settings: Settings, aws: Any, out: TextIO, err: TextIO,
            inp: TextIO) -> int:
    # Without a terminal (a page, a script, a pipe) the prompt would read nothing and say "Stopped", or wait on
    # a caller that never types: refused at once, before AWS is asked, naming --confirm.
    if args.confirm is None and not args.plan_file and not args.json and no_terminal(inp):
        raise PlanRefused({"confirm": _no_terminal_refusal(args.bucket, "bucket")})
    account = _account(aws, settings)
    plan = (express.delete_plan(aws, account, settings, args.bucket) if is_express(args.bucket)
            else plan_delete(aws.s3, account, settings, args.bucket, aws.client))
    if args.plan_file:
        plan.write(args.plan_file)
        doc = {"status": "planned", "plan": plan.shown(), "plan_file": args.plan_file}
        return emit(args, out, doc, _plan_text(plan, args.plan_file, dry_run=True))
    confirm = args.confirm
    if confirm is None:
        if args.json:
            raise PlanRefused({"confirm": f"with --json, give --confirm {plan.bucket}"})
        out.write(_shown(args, _plan_text(plan, None, dry_run=False)) + "\n")
        confirm = ask_typed_name(plan.bucket, "bucket", err, inp)
        if not confirm:
            out.write("Stopped: nothing was deleted.\n")
            return EXIT_FAILED
    result = apply_plan(plan, aws.s3(plan.region), account, confirm=confirm, settings=settings,
                        target_for=aws.client)
    doc = {"status": result.status, "plan": plan.shown(), "plan_file": None, "result": result.to_dict()}
    emit(args, out, doc, result_text(result))
    return apply_exit(result.status)


# ------------------------------------------------------------ output

def _plan_text(plan: Plan, plan_file: str | None, dry_run: bool = True, adds_apply: bool = False) -> str:
    # adds_apply: the command makes its plan with --apply (tw-s3 delete alone has no --apply).
    verb = {"create": "Bucket", "change": "Change", "adopt": "Adopt", "fix": "Repair", "delete": "Delete",
            "notify": "Notify", "grant": "Grant", "revoke": "Revoke", "backup": "Backups for", "cors": "CORS for",
            "replicate": "Replication for", "tiering": "Archive tiers for", "inventory": "Inventory for", "empty": "Empty",
            "limit": "Size limit for", "metrics": "Request metrics for", "lock": "Object lock for",
            "access-point": "Access point on", "network": "Network rule for",
            "scan": "Malware scanning for", STOP.ACTION: "Stop managing"}.get(plan.action, "Plan for")
    if plan.action == "empty" and plan.request.get("stop"):
        verb = "Stop emptying"
    if plan.action == "tables":
        verb = {"new": "New table bucket", "namespace": "Namespaces in", "maintenance": "File removal for",
                "analytics": "Analytics catalog", "delete": "Delete table bucket"}.get(plan.request.get("do"), verb)
    lines = [f"{verb} {plan.bucket} in {plan.region}", f"Plan {plan.checksum}", ""]
    # What it does in plain words, its notes, then the exact calls under Details; no calls: say so, never an empty
    # list.
    lines += WORDS.plan_lines(plan.calls, plan.notes)
    if plan_file:
        lines.append(f"Saved to {plan_file}. Apply it with: tw-s3 apply {plan_file}")
    if dry_run:
        how = "Add --apply to make it."
        if needs_name(plan):
            what = "the bucket name"
            how = (f"Apply with --confirm and {what}." if plan_file or (plan.action == "delete" and not adds_apply)
                   else f"Add --apply and --confirm with {what}.")
        lines.append(f"Dry run: nothing was changed in AWS. {how}")
    return "\n".join(lines)


LONG_VALUE = 120   # characters: a value longer than this (a whole bucket policy) is shortened in check's text


def _json_text(v: Any) -> str:
    return NAMES.json_text(v)


def _short_value(v: Any) -> str:
    """A long value in words: a policy by its statements, a list by its entries, anything else cut."""
    if isinstance(v, dict) and ("Statement" in v or UNREAD.UNREADABLE in v):
        return UNREAD.policy_words(v)
    if isinstance(v, list):
        return f"a list of {plural(len(v), 'item')}"
    s = _json_text(v)
    return s if len(s) <= LONG_VALUE else s[:LONG_VALUE - 1] + "…"


def _shown_values(expected: Any, found: Any) -> tuple[str, str]:
    """A difference's two values for check's text: as JSON, or both in words when either is long (a bucket policy
    printed whole made a line of hundreds of characters; --json keeps them whole)."""
    e, f = _json_text(expected), _json_text(found)
    if len(e) <= LONG_VALUE and len(f) <= LONG_VALUE:
        return e, f
    e2, f2 = _short_value(expected), _short_value(found)
    if e2 == f2:   # same shape in words (two policies of 2 statements): say they differ, not that they match
        f2 += ", not the same"
    return e2, f2


def _check_text(doc: dict[str, Any], saved: dict[str, str] | None = None, regions: tuple[str, ...] = (),
                named: Collection[str] = ()) -> str:     # named: the buckets whose repair needs the name typed back
    shortened = False
    lines = [f"Managed buckets: {doc['managed']} ({', '.join(f'{k} {v}' for k, v in doc['counts'].items()) or 'none'})"]
    for b in doc["buckets"]:
        lines.append(f"  {b['bucket']} ({b['region']}): {b['status']}. {b['message']}")
        for d in b["differences"]:
            if words := rules_text(d):
                lines.append(f"      lifecycle: {words}")
                continue
            expected, found = _shown_values(d["expected"], d["found"])
            shortened = shortened or (expected, found) != (_json_text(d["expected"]), _json_text(d["found"]))
            expected, found = tag_side(d["setting"], d["expected"]) or expected, tag_side(d["setting"], d["found"]) or found
            lines.append(f"      {d['setting']}: expected {expected}, found {found}")
        lines += [f"      CORS: {words}" for words in b.get("cors") or ()]
        if b.get("policy_size"):
            lines.append(f"      Policy size: {b['policy_size']}")
    if shortened:
        lines.append("  (Long values are shortened here; tw-s3 check --json shows them whole.)")
    off: dict[str, list[str]] = {}      # an opt-in region that is off: one line for all its buckets
    for e in doc["errors"]:
        if is_off(e.get("error"), e.get("region")):
            off.setdefault(e["region"], []).append(e["bucket"])
    for region, names in sorted(off.items()):
        lines.append(f"  {region_trouble(region)} Not checked there: {and_words(names, most=3, commas_only=True)}.")
    others = [e for e in doc["errors"] if not is_off(e.get("error"), e.get("region"))]
    for e in others:
        where = f" ({e['region']})" if isinstance(e.get("region"), str) and e["region"] else ""
        lines.append(f"  {e['bucket']}{where}: could not check")
        if isinstance(e.get("support"), dict) and e["support"].get("request_id"):     # under it, never in the Why line
            lines.append(f"      {TR.support_words(e['support'])}")
    # Why, once for each reason, with the buckets it is for when there is more than one.
    reasons: dict[str, list[str]] = {}
    for e in others:
        reasons.setdefault(TR.code_words(e.get("error")), []).append(e["bucket"])
    for words, names in reasons.items():
        lines.append("  Why" + (f" ({and_words(names, most=3, commas_only=True)})" if len(reasons) > 1 else "") + f": {words}")
    bad = any(b["status"] != "ok" for b in doc["buckets"])
    nowhere = f"No managed buckets in {' or '.join(regions)}; nothing to check." if regions else \
        "No managed buckets; nothing to check."
    lines.append((nowhere if not doc["buckets"] else "All as the recipe says.")
                 if doc["clean"] else
                 "Differences found. Nothing was changed." if bad else
                 f"{len(doc['errors'])} bucket{'' if len(doc['errors']) == 1 else 's'} could not be checked. "
                 "Nothing was changed.")
    if any(b.get("cors") for b in doc["buckets"]):
        lines.append("CORS is not part of the recipe, so the CORS lines are no differences. tw-s3 cors replaces a bucket's rules.")
    if any(b.get("policy_size") for b in doc["buckets"]):
        lines.append("A policy that is filling up is no difference: nothing is refused yet. tw-s3 who NAME lists what is in it.")
    for b in doc["buckets"]:
        plan = b.get("fix_plan")
        if b.get("fix_plan_error"):
            reason = str(b["fix_plan_error"])
            lines.append(f"No repair plan for {b['bucket']}: {reason}")
        if plan:
            lines.append(f"To repair {b['bucket']}:")
            if plan["calls"]:
                lines += WORDS.steps(plan["calls"], "    ")
                lines += ["  Details, the exact AWS calls in order:", *WORDS.details(plan["calls"], "    ")]
            else:
                lines.append("    Nothing this tool changes by itself.")
            lines += [f"  Note: {n}" for n in plan["notes"] if n.startswith(UNREAD.NOTES)]
            if saved and b["bucket"] in saved:
                name = f" --confirm {b['bucket']}" if b["bucket"] in named else ""
                lines.append(f"  Saved to {saved[b['bucket']]}. Apply it with: tw-s3 apply {saved[b['bucket']]}{name}")
    return "\n".join(lines)


NOTHING_WITHOUT_KEY = "nothing yet (every sensitivity needs a KMS key here, and none is set up)"


def _regions_text(settings: Settings) -> str:
    lines = []
    for r in region_table(settings):
        name = "any other commercial region" if r["region"] == ANY_REGION else r["region"]
        lines.append(f"{name}{' (default)' if r['default'] else ''}")
        if not r["new_buckets"]:
            lines.append("  not offered for new buckets (named in the settings for existing ones)")
        lines.append(f"  KMS key: {r['kms_key'] or 'none'}")
        lines.append(f"  access logs: {r['access_log_bucket'] or 'off (no log bucket named)'}")
        lines.append(f"  can make: {', '.join(r['sensitivities']) or NOTHING_WITHOUT_KEY}")
    return "\n".join(lines)


def _settings_text(s: Settings) -> str:
    return "\n".join(f"{k} = {_json_text(v)}" for k, v in s.to_dict().items())


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
