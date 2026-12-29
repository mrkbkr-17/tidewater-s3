"""Files in a bucket on the person's OWN sign-in: list, download, upload, share links, delete, restore.

The tool's role (setting role_name, "tidewater-buckets") never reads, writes or deletes objects, and nothing here
uses it: FilesAccess makes its session from the person's own profile only (never role_arn) and refuses to run
when that sign-in turns out to be one of the tool's own roles (by role name, after STS says who it is).

- Only the calls in FILES_ALLOWED can be made; anything else is refused before it is sent.
- Every call names the signed-in account as the bucket's expected owner, so a mistyped bucket name of
  someone else's account is refused by S3 instead of read or written.
- Downloads are checked: the bytes are counted and compared with the checksum S3 keeps (SHA-256, CRC32 or another it has;
  checksums.py), of the whole file or of its parts; a file that does not match is not kept. One that cannot be compared is never called the same or different. An ETag
  is never taken for a checksum: with parts or a KMS key it is none. It only says whether a file was written over. A big
  file (over GET_PART_SIZE) comes in byte ranges, kept in a hidden `.tw-s3-parts` folder beside the destination until
  checked: a cut stream goes on from the next byte (a few tries), and a download that stops part-way goes on when the
  same command is run again. Each range asks for the same ETag (IfMatch): a file written over between parts stops with
  plain words and nothing mixed is kept. Uploads send a SHA-256 S3 checks on arrival, and the one
  S3 says it keeps is compared with the file's: one that differs is an error (FilesMismatch), never a file sent;
  large files go in parts (each part checked; a file that changed on this computer meanwhile, other than by growing at
  its end, is not put together). An upload S3 refuses part-way is stopped, so no parts are left
  behind to pay for. One that is cut (no connection, a run-out sign-in, Ctrl-C) keeps its parts, and says so and
  what they cost: put --resume sends only what is missing, after comparing each part S3 has with the file.
- A delete only adds a delete marker: the old version stays and can be restored, which is a copy of that
  version on top. DeleteObjectVersion is never called. Where versioning is off or paused S3 would remove the
  file itself, so the delete is refused there unless the person asks for exactly that (rm --for-good). A whole
  folder (rm --folder, many.py) goes in batches, with delete markers only.
- A restore of more than 5 GB, S3's limit for one copy, is copied in parts inside S3 (nothing is downloaded), saying how
  far it is. It is one whole new version or none. One that is stopped (Ctrl-C, no connection, a run-out sign-in, the process
  killed) keeps its parts and its place (carry_on.py), and the same command copies only the rest; one S3 refuses has its
  parts cleared. Every restore ends with the command that undoes it.
- A share link is a presigned GET link: it makes nothing public, works only as long as its hours and the
  signer's own sign-in, and only for what the signer may read.

Plain functions over a client; tests use botocore's Stubber or the made-up files of SampleFiles.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from urllib.parse import parse_qsl, quote, urlencode
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator, NoReturn

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.aws import GuardedClient, allow_list

from . import archive as ARCH
from . import carry_on as CARRY
from . import door as DOOR
from . import checksums as SUMS
from . import copy_status as COPIES
from . import dates as DATES
from . import denies as DENY
from . import encryption as ENC
from . import file_acl as FILE_ACL
from . import key_health as KEYS
from . import refusals as REFUSALS
from . import safe_paths as SAFE
from . import tag_filter as TAG_FILTER
from . import tags as TAGS
from . import trouble as TR
from . import who_pays as PAYS
from . import whose as WHOSE
from .express_name import is_express
from .mfa_delete import HOW as MFA_HOW
from .recipe import who_lifts
from .retries import NO_ACCELERATE, NOT_SENT, RETRIES, THROTTLED, UNCLEAR, careful, unclear
from .state import when_text

FILES_ALLOWED = {
    "s3": ("HeadBucket", "ListObjectsV2", "ListObjectVersions", "HeadObject", "GetObject", "PutObject",
           "CreateMultipartUpload", "UploadPart", "CompleteMultipartUpload", "AbortMultipartUpload",
           "ListMultipartUploads", "ListParts",
           "DeleteObject", "DeleteObjects", "CopyObject", "UploadPartCopy", "GetObjectTagging", "GetBucketVersioning",
           "GetBucketRequestPayment", "GetBucketLifecycleConfiguration", "GetBucketOwnershipControls", "GetBucketAcl",
           "GetBucketEncryption", "GetObjectAcl", "GetPublicAccessBlock"),
    "sts": ("GetCallerIdentity",),
    "kms": ("DescribeKey",),
}
# What a share link may last: S3's own limit for a presigned link (signature version 4) is 7 days.
S3_LINK_MAX_HOURS = 168
DEFAULT_LINK_HOURS = 24
LINK_WARNING = ("The link stops working early if the key that signed it is turned off, deleted or revoked, if the "
                "sign-in ends, or if access to the file is removed. The tool cannot cancel a link once made: to stop "
                "one, remove that access or turn off the key.")
# Uploads above this go in parts (S3 takes one PUT up to 5 GB; parts are safer and resumable much sooner).
PART_THRESHOLD = 64 * 1024 * 1024
PART_SIZE = 16 * 1024 * 1024
MAX_PARTS = 10_000
MB = 1024 * 1024
PART_MIN = 5 * MB                   # S3's own limits for one part (the last may be smaller)
PART_MAX = 5 * 1024 * MB
COPY_MAX_BYTES = 5 * 1024 ** 3      # CopyObject's own limit; a restore of a larger version goes in parts
PUT_MAX_BYTES = 5 * 1024 ** 3       # PutObject's own limit: a larger upload must go in parts
OBJECT_MAX_BYTES = 10_000 * 5 * 1024 ** 3   # S3's largest file: 10,000 parts of 5 GB, 48.8 TB (S3 says 50 TB; 5 TB before Dec 2025)
COPY_PART_SIZE = 256 * 1024 * 1024  # S3 copies a part before it answers: small enough to stay within the time limit
COPY_AT_ONCE = 8                    # parts copied side by side
PROGRESS_SECONDS = 15               # how often a long copy says how far it is
GET_PART_SIZE = 16 * 1024 * 1024    # downloads over this come in byte ranges, so a cut can carry on from where it stopped
GET_RETRIES = 3                     # tries after a range is cut with no new bytes before stopping and keeping what came
PARTIAL_DIR = ".tw-s3-parts"        # hidden folder beside the destination where a cut download's bytes wait
HEADS_AT_ONCE = 8                   # files asked about side by side (files --encryption, --object-lock, --replication)
# What CopyObject brings along by itself and a copy in parts must be given (tags too, read apart).
COPIED_HEADERS = ("CacheControl", "ContentDisposition", "ContentEncoding", "ContentLanguage", "ContentType", "Expires",
                  "Metadata")
METADATA_LIMIT = 2 * 1024           # S3's own limit for user metadata: the UTF-8 bytes of its keys and values together
DEFAULT_CONTENT_TYPE = "binary/octet-stream"     # what S3 keeps when a file is written without one
BARE_400 = ("400", "BadRequest", "InvalidRequest")      # HeadObject's answer for an SSE-C file without its key
TAGS_NOT_READ = ("Your sign-in may not read the earlier version's tags, so the restored file has none. If it had any, the "
                 "earlier version still does.")
S3_HEADER_LIMIT = 8 * 1024          # S3 takes at most 8 KB of a request's headers together
TAGGING_HEADER_MARGIN = 2 * 1024    # kept for the rest of the request's headers (signature, host and so on)
TAGGING_HEADER_MAX = S3_HEADER_LIMIT - TAGGING_HEADER_MARGIN
PAGE_MAX = 1000
KEY_MAX_BYTES = 1024                # S3's limit for a file's full name, counted in UTF-8 bytes
# The keys of a files page's First page and Next page rows. A file's row goes by its name, and a file can be named "first" or
# "next"; these are longer than any name S3 takes, so no file has one.
FIRST_ROW, NEXT_ROW = (word + "-" * KEY_MAX_BYTES for word in ("first", "next"))
ROLE_SESSION_RE = re.compile(r"arn:aws:sts::[0-9]{12}:assumed-role/([^/]+)/")
ROLE_ARN_RE = re.compile(r"arn:aws:iam::[0-9]{12}:role/(?:.*/)?([^/]+)")
CHUNK = 1024 * 1024
SAMPLE_NOTE = "Example: made-up files (sample mode); no AWS."
SAMPLE_OWNER = "5a" * 32            # the made-up account's canonical ID
# S3's words when a file encrypted with its uploader's key is read or copied without it (InvalidRequest).
SSE_C_SAID = ("The object was stored using a form of Server Side Encryption. The correct parameters must be provided to "
              "retrieve the object.")
# The made-up files of a replicated bucket that are not simply copied: one of each state S3 has.
SAMPLE_COPIED = {"reports/2026-11.csv": "", "reports/2026-12.csv": "FAILED", "images/logo.png": "PENDING"}


SSE_C = "encrypted with a key its uploader keeps (SSE-C)"
SSE_C_WHY = ("It is encrypted with a key its uploader keeps (SSE-C): S3 reads or copies such a file only for someone who "
             "sends that same key with the request, and tw-s3 does not take or keep keys.")
KEY_FILE = "fileb://KEY-FILE"       # where the person's own copy of the key goes in a command to copy


def needs_customer_key(error: BaseException) -> bool:
    """S3's answer to a read or copy of a file encrypted with its uploader's own key (SSE-C) sent without that key:
    GetObject, CopyObject and UploadPartCopy say so with InvalidRequest. (HeadObject answers a bare 400: see sealed.)"""
    if error_code(error) != "InvalidRequest":
        return False
    response = getattr(error, "response", None)
    said = str(((response or {}).get("Error") or {}).get("Message", "")).lower() if isinstance(response, dict) else ""
    return any(words in said for words in ("server side encryption", "server-side encryption", "customer"))


def sealed(client: Any, bucket: str, owner: str, key: str, version_id: str = "") -> dict[str, Any] | None:
    """After a bare 400 from HeadObject: the file (or version) as the bucket lists it, when it is there, which makes it
    one encrypted with its uploader's key; S3 gives no reason with that answer. None when it is not listed, or the
    listing is refused too (then the 400 is more likely the sign-in or the region)."""
    listed = _all_versions(client, bucket, owner, key)
    if listed is not None:
        rows = [v for v in listed[0] if not v["deleted"]]
        return next((v for v in rows if (v["version_id"] == version_id if version_id else v["latest"])), None)
    if version_id:
        return None
    try:
        page = client.list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1, ExpectedBucketOwner=owner)
    except Exception:
        # No entry: the caller treats the file as not sealed and S3 has the last word.
        return None
    entry = next((c for c in page.get("Contents") or [] if c.get("Key") == key), None)
    return None if entry is None else {**_version(entry, False), "version_id": None, "latest": True}


def refuse_customer_key(key: str, version_id: str, nothing: str, how: str,
                        error: BaseException | None = None) -> NoReturn:
    """The plain refusal for a file encrypted with its uploader's own key (SSE-C), never S3's bare answer. nothing:
    what was not done; how: what whoever has the key can do instead."""
    file = f"Version {version_id} of {key}" if version_id else key
    raise FilesRefused(f"{file} is {SSE_C}. S3 reads or copies such a file only for someone who sends that same key "
                       f"with the request, and tw-s3 does not take or keep keys. {nothing} {how}") from error


# Not shown.visible: that one keeps joined emoji and shows wide spaces as escapes, so names would look different here.
def _visible(value: str) -> str:
    """Keep printable Unicode and show terminal controls as escapes."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in value)


def shell_word(value: str) -> str:
    """One word of a command to copy: quoted when it needs it, control characters as Bash escapes."""
    if value.isprintable():
        return shlex.quote(value)
    return "$'" + _visible(value.replace("\\", "\\\\").replace("'", "\\'")) + "'"


def _names(*names: str) -> str:
    """Bucket, file and folder names at the end of a command to copy; -- first when one starts with a dash."""
    return ("-- " if any(n.startswith("-") for n in names) else "") + " ".join(map(shell_word, names))


def look_command(bucket: str, key: str) -> str:
    """The command that shows one file's versions. Not a search in its folder's list: that looks at one page only, which
    another file with thousands of versions can fill."""
    return f"tw-s3 versions {_names(bucket, key)}"


def cost_command(bucket: str, key: str) -> str:
    """The command that says what one file's old versions cost."""
    return f"tw-s3 old-versions {shell_word('--file=' + key)} {_names(bucket)}"


class FilesRefused(Exception):
    """A files command that will not run, in plain words with the step that fixes it (exit 1)."""

    def __init__(self, message: str = "") -> None:
        super().__init__(REFUSALS.plain(_visible(message)))


class FilesInterrupted(FilesRefused):
    """A download the person stopped with Ctrl-C: no refusal, so the command line gives it the kind `stopped`.
    A FilesRefused still, for whoever catches only that."""


class FilesUnclear(Exception):
    """A file change AWS gave no clear answer to: it may or may not have been made, and is not sent again."""


class FilesStopped(Exception):
    """An upload or copy in parts that stopped part-way: the file is as it was, and what became of the parts is said."""


class FilesMismatch(Exception):
    """An upload or copy whose checksum in S3 is not the file's: it does not count as made, and what is in the bucket is said."""


class _FileChanged(FilesMismatch):
    """The file on this computer changed while its parts were sent: what S3 has of it is a mix, and is not put together."""


def _once(call: Callable[..., Any], what: str, look: str, **params: Any) -> Any:
    """Make one file change. what and look: the change, and how to see whether it was made, in plain words."""
    try:
        return call(**params)
    except Exception as e:
        code = error_code(e)
        if not unclear(code):
            raise
        raise FilesUnclear(_visible(f"{what} may or may not have been made: AWS gave no clear answer, and it "
                                    f"was not sent again. Wait a minute, then look with {look}.")) from e


def remember_key_context(client: Any, *, bucket: str, region: str, kms_for: Callable[[str], Any]) -> None:
    """Where to look when S3 refuses a call because of the bucket's KMS key: the region and a KMS client for the
    person's own sign-in. Best effort: a client that takes no attributes
    leaves the plain AWS words in trouble.py."""
    try:
        client._tw_key_context = {"bucket": bucket, "region": region, "kms_for": kms_for}
    except Exception:
        # The docstring: a client that takes no attributes leaves the plain AWS words.
        pass


def key_words(error: BaseException, client: Any, bucket: str, owner: str) -> str | None:
    """When S3 refused a call because of the bucket's KMS key, why in plain words with what to do; else None. Reads
    the bucket's encryption and KMS only after a refusal that may be about the key."""
    if KEYS.is_kms_refusal(error) and (denied := DENY.read(error)) and denied.explicit:
        return DENY.refusal_words(denied, own=True)
    ctx = getattr(client, "_tw_key_context", None)
    if isinstance(ctx, dict) and ctx.get("bucket") == bucket:
        try:
            return KEYS.explain(error, client, bucket, owner, kms_for=ctx.get("kms_for"), region=ctx.get("region", ""),
                                account=owner)
        except Exception:
            # No better words: the refusal is told as S3 gave it.
            return None
    if KEYS.is_kms_refusal(error):
        return TR.code_words(KEYS.kms_code(error))
    return None


def check_key(key: str) -> str:
    """The file's name, refused when S3 could never hold it (so nothing is sent)."""
    try:
        size = len(key.encode("utf-8"))
    except UnicodeEncodeError as e:
        raise FilesRefused("The file's name is not valid text (UTF-8), which S3 needs: give it another name.") from e
    if size > KEY_MAX_BYTES:
        raise FilesRefused(f"The file's name with its folders is {size:,} bytes; S3 takes at most {KEY_MAX_BYTES:,} (an "
                           "accented letter counts as 2, many others as 3 or 4): use a shorter one.")
    return key


def check_prefix(prefix: str) -> str:
    """A folder as clean_prefix gives it, refused when no file's name in S3 could start with it (so nothing is asked)."""
    try:
        size = len(prefix.encode("utf-8"))
    except UnicodeEncodeError as e:
        raise FilesRefused("The folder's name is not valid text (UTF-8), which S3 needs: give another folder.") from e
    if size > KEY_MAX_BYTES:
        raise FilesRefused(f"The folder's name with its slashes is {size:,} bytes; S3 takes at most {KEY_MAX_BYTES:,} for a "
                           "file's whole name (an accented letter counts as 2, many others as 3 or 4): use a shorter one.")
    return prefix


# ------------------------------------------------------------------------------------- whose sign-in this is

def tool_roles(settings: Any) -> tuple[str, ...]:
    """The tool's own roles by name: never used for objects."""
    names = (getattr(settings, "role_name", ""), getattr(settings, "backup_role_name", ""),
             getattr(settings, "replication_role_name", ""))
    return tuple(n for n in names if n)


def role_of(arn: str) -> str:
    """The role name in an assumed-role session or role ARN, else ""."""
    m = ROLE_SESSION_RE.match(arn or "") or ROLE_ARN_RE.fullmatch(arn or "")
    return m.group(1) if m else ""


def refuse_tool_role(arn: str, settings: Any) -> None:
    """Refuse a sign-in that is one of the tool's own roles (checked by role name)."""
    role = role_of(arn)
    if role and role in tool_roles(settings):
        raise FilesRefused(f"This sign-in is the tool's own role {role}, which never reads or writes files. "
                           "Use your own profile: --profile NAME (the one you sign in to AWS with).")


@dataclass(frozen=True)
class SignInKind:
    """A kind of AWS sign-in and the longest AWS lets one last, which a link signed with it cannot outlive."""
    words: str                  # as the start of a sentence: "A role's sign-in"
    max_hours: int | None       # None: it does not run out by itself


SSO_SIGN_IN = SignInKind("An IAM Identity Center (SSO) sign-in", 12)
ROLE_SIGN_IN = SignInKind("A role's sign-in", 12)
TEMPORARY_SIGN_IN = SignInKind("A temporary sign-in of this kind", 36)      # GetSessionToken, GetFederationToken
PERMANENT_KEY = SignInKind("A permanent access key", None)


def kind_of_sign_in(arn: str, temporary: bool | None) -> SignInKind | None:
    """What kind of sign-in this is, from STS's answer and, for a user, whether its keys are temporary (None: not
    known). None when it cannot be told."""
    role = role_of(arn)
    if role:
        return SSO_SIGN_IN if role.startswith("AWSReservedSSO_") else ROLE_SIGN_IN
    who = (arn or "").split(":", 5)[-1]
    if who.startswith("federated-user/"):
        return TEMPORARY_SIGN_IN
    if temporary is None or not (who == "root" or who.startswith("user/")):
        return None
    return TEMPORARY_SIGN_IN if temporary else PERMANENT_KEY


def account_of(arn: str) -> str:
    """The account number in an ARN; "" when it has none."""
    parts = (arn or "").split(":")
    return parts[4] if len(parts) > 4 else ""


class FilesAccess:
    """The person's own AWS sign-in, for files only. role_arn is never taken: files never go through the tool's
    role. session_factory: tests pass one (it gets profile_name)."""

    def __init__(self, profile: str | None, settings: Any, session_factory: Callable[..., Any] | None = None,
                 session: Any = None) -> None:
        self.profile = profile
        self.settings = settings
        self._factory = session_factory
        self._session = session
        self._allowed = allow_list(FILES_ALLOWED)
        self._clients: dict[tuple[str, str], Any] = {}
        self._who: dict[str, str] | None = None

    def session(self) -> Any:
        """The person's boto3 session, made once. An AWS profile that is not there is refused in plain words."""
        if self._session is None:
            kw = {"profile_name": self.profile} if self.profile else {}
            try:
                if self._factory is not None:
                    self._session = self._factory(**kw)
                else:
                    DOOR.may_sign_in()
                    import boto3
                    self._session = boto3.Session(**kw)
            except Exception as e:
                if e.__class__.__name__ == "ProfileNotFound":
                    if (self.profile or "").upper() in STAND_INS:
                        raise FilesRefused(profile_missing(self.profile)) from e
                    raise FilesRefused("AWS profile not found. List available profiles with aws configure list-profiles, "
                                       "or make one with aws configure sso") from e
                raise
        return self._session

    def client(self, service: str, region: str) -> Any:
        """A client for a service in a region, made once and held to the calls files may make (FILES_ALLOWED)."""
        key = (service, region)
        if key not in self._clients:
            from botocore.config import Config
            # The retries of every other client; the time limits stay botocore's, as files can be large.
            # "virtual": a share link names the bucket's region. Otherwise botocore signs links for the global
            # address, which S3 refuses for a bucket in an opt-in region (a name with dots still goes in the path).
            # Never the accelerated address, even when the AWS profile asks for it (retries.NO_ACCELERATE).
            same = {"user_agent_extra": "tw-s3-files/1", "retries": dict(RETRIES)}
            raw = DOOR.guard_client(careful(self.session().client(
                service, region_name=region,
                config=Config(signature_version="s3v4", s3={"addressing_style": "virtual", **NO_ACCELERATE}, **same)
                if service == "s3" else Config(**same))))
            self._clients[key] = FilesClient(raw, service, self._allowed.get(service, frozenset()))
        return self._clients[key]

    def who(self) -> dict[str, str]:
        """Who the sign-in is (STS), refused when it is one of the tool's roles."""
        if self._who is None:
            found = self.client("sts", self.home_region()).get_caller_identity()
            arn = found.get("Arn", "")
            refuse_tool_role(arn, self.settings)
            self._who = {"arn": arn, "account": found.get("Account") or account_of(arn)}
        return self._who

    def home_region(self) -> str:
        """The region to ask first, before the bucket's own is known: the default region of the settings."""
        regions = getattr(self.settings, "regions", ()) or ("us-east-1",)
        return getattr(self.settings, "default_region", "") or regions[0]

    def sign_in_ends(self) -> datetime | None:
        """When the sign-in's keys run out (temporary keys: SSO, a role), or None (long-lived keys)."""
        try:
            creds = self.session().get_credentials()
        except Exception:
            # No sign-in to ask: nothing is said about when it ends; the call itself fails in plain words.
            return None
        end = getattr(creds, "_expiry_time", None)
        if isinstance(end, datetime):
            return end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        return None

    def sign_in_kind(self) -> SignInKind | None:
        """What kind of sign-in this is (how long a share link made with it can last), or None when not known."""
        try:
            creds = self.session().get_credentials()
            temporary = None if creds is None else bool(getattr(creds, "token", None))
        except Exception:
            # Not known: the link is then given the shorter life, to be safe.
            temporary = None
        return kind_of_sign_in(self.who()["arn"], temporary)


class FilesClient(GuardedClient):
    """The kit's guarded client, plus the one local step that is not an AWS call: signing a GET link."""

    def presigned_get(self, bucket: str, key: str, seconds: int, owner: str, version_id: str = "",
                      attachment: str = "") -> str:
        """attachment: a file name; the link then tells the browser to save the file under it, not to show it."""
        self._check("get_object")
        # share_link checks ownership on HEAD. A browser cannot supply an extra signed header.
        params = {"Bucket": bucket, "Key": key}
        if version_id:
            params["VersionId"] = version_id
        if attachment:
            params["ResponseContentDisposition"] = f"attachment; filename*=UTF-8''{quote(attachment, safe='')}"
        return self._client.generate_presigned_url("get_object", Params=params, ExpiresIn=seconds)


class Agreed:
    """A files client for another account's bucket whose reads agree to pay (--agree-to-pay). Only the reads tw-s3 files and
    get make are here, so agreeing can never reach a change. charged: S3 said it charged this account."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.charged = False

    def _read(self, call: Callable[..., dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
        answer = call(**params, RequestPayer="requester")
        if answer.get("RequestCharged") == "requester":
            self.charged = True
        return answer

    def list_objects_v2(self, **params: Any) -> dict[str, Any]:
        return self._read(self._client.list_objects_v2, params)

    def list_object_versions(self, **params: Any) -> dict[str, Any]:
        return self._read(self._client.list_object_versions, params)

    def head_object(self, **params: Any) -> dict[str, Any]:
        return self._read(self._client.head_object, params)

    def get_object(self, **params: Any) -> dict[str, Any]:
        return self._read(self._client.get_object, params)

    def get_object_tagging(self, **params: Any) -> dict[str, Any]:
        return self._read(self._client.get_object_tagging, params)

    def get_object_acl(self, **params: Any) -> dict[str, Any]:
        return self._read(self._client.get_object_acl, params)

    def get_bucket_encryption(self, **params: Any) -> dict[str, Any]:
        """A bucket's setting, not a file: S3 takes no agreement to pay here, so none is sent."""
        return self._client.get_bucket_encryption(**params)


def requester_pays(client: Any, bucket: str, owner: str) -> bool | None:
    """Whether a bucket of the person's own account is Requester Pays; None when their sign-in may not read it."""
    return PAYS.is_on(client.get_bucket_request_payment, bucket, owner)


def bucket_region(client: Any, bucket: str, owner: str) -> str:
    """The bucket's region from HeadBucket (S3 names it in a header even when it refuses)."""
    try:
        answer = client.head_bucket(Bucket=bucket, ExpectedBucketOwner=owner)
    except Exception as e:
        region = (((getattr(e, "response", None) or {}).get("ResponseMetadata") or {})
                  .get("HTTPHeaders") or {}).get("x-amz-bucket-region")
        code = error_code(e)
        if code in ("404", "NoSuchBucket", "NotFound"):
            raise FilesRefused(f"There is no bucket {bucket} in this account.") from e
        if region and code in ("403", "AccessDenied", "301", "PermanentRedirect"):
            return region
        raise
    return (((answer.get("ResponseMetadata") or {}).get("HTTPHeaders") or {}).get("x-amz-bucket-region")
            or answer.get("BucketRegion") or "us-east-1")


def pays_hint(files: Any, bucket: str, command: str) -> str:
    """What to add when S3 refused to list or download: the bucket may be another account's, and Requester Pays.
    command: the AWS command line that agrees to pay. "" when the bucket is in the person's own account, which Requester
    Pays never refuses. S3 gives both refusals the same code, so this says "if"."""
    try:
        owner = files.who()["account"]
        region = bucket_region(files.client("s3", files.home_region()), bucket, owner)
        files.client("s3", region).head_bucket(Bucket=bucket, ExpectedBucketOwner=owner)
    except Exception as e:
        if error_code(e) in ("AccessDenied", "403"):
            return (" tw-s3 reads only buckets of the account you are signed in to. If this one belongs to another account "
                    "and is Requester Pays, S3 also refuses every request that does not agree to pay, and tw-s3 never "
                    "agrees by itself. With access from its owner, add --agree-to-pay OWNER (the owner's twelve-digit account) and "
                    f"your account is charged; or use the AWS command that agrees: {command}")
    return ""


# --------------------------------------------------------------------------------------------- listing

def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return DATES.utc_text(value)
    return str(value or "")


def clean_prefix(prefix: str) -> str:
    """A folder as S3 keys spell it: a slash at the end ("" is the whole bucket). Slashes in front stay: S3 can
    have names that start with one (list_files drops them when the bucket has none)."""
    prefix = prefix or ""
    return prefix if not prefix or prefix.endswith("/") else prefix + "/"


def _real_prefix(client: Any, bucket: str, owner: str, prefix: str, versions: bool, sure: bool = False) -> str:
    """A folder typed with slashes in front, as typed when the bucket has such names, else with one slash fewer at a
    time (only slashes in front are tried; S3 keeps "//" and "." inside a name as typed). sure: for a delete, a folder AWS does not
    let the person list ends it, as it may be the one they mean."""
    if not prefix.startswith("/"):
        return prefix
    look = client.list_object_versions if versions else client.list_objects_v2
    candidate = prefix
    while candidate.startswith("/"):
        try:
            page = look(Bucket=bucket, Prefix=candidate, Delimiter="/", MaxKeys=1, ExpectedBucketOwner=owner)
        except Exception as e:
            if sure or error_code(e) not in ("AccessDenied", "403"):
                raise
            page = {}    # a person let into some folders only: the folder without a slash may be one of them
        if any(page.get(k) for k in ("CommonPrefixes", "Contents", "Versions", "DeleteMarkers")):
            return candidate
        candidate = candidate[1:]
    return candidate


def _asking_restores(bucket: str) -> dict[str, Any]:
    """S3 says in a listing whether an archived file is restored only when asked to; directory buckets hold no archived
    files and do not take the question."""
    return {} if is_express(bucket) else {"OptionalObjectAttributes": ["RestoreStatus"]}


def list_files(client: Any, bucket: str, owner: str, prefix: str = "", *, versions: bool = False,
               limit: int = PAGE_MAX, after: str = "", search: str = "", owners: bool = False) -> dict[str, Any]:
    """One page of a folder: its folders and files (name, size, storage class, modified), at most limit items.
    versions: every version and delete marker (needs ListBucketVersions), with how many each file has.
    after: the next page's mark from the last answer. search: only names containing these letters (this page).
    owners: each file and version with owner_id, the account it belongs to, for whose.mark to compare and take out."""
    prefix = _real_prefix(client, bucket, owner, check_prefix(clean_prefix(prefix)), versions)
    limit = max(1, min(int(limit), PAGE_MAX))
    if versions:
        return _list_versions(client, bucket, owner, prefix, limit, after, search, owners)
    params: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix, "Delimiter": "/", "MaxKeys": limit,
                              "ExpectedBucketOwner": owner, **_asking_restores(bucket),
                              **({"FetchOwner": True} if owners else {})}
    if after:
        params["ContinuationToken"] = after
    page = client.list_objects_v2(**params)
    folders = [{"name": p["Prefix"][len(prefix):], "key": p["Prefix"], "kind": "folder"}
               for p in page.get("CommonPrefixes", [])]
    files = [{"name": o["Key"][len(prefix):], "key": o["Key"], "kind": "file", "size": int(o.get("Size", 0)),
              "storage_class": o.get("StorageClass", "STANDARD"), "archive": ARCH.of_listing(o),
              "modified": _iso(o.get("LastModified")), **_owned(o, owners)}
             for o in page.get("Contents", [])]
    doc = _page(bucket, prefix, folders, files, page.get("NextContinuationToken", "") if page.get("IsTruncated") else "",
                search, versions=False)
    if not (after or search or doc["next"] or folders or doc["files"]) and not isinstance(client, Agreed):
        doc["only_deleted"] = _only_deleted(client, bucket, owner, prefix, bool(files))
    return doc


def _only_deleted(client: Any, bucket: str, owner: str, prefix: str, own: bool) -> bool | None:
    """For a folder or bucket whose normal listing shows no file: whether S3 still keeps something of files deleted from it
    (old versions, or only their delete markers). own: the folder's own marker is there, and is passed over. One small
    read, only to say so: None when it cannot be told, whatever the reason."""
    if is_express(bucket):
        return False        # a directory bucket keeps no versions
    try:
        page = client.list_object_versions(Bucket=bucket, Prefix=prefix, MaxKeys=1, ExpectedBucketOwner=owner,
                                           **({"KeyMarker": prefix} if own else {}))
        return bool(page.get("Versions") or page.get("DeleteMarkers"))
    except Exception:
        # None is "cannot tell": the listing then says nothing about deleted files.
        return None


def _owned(entry: dict[str, Any], owners: bool) -> dict[str, Any]:
    return {"owner_id": (entry.get("Owner") or {}).get("ID")} if owners else {}


def _version(v: dict[str, Any], marker: bool, owners: bool = False) -> dict[str, Any]:
    return {"version_id": v.get("VersionId", "null"), "latest": bool(v.get("IsLatest")),
            "deleted": marker, "size": None if marker else int(v.get("Size", 0)),
            "storage_class": None if marker else v.get("StorageClass", "STANDARD"),
            "archive": None if marker else ARCH.of_listing(v),
            "modified": _iso(v.get("LastModified")), **_owned({} if marker else v, owners)}


def _current(client: Any, bucket: str, owner: str, key: str, owners: bool = False) -> dict[str, Any] | None:
    """A file's current version or delete marker: the first entry S3 lists for its name."""
    page = client.list_object_versions(Bucket=bucket, Prefix=key, MaxKeys=1, ExpectedBucketOwner=owner,
                                       **_asking_restores(bucket))
    entries = [(v, False) for v in page.get("Versions", [])] + [(m, True) for m in page.get("DeleteMarkers", [])]
    return next((_version(v, marker, owners) for v, marker in entries if v["Key"] == key and v.get("IsLatest")), None)


def _list_versions(client: Any, bucket: str, owner: str, prefix: str, limit: int, after: str,
                   search: str, owners: bool = False) -> dict[str, Any]:
    params: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix, "Delimiter": "/", "MaxKeys": limit,
                              "ExpectedBucketOwner": owner, **_asking_restores(bucket)}
    if after:
        key, sep, version = after.rpartition("\n")
        if not sep:
            key, version = after, ""
        params["KeyMarker"] = key
        if version:
            params["VersionIdMarker"] = version
    page = client.list_object_versions(**params)
    folders = [{"name": p["Prefix"][len(prefix):], "key": p["Prefix"], "kind": "folder"}
               for p in page.get("CommonPrefixes", [])]
    rows: dict[str, dict[str, Any]] = {}
    entries = [(v, False) for v in page.get("Versions", [])] + [(m, True) for m in page.get("DeleteMarkers", [])]
    for v, marker in DATES.newest_first(entries, lambda e: e[0]):      # the current one first, whatever its date
        row = rows.setdefault(v["Key"], {"name": v["Key"][len(prefix):], "key": v["Key"], "kind": "file",
                                         "versions": []})
        row["versions"].append(_version(v, marker, owners))
    files = []
    for row in rows.values():
        latest = row["versions"][0]
        if not latest["latest"]:    # its newest versions were on the page before: what it is now is asked for
            latest = _current(client, bucket, owner, row["key"], owners) or latest
        row.update({"deleted": latest["deleted"], "size": latest["size"], "storage_class": latest["storage_class"],
                    "archive": latest["archive"], "modified": latest["modified"], "version_count": len(row["versions"]),
                    **({"owner_id": latest["owner_id"]} if owners else {})})
        files.append(row)
    files.sort(key=lambda r: r["key"])
    nxt = ""
    if page.get("IsTruncated"):
        nxt = page.get("NextKeyMarker", "")
        # A key can contain newlines. Reserve the last one for the version, even if empty.
        if page.get("NextVersionIdMarker") or "\n" in nxt:
            nxt += "\n" + (page.get("NextVersionIdMarker") or "")
    return _page(bucket, prefix, folders, files, nxt, search, versions=True)


def lock_refusal(error: Exception) -> str:
    """An access refusal alone says nothing about Object Lock."""
    response = getattr(error, "response", None)
    if isinstance(response, dict) and error_code(error) in ("AccessDenied", "403", "InvalidRequest", "InvalidArgument"):
        message = str((response.get("Error") or {}).get("Message", "")).lower()
        if any(term in message for term in ("object lock", "objectlock", "legal hold", "retention")):
            return ("S3 refused this request because of Object Lock. Retention protects a version until its end date. "
                    "A legal hold lasts until removed. Check the version with tw-s3 files NAME --versions --object-lock.")
    return ""


def _lock(head: dict[str, Any]) -> dict[str, Any]:
    # Missing headers can mean the caller lacks permission to see retention or holds.
    return {"mode": head.get("ObjectLockMode"), "retain_until": _iso(head.get("ObjectLockRetainUntilDate")) or None,
            "legal_hold": head.get("ObjectLockLegalHoldStatus")}


def _ended(lock: dict[str, Any]) -> bool:
    """Whether the version's retention has run out: S3 goes on reporting its mode and date, but no longer keeps it."""
    until = lock["retain_until"]
    return bool(until) and until <= _iso(datetime.now(timezone.utc))


def _lock_words(lock: dict[str, Any]) -> str:
    parts = []
    if lock["mode"]:
        parts.append(lock["mode"].lower() + " mode")
    if lock["retain_until"]:
        parts.append(("retention ended " if _ended(lock) else "retention ends ") + when_text(lock["retain_until"]))
    if lock["legal_hold"]:
        parts.append("legal hold " + lock["legal_hold"].lower())
    return "Object Lock " + (", ".join(parts) or "details unavailable")


KEEPS_LOCK = "The original version keeps its protection"      # in every such note, so many.py can count them


def _kept_by(lock: dict[str, Any]) -> tuple[bool, bool]:
    """(retention, legal hold): what still keeps the version. Each keeps it by itself, whatever the other does."""
    return bool(lock["mode"] or lock["retain_until"]) and not _ended(lock), lock["legal_hold"] == "ON"


def _lock_note(head: dict[str, Any]) -> str:
    """What keeps the version and what that blocks; "" when nothing does. None of this tool's commands is blocked by it:
    they only add a delete marker or a copy, and never delete a version."""
    lock = _lock(head)
    retention, hold = _kept_by(lock)
    if not (retention or hold):
        return ""
    ends = f"its retention ends ({when_text(lock['retain_until'])})" if lock["retain_until"] else "its retention ends"
    until = " and ".join([*([ends] if retention else []),
                          *(["someone with s3:PutObjectLegalHold removes the hold, which has no end date"] if hold else [])])
    sooner = (" Someone with s3:BypassGovernanceRetention can delete it sooner."
              if retention and not hold and str(lock["mode"]).upper() == "GOVERNANCE" else "")
    return (f"{_lock_words(lock)}. {KEEPS_LOCK}: deleting that version for good is blocked, for clean-up rules too, until "
            f"{'both ' if retention and hold else ''}{until}.{sooner}")


def _copy_lock_note(client: Any, bucket: str, owner: str, key: str, made: str | None) -> str:
    """What protects the copy a restore made of a protected version: S3 never carries a legal hold or
    retention over, and gives the copy the bucket's default retention. One small read; in general words without it."""
    general = "The copy gets the bucket's default retention, if any. Legal holds do not transfer."
    if not has_id(made):
        return general
    try:
        lock = _lock(client.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner, VersionId=made))
    except Exception:       # the copy is made; not being able to look at it is no failure
        return general
    if _kept_by(lock)[0]:
        return f"Legal holds do not transfer. The copy has the bucket's default lock: {_lock_words(lock)}."
    if any(lock.values()):
        return general
    return ("Legal holds and retention do not transfer, and S3 shows no lock on the copy (or your sign-in may not see it). "
            "If the copy must be kept too, have a hold set on it.")


def _copy_locked_note(client: Any, bucket: str, owner: str, key: str, made: str | None) -> str:
    """What a restore of a version that nothing protects says when the copy is locked all the same: S3 gives every new
    version the bucket's default retention, so the copy cannot be deleted for good until it ends. One small read of the
    copy; "" when it shows no running retention, or cannot be looked at (the copy is made; that is no failure)."""
    if not has_id(made):
        return ""
    try:
        lock = _lock(client.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner, VersionId=made))
    except Exception:       # the copy is made; not being able to look at it is no failure
        return ""
    if not _kept_by(lock)[0]:
        return ""
    sooner = (" Someone with s3:BypassGovernanceRetention can delete it sooner."
              if str(lock["mode"]).upper() == "GOVERNANCE" else "")
    return (f"The copy has the bucket's default lock: {_lock_words(lock)}. Deleting the copy for good is blocked, for "
            f"clean-up rules too, until its retention ends.{sooner}")


def _locks_explained(locks: list[dict[str, Any]]) -> list[str]:
    """Lines under a listing: what the modes and holds in it mean. Only those that still keep a version."""
    modes = {str(x["mode"]).upper() for x in locks if x["mode"] and not _ended(x)}
    out = [f"{mode.capitalize()} mode: the version is kept until its retention ends; {who_lifts(mode)}."
           for mode in ("GOVERNANCE", "COMPLIANCE") if mode in modes]
    if any(x["legal_hold"] == "ON" for x in locks):
        out.append("Legal hold: the version is kept until someone with s3:PutObjectLegalHold removes the hold; it has no end "
                   "date, and the end of retention does not lift it.")
    return out


def object_metadata(head: dict[str, Any]) -> dict[str, Any]:
    """The content headers and user metadata S3 keeps for a file, from HeadObject's answer."""
    return {"content_type": head.get("ContentType") or None,
            "content_encoding": head.get("ContentEncoding") or None,
            "cache_control": head.get("CacheControl") or None,
            "user_metadata": dict(head.get("Metadata") or {})}


def _text_value(value: Any) -> str:
    """A metadata header or value as shown: visible text, quoted when spaces or quotes would blur where it ends."""
    shown = _visible(str(value))
    return json.dumps(str(value), ensure_ascii=False) if any(c.isspace() for c in shown) or '"' in shown else shown


def metadata_words(meta: dict[str, Any] | None, ssec: bool = False) -> str:
    """One file's content headers and user metadata, in plain words, for tw-s3 files --metadata. ssec: the file is
    encrypted with its uploader's key, which is why S3 did not describe it."""
    if meta is None and ssec:
        return "metadata not read (S3 describes it only with its uploader's key)"
    if meta is None:
        return "metadata not read (your sign-in may not read this file, or it is gone)"
    parts = []
    if meta.get("content_type"):
        parts.append("type " + _text_value(meta["content_type"]))
    if meta.get("content_encoding"):
        parts.append("encoding " + _text_value(meta["content_encoding"]))
    if meta.get("cache_control"):
        parts.append("cache " + _text_value(meta["cache_control"]))
    user = meta.get("user_metadata") or {}
    if user:
        pairs = [f"{_visible(str(k))}={_text_value(v)}" for k, v in sorted(user.items())]
        parts.append("user " + ", ".join(pairs))
    return "metadata " + (", ".join(parts) if parts else "none")


def add_details(client: Any, bucket: str, owner: str, doc: dict[str, Any], *, encryption: bool, object_lock: bool,
                replication: bool = False, metadata: bool = False, checksums: bool = False) -> None:
    """One HeadObject per listed file or version, however many details are requested."""
    files = [*([doc["folder_marker"]] if doc.get("folder_marker") else []), *doc["files"]]
    rows = [(f["key"], v["version_id"], v) for f in files for v in f["versions"]] if doc["versions"] else \
        [(f["key"], "", f) for f in files]

    def ask(row: tuple[str, str, dict[str, Any]]) -> dict[str, Any] | None:
        key, version_id, entry = row
        if entry.get("deleted"):
            return None     # a delete marker holds nothing
        try:
            asked = {"Bucket": bucket, "Key": key, "ExpectedBucketOwner": owner, **({"VersionId": version_id} if version_id else {})}
            head = head_with_sum(client, **asked) if checksums else client.head_object(**asked)
            if object_lock:
                entry["object_lock"] = _lock(head)
            if replication:
                entry["replication"] = COPIES.of_head(head)
            if metadata:
                entry["metadata"] = object_metadata(head)
            if checksums:
                entry["s3_checksum"] = SUMS.shown(head)
            return ENC.of_file(head) if encryption else None
        except Exception as e:
            code = error_code(e)
            if code in BARE_400:
                return ENC.unread(ENC.CUSTOMER)     # S3 says nothing about an SSE-C file without its key: always said
            if code in ("403", "AccessDenied", "404", "NoSuchKey", "NoSuchVersion", "NotFound"):
                return ENC.unread() if encryption else None
            raise

    with ThreadPoolExecutor(HEADS_AT_ONCE) as pool:
        for (_, _, entry), found in zip(rows, pool.map(ask, rows)):
            if encryption or found is not None:     # why its other details are missing
                entry["encrypted_with"] = found
            if object_lock:
                entry.setdefault("object_lock", None)
            if replication:
                entry.setdefault("replication", None if entry.get("deleted") else COPIES.NOT_READ)
            if metadata:
                entry.setdefault("metadata", None)
            if checksums:
                entry.setdefault("s3_checksum", None)


def is_marker(key: str, size: int | None) -> bool:
    """Whether a file is a folder marker: an empty one whose name ends in a slash, made (by the S3 console, for one) so
    that a folder shows with nothing in it."""
    return key.endswith("/") and not size


def _letters(text: str) -> str:
    """Text for searching: any case, and an accented letter the same whether stored as one character or two."""
    return unicodedata.normalize("NFC", text.lower())


def _page(bucket: str, prefix: str, folders: list[dict[str, Any]], files: list[dict[str, Any]], nxt: str,
          search: str, *, versions: bool) -> dict[str, Any]:
    """The answer for one page. folder_marker: the file that has the folder's own name, which S3 lists in the folder and
    which is not one of its files; not searched for, as it has no name there."""
    own = None if search or not prefix else next((f for f in files if f["key"] == prefix), None)
    files = [f for f in files if not prefix or f["key"] != prefix]
    if search:
        needle = _letters(search)
        folders = [f for f in folders if needle in _letters(f["name"])]
        files = [f for f in files if needle in _letters(f["name"])]
    # One folder up, also where a name has two slashes together ("a//" is in "a/") or starts with one.
    up = "".join(prefix[:-1].rpartition("/")[:2]) if prefix else None
    return {"bucket": bucket, "prefix": prefix, "up": up,
            "folders": folders, "files": files, "folder_marker": own, "versions": versions, "next": nxt or None,
            "only_deleted": None,
            "count": len(folders) + len(files)}


def size_words(n: int | None) -> str:
    """A size for people, like "1.2 GB"; "-" when it is not known."""
    if n is None:
        return "-"
    for unit, step in (("TB", 1024 ** 4), ("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= step:
            return f"{n / step:.1f} {unit}"
    return f"{n} bytes" if n != 1 else "1 byte"


CLASS_WORDS = {"STANDARD": "Standard", "STANDARD_IA": "Infrequent Access", "ONEZONE_IA": "One Zone-IA",
               "INTELLIGENT_TIERING": "Intelligent-Tiering", "GLACIER_IR": "Glacier Instant Retrieval",
               "GLACIER": "Glacier Flexible Retrieval", "DEEP_ARCHIVE": "Glacier Deep Archive",
               "REDUCED_REDUNDANCY": "Reduced Redundancy", "EXPRESS_ONEZONE": "Express One Zone",
               "OUTPOSTS": "S3 on Outposts", "SNOW": "Snow", "FSX_OPENZFS": "FSx for OpenZFS",
               "FSX_ONTAP": "FSx for NetApp ONTAP"}


def class_words(value: str | None) -> str:
    """A storage class by its AWS name in words; one not known here stays as S3 writes it."""
    return "-" if not value else CLASS_WORDS.get(value, value)


def _versions_words(f: dict[str, Any], nxt: str) -> str:
    """How many versions and delete markers a file has, and whether it is deleted. nxt: the next page's mark."""
    markers = sum(v["deleted"] for v in f["versions"])
    kept = len(f["versions"]) - markers
    counts = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((kept, "version"), (markers, "delete marker")) if n]
    split = not any(v["latest"] for v in f["versions"]) or f["key"] in (nxt, nxt.rpartition("\n")[0])
    said = ", ".join(counts) + (" on this page" if split else "")
    if not f.get("deleted"):
        return said
    return said + ("  deleted (restore an older version: tw-s3 restore)" if kept or split else
                   "  deleted (no version is left to restore)")


OWN_NAME = "(the folder itself)"
SSE_C_LISTED = ("SSE-C: S3 lists such a file with its size, class and date, but reads, copies or describes it only for someone "
                "who sends its uploader's key. tw-s3 does not take keys, so it cannot get, link, restore or change the class "
                "of it; deleting it needs no key.")


def _ssec(entry: dict[str, Any]) -> bool:
    return (entry.get("encrypted_with") or {}).get("kind") == ENC.CUSTOMER


NULL_LISTED = ("A version named null has no ID of its own: S3 wrote it before versioning was turned on, or while it was "
               "paused. S3 keeps one such version of a file; while versioning is paused, the next upload, copy or delete of "
               "that file replaces it for good. tw-s3 rm and restore say so before they would.")


MARKER_LISTED = ("A delete marker only says that the file was deleted then: it holds nothing, and the versions under it stay.")


def deleted_words(bucket: str, prefix: str) -> str:
    """For a folder or bucket with no file in it now, of which S3 still keeps deleted ones."""
    return ("No file is here now, but S3 still keeps something of files deleted from here: earlier versions, which can be brought back, "
            f"or only their delete markers. To see them: tw-s3 files {_names(bucket, *([prefix] if prefix else []))} --versions")


def _deleted_lines(doc: dict[str, Any], shown: list[dict[str, Any]]) -> list[str]:
    """What delete markers mean, under a listing of versions that shows some, and how a deleted file comes back."""
    if not any(v["deleted"] for f in shown for v in f["versions"]):
        return []
    lines = [MARKER_LISTED]
    if any(f["deleted"] for f in shown):
        lines[0] += (f" To bring a deleted file back: tw-s3 restore {_names(doc['bucket'])} KEY VERSION, with the file's full name and "
                     "the ID of a version that has a size.")
    if all(f["deleted"] for f in shown):
        lines.append("Every file listed here is deleted, so without --versions none of them is shown.")
    return lines


def list_text(doc: dict[str, Any], limit: int = PAGE_MAX) -> str:
    """limit: the one the page was asked with, named when the listing stopped there."""
    where = f"s3://{doc['bucket']}/{_visible(doc['prefix'])}"
    lines = [where + (" (every version)" if doc["versions"] else "")]
    if doc.get("example"):
        lines.append(SAMPLE_NOTE)
    own = doc.get("folder_marker")
    if own and not doc["versions"] and is_marker(own["key"], own["size"]):
        own = None      # an empty marker only makes the folder show; its versions are listed, so one can be brought back
    shown = [*([own] if own else []), *doc["files"]]
    if not doc["count"] and not own:
        looked = doc.get("tag_filter") or {}
        lines.append("  nothing on this page matches" if doc.get("searched") or looked.get("looked_at") or looked.get("folders_left_out") else
                     "  nothing to show on this page" if doc.get("next") else "  (empty)")
        if doc.get("only_deleted"):
            lines.append(deleted_words(doc["bucket"], doc["prefix"]))
    for f in doc["folders"]:
        lines.append(f"  {_visible(f['name']):<40}  folder")
    for f in shown:
        extra = ""
        if doc["versions"]:
            extra = "  " + _versions_words(f, doc.get("next") or "")
        elif f.get("encrypted_with"):
            extra = "  " + ENC.file_words(f["encrypted_with"])
        if not doc["versions"] and f.get("archive"):     # each version says its own
            extra = f"  {ARCH.words(f['archive'])}{extra}"
        if "object_lock" in f and not f.get("deleted"):
            extra += "  " + _lock_words(f["object_lock"] or _lock({}))
        if f.get("replication"):
            extra += "  " + COPIES.words(f)
        if f.get("other_owner") and not doc["versions"]:     # each version says its own
            extra += "  " + WHOSE.MARK
        if "tags" in f and not doc["versions"]:
            extra += "  " + TAG_FILTER.row_words(f["tags"], doc["tag_filter"]["asked"])
        if "metadata" in f and not doc["versions"] and not f.get("deleted"):
            extra += "  " + metadata_words(f["metadata"], _ssec(f))
        if "s3_checksum" in f and not doc["versions"] and not f.get("deleted"):
            extra += "  " + SUMS.words(f["s3_checksum"], _ssec(f))
        if "acl" in f and not doc["versions"] and doc["acl_view"]["read"]:
            extra += "  " + FILE_ACL.row_words(f["acl"], doc["acl_view"]["blocked"])
        lines.append(f"  {_visible(f['name']) or OWN_NAME:<40}  {size_words(f['size']):>10}  {class_words(f['storage_class']):<26}  "
                     f"{DATES.date_words(f['modified'])}{extra}")
        if doc["versions"]:
            for v in f["versions"]:
                what = "delete marker" if v["deleted"] else f"{size_words(v['size'])}, {class_words(v['storage_class'])}"
                if v.get("archive"):
                    what += f" ({ARCH.words(v['archive'])})"
                if v.get("encrypted_with"):
                    what += ", " + ENC.file_words(v["encrypted_with"])
                if "object_lock" in v and not v.get("deleted"):
                    what += ", " + _lock_words(v["object_lock"] or _lock({}))
                if v.get("replication"):
                    what += ", " + COPIES.words(v)
                if v.get("other_owner"):
                    what += ", " + WHOSE.MARK
                if "tags" in v and not v.get("deleted"):
                    what += ", " + TAG_FILTER.row_words(v["tags"], doc["tag_filter"]["asked"])
                if "metadata" in v and not v.get("deleted"):
                    what += ", " + metadata_words(v["metadata"], _ssec(v))
                if "s3_checksum" in v and not v.get("deleted"):
                    what += ", " + SUMS.words(v["s3_checksum"], _ssec(v))
                if "acl" in v and not v.get("deleted") and doc["acl_view"]["read"]:
                    what += ", " + FILE_ACL.row_words(v["acl"], doc["acl_view"]["blocked"])
                lines.append(f"      {v['version_id']}  {DATES.date_words(v['modified'])}  {what}"
                             + ("  (current)" if v["latest"] else ""))
    if own:
        lines.append(f"{OWN_NAME} is a file named {_visible(own['key'])}, the folder's own name. An empty one only makes the "
                     "folder show when nothing is in it.")
    lines += TAG_FILTER.lines(doc)
    lines += FILE_ACL.lines(doc)
    lines += COPIES.explained([e for f in shown for e in (f["versions"] if doc["versions"] else [f]) if e.get("replication")],
                              shell_word(doc["bucket"]), own=not doc.get("agreed_to_pay"))
    lines += _locks_explained([e["object_lock"] for f in shown for e in (f["versions"] if doc["versions"] else [f])
                               if e.get("object_lock")])
    lines += SUMS.explained([e.get("s3_checksum") for f in shown for e in (f["versions"] if doc["versions"] else [f])])
    lines += WHOSE.words(doc)
    if any(_ssec(e) for f in shown for e in (f["versions"] if doc["versions"] else [f])):
        lines.append(SSE_C_LISTED)
    if doc["versions"]:
        lines += _deleted_lines(doc, shown)
    if doc["versions"] and any(v["version_id"] == "null" for f in shown for v in f["versions"]):
        lines.append(NULL_LISTED)
    if words := PAYS.listing_words(doc.get("requester_pays"), bool(doc.get("agreed_to_pay"))):
        lines.append(words)
    if doc.get("next"):
        mark = doc["next"]
        # Bash double quotes leave a literal backslash-n and expand dollar signs.
        if re.fullmatch(r"[a-zA-Z0-9_./+=:-]+", mark):
            arg = json.dumps(mark)
        else:
            arg = shell_word(mark)
        lines.append(f"Stopped at this page's limit (--limit {limit}" + (", which counts every version" if doc["versions"] else "")
                     + "); there is more." + (" --search looked at this page only." if doc.get("searched") else "")
                     + (" --tag looked at this page only." if doc.get("tag_filter") else ""))
        lines.append("More on the next page: add --after " + arg)
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------- download

b64_sha256 = SUMS.text      # a SHA-256 as S3 sends and takes it: base64, not hex


def sum_of_parts(digests: list[bytes]) -> str:
    """The SHA-256 S3 keeps for a file that came in parts (its "composite" one): that of the parts' own, and how many."""
    return SUMS.of_parts("SHA256", digests)


def head_with_sum(client: Any, **asked: Any) -> dict[str, Any]:
    """HeadObject with the file's checksum, which S3 tells only when asked. For a file with a KMS key that takes a key that
    works and the right to use it, which the rest of the answer does not: refused (S3 gives no reason, only 403 or 400), the
    file is asked about without."""
    try:
        return client.head_object(**asked, ChecksumMode="ENABLED")
    except Exception as e:
        if error_code(e) not in ("AccessDenied", "403", *BARE_400):
            raise
        return {**client.head_object(**asked), SUMS.NOT_READ: True}


def _parts_match(client: Any, this: dict[str, Any], path: Path, length: int, want: SUMS.Kept) -> bool | None:
    """Whether a downloaded file is the one whose parts' checksum S3 keeps. None when that cannot be told, as S3 does not
    say how large its parts are. this: names the very file that was downloaded, for HeadObject."""
    kept, _, said = want.value.partition("-")

    def fits(sizes: list[int]) -> bool:
        with open(path, "rb") as f:
            digests = [SUMS.read(want.algorithm, f, part) for part in sizes]
        return SUMS.of_parts(want.algorithm, digests).partition("-")[0] == kept

    def size(number: int) -> int:
        return int(client.head_object(**this, PartNumber=number)["ContentLength"])

    if said == "1":
        return fits([length])
    try:
        first = client.head_object(**this, PartNumber=1)
        count, step = int(first["PartsCount"]), int(first["ContentLength"])
    except Exception:       # the download itself is whole: only this comparison is left out
        return None
    if said and said != str(count):
        return None
    even = [step] * (count - 1) + [length - step * (count - 1)]
    if 0 < even[-1] <= step and fits(even):
        return True
    try:                    # other programs also send parts of different sizes: ask for each before calling it different
        with ThreadPoolExecutor(HEADS_AT_ONCE) as pool:
            sizes = [step, *pool.map(size, range(2, count + 1))]
    except Exception:
        # None is "cannot tell": the checksum is then not compared, and that is said.
        return None
    if sum(sizes) != length:
        return None
    return sizes != even and fits(sizes)


# S3's answers for a version that is not there, an ID it cannot read, and a delete marker (which has no content).
NO_VERSION = ("NoSuchVersion", "NoSuchKey", "404", "NotFound", "MethodNotAllowed", "405", "InvalidArgument")


def _refuse_archived(bucket: str, key: str, version_id: str, head: dict[str, Any], nothing: str) -> None:
    """Refuse a file that is archived (head: HeadObject's answer) and say how it is restored; a restored one is let
    through. nothing: what was not done."""
    archive = ARCH.of_head(head)
    if archive is None or archive["state"] == ARCH.RESTORED:
        return
    file = f"Version {version_id} of {key}" if version_id else key
    where = ARCH.TIERS.get(head.get("ArchiveStatus") or "") or class_words(head.get("StorageClass"))
    if archive["state"] == ARCH.RESTORING:
        raise FilesRefused(f"{file} is archived ({where}) and its restore from the archive is still under way: it takes "
                           f"{ARCH.takes(head)}, or longer for a bulk restore. {nothing} Try again later.")
    options = f"--bucket {shell_word(bucket)} {shell_word('--key=' + key)}" + (
        f" {shell_word('--version-id=' + version_id)}" if version_id else "")
    raise FilesRefused(f"{file} is archived ({where}) and cannot be read until it is restored from the archive, which takes "
                       f"{ARCH.takes(head)}. {ARCH.cost(head)} {nothing} Restore it in the S3 console, ask the bucket's owner to, or "
                       f"run: aws s3api restore-object {options} --restore-request {shell_word(ARCH.request(head))}")


def _target(key: str, dest: str | None) -> Path:
    name = key.rpartition("/")[2]
    if not name and dest and not Path(dest).expanduser().is_dir():
        return Path(dest).expanduser()      # a file can have a folder's name; get_file refuses one with nothing in it
    if not name:
        raise FilesRefused("That is a folder, not a file: give the file's full name.")
    if not dest:
        return Path(name)
    path = Path(dest).expanduser()
    return path / name if path.is_dir() else path


def _refuse_bytes(cause: Exception | None = None) -> NoReturn:
    raise FilesRefused("The downloaded bytes do not match the checksum S3 keeps for this file; nothing was kept. Try "
                       "again.") from cause


@contextmanager
def _own_check() -> Iterator[None]:
    """botocore compares a whole file's checksum by itself (CRC ones too) as the last byte is read: said in our words."""
    from botocore.exceptions import FlexibleChecksumError
    try:
        yield
    except FlexibleChecksumError as e:
        _refuse_bytes(e)


class _DownloadChanged(Exception):
    """The file S3 holds changed between two byte-range requests."""

    def __init__(self, count: int) -> None:
        super().__init__()
        self.count = count


class _DownloadCut(Exception):
    """A range download stopped part-way (a dropped stream or Ctrl-C): what came so far can be kept."""

    def __init__(self, count: int, stopped: bool, cause: BaseException | None = None) -> None:
        super().__init__(str(cause) if cause else "")
        self.count, self.stopped, self.cause = count, stopped, cause


class _StreamCut(Exception):
    """Reading a range's body stopped before its last byte."""


class _WriteFailed(Exception):
    """Writing the downloaded bytes to this machine failed: not a cut in the network, so not retried."""


def _partial_paths(path: Path) -> tuple[Path, Path]:
    """The data file and its record, hidden beside the destination; one pair for each destination path."""
    folder = path.parent / PARTIAL_DIR
    token = hashlib.sha256(os.path.abspath(str(path)).encode("utf-8", "surrogateescape")).hexdigest()[:32]
    return folder / f"{token}.part", folder / f"{token}.json"


def _drop_partial(data: Path, meta: Path) -> None:
    """Remove a partial download this tool kept, and its hidden folder when nothing else is in it."""
    if not SAFE.is_own_folder(data.parent):     # a link, or someone else's: nothing in it is this tool's to remove
        return
    for p in (data, meta):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            # It cannot be removed: the next download finds it does not fit and starts over.
            pass
    try:
        data.parent.rmdir()
    except OSError:
        # Other files are in it, or it is gone: nothing to tidy.
        pass


def _write_meta(meta: Path, info: dict[str, Any]) -> None:
    SAFE.own_folder(meta.parent)
    temp = meta.with_name(meta.name + ".tmp")
    try:
        with os.fdopen(SAFE.open_plain(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "w", encoding="utf-8") as f:
            f.write(json.dumps(info))
        os.replace(temp, meta)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            # The temp file is gone already (it was renamed) or cannot be removed: nothing reads it.
            pass


def _start_partial(path: Path, info: dict[str, Any]) -> tuple[Path, Path]:
    data, meta = _partial_paths(path)
    SAFE.own_folder(data.parent)
    _write_meta(meta, info)
    try:
        os.close(SAFE.open_plain(data, os.O_WRONLY | os.O_CREAT | os.O_TRUNC))
    except BaseException:
        _drop_partial(data, meta)
        raise
    return data, meta


def _resume_candidate(path: Path, bucket: str, key: str, version_id: str) -> _Partial | None:
    """A partial download of this very file and version beside the destination, if one is there and whole."""
    data, meta = _partial_paths(path)
    if not SAFE.is_own_folder(data.parent):     # none yet; or a link or someone else's, whose bytes are never used
        return None
    if not os.path.lexists(meta):
        if os.path.lexists(data):
            _drop_partial(data, meta)
        return None
    try:
        with os.fdopen(SAFE.open_plain(meta, os.O_RDONLY), encoding="utf-8") as f:
            info = json.loads(f.read())
        size = int(info["size"])
        with os.fdopen(SAFE.open_plain(data, os.O_RDONLY), "rb") as f:
            offset = os.fstat(f.fileno()).st_size
    except Exception:
        # A note or partial file that cannot be read is no use: dropped, and the download starts over.
        _drop_partial(data, meta)
        return None
    if (not isinstance(info, dict) or info.get("bucket") != bucket or info.get("key") != key
            or info.get("asked_version", "") != version_id or size <= 0 or not 0 < offset <= size):
        _drop_partial(data, meta)
        return None
    return _Partial(data, meta, info, offset)


@dataclass
class _Partial:
    data: Path
    meta: Path
    info: dict[str, Any]
    offset: int


def _get_with_key(bucket: str, key: str, version_id: str) -> str:
    """What whoever has an SSE-C file's key can run instead of tw-s3 get (the AWS CLI reads the key from their file)."""
    version = f" {shell_word('--version-id=' + version_id)}" if version_id else ""
    return (f"Ask whoever uploaded it for the file, or, with the key in a file of your own, run: aws s3api get-object "
            f"--bucket {shell_word(bucket)} {shell_word('--key=' + key)}{version} --sse-customer-algorithm AES256 "
            f"--sse-customer-key {KEY_FILE} {shell_word(key.rpartition('/')[2] or 'file')}")


def _raise_get_error(e: Exception, client: Any, bucket: str, owner: str, key: str, version_id: str,
                     nothing: str = "Nothing was downloaded.") -> NoReturn:
    code = error_code(e)
    if needs_customer_key(e):
        refuse_customer_key(key, version_id, nothing, _get_with_key(bucket, key, version_id), e)
    if version_id and code in NO_VERSION:
        _refuse_marker_id(client, bucket, owner, key, version_id, e, nothing)
        raise FilesRefused(f"{key} has no version {version_id} with content (a delete marker has none): pick a "
                           f"version with a size from {look_command(bucket, key)}. {nothing}") from e
    if code in ("NoSuchKey", "404"):
        refuse_deleted(client, bucket, owner, key, nothing, e, by_version=True)
        raise FilesRefused(f"There is no file {key} in {bucket} (or it was deleted; tw-s3 files --versions "
                           "shows older versions).") from e
    if code == "InvalidObjectState":
        said = getattr(e, "response", None) or {}
        try:    # only HeadObject tells whether a restore is under way
            head = client.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner,
                                      **({"VersionId": version_id} if version_id else {}))
        except Exception:
            # Then what S3 said with the refusal is used: only whether a restore is under way goes unsaid.
            head = {"StorageClass": said.get("StorageClass") or "GLACIER", "ArchiveStatus": said.get("AccessTier")}
        _refuse_archived(bucket, key, version_id, head, nothing)
    raise


def _verdict(client: Any, meta: dict[str, Any], path: Path, length: int, want: SUMS.Kept | None, got: str,
             asked: dict[str, Any]) -> str:
    """How the downloaded file was checked: sha256, checksum (another one of the whole file), parts or length. Refuses one
    S3 knows is different. got: its SHA-256; any other checksum is worked out from the file."""
    if want is None:
        return "length"
    if want.algorithm == "SHA256" and got == want.value:
        return "sha256"
    if not SUMS.works_out(want.algorithm, length):
        return "length"
    same: bool | None = False
    if not want.parts and want.algorithm != "SHA256":
        with open(path, "rb") as f:
            if SUMS.text(SUMS.read(want.algorithm, f, length)) == want.value:
                return "checksum"
    if want.parts:
        # The very file that came: its version, and its ETag where a version without an ID can be written over.
        this = {k: v for k, v in asked.items() if k not in ("ChecksumMode", "Range", "IfMatch")}
        this.update({"VersionId": meta["VersionId"]} if has_id(meta.get("VersionId")) else {})
        this.update({"IfMatch": meta["ETag"]} if meta.get("ETag") else {})
        same = _parts_match(client, this, path, length, want)
    if same is False:
        _refuse_bytes()
    return "parts" if same else "length"


def _place_new(part: Path, path: Path) -> None:
    """Put the checked bytes at a name that is still free, all at once, and never over a file that appeared meanwhile. Where
    the file system has no hard links (many USB sticks and shared folders), the name is taken first and then filled."""
    taken = f"{path} is there already; add --overwrite to replace it, or give another name."
    try:
        os.link(part, path)
        return
    except FileExistsError as e:
        raise FilesRefused(taken) from e
    except OSError:
        # No hard links here: the way below, which says itself what is wrong when the folder cannot be written at all.
        pass
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError as e:
        raise FilesRefused(taken) from e
    try:
        os.replace(part, path)
    except BaseException:
        path.unlink(missing_ok=True)        # the empty file made just above
        raise


def _publish(data: Path, meta: Path, path: Path, overwrite: bool) -> None:
    """Put the checked bytes at the destination only if allowed, then remove the partial download."""
    if overwrite:
        os.replace(data, path)
    else:
        _place_new(data, path)
        data.unlink(missing_ok=True)
    try:
        meta.unlink(missing_ok=True)
    except OSError:
        # The download is whole and in its place: a leftover note is dropped by the next run.
        pass
    try:
        data.parent.rmdir()
    except OSError:
        # Other partial downloads are in it: it stays.
        pass


def _range_request(client: Any, bucket: str, owner: str, key: str, version_id: str, first: int, last: int,
                   etag: str) -> dict[str, Any]:
    params: dict[str, Any] = {"Bucket": bucket, "Key": key, "ExpectedBucketOwner": owner,
                              "Range": f"bytes={first}-{last}"}
    if version_id:      # only a version the person named stays pinned; the newest one must be the same by IfMatch
        params["VersionId"] = version_id
    if etag:
        params["IfMatch"] = etag
    return client.get_object(**params)


def _check_range(answer: dict[str, Any], first: int, last: int, size: int, etag: str, seen_version: str,
                 count: int) -> None:
    """The answer is for the bytes asked for, of the very file that began to download: else changed or refused."""
    if etag and answer.get("ETag") and answer["ETag"] != etag:
        raise _DownloadChanged(count)
    if seen_version and answer.get("VersionId") and answer["VersionId"] != seen_version:
        raise _DownloadChanged(count)
    content_range = answer.get("ContentRange")
    if content_range:
        m = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", str(content_range).strip())
        if m:
            a, b, total = int(m.group(1)), int(m.group(2)), m.group(3)
            if total != "*" and int(total) != size:
                raise _DownloadChanged(count)
            if (a, b) != (first, last):
                raise FilesRefused(f"S3 sent bytes {a} to {b} instead of bytes {first} to {last}; nothing was kept. "
                                   "Try again.")
        else:
            raise FilesRefused("S3 sent a byte-range answer that could not be read; nothing was kept. Try again.")
    elif ((answer.get("ResponseMetadata") or {}).get("HTTPStatusCode") == 200) and first > 0:
        raise FilesRefused("S3 sent the whole file instead of the bytes asked for; nothing was kept. Try again.")


def _fetch_ranges(client: Any, bucket: str, owner: str, key: str, version_id: str, f: BinaryIO,
                  sha: "hashlib._Hash", count: int, size: int, etag: str, seen_version: str) -> int:
    """Read count..size of the file in byte ranges, continuing a cut range from the next byte (up to GET_RETRIES
    times with no new bytes). Returns the bytes now written."""
    problems = 0
    while count < size:
        first = count
        last = min(count + GET_PART_SIZE, size) - 1
        try:
            try:
                answer = _range_request(client, bucket, owner, key, version_id, first, last, etag)
            except Exception as e:
                if error_code(e) in CHANGED:
                    raise _DownloadChanged(count) from e
                if isinstance(getattr(e, "response", None), dict):
                    _raise_get_error(e, client, bucket, owner, key, version_id)
                raise
            _check_range(answer, first, last, size, etag, seen_version, count)
            body = answer.get("Body")
            if body is None:
                raise _StreamCut()
            try:
                while count <= last:
                    try:
                        chunk = body.read(min(CHUNK, last + 1 - count))
                    except KeyboardInterrupt:
                        raise
                    except Exception as e:
                        raise _StreamCut(e) from e
                    if not chunk:
                        break
                    chunk = chunk[:last + 1 - count]
                    try:
                        f.write(chunk)
                    except BaseException as e:
                        raise _WriteFailed(e) from e
                    sha.update(chunk)
                    count += len(chunk)
            finally:
                try:
                    body.close()
                except Exception:
                    # Closing a stream that already failed or ended: the data read is checked by its checksum.
                    pass
            if count <= last:
                raise _StreamCut()
            problems = 0
        except KeyboardInterrupt:
            raise _DownloadCut(count, True) from None
        except _DownloadChanged:
            raise
        except _WriteFailed as e:
            raise e.__cause__ if e.__cause__ is not None else e from None
        except _StreamCut as e:
            if count > first:
                problems = 0
            else:
                problems += 1
            if problems >= GET_RETRIES:
                raise _DownloadCut(count, False, e.__cause__) from e
        except Exception as e:
            if error_code(e) in CHANGED:
                raise _DownloadChanged(count) from e
            if isinstance(getattr(e, "response", None), dict):
                if count and _cut(e):       # the sign-in ran out, or AWS was busy: what came is good, and is kept
                    raise _DownloadCut(count, False, e) from e
                _raise_get_error(e, client, bucket, owner, key, version_id)
            if isinstance(e, KeyboardInterrupt):
                raise _DownloadCut(count, True) from None
            if _cut(e):
                if count > first:
                    problems = 0
                else:
                    problems += 1
                if problems >= GET_RETRIES:
                    raise _DownloadCut(count, False, e) from e
            else:
                raise
    return count


def _finish_ranges(client: Any, bucket: str, owner: str, key: str, version_id: str, path: Path, overwrite: bool,
                   data: Path, meta: Path, info: dict[str, Any], sha: "hashlib._Hash", count: int, size: int,
                   want: SUMS.Kept | None, notes: list[str], resumed_from: int | None, asked: dict[str, Any],
                   again: str = "") -> dict[str, Any] | None:
    """Fetch the rest in byte ranges, check and publish it. None when a partial from before was stale (the file had
    changed) and was dropped; the caller then starts the download again from the beginning. again: the command that
    carries on after a cut."""
    etag, seen_version = info.get("etag") or "", info.get("version_id") or ""
    try:
        how = os.O_APPEND if resumed_from is not None else os.O_CREAT | os.O_TRUNC
        with os.fdopen(SAFE.open_plain(data, os.O_WRONLY | how), "ab" if resumed_from is not None else "wb", buffering=0) as f:
            count = _fetch_ranges(client, bucket, owner, key, version_id, f, sha, count, size, etag, seen_version)
        got = b64_sha256(sha.digest())
        checked = _verdict(client, {"ETag": etag or None, "VersionId": seen_version or None}, data, count, want, got, asked)
        _publish(data, meta, path, overwrite)
    except _DownloadChanged as e:
        _drop_partial(data, meta)
        if resumed_from is not None and e.count == resumed_from:
            notes.append(f"The file {_visible(key)} in {bucket} changed since an earlier download stopped part-way "
                         f"({size_words(e.count)} of {size_words(size)} had come), so those bytes were not used; the "
                         "download started again from the beginning.")
            return None
        raise FilesRefused(f"The file {_visible(key)} in {bucket} changed while it was being downloaded, so the parts "
                           "already received do not belong to the same file and nothing was kept. Run the same command "
                           "again to download the file as it is now.") from None
    except _DownloadCut as e:
        if e.count <= 0:
            _drop_partial(data, meta)
            kind = FilesInterrupted if e.stopped else FilesRefused
            raise kind(f"The download of {_visible(key)} {'was stopped' if e.stopped else 'stopped early'} before any bytes "
                       "came; nothing was kept. Run the same command again.") from e.cause
        why = "" if e.stopped or e.cause is None else TR.own_why(e.cause).rstrip(".")
        state = "was stopped" if e.stopped else "stopped early"
        raise (FilesInterrupted if e.stopped else FilesRefused)(_visible(
            f"The download of {key} {state}, after {e.count} of {size} bytes{': ' + why if why else ''}. "
            f"The {size_words(e.count)} received so far {'was' if e.count == 1 else 'were'} kept; run the same command "
            f"again to carry on from there{': ' + again if again else '.'}")) from e.cause
    except BaseException:
        _drop_partial(data, meta)
        raise
    if resumed_from is not None:
        notes.append(f"Carried on from {size_words(resumed_from)} downloaded earlier.")
    doc = {"bucket": bucket, "key": key, "version_id": info.get("version_id") or version_id or None,
           "file": str(path), "bytes": count, "sha256": got, "checked": checked, "s3_checksum": SUMS.as_doc(want)}
    if notes:
        doc["notes"] = list(notes)
    return doc


def _try_resumed(client: Any, bucket: str, owner: str, key: str, version_id: str, path: Path, overwrite: bool,
                 partial: _Partial, notes: list[str], asked: dict[str, Any], again: str = "") -> dict[str, Any] | None:
    info, data, meta, offset = partial.info, partial.data, partial.meta, partial.offset
    size = int(info["size"])
    # A record of an earlier version names no algorithm: it knew SHA-256 only.
    want = SUMS.kept({SUMS.field(info.get("checksum_algorithm") or "SHA256"): info.get("checksum") or "",
                      "ChecksumType": info.get("checksum_type") or None, "ETag": info.get("etag") or None})
    sha = hashlib.sha256()
    try:
        with os.fdopen(SAFE.open_plain(data, os.O_RDONLY), "rb") as f:
            while chunk := f.read(CHUNK):
                sha.update(chunk)
    except OSError:
        # The partial file cannot be read again: dropped, and the download starts over.
        _drop_partial(data, meta)
        return None
    return _finish_ranges(client, bucket, owner, key, version_id, path, overwrite, data, meta, info, sha, offset,
                          size, want, notes, offset, asked, again)


def get_file(client: Any, bucket: str, owner: str, key: str, dest: str | None = None, *, version_id: str = "",
             overwrite: bool = False, again: str = "") -> dict[str, Any]:
    """Download one file (or one version of it) to dest, checked. Never leaves a half or unmatched file. A big file
    comes in byte ranges; one that stopped part-way goes on from where it stopped, and the file changing between
    parts is said plainly (nothing mixed is kept). again: the command that carries on after a cut."""
    check_key(key)
    path = _target(key, dest)
    notes: list[str] = SAFE.check_target(path, key, dest, overwrite)    # nothing is written outside the folder asked for
    if not overwrite and os.path.lexists(path):
        raise FilesRefused(f"{path} is there already; add --overwrite to replace it, or give another name.")
    params: dict[str, Any] = {"Bucket": bucket, "Key": key, "ExpectedBucketOwner": owner, "ChecksumMode": "ENABLED"}
    if version_id:
        params["VersionId"] = version_id
    partial = _resume_candidate(path, bucket, key, version_id)
    if partial is not None:
        done = _try_resumed(client, bucket, owner, key, version_id, path, overwrite, partial, notes, params, again)
        if done is not None:
            return done
    try:
        answer = client.get_object(**params)
    except Exception as e:
        _raise_get_error(e, client, bucket, owner, key, version_id)
    want = SUMS.kept(answer)
    length = answer.get("ContentLength")
    if is_marker(key, length):
        answer["Body"].close()
        raise FilesRefused(f"{key} is a folder, not a file: the file of that name is empty and only makes the folder show. Nothing "
                           "was downloaded. Give the full name of a file in it.")
    if length is not None and int(length) > GET_PART_SIZE:
        size = int(length)
        answer["Body"].close()
        info = {"bucket": bucket, "key": key, "asked_version": version_id,
                "version_id": answer.get("VersionId") or "", "etag": answer.get("ETag") or "", "size": size,
                "checksum": want.value if want else "", "checksum_algorithm": want.algorithm if want else "",
                "checksum_type": answer.get("ChecksumType") or "",
                "dest": os.path.abspath(str(path))}
        data, meta = _start_partial(path, info)
        done = _finish_ranges(client, bucket, owner, key, version_id, path, overwrite, data, meta, info,
                              hashlib.sha256(), 0, size, want, notes, None, params, again)
        assert done is not None
        return done
    part = None
    sha, count = hashlib.sha256(), 0
    try:
        with closing(answer["Body"]) as body, _own_check():
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                part = Path(f.name)
                while True:
                    chunk = body.read(CHUNK)
                    if not chunk:
                        break
                    sha.update(chunk)
                    count += len(chunk)
                    f.write(chunk)
        if length is not None and count != int(length):
            raise FilesRefused(f"The download stopped early ({count} of {length} bytes); nothing was kept. Try again.")
        got = b64_sha256(sha.digest())
        checked = _verdict(client, answer, part, count, want, got, params)
        if overwrite:
            os.replace(part, path)
            part = None
        else:
            # Publish the checked bytes atomically only if the name is still free.
            _place_new(part, path)
    finally:
        if part is not None:
            part.unlink(missing_ok=True)
    doc = {"bucket": bucket, "key": key, "version_id": answer.get("VersionId") or version_id or None,
           "file": str(path), "bytes": count, "sha256": got, "checked": checked, "s3_checksum": SUMS.as_doc(want)}
    if notes:
        doc["notes"] = list(notes)
    return doc


def get_text(doc: dict[str, Any]) -> str:
    """What tw-s3 get prints: where the file is, how it was checked, and who paid when that was agreed."""
    kept = doc.get("s3_checksum")
    name = SUMS.NAMES.get(kept["algorithm"], kept["algorithm"]) if kept else "checksum"
    how = {"sha256": "SHA-256 matches the one S3 keeps",
           "checksum": f"{name} matches the one S3 keeps",
           "parts": f"the {name} S3 keeps for its parts matches",
           "length": f"length matches; {SUMS.not_compared(kept)}"}[doc["checked"]]
    paid = "" if not doc.get("agreed_to_pay") else (
        " S3 charged your account for the request and the download, as you agreed." if doc.get("requester_pays") else
        " S3 did not say that it charged your account, so the bucket's owner pays.")
    lines = [f"Downloaded s3://{doc['bucket']}/{_visible(doc['key'])} to {_visible(doc['file'])} ({size_words(doc['bytes'])}; {how}).{paid}"]
    return "\n".join(lines + list(doc.get("notes") or []))


# ----------------------------------------------------------------------------------------------- upload

def _parts(size: int) -> int:
    return max(PART_SIZE, -(-size // MAX_PARTS))


def _part_size(name: str, size: int, asked: int | None) -> int:
    """How large the parts of this file are. asked: --part-size in MB. Refused, before anything is sent, when S3 could
    not take the file that way."""
    largest = MAX_PARTS * PART_MAX
    if size > largest:
        extra = f"{size - largest:,} byte" + ("" if size - largest == 1 else "s")
        raise FilesRefused(f"S3 takes files up to {largest / 1024 ** 4:.1f} TB ({MAX_PARTS:,} parts of 5 GB), "
                           f"{largest:,} bytes, and {name} is {size_words(size)} ({extra} too many). Nothing was sent.")
    if asked is None:
        return _parts(size)
    if not PART_MIN <= asked * MB <= PART_MAX:
        raise FilesRefused("S3 takes parts of 5 MB to 5 GB, and only the last may be smaller: give --part-size from "
                           f"{PART_MIN // MB} to {PART_MAX // MB}. Nothing was sent.")
    count = -(-size // (asked * MB))
    if count > MAX_PARTS:
        raise FilesRefused(f"{name} is {size_words(size)}: in parts of {asked} MB that is {count:,} parts, and S3 takes at most "
                           f"{MAX_PARTS:,}. Give --part-size {-(-size // (MAX_PARTS * MB))} or more, or leave it out. "
                           "Nothing was sent.")
    return asked * MB


def _read_parts(f: BinaryIO, part_size: int, size: int) -> Iterator[bytes]:
    """The file in parts, only as far as its size when the upload began: its parts were counted for that size, and a file
    still being written to could otherwise pass S3's largest number of parts half-way."""
    while size > 0 and (chunk := f.read(min(part_size, size))):
        size -= len(chunk)
        yield chunk


def _file_mark(f: BinaryIO) -> tuple[int, int, int]:
    """What changes when a file is written to: its size and its two times. Cheap to ask, so asked before reading it again."""
    now = os.fstat(f.fileno())
    return now.st_size, now.st_mtime_ns, now.st_ctime_ns


def _still_as_sent(f: BinaryIO, size: int, sent: Any, before: tuple[int, int, int]) -> bool:
    """Whether the file's first size bytes are still the ones that were sent (sent: their SHA-256 as it was read part by
    part). The file is read a second time only when its size or times moved: a file only added to at its end, or only
    touched, is still what was sent; one written to in between is not, as the parts can be a mix of old and new."""
    mark = _file_mark(f)
    if mark == before:
        return True
    if mark[0] < size:
        return False
    f.seek(0)
    again, left = hashlib.sha256(), size
    while left > 0 and (chunk := f.read(min(REREAD_BYTES, left))):
        again.update(chunk)
        left -= len(chunk)
    return left == 0 and again.digest() == sent.digest() and _file_mark(f) == mark


REREAD_BYTES = 1024 * 1024

# S3's answers when the bytes that arrived do not fit the SHA-256 (or signature) sent with them: it keeps nothing of them.
DAMAGED = frozenset({"BadDigest", "XAmzContentChecksumMismatch", "XAmzContentSHA256Mismatch"})


def _refuse_wrong_file(bucket: str, key: str, version_id: str | None) -> NoReturn:
    """S3 took the upload, and the SHA-256 it keeps is not the file's. Nothing is deleted: that is the person's to decide."""
    before = (f"It is version {version_id}; a file there before is kept as an older version." if has_id(version_id) else
              "Versioning is not on for this bucket: a file there before may have been replaced for good.")
    raise FilesMismatch(_visible(
        f"The upload of {key} does not count as sent: S3 made a file there, but the SHA-256 it keeps is not your file's, so "
        f"do not use that file. {before} Run the same command again to put your file on top, then look with "
        f"{look_command(bucket, key)}."))


def put_file(client: Any, bucket: str, owner: str, source: str, key: str = "", *, threshold: int = PART_THRESHOLD,
             part_mb: int | None = None, resume: bool = False, again: str = "", start: str = "",
             say: Callable[[str], Any] = lambda line: None) -> dict[str, Any]:
    """Upload one file: a SHA-256 that S3 checks on arrival, and the one it keeps compared with the file's (checked in the
    answer: sha256, parts, or arrival when S3 did not say which it keeps); in parts above threshold. An upload S3
    refuses part-way is stopped (no parts left to pay for); one that is cut keeps its parts for resume. Encryption is
    the bucket's own default. part_mb: the size of the parts (--part-size). again: the command that carries on after a
    cut; start: the one that sends the file from the beginning. say: told one line when something is worth knowing before the end."""
    path = Path(source).expanduser()
    if not path.is_file():
        raise FilesRefused(f"{source} is not a file.")
    if not key:
        key = path.name
    elif key.endswith("/"):
        key = key + path.name
    key = check_key(key.lstrip("/"))
    if resume and part_mb is not None:
        raise FilesRefused("An upload that is carried on keeps the size of its parts: leave out --part-size, or leave out "
                           "--resume to start from the beginning. Nothing was sent.")
    size = path.stat().st_size
    step = _part_size(path.name, size, part_mb)
    with open(path, "rb") as f:
        before = _file_mark(f)
        if before[0] != size:       # cut shorter (or added to) since its size was asked: it is sent, and said, as it is opened
            size = before[0]
            step = _part_size(path.name, size, part_mb)
        if part_mb is not None:
            threshold = min(threshold, step)
        earlier = _earlier(client, bucket, owner, key, f, size) if resume else None
        if resume and earlier is None:
            say(f"S3 has no unfinished upload of this file to carry on at {key}, so it is sent from the beginning. "
                "(One counts as this file's only when S3 keeps the SHA-256 of its first part and that is the file's.)")
        if earlier is None and size <= threshold:
            data = f.read()
            digest = b64_sha256(hashlib.sha256(data).digest())
            try:
                answer = _once(client.put_object, f"The upload of {key}", look_command(bucket, key),
                               Bucket=bucket, Key=key, Body=data, ExpectedBucketOwner=owner,
                               ChecksumAlgorithm="SHA256", ChecksumSHA256=digest)
            except Exception as e:
                if error_code(e) not in DAMAGED:
                    raise
                raise FilesMismatch(_visible(
                    f"The upload of {key} does not count as sent: what arrived at S3 was not what was sent, so S3 did "
                    "not take it. The file in the bucket is as it was. Run the same command again.")) from e
            kept = answer.get("ChecksumSHA256") or ""
            if kept and kept != digest:
                _refuse_wrong_file(bucket, key, answer.get("VersionId"))
            return {"bucket": bucket, "key": key, "bytes": len(data), "parts": 1, "resumed_parts": 0, "sha256": digest,
                    "checked": "sha256" if kept else "arrival", "version_id": answer.get("VersionId")}
        return _put_parts(client, bucket, owner, key, f, size, step, earlier, again, say, start, before)


@dataclass
class _Earlier:
    """An unfinished upload of the same file: its parts' size, and the parts S3 has by number."""
    upload_id: str
    step: int
    parts: dict[int, dict[str, Any]]


def unfinished_uploads(client: Any, bucket: str, owner: str, prefix: str = "") -> Iterator[dict[str, Any]]:
    """The uploads in parts that were started and never finished, as S3 lists them."""
    marks: dict[str, str] = {}
    while True:
        page = client.list_multipart_uploads(Bucket=bucket, ExpectedBucketOwner=owner, MaxUploads=PAGE_MAX,
                                             **({"Prefix": prefix} if prefix else {}), **marks)
        yield from page.get("Uploads") or []
        if not page.get("IsTruncated"):
            return
        # A directory bucket goes on by the key marker alone: it gives no marker for the upload.
        marks = {"KeyMarker": page["NextKeyMarker"],
                 **({"UploadIdMarker": page["NextUploadIdMarker"]} if page.get("NextUploadIdMarker") else {})}


def sent_parts(client: Any, bucket: str, owner: str, key: str, upload: str) -> list[dict[str, Any]]:
    """The parts S3 has of one unfinished upload."""
    parts: list[dict[str, Any]] = []
    mark: dict[str, int] = {}
    while True:
        page = client.list_parts(Bucket=bucket, Key=key, UploadId=upload, ExpectedBucketOwner=owner, MaxParts=PAGE_MAX, **mark)
        parts += page.get("Parts") or []
        if not page.get("IsTruncated"):
            return parts
        mark = {"PartNumberMarker": page["NextPartNumberMarker"]}


def _earlier(client: Any, bucket: str, owner: str, key: str, f: BinaryIO, size: int) -> _Earlier | None:
    """The newest unfinished upload of this very file, or None. It is this file's when its first part is the file's
    beginning, byte for byte (S3 keeps each part's SHA-256); one this tool would not have started is left alone."""
    # A directory bucket takes only a folder as the start of a name.
    prefix = key.rpartition("/")[0] + "/" if "/" in key else ""
    try:
        found = [u for u in unfinished_uploads(client, bucket, owner, prefix if is_express(bucket) else key)
                 if u["Key"] == key and u.get("ChecksumAlgorithm") in (None, "SHA256")
                 and (u.get("StorageClass") or "STANDARD") in ("STANDARD", "EXPRESS_ONEZONE")]
        for u in sorted(found, key=lambda u: _iso(u.get("Initiated")), reverse=True):
            parts = {p["PartNumber"]: p for p in sent_parts(client, bucket, owner, key, u["UploadId"])}
            step = parts.get(1, {}).get("Size", 0)
            if not step or step > size or -(-size // step) > MAX_PARTS or (step < PART_MIN and step != size):
                continue
            first = b64_sha256(hashlib.sha256(f.read(step)).digest())
            f.seek(0)
            if parts[1].get("ChecksumSHA256") == first:
                return _Earlier(u["UploadId"], step, parts)
    except Exception as e:
        if error_code(e) not in ("AccessDenied", "403"):
            raise
        raise FilesRefused("Your sign-in may not look for the unfinished upload, so it cannot be carried on. That needs "
                           "s3:ListBucketMultipartUploads on the bucket and s3:ListMultipartUploadParts on its files: ask the "
                           "bucket's owner, or leave out --resume to start from the beginning. Nothing was sent.") from e
    return None


# The sign-in ran out, or the computer's clock moved, part-way: the same upload can go on once that is put right.
SIGN_IN_ENDED = frozenset({"ExpiredToken", "ExpiredTokenException", "TokenRefreshRequired", "RequestExpired",
                           "RequestTimeTooSkewed"})


def _cut(error: BaseException) -> bool:
    """Whether an upload was cut (it can go on later) and not turned down by S3 (it would be again)."""
    code = error_code(error)
    from botocore.exceptions import BotoCoreError      # no answer from S3 at all, or a sign-in that could not be renewed
    return (isinstance(error, (KeyboardInterrupt, OSError, BotoCoreError))
            or code in UNCLEAR | THROTTLED | NOT_SENT | SIGN_IN_ENDED or sign_in_ended(error))


def sign_in_ended(error: BaseException) -> bool:
    """Whether the person's sign-in ran out: AWS did not take the call, and takes it once they have signed in again."""
    return bool(TR.SIGN_IN_RAN_OUT.match(TR.words(error) or ""))


def _put_parts(client: Any, bucket: str, owner: str, key: str, f: BinaryIO, size: int, step: int,
               earlier: _Earlier | None, again: str, say: Callable[[str], Any], start: str = "",
               before: tuple[int, int, int] | None = None) -> dict[str, Any]:
    """before: the file's size and times when it was opened (_file_mark); None: it is not looked at for changes."""
    if earlier:
        upload, step, there = earlier.upload_id, earlier.step, earlier.parts
    else:
        upload, there = client.create_multipart_upload(Bucket=bucket, Key=key, ExpectedBucketOwner=owner,
                                                       ChecksumAlgorithm="SHA256")["UploadId"], {}
    count = -(-size // step)
    done, digests, whole, resumed = [], [], hashlib.sha256(), 0
    held = {n: p.get("Size", 0) for n, p in there.items()}      # the parts S3 has, and their sizes
    if earlier:
        say(f"Carrying on an upload S3 has {len(there)} of {count} parts of; each is compared with the file first.")
    try:
        for number, chunk in enumerate(_read_parts(f, step, size), 1):
            digest = hashlib.sha256(chunk).digest()
            whole.update(chunk)
            digests.append(digest)
            have = there.get(number, {})
            if have.get("ChecksumSHA256") == b64_sha256(digest) and have.get("Size") == len(chunk):
                answer = have
                resumed += 1
            else:
                answer = client.upload_part(Bucket=bucket, Key=key, UploadId=upload, PartNumber=number, Body=chunk,
                                            ExpectedBucketOwner=owner, ChecksumAlgorithm="SHA256",
                                            ChecksumSHA256=b64_sha256(digest))
                if answer.get("ChecksumSHA256") not in (None, "", b64_sha256(digest)):
                    raise FilesMismatch("S3 keeps another SHA-256 for it than your file has")
            done.append({"PartNumber": number, "ETag": answer["ETag"], "ChecksumSHA256": b64_sha256(digest)})
            held[number] = len(chunk)
        # Before S3 puts the parts together: each part is what was read, but the whole may be no file that ever was.
        if before is not None and not _still_as_sent(f, size, whole, before):
            raise _FileChanged()
        finished = _once(client.complete_multipart_upload, f"The upload of {key}",
                         look_command(bucket, key), Bucket=bucket, Key=key, UploadId=upload,
                         ExpectedBucketOwner=owner, MultipartUpload={"Parts": done})
    except (Exception, KeyboardInterrupt) as e:
        carry_on = again or "run the same command with --resume"
        if isinstance(e, FilesUnclear):     # the parts are cleared only once it is known that the file was made
            raise FilesUnclear(f"{e} If the file is not there, its parts are kept; carry on with: {_visible(carry_on)}") from e
        if error_code(e) == "NoSuchUpload":
            raise FilesStopped(_visible(f"The upload of {key} stopped: S3 no longer has its parts (the bucket's rule for "
                                        "unfinished uploads cleared them, or someone did). The file in the bucket is as it was. "
                                        "Start from the beginning: leave out --resume.")) from e
        damaged = isinstance(e, FilesMismatch) or error_code(e) in DAMAGED
        stopped = isinstance(e, KeyboardInterrupt)
        where = f"part {len(done) + 1} of {count}" if len(done) < count else "putting the parts together"
        key_reason = None if damaged or stopped else key_words(e, client, bucket, owner)
        if key_reason:
            if held and earlier:    # parts from before are kept to carry on once the key works
                raise FilesStopped(_visible(
                    f"The upload of {key} was refused at {where}. {key_reason} The file in the bucket is as it was. "
                    f"S3 keeps the {len(held)} part{'' if len(held) == 1 else 's'} it has ({size_words(sum(held.values()))}), "
                    f"which cost storage until the upload is finished or cleared (tw-s3 uploads {_names(bucket)} shows what, "
                    f"and when a rule clears them). Carry on with: {carry_on}")) from e
            if left := _clear_parts(client, bucket, owner, key, upload):
                say(f"The parts already sent could not be cleared. {left} {_left_cost(bucket)}")
            raise FilesRefused(_visible(f"The upload of {key} was refused: {key_reason} Nothing was uploaded.")) from e
        if not held and not damaged and not stopped and sign_in_ended(e):
            _clear_parts(client, bucket, owner, key, upload)    # when this fails too, an upload with no parts costs nothing
            raise FilesStopped(_visible(
                f"The upload of {key} was cut at {where}, before S3 had any of it. {TR.own_why(e)} The file in the bucket is as "
                f"it was, and no parts are left to pay for. Carry on with: {start or 'the same command'}")) from e
        if not held or not (earlier or _cut(e)):     # parts from before are never thrown away for a refusal now
            if left := _clear_parts(client, bucket, owner, key, upload):
                say(f"The parts already sent could not be cleared. {left} {_left_cost(bucket)}")
            if not damaged:
                raise
        if isinstance(e, _FileChanged):
            then = (f"S3 keeps the parts it has, which cost storage until the upload is finished or cleared. Once nothing "
                    f"writes to the file, carry on with: {carry_on}" if earlier else
                    "Run the same command again, once nothing writes to the file.")
            raise FilesMismatch(_visible(
                f"The upload of {key} does not count as sent: the file on this computer changed while it was being sent, so "
                f"the parts S3 got are a mix of the file before and after and were not put together. The file in the bucket "
                f"is as it was. {then}")) from e
        if damaged:
            at = f"part {len(done) + 1} of {count}" if len(done) < count else "the whole file put together"
            why = str(e) if isinstance(e, FilesMismatch) else "S3 found it damaged"
            then = (f"S3 keeps the parts it has, which cost storage until the upload is finished or cleared. Carry on with: {carry_on}"
                    if earlier else "Run the same command again.")
            raise FilesMismatch(_visible(
                f"The upload of {key} does not count as sent: {at} did not arrive as it was sent ({why}). The file in the "
                f"bucket is as it was. {then}")) from e
        why = "" if stopped else TR.own_why(e)
        raise FilesStopped(_visible(
            f"The upload of {key} was {'stopped' if stopped else 'cut'} at {where}. "
            f"{why + ' ' if why else ''}The file in the bucket is as it was. S3 keeps the {len(held)} "
            f"part{'' if len(held) == 1 else 's'} it has ({size_words(sum(held.values()))}), which cost storage until the "
            f"upload is finished or cleared (tw-s3 uploads {_names(bucket)} shows what, and when a rule clears them). Carry on with: {carry_on}")) from e
    except BaseException:
        _clear_parts(client, bucket, owner, key, upload)
        raise
    composite, whole_sum = sum_of_parts(digests), b64_sha256(whole.digest())
    kept_sum = finished.get("ChecksumSHA256") or ""
    # Without "-5" at its end too, as S3 leaves the number of parts out in some answers.
    if kept_sum and kept_sum not in (composite, composite.partition("-")[0], whole_sum):
        _refuse_wrong_file(bucket, key, finished.get("VersionId"))
    if os.fstat(f.fileno()).st_size > size:
        say(f"The file on this computer grew while it was sent. S3 has its first {size:,} bytes, all there was when the upload "
            "began. Run the same command again to send it whole, once nothing writes to it.")
    return {"bucket": bucket, "key": key, "bytes": size, "parts": len(digests), "resumed_parts": resumed,
            "sha256": whole_sum, "checked": "sha256" if kept_sum == whole_sum else "parts" if kept_sum else "arrival",
            "version_id": finished.get("VersionId")}


def _clear_parts(client: Any, bucket: str, owner: str, key: str, upload: str) -> str:
    """Stop an upload in parts, so none are left to pay for. Returns "" or why not, in plain words: then the
    lifecycle's unfinished-upload rule removes them in a few days."""
    try:
        client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload, ExpectedBucketOwner=owner)
    except Exception as e:
        return "" if error_code(e) == "NoSuchUpload" else TR.own_why(e)
    return ""


def _left_cost(bucket: str) -> str:
    return (f"They cost storage until they are: tw-s3 uploads {_names(bucket)} lists them, and says whether a rule on the "
            "bucket clears them.")


def put_text(doc: dict[str, Any]) -> str:
    """What tw-s3 put prints: how the file was sent and checked, and what became of a file of that name."""
    parts = f" in {doc['parts']} parts" if doc["parts"] > 1 else ""
    if doc.get("resumed_parts"):
        parts += f" ({doc['resumed_parts']} of them were there from the upload that was cut)"
    before = ("A file there before is kept as an older version." if has_id(doc.get("version_id")) else
              "Versioning is not on for this bucket: a file there before may have been replaced for good.")
    how = {"sha256": "the SHA-256 S3 keeps is your file's",
           "parts": "the SHA-256 S3 keeps for its parts is your file's",
           "arrival": "S3 checked its SHA-256 on arrival, but did not say which one it keeps"}[doc["checked"]]
    return f"Uploaded {size_words(doc['bytes'])}{parts} to s3://{doc['bucket']}/{_visible(doc['key'])}; {how}. {before}"


# ------------------------------------------------------------------------------------------- share links

def max_link_hours(settings: Any) -> int:
    """The most hours a share link may last: the setting's, and never over S3's own 7 days."""
    return min(int(getattr(settings, "share_link_max_hours", S3_LINK_MAX_HOURS)), S3_LINK_MAX_HOURS)


def _link_key(client: Any, bucket: str, owner: str, key: str, head: dict[str, Any]) -> str:
    """HeadObject answers without the file's KMS key, so a link could be made that never opens: refused when the key does
    not work; a note when it is another account's and cannot be looked at. "" when it works or cannot be told."""
    ctx, kms_key = getattr(client, "_tw_key_context", None), head.get("SSEKMSKeyId")
    if not kms_key or not isinstance(ctx, dict) or ctx.get("bucket") != bucket:
        return ""
    try:
        found = KEYS.look(ctx["kms_for"], {"algorithm": head.get("ServerSideEncryption"), "kms_key": kms_key},
                          ctx["region"], owner)
    except Exception:
        # Words added to a link refusal only: left out when the key cannot be looked at.
        return ""
    if found is None or found.short is None:
        return ""
    if found.fix:
        raise FilesRefused(_visible(f"No link was made for {key} in {bucket}, as it would not open: {found.words()}"))
    return ("The file is encrypted with another AWS account's KMS key: the link opens only while that account lets you use "
            "the key.") if found.unread else ""


def link_hours(hours: int | None, settings: Any) -> int:
    """The hours a share link is signed for, refused plainly before any AWS call when out of range."""
    most = max_link_hours(settings)
    chosen = min(DEFAULT_LINK_HOURS, most) if hours is None else hours
    if isinstance(chosen, bool) or not isinstance(chosen, int) or not 1 <= chosen <= most:
        whole = isinstance(chosen, int) and not isinstance(chosen, bool)
        if whole and chosen > S3_LINK_MAX_HOURS:
            detail = "S3 allows no link over 7 days (168 hours), whatever the sign-in. "
        elif whole and chosen < 1:
            detail = "Give --hours at least 1 (S3 allows no link over 7 days, 168 hours). "
        elif most < S3_LINK_MAX_HOURS:
            detail = (f"The share_link_max_hours setting is {most} hours, which lowers S3's limit of 7 days "
                      "(168 hours). ")
        else:
            detail = "S3 allows no link over 7 days (168 hours), whatever the sign-in. "
        raise FilesRefused(f"A share link lasts 1 to {most} hours. {detail}No link was made.")
    return chosen


def link_trouble(e: BaseException) -> str:
    """Plain words, with what was not done, when a share link fails on its signer's key or a wrong clock; "" for
    other trouble (a KMS key: key_health.py; the rest: trouble.py, as for any read)."""
    code = error_code(e)
    if code in TR.CLOCK_CODES or (code in TR.MAYBE_CLOCK and TR.clock_words(e)):
        return ("This computer's clock is too far ahead of or behind S3's clock. Sync the clock and make a new link. "
                "No link was made.")
    if code == "InvalidAccessKeyId":
        return ("AWS did not recognise this sign-in. Its key may have been turned off, deleted or rotated. Sign in "
                "again with the current key, then make the link again. No link was made.")
    if code in ("InvalidClientTokenId", "UnrecognizedClientException", "IncompleteSignature", "InvalidSignatureException"):
        return ("AWS does not know the sign-in's key (removed, turned off or replaced). Sign in again, then make the "
                "link again. No link was made.")
    if code == "SignatureDoesNotMatch":
        return ("AWS did not accept the sign-in's secret key. It may have been replaced or turned off, or this "
                "computer's clock is off. Sign in again with the current key, then make the link again. No link was "
                "made.")
    if code in ("ExpiredToken", "ExpiredTokenException", "TokenRefreshRequired"):
        return ("The AWS sign-in has run out. Sign in again (for an SSO profile: aws sso login --profile NAME) and try "
                "once more. No link was made.")
    return ""


KMS_LINK_NOTE = ("This file is encrypted with a KMS key. The link works only while whoever made it has kms:Decrypt on "
                 "that key and the key is turned on: S3 checks that when the link is opened. If the key is turned off, "
                 "deleted or no longer shared, the link stops working before it runs out.")


def share_link(client: Any, bucket: str, owner: str, key: str, hours: int | None, settings: Any, *,
               now: datetime, sign_in_ends: datetime | None = None, version_id: str = "",
               check: bool = True, kind: SignInKind | None = None) -> dict[str, Any]:
    """A presigned GET link for one file. It makes nothing public: anyone with the link can read that one file
    until it runs out, and only as long as the signer's own sign-in lasts and may read it."""
    hours = link_hours(hours, settings)
    if sign_in_ends is not None and sign_in_ends.tzinfo is None:
        sign_in_ends = sign_in_ends.replace(tzinfo=timezone.utc)
    if sign_in_ends is not None and sign_in_ends <= now:
        raise FilesRefused("Your sign-in has expired; sign in again before making a link. No link was made.")
    check_key(key)
    restored, head, key_note = None, None, ""
    if check:   # the file must be there (and readable by the signer) before a link is handed out
        try:
            head = client.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner,
                                      **({"VersionId": version_id} if version_id else {}))
        except Exception as e:
            if version_id and error_code(e) in NO_VERSION:
                _refuse_marker_id(client, bucket, owner, key, version_id, e, "No link was made.")
                raise FilesRefused(f"{key} has no version {version_id} with content (a delete marker has none): pick a "
                                   f"version with a size from {look_command(bucket, key)}. No link was made.") from e
            if error_code(e) in ("NoSuchKey", "404", "NotFound"):
                refuse_deleted(client, bucket, owner, key, "No link was made.", e, by_version=True)
                raise FilesRefused(f"There is no file {key} in {bucket}; no link was made.") from e
            if error_code(e) in BARE_400 and sealed(client, bucket, owner, key, version_id):
                refuse_customer_key(key, version_id, "A share link cannot carry the key, so it would not open: no link was "
                                    "made.", "Whoever has the key can send the file another way.", e)
            raise
        _refuse_archived(bucket, key, version_id, head, "No link was made.")
        restored = (ARCH.of_head(head) or {}).get("until")
        if restored and restored <= _iso(now):
            raise FilesRefused(f"{key}'s restored copy from the archive ended at {when_text(restored)}: S3 reads an "
                               "archived file again only after a new restore. Restore it for more days first. No link "
                               "was made.")
        key_note = _link_key(client, bucket, owner, key, head)
    url = client.presigned_get(bucket, key, hours * 3600, owner, version_id)
    ends = now + timedelta(hours=hours)
    notes = ["Anyone with this link can download this one file until it runs out; the bucket stays private.",
             "Treat the link like a password: it is not kept anywhere by the tool."]
    works_until = ends
    notes.append("If a new link fails or expires early, sync the clock on the computer that made it "
                 "and make a new link. S3 checks the time on the link against its own clock.")
    longest = kind.max_hours if kind else None
    limit_end = now + timedelta(hours=longest) if longest else None
    if sign_in_ends is not None and (limit_end is None or sign_in_ends <= limit_end):
        if sign_in_ends < ends:
            works_until = min(ends, sign_in_ends)
            notes.insert(0, f"Your sign-in runs out at {when_text(sign_in_ends)}. The link stops working by then. " + (
                f"{kind.words} lasts at most {longest} hours, and so does any link made with it."
                if kind and longest and hours > longest else "For more time, sign in for longer and make a new link."))
    elif sign_in_ends is not None and limit_end < ends:     # a reported end later than the kind allows
        works_until = limit_end
        notes.insert(0, f"{kind.words} lasts at most {longest} hours, so the link stops by {when_text(limit_end)}, "
                        "even if your sign-in says it lasts longer. Sign in again for a new link after that.")
    elif sign_in_ends is None and kind and longest is None:
        notes.insert(0, f"{kind.words} does not run out by itself, so the link works for its full time unless the key "
                        "is turned off or deleted, or loses its access to the file.")
    elif sign_in_ends is None and kind and longest and hours > longest:
        works_until = min(ends, limit_end)
        notes.insert(0, f"Your sign-in end time is unknown. {kind.words} lasts at most {longest} hours, so the link stops "
                        f"by {when_text(works_until)}, or sooner if your sign-in expires sooner.")
    elif sign_in_ends is None:
        notes.insert(0, "Your sign-in end time is unknown. If your sign-in expires sooner, the link stops then.")
    if head is not None and not key_note and ENC.of_file(head)["kind"] in (ENC.KMS, ENC.KMS_DUAL):
        notes.append(KMS_LINK_NOTE)
    notes.append(LINK_WARNING)
    until = _iso(works_until)
    if restored and restored < until:
        until = restored
        notes.insert(0, f"This file is archived and its restored copy is kept until {when_text(restored)}: the link stops "
                        "working then. For a longer link, restore it for more days first.")
    if key_note:
        notes.insert(0, key_note)
    return {"bucket": bucket, "key": key, "url": url, "hours": hours, "ends": _iso(ends),
            "works_until": until, "notes": notes}


def link_text(doc: dict[str, Any]) -> str:
    """What tw-s3 link prints: the link, until when it works, and the notes."""
    duration = f"{doc['hours']} hour{'' if doc['hours'] == 1 else 's'}"
    summary = (f"Requested {duration}. Ends sooner" if doc.get("ends", doc["works_until"]) != doc["works_until"]
               else f"Up to {duration}")
    return "\n".join([doc["url"], f"{summary} "
                      f"(until {when_text(doc['works_until'])})."] + doc["notes"])


# ---------------------------------------------------------------------------------- delete and restore

def _head(client: Any, bucket: str, owner: str, key: str, version_id: str = "", *, checksum: bool = False) -> dict[str, Any] | None:
    check_key(key)
    asked = {"Bucket": bucket, "Key": key, "ExpectedBucketOwner": owner, **({"VersionId": version_id} if version_id else {})}
    try:
        return head_with_sum(client, **asked) if checksum else client.head_object(**asked)
    except Exception as e:
        if error_code(e) in (NO_VERSION if version_id else ("NoSuchKey", "404", "NotFound")):
            return None
        raise


def has_id(version_id: str | None) -> bool:
    """Whether S3 gave a version an ID of its own. Without versioning there is none; while it is paused, and for
    files older than versioning, it is "null", and S3 keeps only one such version of a file."""
    return version_id not in (None, "", "null")


def versioning_info(client: Any, bucket: str, owner: str) -> tuple[str, bool]:
    """(versioning status: Enabled, Suspended or off; MFA delete on), read in one call; ("", False) when the
    sign-in may not read it (read and write access to files does not include it)."""
    try:
        answer = client.get_bucket_versioning(Bucket=bucket, ExpectedBucketOwner=owner) or {}
        return (answer.get("Status") or "off",
                str(answer.get("MFADelete") or "").lower() == "enabled")
    except Exception as e:
        if error_code(e) not in ("AccessDenied", "403", "MethodNotAllowed", "405", "NotImplemented"):
            raise
        return "", False


def versioning_status(client: Any, bucket: str, owner: str) -> str:
    """Enabled, Suspended or off; "" when the sign-in may not read it (read and write access to files does not include it)."""
    return versioning_info(client, bucket, owner)[0]


def _mfa_delete_refusal(bucket: str) -> str:
    return (f"MFA delete is on for {bucket}: deleting a version needs the root MFA step (the AWS account's root user "
            f"signs in with an MFA code, which tw-s3 cannot ask for); nothing was deleted. {MFA_HOW}. Then try again.")


def kept_without_id(client: Any, bucket: str, owner: str, key: str) -> dict[str, Any] | None:
    """The file's version "null" that holds bytes (S3 keeps at most one), which an upload, copy or delete while
    versioning is paused or off takes the place of, for good: its row (as files --versions lists it); {} when there is
    none, or only a delete marker without an ID; None when the versions cannot all be listed."""
    try:        # every page: a version from before versioning was on is the oldest, so with thousands it is on the last one
        for rows in every_version(client, bucket, owner, key):
            row = next((v for v in rows if v["version_id"] == "null"), None)
            if row is not None:
                return {} if row["deleted"] else row
    except Exception:
        # The docstring: None when the versions cannot all be listed, and the caller refuses to guess.
        return None
    return {}


def without_id_words(row: dict[str, Any]) -> str:
    """The version without an ID that would be lost, in a few words."""
    which = "the file as it is now" if row["latest"] else f"an older version, {DATES.NO_DATE}" if not row["modified"] else f"an older version from {when_text(row['modified'])}"
    return f"its version without an ID ({which}, {size_words(int(row.get('size') or 0))})"


def _lasting_delete(client: Any, bucket: str, owner: str, key: str, version_id: str | None,
                    for_good: bool) -> tuple[str, dict[str, Any] | None]:
    """Refuse a delete that would remove something for good, as S3 only adds a marker while versioning is on, unless
    the person asked for that (for_good). Then versioning must be known to be off or paused: the answer is which, and
    "" for a delete that only adds a marker; with what is lost while paused (None when not known). While paused, a
    file whose every version has an ID loses nothing (the marker without an ID is all S3 adds), so that is allowed
    without for_good and said as such ("kept")."""
    status, mfa_on = versioning_info(client, bucket, owner)
    if status == "Suspended":
        lost = kept_without_id(client, bucket, owner, key)
        if lost == {}:
            return "kept", None
        if lost and not for_good:
            raise FilesRefused(f"Versioning is paused for {bucket}, so a delete of {key} replaces {without_id_words(lost)} "
                               "for good; nothing was deleted. Turn versioning on first (tw-s3 check shows how for a bucket "
                               "this tool manages), or add --for-good to delete it anyway: that version cannot be brought "
                               "back, and the file's name is still typed back.")
        if lost:
            if mfa_on:
                raise FilesRefused(_mfa_delete_refusal(bucket))
            return "paused", lost
    if for_good and status == "Enabled":
        raise FilesRefused(f"Versioning is on for {bucket}, so S3 keeps every version and --for-good does not apply; "
                           "nothing was deleted. Leave --for-good out to delete the file with a delete marker.")
    if for_good and not status:
        raise FilesRefused(f"Your sign-in may not read whether versioning is on for {bucket}, and --for-good is only for "
                           "a bucket where it is off or paused; nothing was deleted. Ask the bucket's owner.")
    if status == "Enabled" or (not status and has_id(version_id)):
        return "", None
    if not status:
        raise FilesRefused(f"{key} has no version ID and your sign-in may not read whether versioning is on for {bucket}, "
                           "so a delete could remove it for good; nothing was deleted. Ask the bucket's owner.")
    state = "off" if status == "off" else "paused"
    if for_good:
        if mfa_on:
            raise FilesRefused(_mfa_delete_refusal(bucket))
        return state, None
    raise FilesRefused(f"Versioning is {state} for {bucket}, so a delete could remove "
                       f"{key} for good; nothing was deleted. Turn versioning on first (tw-s3 check shows how for a "
                       "bucket this tool manages), or add --for-good to delete it anyway: it cannot be brought back, "
                       "and the file's name is still typed back.")


MARKER_ONLY = ("This is only the file with the folder's own name; files in the folder stay. To delete everything in the folder, use "
               "--folder.")


def delete_preview(client: Any, bucket: str, owner: str, key: str, for_good: bool = False) -> dict[str, Any]:
    """What a delete would do, before it is asked: refused when there is no such file, or when it would be lost for good and for_good
    is not set. Changes nothing. words says it to the person; lasting is "off" or "paused" when the file cannot be brought back."""
    theirs = ssec = False
    try:
        found = _head(client, bucket, owner, key)
    except Exception as e:      # S3 tells nothing of another account's file, which the bucket's account may delete all the same
        if error_code(e) in BARE_400 and (listed := sealed(client, bucket, owner, key)):
            # nor of a file encrypted with its uploader's key; a delete needs no key, so the listing is enough
            found, ssec = {"ContentLength": listed["size"] or 0, "VersionId": listed["version_id"]}, True
        elif error_code(e) not in ("AccessDenied", "403") or not (found := WHOSE.not_ours(client, bucket, owner, key)):
            raise
        else:
            theirs = True
    if found is None:
        refuse_deleted(client, bucket, owner, key, "Nothing was changed.")
    if found is None and key.endswith("/"):
        raise FilesRefused(f"There is no file {key} in {bucket}: a name that ends in a slash is a folder. To delete everything in "
                           "a folder, add --folder.")
    if found is None:
        raise FilesRefused(f"There is no file {key} in {bucket} (it may be deleted already; "
                           "tw-s3 files --versions shows it).")
    state, lost = _lasting_delete(client, bucket, owner, key, found.get("VersionId"), for_good)
    paused_kept = state == "kept"
    state = "" if paused_kept else state
    size = int(found.get("ContentLength", 0))
    if state == "off":
        words = (f"Delete {_visible(key)} ({size_words(size)}) from {bucket} FOR GOOD: versioning is off, so S3 keeps no "
                 "copy and it cannot be brought back.")
    elif state and lost:
        words = (f"Delete {_visible(key)} from {bucket} FOR GOOD: versioning is paused, so S3 replaces "
                 f"{without_id_words(lost)} with a delete marker, and that version cannot be brought back. Versions with an "
                 "ID of their own, from before the pause, stay.")
    elif state:
        words = (f"Delete {_visible(key)} ({size_words(size)}) from {bucket} FOR GOOD: versioning is paused, so S3 removes "
                 "any version without an ID, and that cannot be brought back. Only versions with an ID of their own, from "
                 "before the pause, stay.")
    else:
        words = (f"Delete {_visible(key)} from {bucket}: S3 adds a delete marker; the file's versions stay and it "
                 f"can be brought back with tw-s3 restore {_names(bucket, key, found.get('VersionId') or 'VERSION')}.")
    if (theirs or ssec) and not state:
        words = f"Delete {_visible(key)} from {bucket}: S3 adds a delete marker and the file's versions stay."
    if paused_kept:
        words += (" Versioning is paused, but every version of this file has an ID of its own, so the delete marker "
                  "(without an ID) is all S3 adds and they all stay.")
    if key.endswith("/"):
        words += " " + MARKER_ONLY
    note = _lock_note(found)
    if theirs and not state:
        note = "The file is another account's, so this account cannot bring it back with tw-s3 restore while ACLs are on."
    if ssec:
        note = f"The file is {SSE_C}: deleting it needs no key." + (
            "" if state else " tw-s3 restore cannot copy it back: removing the delete marker in the S3 console brings it "
            "back, or whoever has the key can copy an older version.")
    if note:
        words += " " + note
    return {"lock_note": note, "bucket": bucket, "key": key, "bytes": size, "version_id": found.get("VersionId"), "words": words,
            "ssec": ssec, "theirs": theirs, "lasting": state, "kept_all": paused_kept}


def delete_file(client: Any, bucket: str, owner: str, key: str) -> dict[str, Any]:
    """No VersionId is ever sent: only a delete marker while versioning is on. delete_preview looks at that first."""
    answer = _once(client.delete_object, f"The delete of {key}", look_command(bucket, key),
                   Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
    return {"bucket": bucket, "key": key, "status": "deleted", "delete_marker": answer.get("VersionId")}


def copy_step(size: int) -> int:
    """How large the parts of a copy inside S3 are: COPY_PART_SIZE, or larger so that there are at most MAX_PARTS."""
    return max(COPY_PART_SIZE, -(-size // MAX_PARTS))


def copy_parts(size: int) -> int:
    """How many requests a copy of a file this size inside S3 takes: 1 (one CopyObject) up to S3's 5 GB, else its parts."""
    return 1 if size <= COPY_MAX_BYTES else -(-size // copy_step(size))


def copy_parts_words(size: int) -> str:
    """What a plan says about a copy that must go in parts; "" for one CopyObject. The bytes are exact, as a file a few
    bytes over 5 GB reads "5.0 GB" too."""
    if size <= COPY_MAX_BYTES:
        return ""
    step = copy_step(size)
    return (f"At {size_words(size)} ({size:,} bytes) the file is over S3's limit for one copy, 5 GB ({COPY_MAX_BYTES:,} "
            f"bytes), so it is copied inside S3 in {copy_parts(size):,} parts of {size_words(step)} ({COPY_AT_ONCE} at a time; "
            f"S3 takes at most {MAX_PARTS:,}). It says how far it is as it goes; if it stops part-way, the file stays as it was "
            "and the same command goes on from there.")


def _object_tag_pairs(tag_set: Any) -> list[tuple[str, str]]:
    """A GetObjectTagging TagSet as pairs, keeping empty values (and not hiding an odd entry a store should not send)."""
    return [(str(t.get("Key", "")) if isinstance(t, dict) else "", "" if not isinstance(t, dict) or t.get("Value") is None
             else str(t.get("Value"))) for t in tag_set or []]


def _copy_tags_header(pairs: list[tuple[str, str]], what: str = "restore") -> str:
    """The Tagging header for a copy in parts, or FilesRefused before any copy call when S3 would refuse it: too many
    tags, a tag S3 does not take, or tags too long to fit in S3's 8 KB of request headers."""
    if why := TAGS.object_tags_problem(pairs):
        raise FilesRefused(f"The tags on this version cannot be carried through the {what} in parts: {why}. Nothing "
                           "was changed. Shorten or remove the file's tags in the S3 console, then run the same command "
                           "again.")
    encoded = urlencode(pairs, quote_via=quote)
    if len(encoded) > TAGGING_HEADER_MAX:
        raise FilesRefused(
            f"The tags on this version are too long to carry through the {what} in parts: encoded for S3 they take "
            f"{len(encoded):,} bytes, and S3 takes at most 8 KB of a request's headers in all (tw-s3 keeps 2 KB of "
            "that for the rest of the request). Nothing was changed. Shorten or remove the file's tags in the S3 "
            "console, then run the same command again.")
    return encoded


def _header_bytes(kept: dict[str, Any]) -> int:
    """What a file's content headers and metadata take of a request's headers, names included."""
    lines = {f"x-amz-meta-{k}": v for k, v in (kept.get("Metadata") or {}).items()}
    lines |= {k: v for k, v in kept.items() if k in COPIED_HEADERS and k != "Metadata"}
    return sum(len(f"{k}: {v}\r\n".encode("utf-8", "surrogatepass")) for k, v in lines.items())


def _check_copy_headers(kept: dict[str, Any], what: str) -> None:
    """FilesRefused, before any copy call, when what a copy in parts must be given again (metadata, content headers, tags)
    is over S3's limits. One copy (CopyObject) carries it inside S3 and has no such limit."""
    meta = sum(len(f"{k}{v}".encode("utf-8", "surrogatepass")) for k, v in (kept.get("Metadata") or {}).items())
    if meta > METADATA_LIMIT:
        raise FilesRefused(
            f"The metadata on this version is too long to carry through the {what} in parts: it takes {meta:,} bytes, and S3 "
            f"takes at most 2 KB ({METADATA_LIMIT:,} bytes). Nothing was changed. Upload the file again with less metadata.")
    tags, rest = len(kept.get("Tagging") or ""), _header_bytes(kept)
    if tags + rest > TAGGING_HEADER_MAX:
        then = ("Shorten or remove the file's tags in the S3 console, then run the same command again." if tags else
                "Upload the file again with shorter headers.")
        raise FilesRefused(
            f"The tags, metadata and headers on this version are together too long to carry through the {what} in parts: they take "
            f"{tags + rest:,} bytes ({tags:,} of them tags), and S3 takes at most 8 KB of a request's headers in all (tw-s3 keeps "
            f"2 KB of that for the rest of the request). Nothing was changed. {then}")


def _copy_in_parts(client: Any, bucket: str, owner: str, key: str, version_id: str, found: dict[str, Any],
                   storage: dict[str, str], say: Callable[[str], Any], *, what: str = "restore",
                   again: str = "", keep: str = "", halt: Callable[[], bool] | None = None) -> tuple[dict[str, Any], list[str]]:
    """CopyObject for a version over its limit: the same new version (its headers, metadata, tags and kind of checksum too),
    copied inside S3 in numbered parts. Returns S3's answer and what the person should know. what: the change in a
    word or two. version_id: "" in a bucket that never had versioning. again: the command that starts it over or goes on.
    keep: the state folder, where its place is kept: a copy that is stopped then keeps its parts, and the next run copies only
    the rest; without it the parts are cleared. halt: asked before each part; true stops it, as Ctrl-C does."""
    place = None
    if keep:
        try:
            place = CARRY.Place(keep, owner, bucket, key, version_id, what, storage.get("StorageClass", ""))
        except CARRY.Busy:
            raise FilesRefused(f"This {what} of {key} is being made right now by another tw-s3. Nothing was changed by this one. Wait "
                               f"for the other to end, then look with {look_command(bucket, key)}.") from None
        except OSError:
            pass        # no room for its place: as without keep
    try:
        return _copy_parts(client, bucket, owner, key, version_id, found, storage, say, what, again, place, halt)
    finally:
        if place:
            place.close()


def _finished_before(client: Any, bucket: str, owner: str, key: str, version_id: str, doc: dict[str, Any],
                     storage: dict[str, str], source: SUMS.Kept | None) -> dict[str, Any] | None:
    """The newest version, when it is surely the one the earlier run was putting together as it was stopped: its size, its
    parts, its class and its checksum. None when it is not, or when that cannot be told."""
    parts = doc.get("joining")
    if not isinstance(parts, list) or not parts:
        return None
    now = _head(client, bucket, owner, key, checksum=True)
    if not now or now.get("ContentLength") != doc["size"] or (now.get("VersionId") or "") == version_id or \
            not (now.get("ETag") or "").strip('"').endswith(f"-{len(parts)}") or \
            (now.get("StorageClass") or "STANDARD") != storage.get("StorageClass", "STANDARD"):
        return None
    return now if SUMS.same_copy(source, SUMS.kept(now), [str(p) for p in parts]) else None


def _copy_parts(client: Any, bucket: str, owner: str, key: str, version_id: str, found: dict[str, Any], storage: dict[str, str],
                say: Callable[[str], Any], what: str, again: str, place: CARRY.Place | None,
                halt: Callable[[], bool] | None) -> tuple[dict[str, Any], list[str]]:
    this = {"VersionId": version_id} if version_id else {}
    size = int(found["ContentLength"])
    notes: list[str] = []
    kept = {k: found[k] for k in COPIED_HEADERS if found.get(k)}
    try:
        tags = client.get_object_tagging(Bucket=bucket, Key=key, ExpectedBucketOwner=owner, **this)["TagSet"]
    except Exception as e:
        if error_code(e) not in ("AccessDenied", "403"):
            raise
        tags = []     # S3 does not say whether there are any
        notes.append(TAGS_NOT_READ)
    if tags:
        kept["Tagging"] = _copy_tags_header(_object_tag_pairs(tags), what)
    _check_copy_headers(kept, what)
    # The version "null" can be written over while this runs: each part must come from the bytes looked at.
    same = {"CopySourceIfMatch": found["ETag"]} if found.get("ETag") else {}
    source = SUMS.kept(found)
    sums = SUMS.for_copy(source)
    a_sum = SUMS.field(sums["ChecksumAlgorithm"])
    # What the new version is made with: parts begun for anything else are not gone on with.
    sent = hashlib.sha256(json.dumps([sums, kept, storage], sort_keys=True, default=str).encode()).hexdigest()

    upload, step, carried, began = "", copy_step(size), {}, ""
    if place and (doc := place.doc):
        gone = False
        if (doc["etag"], doc["size"], doc["sent"]) == (found.get("ETag") or "", size, sent):
            try:
                carried = {p["PartNumber"]: p for p in sent_parts(client, bucket, owner, key, doc["upload_id"])}
                upload, step, began = doc["upload_id"], doc["step"], doc["started_at"]
            except Exception as e:
                if error_code(e) not in ("NoSuchUpload", "AccessDenied", "403"):
                    raise
                gone = error_code(e) == "NoSuchUpload"
            if gone and (now := _finished_before(client, bucket, owner, key, version_id, doc, storage, source)):
                place.drop()
                return now, [*notes, f"An earlier run of this {what}, begun {when_text(doc['started_at'])}, had finished it as it was "
                                     "stopped. Nothing was copied again."]
        if not upload:
            left = "" if gone else _clear_parts(client, bucket, owner, key, doc["upload_id"])
            say(f"An earlier run of this {what}, begun {when_text(doc['started_at'])}, was stopped. " + (
                "S3 no longer has its parts" if gone else "Its parts cannot be used now") + ", so it starts from the beginning."
                + (f" Those parts could not be cleared. {left} {_left_cost(bucket)}" if left else ""))
            place.drop()
    ranges = [(n, start, min(start + step, size) - 1) for n, start in enumerate(range(0, size, step), 1)]
    carried = {n: carried[n] for n, first, last in ranges
               if n in carried and carried[n].get("Size") == last - first + 1 and carried[n].get("ETag") and carried[n].get(a_sum)}
    held = {n: last - first + 1 for n, first, last in ranges if n in carried}      # the parts S3 has, and their sizes
    if began:
        say(f"Going on with a {what} begun {when_text(began)} that was stopped: S3 has {len(held):,} of its {len(ranges):,} parts "
            f"({size_words(sum(held.values()))} of {size_words(size)}), and only the rest is copied.")
        notes.append(f"An earlier run, begun {when_text(began)}, was stopped with {len(held):,} of the {len(ranges):,} parts copied; "
                     "they were not copied again.")
    else:
        say(f"Copying {size_words(size)} inside S3 in {len(ranges)} parts; this can take a while.")
        upload = client.create_multipart_upload(Bucket=bucket, Key=key, ExpectedBucketOwner=owner,
                                                **sums, **kept, **storage)["UploadId"]
        began = CARRY.now()
    place_of = {"bucket": bucket, "key": key, "upload_id": upload, "etag": found.get("ETag") or "", "size": size, "step": step,
                "sent": sent, "started_at": began}
    resumable = bool(place and place.save(**place_of))

    failed: list[BaseException] = []

    def copy(part: tuple[int, int, int]) -> dict[str, Any]:
        number, first, last = part
        if failed:      # a part before this one failed: nothing more is sent
            raise failed[0]
        if number in carried:
            answer = carried[number]
        else:
            try:
                if halt and halt():
                    raise KeyboardInterrupt
                answer = client.upload_part_copy(
                    Bucket=bucket, Key=key, UploadId=upload, PartNumber=number, CopySourceRange=f"bytes={first}-{last}",
                    CopySource={"Bucket": bucket, "Key": key, **this}, ExpectedBucketOwner=owner,
                    ExpectedSourceBucketOwner=owner, **same)["CopyPartResult"]
            except BaseException as e:
                failed.append(e)
                raise
            held[number] = last - first + 1
        return {"PartNumber": number, **{k: answer[k] for k in ("ETag", a_sum) if answer.get(k)}}

    done: list[dict[str, Any]] = []
    said = time.monotonic()
    try:
        with ThreadPoolExecutor(COPY_AT_ONCE) as pool:     # leaving it waits for the parts on their way
            try:
                for part in pool.map(copy, ranges):            # in order; an error drops the parts not started yet
                    done.append(part)
                    if len(done) < len(ranges) and time.monotonic() - said >= PROGRESS_SECONDS:
                        said = time.monotonic()
                        copied = ranges[len(done) - 1][2] + 1
                        say(f"Copied {size_words(copied)} of {size_words(size)} ({100 * copied // size}%).")
            except BaseException as e:      # Ctrl-C comes here and not in a part: no further one is sent
                failed.append(e)
                raise
        if resumable:       # if it is stopped from here on, the next run can tell whether S3 had put them together
            # Not kept (False) is no reason to stop a copy that is all there: a stop after this then copies it again.
            place.save(**place_of, joining=[p.get(a_sum) or "" for p in done])
        answer = _once(client.complete_multipart_upload, f"The {what} of {key}", look_command(bucket, key),
                       Bucket=bucket, Key=key, UploadId=upload, ExpectedBucketOwner=owner,
                       MultipartUpload={"Parts": done})
    except BaseException as e:
        code, ctrl_c, joining = error_code(e), not isinstance(e, Exception), len(done) == len(ranges)
        if resumable and isinstance(e, FilesUnclear):
            raise FilesUnclear(_visible(f"{e} Or run the same command again: it looks first, and puts the parts together only if that was "
                                        f"not done{': ' + again if again else '.'}")) from (e.__cause__ or e)
        # Parts from before are not thrown away for a refusal now, unless they are of other bytes or cannot be read again.
        stays = ctrl_c or _cut(e) or (carried and code not in (*CHANGED, "NoSuchUpload") and not needs_customer_key(e))
        where = "putting the parts together" if joining else f"part {len(done) + 1} of {len(ranges)}"
        if resumable and held and stays:
            why = "" if ctrl_c else (lock_refusal(e) or key_words(e, client, bucket, owner) or TR.own_why(e)) + " "
            state = (f"The new version may or may not have been made; look with: {look_command(bucket, key)}." if ctrl_c and joining else
                     "The file is as it was.")
            raise FilesStopped(_visible(
                f"The {what} of {key} {'was stopped' if ctrl_c else 'stopped'} at {where}. {why}{state} S3 keeps the {len(held):,} "
                f"part{'' if len(held) == 1 else 's'} it has ({size_words(sum(held.values()))}), which cost storage until the copy is "
                f"finished or they are cleared (tw-s3 uploads {_names(bucket)} shows what, and when a rule clears them). Run the same "
                f"command again to carry on from there{': ' + again if again else '.'}")) from e
        left = _clear_parts(client, bucket, owner, key, upload)
        if place and not left:
            place.drop()
        if isinstance(e, FilesUnclear):
            raise
        if ctrl_c:
            state = ("The file is as it was." if not joining else
                     f"The new version may or may not have been made; look with: {look_command(bucket, key)}.")
            say(f"The copy was stopped. {state} " + (
                f"The parts already copied could not be cleared. {left} {_left_cost(bucket)}" if left else "No parts are left behind."))
            e.said = state      # type: ignore[attr-defined]
            raise
        lock_reason = lock_refusal(e)
        key_reason = key_words(e, client, bucket, owner)
        copied_from = f"Version {version_id}" if version_id else "The file"
        why = lock_reason or (f"{copied_from} was written over while it was copied." if code in CHANGED else
                              SSE_C_WHY if needs_customer_key(e) else key_reason or TR.own_why(e))
        # A sign-in that ran out keeps the parts from being cleared too; that is said once.
        unclean = "" if sign_in_ended(e) else left + " "
        parts = (f"The parts already copied could not be cleared. {unclean}{_left_cost(bucket)}" if left else "The parts already copied were cleared.")
        retry = ("" if lock_reason or needs_customer_key(e) or key_reason else
                 " Run the same command again to start over" + (f": {again}" if again else "."))
        raise FilesStopped(_visible(f"The {what} of {key} stopped at {where}. {why} "
                                    f"The file is as it was. {parts}{retry}")) from e
    if place:
        place.drop()
    check_copy(bucket, key, version_id, source, answer, answer.get("VersionId"), what, [p.get(a_sum) or "" for p in done])
    return answer, notes


def check_copy(bucket: str, key: str, version_id: str, source: SUMS.Kept | None, answer: dict[str, Any], made: str | None,
               what: str, parts: list[str] | None = None) -> None:
    """Refuse a finished copy whose checksum is known not to be right: that of the parts S3 copied, or, where both are of
    the whole file, its source's. A source's checksum of parts and its ETag are no measure: they change with the size of
    the parts and the encryption, the bytes do not. answer: the part of S3's answer that holds the copy's checksum."""
    if why := SUMS.copy_differs(source, SUMS.kept(answer), parts or []):
        _refuse_wrong_copy(bucket, key, version_id, made, what, why)


def _refuse_wrong_copy(bucket: str, key: str, version_id: str, made: str | None, what: str, why: str) -> NoReturn:
    """S3 made the copy, and the checksum it keeps is not the right one. Nothing is deleted."""
    if has_id(version_id) or has_id(made):
        then = ("The version it was copied from is still there; copy it on top again with: "
                f"tw-s3 restore {_names(bucket, key, version_id or 'null')}")
    else:
        then = ("Versioning is not on, so the copy took the place of the file. Download it and look at it before you rely on it: "
                f"tw-s3 get {_names(bucket, key)}")
    raise FilesMismatch(_visible(
        f"The {what} of {key} does not count as done: S3 made the copy, but {why}, "
        f"so do not use that copy{f' (version {made})' if has_id(made) else ''}. {then}"))


CHANGED = ("PreconditionFailed", "412")     # a part's source is no longer the bytes looked at


def _newest(client: Any, bucket: str, owner: str, key: str) -> dict[str, Any] | None:
    """What is the newest version before a restore (HeadObject's answer): {} when the file is deleted, None when the
    sign-in or the file's own encryption keeps it from being read."""
    try:
        return _head(client, bucket, owner, key) or {}
    except Exception as e:
        if error_code(e) not in ("AccessDenied", "403", *BARE_400):
            raise
        return None


def _way_back(bucket: str, key: str, version_id: str, before: dict[str, Any] | None, made: str | None,
              replaced: dict[str, Any] | None = None) -> str:
    """The undo note of a restore: how to have again what was the newest before it. made: the new version's ID; without
    one of its own (versioning paused or off) the copy took the place of the version without an ID, if there was one.
    replaced: that version as listed before the copy ({} when there was none, None when not known)."""
    lost = "" if has_id(made) or not has_id(version_id) or replaced == {} else (
        f" The copy replaced {without_id_words(replaced)}, and that one cannot be brought back." if replaced else
        " If the file had a version without an ID, the copy replaced it, and that one cannot be brought back.")
    if before is None:
        return ("To undo this, restore the version that was the newest before; your sign-in could not read which that was: "
                f"{look_command(bucket, key)}{'.' + lost if lost else ''}")
    if not before:
        if has_id(made):
            return f"To undo this (the file was deleted before): tw-s3 rm {_names(bucket, key)}"
        return ("The file was deleted before, and versioning is not on, so undoing this removes the copy for good; versions with "
                f"an ID stay.{lost} To undo this: tw-s3 rm {_names(bucket, key)} --for-good")
    was = before.get("VersionId") or "null"
    if was == version_id:
        return "That version was the newest already, so there is nothing to undo." + lost
    if not has_id(was) and not has_id(made):
        return "This cannot be undone: the version that was the newest before had no ID of its own, and was replaced."
    if not has_id(version_id) and not has_id(made):
        lost = " While versioning is not on, undoing this replaces the version you just brought back, for good."
    archive = ARCH.of_head(before)
    return (f"To undo this: tw-s3 restore {_names(bucket, key, was)}" + (
        " (that version is archived, so it must be restored from the archive first)"
        if archive and archive["state"] != ARCH.RESTORED else "") + ("." + lost if lost else ""))


def version_page(client: Any, bucket: str, owner: str, key: str, limit: int = PAGE_MAX,
                 after: str = "") -> tuple[list[dict[str, Any]], bool, str]:
    """One page (one call) of a file's versions and delete markers, the current one first, then the newest; whether they end
    there; and the mark that after takes for the next page ("" when they end, or when S3 gave none)."""
    page = client.list_object_versions(Bucket=bucket, Prefix=key, MaxKeys=limit, ExpectedBucketOwner=owner,
                                       **({"KeyMarker": key, "VersionIdMarker": after} if after else {}), **_asking_restores(bucket))
    entries = [(v, False) for v in page.get("Versions") or []] + [(m, True) for m in page.get("DeleteMarkers") or []]
    rows = [_version(v, marker) for v, marker in DATES.newest_first((e for e in entries if e[0]["Key"] == key), lambda e: e[0])]
    at = page.get("NextKeyMarker")
    whole = not page.get("IsTruncated") or bool(at and at != key)
    return rows, whole, "" if whole or not at else page.get("NextVersionIdMarker") or ""


VERSION_PAGES = 1000        # of one file, a thousand versions each
MARKER_PAGES = 10           # looked through for a version with content under delete markers, only to name it


def every_version(client: Any, bucket: str, owner: str, key: str) -> Iterator[list[dict[str, Any]]]:
    """All of a file's versions and delete markers, a page of a thousand at a time, newest first."""
    after = ""
    for _ in range(VERSION_PAGES):
        rows, whole, mark = version_page(client, bucket, owner, key, after=after)
        yield rows
        if whole:
            return
        if not mark or mark == after:
            raise FilesRefused(f"S3 did not say where the list of versions of {_visible(key)} goes on, so it is not whole; nothing "
                               "was changed. Try again later.")
        after = mark
    raise FilesRefused(f"{_visible(key)} has more versions than are looked through at once (a million). Use tw-s3 versions with --after to "
                       "go on from a later one.")


def _all_versions(client: Any, bucket: str, owner: str, key: str) -> tuple[list[dict[str, Any]], bool] | None:
    """A file's versions and delete markers, the current one first, then the newest, and whether that is all of them: the
    first page, and further ones only while there are delete markers and nothing else.
    Only to explain a refusal, so None when they cannot be listed, whatever the reason."""
    try:
        rows, whole, mark = version_page(client, bucket, owner, key)
    except Exception:
        # The docstring: only to explain a refusal, so None whatever the reason.
        return None
    for _ in range(MARKER_PAGES - 1):
        if whole or not mark or any(not v["deleted"] for v in rows):
            break
        try:
            more, whole, mark = version_page(client, bucket, owner, key, after=mark)
        except Exception:
            # Only to explain a refusal: what was listed so far is used.
            break
        rows += more
    return rows, whole


def _what_there_is(client: Any, bucket: str, owner: str, key: str, rows: list[dict[str, Any]] | None) -> str:
    """The next step after a version that cannot be brought back: the newest older one, or why there is none."""
    look = look_command(bucket, key)
    if rows is None:
        return f"See the file's versions, and take the ID of one with a size: {look}"
    older = next((v for v in rows if not v["deleted"] and not v["latest"]), None)
    if older:
        return (f"The newest older version is {DATES.date_words(older['modified'], 'from ')}; bring it back with: "
                f"tw-s3 restore {_names(bucket, key, older['version_id'])} (all of them: {look})")
    if any(not v["deleted"] for v in rows):
        off = not any(has_id(v["version_id"]) for v in rows) and _is_off(client, bucket, owner)
        return ((f"Versioning is off for {bucket}, so S3 keeps only the file as it is now" if off else
                 "The only version S3 has is the file as it is now") + ", and there is nothing older to bring back.")
    if rows:
        return "Only delete markers are left of this file, so no version can be brought back. Upload the file again."
    return f"S3 has no version of a file with this name. Check the name: {look}"


def _told(listed: tuple[list[dict[str, Any]], bool] | None) -> list[dict[str, Any]] | None:
    """The listed versions, or None when they are only the first of many and hold no content: more may be under them."""
    rows, whole = listed or (None, False)
    return rows if whole or any(not v["deleted"] for v in rows or []) else None


def refuse_deleted(client: Any, bucket: str, owner: str, key: str, nothing: str, error: Exception | None = None, *,
                   by_version: bool = False) -> None:
    """After S3 said there is no such file: refuse in plain words when its newest version is a delete marker, with when it
    was deleted and the command that brings it back. Comes back when the file is not known to be deleted, for the caller's
    own words. nothing: what was not done. by_version: the command takes --version, so an old version works as it is."""
    if isinstance(client, Agreed):      # another account's bucket: no further paid request, and no restore there
        return
    listed = _all_versions(client, bucket, owner, key)
    if not listed or not listed[0] or not (listed[0][0]["latest"] and listed[0][0]["deleted"]):
        return
    rows = _told(listed)
    older = next((v for v in rows or [] if not v["deleted"]), None)
    raise FilesRefused(
        f"There is no file {key} in {bucket} now: it is deleted already, {DATES.date_words(listed[0][0]['modified'], 'since ')} (its newest "
        f"version is a delete marker). {nothing} {_what_there_is(client, bucket, owner, key, rows)}"
        + (f". To use that version without bringing it back, add --version {shell_word(older['version_id'])}"
           if by_version and older else "")) from error


def _refuse_marker_id(client: Any, bucket: str, owner: str, key: str, version_id: str, error: Exception, nothing: str) -> None:
    """Refuse a delete marker's ID given to get or link, naming the newest version that has content. Comes back when the ID
    is not known to be a marker's, for the caller's own words."""
    listed = None if isinstance(client, Agreed) else _all_versions(client, bucket, owner, key)
    this = next((v for v in (listed or ([], False))[0] if v["version_id"] == version_id), None)
    if not (this and this["deleted"]) and error_code(error) not in ("405", "MethodNotAllowed"):
        return
    rows = _told(listed)
    newest = next((v for v in rows or [] if not v["deleted"]), None)
    if newest:
        step = (f"The newest version with content is {DATES.date_words(newest['modified'], 'from ')}: use --version "
                f"{shell_word(newest['version_id'])} (all of them: {look_command(bucket, key)})")
    else:
        step = _what_there_is(client, bucket, owner, key, rows)
    raise FilesRefused(f"{version_id} is a delete marker of {key}: it only says that the file was deleted then, and holds no "
                       f"content. {nothing} {step}") from error


def _is_off(client: Any, bucket: str, owner: str) -> bool:
    try:
        return versioning_status(client, bucket, owner) == "off"
    except Exception:       # only for the words of a refusal
        return False


RESTORE_WITH_KEY = ("Ask whoever uploaded it to bring it back with that key (the AWS CLI's copy-object takes it twice, "
                    "with --copy-source-sse-customer-key and --sse-customer-key).")


def _refuse_version(client: Any, bucket: str, owner: str, key: str, version_id: str, error: Exception, look: bool) -> NoReturn:
    """Say why a version cannot be brought back: S3 itself answers without words. look: list the file's versions to
    tell a delete marker, an ID that is not there and a file only its uploader can read apart."""
    listed = _all_versions(client, bucket, owner, key) if look else None
    rows, whole = listed or (None, False)
    this = next((v for v in rows or [] if v["version_id"] == version_id), None)
    rows = _told(listed)
    code = error_code(error)
    if code in ("405", "MethodNotAllowed") or (this and this["deleted"]):
        raise FilesRefused(f"{version_id} is a delete marker of {key}: it only says that the file was deleted then, and holds "
                           f"nothing to bring back. Nothing was changed. {_what_there_is(client, bucket, owner, key, rows)}") from error
    if code in BARE_400 and this:
        refuse_customer_key(key, version_id, "S3 lists it but would not describe it, so tw-s3 cannot copy it. Nothing was "
                            "changed.", RESTORE_WITH_KEY, error)
    if code in BARE_400 and not whole:      # the bucket answered just before, so it is not the sign-in
        raise FilesRefused(f"S3 would not describe version {version_id} of {key} and gave no reason. Either the ID is "
                           "mistyped, or the file is encrypted with a key its uploader keeps (SSE-C), which tw-s3 cannot "
                           "copy: only someone with that key can. Nothing was changed. Check the ID with: "
                           f"{look_command(bucket, key)}") from error
    if not has_id(version_id):
        raise FilesRefused(f"{key} has no version null. That is S3's name for a version without an ID of its own, written before "
                           "versioning was turned on or while it was paused; a later upload or delete during a pause replaces "
                           f"it. Nothing was changed. {_what_there_is(client, bucket, owner, key, rows)}") from error
    raise FilesRefused(f"{key} has no version {version_id}. Check the ID; if it is right, the version was removed for good "
                       "since, as a clean-up rule does with earlier versions. Nothing was changed. "
                       f"{_what_there_is(client, bucket, owner, key, rows)}") from error


NEW_COPY = "The new copy uses the bucket's encryption and access, not the file's own."


def new_copy_note(client: Any, bucket: str, owner: str, found: dict[str, Any]) -> str:
    """What a copy of a file onto itself does not bring along: S3 gives it the bucket's default encryption and no access list.
    Said when the file has, or may have, a KMS key or an access list (ACL) of its own; else "". found: its HeadObject answer."""
    if str(found.get("ServerSideEncryption") or "").startswith("aws:kms"):
        default = KEYS.encryption_of(client, bucket, owner)
        if default is None or (default["algorithm"], default["kms_key"]) != (found["ServerSideEncryption"], found.get("SSEKMSKeyId")):
            return NEW_COPY
    return "" if WHOSE.on(client, bucket, owner) is False else NEW_COPY


def restore_file(client: Any, bucket: str, owner: str, key: str, version_id: str,
                 say: Callable[[str], Any] = lambda line: None, *, undo: bool = True, for_good: bool = False,
                 again: str = "", keep: str = "", halt: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Bring an older version back: a copy of it becomes the newest version (nothing is removed). say: told one line
    before a long copy starts, and how far it is. undo: say how to go back, which takes one more small read, and what
    else could be brought back when this version cannot (one or two more, after a refusal only). While versioning is
    paused the copy has no ID of its own and takes the place of the file's version without an ID: refused when that
    version holds bytes, unless for_good. again: the command that carries on after a cut. keep, halt: as _copy_in_parts."""
    if not version_id:
        raise FilesRefused("Name the version to bring back (tw-s3 files NAME FOLDER --versions lists them).")
    if is_express(bucket):
        raise FilesRefused(f"{bucket} is a directory bucket, and S3 keeps no older versions there, so there is none to "
                           "bring back. Nothing was changed. Upload the file again from where it came from.")
    check_key(key)
    try:
        found = head_with_sum(client, Bucket=bucket, Key=key, ExpectedBucketOwner=owner, VersionId=version_id)
    except Exception as e:
        if error_code(e) not in (*NO_VERSION, *BARE_400):
            raise
        _refuse_version(client, bucket, owner, key, version_id, e, look=undo)
    size = int(found.get("ContentLength", 0))
    cls = found.get("StorageClass") or "STANDARD"
    _refuse_archived(bucket, key, version_id, found, "Nothing was changed.")
    storage = {"StorageClass": cls} if cls not in ("STANDARD", *ARCH.COLD) else {}
    notes: list[str] = []
    before = _newest(client, bucket, owner, key) if undo else {}
    if before and not has_id(version_id) and not has_id(before.get("VersionId")):
        # S3 keeps one version without an ID, so this would copy the file onto itself
        rows = (_all_versions(client, bucket, owner, key) or (None, False))[0]
        raise FilesRefused(f"The version without an ID is {key} as it is now: leave it, there is nothing to bring back. Nothing "
                           f"was changed. {_what_there_is(client, bucket, owner, key, rows)}")
    replaced = _replaced_by_copy(client, bucket, owner, key, version_id, for_good, before)
    try:
        if size > COPY_MAX_BYTES:
            answer, notes = _copy_in_parts(client, bucket, owner, key, version_id, found, storage, say, again=again,
                                           keep=keep, halt=halt)
        else:
            answer = _once(client.copy_object, f"The restore of {key}", look_command(bucket, key),
                           Bucket=bucket, Key=key, ExpectedBucketOwner=owner, ExpectedSourceBucketOwner=owner,
                           CopySource={"Bucket": bucket, "Key": key, "VersionId": version_id}, **storage)
            check_copy(bucket, key, version_id, SUMS.kept(found), answer.get("CopyObjectResult") or {},
                       answer.get("VersionId"), "restore")
    except Exception as e:
        if not needs_customer_key(e):
            raise
        refuse_customer_key(key, version_id, "Nothing was changed.", RESTORE_WITH_KEY, e)
    if undo and (note := new_copy_note(client, bucket, owner, found)):
        notes.append(note)
    if note := _lock_note(found):
        notes.append(note + " " + (_copy_lock_note(client, bucket, owner, key, answer.get("VersionId")) if undo else
                                   "The copy gets the bucket's default retention, if any. Legal holds do not transfer."))
    elif undo and (note := _copy_locked_note(client, bucket, owner, key, answer.get("VersionId"))):
        notes.append(note)
    if undo:
        if before and has_id(before.get("VersionId")) and before.get("VersionId") == answer.get("VersionId"):
            # an earlier run had made it, so what was the newest before that is not known here
            notes.append(f"To undo this, restore the version that was the newest before it: {look_command(bucket, key)}")
        else:
            notes.append(_way_back(bucket, key, version_id, before, answer.get("VersionId"), replaced))
    return {"bucket": bucket, "key": key, "from_version": version_id, "status": "restored",
            "version_id": answer.get("VersionId"), "bytes": size, "parts": copy_parts(size), "notes": notes,
            "replaced_without_id": None if replaced is None else bool(replaced)}


def _replaced_by_copy(client: Any, bucket: str, owner: str, key: str, version_id: str,
                      for_good: bool, newest: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """What a copy of version_id on top would take the place of for good: the version without an ID that holds bytes,
    while versioning is paused ({} when nothing, None when not known). Refused unless for_good. Copying the version
    without an ID itself loses nothing: the same bytes take its place. newest: the file as it is now (_newest), which
    tells when the versions cannot be listed but it is itself the one without an ID."""
    if not has_id(version_id) or versioning_status(client, bucket, owner) != "Suspended":
        return {} if not has_id(version_id) else None
    lost = kept_without_id(client, bucket, owner, key)
    if lost is None and newest and not has_id(newest.get("VersionId")):
        lost = {"latest": True, "modified": None, "size": newest.get("ContentLength")}
    if lost and not for_good:
        raise FilesRefused(_visible(
            f"Versioning is paused for {bucket}, so a copy of version {version_id} on top of {key} would replace "
            f"{without_id_words(lost)} for good. Nothing was changed. Turn versioning on first (tw-s3 check shows how for "
            f"a bucket this tool manages), or keep that version first (tw-s3 get {_names(bucket, key)} --version null), "
            "then add --for-good to bring the older one back anyway."))
    return lost


# ------------------------------------------------------------------------------------- the CLI's help lines

PROFILE = "tidewater"       # the profile the shown commands name; SIGN_IN_ONCE makes it
SIGN_IN_ONCE = f"aws configure sso --profile {PROFILE} --use-device-code"
STAND_INS = ("YOUR-PROFILE", "YOUR_PROFILE", "PROFILE", "NAME")


def profile_missing(profile: str | None) -> str:
    """The words for an AWS profile this computer does not have; a stand-in pasted as it was says what it stands for."""
    if (profile or "").upper() in STAND_INS:
        return (f"{profile} stands for the name of your own AWS sign-in on this computer. Make one, once: {SIGN_IN_ONCE} "
                f"Then run this again with --profile {PROFILE} (needs AWS's command-line tool, aws)")
    return ("AWS profile not found. List available profiles with aws configure list-profiles, "
            "or make one with aws configure sso")


def how_lines(bucket: str, prefix: str = "") -> list[dict[str, str]]:
    """Commands to copy for the console's Files card (files run on the person's own sign-in): the sign-in first, then
    commands that name the profile it made."""
    from .class_moves import CHOICES       # here, as class_moves imports this module
    folder = f" {shell_word(prefix)}" if prefix else ""
    mine = f"--profile {PROFILE}"
    return [
        {"label": "First, once: sign in to AWS in your own terminal", "value": SIGN_IN_ONCE,
         "details": "needs AWS's command-line tool; on Ubuntu: sudo snap install aws-cli --classic. "
                    f"If you already have an AWS profile, use its name in place of {PROFILE}"},
        {"label": "List files", "value": f"tw-s3 files {bucket}{folder} {mine}"},
        {"label": "Every version", "value": f"tw-s3 files {bucket}{folder} --versions {mine}"},
        {"label": "Upload: put your file's name in place of FILE", "value": f"tw-s3 put {bucket} FILE {mine}"},
        {"label": "Download: put the file's name in the bucket in place of KEY", "value": f"tw-s3 get {bucket} KEY {mine}"},
        {"label": "Share link for 24 hours: KEY as above", "value": f"tw-s3 link {bucket} KEY --hours 24 {mine}"},
        {"label": "Move the file to another storage class", "value": f"tw-s3 class {bucket} KEY CLASS {mine}",
         "details": f"Replace CLASS with one of these: {', '.join(CHOICES)}. You see the minimum days and fees first. "
                    "Nothing changes until you add --apply."},
    ]


# --------------------------------------------------------------------------------------- sample mode

def _object_tags_checked(pairs: list[tuple[Any, Any]]) -> dict[str, str]:
    """As S3: a file's tags, checked at its own limits (at most 10, key 1-128, value 0-256 in UTF-16, S3's characters,
    one per key, no aws: key). Empty values are kept."""
    from .sample import SampleError
    if why := TAGS.object_tags_problem(pairs):
        raise SampleError("InvalidTag", why)
    return dict(pairs)


def _object_tags_header(value: Any) -> dict[str, str]:
    """A Tagging header (url-encoded Key=Value pairs) as the mapping S3 keeps."""
    from .sample import SampleError
    if not value:
        return {}
    if not isinstance(value, str):
        raise SampleError("InvalidArgument", "Tagging must be url-encoded text")
    return _object_tags_checked(parse_qsl(value, keep_blank_values=True))


def _object_tags_set(tag_set: Any) -> dict[str, str]:
    """A PutObjectTagging TagSet as the mapping S3 keeps."""
    from .sample import SampleError
    if not isinstance(tag_set, list):
        raise SampleError("MalformedXML", "The XML you provided was not well-formed or did not validate against our published schema")
    pairs: list[tuple[Any, Any]] = []
    for t in tag_set:
        if not isinstance(t, dict) or not isinstance(t.get("Key"), str):
            raise SampleError("MalformedXML", "The XML you provided was not well-formed or did not validate against our published schema")
        value = t.get("Value", "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise SampleError("InvalidTag", "Tag value must be text")
        pairs.append((t["Key"], value))
    return _object_tags_checked(pairs)


def _ascii_metadata(meta: Any) -> None:
    """boto3's own refusal of user metadata that is not ASCII, raised before a request is sent."""
    for k, v in dict(meta or {}).items():
        if not (str(k).isascii() and str(v).isascii()):
            from botocore.exceptions import ParamValidationError
            raise ParamValidationError(report=f'Non ascii characters found in S3 metadata for key "{k}", value: "{v}".  \n'
                                              "S3 metadata can only contain ASCII characters. ")


def _clean_metadata(meta: Any) -> dict[str, str]:
    """User metadata as S3 keeps it: keys in lower case, values as given, at most 2 KB in all. Only ASCII: boto3 refuses
    anything else before it sends (botocore's validate_ascii_metadata), with the same error and words as here. What was
    written another way (the S3 console, a browser upload) S3 hands back as ASCII too, encoded as RFC 2047
    ("=?UTF-8?Q?caf=C3=A9?="), and such a value is kept and copied as that text."""
    if not meta:
        return {}
    _ascii_metadata(meta)
    clean = {str(k).lower(): str(v) for k, v in dict(meta).items()}
    size = sum(len(k.encode("utf-8")) + len(v.encode("utf-8")) for k, v in clean.items())
    if size > METADATA_LIMIT:
        from .sample import SampleError
        raise SampleError("MetadataTooLarge", "Your metadata headers exceed the maximum allowed metadata size")
    return clean


def _sample_headers(kw: dict[str, Any]) -> dict[str, Any]:
    """The content headers and user metadata a made-up put or copy keeps, in S3's own parameter names."""
    headers: dict[str, Any] = {"ContentType": kw.get("ContentType") or DEFAULT_CONTENT_TYPE}
    for name in ("ContentEncoding", "CacheControl", "ContentDisposition", "ContentLanguage"):
        if kw.get(name):
            headers[name] = kw[name]
    if kw.get("Expires") is not None:
        headers["Expires"] = kw["Expires"]
    if meta := _clean_metadata(kw.get("Metadata")):
        headers["Metadata"] = meta
    return headers


class _Sparse:
    """A made-up file of a given size whose bytes are never kept: zeros, so sizes near S3's 5 TB limit fit in memory.
    Hashes are of its length (_sha256, _md5), the same for every made-up file of that size."""

    __slots__ = ("size",)

    def __init__(self, size: int) -> None:
        self.size = int(size)

    def __len__(self) -> int:
        return self.size

    def __bool__(self) -> bool:
        return self.size > 0

    def __getitem__(self, cut: slice) -> "_Sparse":
        start, stop, _ = cut.indices(self.size)
        return _Sparse(max(0, stop - start))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Sparse) and other.size == self.size

    def __repr__(self) -> str:
        return f"_Sparse({self.size})"


def _sha256(data: Any) -> bytes:
    return hashlib.sha256(f"made-up zeros {len(data)}".encode() if isinstance(data, _Sparse) else data).digest()


def _made_sum(algorithm: str, data: Any) -> bytes:
    """A checksum as S3 would work it out; for a made-up size of its length, and for XXHash (not in Python) made up too."""
    if algorithm == "SHA256":
        return _sha256(data)
    data = f"made-up zeros {len(data)}".encode() if isinstance(data, _Sparse) else data
    return SUMS.digest(algorithm, data) if SUMS.works_out(algorithm, 0) else hashlib.sha256(algorithm.encode() + data).digest()[:8]


def _sum_asked(kw: dict[str, Any], default: str = "SHA256") -> str:
    """The algorithm a made-up upload or copy is kept with: the one named, or that of the checksum sent. "" keeps none, as
    files from before S3 added one by itself."""
    from .sample import SampleError
    sent = [a for a in SUMS.NAMES if kw.get(SUMS.field(a))]
    asked = kw.get("ChecksumAlgorithm")
    if asked and asked not in SUMS.NAMES or len(sent) > 1 or sent and asked and sent != [asked]:
        raise SampleError("InvalidRequest", "the made-up checksum algorithm is not one S3 takes, or is not that of the checksum sent")
    return sent[0] if sent else default if asked is None else asked


def _sum_arrives(algorithm: str, body: Any, kw: dict[str, Any]) -> None:
    """As S3: bytes that do not fit the checksum sent with them are refused, and nothing is kept."""
    sent = kw.get(SUMS.field(algorithm)) if algorithm else None
    if sent and sent != SUMS.text(_made_sum(algorithm, body)):
        from .sample import SampleError
        raise SampleError("BadDigest", f"The {algorithm} you specified did not match the calculated checksum.")


def _md5(data: Any) -> bytes:
    return hashlib.md5(f"made-up zeros {len(data)}".encode() if isinstance(data, _Sparse) else data).digest()


def _kept(body: Any) -> Any:
    return body if isinstance(body, _Sparse) else bytes(body)


def _joined(bodies: list[Any]) -> Any:
    """Parts put together: a made-up size when any of them is one (their bytes are zeros too)."""
    if any(isinstance(b, _Sparse) for b in bodies):
        return _Sparse(sum(len(b) for b in bodies))
    return b"".join(bodies)

# Sample mode's one file under retention and a legal hold, in each made-up bucket with object lock on.
SAMPLE_HELD = "closed/2026-q3-ledger.csv"
SAMPLE_CHANGED = "reports/2026-12.csv"      # the one the Files card has an earlier version of
# Sample mode's one file with an ACL of its own that lets anyone read it, and the made-up bucket that holds it: one found
# in the account with ACLs still on and no Block Public Access of its own.
SAMPLE_OPEN = "index.html"
SAMPLE_OPEN_IN = "old-website-backup-2019"


@dataclass
class _SampleVersion:
    version_id: str
    body: bytes | None
    modified: datetime
    storage_class: str = "STANDARD"
    restore: dict[str, Any] | None = None       # as a listing's RestoreStatus
    copied: str = ""                            # HeadObject's ReplicationStatus; "" when S3 gives none
    part_sizes: tuple[int, ...] = ()            # when it was uploaded in parts
    owner: str = ""                             # the account that owns it, where ACLs are on; "": the bucket's own
    headers: dict[str, Any] = field(default_factory=dict)     # content headers and user metadata, in S3's names
    customer_key: bool = False                  # encrypted with its uploader's own key (SSE-C)
    lock: dict[str, Any] = field(default_factory=dict)        # retention and legal hold, in HeadObject's names
    tags: dict[str, str] = field(default_factory=dict)       # the file's tags, as GetObjectTagging gives them
    algorithm: str = "SHA256"                   # of the checksum S3 keeps; "" when it keeps none
    whole_sum: bool = False                     # uploaded in parts, with a checksum of the whole file all the same
    grants: list[dict[str, Any]] = field(default_factory=list)   # its own ACL's grants to others, as GetObjectAcl gives them

    def checksum(self) -> str:
        """The checksum S3 keeps: of the parts for an upload in parts (unless whole_sum), else of the whole file."""
        body, at, digests = self.body or b"", 0, []
        for size in () if self.whole_sum else self.part_sizes:
            digests.append(_made_sum(self.algorithm, body[at:at + size]))
            at += size
        if digests:
            return f"{SUMS.text(_made_sum(self.algorithm, b''.join(digests)))}-{len(digests)}"
        return SUMS.text(_made_sum(self.algorithm, body))

    def sums(self) -> dict[str, str]:
        """The checksum as S3's answers name it: its algorithm, and whether it is of the whole file or of its parts."""
        if not self.algorithm:
            return {}
        return {SUMS.field(self.algorithm): self.checksum(),
                "ChecksumType": "COMPOSITE" if self.part_sizes and not self.whole_sum else "FULL_OBJECT"}

    def etag(self) -> str:
        """As S3 writes it: the MD5 of the whole file, or of the parts' MD5s with their number (a version's handle)."""
        body, at, digests = self.body or b"", 0, []
        for size in self.part_sizes:
            digests.append(_md5(body[at:at + size]))
            at += size
        if digests:
            return f'"{hashlib.md5(b"".join(digests)).hexdigest()}-{len(digests)}"'
        return f'"{_md5(body).hex()}"'

    def listed(self) -> dict[str, Any]:
        return {"StorageClass": self.storage_class, **({"RestoreStatus": self.restore} if self.restore else {})}

    def head(self) -> dict[str, Any]:
        kept = {"ContentType": self.headers.get("ContentType", DEFAULT_CONTENT_TYPE),
                **{k: (dict(v) if k == "Metadata" else v) for k, v in self.headers.items() if k != "ContentType"}, **self.lock}
        if not self.restore:
            return {"StorageClass": self.storage_class, **kept}
        until = self.restore.get("RestoreExpiryDate")
        said = f'ongoing-request="false", expiry-date="{format_datetime(until, usegmt=True)}"' if until else 'ongoing-request="true"'
        return {"StorageClass": self.storage_class, "Restore": said, **kept}


SAMPLE_REGION = "us-east-1"   # where a made-up bucket is when the sample names no region for it


class SampleFiles:
    """Made-up files for sample mode (no AWS): the same calls as a FilesClient, answered from memory."""

    sample = True

    def __init__(self, buckets: list[str], now: datetime, many: dict[str, int] | None = None,
                 encryption: dict[str, dict[str, Any]] | None = None, copies: dict[str, str] | None = None,
                 lifecycle: dict[str, Any] | None = None, key_states: dict[str, Any] | None = None,
                 account: str = "111122223333", regions: dict[str, str] | None = None) -> None:
        """lifecycle: bucket -> its lifecycle configuration. copies: bucket -> "from" when a replication rule copies it, "to" when it holds the copies. encryption: bucket -> its default ({algorithm, kms_key}), which every made-up file has. many: bucket -> how many made-up files its logs/ folder holds (the sample's extra buckets; the Files page
        and tw-s3 files page through them as through a real folder). key_states: key as asked for -> what KMS says of it
        (as World.key_states), so S3 refuses reads and writes as it does when the bucket's key cannot be used."""
        self.now = now
        self.encryption = encryption or {}
        self.lifecycle = lifecycle or {}
        self.key_states = key_states if key_states is not None else {}
        self.account = account
        self.caller: Callable[[], str] = lambda: ""        # the ARN of whose sign-in calls: S3 keeps it with an upload in parts
        # bucket -> the region the made-up bucket is in; one not named here is in SAMPLE_REGION.
        self.regions = dict(regions or {})
        self.requester_pays: set[str] = set()      # the made-up buckets with Requester Pays on
        self.public_acls_let_in: set[str] = set()  # the made-up buckets whose Block Public Access does not ignore public ACLs
        self.acls_on: set[str] = set()             # the made-up buckets with ACLs on
        # Versioning by bucket, as GetBucketVersioning says it: "Enabled", "Suspended" or "" (never turned on). Every
        # made-up bucket starts with it on. While it is paused or off S3 writes and deletes as the version "null": a new
        # upload or delete marker takes the place of any version "null" of that file, for good (versions with an ID stay).
        self.versioning: dict[str, str] = {b: "Enabled" for b in buckets}
        # The made-up buckets with object lock on: their default retention as (mode, days), or None for no default.
        self.locks: dict[str, tuple[str, int] | None] = {}
        # The made-up buckets with MFA delete on: GetBucketVersioning says MFADelete Enabled, changing versioning or
        # deleting a version needs the MFA header, and no lifecycle configuration is allowed (as S3).
        self.mfa_delete: set[str] = set()
        self.files: dict[tuple[str, str], list[_SampleVersion]] = {}
        made = ["README.txt", "reports/2026-11.csv", "reports/2026-12.csv", "reports/archive/2025.csv",
                "images/logo.png", "notes/plan.md"]
        kinds = {".txt": "text/plain; charset=utf-8", ".csv": "text/csv", ".png": "image/png",
                 ".md": "text/markdown; charset=utf-8"}
        for b in buckets:
            for i, key in enumerate(made):
                body = f"made-up example file {key} in {b}\n".encode() * (i + 1)
                versions = [_SampleVersion(f"v{i}a", body, now - timedelta(days=30 + i))]
                if key == "notes/plan.md":
                    versions.append(_SampleVersion(f"v{i}b", body + b"edited\n", now - timedelta(days=2)))
                    versions.append(_SampleVersion(f"v{i}c", None, now - timedelta(days=1)))
                if key.startswith("reports/archive"):
                    versions[0].storage_class = "GLACIER_IR"
                for v in versions:
                    v.copied = {"from": SAMPLE_COPIED.get(key, "COMPLETED"), "to": "REPLICA"}.get((copies or {}).get(b, ""), "")
                    if v.body is not None:
                        v.headers = {"ContentType": kinds.get(Path(key).suffix, DEFAULT_CONTENT_TYPE)}
                        if key == "images/logo.png":
                            v.headers.update({"CacheControl": "public, max-age=3600",
                                              "Metadata": {"made-by": "example", "note": "first draft"}})
                            v.tags = {"project": "brand"}
                        elif key == "reports/2026-11.csv":
                            v.tags = {"project": "crm", "reviewed": ""}
                            v.headers.update({"ContentEncoding": "gzip", "Metadata": {"made-by": "example"}})
                self.files[(b, key)] = versions
        for b, n in (many or {}).items():
            if b in buckets:
                for j in range(n):
                    self.files[(b, f"logs/event-{j:04d}.json")] = [_SampleVersion(
                        f"l{j}", f'{{"made_up_event": {j}}}\n'.encode(), now - timedelta(minutes=10 * j))]
        self.buckets = set(buckets)
        self._n = 0
        # Unfinished uploads by ID: one left behind in every made-up bucket, 75 parts of 16 MB (sizes only, no bytes).
        self._started: dict[str, dict[str, Any]] = {f"made-up-upload-{b}": {
            "bucket": b, "key": "videos/launch.mp4", "started": now - timedelta(days=3), "bodies": {},
            "parts": {n: {"PartNumber": n, "Size": PART_SIZE, "ETag": f'"e{n}"', "LastModified": now - timedelta(days=3)}
                      for n in range(1, 76)}} for b in buckets}

    def _bucket(self, Bucket: str) -> None:
        if Bucket not in self.buckets:
            from .sample import SampleError
            raise SampleError("NoSuchBucket", f"no made-up bucket {Bucket}")

    def lock_on(self, Bucket: str, default: tuple[str, int] | None = None) -> None:
        """Sample mode: object lock is on in this made-up bucket, with its default retention as (mode, days), and one
        made-up file is under both retention and a legal hold, so files --object-lock has something to show. The other
        made-up files stay as they are, with no lock: written before it was turned on."""
        self._bucket(Bucket)
        self.locks[Bucket] = default
        mode, days = default or ("GOVERNANCE", 365)
        written = self.now - timedelta(days=20)
        self.files[(Bucket, SAMPLE_HELD)] = [_SampleVersion(
            "h0a", f"made-up example file {SAMPLE_HELD} in {Bucket}\n".encode(), written,
            headers={"ContentType": "text/csv"},
            lock={"ObjectLockMode": mode, "ObjectLockRetainUntilDate": written + timedelta(days=days),
                  "ObjectLockLegalHoldStatus": "ON"})]

    def lock_as(self, Bucket: str, made: dict[str, Any] | None) -> bool:
        """Sample mode: object lock as the sample's own made-up bucket has it (made: that bucket in the sample's
        world, or None). With object lock on there, lock_on with the bucket's default retention; True when it was."""
        if not (made or {}).get("lock_enabled"):
            return False
        kept = ((made["config"].get("object_lock") or {}).get("Rule") or {}).get("DefaultRetention") or {}
        days = kept.get("Days") or 365 * (kept.get("Years") or 0)
        self.lock_on(Bucket, (kept["Mode"], days) if kept.get("Mode") and days else None)
        return True

    def earlier_version(self, Bucket: str) -> None:
        """Sample mode: one made-up file of the Files card was changed once, so its versions have one to bring back."""
        self._bucket(Bucket)
        versions = self.files[(Bucket, SAMPLE_CHANGED)]
        now = versions[-1]
        versions.insert(0, _SampleVersion("c0a", b"made-up example file, as it was before\n", now.modified - timedelta(days=5),
                                          headers=dict(now.headers)))

    def open_file(self, Bucket: str) -> None:
        """Sample mode: one made-up file in this made-up bucket has an ACL of its own that lets anyone read it (as the
        canned ACL public-read), so files --acl has something to flag. Whether it counts is the bucket's own: ACLs on
        (acls_on), and a Block Public Access that does not ignore public ACLs (public_acls_let_in)."""
        self._bucket(Bucket)
        self.files[(Bucket, SAMPLE_OPEN)] = [_SampleVersion(
            "o0a", f"<!doctype html><title>made-up example page in {Bucket}</title>\n".encode(),
            self.now - timedelta(days=400), headers={"ContentType": "text/html; charset=utf-8"},
            grants=[{"Grantee": {"Type": "Group", "URI": "http://acs.amazonaws.com/groups/global/AllUsers"},
                     "Permission": "READ"}])]

    def head_bucket(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        return {"BucketRegion": self.region_of(Bucket)}

    def region_of(self, bucket: str) -> str:
        """The region the made-up bucket is in, as the sample made it."""
        return self.regions.get(bucket) or SAMPLE_REGION

    def get_bucket_encryption(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        enc = self.encryption.get(Bucket) or {}
        default = {k: v for k, v in (("SSEAlgorithm", enc.get("algorithm")), ("KMSMasterKeyID", enc.get("kms_key"))) if v}
        if not default:
            from .sample import SampleError
            raise SampleError("ServerSideEncryptionConfigurationNotFoundError", "the made-up bucket sets no default encryption")
        return {"ServerSideEncryptionConfiguration": {"Rules": [{"ApplyServerSideEncryptionByDefault": default,
                **({"BucketKeyEnabled": True} if str(enc.get("algorithm", "")).startswith("aws:kms") else {})}]}}

    def _key_refused(self, Bucket: str, head: bool = False) -> None:
        """As S3: a file read, write or copy needs the bucket's KMS key, which may be off, going or another account's."""
        code = KEYS.standin_key_code(self.encryption.get(Bucket), self.key_states, self.account)
        if code:
            from .sample import SampleError
            if head and code == "AccessDenied":
                raise SampleError("403", "Forbidden")
            if head:
                raise SampleError("400", "Bad Request")
            if code == "AccessDenied":
                raise SampleError(code, "the made-up sign-in is not authorized to perform: kms:Decrypt")
            raise SampleError(code, "the made-up bucket's KMS key cannot be used")

    def get_bucket_versioning(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        status = self.versioning.get(Bucket, "Enabled")
        return {**({"Status": status} if status else {}),
                **({"MFADelete": "Enabled"} if Bucket in self.mfa_delete else {})}

    def put_bucket_versioning(self, Bucket: str, VersioningConfiguration: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """As S3: on or paused; once on, it can never be off (never turned on) again. With MFA delete on, changing
        versioning needs the MFA header; MFA delete cannot be turned on while a lifecycle configuration is there."""
        from .sample import SampleError
        self._bucket(Bucket)
        status = VersioningConfiguration.get("Status")
        if status not in ("Enabled", "Suspended"):
            raise SampleError("MalformedXML", "the made-up versioning status is not Enabled or Suspended")
        if status == "Suspended" and Bucket in self.locks:
            raise SampleError("InvalidBucketState", "An Object Lock configuration is present on this bucket, so the versioning "
                              "state cannot be changed.")
        mfa = VersioningConfiguration.get("MFADelete")
        if mfa not in (None, "Enabled", "Disabled"):
            raise SampleError("MalformedXML", "the made-up MFA delete status is not Enabled or Disabled")
        old = self.versioning.get(Bucket, "Enabled")
        mfa_on = Bucket in self.mfa_delete
        changes_status = status != old
        changes_mfa = mfa is not None and (mfa == "Enabled") != mfa_on
        if (mfa_on and (changes_status or changes_mfa)) or (mfa == "Enabled" and not mfa_on) or (mfa == "Disabled" and mfa_on):
            if not kw.get("MFA"):
                raise SampleError("InvalidRequest", "The request is missing an MFA header, or the MFA header is invalid.")
        if mfa == "Enabled":
            if (self.lifecycle.get(Bucket) or {}).get("Rules"):
                raise SampleError("InvalidBucketState",
                                  "Mfa Authentication is not supported on a bucket with lifecycle configuration. "
                                  "Delete lifecycle configuration before enabling Mfa Authentication.")
            self.mfa_delete.add(Bucket)
        elif mfa == "Disabled":
            self.mfa_delete.discard(Bucket)
        self.versioning[Bucket] = status
        return {}

    def _id_said(self, Bucket: str, v: _SampleVersion) -> dict[str, str]:
        """HeadObject's and GetObject's VersionId: none in a bucket that never had versioning."""
        return {"VersionId": v.version_id} if self.versioning.get(Bucket, "Enabled") else {}

    def _versioned(self, Bucket: str) -> bool:
        return self.versioning.get(Bucket, "Enabled") == "Enabled"

    def _add(self, Bucket: str, Key: str, v: _SampleVersion) -> dict[str, Any]:
        """A new newest version or delete marker, as S3 writes it: with an ID of its own while versioning is on; else as the
        version "null", which takes the place of the one there was. S3 names it only while versioning is paused."""
        versions = self.files.setdefault((Bucket, Key), [])
        if self._versioned(Bucket):
            versions.append(v)
            return {"VersionId": v.version_id}
        v.version_id = "null"
        versions[:] = [x for x in versions if x.version_id != "null"] + [v]
        return {"VersionId": "null"} if self.versioning.get(Bucket) == "Suspended" else {}

    def get_bucket_request_payment(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        return {"Payer": "Requester" if Bucket in self.requester_pays else "BucketOwner"}

    def get_bucket_ownership_controls(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        return {"OwnershipControls": {"Rules": [
            {"ObjectOwnership": "ObjectWriter" if Bucket in self.acls_on else "BucketOwnerEnforced"}]}}

    def get_bucket_acl(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        return {"Owner": {"ID": SAMPLE_OWNER}, "Grants": []}

    def _owner(self, Bucket: str, v: _SampleVersion) -> str:
        """As S3: with ACLs off every file is the bucket's own account's, whoever uploaded it."""
        return v.owner if v.owner and Bucket in self.acls_on else SAMPLE_OWNER

    def _opened(self, Bucket: str, Key: str, VersionId: str = "") -> _SampleVersion:
        """The version, when the bucket's own account may open it: another account's file is refused."""
        v = self._latest(Bucket, Key, VersionId)
        if self._owner(Bucket, v) != SAMPLE_OWNER:
            from .sample import SampleError
            raise SampleError("AccessDenied", "the made-up file is another account's")
        return v

    def get_bucket_lifecycle_configuration(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        return self.lifecycle.get(Bucket) or {"Rules": []}

    def _latest(self, Bucket: str, Key: str, VersionId: str = "") -> _SampleVersion:
        from .sample import SampleError
        self._bucket(Bucket)
        self._name_fits(Key)
        versions = self.files.get((Bucket, Key)) or []
        v = next((x for x in versions if x.version_id == VersionId), None) if VersionId else (versions[-1] if versions else None)
        if v is not None and v.body is None and VersionId:      # as S3: a delete marker named by its ID cannot be read
            raise SampleError("MethodNotAllowed", "the made-up version is a delete marker")
        if v is None or v.body is None:
            raise SampleError("NoSuchKey", "no such made-up file")
        return v

    @staticmethod
    def _group(keys: list[str], prefix: str, delimiter: str = "/") -> tuple[list[str], set[str]]:
        """(entries, folder entries) in S3's order (by name, folders among the files), for any delimiter S3 takes:
        a multi-letter string, a letter or none (flat). A key whose name ends in the delimiter may still be a file
        (when the delimiter does not occur after the prefix), so folders are kept as their own set."""
        if not delimiter:
            return sorted(keys), set()
        folders: set[str] = set()
        files: set[str] = set()
        for k in keys:
            rest = k[len(prefix):]
            at = rest.find(delimiter)
            if at >= 0:
                folders.add(prefix + rest[:at] + delimiter)
            else:
                files.add(k)
        return sorted(folders | files), folders

    @staticmethod
    def _entries(keys: list[str], prefix: str, delimiter: str = "/") -> list[str]:
        """The entries of a listing: folders and files."""
        return SampleFiles._group(keys, prefix, delimiter)[0]

    def list_objects_v2(self, Bucket: str, Prefix: str = "", Delimiter: str = "", MaxKeys: int = 1000,
                        ContinuationToken: str = "", **kw: Any) -> dict[str, Any]:
        """As S3: at most MaxKeys folders and files together, and a token for the rest."""
        self._bucket(Bucket)
        self._name_fits(Prefix)
        keys = sorted(k for (b, k), v in self.files.items() if b == Bucket and k.startswith(Prefix) and v[-1].body is not None)
        entries, folders = self._group(keys, Prefix, Delimiter)
        if ContinuationToken:
            if not ContinuationToken.startswith("made-up-next:"):
                from .sample import SampleError
                raise SampleError("InvalidArgument", "The continuation token provided is incorrect")
            after = ContinuationToken[len("made-up-next:"):]
            entries = [e for e in entries if e > after]
        page, more = entries[:max(1, int(MaxKeys))], entries[max(1, int(MaxKeys)):]
        out: dict[str, Any] = {
            "CommonPrefixes": [{"Prefix": p} for p in page if p in folders], "IsTruncated": bool(more),
            "KeyCount": len(page),
            "Contents": [{"Key": k, "Size": len(self.files[(Bucket, k)][-1].body or b""),
                          **self.files[(Bucket, k)][-1].listed(),
                          **({"Owner": {"ID": self._owner(Bucket, self.files[(Bucket, k)][-1])}} if kw.get("FetchOwner") else {}),
                          "LastModified": self.files[(Bucket, k)][-1].modified} for k in page
                         if k not in folders]}
        if more:
            out["NextContinuationToken"] = "made-up-next:" + page[-1]
        return out

    def list_object_versions(self, Bucket: str, Prefix: str = "", Delimiter: str = "", MaxKeys: int = 1000,
                             KeyMarker: str = "", VersionIdMarker: str = "", **kw: Any) -> dict[str, Any]:
        """As S3: at most MaxKeys folders, versions and delete markers, and where the rest starts: NextKeyMarker, with
        NextVersionIdMarker after a version, as one file's versions may go on over many pages."""
        from .sample import SampleError
        if VersionIdMarker and not KeyMarker:
            raise SampleError("InvalidArgument", "A version-id marker cannot be specified without a key marker.")
        self._bucket(Bucket)
        self._name_fits(Prefix)
        keys = sorted(k for (b, k) in self.files if b == Bucket and k.startswith(Prefix))
        grouped_entries, folder_entries = self._group(keys, Prefix, Delimiter)
        entries = [e for e in grouped_entries if not KeyMarker or e > KeyMarker or (VersionIdMarker and e == KeyMarker)]
        room, truncated, last = max(1, int(MaxKeys)), False, ("", "")
        folders, versions, markers = [], [], []
        for k in entries:
            if not room:
                truncated = True
                break
            if k in folder_entries:             # a folder counts as one
                folders.append(k)
                room, last = room - 1, (k, "")
                continue
            vs = self.files[(Bucket, k)]
            end = len(vs)
            if VersionIdMarker and k == KeyMarker:
                end = next((i for i, v in enumerate(vs) if v.version_id == VersionIdMarker), -1)
                if end < 0:
                    raise SampleError("InvalidArgument", "Invalid version id specified")
            start = max(0, end - room)
            for i in range(end - 1, start - 1, -1):      # as S3: a file's newest version first
                v = vs[i]
                entry = {"Key": k, "VersionId": v.version_id, "IsLatest": i == len(vs) - 1, "LastModified": v.modified}
                if v.body is None:
                    markers.append(entry)
                else:
                    versions.append({**entry, "Size": len(v.body), **v.listed(), "Owner": {"ID": self._owner(Bucket, v)}})
                last = (k, v.version_id)
            room -= end - start
            if start:
                truncated = True
                break
        out: dict[str, Any] = {"CommonPrefixes": [{"Prefix": p} for p in folders], "Versions": versions,
                               "DeleteMarkers": markers, "IsTruncated": truncated}
        if truncated:
            out["NextKeyMarker"] = last[0]
            if last[1]:
                out["NextVersionIdMarker"] = last[1]
        return out

    @staticmethod
    def _key_needed(v: _SampleVersion, kw: dict[str, Any], prefix: str = "") -> None:
        """As S3, for a file encrypted with its uploader's key sent without it: HeadObject a bare 400 (no body, so no
        reason), a read or copy InvalidRequest with S3's own words."""
        if not v.customer_key or kw.get(prefix + "SSECustomerAlgorithm"):
            return
        from .sample import SampleError
        if prefix == "head":
            raise SampleError("400", "Bad Request")
        raise SampleError("InvalidRequest", SSE_C_SAID)

    def head_object(self, Bucket: str, Key: str, VersionId: str = "", **kw: Any) -> dict[str, Any]:
        v = self._opened(Bucket, Key, VersionId)
        if kw.get("ChecksumMode") == "ENABLED":     # only the checksum needs the KMS key; a HEAD's refusal has no words
            self._key_refused(Bucket, head=True)
        if v.customer_key and not kw.get("SSECustomerAlgorithm"):
            self._key_needed(v, kw, "head")
        default = self.encryption.get(Bucket) or {}
        key = {"SSEKMSKeyId": default["kms_key"], "BucketKeyEnabled": True} if default.get("kms_key") else {}
        sizes, number = v.part_sizes or (len(v.body or b""),), int(kw.get("PartNumber") or 0)
        part = {"PartsCount": len(sizes)} if number and v.part_sizes else {}
        return {"ContentLength": sizes[number - 1] if number else sum(sizes), **part,
                **self._id_said(Bucket, v), "LastModified": v.modified, "ETag": v.etag(), **v.head(),
                **(v.sums() if kw.get("ChecksumMode") == "ENABLED" and not number else {}),
                **({"ReplicationStatus": v.copied} if v.copied else {}),
                **({"SSECustomerAlgorithm": "AES256"} if v.customer_key else
                   {"ServerSideEncryption": default.get("algorithm") or "AES256", **key})}

    def get_object_tagging(self, Bucket: str, Key: str, VersionId: str = "", **kw: Any) -> dict[str, Any]:
        v = self._opened(Bucket, Key, VersionId)
        return {"TagSet": [{"Key": k, "Value": value} for k, value in v.tags.items()]}

    def get_object_acl(self, Bucket: str, Key: str, VersionId: str = "", **kw: Any) -> dict[str, Any]:
        """As S3: the bucket's account may not read the ACL of another account's file."""
        v = self._opened(Bucket, Key, VersionId)
        mine = {"Grantee": {"Type": "CanonicalUser", "ID": SAMPLE_OWNER}, "Permission": "FULL_CONTROL"}
        return {"Owner": {"ID": SAMPLE_OWNER}, "Grants": [mine, *(v.grants if Bucket in self.acls_on else [])]}

    def put_object_acl(self, Bucket: str, Key: str, VersionId: str = "", ACL: str = "",
                       AccessControlPolicy: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        """For the made-up files only (no tw-s3 command changes an ACL): a canned ACL, or the grants as given."""
        v = self._opened(Bucket, Key, VersionId)
        groups = "http://acs.amazonaws.com/groups/global/"
        canned = {"private": [], "public-read": [(groups + "AllUsers", "READ")],
                  "authenticated-read": [(groups + "AuthenticatedUsers", "READ")]}
        headers = {"GrantRead": "READ", "GrantReadACP": "READ_ACP", "GrantWriteACP": "WRITE_ACP", "GrantFullControl": "FULL_CONTROL"}
        if AccessControlPolicy is not None:
            v.grants = [g for g in AccessControlPolicy.get("Grants") or [] if (g.get("Grantee") or {}).get("ID") != SAMPLE_OWNER]
        elif any(h in kw for h in headers):      # as the request's grant headers: id="..." or uri="...", commas between
            v.grants = []
            for header, permission in headers.items():
                for said in filter(None, (s.strip() for s in str(kw.get(header) or "").split(","))):
                    kind, _, value = said.partition("=")
                    grantee = ({"Type": "Group", "URI": value.strip('"')} if kind.strip().lower() == "uri" else
                               {"Type": "CanonicalUser", "ID": value.strip('"')})
                    v.grants.append({"Grantee": grantee, "Permission": permission})
        else:       # a canned ACL the made-up files do not know is a mistake in the caller: a KeyError
            v.grants = [{"Grantee": {"Type": "Group", "URI": uri}, "Permission": p} for uri, p in canned[ACL]]
        return {}

    def get_public_access_block(self, Bucket: str, **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        on = Bucket not in self.public_acls_let_in
        return {"PublicAccessBlockConfiguration": {"BlockPublicAcls": on, "IgnorePublicAcls": on, "BlockPublicPolicy": on,
                                                   "RestrictPublicBuckets": on}}

    def put_object_tagging(self, Bucket: str, Key: str, VersionId: str = "", Tagging: dict[str, Any] | None = None,
                           **kw: Any) -> dict[str, Any]:
        v = self._opened(Bucket, Key, VersionId)
        v.tags = _object_tags_set((Tagging or {}).get("TagSet", []))
        return {**self._id_said(Bucket, v)}

    def delete_object_tagging(self, Bucket: str, Key: str, VersionId: str = "", **kw: Any) -> dict[str, Any]:
        v = self._opened(Bucket, Key, VersionId)
        v.tags = {}
        return {**self._id_said(Bucket, v)}

    def get_object(self, Bucket: str, Key: str, VersionId: str = "", **kw: Any) -> dict[str, Any]:
        import io
        from .sample import SampleError
        v = self._opened(Bucket, Key, VersionId)
        self._key_refused(Bucket)
        self._key_needed(v, kw)
        if (ARCH.of_head(v.head()) or {"state": ARCH.RESTORED})["state"] != ARCH.RESTORED:
            raise SampleError("InvalidObjectState", "the made-up file is archived")
        body, etag = v.body or b"", v.etag()
        if kw.get("IfMatch") and kw["IfMatch"] != etag:
            raise SampleError("PreconditionFailed", "the made-up file changed")
        answer: dict[str, Any] = {**self._id_said(Bucket, v), "ETag": etag}
        if kw.get("Range"):
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", str(kw["Range"]).strip())
            if not m or (not m.group(1) and not m.group(2)):
                raise SampleError("InvalidArgument", "the made-up byte range cannot be read")
            if not m.group(1):
                first, last = max(0, len(body) - int(m.group(2))), len(body) - 1
            else:
                first = int(m.group(1))
                last = min(int(m.group(2)), len(body) - 1) if m.group(2) else len(body) - 1
            if first >= max(len(body), 1) or first > last:
                raise SampleError("InvalidRange", "the made-up byte range is past the end of the file")
            part = body[first:last + 1]
            return {**answer, "Body": io.BytesIO(bytes(len(part)) if isinstance(part, _Sparse) else part), "ContentLength": len(part),
                    "ContentRange": f"bytes {first}-{last}/{len(body)}"}
        return {**answer, "Body": io.BytesIO(bytes(len(body)) if isinstance(body, _Sparse) else body), "ContentLength": len(body),
                **v.sums()}

    def _new_version(self) -> str:
        self._n += 1
        return f"new{self._n}"

    # S3's own size limits, which the stand-in keeps as S3 does (a test may lower them, as for the tool's own).
    PUT_LIMIT = 5 * 1024 ** 3           # one PutObject
    COPY_LIMIT = 5 * 1024 ** 3          # one CopyObject's source
    PART_FLOOR = 5 * 1024 ** 2          # every part but the last
    PART_CEILING = 5 * 1024 ** 3        # one part
    PART_COUNT = 10_000                 # parts of one upload
    OBJECT_LIMIT = 10_000 * 5 * 1024 ** 3   # one file, however it is written: 48.8 TB (5 TB before Dec 2025)

    @staticmethod
    def _name_fits(name: str) -> None:
        """As S3: a file's name, or the start of one, is at most 1,024 UTF-8 bytes."""
        if len(name.encode("utf-8", "surrogatepass")) > KEY_MAX_BYTES:
            from .sample import SampleError
            raise SampleError("KeyTooLongError", "Your key is too long")

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict[str, Any]:
        from .sample import SampleError
        self._bucket(Bucket)
        self._name_fits(Key)
        self._key_refused(Bucket)
        if len(Body) > self.PUT_LIMIT:
            raise SampleError("EntityTooLarge", "Your proposed upload exceeds the maximum allowed size")
        self._only_if_none(Bucket, Key, kw)
        kw = dict(kw)
        kw.pop("IfNoneMatch", None)
        tags = _object_tags_header(kw.pop("Tagging", ""))
        _sum_arrives(_sum_asked(kw), Body, kw)
        return self._store(Bucket, Key, Body, tags=tags, **kw)

    def _only_if_none(self, Bucket: str, Key: str, kw: dict[str, Any]) -> None:
        """As S3: a write that asks If-None-Match: * is refused when a file of that name is there."""
        if kw.get("IfNoneMatch") != "*":
            return
        from .sample import SampleError
        try:
            self.head_object(Bucket=Bucket, Key=Key)
        except SampleError as e:
            if error_code(e) in ("404", "NoSuchKey", "NotFound"):
                return
        raise SampleError("PreconditionFailed", "At least one of the pre-conditions you specified did not hold")

    def _store(self, Bucket: str, Key: str, Body: Any, *, tags: dict[str, str] | None = None,
               **kw: Any) -> dict[str, Any]:
        self._bucket(Bucket)
        v = _SampleVersion(self._new_version(), _kept(Body), self.now, kw.get("StorageClass") or "STANDARD",
                           headers=_sample_headers(kw), customer_key=bool(kw.get("SSECustomerAlgorithm")),
                           lock=self._new_lock(Bucket, kw), tags=dict(tags or {}), algorithm=_sum_asked(kw))
        return {**self._add(Bucket, Key, v), **v.sums()}

    def _new_lock(self, Bucket: str, kw: dict[str, Any]) -> dict[str, Any]:
        """As S3: what the request asks for, else the bucket's default retention from now. A copy never brings the
        source's retention or hold along."""
        asked = {k: kw[k] for k in ("ObjectLockMode", "ObjectLockRetainUntilDate", "ObjectLockLegalHoldStatus") if kw.get(k)}
        if asked:
            self._lockable(Bucket)
        if (default := self.locks.get(Bucket)) and "ObjectLockMode" not in asked:
            asked.update(ObjectLockMode=default[0], ObjectLockRetainUntilDate=self.now + timedelta(days=default[1]))
        return asked

    def _lockable(self, Bucket: str) -> None:
        if Bucket not in self.locks:
            from .sample import SampleError
            raise SampleError("InvalidRequest", "Bucket is missing Object Lock Configuration")

    def put_object_legal_hold(self, Bucket: str, Key: str, LegalHold: dict[str, str], VersionId: str = "", **kw: Any) -> dict[str, Any]:
        """As S3: on or off, on one version, with or without retention. No command of the tool calls this."""
        v = self._opened(Bucket, Key, VersionId)
        self._lockable(Bucket)
        if LegalHold.get("Status") not in ("ON", "OFF"):
            from .sample import SampleError
            raise SampleError("MalformedXML", "the made-up legal hold is not ON or OFF")
        v.lock["ObjectLockLegalHoldStatus"] = LegalHold["Status"]
        return {}

    def _part_number(self, number: Any) -> int:
        from .sample import SampleError
        if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= self.PART_COUNT:
            raise SampleError("InvalidArgument", f"Part number must be an integer between 1 and {self.PART_COUNT}, inclusive")
        return number

    def _upload(self, UploadId: str) -> dict[str, Any]:
        if UploadId not in self._started:
            from .sample import SampleError
            raise SampleError("NoSuchUpload", "no such made-up upload")
        return self._started[UploadId]

    def create_multipart_upload(self, Bucket: str, Key: str, **kw: Any) -> dict[str, Any]:
        """As S3: only the CRC ones can be of the whole file when it comes in parts, and CRC64NVME always is."""
        self._bucket(Bucket)
        self._name_fits(Key)
        if _header_bytes(kw) + len(str(kw.get("Tagging") or "")) > S3_HEADER_LIMIT:
            from .sample import SampleError
            raise SampleError("RequestHeaderSectionTooLarge", "Your request header section exceeds the maximum allowed size")
        self._key_refused(Bucket)
        algorithm = _sum_asked(kw)
        kind = kw.get("ChecksumType") or ("FULL_OBJECT" if algorithm == "CRC64NVME" else "COMPOSITE")
        if (kind == "FULL_OBJECT" and algorithm not in SUMS.WHOLE_CRCS) or (kind == "COMPOSITE" and algorithm == "CRC64NVME"):
            from .sample import SampleError
            raise SampleError("InvalidRequest", f"The {kind} checksum type cannot be used with the {algorithm} checksum algorithm.")
        tags = _object_tags_header(kw.get("Tagging", ""))
        upload = "made-up-" + self._new_version()
        self._started[upload] = {"bucket": Bucket, "key": Key, "started": self.now, "parts": {}, "bodies": {}, "by": self.caller(),
                                 "headers": _sample_headers(kw), "tags": tags,
                                 "storage_class": kw.get("StorageClass") or "STANDARD",
                                 "algorithm": algorithm, "whole_sum": kind == "FULL_OBJECT"}
        return {"UploadId": upload}

    def upload_part(self, UploadId: str, PartNumber: int, Body: bytes, **kw: Any) -> dict[str, Any]:
        from .sample import SampleError
        started = self._upload(UploadId)
        self._key_refused(started["bucket"])
        self._part_number(PartNumber)
        if len(Body) > self.PART_CEILING:
            raise SampleError("EntityTooLarge", "Your proposed upload exceeds the maximum allowed size")
        algorithm = started.get("algorithm", "SHA256")
        _sum_arrives(algorithm, Body, kw)
        return self._take_part(started, algorithm, PartNumber, _kept(Body))

    def _take_part(self, started: dict[str, Any], algorithm: str, number: int, body: Any) -> dict[str, Any]:
        part = {"ETag": f'"e{number}"', **({SUMS.field(algorithm): SUMS.text(_made_sum(algorithm, body))} if algorithm else {})}
        started["bodies"][number] = body
        started["parts"][number] = {"PartNumber": number, "Size": len(body), **part, "LastModified": self.now}
        return part

    def complete_multipart_upload(self, Bucket: str, Key: str, UploadId: str, MultipartUpload: dict[str, Any],
                                  **kw: Any) -> dict[str, Any]:
        from .sample import SampleError
        started = self._upload(UploadId)
        self._key_refused(Bucket)
        numbers = [p["PartNumber"] for p in MultipartUpload["Parts"]]
        if not numbers or len(numbers) > self.PART_COUNT or numbers != sorted(set(numbers)):
            raise SampleError("InvalidPartOrder", "The list of parts was not in ascending order")
        if any(n not in started["bodies"] for n in numbers):
            raise SampleError("InvalidPart", "One or more of the specified parts could not be found")
        a_sum = SUMS.field(started.get("algorithm", "SHA256"))
        if any(p.get(a_sum) and p[a_sum] != started["parts"][p["PartNumber"]].get(a_sum) for p in MultipartUpload["Parts"]):
            raise SampleError("InvalidPart", "The checksum of one or more of the specified parts did not match the part's checksum")
        bodies = [started["bodies"][n] for n in numbers]
        # A test that makes the tool's parts a few bytes lowers this with them; with S3's sizes it is PART_FLOOR.
        floor = min(self.PART_FLOOR, PART_MIN, PART_SIZE, COPY_PART_SIZE)
        if any(len(b) < floor for b in bodies[:-1]):
            raise SampleError("EntityTooSmall", "Your proposed upload is smaller than the minimum allowed object size")
        if sum(len(b) for b in bodies) > self.OBJECT_LIMIT:
            raise SampleError("EntityTooLarge", "Your proposed upload exceeds the maximum allowed object size")
        self._only_if_none(Bucket, Key, kw)
        del self._started[UploadId]
        answer = self._store(Bucket, Key, _joined(bodies), tags=started.get("tags"),
                                 StorageClass=started.get("storage_class") or "STANDARD",
                                 ChecksumAlgorithm=started.get("algorithm", "SHA256"), **(started.get("headers") or {}))
        made = self.files[(Bucket, Key)][-1]
        made.part_sizes, made.whole_sum = tuple(map(len, bodies)), bool(started.get("whole_sum"))
        return {**answer, **made.sums()}

    def abort_multipart_upload(self, UploadId: str, **kw: Any) -> dict[str, Any]:
        self._upload(UploadId)
        del self._started[UploadId]
        return {}

    def list_multipart_uploads(self, Bucket: str, Prefix: str = "", **kw: Any) -> dict[str, Any]:
        """All on one page: sample mode never has more than a few."""
        self._bucket(Bucket)
        return {"IsTruncated": False, "Uploads": [
            {"Key": u["key"], "UploadId": i, "Initiated": u["started"], "StorageClass": u.get("storage_class", "STANDARD"),
             "ChecksumAlgorithm": u.get("algorithm", "SHA256")}
            for i, u in sorted(self._started.items(), key=lambda x: (x[1]["key"], x[1]["started"]))
            if u["bucket"] == Bucket and u["key"].startswith(Prefix)]}

    def list_parts(self, UploadId: str, **kw: Any) -> dict[str, Any]:
        started = self._upload(UploadId)
        return {"IsTruncated": False, "Parts": [p for _, p in sorted(started["parts"].items())],
                "Initiator": {"ID": started.get("by", "")}}

    def _mfa_needed(self, Bucket: str, kw: dict[str, Any]) -> bool:
        """As S3: a delete that permanently removes a version on an MFA delete bucket needs the MFA header."""
        from .sample import SampleError
        if Bucket not in self.mfa_delete or kw.get("MFA"):
            return False
        raise SampleError("InvalidRequest", "The request is missing an MFA header, or the MFA header is invalid.")

    def delete_object(self, Bucket: str, Key: str, **kw: Any) -> dict[str, Any]:
        if "VersionId" in kw:
            if Bucket in self.mfa_delete and not kw.get("MFA"):
                from .sample import SampleError
                raise SampleError("InvalidRequest", "The request is missing an MFA header, or the MFA header is invalid.")
            if Bucket in self.mfa_delete:      # with MFA: the named version goes, as S3 does
                versions = self.files.get((Bucket, Key), [])
                index = next((i for i, v in enumerate(versions) if v.version_id == kw["VersionId"]), None)
                if index is None:
                    return {"VersionId": kw["VersionId"]}
                gone = versions.pop(index)
                if not versions:
                    self.files.pop((Bucket, Key), None)
                return {"VersionId": gone.version_id, **({"DeleteMarker": True} if gone.body is None else {})}
            raise AssertionError("files never delete a version")
        self._name_fits(Key)
        self._bucket(Bucket)       # as S3: a file that is not there, or deleted already, gets a marker all the same
        status = self.versioning.get(Bucket, "Enabled")
        if Bucket in self.mfa_delete and status != "Enabled" and any(v.version_id == "null" for v in self.files.get((Bucket, Key), [])):
            self._mfa_needed(Bucket, kw)
        if not status:     # never turned on: the file itself goes, for good
            self._mfa_needed(Bucket, kw)
            self.files.pop((Bucket, Key), None)
            return {}
        return {**self._add(Bucket, Key, _SampleVersion(self._new_version(), None, self.now)), "DeleteMarker": True}

    def delete_objects(self, Bucket: str, Delete: dict[str, Any], **kw: Any) -> dict[str, Any]:
        if len(Delete["Objects"]) > 1000:
            from .sample import SampleError
            raise SampleError("MalformedXML", "The XML you provided was not well-formed or did not validate against our published schema")
        if any("VersionId" in o for o in Delete["Objects"]):
            if Bucket in self.mfa_delete and not kw.get("MFA"):
                from .sample import SampleError
                raise SampleError("InvalidRequest", "The request is missing an MFA header, or the MFA header is invalid.")
            if Bucket in self.mfa_delete:
                deleted = []
                for o in Delete["Objects"]:
                    answer = self.delete_object(Bucket, o["Key"], VersionId=o["VersionId"], **({"MFA": kw["MFA"]} if kw.get("MFA") else {}))
                    deleted.append({"Key": o["Key"], "VersionId": o["VersionId"],
                                    **({"DeleteMarker": True} if answer.get("DeleteMarker") else {})})
                return {"Deleted": deleted}
            raise AssertionError("files never delete a version")
        if Bucket in self.mfa_delete and not kw.get("MFA") and self.versioning.get(Bucket, "Enabled") != "Enabled":
            for o in Delete["Objects"]:
                if any(v.version_id == "null" for v in self.files.get((Bucket, o["Key"]), [])):
                    self._mfa_needed(Bucket, kw)
        deleted = []
        for o in Delete["Objects"]:
            answer = self.delete_object(Bucket, o["Key"], **({"MFA": kw["MFA"]} if kw.get("MFA") else {}))
            deleted.append({"Key": o["Key"], **({"DeleteMarker": True} if answer.get("DeleteMarker") else {}),
                            **({"DeleteMarkerVersionId": answer["VersionId"]} if answer.get("VersionId") else {})})
        return {"Deleted": deleted}

    def upload_part_copy(self, Bucket: str, Key: str, UploadId: str, PartNumber: int, CopySource: dict[str, str],
                         CopySourceRange: str, **kw: Any) -> dict[str, Any]:
        from .sample import SampleError
        started = self._upload(UploadId)
        self._key_refused(started["bucket"])
        self._key_refused(CopySource["Bucket"])
        v = self._opened(CopySource["Bucket"], CopySource["Key"], CopySource.get("VersionId", ""))
        self._key_needed(v, kw, "CopySource")
        if kw.get("CopySourceIfMatch") and kw["CopySourceIfMatch"] != v.etag():
            from .sample import SampleError
            raise SampleError("PreconditionFailed", "the made-up file changed")
        self._part_number(PartNumber)
        m = re.fullmatch(r"bytes=(\d+)-(\d+)", str(CopySourceRange))
        body = v.body or b""
        if not m or int(m.group(1)) > int(m.group(2)) or int(m.group(2)) >= max(len(body), 1):
            from .sample import SampleError
            raise SampleError("InvalidArgument", "the made-up byte range cannot be read")
        if int(m.group(2)) - int(m.group(1)) + 1 > self.PART_CEILING:
            raise SampleError("InvalidArgument", "The specified copy range is larger than the maximum allowable part size")
        part = body[int(m.group(1)):int(m.group(2)) + 1]
        return {"CopyPartResult": {**self._take_part(started, started.get("algorithm", "SHA256"), PartNumber, part),
                                   "LastModified": self.now}}

    def copy_object(self, Bucket: str, Key: str, CopySource: dict[str, str], **kw: Any) -> dict[str, Any]:
        """As S3: the copy keeps its source's checksum algorithm (CRC64NVME where that has none), worked out over the whole
        file, also when the source's was of its parts."""
        from .sample import SampleError
        _ascii_metadata(kw.get("Metadata"))      # boto3 checks it before sending, whatever MetadataDirective says
        self._key_refused(Bucket)
        self._key_refused(CopySource["Bucket"])
        v = self._opened(CopySource["Bucket"], CopySource["Key"], CopySource.get("VersionId", ""))
        self._key_needed(v, kw, "CopySource")
        if len(v.body or b"") > self.COPY_LIMIT:
            raise SampleError("InvalidRequest", "The specified copy source is larger than the maximum allowable size for a copy "
                         f"source: {self.COPY_LIMIT}")
        if kw.get("MetadataDirective") == "REPLACE":
            headers = _sample_headers(kw)
        else:
            headers = {k: (dict(w) if k == "Metadata" else w) for k, w in v.head().items()
                       if k in COPIED_HEADERS}
        if kw.get("TaggingDirective") == "REPLACE":
            tagging = kw.get("Tagging", "")
        else:
            tagging = urlencode(list(v.tags.items()), quote_via=quote) if v.tags else ""
        answer = self.put_object(Bucket, Key, v.body or b"", StorageClass=kw.get("StorageClass") or "STANDARD", Tagging=tagging,
                                 ChecksumAlgorithm=kw.get("ChecksumAlgorithm") or v.algorithm or "CRC64NVME", **headers)
        made = self.files[(Bucket, Key)][-1]
        return {**answer, "CopyObjectResult": {"ETag": made.etag(), "LastModified": made.modified, **made.sums()}}

    def presigned_get(self, bucket: str, key: str, seconds: int, owner: str, version_id: str = "",
                      attachment: str = "") -> str:
        # As a real link: the bucket's region is in the address, but for SAMPLE_REGION, whose address has none.
        there = self.region_of(bucket)
        host = "s3" if there == SAMPLE_REGION else f"s3.{there}"
        return f"https://{bucket}.{host}.amazonaws.com/{quote(key)}?example-link-made-up&expires={seconds}" + (
            f"&versionId={quote(version_id, safe='')}" if version_id else "")


class _SampleKms:
    """KMS as sample mode answers it for file commands: describe_key from the made-up key states."""

    def __init__(self, files: SampleFiles) -> None:
        self.files = files

    def describe_key(self, KeyId: str, **kw: Any) -> dict[str, Any]:
        from .sample import SampleError
        state = KEYS.standin_state(self.files.key_states, str(KeyId)) or {}
        if isinstance(state, str):
            raise SampleError(state)
        key_region, owner = KEYS.parts(str(KeyId))
        if owner and owner != self.files.account and not state:
            raise SampleError("AccessDeniedException", "the made-up key is another account's")
        if str(KeyId).startswith("arn:aws:kms:") and ":key/" in str(KeyId):
            arn = str(KeyId)
        else:
            region = key_region or "us-east-1"
            arn = KEYS.standin_arn(region, self.files.account)
        kstate = state.get("KeyState", "Enabled") if isinstance(state, dict) else "Enabled"
        return {"KeyMetadata": {"KeyId": arn.rsplit("/", 1)[-1], "Arn": arn, "KeyManager": "CUSTOMER",
                                "KeyState": kstate, "Enabled": kstate == "Enabled", **state}}


class SampleFilesAccess:
    """Stands in for FilesAccess in sample mode: a made-up person's sign-in and made-up files; never AWS."""

    sample = True

    def __init__(self, account: str, buckets: list[str], now: datetime, many: dict[str, int] | None = None,
                 encryption: dict[str, dict[str, Any]] | None = None, copies: dict[str, str] | None = None,
                 lifecycle: dict[str, Any] | None = None, key_states: dict[str, Any] | None = None,
                 regions: dict[str, str] | None = None) -> None:
        self.account = account
        self.files = SampleFiles(buckets, now, many, encryption, copies, lifecycle, key_states, account, regions)
        self.files.caller = lambda: self.who()["arn"]

    def who(self) -> dict[str, str]:
        return {"arn": f"arn:aws:sts::{self.account}:assumed-role/AWSReservedSSO_Example/sample-person",
                "account": self.account}

    def home_region(self) -> str:
        return SAMPLE_REGION

    def client(self, service: str, region: str) -> Any:
        if service == "kms":
            return _SampleKms(self.files)
        return self.files

    def sign_in_ends(self) -> datetime | None:
        return None

    def sign_in_kind(self) -> SignInKind | None:
        return kind_of_sign_in(self.who()["arn"], True)
