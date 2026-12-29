"""The CloudFormation template Connect AWS gives AWS, uploaded on its Create stack page.

One stack, named tidewater-s3, makes what "tw-s3 setup --machine-identity --kms" makes for one region:

- TidewaterRole: the narrow role. Its rules are setup.role_policy and its trust is setup.trust_policy with
  setup.machine_statement, both turned into template text here, so the two ways of making the role cannot drift
  apart (tests/test_connect.py holds them equal). The file's role has four statements more, all made in setup.py
  (role_policy with setup_file): tests/test_role_setup_file.py holds that difference to exactly those.
- ThisComputer: the IAM Roles Anywhere trust anchor holding this computer's CA certificate.
- ThisComputerProfile: the profile that hands out the role for an hour at a time.
- BucketKey and BucketKeyAlias: the KMS key for the region and the alias setup finds it by.

The setup file someone uploads is this template with the parameters' values as their Defaults (quick.setup_file). This
computer's id is not written into it, as it is not known before AWS has made the stack. The id is taken from the profile
AWS makes: the first eight characters of its id. The connection value carries the profile's id, so the computer learns
its name from it (value.Connection.computer_id). It ends with the stack's own name, which someone who uploads the file
may change on AWS's page.

That is the level Manage. View's file (level.py) has the same names, trust and checks, a role that only reads, and no key and
no alias, as View makes no bucket. A stack that has the key already keeps both when it goes down to View (keep_key): the key would
stay in AWS anyway, but without its alias new files could no longer be added to an older bucket that names the key by it, and going
back to Manage would make a second key. View's connection value says its level.
"""
# Not the toolkit's setup file: S3's must stay the same character for character, or a connected computer would be asked to update.
from __future__ import annotations

import json
from typing import Any

from .. import identity as ID
from .. import mark as MARK
from .. import setup as SETUP
from ..recipe import TAG_MANAGED_BY
from ..settings import Settings
from .level import FULL, LOOK, only_reads

STACK_NAME = "tidewater-s3"         # what a new connection's stack is named
# What it was named before: a computer connected then keeps that stack (saved.kept_stack, value.parse).
OLD_STACK_NAME = "tidewater"
DESCRIPTION = "Lets Tidewater for Amazon S3 manage buckets in this account. It cannot read objects."
LOOK_DESCRIPTION = "Lets Tidewater for Amazon S3 view buckets in this account. It cannot change them or read objects."
ROLE = "TidewaterRole"
ANCHOR = "ThisComputer"
PROFILE = "ThisComputerProfile"
KEY = "BucketKey"
KEY_ALIAS = "BucketKeyAlias"
FINISH = "FinishInTidewater"
CONNECTION = "TidewaterConnection"
RETURN_PATH = "/setup/aws"
# The console's return key for the step (secrets.token_urlsafe(24) there): the link back carries it, so the console keeps
# only a value that came from the stack made from its own setup file or link.
RETURN_KEY_PATTERN = "[A-Za-z0-9_-]{20,64}"
VALUE_START = "tidewater-connect"
VALUE_VERSION = "2"              # 2 adds the stack's own name at the end; parse still reads 1 (value.py)
LOOK_VERSION = "3"               # View's: 3 adds the level after the stack's name
LOOK_KEY = "look-key"            # View's last word when the stack still has Manage's key; else it is LOOK
FILE_NAME = "tidewater-s3-setup.yaml"
PROFILE_NAME = "tidewater-buckets-connect"

# Stand-ins the policies are made with; each becomes the template's own way of saying it.
_ACCOUNT, _REGION, _ANCHOR_ARN, _ID = "<<account>>", "<<region>>", "<<anchor>>", "<<id>>"
_COMPUTER_ID = {"Fn::Select": [0, {"Fn::Split": ["-", {"Fn::GetAtt": [PROFILE, "ProfileId"]}]}]}
_VALUE = (VALUE_START + ":" + VALUE_VERSION + ":${AWS::AccountId}:${BucketRegion}:${" + ANCHOR
          + ".TrustAnchorId}:${" + PROFILE + ".ProfileId}:${AWS::StackName}")


def _value(level: str, key: bool) -> str:
    if level == FULL:
        return _VALUE
    return _VALUE.replace(f"{VALUE_START}:{VALUE_VERSION}:", f"{VALUE_START}:{LOOK_VERSION}:", 1) + ":" + (LOOK_KEY if key else LOOK)


def settings_for(account: str, region: str, base: Settings | None = None, key: bool = True) -> Settings:
    """The settings of a computer connected by the stack: what save() writes, on the defaults the template is made
    with. The role's rules follow these. key: whether the stack has the key; without it the settings name none."""
    from dataclasses import replace
    s = base or Settings()
    # The region picked is the one buckets go in. A list nobody changed (the default) gives way to it.
    others = () if s.regions == Settings().regions else tuple(r for r in s.regions if r != region)
    return replace(s, regions=(region, *others),
                   account_id=account, role_arn=role_arn(account),
                   kms_keys={**s.kms_keys, region: key_alias_arn(account, region)} if key else s.kms_keys)


def role_arn(account: str) -> str:
    """The ARN of the role the stack makes in this account."""
    return f"arn:aws:iam::{account}:role/{Settings().role_name}"


def key_alias_arn(account: str, region: str) -> str:
    """The ARN of the KMS key's alias the stack makes. Settings name the key by its alias, as the key's own ID is AWS's to give."""
    return f"arn:aws:kms:{region}:{account}:{Settings().kms_alias}"


def _cf(value: Any) -> Any:
    """A policy made with the stand-ins, as template text: the account and region by AWS's own names for them, the
    trust anchor by the one the stack makes, the computer's id from the profile."""
    if isinstance(value, dict):
        if any(t in k for k in value for t in (_ACCOUNT, _REGION, _ANCHOR_ARN, _ID)):
            raise ValueError("a stand-in in a policy's key")
        return {k: _cf(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_cf(v) for v in value]
    if not isinstance(value, str) or not any(t in value for t in (_ACCOUNT, _REGION, _ANCHOR_ARN, _ID)):
        if isinstance(value, str) and "${" in value:
            raise ValueError("a policy variable in the role's rules: the template would read it as its own")
        return value
    if value == _ANCHOR_ARN:
        return {"Fn::GetAtt": [ANCHOR, "TrustAnchorArn"]}
    if "${" in value:
        raise ValueError("a policy variable in the role's rules: the template would read it as its own")
    text = (value.replace(_ACCOUNT, "${AWS::AccountId}").replace(_REGION, "${BucketRegion}")
            .replace(_ANCHOR_ARN, "${" + ANCHOR + ".TrustAnchorArn}"))
    if _ID in value:
        return {"Fn::Sub": [text.replace(_ID, "${ComputerId}"), {"ComputerId": _COMPUTER_ID}]}
    return {"Fn::Sub": text}


def _computer_name() -> str:
    return SETUP.machine_name(Settings(), _ID)


def role_rules(level: str = FULL) -> dict[str, Any]:
    """What the role may do: setup.role_policy for a computer connected by the stack, as the setup file's role (it
    adds what a fixed file cannot be given later: setup.SETUP_FILE_ONLY and request numbers on any bucket)."""
    rules = SETUP.role_policy(settings_for(_ACCOUNT, _REGION), setup_file=True)
    return _cf(rules if level == FULL else only_reads(rules))


def role_trust() -> dict[str, Any]:
    """Who may be the role: this computer, by its own certificate, and nobody else in the account."""
    return _cf(SETUP.with_machine_statement({}, SETUP.machine_statement(_ANCHOR_ARN, _computer_name())))


def _tags() -> list[dict[str, str]]:
    return [{"Key": TAG_MANAGED_BY, "Value": MARK.setup_mark(Settings())}]


def _certificate() -> dict[str, Any]:
    """The certificate as AWS wants it, from the one line in the setup file's parameter: its lines were joined with
    spaces (a page's box keeps no line breaks), and here they are lines again."""
    body = {"Fn::Join": ["\n", {"Fn::Split": [" ", {"Fn::Select": [2, {"Fn::Split": [
        "-----", {"Ref": "ComputerCertificate"}]}]}]}]}
    return {"Fn::Sub": ["-----BEGIN CERTIFICATE-----${Body}-----END CERTIFICATE-----\n", {"Body": body}]}


def document(defaults: Any = None, account: str | None = None, level: str = FULL, keep_key: bool = False) -> dict[str, Any]:
    """The template as a dict. defaults: a value for each parameter, written as its Default (the setup file someone
    uploads: quick.setup_file). account: the twelve digits of the one account the stack may be made in, checked by
    quick.account_number; None: any account. level: Manage, or View. keep_key: at View, for a stack that has the key."""
    s = Settings()
    parameters: dict[str, Any] = {
        "BucketRegion": {"Type": "String", "AllowedPattern": "[a-z]{2}(-[a-z]+)+-[0-9]",
                         "Description": "The AWS region your buckets go in. Tidewater filled it in.",
                         "ConstraintDescription": "must be an AWS region, like us-east-1"},
        "TidewaterAddress": {"Type": "String", "AllowedPattern": "https?://[A-Za-z0-9.:\\[\\]-]+",
                             "Description": "Where Tidewater runs. The link in Outputs goes back there.",
                             "ConstraintDescription": "must be the address Tidewater filled in"},
        "ComputerCertificate": {
            "Type": "String",
            "AllowedPattern": "-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\\s]+-----END CERTIFICATE-----\\s*",
            "Description": "The public certificate of the computer Tidewater runs on. It holds no password or key.",
            "ConstraintDescription": "must be the certificate Tidewater filled in"},
        "ReturnKey": {"Type": "String", "AllowedPattern": "^" + RETURN_KEY_PATTERN + "$",
                      "Description": "Lets Tidewater know the link back came from this stack. Not a password.",
                      "ConstraintDescription": "must be the value Tidewater filled in"},
    }
    resources: dict[str, Any] = {
        PROFILE: {"Type": "AWS::RolesAnywhere::Profile", "Properties": {
            "Name": PROFILE_NAME, "Enabled": True, "DurationSeconds": ID.SESSION_SECONDS,
            "RoleArns": [{"Fn::Sub": role_arn("${AWS::AccountId}")}],
            "Tags": _tags()}},
        ANCHOR: {"Type": "AWS::RolesAnywhere::TrustAnchor", "Properties": {
            "Name": _cf(_computer_name()), "Enabled": True,
            "Source": {"SourceType": "CERTIFICATE_BUNDLE", "SourceData": {"X509CertificateData": _certificate()}},
            "Tags": _tags()}},
        ROLE: {"Type": "AWS::IAM::Role", "Properties": {
            "RoleName": s.role_name,
            "Description": "Tidewater S3: make and check safe S3 buckets; never objects" if level == FULL else
                           "Tidewater S3: view S3 buckets; changes nothing; never objects",
            "MaxSessionDuration": 3600,
            "AssumeRolePolicyDocument": role_trust(),
            "Policies": [{"PolicyName": SETUP.POLICY_NAME, "PolicyDocument": role_rules(level)}],
            "Tags": _tags()}},
        # The key outlives the stack: files locked with it must still open after Disconnect. Not kept when the stack
        # never finished being made, so a failed try leaves no key to pay for.
        KEY: {"Type": "AWS::KMS::Key", "DeletionPolicy": "RetainExceptOnCreate", "UpdateReplacePolicy": "Retain",
              "Properties": {
                  "Description": {"Fn::Sub": "Tidewater S3: bucket encryption in ${BucketRegion}"},
                  "KeyUsage": "ENCRYPT_DECRYPT", "KeySpec": "SYMMETRIC_DEFAULT", "EnableKeyRotation": True,
                  "Tags": _tags()}},
        KEY_ALIAS: {"Type": "AWS::KMS::Alias", "Properties": {
            "AliasName": s.kms_alias, "TargetKeyId": {"Ref": KEY}}},
    }
    has_key = level == FULL or keep_key
    if not has_key:
        del resources[KEY], resources[KEY_ALIAS]
    value = _value(level, has_key)
    doc: dict[str, Any] = {"AWSTemplateFormatVersion": "2010-09-09", "Description": DESCRIPTION if level == FULL else LOOK_DESCRIPTION}
    if defaults is not None:
        if set(defaults) != set(parameters):
            raise ValueError("the setup file needs a value for each parameter, and no other")
        for name, rule in parameters.items():
            rule["Default"] = str(defaults[name])
    doc["Parameters"] = parameters
    # The key, the trust anchor and the profile live in the stack's own region: it must be the one picked.
    doc["Rules"] = {"StackIsInTheBucketRegion": {"Assertions": [{
        "Assert": {"Fn::Equals": [{"Ref": "BucketRegion"}, {"Ref": "AWS::Region"}]},
        "AssertDescription": "Make this stack in the region named in BucketRegion."}]}}
    if account is not None:
        # Not tried on real AWS: that a rule may compare AWS::AccountId, and that AWS's page shows this sentence. The
        # number is text, and to_yaml puts it in quotes, so a leading zero stays.
        doc["Rules"]["StackIsInTheRightAccount"] = {"Assertions": [{
            "Assert": {"Fn::Equals": [{"Ref": "AWS::AccountId"}, account]},
            "AssertDescription": f"This is another AWS account. Switch to account {account} and upload the file again."}]}
    doc["Resources"] = resources
    doc["Outputs"] = {
        FINISH: {"Description": "Open this link to finish. It takes you back to Tidewater. There is nothing to copy.",
                 "Value": {"Fn::Sub": "${TidewaterAddress}" + RETURN_PATH + "?key=${ReturnKey}&from=" + value}},
        CONNECTION: {"Description": "Only needed if the link above can’t be used, for example on another computer.",
                     "Value": {"Fn::Sub": value}},
    }
    return doc


# ------------------------------------------------------------ as YAML (no YAML package: the standard library only)

def _key(k: str) -> str:
    return k if k.replace("_", "").isalnum() and not k[0].isdigit() else json.dumps(k, ensure_ascii=False)


def _scalar(v: Any) -> str:
    if v is True or v is False:
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)     # a JSON string is a YAML double-quoted string
    raise TypeError("a template holds only text, whole numbers and yes or no")


def _lines(v: Any, pad: str) -> list[str]:
    if isinstance(v, dict) and v:
        out = []
        for k, x in v.items():
            if isinstance(x, (dict, list)) and x:
                out += [f"{pad}{_key(k)}:", *_lines(x, pad + "  ")]
            else:
                out.append(f"{pad}{_key(k)}: {_flat(x)}")
        return out
    if isinstance(v, list) and v:
        out = []
        for x in v:
            if isinstance(x, (dict, list)) and x:
                inner = _lines(x, pad + "  ")
                out += [f"{pad}- {inner[0][len(pad) + 2:]}", *inner[1:]]
            else:
                out.append(f"{pad}- {_flat(x)}")
        return out
    return [pad + _flat(v)]


def _flat(v: Any) -> str:
    return "{}" if isinstance(v, dict) else "[]" if isinstance(v, list) else _scalar(v)


def to_yaml(doc: dict[str, Any], head: tuple[str, ...] = ()) -> str:
    """The template as YAML text, written here so that no YAML library is needed. head: lines put above it as comments."""
    return "\n".join([*(f"# {line}" if line else "#" for line in head), *_lines(doc, "")]) + "\n"


# What each thing in the stack is, in the order AWS's Resources tab and the pages name them (part.py says them too).
MAKES = (
    (ROLE, f"the role {Settings().role_name}, with the rules about what Tidewater may and may not do."),
    (ANCHOR, "a way for this computer to sign in by itself."),
    (PROFILE, "it hands out the role above, and no other, for an hour at a time."),
    (KEY, "a key that encrypts your buckets."),
    (KEY_ALIAS, f"the key's name, {Settings().kms_alias}. It is a line of its own in AWS, and free."))
_HEAD = ("Tidewater for Amazon S3: connect an AWS account.",
        "Made by tidewater_s3.connect; do not edit by hand. To undo it, delete the stack named {stack}.",
        "The role's rules and trust are the ones tw-s3 setup makes.",
        "",
        "What the stack makes, as AWS's Resources tab lists it:",
        *(f"  {name}: {what}" for name, what in MAKES))


_LOOK_WORDS = {"The role's rules and trust are the ones tw-s3 setup makes.":
               "It may only view your buckets: the role's rules are the reading part of the ones tw-s3 setup makes.",
               f"  {ROLE}: {MAKES[0][1]}": f"  {ROLE}: the role {Settings().role_name}, which may view your buckets and change nothing."}


def makes(level: str = FULL, keep_key: bool = False) -> tuple[tuple[str, str], ...]:
    """MAKES at a level: View's stack has no key, unless it had one."""
    if level == FULL:
        return MAKES
    role = (ROLE, _LOOK_WORDS[f"  {ROLE}: {MAKES[0][1]}"].partition(": ")[2])
    return (role, *(m for m in MAKES[1:] if keep_key or m[0] not in (KEY, KEY_ALIAS)))


def head(stack: str = STACK_NAME, level: str = FULL, keep_key: bool = False) -> tuple[str, ...]:
    """The remarks at the top of the file. stack: the name of the stack the file is for."""
    lines = _HEAD
    if level != FULL:
        gone = () if keep_key else tuple(f"  {name}: " for name in (KEY, KEY_ALIAS))
        lines = tuple(_LOOK_WORDS.get(line, line) for line in _HEAD if not line.startswith(gone or ("\0",)))
    return tuple(line.replace("{stack}", stack) for line in lines)


# The Resources tab's lines in the order the pages name them: the logical id and AWS's type.
_ORDER = (ROLE, ANCHOR, PROFILE, KEY, KEY_ALIAS)


def resources() -> list[tuple[str, str]]:
    """What AWS's Resources tab lists for the stack: five lines (the key's alias is one of its own)."""
    made = document()["Resources"]
    return [(name, made[name]["Type"]) for name in _ORDER]


def template() -> str:
    """The YAML. It is also the file that updates a stack that is there, which may have the old name."""
    return to_yaml(document(), head(f"{STACK_NAME} (or {OLD_STACK_NAME}, if you connected with an earlier version)"))
