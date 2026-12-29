"""Plain words for AWS trouble, in one place.

The kit names a run-out or missing sign-in, no network, AWS too slow or busy and a missing permission
(tidewater_toolkit.aws). This adds what an S3 tool meets in its regions: an opt-in region not turned on for
the account, a region S3 refuses or answers for another region, a region name that is not one. AWS's own
words are never shown: they can hold a role session's email, another account's number or a key.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterable

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.aws import NO_PERMISSION, WRONG_CLOCK, aws_trouble  # noqa: F401 (NO_PERMISSION is read from here)
from tidewater_toolkit.aws import sign_in_trouble as kit_sign_in_trouble
from tidewater_toolkit.aws import trouble_words as kit_trouble_words
from tidewater_toolkit.cli import NoAws
from tidewater_toolkit.cli import account as kit_account

from . import denies as DENY
from . import door as DOOR
from . import gone as GONE
from .plan import MadeOtherwise
from .region_off import off_words, region_off, region_trouble
from .retries import unclear
from .step_names import step_start

# A write whose answer never came, or did not say.
MAYBE_MADE = "AWS gave no clear answer, so this call may or may not have been made."

# Not the bucket's doing (plan.check_again).
MADE_OTHERWISE = ("What this plan is for is set as it was then, but this tw-s3 makes the plan in another way: an earlier version "
                  "made it, or your settings changed after the plan was made, or what it points to did. Nothing was changed; make "
                  "the plan again and review it.")

CLOCK = WRONG_CLOCK      # the toolkit's words, so a kept code and a fresh refusal read the same
# What AWS answers to a request signed with a wrong time. The last three have other causes too, so for those the clock is
# blamed only when the time in AWS's answer shows it.
CLOCK_CODES = frozenset({"RequestTimeTooSkewed", "RequestExpired", "RequestInTheFuture"})
MAYBE_CLOCK = frozenset({"InvalidSignatureException", "SignatureDoesNotMatch", "AuthFailure"})
CLOCK_OFF_SECONDS = 5 * 60      # AWS's own limit: 5 minutes for most services, 15 for S3

OPT_IN = ("it may be an opt-in region that is not turned on for this account (AWS account settings, "
          "AWS Regions), or the sign-in needs renewing. Turn the region on or sign in again, then try once more")
S3_TROUBLE = {
    # S3's answer in an opt-in region the account has not turned on (and to a damaged session token).
    "InvalidToken": f"AWS did not accept the sign-in in this region: {OPT_IN}.",
    "IllegalLocationConstraintException": ("AWS refused this region: it may be an opt-in region that is not turned "
                                           "on for this account, or one S3 does not offer. Turn it on in the AWS account "
                                           "settings, or pick another region."),
    "InvalidLocationConstraint": "S3 does not take that region for a bucket: check the region name.",
    "AuthorizationHeaderMalformed": "AWS answered for another region than the one asked: check the region name.",
    **dict.fromkeys(("PermanentRedirect", "301", "IncorrectEndpoint", "IllegalLocationConstraint",
                     "InvalidRegion"),
                    "S3 could not use that endpoint. Check the bucket's region and try again."),
    # S3's answer to HeadBucket has no words: a run-out sign-in, or a region it does not name.
    "400": ("S3 refused this without saying why. The sign-in may have run out, or the bucket's region could not be "
            "found: sign in again, then check the bucket's region."),
    "NoSuchBucket": "S3 could not find the bucket. Check its name and account on the Buckets page.",
    **dict.fromkeys(("404", "NotFound", "NoSuchKey", "NoSuchVersion", "ResourceNotFoundException", "NotFoundException",
                     "NoSuchEntity", "NoSuchEntityException", "NoSuchConfiguration", "NoSuchBucketPolicy", "NoSuchUpload",
                     "NoSuchAccessPoint"),
                    "AWS could not find the requested item. Check its name and region, then try again."),
    "BucketAlreadyExists": "That bucket name is taken by another AWS account. Choose another name.",
    "BucketAlreadyOwnedByYou": "This account already owns that bucket. Check the Buckets page before retrying.",
    # Object ownership and ACLs.
    "InvalidBucketAclWithObjectOwnership": ("S3 does not switch ACLs off while the bucket's own ACL gives access to others. Remove "
                                            "those grants (S3 console, the bucket's Permissions tab, Access control list), then "
                                            "try again."),
    "AccessControlListNotSupported": ("ACLs are off for this bucket, so S3 refuses a request that sets one. Leave the ACL out, and "
                                      "give access with tw-s3 grant."),
    # A tag somebody added or changed between the plan's comparison and its write (systemtags.py): nothing was sent.
    "TagsChanged": ("The bucket's tags were changed by something else just now, so they were not written over. Make the plan again "
                    "and review it."),
    "BucketNotEmpty": "The bucket still holds files or versions. Review its contents before trying again.",
    "BucketHasAccessPointsAttached": ("Access points still lead to the bucket, and S3 does not delete it before they are gone. "
                                      "See them with tw-s3 access-point NAME list, remove each one, then try again."),
    **dict.fromkeys(("TemporaryRedirect", "307"),
                    "S3 temporarily redirected the request. Wait a minute and try again."),
    "SignatureDoesNotMatch": "AWS could not verify the request. Check the sign-in and region, then try again.",
    "InvalidAccessKeyId": "AWS did not recognise this sign-in. Sign in again and retry.",
    # Codes a change or a read can meet that had no words.
    **dict.fromkeys(("MalformedPolicy", "MalformedPolicyDocument", "MalformedPolicyDocumentException", "InvalidPolicyDocument"),
                    "AWS did not accept the policy: it may name a role, person or account that is no longer there. Check "
                    "who it names, then try again."),
    **dict.fromkeys(("InvalidArgument", "InvalidRequest", "InvalidParameter", "InvalidParameterValue",
                     "InvalidParameterValueException", "InvalidParameterException", "InvalidInput", "InvalidInputException",
                     "InvalidRequestException", "ValidationException", "ValidationError", "BadRequest", "BadRequestException",
                     "MalformedXML", "InvalidTag", "ParamValidationError"),
                    "AWS did not accept a value in this request. Check the values you gave, then try again."),
    **dict.fromkeys(("LimitExceeded", "LimitExceededException", "TooManyBuckets", "ServiceQuotaExceeded",
                     "ServiceQuotaExceededException", "TooManyConfigurations"),
                    "The account has reached one of AWS's limits. Remove what is no longer needed, or ask AWS for a higher "
                    "limit (Service Quotas in the AWS console), then try again."),
    **dict.fromkeys(("Conflict", "409", "ConflictException", "ConcurrentModification", "ConcurrentModificationException",
                     "InvalidBucketState", "DeleteConflict", "EntityAlreadyExists", "AlreadyExistsException",
                     "ResourceAlreadyExistsException", "ResourceInUseException", "PreconditionFailed", "412"),
                    "Something already there is in the way, or it was changed meanwhile. Look at what is there now, then "
                    "try again."),
    **dict.fromkeys(("MethodNotAllowed", "405", "NotImplemented", "501", "UnsupportedOperationException"),
                    "AWS does not offer this here. Check the kind of bucket and its region, or leave this out."),
    # The bucket's KMS key cannot be used.
    **dict.fromkeys(("DisabledException", "KMS.DisabledException"),
                    "The bucket's KMS key is disabled, so S3 cannot read its files or take new ones until it is turned on. "
                    "Turn it on in the KMS console (or with aws kms enable-key), then try again."),
    **dict.fromkeys(("KMSInvalidStateException", "KMS.KMSInvalidStateException"),
                    "The bucket's KMS key cannot be used in its current state: it may be pending deletion, without its key "
                    "material or cut off from its key store. Look at the key in the KMS console, put right what it names, then "
                    "try again."),
    "KMS.NotFoundException": ("The bucket's KMS key is gone (deleted or never there), so files encrypted with it cannot be "
                              "read and S3 refuses new ones. Use another key in the bucket's settings, then try again."),
    "KMS.AccessDeniedException": ("The bucket's KMS key belongs to another AWS account or does not let this sign-in use it. "
                                  "Ask the key's owner to allow it, or use another key, then try again."),
    **dict.fromkeys(("BadDigest", "InvalidDigest", "XAmzContentSHA256Mismatch", "XAmzContentChecksumMismatch"),
                    "The data was damaged on its way to AWS. Run the same command again."),
    **dict.fromkeys(("OptInRequired", "NotSignedUp", "SubscriptionRequiredException"),
                    "This account has not turned on that AWS service or region. Turn it on in the AWS console, then try again."),
    "TagKeysNotFoundException": ("AWS Billing does not know that tag yet: it can take a day after its first use. Try again "
                                 "tomorrow."),
    # S3's own limits, for what no check here caught first.
    "KeyTooLongError": "The name is longer than S3 takes: at most 1,024 bytes with its folders. Use a shorter one, then try again.",
    "EntityTooLarge": ("The file, or a part of it, is larger than S3 takes in one request (5 GB). Send it in parts, as tw-s3 put "
                       "does by itself, then try again."),
    "MetadataTooLarge": "The file's metadata is over S3's limit of 2 KB. Shorten it, then try again.",
    "RequestHeaderSectionTooLarge": ("The file's tags, metadata and headers are together over S3's limit of 8 KB for one request. "
                                     "Shorten them, then try again."),
    "InvalidObjectState": "The file is archived. Restore it from the archive first, then try again.",
    "AWSOrganizationsNotInUseException": ("This account is not in an organization in AWS Organizations. Sign in to the "
                                          "organization's management account."),
    # Disconnect from AWS while something was under way (door.py): stopped here, before the call was sent.
    DOOR.CODE: DOOR.WORDS,
    # Turned off for now (paused.py): nothing was sent.
    DOOR.OFF_CODE: DOOR.OFF,
    # The packaged service with no sign-in saved for it: never the role of the machine it runs on (door.py).
    DOOR.NOT_CONNECTED_CODE: DOOR.NOT_CONNECTED,
    # Tidewater's own way into AWS (gone.py): the codes a plan's result or a kept check holds.
    **GONE.CODES,
    # botocore, before anything is sent.
    "SSLError": ("The secure connection to AWS broke or was not accepted: check the network, and any proxy or VPN that looks "
                 "into connections, then try again."),
    "InvalidRegionError": "That is not an AWS region name, like us-east-1: check the region in the settings.",
    "NoRegionError": "No AWS region was given: name one in the settings (regions).",
}


# S3's answers when the bucket's KMS key cannot be used.
KMS_REFUSED = frozenset({"DisabledException", "KMS.DisabledException", "KMSInvalidStateException",
                         "KMS.KMSInvalidStateException", "KMS.NotFoundException", "KMS.AccessDeniedException"})

ALIASES = {
    **dict.fromkeys(("403", "Forbidden", "AllAccessDisabled", "UnauthorizedException"),
                    "AccessDenied"),
    **dict.fromkeys(("429", "500", "503", "TooManyRequests", "RequestThrottled", "RequestThrottledException",
                     "ThrottledException", "ServiceUnavailableException", "InternalServerError", "OperationAborted",
                     "EC2ThrottledException", "BandwidthLimitExceeded", "InternalFailure", "InternalServerException",
                     "InternalServiceError", "InternalServiceException", "KMSInternalException", "ServiceFailure",
                     "ServiceFailureException", "502", "504"), "Throttling"),
    **dict.fromkeys(("HTTPClientError", "ResponseStreamingError", "IncompleteReadError", "ResponseParserError",
                     "ConnectionResetError", "ConnectionAbortedError", "BrokenPipeError"), "ConnectionClosedError"),
    "TimeoutError": "RequestTimeout",
    "ProxyConnectionError": "EndpointConnectionError",
    "TokenRefreshRequired": "ExpiredToken",
    "408": "RequestTimeout",
    "no answer": "RequestTimeout",      # this tool's own word in a kept check, when AWS gave none
    **dict.fromkeys(("UnrecognizedClientException", "InvalidSignatureException", "IncompleteSignature"), "InvalidClientTokenId"),
}

# For an answer nobody gave words: never AWS's code by itself, and still a step. CloudTrail keeps the code.
UNKNOWN = ("The reason is not one tw-s3 knows. Try again in a minute; if it stays, look for the call in CloudTrail's Event "
           "history in the AWS console, which gives AWS's own reason.")

# The toolkit's words that name no step.
KIT_STEPS = {"Could not reach AWS: no network, or the region's address does not answer.": " Check the network, then try again.",
             "That AWS profile is not in the AWS config on this machine.":
                 " Check its name (aws configure list-profiles), then try again."}
OWN_REFUSED = ("Your own sign-in may not do that here. Ask the bucket's owner for access (tw-s3 grant, or the Access card), then "
               "try again.")


# When no answer came, by botocore's exception name. The toolkit has one sentence for a slow answer, and it says that a change may have
# been made. S3's commands say themselves what was changed and what was not, so that sentence would contradict them.
NO_ANSWER = {
    "EndpointConnectionError": "Could not reach AWS: no network, or the region's address does not answer.",
    "ConnectTimeoutError": "Could not reach AWS in time: check the network.",
    "ReadTimeoutError": "AWS did not answer in time: check the network and try again.",
    "ConnectionClosedError": "The connection to AWS closed early: check the network and try again.",
}


def no_answer(e: BaseException) -> str | None:
    """S3's words for a call that got no answer, None for any other error."""
    return next((NO_ANSWER[kind.__name__] for kind in type(e).__mro__ if kind.__name__ in NO_ANSWER), None)


# The toolkit's words for a sign-in that ran out. A kept check of an older version may hold one of its earlier sentences.
SIGN_IN_RAN_OUT = re.compile(r"The AWS sign-in(?: on this machine)? has run out\. Sign in again "
                             r"\(for an SSO profile: aws sso login --profile (?P<name>NAME)\)(?P<then>,? (?:and|then) try once more)")


def _clock_gap(e: BaseException) -> float | None:
    """Seconds this computer's clock is ahead of AWS's (behind: below 0), by the date on AWS's answer; None when it has none."""
    response = getattr(e, "response", None)
    meta = response.get("ResponseMetadata") if isinstance(response, dict) else None
    headers = meta.get("HTTPHeaders") if isinstance(meta, dict) else None
    said = headers.get("date") if isinstance(headers, dict) else None
    try:
        return time.time() - parsedate_to_datetime(str(said)).timestamp() if said else None
    except (TypeError, ValueError, OverflowError):
        return None


def _length(seconds: float) -> str:
    if seconds >= 36 * 3600:
        return f"{round(seconds / 86400):,} days"
    return f"{round(seconds / 3600)} hours" if seconds >= 90 * 60 else f"{round(seconds / 60)} minutes"


def clock_words(e: BaseException) -> str | None:
    """Plain words when AWS refused a call because this computer's clock is wrong, with how far it is off when AWS's
    answer tells; None for anything else. Looks through the error's causes."""
    seen: set[int] = set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code = error_code(cur)
        if code in CLOCK_CODES or code in MAYBE_CLOCK:
            gap = _clock_gap(cur)
            if gap is not None and abs(gap) > CLOCK_OFF_SECONDS:
                return (f"This computer's clock is about {_length(abs(gap))} {'ahead of' if gap > 0 else 'behind'} AWS's, so AWS "
                        "refuses what it sends. Set the clock right (turn on setting the time automatically), then try again.")
            if code in CLOCK_CODES:
                return CLOCK
        cur = cur.__cause__ or cur.__context__
    return None


def sign_in_trouble(e: BaseException) -> str | None:
    """The toolkit's words for trouble with the sign-in, but a wrong clock is named as that, and no answer in S3's words."""
    return clock_words(e) or no_answer(e) or kit_sign_in_trouble(e)


def trouble_words(code: str, region: Any = "") -> str | None:
    """Plain words for one error code (as kept in a check or a plan's results), or None. region: where AWS gave it, when
    known: an opt-in region that is off is then named as that."""
    return off_words(code, region) or kit_trouble_words(ALIASES.get(code, code)) or S3_TROUBLE.get(code)


def code_words(code: str | None, region: Any = "") -> str:
    """Plain words with a step for any error code, known or not. Every message uses this or why(), never the code itself;
    the code stays in --json's own fields (error, code), which are for scripts."""
    return trouble_words(str(code or ""), region) or UNKNOWN


def why(e: BaseException) -> str:
    """Plain words with a step for any failed AWS call (see code_words)."""
    return words(e) or (str(e) if isinstance(e, NoAws) else UNKNOWN)     # NoAws is in plain words already


def own_code_words(code: str | None) -> str:
    """code_words for a call made on the person's own sign-in (the files commands): the tool's role has no part in it."""
    found = code_words(code)
    return OWN_REFUSED if found == NO_PERMISSION else found


def own_why(e: BaseException) -> str:
    """why for a call made on the person's own sign-in."""
    if (denied := DENY.read(e)) and not sign_in_trouble(e):
        return DENY.refusal_words(denied, own=True)
    found = why(e)
    return OWN_REFUSED if found == NO_PERMISSION else found


def words(e: BaseException) -> str | None:
    """Plain words for why an AWS call failed, or None when it is not trouble we can name (a refusal on its
    merits, a bug). Looks through the error's causes."""
    if off := region_off(e):        # before the sign-in: a region that is off answers as if the sign-in were bad
        return region_trouble(off)
    found = sign_in_trouble(e)
    if not found and (denied := DENY.read(e)):      # AWS said why: a deny, or the permission that is missing
        return DENY.refusal_words(denied)
    found = found or aws_trouble(e)
    if found:
        return found + KIT_STEPS.get(found, "")
    seen: set[int] = set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        for name in (error_code(cur), *(k.__name__ for k in type(cur).__mro__)):
            if message := trouble_words(name):
                return message
        cur = cur.__cause__ or cur.__context__
    return None


def tries(e: BaseException) -> str:
    """" It was tried 3 times." when AWS turned a call down again and again (botocore counts the tries), else ""."""
    again = ((getattr(e, "response", None) or {}).get("ResponseMetadata") or {}).get("RetryAttempts") or 0
    return f" It was tried {again + 1} times." if again else ""


def with_words(e: BaseException, text: str) -> str:
    """text, then why in plain words and what to do ("Could not read X. AWS was busy ...")."""
    return f"{text} {why(e)}"


def explain(text: str, codes: Iterable[str], region: Any = "") -> str:
    """Explain each known problem once, even when several buckets reported it. region: where they all came from."""
    messages = dict.fromkeys(code_words(code, region) for code in codes if code)
    return " ".join([text.rstrip(".") + ".", *messages]) if messages else text


def stopped(operation: str | None, code: str | None, tail: str, earlier: bool = False,
            then: str = "plan again", reason: str = "", unknown: bool = False) -> str:
    """Why an apply stopped at a failed write, the step named in plain words (step_names). reason: why in plain words, when more is known than the code says. tail: what to say when AWS clearly did not make it. An unclear answer
    (no answer in time, an error inside AWS) never says that nothing was changed: the call may have been made.
    earlier: whether calls before it were made. then: what to do once the person has looked. unknown: an earlier try of the call
    may have arrived, whatever the last one's code says (retries.perhaps_made)."""
    if unknown or unclear(code):
        return (f"{step_start(operation)} failed. {MAYBE_MADE} {'Calls before it were made. ' if earlier else ''}"
                f"Wait a minute, look at what is there now, then {then}.")
    if not earlier:
        tail = nothing_made(tail, operation)
    return f"{step_start(operation)} failed. {reason or code_words(code)}{' ' + tail if tail else ''}"


CALLS_BEFORE = "Calls before it were made; "


def nothing_made(tail: str, operation: str | None = None) -> str:
    """The tail of a message for an apply that stopped at its very first call, which AWS clearly did not make: it must not
    speak of calls before it."""
    if tail.startswith(CALLS_BEFORE):
        tail = "Nothing was changed; " + tail.removeprefix(CALLS_BEFORE).replace("plan again to finish", "plan again").replace(
            "make the plan again to finish", "plan again")
        if operation in ("CreateBucket", "CreateAccessPoint"):     # nothing is there to resume
            tail = tail.replace(" with resume", "")
        return tail
    return "Nothing was changed." if tail in ("Nothing else was changed.", "No further changes made.") else tail


def recheck(e: BaseException, fallback: str) -> str:
    """A failed AWS read does not establish that the settings changed, nor does a plan an earlier version made."""
    if isinstance(e, MadeOtherwise):
        return MADE_OTHERWISE
    reason = words(e)
    return f"The current settings could not be read to recheck the plan. Nothing was changed. {reason}" if reason else fallback


# ---------------------------------------------------------------------------------------- for a support case
# AWS Support asks for the request ID (and for S3 the extended one, x-amz-id-2) and the time of a refused call. They are
# kept under details, never in the main words. Only an ID's own letters are
# taken: anything else in that place of an answer is left out, so no AWS words come through it.
_SUPPORT_ID = re.compile(r"[A-Za-z0-9+/=_.:-]{4,200}")


def _support_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _SUPPORT_ID.fullmatch(value) else None


def _support_time(headers: dict[str, Any], now: Callable[[], float]) -> str:
    """When AWS answered, by its own Date header, else now; UTC, to the second."""
    said = headers.get("date")
    try:
        at = parsedate_to_datetime(str(said)) if said else None
    except (TypeError, ValueError, OverflowError):
        at = None
    if at is None or at.tzinfo is None:
        at = datetime.fromtimestamp(now(), timezone.utc)
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def support(e: BaseException | None, now: Callable[[], float] = time.time) -> dict[str, str] | None:
    """{"request_id", "extended_request_id" (when AWS gave one), "at"} of the AWS answer behind e, looking through its
    causes; None when no AWS answer with a request ID is there (no network, a refusal of the tool's own)."""
    seen: set[int] = set()
    cur = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        kept = getattr(cur, "support", None)
        if isinstance(kept, dict) and kept.get("request_id"):
            return kept
        response = getattr(cur, "response", None)
        meta = response.get("ResponseMetadata") if isinstance(response, dict) else None
        if isinstance(meta, dict):
            headers = meta.get("HTTPHeaders") if isinstance(meta.get("HTTPHeaders"), dict) else {}
            request_id = _support_id(meta.get("RequestId") or headers.get("x-amz-request-id")
                                     or headers.get("x-amzn-requestid"))
            if request_id:
                found = {"request_id": request_id}
                if extended := _support_id(meta.get("HostId") or headers.get("x-amz-id-2")):
                    found["extended_request_id"] = extended
                found["at"] = _support_time(headers, now)
                return found
        cur = cur.__cause__ or cur.__context__
    return None


def support_words(found: dict[str, str] | None) -> str:
    """The details line: "For a support case: AWS request ID ..., extended request ID ..., 2026-12-21 18:25:22 UTC."."""
    if not found:
        return ""
    parts = [f"AWS request ID {found['request_id']}"]
    if found.get("extended_request_id"):
        parts.append(f"extended request ID {found['extended_request_id']}")
    at = str(found.get("at") or "")
    if at:
        parts.append(at.replace("T", " ").replace("Z", " UTC"))
    return "For a support case: " + ", ".join(parts) + "."


def with_support(doc: dict[str, Any], found: dict[str, str] | None) -> dict[str, Any]:
    """doc with "details" (the words) and "support" (the fields, for scripts) when there is an AWS answer to name."""
    if found:
        doc["details"] = support_words(found)
        doc["support"] = dict(found)
    return doc


def with_case(details: str | None, e: BaseException | None) -> str | None:
    """A page line's details, then the support line of the AWS answer behind e. For a part of a page that could not be read
    while the page still shows: the line's value says why, and the request ID and time stay under details, never in the
    value. Unchanged when no AWS answer named a request ID."""
    case = support_words(support(e))
    if not case:
        return details
    return f"{details.rstrip('. ')}. {case}" if details and details.strip() else case


def row_support(row: dict[str, Any], e: BaseException | None) -> dict[str, Any]:
    """An error row ({bucket, region, error}) of a check or of the access-log pass, with "details" and "support" when AWS
    answered the call it could not make."""
    return with_support(row, support(e))


class Noting:
    """A client that remembers the last refused call's support details; a later call that works forgets them, so they
    belong to what stopped the work. Everything else is the client's own. heard: shared by the clients of one apply; its
    "refusal" is what AWS said of the last refused call (denies.read), as a run of calls keeps only the code."""

    def __init__(self, client: Any, heard: dict[str, Any] | None = None) -> None:
        self.__dict__["_client"] = client
        self.__dict__["heard"] = {} if heard is None else heard
        self.__dict__["last"] = None        # (AWS's code, support details) or None

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if name.startswith("_") or not callable(attr) or isinstance(attr, type):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                answer = attr(*args, **kwargs)
            except Exception as e:
                found = support(e)
                self.__dict__["last"] = (error_code(e), found) if found else None
                self.heard["refusal"] = DENY.read(e)
                raise
            self.__dict__["last"] = None
            self.heard["refusal"] = None
            return answer
        return call

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._client, name, value)


def account(aws: Any, offline_hint: str = "") -> str:
    """The signed-in account ID, or NoAws in plain words. The kit says "Could not reach AWS ... (ClientError).
    Sign in" for any answer it does not know, a busy AWS or a refused lookup too; this says why."""
    try:
        return kit_account(aws, offline_hint)
    except NoAws as e:
        cause = e.__cause__
        if isinstance(cause, GONE.ConnectionGone):
            raise NoAws(str(cause)) from cause
        if cause is not None and (clock := clock_words(cause)):
            raise NoAws(clock) from cause
        if off := region_off(cause):
            raise NoAws(f"Could not find the signed-in account. {region_trouble(off)}") from cause
        tail = f" ({offline_hint}.)" if offline_hint else ""
        if cause is not None and (silent := no_answer(cause)):
            raise NoAws(f"Could not reach AWS to find the account. {silent}{tail}") from cause
        if cause is None or sign_in_trouble(cause):
            raise
        reason = words(cause) or "Sign in again, then try once more."
        raise NoAws(f"Could not find the signed-in account. {reason}{tail}") from cause
