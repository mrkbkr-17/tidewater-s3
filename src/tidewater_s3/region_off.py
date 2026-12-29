"""An opt-in region that is off for the account, said plainly.

AWS turns its older regions on for every account; the newer ones (opt-in regions) are off until the account turns them on.
A region that is off does not say so: it does not know the account's sign-in, so it answers InvalidToken, InvalidAccessKeyId
or the like, which elsewhere mean a bad sign-in. The region a call reached tells the two apart. AWS's own list of what is on
needs a permission the tool does not have, so the words say "looks turned off" and what to do if it is on.
Nothing here talks to AWS.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

__all__ = ["DEFAULT_ON", "is_off", "note_region", "off_words", "opt_in", "reached", "region_off", "region_trouble"]

# On for every account and never off. AWS has added every commercial region since March 2019 as an opt-in region, so a
# region not listed here is one.
DEFAULT_ON = frozenset({
    "us-east-1", "us-east-2", "us-west-1", "us-west-2", "ca-central-1", "sa-east-1", "eu-central-1", "eu-west-1", "eu-west-2",
    "eu-west-3", "eu-north-1", "ap-south-1", "ap-northeast-1", "ap-northeast-2", "ap-northeast-3", "ap-southeast-1",
    "ap-southeast-2"})
_REGION = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+")
_HOST = re.compile(r"([a-z]{2}(?:-[a-z]+)+-[0-9]+)[.]amazonaws[.]com$")
_OTHER_PARTITIONS = ("cn-", "us-gov-", "us-iso", "eu-isoe-", "eusc-")

# What AWS answers in a region that does not know the sign-in. 400 is S3's answer to HeadBucket, which has no code.
OFF_CODES = frozenset({"InvalidToken", "InvalidAccessKeyId", "InvalidClientTokenId", "UnrecognizedClientException",
                       "OptInRequired", "400"})
NOTED = "TidewaterRegion"      # where note_region keeps the region, in the answer's ResponseMetadata


def opt_in(region: Any) -> bool:
    """Whether this is a region an account turns on before use."""
    return (isinstance(region, str) and _REGION.fullmatch(region) is not None and region not in DEFAULT_ON
            and not region.startswith(_OTHER_PARTITIONS))


def is_off(code: Any, region: Any) -> bool:
    """Whether this error code, from this region, is how a region that is off answers."""
    return code in OFF_CODES and opt_in(region)


def region_trouble(region: str) -> str:
    """What to say of a region that is off."""
    return (f"The region {region} looks turned off for this account. AWS keeps some regions off until you turn them on. Do "
            "that in the AWS console (Account, AWS Regions). If it is on already, sign in again.")


def off_words(code: Any, region: Any) -> str | None:
    """What to say when this error means the opt-in region is off; None for any other error."""
    return region_trouble(region) if is_off(code, region) else None


def note_region(http_response: Any = None, parsed: Any = None, **_: Any) -> None:
    """botocore's after-call event: keeps the region a refused call reached with its answer. botocore follows a bucket to
    its own region by itself, so the client's region is not always the one that refused."""
    if getattr(http_response, "status_code", 0) < 300 or not isinstance(parsed, dict):
        return
    host = _HOST.search(urlsplit(str(getattr(http_response, "url", ""))).hostname or "")
    if host:
        parsed.setdefault("ResponseMetadata", {})[NOTED] = host.group(1)


def reached(e: BaseException | None) -> str:
    """The region a refused call reached, or "" when its answer does not tell."""
    response = getattr(e, "response", None)
    meta = response.get("ResponseMetadata") if isinstance(response, dict) else None
    return str(meta.get(NOTED) or "") if isinstance(meta, dict) else ""


def region_off(e: BaseException | None, asked: str = "") -> str | None:
    """The region that is off, when that is why e failed (looking through its causes); else None. asked: the region the
    call was made for, when the answer does not tell."""
    from .verify import error_code
    seen: set[int] = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        region = reached(e) or asked
        if is_off(error_code(e), region):
            return region
        e = e.__cause__ or e.__context__
    return None
