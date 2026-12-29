"""Every refusal in one plain line: what went wrong, then how to fix it.

A refusal's words say what is wrong; most also say the step ("adopt it first", "pick one of ..."). For the ones that
do not, FIXES holds the step, keyed by the start of the words: `*` stands for any text (a bucket name, a number, a
list), and a `$` at the end means the words end there. Specific entries come before wider ones. plain() adds the fix once, so a refusal raised again (with its
problems copied) is not fixed twice.

Where it is used: PlanRefused and FilesRefused add the fix when they are made (so the command line, --json and the
console service all say it); the command line adds the settings or plan-file fix for SettingsError and PlanError
(KIND_FIXES). tests/test_refusals_plain.py reads every refusal in the source and fails when one has no step.
"""
from __future__ import annotations

import re

# Words that say what to do. A refusal holding one of them already ends with its step.
STEP = re.compile(
    r"\b(first|use|run|pick|choose|give|type|name (?:it|the|a|an|each|one|at least|a file|fewer)|add|remove|turn|"
    r"set|ask|try|wait|adopt|sign in|check|write|enter|send|open|make|put|change|fix|delete|empty|stop|leave|"
    r"keep (?:one|it|them|the|a)|move|rename|install|create|say|edit|revoke|replace|select|start|restart|"
    r"again|instead|tw-s3|see|copy|shorten|drop|split|upgrade|aws sso|save|review|go to|look|reload|list (?:the|your"
    r"|available)|serve|answer|restore|ask|connect it)\b", re.IGNORECASE)

ADOPT = "Adopt it first (tw-s3 adopt NAME), or pick a bucket this tool manages."
REPAIR = "Run tw-s3 check --fix-plan and apply the repair, then try again."
TAG_ROOM = "Remove a tag of your own first (tw-s3 change NAME --remove-tag KEY), then try again."
NETWORK = "Let any network reach it first (tw-s3 network NAME any), or turn scanning off."
# The check never repairs an access point: the tool's own point with a broken record is removed and made again.
POINT_REDO = "Remove the point (tw-s3 access-point NAME remove AP) and add it again with its grants."
NOT_OURS = "Change it in the AWS console instead; this tool only lists it."
IN_ACCOUNT = "Name a role or user in this account."
REGION = "Pick a region in service (tw-s3 regions lists them)."
OWN_ROLE = "Use a role in the bucket's account (tw-s3 setup plans one)."

# (start of the words, the step). Checked in order; the first match wins.
FIXES: list[tuple[str, str]] = [
    # The file --settings or TW_S3_SETTINGS names is not there (nothing in it to fix).
    ("settings file not found: *", "Check the path given with --settings or TW_S3_SETTINGS, or leave it out to use the defaults."),
    # A bucket this tool does not manage, or cannot find.
    ("this tool * only *buckets it manages (ManagedBy tag)$", ADOPT),
    ("this tool sets limits only on buckets made or adopted with it *", ADOPT),
    ("this tool * only *buckets it manages$", ADOPT),
    ("* require* a managed bucket", ADOPT),
    ("export needs a complete managed bucket configuration", "Run tw-s3 check and repair what it lists, then export."),
    ("an access point name is *", "Pick a name of that shape."),
    ("S3 keeps names starting xn-- or ending -s3alias for itself", "Pick another name."),
    ("*starts or ends with text S3 keeps for itself", "Pick another name."),
    ("the bucket name must be lowercase letters, digits and single hyphens", "Pick a name of that shape."),
    ("a bucket name is 3 to * characters", "Pick a name of that length."),
    ("no two hyphens in a row", "Remove one of the two hyphens."),
    ("may not end with *", "Pick a name that does not end that way."),
    ("is not an S3 bucket name", "Check the name: 3 to 63 lowercase letters, digits, dots and hyphens."),
    ("there is no bucket of this name in this account",
     "Check the name, and that you are signed in to the bucket's account."),
    ("there is no such bucket in this account", "Check the name, and that you are signed in to the bucket's account."),
    ("it belongs to another account, or this sign-in may not read it",
     "Sign in to the bucket's account, or ask its owner for access."),
    ("it is not being emptied", "There is nothing to stop; tw-s3 empty NAME starts emptying."),
    ("No managed directory bucket by that name", "Check the name, or add its region to the settings' regions."),
    ("Incomplete directory bucket tags", "Run tw-s3 check to see which tags are missing, then add them."),
    # Tags.
    ("S3 allows 50 tags on a bucket; the tool sets *", TAG_ROOM),
    ("the point has no tag space left*", "Revoke a grant on this point you no longer need first, then try again."),
    ("*: a key is at most * characters*", "Shorten the key."),
    ("*: a value is at most * characters*", "Shorten the value."),
    ("access tag changed by hand", REPAIR),
    ("*: a grant tag was changed by hand", POINT_REDO),
    ("that grant is already on the point", "Pick another person or mode; that one is there already."),
    ("no matching grant*", "Check who has access with tw-s3 who NAME, then try again."),
    ("no one to grant", "Pick who gets access."),
    ("grant exceeds the bucket tag size limit", "Revoke a grant you no longer need first (tw-s3 revoke), then try again."),
    ("one grant at a time on a bucket with a KMS key", "Make one grant, apply it, then make the next."),
    ("invalid access tag", REPAIR),
    ("*: its record (tags) was changed by hand", POINT_REDO),
    # Encryption and keys.
    ("the key's policy has no statement of its own",
     "Ask the key's owner to add a statement for the account to its policy, then try again."),
    ("this bucket needs its own encryption key in *, and there is none yet",
     "Run tw-s3 setup --kms, save the settings line it prints, then try again."),
    ("requires the configured KMS key and S3 Bucket Keys", REPAIR),
    ("unknown default encryption", REPAIR),
    ("Express needs the KMS key ARN", "Put the ARN of a key in that region in the setting kms_keys."),
    # Access, grants and roles.
    ("Admin is for this account only", IN_ACCOUNT),
    ("people from another account are not offered", IN_ACCOUNT),
    ("Only a role or user in this account", IN_ACCOUNT),
    ("external account is not in grant_accounts", "Add the account to the setting grant_accounts first."),
    ("Group * has no one in it", "Add people to the group in Identity Center, or pick another group."),
    ("That person has no user name in Identity Center",
     "Pick another person, or give them a user name in Identity Center."),
    ("the backup role must be in the bucket's account", OWN_ROLE),
    ("the replication role must be in the bucket's account", OWN_ROLE),
    ("copies to another account need it in the setting replication_accounts",
     "Add the account to the setting replication_accounts first."),
    ("on a * point: *", "Pick one of those modes."),
    # Access points and networks.
    ("there is no access point * in *", "Check the name (tw-s3 access-point NAME list)."),
    ("* is on another bucket", "Name an access point of this bucket (tw-s3 access-point NAME list)."),
    ("* was not made by this tool*", NOT_OURS),
    ("the setting access_point_pattern uses {*}, which this bucket has no value for",
     "Change the setting access_point_pattern, or give the bucket that tag."),
    ("the network rule blocks the scanner role", NETWORK),
    ("the network rule would block upload scanning", "Turn scanning off first (tw-s3 scan NAME off), or keep any network."),
    ("any takes no VPC endpoints or VPCs", "Leave out --vpce and --vpc, or pick only."),
    ("* is not a * id, like *", "Copy the id as the VPC console shows it."),
    # Scanning, events and export.
    ("another tool manages this protection plan", "Turn scanning off in that tool first, or leave it as it is."),
    ("multiple protection plans found", "Remove all but one in the GuardDuty console, then try again."),
    ("GuardDuty repeated a page of protection plans", "Try again later."),
    ("this bucket is outside scan_buckets in setup", "Add it to the setting scan_buckets and run tw-s3 setup again."),
    ("overlaps an existing notification for this event",
     "Pick another folder. This version's pages cannot change or remove a notification."),
    ("prefix exceeds 1024 bytes", "Shorten the folder."),
    ("destination account is not allowed", "Add the account to the setting event_accounts first."),
    ("destination mismatch or rule is disabled or has a different pattern",
     "Check the rule in EventBridge, or pick another destination."),
    ("could not verify destination existence and read access",
     "Check the destination's name, and that this sign-in may read it."),
    ("only bucket and folder rules can be exported", "Remove the other replication rules first, or export by hand."),
    ("cannot read the * access-log bucket*", "Check that the log bucket is there (tw-s3 setup plans it) and readable."),
    ("cannot read the access-log bucket*", "Check that the log bucket is there (tw-s3 setup plans it) and readable."),
    # Names, regions and layouts.
    ("an existing bucket keeps its name", "Make a new bucket to use a new name."),
    ("the -an suffix requires account regional names",
     "Drop the -an suffix, or turn on account regional names in the settings."),
    ("the regional suffix must match this account and region", "Use this account's number and region, or drop the suffix."),
    ("no layout called *", "Pick one of those layouts."),
    ("there is no table bucket * in *", "Check the name and region (tw-s3 tables list)."),
    ("a table bucket * is already in * in this account", "Pick another name."),
    ("* is not a region in service*", REGION),
    ("*is not an AWS region name*", REGION),
    ("* are not AWS region names*", REGION),
    ("* is not a folder like *", "Give a folder like landing, or landing=30 for its own days."),
    ("up to * characters: *", "Shorten it, or leave out the other characters."),
    ("*: 1 to 255 lower case letters, digits and underscores*", "Pick a name of that shape."),
    ("who owns it: *", "Give the owner's short name, like sales."),
    ("Group * has no sign-in role yet (Settings > S3 > Groups)$", "Give the group a sign-in role in Settings > S3 > Groups first."),
    ("the access-log bucket does not report on itself", "Pick another bucket."),
    # Values and amounts.
    ("must be 12 digits", "Give the twelve-digit account number."),
    ("*: a port is 1 to 65535", "Give a port from 1 to 65535."),
    ("at most * websites", "Name fewer websites."),
    ("at most * in one plan", "Add the rest in a second plan."),
    ("deep archive must come after archive", "Give deep archive more days than archive."),
    ("lock days go with object lock", "Pick an object lock mode, or leave lock days empty."),
    ("versioning is always on for a managed bucket",
     "Leave it on; to keep earlier versions for less time, change earlier version days (tw-s3 storage)."),
    ("This question does not take typed words", "Pick one of its choices."),
    ("this tool plans * requests only", "Send the request type it names."),
    ("it no longer fits the other settings", "Change the other setting first, or drop this change."),
    ("request metrics are turned off in Settings > S3", "Turn on Offer request metrics in Settings > S3 first."),
    ("--sample-buckets takes 0 to *", "Give a number in that range."),
    ("--refresh needs the setting owner_directory", 'Set owner_directory = "identity-center" in the settings first.'),
    # Files on your own sign-in.
    ("S3 takes files up to ", "Split the file into smaller ones."),
    ("The name typed back (*) is not *", "Run it again and type the name exactly."),
    ("There is no bucket * in this account", "Check the name, or sign in to the bucket's account."),
    ("There is no file * in *; no link was made*", "Check the name with tw-s3 files."),
    ("* is not a file", "Name a file, not a folder."),
    ("A share link lasts 1 to * hours", "Give --hours in that range."),
    # AWS Organizations.
    ("AWS Organizations listed more than * pages of accounts",
     "Name the accounts in the setting org_accounts instead."),
    ("AWS Organizations gave the same page of accounts twice",
     "Try again later; if it stays, name the accounts in the setting org_accounts."),
    ("two accounts have the same number", "Try again later; if it stays, name the accounts in the setting org_accounts."),
]

# Words that say only what value is wanted ("one of a, b", "whole days"): the verb before them makes the step
# ("pick one of a, b"). (start of the words, verb).
WANTED: list[tuple[str, str]] = [
    ("one of *", "pick"),
    ("a short name: *", "give"),
    ("3 to 63 lower case letters, digits and hyphens*", "give"),
    ("1 to * days (*", "give"),
    ("on or off", "pick"),
    ("yes or no", "pick"),
    ("VPC endpoints or VPCs", "pick"),
    ("vpce (VPC endpoints) or vpc (VPCs)", "pick"),
    ("only (with --vpce or --vpc) or any", "pick"),
    ("whole *", "give"),
    ("a whole number*", "give"),
    ("a time like *", "give"),
    ("a * id, like *", "give"),
    ("a twelve-digit account number", "give"),
    ("4 lowercase letters or digits", "give"),
    ("a bucket name (*", "give"),
    ("a literal folder path*", "give"),
    ("an Identity Center user name*", "give"),
    ("an Identity Center group with its sign-in role*", "give"),
    ("an object of field values", "send"),
]

# The step for a refusal of a kind when no entry above has one: the settings file, a plan file.
KIND_FIXES = {
    "settings": "Fix it in the settings file, then run the command again (tw-s3 settings shows the values in use).",
    "aws": "Check the sign-in and what it may do, then try again.",
    "plan": "Make the plan again (the same command with --plan-file) and apply that file.",
    "stopped": "Run the same command again when you are ready.",    # Ctrl-C: before, the sign-in step of aws was put here
}


def _compile(start: str) -> re.Pattern[str]:
    """`*` is any text; a `$` at the end means the words end there (else they may go on)."""
    end = start.endswith("$")
    start = start[:-1] if end else start
    body = "".join(".*?" if part == "*" else re.escape(part) for part in re.split(r"(\*)", start))
    return re.compile(body + (r"[.]?$" if end else ""), re.IGNORECASE | re.DOTALL)


_FIXES = [(_compile(start), fix) for start, fix in FIXES]
_WANTED = [(re.compile(_compile(start).pattern + "$", re.IGNORECASE | re.DOTALL), verb) for start, verb in WANTED]


def wanted_verb(words: str) -> str | None:
    """The verb that turns words naming only the wanted value into a step, or None."""
    words = one_line(words)
    return next((verb for pattern, verb in _WANTED if pattern.match(words)), None)


PATHLIKE = re.compile(r"\S*/\S*")


def has_step(words: str) -> bool:
    """True when the words already say what to do. A path or address in them (anything with a /) is not read: a
    folder named like fresh-install or moto-ci-fix is no step."""
    return bool(STEP.search(PATHLIKE.sub(" ", words)))


def entry_for(words: str) -> int | None:
    """The index of the first FIXES entry whose start matches the words, or None."""
    words = one_line(words)
    for i, (pattern, _) in enumerate(_FIXES):
        if pattern.match(words):
            return i
    return None


# Where a settings value was given, put in front of its words by settings.load_settings ("PATH, line N: ",
# "TW_S3_NAME (from the environment): "): not part of the words a step is matched on.
WHERE = re.compile(r"^(?:.*?, line [0-9]+|[A-Z][A-Z0-9_]* \(from the environment\)): ", re.DOTALL)


def fix_for(words: str, kind: str = "") -> str | None:
    """The step to add to these words, or None when they already say it."""
    words = WHERE.sub("", one_line(words), count=1)
    if not words:
        return None
    i = entry_for(words)   # first: a name inside the words ("run-logs") must not read as a step
    if i is not None:
        return FIXES[i][1]
    return None if has_step(words) else KIND_FIXES.get(kind)


def one_line(words: str) -> str:
    """The words on one line: a line break or tab, with the spaces around it, becomes one space. Other spaces stay, so a name
    with two of them, or a wide one, is said as it was given."""
    return re.sub(r"\s*[\t\n\r\v\f\x1c-\x1f\x85]\s*", " ", str(words).strip()).strip()


def plain(words: str, kind: str = "") -> str:
    """The words on one line, then the step when they do not say it already (never twice)."""
    words = one_line(words)
    verb = wanted_verb(words)
    if verb:
        return f"{verb} {words}"
    fix = fix_for(words, kind)
    if not fix or fix in words:
        return words
    if words.endswith("?"):            # "...; did you mean regions?" keeps its question mark
        return f"{words} {fix}"
    return f"{words.rstrip('.;: ')}. {fix}"


def plain_problems(problems: dict[str, str]) -> dict[str, str]:
    """Each field's words with their step (see plain)."""
    return {k: plain(v) if isinstance(v, str) else v for k, v in problems.items()}


def line(problems: dict[str, str]) -> str:
    """Field problems as one line: "field: words. Step; field2: ..."."""
    return "; ".join(f"{k}: {plain(str(v))}" for k, v in problems.items())
