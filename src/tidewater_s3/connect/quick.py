"""How AWS gets the template: the setup file, which is the template written for this computer, to upload on AWS's
Create stack page (upload_address), with nothing hosted by anyone."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .. import identity as ID
from . import tpl as T
from .errors import ConnectError
from .level import FULL

BAD_REGION = "That is not an AWS region Tidewater can connect."
BAD_ADDRESS = "Tidewater’s own address is not one a link can go back to."
BAD_CERTIFICATE = "This computer’s certificate could not be read. Start this step again."
BAD_ACCOUNT = "That is not an AWS account number. It has exactly 12 digits."
BAD_KEY = "The link back to Tidewater could not be made. Start this step again."
# The setup file's own line, under the template's opening comment.
FILLED_IN = ("Written for one computer: its region, address, certificate and return key are filled in below, so there is nothing "
             "to type on AWS's pages.")

_PEM = re.compile(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----")
_HOST = re.compile(r"https?://[A-Za-z0-9.:\[\]-]+")
_KEY = re.compile(T.RETURN_KEY_PATTERN)
_ACCOUNT = re.compile(r"[0-9]{12}")


def _key(key: str) -> str:
    """The console's return key for this step: written into the stack, so that its link back can be told apart from
    one any web page could send the browser to. Not a password, and nothing to keep secret from AWS."""
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ConnectError(BAD_KEY)
    return key


def one_line(certificate: str) -> str:
    """The certificate with its lines joined by spaces: a page's box keeps no line breaks. The template makes lines
    of it again."""
    text = " ".join(str(certificate or "").split())
    if not _PEM.fullmatch(text):
        raise ConnectError(BAD_CERTIFICATE)
    return text


def _address(address: str) -> str:
    text = str(address or "").strip().rstrip("/")
    try:
        parts = urlsplit(text)
        ok = bool(parts.hostname) and not (parts.path or parts.query or parts.fragment or parts.username)
    except ValueError:
        ok = False
    if not ok or not _HOST.fullmatch(text):
        raise ConnectError(BAD_ADDRESS)
    return text


def region_checked(region: str) -> str:
    """The region as given when Tidewater can connect it, else refused: the role's rules name the standard AWS regions only."""
    # The standard AWS regions only: the role's rules name them, and the other partitions have their own console.
    if not isinstance(region, str) or not ID.REGION_RE.fullmatch(region) or region.startswith(("cn-", "us-gov-",
                                                                                                "us-iso")):
        raise ConnectError(BAD_REGION)
    return region


def account_number(account: Any) -> str | None:
    """The account the setup file is for: exactly twelve digits, as text (a number would lose a leading zero). None:
    not known. The refusal never repeats what was given."""
    if account is None:
        return None
    if not isinstance(account, str) or not _ACCOUNT.fullmatch(account):
        raise ConnectError(BAD_ACCOUNT)
    return account


def parameters(region: str, address: str, certificate: str, *, key: str) -> dict[str, str]:
    """The stack's parameters as the page shows them (also for the template uploaded by hand). key: the console's
    return key for the step (ReturnKey)."""
    return {"BucketRegion": region_checked(region), "TidewaterAddress": _address(address),
            "ComputerCertificate": one_line(certificate), "ReturnKey": _key(key)}


def setup_file(region: str, address: str, certificate: str, *, key: str, account: str | None = None, level: str = FULL) -> str:
    """The setup file (tpl.FILE_NAME): the same template, with this computer's values as each parameter's Default, so
    AWS's "Specify stack details" page comes filled in. It makes exactly what template() makes. account: the
    number of the account the stack is to be made in, when it is known; the file then has a rule that refuses any other
    (tpl.document). Without it the file has no such rule. level: Manage, or View."""
    account = account_number(account)
    values = parameters(region, address, certificate, key=key)
    return T.to_yaml(T.document(defaults=values, account=account, level=level), (*T.head(level=level), "", FILLED_IN))


def upload_address(region: str) -> str:
    """AWS's Create stack page in that region, where the setup file is uploaded. The stack name comes filled in
    (tried by hand; AWS does not document it, so the page also says what to type if the box is empty)."""
    where = region_checked(region)
    return (f"https://{where}.console.aws.amazon.com/cloudformation/home?region={where}"
            f"#/stacks/create/template?stackName={T.STACK_NAME}")
