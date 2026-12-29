"""Whether the KMS key a bucket encrypts with works, in plain words: turned off, being deleted, gone, in another region,
or another AWS account's. Read only (kms:DescribeKey): the tool never turns a key on or off and never deletes one.

A bucket whose key does not work looks healthy in S3: its settings read as the recipe says, but files encrypted with
the key cannot be read and new ones are refused. KMS answers NotFoundException for a key that was deleted and for one
that never was, so the words name both.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable

from tidewater_toolkit.aws import causes

from . import denies as DENY
from . import encryption as ENC
from . import trouble as TR
from .plan import Plan
from .verify import default_encryption, error_code

SETTING = "KMS key"            # the difference in a check, and the line on the bucket page
WANTED = "a key S3 can use"
FOREIGN = "another AWS account's"     # all that is known: it works now, or the tool may not see whether it does
STOPS = "S3 cannot read files encrypted with it or take new ones"
NEW_KEY = ("Name a working key in the settings (kms_keys), then see the repair plan; only files written after that use "
           "the new key")

# Where naming another key in the settings mends nothing: the tool has no repair plan for these two kinds of bucket.
NEW_KEY_FOR = {
    "directory": ("S3 keeps the key a directory bucket was given, and this tool does not change it: make a new directory "
                  "bucket with a working key (tw-s3 new --kind express)"),
    "table": ("This tool does not change a table bucket's key: give the bucket a working one (aws s3tables "
              "put-table-bucket-encryption); only tables made after that use it"),
}


@dataclass(frozen=True)
class Key:
    """What is known of one key. short: what is wrong in a few words, None when nothing is. says: the whole sentence
    (no full stop), also for a key that works but is worth a word. fix: what to do."""

    key: str
    short: str | None = None
    says: str | None = None
    fix: str | None = None
    foreign: bool = False        # another AWS account's
    grants_readable: bool = True  # KMS lists no grants of a key that is gone or going
    unread: bool = False

    @property
    def sentence(self) -> str:
        """What is wrong with the key and what to do, as one text."""
        if not self.fix:
            return f"{self.says}."
        return f"{self.says}. {self.fix}" + ("" if "aws kms" in self.fix else ".")   # a command is copied as it is

    def words(self) -> str:
        """The key's trouble in a sentence about the bucket's key, with what to do; the command last, as it is."""
        says = self.says or ""
        if not says:
            return ""
        if says.startswith("Another AWS account's key. "):
            rest = says[len("Another AWS account's key. "):]
            text = "belongs to another AWS account and is " + (rest[0].lower() + rest[1:] if rest else "")
        elif says.startswith("Another AWS account's key: "):
            text = "belongs to another AWS account: " + says[len("Another AWS account's key: "):]
        else:
            text = says
            for prefix, repl in (("Disabled: ", "is disabled: "), ("Being deleted: ", "is being deleted: "),
                                 ("Without its key material, ", "is without its key material, "),
                                 ("Cut off from its key store ", "is cut off from its key store "),
                                 ("Not there: ", "is not there: "), ("In another region (", "is in another region ("),
                                 ("Could not be looked at: ", "could not be looked at: "),
                                 ("KMS says its state is ", "is in a state KMS names ")):
                if text.startswith(prefix):
                    text = repl + text[len(prefix):]
                    break
        full = text if text.startswith("The ") else "The bucket's KMS key " + text
        if self.fix and self.fix.lower().rstrip(".") not in full.lower():
            body = full.rstrip(". ")
            full = body + (". " if not body.endswith((":", ";")) else " ") + self.fix
        if not full.endswith(".") and "aws kms" not in (self.fix or ""):
            full += "."
        return full


def parts(key: str) -> tuple[str, str]:
    """(region, account) an ARN names; empty for a bare key ID or alias, which S3 looks up in the bucket's own."""
    bits = key.split(":", 5)
    return (bits[3], bits[4]) if len(bits) == 6 and bits[0] == "arn" else ("", "")


def look(kms_for: Callable[[str], Any], enc: dict[str, Any] | None, region: str, account: str) -> Key | None:
    """The bucket's key as KMS has it now; None when it has none of its own (S3's keys, or AWS's own KMS key).
    enc: {algorithm, kms_key}, as verify.describe reads it. Raises only what is no answer about the key (a sign-in that ran
    out, AWS too busy); a refusal is an answer: unread."""
    key = str((enc or {}).get("kms_key") or "")
    key_region, owner = parts(key)
    foreign = bool(owner) and owner != account
    if not key or (ENC.aws_key(enc) and not foreign):
        return None
    if key_region and key_region != region:
        return Key(key, f"in another region ({key_region})",
                   f"In another region ({key_region}): S3 only uses a key in the bucket's own region ({region}), so it refuses "
                   "new files", NEW_KEY, foreign, grants_readable=False)
    try:
        found = kms_for(region).describe_key(KeyId=key)["KeyMetadata"]
    except Exception as e:
        code = error_code(e)
        if code == "NotFoundException":
            if foreign:
                return Key(key, "another AWS account's, and not there",
                           f"Another AWS account's key, and KMS finds no such key there: {STOPS}",
                           f"Ask that account's admin. {NEW_KEY}", True, grants_readable=False)
            return Key(key, "not there (deleted?)",
                       f"Not there: KMS has no such key in {region}, so it was deleted or never was. Files encrypted with a "
                       "deleted key are lost for good, and S3 refuses new ones", NEW_KEY, grants_readable=False)
        if TR.trouble_words(code) != TR.trouble_words("AccessDenied"):
            raise
        if foreign:
            return Key(key, FOREIGN, _foreign("this tool may not see whether it is on"), None, True, unread=True)
        return Key(key, None, "Could not be looked at: the tool's role may not read this key (kms:DescribeKey)",
                   "tw-s3 setup gives it that for the keys in the settings (kms_keys)", unread=True)
    return _state(key, found, region, foreign)


def of_kind(found: Key | None, kind: str) -> Key | None:
    """The same answer for a directory bucket or a table bucket (kind: "directory" or "table"): what to do about a key
    that is gone or in another region is said for that kind, as the settings' key and a repair plan do not reach it."""
    if found is None or not found.fix or NEW_KEY not in found.fix:
        return found
    return replace(found, fix=found.fix.replace(NEW_KEY, NEW_KEY_FOR[kind]))


def _foreign(rest: str) -> str:
    return ("Another AWS account's key: that account can turn it off, delete it or stop sharing it, and then "
            f"{STOPS}; {rest}")


def _state(key: str, found: dict[str, Any], region: str, foreign: bool) -> Key:
    state = str(found.get("KeyState") or "")
    name = found.get("Arn") or key       # these two commands take no alias
    cancel = f"aws kms cancel-key-deletion --region {region} --key-id {name}"
    enable = f"aws kms enable-key --region {region} --key-id {name}"
    who = "Ask that account's admin to " if foreign else ""
    readable = True
    if state == "Disabled":
        short, says = "disabled", f"Disabled: {STOPS} until it is turned on"
        fix = f"{who}turn it on: {enable}" if foreign else f"Turn it on: {enable}"
    elif state in ("PendingDeletion", "PendingReplicaDeletion"):
        when = found.get("DeletionDate")
        day = f" on {when:%Y-%m-%d}" if hasattr(when, "strftime") else ""
        short = f"being deleted{day}"
        says = (f"Being deleted: KMS deletes it{day or ' once its copies in other regions are gone'}, and every file encrypted "
                f"with it is then lost for good. Until then {STOPS}")
        fix = (f"{who or 'To '}keep it: {cancel} and then {enable}")
        readable = False
    elif state == "PendingImport":
        short = "without its key material"
        says = f"Without its key material, which was imported and has run out or been removed: {STOPS}"
        fix = f"{who}import the same key material again in AWS KMS" if foreign else \
            "Import the same key material again in AWS KMS"
    elif state == "Unavailable":
        short = "cut off from its key store"
        says = f"Cut off from its key store (CloudHSM or one outside AWS): {STOPS}"
        fix = f"{who}connect the key store again in AWS KMS" if foreign else "Connect the key store again in AWS KMS"
    elif foreign:
        return Key(key, FOREIGN, _foreign("it works now"), None, True)
    elif state in ("Enabled", "Updating", ""):
        return Key(key)
    else:       # Creating, or a state newer than this tool: said, not called a problem
        return Key(key, None, f"KMS says its state is {state}")
    if foreign:
        short, says = f"another AWS account's, {short}", f"Another AWS account's key. {says}"
    return Key(key, short, says, fix, foreign, grants_readable=readable)


class Keys:
    """The keys of one check: each is asked for once, however many buckets use it. When KMS gives no answer about a key it is
    unread, and the bucket's other settings still count; only an error that stops the check (a sign-in that ran out) is raised."""

    def __init__(self, kms_for: Callable[[str], Any], account: str, stops: Callable[[Exception], Any]) -> None:
        self.kms_for, self.account, self.stops = kms_for, account, stops
        self._seen: dict[tuple[str, str], Key | None] = {}

    def look(self, enc: dict[str, Any] | None, region: str) -> Key | None:
        """The key of a bucket in this region as look() has it, asked for once; None when the bucket has none of its own."""
        at = (region, str((enc or {}).get("kms_key") or ""))
        if at not in self._seen:
            try:
                self._seen[at] = look(self.kms_for, enc, region, self.account)
            except Exception as e:
                if self.stops(e):
                    raise
                self._seen[at] = Key(at[1], unread=True)
        return self._seen[at]


def counts(found: Key | None, recipe_key: str | None) -> bool:
    """Whether a check counts it as a difference. Another account's key that works, or that the tool may not see, is
    none when the settings name that very key: somebody chose it."""
    if found is None or found.short is None:
        return False
    return not (found.foreign and found.short == FOREIGN and found.key == recipe_key)


def add_to_entry(entry: dict[str, Any], found: Key | None, recipe_key: str | None) -> None:
    """The key's trouble as a difference of a check's entry, with the whole sentence in its message."""
    if found is None or not (found.unread or counts(found, recipe_key)):
        return
    if not counts(found, recipe_key):
        if not found.foreign:
            entry["message"] += " Its KMS key could not be looked at" + (
                ": the tool's role may not read it." if found.says else " just now.")
        return
    entry["differences"] = [*entry["differences"], {"setting": SETTING, "expected": WANTED, "found": found.short}]
    if entry["status"] == "ok":
        entry["status"] = "differs"
        entry["message"] = entry["message"].replace("As the recipe says.", "Its settings are as the recipe says, but its KMS "
                                                    "key needs a look.", 1)
    entry["message"] += f" KMS key: {found.sentence}"


def only(entry: dict[str, Any]) -> bool:
    """Whether a check's entry differs in nothing but its key: the settings are as the recipe says, so a repair plan
    would have no calls."""
    diffs = entry.get("differences")
    return (entry.get("status") == "differs" and isinstance(diffs, list) and bool(diffs)
            and all(isinstance(d, dict) and d.get("setting") == SETTING for d in diffs))


def broken(entry: dict[str, Any]) -> bool:
    """Whether a check's entry says S3 cannot use the bucket's key now. Another account's key that works, or that the tool may not
    see, needs a look only."""
    return any(isinstance(d, dict) and d.get("setting") == SETTING and d.get("found") != FOREIGN
               for d in entry.get("differences") or [])


def said(entry: dict[str, Any]) -> str:
    """What the check said of the key, with what to do (add_to_entry's sentence), or the few words of the difference."""
    message = entry.get("message") if isinstance(entry.get("message"), str) else ""
    mark = f" {SETTING}: "
    if mark in message:
        return message.split(mark, 1)[1].strip()
    found = next((d.get("found") for d in entry.get("differences") or [] if isinstance(d, dict)), None)
    return f"It is {found}." if isinstance(found, str) and found else ""


def kept(entry: dict[str, Any], plan: Plan) -> list[dict[str, Any]]:
    """The key's trouble the last check found, when an applied plan did not touch the bucket's encryption."""
    if any(c.operation == "PutBucketEncryption" for c in plan.calls):
        return []
    return [d for d in entry.get("differences") or [] if isinstance(d, dict) and d.get("setting") == SETTING]


def with_note(plan: Plan, found: Key | None) -> Plan:
    """A plan that says when the key the bucket has after it does not work: no plan of a bucket mends a key."""
    if found is None or found.short is None or (found.foreign and not found.fix):
        return plan
    note = f"This plan does not fix the bucket's KMS key. {found.sentence}"
    if note in plan.notes:
        return plan
    return replace(plan, notes=(*plan.notes, note))


def note_plan(plan: Plan, kms_for: Callable[[str], Any] | None) -> Plan:
    """A plan's note when the KMS key it leaves the bucket with does not work. Best effort: no answer from KMS (or no
    key of the bucket's own, as on a new bucket with S3-managed encryption, or a table plan) leaves the plan unchanged."""
    if kms_for is None or not getattr(plan, "region", "") or not getattr(plan, "account_id", ""):
        return plan
    enc = plan.expected.get("encryption") if isinstance(plan.expected, dict) else None
    if not (isinstance(enc, dict) and "kms_key" in enc):
        enc = (plan.before or {}).get("encryption") if isinstance(plan.before, dict) else None
    if not (isinstance(enc, dict) and "kms_key" in enc):
        return plan
    try:
        found = look(kms_for, enc, plan.region, plan.account_id)
    except Exception:
        # A note only: the plan stands without it and AWS still has the last word.
        return plan
    return with_note(plan, found)


def encryption_of(client: Any, bucket: str, owner: str) -> dict[str, Any] | None:
    """The bucket's default encryption as verify.describe reads it, or None when it cannot be read."""
    get = getattr(client, "get_bucket_encryption", None)
    if get is None:
        return None
    try:
        answer = get(Bucket=bucket, ExpectedBucketOwner=owner)
    except Exception:
        # The docstring: None when it cannot be read.
        return None
    config = (answer or {}).get("ServerSideEncryptionConfiguration") or {}
    return default_encryption(config)


def _denied_by_kms(error: BaseException, code: str) -> bool:
    """S3 says plain AccessDenied when the key's policy (or its account) does not let the sign-in use it; only the
    message names the kms: action, and not always (see maybe_key). The message is looked at, never shown."""
    if code not in ("AccessDenied", "403"):
        return False
    said = (getattr(error, "response", None) or {}).get("Error") or {}
    return "kms:" in str(said.get("Message") or "").replace("arn:aws:kms:", "")


def kms_code(error: BaseException) -> str:
    """The KMS code of a refusal about the key, for trouble.py's words; else the error's own."""
    return next(iter(sorted(_codes(error) & TR.KMS_REFUSED)), error_code(error))


def _codes(error: BaseException) -> set[str]:
    """Every AWS error code in an error and its causes."""
    return {"KMS.AccessDeniedException" if _denied_by_kms(e, code) else code for e in causes(error) if (code := error_code(e))}


def is_kms_refusal(error: BaseException) -> bool:
    """Whether an AWS error is one about the bucket's KMS key (S3's KMS codes, not a missing bucket permission)."""
    return bool(_codes(error) & TR.KMS_REFUSED)


def foreign_words() -> str:
    """The words for a key of another AWS account, where no more is known of it."""
    return ("The bucket's KMS key belongs to another AWS account, which controls whether S3 may use it. Ask that account's "
            "admin to let this account use it (or to turn it on if it is off).")


def explain(error: BaseException, client: Any, bucket: str, owner: str, kms_for: Callable[[str], Any] | None = None,
            region: str = "", account: str = "") -> str | None:
    """Why AWS refused a file or plan call because of the bucket's KMS key, in plain words with what to do; None when
    the refusal is something else. Reads the bucket's encryption, and KMS when a sign-in is given, only after a refusal
    that may be about the key."""
    primary = kms_code(error)
    if primary in TR.KMS_REFUSED and (denied := DENY.read(error)) and denied.explicit:
        return DENY.refusal_words(denied, own=True)      # AWS said why: no look at the key's state needed
    if primary not in TR.KMS_REFUSED:
        return None      # a plain AccessDenied stays a permission refusal: no extra read on every one
    enc = encryption_of(client, bucket, owner)
    key = str((enc or {}).get("kms_key") or "")
    if enc is None:
        return TR.code_words(primary)
    if not key or ENC.aws_key(enc):
        return TR.code_words(primary)
    key_region, key_owner = parts(key)
    foreign = bool(key_owner) and bool(account) and key_owner != account
    found: Key | None = None
    if kms_for is not None:
        try:
            found = look(kms_for, enc, region or key_region, account)
        except Exception:
            # No key state: the code's own plain words are used below.
            found = None
    if found is not None:
        if found.foreign and found.short == FOREIGN:
            if found.unread:
                return ("The bucket's KMS key belongs to another AWS account, which controls whether S3 may use it: this tool "
                        "may not see whether it is on. Ask that account's admin to let this account use it (or to turn it on if "
                        "it is off).")
            return ("The bucket's KMS key belongs to another AWS account. Ask that account's admin to let this account use "
                    "it, or to turn it on if it is off.")
        if found.short is not None:
            return found.words()
        return TR.code_words(primary)
    if foreign:
        return foreign_words()
    return TR.code_words(primary)


def maybe_key(client: Any, bucket: str, owner: str, kms_for: Callable[[str], Any], region: str) -> str:
    """After a refusal that names no reason (S3 leaves the KMS part out for some callers): the bucket's KMS key as a
    possible one, when it does not work or is another account's; "" otherwise. Best effort."""
    try:
        found = look(kms_for, encryption_of(client, bucket, owner), region, owner)
    except Exception:
        # The docstring: best effort, "" when the key cannot be looked at.
        return ""
    if found is None or found.short is None:
        return ""
    return " The key may be why: " + (foreign_words() if found.foreign and not found.fix else found.words())


def standin_arn(region: str, account: str) -> str:
    """The made-up key every alias names in a stand-in's region."""
    return f"arn:aws:kms:{region}:{account}:key/00000000-1111-2222-3333-{region.replace('-', '')[:12]:0>12}"


def standin_state(key_states: Any, key: str) -> Any:
    """What a stand-in's KMS says of a key, set under its alias or its ARN: they are one key."""
    if not isinstance(key_states, dict):
        return None
    if key in key_states:
        return key_states[key]
    region, account = parts(key)
    made = standin_arn(region, account)
    if ":alias/" in key:
        return key_states.get(made)
    # An error set for the alias (it is gone, or refused) says nothing of the key.
    return next((v for k, v in key_states.items() if key == made and isinstance(v, dict)
                 and k.startswith(f"arn:aws:kms:{region}:{account}:alias/")), None)


def standin_key_code(enc: dict[str, Any] | None, key_states: dict[str, Any], account: str,
                        region: str = "") -> str | None:
    """The S3 error code a stand-in answers when a bucket's default encryption key does not work: Disabled a key turned
    off, a state KMS refuses for one being deleted or without material, NotFound for a key that is gone, AccessDenied
    for another account's key that is not said to work. None when it works."""
    enc = enc or {}
    key = str(enc.get("kms_key") or "")
    if not key or ENC.aws_key(enc):
        return None
    key_region, key_owner = parts(key)
    foreign = bool(key_owner) and bool(account) and key_owner != account
    state = standin_state(key_states, key)
    if isinstance(state, str):
        return {"DisabledException": "KMS.DisabledException", "KMS.DisabledException": "KMS.DisabledException",
                "Disabled": "KMS.DisabledException", "NotFoundException": "KMS.NotFoundException",
                "KMS.NotFoundException": "KMS.NotFoundException", "AccessDeniedException": "AccessDenied",
                "KMS.AccessDeniedException": "AccessDenied"}.get(
                    state, state if state.startswith("KMS") else "KMSInvalidStateException")
    if isinstance(state, dict):
        kstate = str(state.get("KeyState") or "Enabled")
        if kstate in ("Enabled", "Updating", ""):
            return None
        if kstate == "Disabled":
            return "KMS.DisabledException"
        return "KMSInvalidStateException"
    if foreign:
        return "AccessDenied"
    if key_region and region and key_region != region:
        return "KMSInvalidStateException"
    return None
