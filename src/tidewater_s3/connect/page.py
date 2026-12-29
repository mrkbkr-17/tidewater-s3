"""S3's own page in the console, before it is on and while it is turned on: the words of the seven steps and the five
calls behind them, under /v1/setup/page (the console's contract, docs/console-plugins.md, "The tool's page and its setup in
seven steps"; the manifest says setup_page).

    GET  /v1/setup/page                                              -> the words, and whether S3 is on. Never asks AWS
    POST /v1/setup/page/file   {level, region, address, return_key, change} -> {text}
    POST /v1/setup/page/part   {level, region?}                      -> S3's part of one setup file for all tools (part.py). Only a
                                                                        console with its setting one_setup_file on asks for it
    POST /v1/setup/page/parse  {value}                               -> {account, region, stack}
    POST /v1/setup/page/test   {value, level}                        -> {checks, try?}; the only one that reaches AWS
    POST /v1/setup/page/save   {value, level}                        -> {saved: true}

parse, test and save take joint: true when the console made one stack for all tools (routes.given).

The console draws the page and keeps the person's place; nothing is kept here before save. The role, the stack, the value and
the three tests are Connect AWS's own (routes.py), so an older console, which runs the setup step aws-connect, ends with the
same connection. S3 has two levels (level.py): View, which only reads, and Manage, the role it has always had. docs/setup-levels.md has the
shape. The value AWS sends back says which one the stack has, and that wins over the person's pick.
"""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from tidewater_toolkit.serve import HttpError, NotFound

from .. import identity as ID
from ..settings import Settings
from . import checks as CHECKS
from . import leave as LEAVE
from . import level as L
from . import part as PART
from . import quick as QUICK
from . import routes as ROUTES
from . import tpl as T
from .errors import ConnectError

PREFIX = "/v1/setup/page"
NAMES = ("file", "part", "parse", "test", "save")
PATHS = (PREFIX, *(f"{PREFIX}/{name}" for name in NAMES))
FILE_NAME = "tidewater-s3-setup.yaml"
VALUE_OUTPUT = "ConnectionValue"        # the contract's name for the output with the value alone (tpl.CONNECTION before)
# The console waits 30 seconds for the tests. A role made just now can take a few seconds to work.
WAIT_SECONDS = 8.0

LEVEL = L.FULL
NO_LEVEL = "Pick what Tidewater may do first."
NOT_CHANGE = "Say whether the stack is there already with true or false."
NO_STACK = "S3 was not connected with a setup file, so there is no stack to change."
JOINT_STACK = "S3 is in one stack with your other tools. S3’s own setup file would take them out, so make the file for all tools."
OTHER_REGION = "S3’s stack is in another region. Start this step again."

LEVELS = (
    {"value": L.LOOK, "title": L.TITLES[L.LOOK],
     "text": "It sees your buckets and what they cost. It can’t change anything.",
     "allows": "The role can only read: your buckets’ settings, tags and sizes, the history of changes, and your roles, users, groups and "
               "private networks. If you use IAM Identity Center, also names, email addresses and other contact details. AWS blocks it from "
               "opening a file.",
     "lead": "It sees your buckets and what they cost. It can’t change anything.",
     "list": [{"name": "Buckets", "text": "Every bucket, its size and its settings."},
              {"name": "Costs and changes", "text": "What each bucket costs, and the history of changes."},
              {"name": "Who can open them", "text": "It reads your roles, users, groups and private networks for this."}],
     "end": "It can’t create, change or delete a bucket.",
     "cost": "Cost: about 1 cent a month for each bucket."},
    {"value": L.FULL, "title": L.TITLES[L.FULL], "suggested": True,
     "text": "Everything in “View”, and it creates buckets and manages their settings.",
     "allows": "The role can change the settings of any bucket in the account, also ones Tidewater didn’t make. AWS blocks it from "
               "opening, copying, changing or deleting a file itself. But a clean-up rule it sets makes AWS remove old files, and a "
               "rule about who may use a bucket can let someone else open or change them.",
     "lead": "Everything in “View”, and it creates buckets and manages their settings.",
     "list": [{"name": "Create buckets", "text": "Private and encrypted."},
              {"name": "Manage their settings", "text": "For the buckets it made, and any you ask it to take over."},
              {"name": "Delete a bucket", "text": "Only when it’s empty."}],
     "cost": "Cost: about $1 a month, plus about 1 cent for each bucket Tidewater manages, and AWS’s normal price for the files you store."})
NEVER = tuple({"name": name, "text": ""} for name in (
    "Open, copy, change or delete your files itself", "Change the rest of your account", "See your AWS password"))
AWS_ALLOWS = (
    "With “Manage”, AWS lets Tidewater change the settings of every bucket in this account. Tidewater itself only changes the buckets it "
    "made, and any you ask it to take over. Some settings affect files: clean-up rules remove old ones, and access rules decide who can "
    "open them.",
    "At both levels, it can read the names, email addresses and other contact details of the people in IAM Identity Center, if your "
    "account uses it.")

CAN = (
    ("Create buckets, and manage their settings",
     "Private, encrypted, versions kept. It can also change who may use a bucket, when you agree to it in the console."),
    ("Show sizes, costs and the history of changes", "Numbers and settings that AWS reports about your buckets."),
    ("Change the settings of any bucket in your account",
     "Who may use it, public access, encryption and clean-up rules, which tell AWS when to remove old files. AWS allows this on every "
     "bucket. Tidewater itself does it only on buckets it made, and on any you ask it to take over."),
    ("Turn request numbers on or off", "AWS charges for them while they’re on. You see the price before you say yes."),
    ("Delete a bucket, only when it’s empty", "AWS itself refuses to delete a bucket that still has files in it."),
    ("See your roles, users and private networks (VPCs)",
     "Their names, to offer them in a list. Also what each user, group and role may do, and the rules of your encryption keys, to show "
     "who can open a bucket. It can’t change them, except the rules of the key it uses for your buckets."),
    ("Read the people and groups in IAM Identity Center, if your account uses it",
     "Names, email addresses and other contact details, and who is in which group. It can’t change them."),
)
CANNOT = (
    ("Open, copy, change or delete your files itself",
     "AWS blocks it. The rule is written into the role. But two settings it can change do reach your files: a clean-up rule makes AWS "
     "remove old files, and a rule about who may use a bucket can let someone else open or change them. It can see the names of files, not what’s in them."),
    ("Change the rest of your account",
     "No servers, no databases, no billing settings. Each tool has its own connection. AWS also lets it change backup plans in AWS "
     "Backup. Tidewater does that only for backups of your buckets, which need a setup step of their own."),
    ("See your AWS password", "You type it only on AWS’s page."),
)


def _lines(rows: Any) -> list[dict[str, str]]:
    return [{"title": title, "text": text} for title, text in rows]


def _plain(value: Any) -> Any:
    """A rule of the template as AWS shows it once the stack is made: words in place of the template's own marks."""
    if isinstance(value, dict):
        if set(value) == {"Fn::Sub"}:
            return value["Fn::Sub"].replace("${AWS::AccountId}", "YOUR-ACCOUNT").replace("${BucketRegion}", "YOUR-REGION")
        return {k: _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, list) else value


@lru_cache(maxsize=1)
def rules() -> str:
    """What the role may do at each level, word for word from the template."""
    return "\n\n".join(f"{L.TITLES[level]}\n{json.dumps(_plain(T.role_rules(level)), indent=1, ensure_ascii=False)}" for level in L.LEVELS)


def is_on(steps: Any) -> bool:
    """Whether a connection is saved, whichever way it was made. Off for now is still on."""
    return LEAVE.connected(steps.s) is not None or steps.ready()


def _now(settings: Any) -> dict[str, str]:
    """What it may do, and the account and region where they are known."""
    found = LEAVE.connected(settings)
    if found is not None:
        return {"level": found.level, "account": found.account, "region_now": found.region}
    account = settings.account_id or (settings.role_arn.split(":")[4] if settings.role_arn.count(":") >= 5 else "")
    return {"level": LEVEL, **({"account": account} if account else {})}     # connected another way: there is no stack


def _undo(stack: str, joint: bool, key: bool = True) -> str:
    # Deleting a stack that holds all tools would disconnect every one, so there the words never send anybody to do it.
    how = "To undo it, press Disconnect." if joint else f"To undo it, delete the stack {stack} in AWS."
    if not key:
        return how + " Your buckets and files stay."
    return (how + " Your buckets and files stay. The key stays too, so files locked with it can still be read, and AWS goes on "
            "charging about $1 a month for it.")


def look(steps: Any) -> dict[str, Any]:
    """What the console's page about S3 shows before and after connecting: what Tidewater can and cannot do, what it makes in AWS and
    what that costs, the levels, and the stack's name. When S3 is on, also what it is connected to now."""
    settings, on = steps.s, is_on(steps)
    found = LEAVE.connected(settings)
    stack = found.stack if found is not None else T.STACK_NAME
    key = found is None or found.key
    return {
        "on": on, "name": "Amazon S3", "things": "buckets",
        "shows": "Your buckets, what they cost, who can open them and what needs a look.",
        "does": {
            "can": _lines(CAN), "cannot": _lines(CANNOT),
            "made": [{"what": "A role that only Tidewater uses", "name": Settings().role_name, "cost": "Free"},
                     {"what": "A way for this computer to sign in by itself", "cost": "Free"},
                     *([{"what": "A key that encrypts your buckets", "name": Settings().kms_alias, "cost": "About $1 a month"}] if key else [])],
            "monthly": "About $1, plus AWS’s normal price for the files you store",     # at most 60 letters
            "undo": _undo(stack, found is not None and found.joint, key),
            "rules": rules()},
        "levels": [dict(level) for level in LEVELS], "never": [dict(line) for line in NEVER], "aws": list(AWS_ALLOWS),
        "region": {"question": "Where should your buckets go?",
                   "lead": "AWS keeps files in the region you choose, and Tidewater’s setup goes there too. Usually the one closest to "
                           "the people who’ll use the files."},
        "stack": stack, "file": FILE_NAME, **(_now(settings) if on else {})}


def _level(body: dict[str, Any]) -> str:
    level = L.of(body.get("level"))
    if level is None:
        raise ConnectError(NO_LEVEL)
    return level


def setup_file(region: str, address: str, certificate: str, key: str, change: bool = False,
               stack: str = T.STACK_NAME, level: str = LEVEL, keep_key: bool = False) -> str:
    """The setup file with the contract's outputs. change: for the stack that is there already. AWS keeps a stack's earlier
    answers when its template is replaced, so the address and the return key are then written into the link itself. stack: the name of the stack the file is for.
    level, keep_key: as for tpl.document."""
    values = QUICK.parameters(region, address, certificate, key=key)
    doc = T.document(defaults=values, level=level, keep_key=keep_key)
    outputs = doc["Outputs"]
    outputs[VALUE_OUTPUT] = outputs.pop(T.CONNECTION)
    if change:
        link = outputs[T.FINISH]["Value"]["Fn::Sub"]
        for name in ("TidewaterAddress", "ReturnKey"):
            link = link.replace("${" + name + "}", values[name])
            del doc["Parameters"][name]
        outputs[T.FINISH]["Value"] = {"Fn::Sub": link}
    return T.to_yaml(doc, (*T.head(stack, level, keep_key), "", QUICK.FILLED_IN))


def _file(steps: Any, body: dict[str, Any]) -> dict[str, Any]:
    level, keep_key = _level(body), False
    settings, change, stack = steps.s, body.get("change", False), T.STACK_NAME
    if not isinstance(change, bool):
        raise ROUTES.Refusal(NOT_CHANGE, status=400)
    region, address, key = (ROUTES._text(body, k) for k in ("region", "address", "return_key"))
    QUICK.parameters(region, address, ROUTES._A_CERTIFICATE, key=key)       # a bad answer makes no certificate
    if change:
        found = LEAVE.connected(settings)
        if found is None:
            raise ROUTES.Refusal(NO_STACK, status=409)
        if found.joint:         # the file replaces the whole template: every other tool would go
            raise ROUTES.Refusal(JOINT_STACK, status=409)
        if found.region != region:
            raise ConnectError(OTHER_REGION)
        stack, keep_key = found.stack, found.key        # going down to View never takes the key or its alias out
    with ROUTES._ONE:
        certificate = CHECKS.certificate(settings)
    return {"text": setup_file(region, address, certificate, key, change, stack, level, keep_key)}


def _part(steps: Any, body: dict[str, Any]) -> dict[str, Any]:
    """The address and the return key are the console's own here: it writes them once for all tools, and so the region. The stack
    of all tools keeps S3's key when S3 goes down to View in it."""
    level = _level(body)
    if "region" in body:
        QUICK.region_checked(ROUTES._text(body, "region"))     # one S3 can't be set up in is refused before the file is made
    with ROUTES._ONE:
        certificate = CHECKS.certificate(steps.s)
    found = LEAVE.connected(steps.s)
    return PART.part(certificate, level, found is not None and found.joint and found.key)


def _what_to_try(checks: list[dict[str, Any]], stack: str, joint: bool = False) -> list[dict[str, str]]:
    """Where the console's own two lines (wait a minute, look at the stack) would not help."""
    if checks[0]["sentence"] == CHECKS.NOT_REACHED[1]:
        return _lines((("Check this computer’s network and clock", "Tidewater got no answer from AWS."),
                       ("Then test again", "Nothing is lost.")))
    # Not for a stack that holds all tools: deleting it would disconnect every one. The check's own sentence says what to do there.
    if checks[-1]["title"] == CHECKS.OPENED[0] and not joint:
        return _lines(((f"Delete the stack {stack} in AWS", "Your buckets and files stay. AWS refuses a new stack while this one is there."),
                       ("Then start again here", "A new setup file makes the role as it should be.")))
    return []


def _test(steps: Any, body: dict[str, Any]) -> dict[str, Any]:
    _level(body)
    checks = [{k: v for k, v in c.items() if k != "exact" or v}
              for c in ROUTES._test(steps.s, body, wait=WAIT_SECONDS)["checks"]]
    connection = ROUTES.given(body)
    lines = _what_to_try(checks, connection.stack, connection.joint)
    return {"checks": checks, **({"try": lines} if lines else {})}


def _save(steps: Any, body: dict[str, Any]) -> dict[str, Any]:
    _level(body)
    return ROUTES._save(steps.s, body, steps)


def answer(steps: Any, method: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
    """One call. steps: the service's setup (setup_steps.SetupSteps). name: "" for the page itself."""
    if name and name not in NAMES:
        raise NotFound()
    if method != ("POST" if name else "GET"):
        raise HttpError(405, "use POST" if name else "use GET")
    try:
        if not name:
            return look(steps)
        if name == "parse":
            return {**ROUTES._parse(steps.s, body), "level": ROUTES.given(body).level}
        return {"file": _file, "part": _part, "test": _test, "save": _save}[name](steps, body)
    except ConnectError as e:       # one plain sentence; it never holds what was given
        raise ROUTES.Refusal(str(e), clear=e.clear) from None
    except (ID.IdentityError, OSError):         # this computer's own files could not be written
        raise ROUTES.Refusal(ROUTES.NOT_MADE if name in ("file", "part") else ROUTES.NOT_SAVED, status=500) from None
