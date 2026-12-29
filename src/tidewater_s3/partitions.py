"""AWS outside its standard regions, said plainly.

AWS China, AWS GovCloud (US), the AWS European Sovereign Cloud and the isolated regions are partitions of their own:
other accounts, other sign-ins, other addresses and ARNs that start arn:aws-cn: and the like. tw-s3 works in the standard
partition only (settings.REGION_RE). Without the words here, a region or ARN of another partition would read as a typing
error, and a sign-in of such an account as one to renew.
Nothing here talks to AWS.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["arn_partition", "arn_refusal", "partition_name", "region_partition", "region_refusal", "sign_in_refusal"]

STANDARD = "aws"
NAMES = {"aws-cn": "AWS China", "aws-us-gov": "AWS GovCloud (US)", "aws-eusc": "the AWS European Sovereign Cloud",
         "aws-iso": "an isolated AWS cloud"}
# How the region names of each start. An isolated region is like us-iso-east-1, us-isob-east-1 or eu-isoe-west-1.
_STARTS = (("cn-", "aws-cn"), ("us-gov-", "aws-us-gov"), ("eusc-", "aws-eusc"))
_ISOLATED = re.compile(r"[a-z]{2}-iso[a-z]?-")
_REGION = re.compile(r"[a-z]{2,4}(?:-[a-z]+)+-[0-9]{1,2}")
_ARN = re.compile(r"arn:(aws(?:-[a-z]+)*):")


def region_partition(region: Any) -> str:
    """The partition a region of this name is in: "aws" for the standard one, also for a name nobody knows yet (AWS
    adds its new regions there), "" for what is no region name."""
    if not isinstance(region, str) or not _REGION.fullmatch(region):
        return ""
    for start, partition in _STARTS:
        if region.startswith(start):
            return partition
    return "aws-iso" if _ISOLATED.match(region) else STANDARD


def arn_partition(arn: Any) -> str:
    """The partition an ARN names ("aws", "aws-cn", ...), or "" for what is no ARN."""
    found = _ARN.match(arn) if isinstance(arn, str) else None
    return found.group(1) if found else ""


def partition_name(partition: str) -> str:
    """The partition in plain words, or "" for the standard one and for none."""
    if partition in ("", STANDARD):
        return ""
    if partition.startswith("aws-iso"):
        return NAMES["aws-iso"]
    return NAMES.get(partition) or f"another part of AWS ({partition})"


def region_refusal(region: Any) -> str | None:
    """What to say of a region outside the standard ones, or None for any other name."""
    name = partition_name(region_partition(region))
    if not name:
        return None
    return (f"{region} is in {name}, which AWS keeps apart from its standard regions, with accounts and sign-ins of its own. "
            "tw-s3 works in the standard regions only: use one of those, like us-east-1")


def arn_refusal(arn: Any) -> str | None:
    """What to say of an ARN outside the standard regions, or None for any other text."""
    partition = arn_partition(arn)
    name = partition_name(partition)
    if not name:
        return None
    return (f"an ARN that starts arn:{partition}: is in {name}, which AWS keeps apart from its standard regions, with accounts "
            "and sign-ins of its own. tw-s3 works in the standard regions only: use an ARN that starts arn:aws:")


def sign_in_refusal(arn: Any) -> str | None:
    """What to say when the sign-in itself (its ARN, as AWS names it) is outside the standard regions, or None."""
    name = partition_name(arn_partition(arn))
    if not name:
        return None
    return (f"this sign-in is for an account in {name}, which AWS keeps apart from its standard regions, with accounts and "
            "sign-ins of its own. tw-s3 works in the standard regions only. Nothing was read or changed. Use the profile "
            "of an account in the standard regions (--profile NAME)")
