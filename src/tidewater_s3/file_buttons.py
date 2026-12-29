"""Upload and download buttons on a bucket's files page, in the console's End user services.

Whose access: the person's own short-lived AWS sign-in, handed over by the console with each call in the header
X-Tidewater-Aws-Sign-In and used for that call only. It is never written to disk, a log or an answer, and nothing here
keeps it between calls: only who it is (the ARN and account STS named) is remembered for a few minutes, under a
checksum of the key. The tool's own roles never read or write files: a sign-in that turns out to be one of them is
refused, as on the command line, and so is a permanent access key or a sign-in to another account. No permission
changes.

What a console needs for this:
- it says it can draw the page kind "files" with the header X-Tidewater-Draws: files. A console that does not say
  so gets the commands card as before, so an older console never sees a page it cannot draw;
- GET /v1/pages/buckets/{bucket}/files then answers a "files" page: the sign-in state, the rows, what Upload and
  Download call, the commands folded away, and the drive card;
- POST /v1/files/download answers a link signed with the person's sign-in that lasts about a minute: the file comes
  straight from S3;
- an upload passes through the console and this service in pieces and is not kept: POST /v1/files/upload/start,
  PUT /v1/files/upload/part (the bytes of one piece, at most PART_BYTES), POST /v1/files/upload/finish, and
  POST /v1/files/upload/stop, which clears the pieces at S3 so none are left to pay for. S3 checks a SHA-256 of
  every piece on arrival; the finish compares what S3 holds with the size the browser named and puts nothing
  together that differs.

A name that is already there is never written over without being asked: start answers "exists" with Replace, Keep
both and Skip, and a file that appears while the pieces travel is caught by S3 itself at the finish (If-None-Match).
At most AT_ONCE uploads of one person run at once, AT_ONCE_ALL of everybody; start answers 429 past that, and the console
shows the file as waiting.

AWS alone decides, for the person's own sign-in: the role somebody has for this tool in the console plays no part, and any bucket of the
account opens, managed here or not. Before AWS let the person in, nothing of a bucket is said: one that is not there and one they can't reach
get the same answer (Closed). Where Upload is shown off comes from the bucket's tags and from the reading behind End user services; what
neither knows stays on. An upload that was cut goes on with start and its upload id (_carry_on).

Sample mode answers all of it from made-up files, with no AWS.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.serve import HttpError, NotFound

from . import door as DOOR
from . import files as FILES
from . import grants as GRANTS
from . import shown as NAMES
from . import trouble as TR
from . import user_self_service as MINE
from . import versions_card as VCARD
from .identity import REGION_RE

SIGN_IN_HEADER = "X-Tidewater-Aws-Sign-In"
DRAWS_HEADER = "X-Tidewater-Draws"
PART_SUM_HEADER = "X-Tidewater-Sha256"
KIND = "files"
BASE = "/v1/files"
DOWNLOAD, START, PART, FINISH, STOP = (f"{BASE}/download", f"{BASE}/upload/start", f"{BASE}/upload/part",
                                       f"{BASE}/upload/finish", f"{BASE}/upload/stop")
PATHS = (DOWNLOAD, START, PART, FINISH, STOP)
PART_BYTES = 8 * FILES.MB                   # one piece of an upload: over S3's smallest part, small enough to hold in memory
MAX_BYTES = PART_BYTES * FILES.MAX_PARTS    # the largest file the pieces can carry (S3 takes 10,000 parts)
LINK_SECONDS = 60                           # how long a download link lasts
WHO_SECONDS = 300                           # how long "who this sign-in is" is remembered
WHO_KEPT = 256
HEADER_MAX = 16 * 1024
ENDED = ("ExpiredToken", "ExpiredTokenException", "InvalidClientTokenId", "UnrecognizedClientException",
         "InvalidToken", "TokenRefreshRequired", "RequestExpired")
DENIED = ("AccessDenied", "AccessDeniedException", "403", "AllAccessDisabled")
GONE = ("NoSuchKey", "404", "NotFound")
ELSEWHERE = ("301", "PermanentRedirect", "AuthorizationHeaderMalformed")      # a region that is not the bucket's was sent
BUSY = ("InternalError", "ServiceUnavailable", "SlowDown", "RequestTimeout", "500", "503")
TAKEN = ("PreconditionFailed", "412")
WRITERS = ("write", "read-write", "admin")
CONTENT_TYPE_RE = re.compile(r"[A-Za-z0-9!#$&^_.+-]{1,60}/[A-Za-z0-9!#$&^_.+-]{1,60}")
UPLOAD_ID_RE = re.compile(r"[\x21-\x7e]{1,1024}")

AT_ONCE = 3                                 # uploads one person may have running
AT_ONCE_ALL = 12                            # and everybody together
IDLE_SECONDS = 600                          # an upload that sent nothing for so long no longer counts as running

# The words of the files page's sign-in and buttons.
SIGN_IN_TITLE = "Sign in to AWS to see your files"
SIGN_IN_WORDS = ("You use your own AWS sign-in, so you see and change only what your AWS access allows. Tidewater's own "
                 "AWS role can't read or change files.")
FIRST_TITLE = "One press in AWS opens your files"
FIRST_LABEL = "Go to AWS"
FIRST_WORDS = "You are usually still signed in to AWS, so it only asks you to press the Allow button. " + SIGN_IN_WORDS
ENDED_WORDS = "Your AWS sign-in has ended. Sign in to AWS again."
SOMEBODY_ELSE = "This AWS sign-in is somebody else's, so it was not used. Sign in to AWS with your own sign-in."
PASSES_WORDS = ("Uploads pass through this Tidewater on their way to AWS and are not kept. Downloads come "
                "straight from AWS.")
NOT_YET_WORDS = "Deleting, whole folders, share links and earlier versions are done with the commands for now."
DRIVE = {"label": "Open as a drive", "title": "Use this bucket like a folder on your computer",
         "line": "Tidewater Drive is a small free app for Windows and Mac. It uses your own AWS sign-in.",
         "computers": [*({"name": name, "badge": "Not out yet", "title": f"Tidewater Drive for {name} is still being tested",
                          "line": "There's nothing to download yet. Until it's out, upload and download on this page."}
                         for name in ("Windows", "Mac")),
                       {"name": "Linux", "title": "There's no Linux app",
                        "line": "Upload and download on this page, or use the commands."}]}
EXAMPLE_WORDS = "Example data"
READ_ONLY_BADGE = "You can read, not add"
NOT_HERE_BADGE = "You can read, not add here"
ROLE_CANT = "Your role can't add files here."
NO_FOLDER_TITLE = "Your AWS access doesn't reach this folder"
NO_BUCKET_TITLE = "This bucket didn't open"
NO_BUCKET_WORDS = ("There is no bucket with this name in this AWS account, or your AWS access doesn't reach it. Check the name, or ask the "
                   "person who gave it to you.")
STOPPED_WORDS = "Stopped. Nothing of that file is left in the bucket."

# Why Upload is off, for the console and never shown as it is (upload.reason; the sentence is upload.line). Only
# OFF_AWS_ACCESS is one that another AWS role can change. The list is in schemas/pages/bucket-files.json too.
OFF_AWS_ACCESS = "aws-access"       # the AWS role signed in with may not add files here; another role might
OFF_FOLDER = "folder"               # they may add files in this bucket, only not here (upload.folders says where)
OFF_BUCKET = "bucket"               # the bucket's access list holds the person to this, whichever AWS role they take
OFF_UNKNOWN = "unknown"             # not known, as while nobody is signed in to AWS
OFF_REASONS = (OFF_AWS_ACCESS, OFF_FOLDER, OFF_BUCKET, OFF_UNKNOWN)


class SignInTrouble(HttpError):
    """The person's AWS sign-in is missing or has ended: the console offers Sign in to AWS again."""

    def __init__(self, message: str) -> None:
        super().__init__(403, message)

    def doc(self) -> dict[str, Any]:
        """The answer's body: the word aws-sign-in tells the console to offer the sign-in."""
        return {**super().doc(), "error": "aws-sign-in"}


class TooMany(HttpError):
    """As many uploads run as may: the console shows the file as waiting and starts it when another is done."""

    def __init__(self, message: str) -> None:
        super().__init__(429, message)

    def doc(self) -> dict[str, Any]:
        """The answer's body: the word uploads-full tells the console to wait and try again."""
        return {**super().doc(), "error": "uploads-full"}


class Closed(HttpError):
    """AWS does not open this bucket to the person, or there is none of this name: one answer for both."""

    def __init__(self, message: str) -> None:
        super().__init__(403, message)


class OtherSignIn(HttpError):
    """The upload to carry on was begun by somebody else, or with another role: it waits for that sign-in."""

    def __init__(self, message: str) -> None:
        super().__init__(403, message)

    def doc(self) -> dict[str, Any]:
        """The answer's body: the word other-sign-in tells the console to keep the upload for that sign-in."""
        return {**super().doc(), "error": "other-sign-in"}


class UploadGone(HttpError):
    """S3 does not have this upload any more: the file is sent from the start."""

    def __init__(self, message: str) -> None:
        super().__init__(409, message)

    def doc(self) -> dict[str, Any]:
        """The answer's body: the word upload-gone tells the console to begin again."""
        return {**super().doc(), "error": "upload-gone"}


# ------------------------------------------------------------------ what the console sent with this request

_ASKED = threading.local()


@contextmanager
def asked(headers: dict[str, str] | None) -> Iterator[None]:
    """The request's headers, for the page and the calls of this thread only; forgotten when the request ends."""
    before = dict(_ASKED.__dict__)
    _ASKED.__dict__.clear()
    _ASKED.headers = {str(k).lower(): v for k, v in (headers or {}).items()}
    try:
        yield
    finally:
        _ASKED.__dict__.clear()
        _ASKED.__dict__.update(before)


def signed(username: str, self_service_on: bool) -> None:
    """What the console's signed header says of who asks, for this request: their name in AWS ("" when it does not say), and whether End user
    services is on."""
    _ASKED.username, _ASKED.self_service_on = username, self_service_on


def at_folder() -> None:
    """This request names a folder, also when that is the bucket's first level (an empty prefix)."""
    _ASKED.at_folder = True


def _header(name: str) -> str:
    return str((getattr(_ASKED, "headers", None) or {}).get(name.lower(), "") or "")


def draws() -> bool:
    """Whether the console that asks can draw a "files" page."""
    return KIND in {w.strip().lower() for w in _header(DRAWS_HEADER).split(",")}


@dataclass(frozen=True, repr=False)
class SignIn:
    """A short-lived AWS sign-in as the console handed it over. Never printed."""
    access_key_id: str
    secret_access_key: str
    session_token: str

    def __repr__(self) -> str:
        return "SignIn(hidden)"

    def mark(self) -> str:
        """A checksum that names this sign-in without holding it."""
        return hashlib.sha256(f"{self.access_key_id}\0{self.session_token}".encode()).hexdigest()


def _decoded(value: str) -> dict[str, Any] | None:
    kind, _, body = (value or "").partition(".")
    if kind != "v1" or not body or len(value) > HEADER_MAX:
        return None
    try:
        doc = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, binascii.Error):
        return None
    return doc if isinstance(doc, dict) else None


def read_sign_in(value: str, now: float | None = None) -> SignIn | None:
    """The sign-in in the header (v1.<base64url of a JSON object with access_key_id, secret_access_key, session_token
    and, when known, expires>), None when there is none. Refused in plain words, never quoting it, when it cannot be
    read, is a permanent key, or has run out."""
    if not value:
        return None
    doc = _decoded(value)
    unread = HttpError(400, "The AWS sign-in sent with this request cannot be read. Sign in to AWS again.")
    if doc is None:
        raise unread
    parts = [doc.get(k) for k in ("access_key_id", "secret_access_key", "session_token")]
    if not all(isinstance(p, str) and p.isascii() and p.isprintable() and len(p) <= 8192 for p in parts):
        raise unread
    if not parts[0] or not parts[1]:
        raise unread
    if not parts[2] or not parts[0].startswith("ASIA"):
        raise HttpError(403, "Files take only a short-lived AWS sign-in (IAM Identity Center), never a permanent access "
                             "key. Sign in to AWS as yourself.")
    ends = doc.get("expires")
    if isinstance(ends, str) and ends:
        try:
            end = datetime.fromisoformat(ends.replace("Z", "+00:00"))
        except ValueError:
            raise unread from None
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        if end.timestamp() <= (time.time() if now is None else now):
            raise SignInTrouble(ENDED_WORDS)
    return SignIn(*parts)


def secrets(headers: dict[str, str] | None) -> tuple[str, ...]:
    """Every secret piece of the sign-in header, for the cleaner of refusals: none may show in an answer."""
    value = next((v for k, v in (headers or {}).items() if str(k).lower() == SIGN_IN_HEADER.lower()), "")
    if not value:
        return ()
    doc = _decoded(value) or {}
    found = [value, value.partition(".")[2]]
    found += [v for k in ("secret_access_key", "session_token") if isinstance(v := doc.get(k), str)]
    return tuple(v for v in found if v)


# ------------------------------------------------------------------ whose sign-in it is

_WHO: dict[str, tuple[float, dict[str, str]]] = {}
_WHO_LOCK = threading.Lock()


def forget() -> None:
    """Drop what is remembered of who signed in (tests; a restart does the same)."""
    with _WHO_LOCK:
        _WHO.clear()
    with _RUNNING_LOCK:
        _RUNNING.clear()


# ------------------------------------------------------------------ how many uploads run at once

@dataclass
class _Upload:
    person: str             # the ARN of whose sign-in it runs on
    last: float             # when it last sent something
    there: bool = False     # a file of this name is there, and the person chose to replace it
    replace: bool = False   # they said a file of this name may be written over: at the start, or asked at the finish
    other: bool = False     # Keep both: it is saved under another name


_RUNNING: dict[str, _Upload] = {}       # by S3's upload id; in memory only, so a restart begins at none
_RUNNING_LOCK = threading.Lock()


def _running(tool: Any, person: str, upload: str, *, there: bool = False, other: bool = False, replace: bool = False) -> None:
    """Count this upload as running, or refuse it when as many run as may. One already counted only stays so."""
    now = tool.clock()
    with _RUNNING_LOCK:
        for k in [k for k, u in _RUNNING.items() if now - u.last > IDLE_SECONDS]:
            del _RUNNING[k]
        if upload in _RUNNING:
            _RUNNING[upload].last = now
            return
        if sum(u.person == person for u in _RUNNING.values()) >= AT_ONCE:
            raise TooMany(f"{AT_ONCE} of your files are uploading already. This one can start when one of them is done.")
        if len(_RUNNING) >= AT_ONCE_ALL:
            raise TooMany("Many files are uploading through Tidewater right now. This one can start when one of them is done.")
        _RUNNING[upload] = _Upload(person, now, there=there, replace=replace, other=other)


def _ended(upload: str) -> _Upload | None:
    with _RUNNING_LOCK:
        return _RUNNING.pop(upload, None)


def _own_access(sign_in: SignIn, region: str, settings: Any) -> Any:
    import boto3
    session = boto3.Session(aws_access_key_id=sign_in.access_key_id, aws_secret_access_key=sign_in.secret_access_key,
                            aws_session_token=sign_in.session_token, region_name=region)
    return FILES.FilesAccess(None, settings, session=session)


def _who(tool: Any, access: Any, sign_in: SignIn) -> dict[str, str]:
    """Who the sign-in is, by STS: refused when it is one of the tool's roles or another account's. Only the answer of STS is kept: the
    settings and the tool's own account can change meanwhile, so it is compared with them on every call."""
    mark, now = sign_in.mark(), tool.clock()
    with _WHO_LOCK:
        kept = _WHO.get(mark)
    known = kept[1] if kept and 0 <= now - kept[0] < WHO_SECONDS else None
    try:
        found = known or access.who()
        FILES.refuse_tool_role(found.get("arn", ""), tool.s)      # here too, whatever the access itself checks
    except FILES.FilesRefused as e:
        raise HttpError(403, "This AWS sign-in is one of Tidewater's own roles, which never read or write files. Sign "
                             "in to AWS as yourself.") from e
    except Exception as e:
        _refuse(e, "", "say whose sign-in this is")
    if found.get("account") != tool._account():
        raise HttpError(403, "This AWS sign-in is for another AWS account than the one these buckets are in. Sign in "
                             "to that account.")
    if known is None:
        with _WHO_LOCK:
            if len(_WHO) >= WHO_KEPT:
                _WHO.clear()
            _WHO[mark] = (now, found)
    return found


def _refuse(e: BaseException, bucket: str, doing: str) -> Any:
    """An AWS answer to a call made on the person's sign-in, in plain words. The kit's own words speak of the tool's
    sign-in, which has no part in files, so nothing is left to them."""
    if isinstance(e, HttpError):
        raise e
    if isinstance(e, FILES.FilesRefused):
        raise HttpError(400, str(e)) from e
    if DOOR.off_in(e):
        raise DOOR.OffForNow() from e
    code = error_code(e)
    if code in ENDED or FILES.sign_in_ended(e):
        raise SignInTrouble(ENDED_WORDS) from e
    if code in DENIED or code in ELSEWHERE or code == "NoSuchBucket":       # never which of them: see Closed
        where = f" in {bucket}" if bucket else ""
        raise Closed(f"Your AWS sign-in may not {doing}{where}. Ask the bucket's owner for access.") from e
    if code == "NoSuchUpload":
        raise UploadGone("This upload is no longer open at AWS (it was stopped or finished). Send the file again.") from e
    raise HttpError(503, f"AWS could not {doing} just now: {TR.own_why(e).rstrip('.')}. Try again in a few minutes.") from e


def _sample_files(account: str, bucket: str, now: datetime, many: dict[str, int] | None) -> Any:
    files = FILES.SampleFilesAccess(account, [bucket], now, many)
    files.files.earlier_version(bucket)
    return files


def _sample_access(tool: Any, bucket: str) -> Any:
    """Sample mode's made-up files of one bucket, kept for the life of the service so an upload shows in the list."""
    with _WHO_LOCK:
        kept = tool.__dict__.setdefault("_sample_files", {})
        if bucket not in kept:
            many = {bucket: n} if (n := tool.aws.world.profiles.get(bucket, {}).get("files", 0)) else None
            kept[bucket] = _sample_files(tool._account(), bucket,
                                                   datetime.fromtimestamp(tool.clock(), timezone.utc), many)
            kept[bucket].files.lock_as(bucket, tool.aws.world.buckets.get(bucket))      # its one locked file, as on the command line
        return kept[bucket]


def _region(client: Any, bucket: str, owner: str, doing: str) -> str:
    """The bucket's region, asked on the person's own sign-in; Closed when there is no such bucket."""
    try:
        return FILES.bucket_region(client, bucket, owner)
    except FILES.FilesRefused as e:         # no such bucket: the same words as for one that is closed
        raise Closed(f"Your AWS sign-in may not {doing} in {bucket}. Ask the bucket's owner for access.") from e
    except Exception as e:
        _refuse(e, bucket, doing)
        raise


def _reach(tool: Any, bucket: str, region: str, doing: str) -> tuple[Any, str, dict[str, str], str]:
    """(an S3 client on the person's sign-in in the bucket's region, the account, who they are, the region)."""
    if tool.sample:
        access = _sample_access(tool, bucket)
        return access.client("s3", "us-east-1"), access.account, access.who(), "us-east-1"
    sign_in = read_sign_in(_header(SIGN_IN_HEADER), tool.clock())
    if sign_in is None:
        raise SignInTrouble("Sign in to AWS first.")
    region = region if REGION_RE.fullmatch(region or "") else ""
    make: Callable[..., Any] = getattr(tool, "person_files", None) or _own_access
    access = make(sign_in, region or (tool.s.regions or ("us-east-1",))[0], tool.s)
    who = _who(tool, access, sign_in)
    name = getattr(_ASKED, "username", "")
    if name and who["arn"].rsplit("/", 1)[-1].casefold() != name.casefold():     # on every call: what is kept of who a sign-in is names no person here
        raise HttpError(403, SOMEBODY_ELSE)
    region = region or _region(access.client("s3", access.home_region()), bucket, who["account"], doing)
    return access.client("s3", region), who["account"], who, region


def _person(tool: Any, bucket: str, region: str = "", doing: str = "upload files") -> tuple[Any, str, dict[str, str]]:
    return _reach(tool, bucket, region, doing)[:3]


# ------------------------------------------------------------------ who may add files (the bucket's own grants)

def naming(grants: list[Any], arn: str) -> list[Any]:
    """The bucket's grants that name this sign-in: its role, its group, the person or the whole account."""
    role = FILES.role_of(arn)
    session = arn.rsplit("/", 1)[-1] if ":assumed-role/" in arn else ""
    account = FILES.account_of(arn)
    mine = []
    for g in grants:
        p = g.principal
        if p == arn or p == f"arn:aws:iam::{account}:root":
            mine.append(g)
        elif m := FILES.ROLE_ARN_RE.fullmatch(p):
            if role and m.group(1) == role:
                mine.append(g)
        elif m := GRANTS.PERSON_RE.fullmatch(p):
            if role.startswith("AWSReservedSSO_") and session == m.group(2) and m.group(1) == account:
                mine.append(g)
        elif m := GRANTS.GROUP_ROLE_RE.fullmatch(p):
            if role and m.group(3) == role:
                mine.append(g)
        elif m := GRANTS.GROUP_RE.fullmatch(p):
            if any(role.startswith(f"AWSReservedSSO_{name}_") for name in m.group(3).split("/")):
                mine.append(g)
    return mine


def write_access(grants: list[Any], arn: str, prefix: str) -> tuple[bool | None, list[str]]:
    """Whether the bucket's grants let this sign-in add files in this folder: True, False, or None when no grant
    names it (AWS decides then). With False, the folders it may add files in, when there are any."""
    mine = naming(grants, arn)
    if not mine:
        return None, []
    folders = [(g.folder or "").strip("/") for g in mine if g.mode in WRITERS]
    if any(not f for f in folders):
        return True, []
    here = prefix.strip("/")
    if any(here == f or here.startswith(f + "/") for f in folders):
        return True, []
    return False, sorted({f + "/" for f in folders})


def off_reason(grants: list[Any], arn: str, prefix: str) -> str:
    """Why write_access said False: OFF_AWS_ACCESS when another AWS role of this person might add files here, OFF_BUCKET
    when the list names the person or the whole account, which holds for every role, and lets no role write here."""
    session = arn.rsplit("/", 1)[-1]
    any_other = f"arn:aws:sts::{FILES.account_of(arn)}:assumed-role/AWSReservedSSO_/{session}"      # a role no grant names
    if write_access(grants, any_other, prefix)[0] is not False:
        return OFF_AWS_ACCESS
    here = prefix.strip("/")
    for g in grants:
        folder = (g.folder or "").strip("/")
        by_role = (GRANTS.GROUP_RE.fullmatch(g.principal) or GRANTS.GROUP_ROLE_RE.fullmatch(g.principal)
                   or FILES.role_of(g.principal).startswith("AWSReservedSSO_"))
        if by_role and g.mode in WRITERS and (not folder or here == folder or here.startswith(folder + "/")):
            return OFF_AWS_ACCESS
    return OFF_BUCKET


def add_by_reading(answers: dict[str, Any] | None, prefix: str) -> tuple[bool | None, list[str]]:
    """The same from the reading behind End user services, for the role signed in with (user_self_service.for_sign_in). None when that does
    not know, or rests on something Tidewater cannot check."""
    add = (answers or {}).get("add")
    if not add or add["answer"] == MINE.UNSURE or add["pattern"]:
        return None, []
    if add["answer"] == MINE.NO:
        return False, []
    folder = add["folder"] or ""
    return (True, []) if prefix.startswith(folder) else (False, [folder])


def one_folder(answers: dict[str, Any] | None, mine: list[Any]) -> str:
    """The one folder this sign-in can use files in, "" when there is no limit, more than one folder, or it is not known."""
    can = {cap: a for cap, a in (answers or {}).items() if a["answer"] == MINE.YES}
    if can:
        return MINE._where(can)[0]
    folders = {(g.folder or "").strip("/") for g in mine}
    return folders.pop() + "/" if len(folders) == 1 and "" not in folders else ""


def replace_words(versioning: str) -> str:
    """What Replace does to the file that is there, by the bucket's versioning."""
    if versioning == "Enabled":
        return "Replacing it keeps the old one as an earlier version, so you can go back."
    if versioning in ("Suspended", "off"):
        return "Replacing it deletes the old one for good: this bucket keeps no earlier versions."
    return ("Your sign-in may not read whether this bucket keeps earlier versions, so take it that replacing deletes "
            "the old one for good.")


# ------------------------------------------------------------------ the page

def _commands(bucket: str, prefix: str) -> dict[str, Any]:
    return {"label": "Use commands instead",
            "facts": [{k: v for k, v in (("label", c["label"]), ("value", c["value"]), ("details", c.get("details")),
                                         ("copy", True)) if v is not None}
                      for c in FILES.how_lines(bucket, prefix)]}


def _upload(on: bool, line: str, badge: str = "", reason: str = "", folders: list[str] | None = None) -> dict[str, Any]:
    """reason: why it is off, one of OFF_REASONS; there whenever it is off, never when it is on."""
    return {"on": on, "label": "Upload", "line": line, **({"badge": badge} if badge else {}),
            **({} if on else {"reason": reason or OFF_UNKNOWN}),
            **({"folders": folders} if folders else {}), "at_once": AT_ONCE, "start": START, "part": PART, "finish": FINISH, "stop": STOP,
            "part_bytes": PART_BYTES, "max_bytes": MAX_BYTES, "sum_header": PART_SUM_HEADER}


def page(tool: Any, bucket: str, prefix: str, query: dict[str, str]) -> dict[str, Any]:
    """The Files page, for a console that draws it, on the person's own sign-in."""
    doc: dict[str, Any] = {"contract": "v1", "kind": KIND, "title": "Files", "bucket": bucket,
                           "prefix": prefix, "details": f"s3://{bucket}/{NAMES.visible(prefix)}"}

    def rest() -> dict[str, Any]:
        return {"download": {"label": "Download", "address": DOWNLOAD, "seconds": LINK_SECONDS},
                "commands": _commands(bucket, doc["prefix"]), "drive": DRIVE, "note": PASSES_WORDS, "not_yet": NOT_YET_WORDS}

    def needs(e: SignInTrouble) -> dict[str, Any]:
        first = not _header(SIGN_IN_HEADER)
        title, label, line = (FIRST_TITLE, FIRST_LABEL, FIRST_WORDS) if first else (SIGN_IN_TITLE, "Sign in to AWS", e.message)
        return {**doc, "sign_in": {"state": "needed", "title": title, "label": label, "line": line},
                "line": line, "rows": [], "empty": title, "upload": _upload(False, "Sign in to AWS first."), **rest()}

    def closed(reason: str, title: str, line: str, folder: str = "") -> dict[str, Any]:
        more = {"folder": folder, "label": f"Open {NAMES.visible(folder)}"} if folder else {}
        return {**doc, "sign_in": _signed_in(tool, who), "line": line, "rows": [], "empty": title,
                "closed": {"reason": reason, "title": title, "line": line, **more}, **({"example": True} if tool.sample else {})}

    key = VCARD.asked(query)
    who: dict[str, str] = {"arn": ""}
    if tool.sample and bucket not in tool.aws.world.buckets:
        return closed("bucket", NO_BUCKET_TITLE, NO_BUCKET_WORDS)
    try:
        client, owner, who, region = _reach(tool, bucket, "", "list this file's versions" if key else "list files")
    except SignInTrouble as e:
        return needs(e)
    except Closed:
        if key:
            raise
        who = _known(tool)
        return closed("bucket", NO_BUCKET_TITLE, NO_BUCKET_WORDS)
    if key:
        return _versions(tool, client, owner, who, {**doc, "region": region}, key, query.get("after", ""), _commands(bucket, prefix)["label"])

    # Read with Tidewater's own role, and not said to anybody before AWS let them in or a rule was found that names them.
    tags: dict[str, str] = {} if tool.sample else tool._file_tags(bucket, region)
    answers = None if tool.sample else tool._sign_in_answers(who["arn"], bucket, getattr(_ASKED, "self_service_on", False))
    try:
        given = GRANTS.grants(tags)
    except Exception:       # tags changed by hand: not known, AWS decides
        given = []
    mine = naming(given, who["arn"])
    folder = one_folder(answers, mine)
    if folder and not (prefix or query.get("q") or query.get("after") or getattr(_ASKED, "at_folder", False)):
        prefix = doc["prefix"] = folder         # opened from the list: straight to the one folder they can use
    try:
        listed = tool._files_list(bucket, client, owner, prefix, query, example=tool.sample, buttons=True)
    except SignInTrouble as e:
        return needs(e)
    except Closed:
        doc["details"] = f"s3://{bucket}/{NAMES.visible(prefix)}"
        if not mine and not any(a["answer"] == MINE.YES for a in (answers or {}).values()) and not (prefix and _opens(client, bucket, owner)):
            return closed("bucket", NO_BUCKET_TITLE, NO_BUCKET_WORDS)
        ask = tool._owner_of(tags).rstrip(",")
        if folder and not prefix.startswith(folder):
            return closed("folder", NO_FOLDER_TITLE, f"You can use the folder {NAMES.visible(folder)} in this bucket. For more, ask {ask}.", folder)
        return closed("folder", NO_FOLDER_TITLE, f"For access to it, ask {ask}.")
    doc["prefix"] = prefix = listed["prefix"]
    doc["details"] = f"s3://{bucket}/{NAMES.visible(prefix)}"
    doc["region"] = region
    return {**doc, "sign_in": _signed_in(tool, who), "line": listed["line"], "rows": listed["rows"], "empty": listed["empty"],
            "upload": _may_add(tool, given, answers, who["arn"], prefix, tags), **rest(), **({"example": True} if tool.sample else {})}


def _known(tool: Any) -> dict[str, str]:
    """Who the sign-in of this request is, as _who found it a moment ago."""
    sign_in = read_sign_in(_header(SIGN_IN_HEADER), tool.clock())
    with _WHO_LOCK:
        return _WHO[sign_in.mark()][1] if sign_in and sign_in.mark() in _WHO else {"arn": ""}


def _opens(client: Any, bucket: str, owner: str) -> bool:
    """Whether AWS lets the person see the bucket's first level, when a folder in it was refused."""
    try:
        client.list_objects_v2(Bucket=bucket, ExpectedBucketOwner=owner, Delimiter="/", MaxKeys=1)
    except Exception:  # noqa: BLE001 - not known to open: then nothing is said of the bucket
        return False
    return True


def _may_add(tool: Any, given: list[Any], answers: dict[str, Any] | None, arn: str, prefix: str, tags: dict[str, str]) -> dict[str, Any]:
    """Upload on or off here. Off only when one of the two, the bucket's tags and the reading, says no and neither says yes."""
    by_tags, folders = write_access(given, arn, prefix)
    by_reading, more = add_by_reading(answers, prefix)
    if tool.sample or by_tags or by_reading or (by_tags is None and by_reading is None):
        return _upload(True, f"Or drop files here to add them to {_place(prefix)}")
    if folders := sorted({*folders, *more}):
        return _upload(False, f"You can add files only in {', '.join(NAMES.visible(f) for f in folders)}.", NOT_HERE_BADGE, OFF_FOLDER, folders)
    if by_tags is None or off_reason(given, arn, prefix) == OFF_AWS_ACCESS:
        return _upload(False, ROLE_CANT, READ_ONLY_BADGE, OFF_AWS_ACCESS)
    return _upload(False, f"To upload here, ask {tool._owner_of(tags)} for Read/write.", READ_ONLY_BADGE, OFF_BUCKET)


def _signed_in(tool: Any, who: dict[str, str]) -> dict[str, Any]:
    if tool.sample:
        return {"state": "example", "line": EXAMPLE_WORDS}
    return {"state": "signed-in", "line": f"Signed in to AWS as {NAMES.visible(who['arn'].rsplit('/', 1)[-1])}"}


def _versions(tool: Any, client: Any, owner: str, who: dict[str, str], doc: dict[str, Any], key: str, after: str,
              label: str) -> dict[str, Any]:
    """One file's versions as a files page without Upload and Download; its commands hold the one that brings one back."""
    bucket = doc["bucket"]
    try:
        found = VCARD.look(client, bucket, owner, doc["region"], key, after)
    except Exception as e:
        _refuse(e, bucket, "list this file's versions")
    facts = found.pop("facts")
    return {**doc, **found, "prefix": key, "details": f"s3://{bucket}/{NAMES.visible(key)}", "sign_in": _signed_in(tool, who),
            "commands": {"label": label, "facts": facts}, **({"example": True} if tool.sample else {})}


def _place(folder: str) -> str:
    return NAMES.visible(folder) or "this bucket"


# ------------------------------------------------------------------ the calls behind the buttons

def _text(doc: dict[str, Any], key: str, limit: int = 2048) -> str:
    value = doc.get(key, "")
    if not isinstance(value, str) or len(value) > limit:
        raise HttpError(400, f"{key} must be text; reload the console")
    return value


def _whole(doc: dict[str, Any], key: str, least: int, most: int) -> int:
    value = doc.get(key)
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 15:
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
        raise HttpError(400, f"{key} must be a whole number from {least:,} to {most:,}; reload the console")
    return value


def _key(doc: dict[str, Any]) -> str:
    key = _text(doc, "key")
    if not key or key.endswith("/") or key.startswith("/"):
        raise HttpError(400, "Give the file's name with its folder, like reports/2026.csv.")
    try:
        return FILES.check_key(key)
    except FILES.FilesRefused as e:
        raise HttpError(400, str(e)) from e


def _upload_id(doc: dict[str, Any]) -> str:
    upload = _text(doc, "upload")
    if not UPLOAD_ID_RE.fullmatch(upload):
        raise HttpError(400, "This upload cannot be found. Send the file again.")
    return upload


def _there(client: Any, bucket: str, owner: str, key: str) -> dict[str, Any] | bool | None:
    """What S3 says of the file: its head, False when there is none, True when it is there but cannot be read
    without its uploader's key, None when the sign-in may not ask."""
    try:
        return client.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
    except Exception as e:
        code = error_code(e)
        if code in GONE:
            return False
        if code in DENIED:
            return None
        if code in FILES.BARE_400:
            return True
        _refuse(e, bucket, "look up files")


def other_name(key: str, n: int) -> str:
    """reports/2026.csv -> reports/2026 (2).csv"""
    folder, slash, name = key.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    return f"{folder}{slash}{stem} ({n}){'.' + ext if ext else ''}"


def _free_name(client: Any, bucket: str, owner: str, key: str) -> str:
    for n in range(2, 52):
        name = other_name(key, n)
        if _there(client, bucket, owner, name) is False:
            return name
    raise HttpError(409, "There are already 50 copies of this name here. Give the file another name.")


def _exists(client: Any, bucket: str, owner: str, key: str, *, keep_both: bool = True) -> dict[str, Any]:
    versioning = FILES.versioning_status(client, bucket, owner)
    choices = [{"key": "replace", "label": "Replace it", "what": replace_words(versioning)}]
    if keep_both:
        other = _free_name(client, bucket, owner, key)
        choices.append({"key": "keep-both", "label": "Keep both",
                        "what": f"The new file is saved as {NAMES.visible(other.rpartition('/')[2])}."})
    choices.append({"key": "skip", "label": "Skip", "what": "Nothing is uploaded. The file there stays as it is.",
                    "after": "Skipped. Nothing was uploaded."})
    folder, slash, name = key.rpartition("/")
    return {"status": "exists", "bucket": bucket, "key": key,
            "message": f"{NAMES.visible(name)} is already in {_place(folder + slash)}", "choices": choices}


def _done(bucket: str, key: str, size: int, answer: dict[str, Any], replaced: bool, other: bool = False) -> dict[str, Any]:
    kept = FILES.has_id(v := answer.get("VersionId"))
    said = ("Replaced. The earlier version is kept." if replaced and kept else "Replaced." if replaced
            else f"Uploaded as {NAMES.visible(key.rpartition('/')[2])}" if other else "Uploaded")
    return {"status": "done", "bucket": bucket, "key": key, "bytes": size, "replaced": replaced, "message": said,
            **({"version_id": v} if kept else {})}


def start(tool: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """POST upload/start: begin an upload, or go on with one that was cut (upload: its id). When a file of that name is there and
    nothing was chosen, the answer is "exists" and nothing is begun. An empty file is written at once."""
    bucket, key = tool._file_bucket(_text(doc, "bucket")), _key(doc)
    if "upload" in doc:
        return _carry_on(tool, doc, bucket, key)
    size = _whole(doc, "size", 0, MAX_BYTES)
    choice = _text(doc, "if_exists")
    if choice not in ("", "replace", "keep-both"):
        raise HttpError(400, "if_exists is replace or keep-both, or left out")
    kind = _text(doc, "content_type")
    client, owner, who = _person(tool, bucket, _text(doc, "region"))
    there = _there(client, bucket, owner, key)
    if there and not choice:
        return _exists(client, bucket, owner, key)
    other = bool(there) and choice == "keep-both"
    if other:
        key = _free_name(client, bucket, owner, key)
    replace = choice == "replace"
    extra = {"ContentType": kind} if CONTENT_TYPE_RE.fullmatch(kind) else {}
    try:
        if size == 0:
            empty = FILES.b64_sha256(hashlib.sha256(b"").digest())
            try:
                answer = client.put_object(Bucket=bucket, Key=key, Body=b"", ExpectedBucketOwner=owner,
                                           ChecksumAlgorithm="SHA256", ChecksumSHA256=empty,
                                           **extra, **({} if replace else {"IfNoneMatch": "*"}))
            except Exception as e:
                if error_code(e) in TAKEN:
                    return _exists(client, bucket, owner, key)
                raise
            return _done(bucket, key, 0, answer, replace and bool(there), other)
        place = f"starting {uuid.uuid4()}"      # its place is taken before S3 is asked, so two at once cannot both have the last
        _running(tool, who["arn"], place, there=replace and bool(there), other=other, replace=replace)
        try:
            made = client.create_multipart_upload(Bucket=bucket, Key=key, ExpectedBucketOwner=owner,
                                                  ChecksumAlgorithm="SHA256", **extra)
        except Exception:
            _ended(place)
            raise
        with _RUNNING_LOCK:
            if mine := _RUNNING.pop(place, None):
                _RUNNING[made["UploadId"]] = mine
    except Exception as e:
        _refuse(e, bucket, "upload files")
    return {"status": "started", "bucket": bucket, "key": key, "upload": made["UploadId"], "part_bytes": PART_BYTES,
            "parts": -(-size // PART_BYTES), "size": size, "replace": replace}


def _own_upload(client: Any, bucket: str, owner: str, key: str, upload: str, who: dict[str, str]) -> _Upload | None:
    """Refuses an upload that somebody else began, or this person with another role: AWS lets everybody who may write to the bucket finish or
    clear it. Who began it is kept here; after ten idle minutes or a restart S3 says it. The answer is what is kept here, None when nothing is."""
    with _RUNNING_LOCK:
        known = _RUNNING.get(upload)
    if known:
        by = known.person
    else:
        try:
            began = client.list_parts(Bucket=bucket, Key=key, UploadId=upload, ExpectedBucketOwner=owner, MaxParts=1)
        except Exception as e:
            _refuse(e, bucket, "upload files")
        by = str((began.get("Initiator") or {}).get("ID") or "")
    if by != who["arn"]:        # also when S3 does not say who
        raise OtherSignIn("This upload was started with another AWS sign-in. Sign in to AWS with the role you started it with, or "
                          "send the file again.")
    return known


def _carry_on(tool: Any, doc: dict[str, Any], bucket: str, key: str) -> dict[str, Any]:
    """Start with the id of an upload that was cut: which of its pieces S3 has whole, so only the rest is sent. Only for the sign-in it was
    begun with, the same person in the same role."""
    upload, size = _upload_id(doc), _whole(doc, "size", 1, MAX_BYTES)
    client, owner, who = _person(tool, bucket, _text(doc, "region"))
    known = _own_upload(client, bucket, owner, key, upload, who)
    # Whether it may write over a file is known only while it is kept here. Else the finish asks when a file of this name is there.
    replace = known is not None and known.replace
    try:
        held = FILES.sent_parts(client, bucket, owner, key, upload)
    except Exception as e:
        if error_code(e) == "NoSuchUpload":
            _ended(upload)
        _refuse(e, bucket, "upload files")
    parts = -(-size // PART_BYTES)
    whole = [p for p in held if p["PartNumber"] <= parts and p.get("ChecksumSHA256")
             and p.get("Size") == (PART_BYTES if p["PartNumber"] < parts else size - (parts - 1) * PART_BYTES)]
    _running(tool, who["arn"], upload)
    return {"status": "started", "bucket": bucket, "key": key, "upload": upload, "part_bytes": PART_BYTES, "parts": parts, "size": size,
            "replace": replace, "sent": [p["PartNumber"] for p in whole], "sent_bytes": sum(p["Size"] for p in whole)}


def part(tool: Any, query: dict[str, str], body: bytes) -> dict[str, Any]:
    """PUT upload/part: send one piece on to S3, which checks its SHA-256. Only for the sign-in that began the upload."""
    bucket, key, upload = tool._file_bucket(_text(query, "bucket")), _key(query), _upload_id(query)
    number = _whole(query, "part", 1, FILES.MAX_PARTS)
    if not body or len(body) > PART_BYTES:
        raise HttpError(400, f"A piece of a file is 1 to {PART_BYTES:,} bytes. Send the file again.")
    digest = FILES.b64_sha256(hashlib.sha256(body).digest())
    if (sent := _header(PART_SUM_HEADER)) and sent != digest:
        raise HttpError(400, "This piece of the file did not arrive as it was sent. Send it again.")
    client, owner, who = _person(tool, bucket, _text(query, "region"))
    _own_upload(client, bucket, owner, key, upload, who)
    _running(tool, who["arn"], upload)
    try:
        client.upload_part(Bucket=bucket, Key=key, UploadId=upload, PartNumber=number, Body=body,
                           ExpectedBucketOwner=owner, ChecksumAlgorithm="SHA256", ChecksumSHA256=digest)
    except Exception as e:
        if error_code(e) == "NoSuchUpload":
            _ended(upload)
        _refuse(e, bucket, "upload files")
    return {"status": "sent", "part": number, "bytes": len(body), "sha256": digest}


def _cleared(client: Any, bucket: str, owner: str, key: str, upload: str) -> str:
    _ended(upload)
    left = FILES._clear_parts(client, bucket, owner, key, upload)
    return ("" if not left else " Its pieces could not be cleared at AWS and cost storage until they are: the bucket's "
            "Storage card shows unfinished uploads.")


def finish(tool: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """POST upload/finish: put the pieces together, when S3 holds all of them and their sizes add up; else they are cleared and nothing is
    saved. A file of that name that appeared meanwhile is not written over: the answer is "exists" and the pieces wait."""
    bucket, key, upload = tool._file_bucket(_text(doc, "bucket")), _key(doc), _upload_id(doc)
    size = _whole(doc, "size", 1, MAX_BYTES)
    client, owner, who = _person(tool, bucket, _text(doc, "region"))
    mine = _own_upload(client, bucket, owner, key, upload, who)
    # Writes over a file only when the person said so before: at the start, or when a finish answered that a file is there.
    replace = doc.get("replace") is True and mine is not None and mine.replace
    try:
        held = FILES.sent_parts(client, bucket, owner, key, upload)
    except Exception as e:
        if error_code(e) == "NoSuchUpload":
            _ended(upload)
        _refuse(e, bucket, "upload files")
    numbers = [p.get("PartNumber") for p in held]
    sizes = [int(p.get("Size") or 0) for p in held]
    want = -(-size // PART_BYTES)
    whole = (numbers == list(range(1, want + 1)) and sum(sizes) == size
             and all(s == PART_BYTES for s in sizes[:-1]) and all(p.get("ChecksumSHA256") for p in held))
    if not whole:
        left = _cleared(client, bucket, owner, key, upload)
        raise HttpError(409, f"Not all of the file arrived at AWS ({sum(sizes):,} of {size:,} bytes), so nothing was "
                             f"saved and the file in the bucket, if there was one, is as it was. Send it again.{left}")
    parts = [{"PartNumber": p["PartNumber"], "ETag": p["ETag"], "ChecksumSHA256": p["ChecksumSHA256"]} for p in held]
    try:
        answer = client.complete_multipart_upload(Bucket=bucket, Key=key, UploadId=upload, ExpectedBucketOwner=owner,
                                                  MultipartUpload={"Parts": parts},
                                                  **({} if replace else {"IfNoneMatch": "*"}))
    except Exception as e:
        if error_code(e) in TAKEN:      # a file of this name appeared meanwhile: the pieces wait for the answer
            with _RUNNING_LOCK:
                asked = _RUNNING.setdefault(upload, _Upload(who["arn"], tool.clock()))
                asked.there = asked.replace = True
            return {**_exists(client, bucket, owner, key, keep_both=False), "upload": upload}
        if error_code(e) == "ConditionalRequestConflict":
            raise HttpError(409, "Someone is writing a file of this name right now. Press Finish again in a moment.") from e
        if error_code(e) in (*ENDED, *BUSY) or FILES.sign_in_ended(e) or getattr(e, "response", None) is None:
            _refuse(e, bucket, "upload files")      # the pieces wait: the upload can be carried on
        _ended(upload)
        left = "" if error_code(e) == "NoSuchUpload" else _cleared(client, bucket, owner, key, upload)
        try:
            _refuse(e, bucket, "upload files")
        except HttpError as refused:
            refused.message += left
            raise
    _ended(upload)
    return _done(bucket, key, size, answer, replace and mine is not None and mine.there, mine is not None and mine.other)


def stop(tool: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """POST upload/stop: clear the pieces at S3, so that none are left to pay for. The answer is the same when nothing was left."""
    bucket, key, upload = tool._file_bucket(_text(doc, "bucket")), _key(doc), _upload_id(doc)
    client, owner, who = _person(tool, bucket, _text(doc, "region"))
    try:
        _own_upload(client, bucket, owner, key, upload, who)
    except UploadGone:
        pass        # stopped or finished already: nothing is left to clear, and the answer is the same
    left = _cleared(client, bucket, owner, key, upload)
    return {"status": "stopped", "bucket": bucket, "key": key, "cleared": not left,
            "message": f"Stopped.{left}" if left else STOPPED_WORDS}


def download(tool: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """POST download: a link to one file, signed with the person's own sign-in, for LINK_SECONDS. The file is looked at first, so
    that one that is gone, archived or encrypted with its uploader's key is said in words."""
    bucket, key = tool._file_bucket(_text(doc, "bucket")), _key(doc)
    client, owner, _ = _person(tool, bucket, _text(doc, "region"), "download files")
    name = key.rpartition("/")[2]
    nothing = "Nothing was downloaded."
    try:
        head = client.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
    except Exception as e:
        code = error_code(e)
        if code in GONE:
            _region(client, bucket, owner, "download files")       # S3 says the same for a bucket that is not there
            raise NotFound(f"There is no file {NAMES.visible(key)} in {bucket} any more. Open the folder again.") from e
        if code in FILES.BARE_400:
            raise HttpError(409, f"{NAMES.visible(name)} is {FILES.SSE_C}: only someone who has that key can read it, "
                                 f"and Tidewater does not take or keep keys. {nothing} Ask whoever uploaded it.") from e
        _refuse(e, bucket, "download files")
    try:
        FILES._refuse_archived(bucket, key, "", head, nothing)
    except FILES.FilesRefused as e:
        raise HttpError(409, str(e)) from e
    if tool.sample:
        return {"status": "example", "bucket": bucket, "key": key, "name": name, "bytes": int(head.get("ContentLength") or 0),
                "message": "Example data: there is no real file to download. With your own buckets the download starts here."}
    try:
        url = client.presigned_get(bucket, key, LINK_SECONDS, owner, attachment=name)
    except Exception as e:
        _refuse(e, bucket, "download files")
    return {"status": "ready", "bucket": bucket, "key": key, "name": name, "bytes": int(head.get("ContentLength") or 0),
            "url": url, "seconds": LINK_SECONDS,
            "message": f"{NAMES.visible(name)} downloads to your computer, straight from S3"}


def answer(tool: Any, method: str, path: str, query: dict[str, str], body: bytes,
           read_json: Callable[[bytes], dict[str, Any]]) -> dict[str, Any]:
    """One call of the buttons. The person header was read before this."""
    if path not in PATHS:
        raise NotFound()
    want = "PUT" if path == PART else "POST"
    if method != want:
        raise HttpError(405, f"use {want}")
    if path == PART:
        return part(tool, query, body)
    doc = read_json(body)
    return {DOWNLOAD: download, START: start, FINISH: finish, STOP: stop}[path](tool, doc)
