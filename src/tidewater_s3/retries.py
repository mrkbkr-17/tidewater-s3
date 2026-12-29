"""What may be sent to AWS again, in one place.

Reads are tried again by botocore's standard retries: RETRIES and CALL_LIMITS say how often and how long, with a random wait
that doubles and never passes 20 seconds. Those retries make no difference between a read and a write: a timeout or
a 500 is sent again whatever the call, though AWS may have made it the first time. For a call that makes something
(a key, a file version, a copy job) that is a second one; for one that deletes, a "not there" that hides the success.

So every live client gets one more rule (careful): a write that may not be safe to make twice is sent again only when
AWS clearly did not make it (throttled, or never reached). When the answer is unclear it stops, and the person is
told that it may or may not have been made.

And one for AWS not answering at all (Pause): the limits are for one call, and a
check asks several for each bucket, so in a large account a silent AWS kept it waiting for hours. After SILENT_CALLS
calls in a row without an answer from a service in a region, reads there fail at once for PAUSE_SECONDS, with the same
error and words, and then one is tried again. Nothing here talks to AWS.
"""

from __future__ import annotations

import copy
import random
import threading
import time
from typing import Any

from .region_off import note_region

# Three tries in all (botocore's max_attempts counts only the tries after the first). 5 s to connect and 30 s for an answer are generous for settings, lists and numbers
# (botocore's own are 60 s, 60 s and up to 5 tries).
RETRIES = {"mode": "standard", "total_max_attempts": 3}
CALL_LIMITS = {"connect_timeout": 5, "read_timeout": 30}

WAIT_AT_MOST = 20        # seconds, as botocore's own

# Each of these calls has had its three tries, so this is six requests in a row with no answer.
SILENT_CALLS = 2
PAUSE_SECONDS = 30

# SimulatePrincipalPolicy only asks AWS what a role or user may do; it changes nothing.
READS = ("Get", "List", "Describe", "Head", "Lookup", "AssumeRole", "SimulatePrincipalPolicy")
# Writes that leave the same result when made twice: a whole setting put again, a setting removed again, tags, one
# numbered part of an upload, an upload stopped again. A write not named here is taken as not safe.
SAFE_WRITES = frozenset({
    "DeleteBucketCors", "DeleteBucketReplication", "DeleteBucketIntelligentTieringConfiguration",
    "DeleteBucketInventoryConfiguration", "DeleteBucketMetricsConfiguration", "TagResource", "UntagResource",
    "UploadPart", "UploadPartCopy", "AbortMultipartUpload", "CreateSession"})
NOT_SAFE_PUTS = frozenset({"PutObject"})      # a second version of the file

# AWS turned the call down before doing anything: safe to send again, whatever it is.
THROTTLED = frozenset({
    "Throttling", "ThrottlingException", "ThrottledException", "RequestThrottled", "RequestThrottledException",
    "TooManyRequestsException", "TooManyRequests", "RequestLimitExceeded", "BandwidthLimitExceeded", "SlowDown",
    "LimitExceededException", "EC2ThrottledException", "429"})
NOT_SENT = frozenset({"ConnectTimeoutError", "EndpointConnectionError", "ProxyConnectionError"})
# Nothing heard from AWS at all: what Pause counts.
SILENT = frozenset({"ReadTimeoutError", "ConnectTimeoutError", "EndpointConnectionError"})
# No answer, or one that does not say whether the call was made (error codes and botocore's exception names).
UNCLEAR = frozenset({
    "ReadTimeoutError", "ConnectionClosedError", "HTTPClientError", "ResponseStreamingError", "IncompleteReadError",
    "InternalError", "InternalFailure", "InternalServerError", "InternalServerException", "InternalServiceError",
    "InternalServiceException", "KMSInternalException", "ServiceFailure", "ServiceFailureException",
    "ServiceUnavailable", "ServiceUnavailableException", "RequestTimeout", "RequestTimeoutException",
    "500", "502", "503", "504",
    # A secure connection that broke, an answer cut short, and the system's own errors for a dropped connection: each can
    # come after AWS took the call.
    "SSLError", "ResponseParserError", "ConnectionError", "ConnectionResetError", "ConnectionAbortedError", "BrokenPipeError",
    "TimeoutError"})


# Never S3's accelerated address, whatever the AWS profile says (its s3 section can set use_accelerate_endpoint = true):
# it costs extra per GB, S3 refuses it for a bucket without acceleration, and a name with dots cannot use it at all.
NO_ACCELERATE = {"use_accelerate_endpoint": False}


def call_limits(**more: Any) -> Any:
    """botocore's Config with this tool's time limits and tries, never S3's accelerated address. more: other Config
    settings."""
    from botocore.config import Config
    s3 = {**(more.pop("s3", None) or {}), **NO_ACCELERATE}
    return Config(**CALL_LIMITS, retries=dict(RETRIES), s3=s3, **more)     # a copy: botocore writes in it


def is_read(operation: str) -> bool:
    """Whether the call only asks: by the start of its name (READS)."""
    return operation.startswith(READS)


def repeatable(operation: str, has_token: bool = False) -> bool:
    """Whether making this call twice does no harm. has_token: AWS knows a repeat by the request's own token
    (botocore fills it in once, before the first try)."""
    return (has_token or is_read(operation) or operation in SAFE_WRITES
            or (operation.startswith("Put") and operation not in NOT_SAFE_PUTS))


def unclear(code: str | None) -> bool:
    """Whether a failed write with this error code may have been made all the same."""
    return code in UNCLEAR


def perhaps_made(entry: dict[str, Any]) -> bool:
    """Whether a call's entry (toolkit apply.run_calls) is of a failed write that may have been made all the same. The code is of
    the last try only: the toolkit marks an entry "unknown" when an earlier try may have arrived."""
    return bool(entry.get("unknown")) or unclear(entry.get("error"))


def passing(code: str | None) -> bool:
    """Whether this error code is trouble that waiting may end: AWS busy, not reached, or without a clear answer."""
    return code in THROTTLED or code in NOT_SENT or code in UNCLEAR


def wait_before(again: int) -> float:
    """Seconds to wait before trying again for the again-th time (1, 2 ...), as botocore does for a busy AWS: up to 1, 2, 4 ...
    with some chance in it, so that many callers do not come back together."""
    return min(2 ** (again - 1), WAIT_AT_MOST) * random.uniform(0.5, 1)


def stop_blind_repeat(response: Any = None, operation: Any = None, caught_exception: Any = None, **_: Any) -> None:
    """botocore's needs-retry event: raises the failure as it is, so it is not sent again, when the call may have
    been made and is not safe to make twice. Returns None otherwise: the standard retries decide."""
    if operation is None or repeatable(operation.name, bool(operation.idempotent_members)):
        return
    if caught_exception is not None:
        if not any(k.__name__ in NOT_SENT for k in type(caught_exception).__mro__):
            raise caught_exception
        return
    if response is None:
        return
    http, parsed = response
    code = str((parsed.get("Error") or {}).get("Code") or "")
    if code not in THROTTLED and (http.status_code >= 500 or code in UNCLEAR):
        from botocore.exceptions import ClientError
        raise ClientError(parsed, operation.name)


class Pause:
    """Reads fail at once for a while after calls in a row without an answer, per service and region. Any answer, a
    refusal too, ends the count. Writes always go out: an apply stops at its first failed one anyway."""

    def __init__(self) -> None:
        self._lock = threading.Lock()          # pages read in several threads
        self._silent: dict[tuple[str, str], tuple[int, float, Exception]] = {}   # calls in a row, when, the last error

    @staticmethod
    def _place(event_name: str, context: Any) -> tuple[str, str]:
        return event_name.split(".")[1], str((context or {}).get("client_region"))

    def before(self, event_name: str, model: Any, context: Any = None, **_: Any) -> None:
        """botocore's before-call event: an error raised here is the call's, with nothing sent and no tries."""
        with self._lock:
            calls, at, error = self._silent.get(self._place(event_name, context), (0, 0.0, None))
        if error is not None and calls >= SILENT_CALLS and is_read(model.name) and time.monotonic() - at < PAUSE_SECONDS:
            raise copy.copy(error)     # a copy: threads would share one traceback

    def failed(self, event_name: str, exception: Exception, context: Any = None, **_: Any) -> None:
        """botocore's after-call-error event: the call ended in an exception, after its tries."""
        if any(k.__name__ in SILENT for k in type(exception).__mro__):
            place = self._place(event_name, context)
            with self._lock:
                calls = self._silent[place][0] if place in self._silent else 0
                self._silent[place] = (calls + 1, time.monotonic(), copy.copy(exception))

    def answered(self, event_name: str, context: Any = None, **_: Any) -> None:
        """botocore's after-call event: AWS answered, whatever it said."""
        with self._lock:
            self._silent.pop(self._place(event_name, context), None)


def add_rule(events: Any) -> None:
    """Add the rules to botocore's events: a session's (for every client it makes after this) or one client's."""
    events.register_first("needs-retry", stop_blind_repeat, unique_id="tidewater-s3-no-blind-repeat")
    pause = Pause()
    events.register_first("before-call", pause.before, unique_id="tidewater-s3-pause-before")
    events.register_first("after-call-error", pause.failed, unique_id="tidewater-s3-pause-failed")
    events.register_first("after-call", pause.answered, unique_id="tidewater-s3-pause-answered")
    events.register_first("after-call", note_region, unique_id="tidewater-s3-note-region")


def careful(client: Any) -> Any:
    """Add the rule to one boto3 client. A stand-in client (tests, sample mode) is left as it is."""
    from botocore.client import BaseClient
    if isinstance(client, BaseClient):
        add_rule(client.meta.events)
    return client


def careful_session(session: Any) -> Any:
    """The rule, the time limits and the retries for every client this boto3 session makes after this. A stand-in
    session is left as it is."""
    from botocore.session import Session
    inner = getattr(session, "_session", None)     # boto3 has no public way to set a default client config
    if isinstance(inner, Session):
        add_rule(inner.get_component("event_emitter"))
        if inner.get_default_client_config() is None:
            inner.set_default_client_config(call_limits())
    return session
