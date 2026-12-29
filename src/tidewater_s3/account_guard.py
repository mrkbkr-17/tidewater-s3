"""The account guard: the settings belong to one AWS account, and a
sign-in for another one (the sandbox's profile with the lab's settings, or the other way round) is refused before
anything is read, kept or changed.

The settings name their account with account_id; without it, the account in role_arn is meant. With neither, any
account is taken, as before. Every command and page finds its account through signed_in (tests/test_account_guard.py
fails on one that does not). Messages show only an account number's last four digits.
"""

from __future__ import annotations

import re
from typing import Any

from . import partitions as PARTITIONS
from . import trouble as TR
from .recipe import PlanRefused
from .settings import Settings


class WrongAccount(PlanRefused):
    """The sign-in is for another account than the settings'."""

    def __init__(self, words: str) -> None:
        super().__init__({"account": words})
        self.words = words


def _in_arn(arn: str) -> str:
    m = re.match(r"arn:aws[\w-]*:iam::([0-9]{12}):", arn or "")
    return m.group(1) if m else ""


def settings_account(settings: Settings, org: bool = False) -> tuple[str, str]:
    """The account the settings are for and the setting that says so, or ("", ""). org: for the role in the
    organization's management account (setup --org-role), which is another account on purpose."""
    if org:
        number = _in_arn(settings.org_role_arn)
        return (number, "org_role_arn") if number else ("", "")
    if settings.account_id:
        return settings.account_id, "account_id"
    number = _in_arn(settings.role_arn)
    return (number, "role_arn") if number else ("", "")


def check_account(settings: Settings, found: str, org: bool = False, also: str = "") -> str:
    """found, when it is the settings' account (or they name none); else WrongAccount (also: one more thing to do)."""
    wanted, key = settings_account(settings, org)
    if wanted and found != wanted:
        raise WrongAccount(f"this sign-in is for the AWS account ending {found[-4:]}, but the settings are for the one "
                           f"ending {wanted[-4:]} ({key}). Nothing was read or changed. Use that account's profile "
                           "(--profile NAME), or the settings file of the account you are signed in to" + also)
    return found


def signed_in(aws: Any, settings: Settings, offline_hint: str = "", org: bool = False, also: str = "") -> str:
    """The signed-in account's number, checked against the settings. NoAws when it cannot be found."""
    found = TR.account(aws, offline_hint)
    if apart := PARTITIONS.sign_in_refusal(getattr(aws, "caller_arn", "")):   # AWS China, GovCloud and the like
        raise WrongAccount(apart)
    return check_account(settings, found, org, also)


def guarded(aws: Any, settings: Settings) -> Any:
    """aws, once its account is checked: for reads that need no account number. Asks AWS only when the settings
    name an account."""
    if settings_account(settings)[0]:
        signed_in(aws, settings)
    return aws


FROM_MANAGEMENT = (". To read the list from the organization's management account on purpose, set org_role_arn to the "
                   "role that reads it there (tw-s3 setup --org-role makes it)")


def may_read_org(aws: Any, own: Any, settings: Settings) -> None:
    """Refuses to read the organization's account list on a sign-in for another account than the settings'. The one
    exception is written in the settings: the management account that org_role_arn names, for somebody who runs
    tw-s3 accounts there on purpose. aws: the tool's access (through role_arn); own: the plain sign-in."""
    if not settings_account(settings)[0]:
        return
    management = settings_account(settings, org=True)[0]
    if management and TR.account(own) == management:
        return
    signed_in(aws, settings, also="" if management else FROM_MANAGEMENT)
