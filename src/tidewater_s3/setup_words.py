"""Setup's preview in plain words: what it makes, what the tool's role may and can never do, as a list of
calls and policies is hard to read. The exact calls are one flag away (--details) and in --json.
"""

from __future__ import annotations

from tidewater_toolkit.measure import and_words

from . import plan_words as WORDS
from .lens import LENS_ID
from .setup import SetupPlan, _never_objects, allowed_actions
from .settings import Settings

NAMED = 8   # permissions named before "and N more"


def _names(actions: list[str]) -> str:
    return and_words(actions, most=NAMED, commas_only=True) + (" (--json lists them all)" if len(actions) > NAMED else "")


def _role_change(plan: SetupPlan, settings: Settings) -> list[str]:
    """The live role put back to what this version needs: each permission it gains and loses, never left to Details."""
    check = plan.role_check or {}
    out = [f"The role {settings.role_name}: set back to exactly what this version of the tool needs"]
    if check.get("adds"):
        out.append(f"It gains: {_names(check['adds'])}")
    if check.get("drops"):
        out.append(f"It loses: {_names(check['drops'])}")
    if not check.get("adds") and not check.get("drops"):
        out.append("It keeps the same permissions; only what they cover is corrected")
    return out


def setup_parts(plan: SetupPlan, settings: Settings) -> tuple[list[str], list[str]]:
    """(what the plan makes, what it changes), one plain line for each part. A part that takes several calls (a log
    bucket and its settings) is one line; a call that belongs to no part made here has its own line."""
    made: list[str] = []
    changed: list[str] = []
    new_role = any(c.operation == "CreateRole" and c.parameters.get("RoleName") == settings.role_name for c in plan.calls)
    buckets = {c.parameters["Bucket"] for c in plan.calls if c.service == "s3" and c.operation == "CreateBucket"}
    for c in plan.calls:
        p, op = c.parameters, c.operation
        if c.service == "iam" and p.get("RoleName") == settings.role_name and op in ("CreateRole", "PutRolePolicy"):
            if op == "CreateRole":
                made.append(f"The role {settings.role_name}. The tool works as this role instead of with all your own "
                            "permissions. Free.")
            elif not new_role:
                changed += _role_change(plan, settings)
        elif c.service == "kms" and op == "CreateKey":
            made.append(f"An encryption key in {c.region}, named {settings.kms_alias}, for buckets marked "
                        f"{' or '.join(settings.kms_sensitivities) or 'to use it'}. About $1 a month.")
        elif c.service == "kms" and op in ("EnableKeyRotation", "CreateAlias"):
            continue
        elif c.service == "s3" and op == "CreateBucket":
            made.append(f"The bucket {p['Bucket']}, where S3 notes who used your other buckets. Private and encrypted; "
                        f"notes are deleted after {settings.log_retention_days} days. You pay for their storage.")
        elif c.service == "s3" and p.get("Bucket") in buckets:
            continue
        # Machine identity (identity.py): the machine signs in by itself, as the role, with a key made on it.
        elif op == "MakeMachineIdentity":
            made.append("A key and certificate on this machine, readable only by the user the tool runs as, so it "
                        "can sign in to AWS by itself. Nothing in AWS; free.")
        elif op == "CreateTrustAnchor":
            made.append(f"Permission for AWS to accept this machine's certificate (IAM Roles Anywhere trust anchor "
                        f"{p.get('name')}), only for the role {settings.role_name} and only with this machine's "
                        "name. Free.")
        elif op == "UpdateTrustAnchor":
            changed.append("AWS's copy of this machine's certificate authority, put back to the one on this machine")
        elif op == "CreateProfile":
            made.append(f"A sign-in for this machine as the role {settings.role_name}, an hour at a time (IAM Roles "
                        "Anywhere profile). Free.")
        elif op == "UpdateProfile":
            changed.append(f"The machine's sign-in, set back to the role {settings.role_name} only, an hour at a time")
        elif op == "WriteMachineSignIn":
            made.append("The sign-in file the tool uses on this machine (no person's sign-in is kept). Free.")
        elif op == "PutStorageLensConfiguration" and p.get("ConfigId") == LENS_ID:
            made.append("A free daily report of how much you store (S3 Storage Lens), written to the log bucket.")
        else:
            words = WORDS.step(c)
            if op.startswith("Create"):
                words = words.removeprefix("Make ")
                made.append(words[:1].upper() + words[1:])
            else:
                changed.append(words)
    return made, changed


# AWS gives the whole entry of each person; the permission cannot be narrowed to names.
READS_PEOPLE = ("  - Read the people and groups in your Identity Center sign-in list: names, email addresses and other "
                "contact details, and who is in which group; never change them")


READS_PERMISSIONS = ("  - Read each user's, group's and role's permissions and the rules of the account's encryption keys, to show "
                     "who can open a bucket; never change them")


def _reads_people(plan: SetupPlan, settings: Settings) -> bool:
    return any("identitystore:ListUsers" in allowed_actions(c.parameters["PolicyDocument"]) for c in plan.calls
               if c.operation == "PutRolePolicy" and c.parameters.get("RoleName") == settings.role_name)


def role_words(plan: SetupPlan, settings: Settings) -> list[str]:
    """What the tool's role may and can never do, when this plan sets it. The words follow role_policy's statements
    (tests/test_setup_words.py holds the two together)."""
    if not any(c.operation == "PutRolePolicy" and c.parameters.get("RoleName") == settings.role_name for c in plan.calls):
        return []
    reads_logs = any("NotResource" in s for s in _never_objects(settings))
    return [
        f"What the role {settings.role_name} may do:",
        "  - Make buckets, change their settings (when S3 deletes files, too) and delete empty ones",
        "  - Read their settings, sizes and history of changes",
        "  - Set up what you turn on for a bucket: backups, copies, access points, table buckets",
        "  - See the names of the account's private networks (VPCs), never change them",
        "  - See the names of the roles and users in the account, never change them",
        READS_PERMISSIONS,
        *([READS_PEOPLE] if _reads_people(plan, settings) else []),
        "",
        "What it can never do:",
        "  - Read, add, change or delete your files itself"
        + (" (it reads only S3's own logs and reports in your log bucket)" if reads_logs else ""),
        "  - Read or change the data in your tables",
        "",
    ]
