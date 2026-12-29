"""A refusal as the console's pages say it.

The planners word a refusal for every reader: the fields by the names the code uses, the step often a command or a line
of the settings file. On a page that reads "backup_role_arn: run tw-s3 setup --backups", or sends the reader to a
setting that Settings > S3 does not have. Two things are done here, for the service's answers only:

- line(problems): the answer's message. No name from the code in front: the sentence alone, or, where the words are only
  half a sentence ("pick one of ..."), the field's label as the forms show it. The names stay in the answer's
  `problems`, a part of its own, which is what a script reads and what a console puts beside each field.
- words(problems, ...): refusals whose step cannot be taken in the console get a step that can, or say plainly that
  this version cannot do it from the console.

The command line keeps its own words: there the names are what a person types.
"""
from __future__ import annotations

import re
from typing import Any, Collection

from .refusals import one_line

# The label in front of words that do not stand alone. A field not listed (bucket, plan, kms, grants ...) gets none.
LABELS = {
    "account": "Destination account", "add_folders": "Add folders", "archive_days": "Archive Access after",
    "days": "Days", "deep_days": "Deep Archive Access after", "description": "Description", "destination": "Copy to",
    "environment": "Environment", "event": "Object event", "existing": "Also copy what is already there",
    "folder": "Folder", "folders": "Folders", "ids": "Network ids", "kind": "Kind", "layout": "Folder layout",
    "level": "Access", "limit_gb": "Size limit", "lock_days": "Lock days", "mode": "Access", "name": "Name",
    "namespaces": "Namespaces", "noncurrent_days": "Deleted after", "object_lock": "Object lock",
    "old_version_days": "Keep earlier versions for", "origins": "Websites", "own_tags": "Tags", "owner": "Owner",
    "point": "Access point", "principal": "Who", "project": "Project", "purpose": "Purpose", "region": "Region",
    "remove_folders": "Remove folders", "retention": "Delete files after",
    "retention_days": "Delete files after", "schedule": "Back up", "sensitivity": "Encryption", "shape": "Browsers may",
    "storage": "Storage class", "storage_class": "Storage class of the copies", "tags": "Tags", "target": "Send to",
    "transitions": "Storage transitions", "unreferenced_days": "Marked noncurrent after",
    "upload_days": "Clear unfinished uploads after", "versions": "Versions listed", "vpc": "Network",
    "vpce": "Network ids", "who": "Who", "zone": "Data center",
}
# Problems about the bucket, its key or the plan: no form has a field for them.
NO_FIELD = ("bucket", "confirm", "grants", "kms", "plan")
# A first word that may be given a capital: plain letters only, never a bucket's or a folder's name (crm-prod-1).
PLAIN_WORD = re.compile(r"[a-z]+(?=[ ,;:.]|$)")


def capital(words: str) -> str:
    """The words with a capital first letter, unless they start with a name."""
    return words[0].upper() + words[1:] if PLAIN_WORD.match(words) and not words.startswith("tw-s3") else words


def sentence(field: str, words: str, labels: dict[str, str] | None = None) -> str:
    """One problem as a sentence for a person: never the field's name from the code."""
    words = one_line(words).rstrip(".")
    if not words:
        return ""
    label = (labels if labels is not None else LABELS).get(field, "")
    if words.startswith(("is not ", "is a ")):         # "is not an AWS region name": said beside a field
        words = f"this {words}"
    if label and words[0].islower() and not words.lower().startswith(label.lower()):
        return f"{label}: {words}"
    return capital(words)


def line(problems: dict[str, Any], labels: dict[str, str] | None = None) -> str:
    """Every problem in one message, each once: "Words. Words.". labels: a settings card's fields, in place of the forms'."""
    said = dict.fromkeys(filter(None, (sentence(str(k), str(v), labels) for k, v in problems.items())))
    return " ".join(s if s.endswith(("?", "!")) else f"{s}." for s in said) or "This plan cannot be made."


def on_page(doc: dict[str, Any], labels: dict[str, str] | None = None) -> None:
    """A refused answer, in place: its message for a person. A problem that never has a field beside it (NO_FIELD) gets
    its capital in `problems` too, so a console that shows only what the message lacks shows it once. An answer whose
    message has words of its own (a setup step's) is left as it is. The toolkit's own message is every problem with its field's
    name in front (0.8.2) or only how many there are (0.9)."""
    said = str(doc.get("message", ""))
    if not said.startswith("This cannot go ahead yet") and not any(said.startswith(f"{k}: ") for k in doc["problems"]):
        return
    doc["message"] = line(doc["problems"], labels)
    doc["problems"] = {k: capital(v) if isinstance(v, str) and k in NO_FIELD else v for k, v in doc["problems"].items()}


# ------------------------------------------------------------ steps the console does not have

OUTSIDE_HERE = ("This bucket gives access to an AWS account that is not on this install's list of outside accounts, so nothing "
                "else on it can be changed. Remove that access first, on the bucket's Access page. This version cannot add an "
                "account to the list from the console.")
# How the planners say it: Give access and the rest (grants.py), and network-only access (network.py).
OUTSIDE_SAID = ("external account is not in grant_accounts",
                "this bucket gives access to an AWS account that is not in the setting grant_accounts")
OUTSIDE_TYPED = ("That is in another AWS account, and this version cannot allow outside accounts from the console. Pick a role "
                 "or user in this account.")
NO_KEY = ("This bucket needs an encryption key of your own in {region}, and none is set up there. This version cannot set "
          "one up from the console, so this cannot be done here. Nothing was changed.")
SCAN_NEEDS_EVENTS = ("The scanning of uploads on this bucket needs its event delivery, and this version cannot turn that scanning "
                     "off here. Keep the delivery on.")
REPAIR_FIRST = ("This bucket's encryption is not as it was set up, so its access cannot be changed yet. Press See the repair "
                "plan on the bucket's page first.")
STAYS_ON_KEY = ("The bucket uses your own encryption key; a change cannot move it back to standard encryption. Leave "
                "Encryption as it is to change the rest.")
SCAN_BLOCKS = ("The network rule would block the scanning of uploads on this bucket. This version cannot turn that scanning "
               "off here. Keep any network.")
BACKUPS_NOT_SET_UP = ("Backups are not set up for this install yet, and this version cannot set them up from the console. An "
                      "administrator runs tw-s3 setup --backups once and saves the setting it prints.")
REPLICATION_NOT_SET_UP = ("Replication is not set up for this install yet, and this version cannot set it up from the console. An "
                          "administrator runs tw-s3 setup --replication once and saves the setting it prints.")
OTHER_ACCOUNT_COPIES = ("This version cannot allow copies to another account from the console. Leave Destination account empty to "
                        "copy within this account.")
OTHER_ACCOUNT_EVENTS = ("That is in another AWS account, and this version cannot allow one from the console. Pick a destination in "
                        "this account.")
SCAN_NOT_SET_UP = "Scanning is not set up for this bucket, and this version cannot set it up from the console."
BEING_EMPTIED = ("S3 is emptying this bucket, so nothing else on it can be changed now. To change it, press Stop emptying on the "
                 "bucket's page first.")
ANY_WEBSITE = ("Name each website, like https://app.example.com. This version cannot allow every website (*) from the "
               "console.")

NEEDS_KEY = re.compile(r"needs? (?:their|its) own encryption key in ([a-z0-9-]+), and (?:none is set up there|there is none) yet")
FORMS_THAT_PICK = ("create", "adopt", "change")     # their Encryption field has another answer: web.OWN_KEY_NOT_SET_UP

# Delete's reasons each end in the command that ends them. Where this install's pages, and its role, do not have that
# part, the way on is in AWS's own console, or there is none here (scanning: the tool's own mark on the bucket stays).
# (the part, by its line in offered.py; the command; what stands there instead).
ELSEWHERE = (
    ("malware-scanning", re.compile(r"\(tw-s3 scan \S+ off\)"), "(this version cannot turn that off here)"),
    ("backups", re.compile(r"\(tw-s3 backup \S+ off; "), "(take it out of its backup plan in the AWS Backup console; "),
    ("replication", re.compile(r"\(tw-s3 replicate \S+ off, or to another bucket\)"),
     "(turn that replication rule off in the S3 console)"),
)

# Commands in the middle of a planner's words whose button is on the bucket's page: (the command, the button in its place).
BUTTONS = (("(tw-s3 empty has S3 remove them)", "(the Empty button on the bucket's page has S3 remove them)"),)

# (the start of the planner's words, the page's words). grant_accounts and the key are told apart in words().
INSTEAD: tuple[tuple[str, str], ...] = (
    ("requires the configured KMS key and S3 Bucket Keys", REPAIR_FIRST),
    ("The bucket uses your own encryption key; a change cannot move it back", STAYS_ON_KEY),
    ("run tw-s3 setup --backups", BACKUPS_NOT_SET_UP),
    ("run tw-s3 setup --replication", REPLICATION_NOT_SET_UP),
    ("copies to another account need it in the setting", OTHER_ACCOUNT_COPIES),
    ("destination account is not allowed", OTHER_ACCOUNT_EVENTS),
    ("this bucket is outside scan_buckets", SCAN_NOT_SET_UP),
    ("name each website (https://app.example.com); any origin", ANY_WEBSITE),
    ("S3 is emptying it; stop emptying first", BEING_EMPTIED),
)


def words(problems: dict[str, str], action: str = "", *, outside_typed: bool = False,
          held: Collection[str] = ()) -> dict[str, str]:
    """The same problems under the same names, with the page's words where the planner's step is not one a page has.
    outside_typed: the person typed a role or user of another account. held: the parts this install's pages do not
    offer, by their line in offered.py."""
    out = {}
    for field, said in problems.items():
        text = one_line(said) if isinstance(said, str) else said
        if isinstance(text, str):
            if text.startswith(OUTSIDE_SAID):
                text = OUTSIDE_TYPED if outside_typed else OUTSIDE_HERE
            elif text.startswith("the network rule would block upload scanning") and "malware-scanning" in held:
                text = SCAN_BLOCKS
            elif text.startswith("upload scanning needs the bucket's event delivery") and "malware-scanning" in held:
                text = SCAN_NEEDS_EVENTS
            elif (m := NEEDS_KEY.search(text)) and (action not in FORMS_THAT_PICK or field == "kms"):
                text = NO_KEY.format(region=m.group(1))
            else:
                text = next((new for start, new in INSTEAD if text.startswith(start)), text)
                for command, button in BUTTONS:
                    text = text.replace(command, button)
                for part, command, instead in ELSEWHERE:
                    text = command.sub(instead, text) if part in held else text
        out[field] = text
    return out
