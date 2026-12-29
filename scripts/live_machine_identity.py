"""One live test of machine identity in the sandbox account. NOT run unless the owner has said yes.

    uv run python scripts/live_machine_identity.py --i-have-the-owners-yes [--profile tw-sandbox] [--region us-east-1]

In order, and nothing else:
  a. plan setup with machine identity (reads only);
  b. save the role's trust policy and permission policies, then apply ONLY the machine parts: the key and
     certificates on this machine (in a fresh folder of its own), the Roles Anywhere trust anchor and profile, and the
     one machine statement added to the existing role's trust. The role's permissions are never touched;
  c. sign in once with the machine identity (IAM Roles Anywhere);
  d. list buckets with that sign-in (only the count is printed);
  e. undo: the machine statement, the profile, the trust anchor, and this run's keys;
  f. compare the role's trust policy with the copy saved before b, word for word, and its permission policies.

It refuses to start when the role is missing or already has any machine identity, so the undo puts back exactly what
was there. It prints plain results only: never a key, a certificate, an ARN or an account number. A copy of what was
saved before b is kept owner-only in the run's folder, for putting things back by hand if the run is cut off.
Exit code 0 only when every step passed and the role is as it was.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from tidewater_s3 import identity as ID  # noqa: E402
from tidewater_s3.settings import from_dict  # noqa: E402
from tidewater_s3.setup import (  # noqa: E402
    IAM_REGION, LOCAL, NEW_TRUST_ANCHOR, SERVICE_RA, SetupAccess, SetupCall, SetupPlan, _doc, _find, _all_pages,
    apply_setup, machine_name, machine_statement, plan_machine_undo, plan_setup,
    with_machine_statement, without_machine_statement,
)

ROLE = "tidewater-buckets"


def plain(text: str) -> str:
    """No ARN and no account number in anything printed (AWS's own words may hold them)."""
    import re
    text = re.sub(r"arn:aws[A-Za-z0-9-]*:[^\s,;\"')]*", "[an ARN]", text)
    return re.sub(r"(?<![0-9])[0-9]{12}(?![0-9])", "[an account]", text)


def say(step: str, text: str) -> None:
    """Print one step of the run, with what could name the account taken out."""
    print(plain(f"{step}. {text}"), flush=True)


def role_snapshot(iam: Any, role: str) -> dict[str, Any]:
    """The role's trust and permission policies, as IAM gives them (decoded)."""
    got = iam.get_role(RoleName=role)["Role"]
    inline = {name: _doc(iam.get_role_policy(RoleName=role, PolicyName=name)["PolicyDocument"])
              for name in iam.list_role_policies(RoleName=role).get("PolicyNames", [])}
    attached = sorted(p["PolicyArn"] for p in iam.list_attached_role_policies(RoleName=role).get("AttachedPolicies", []))
    return {"trust": _doc(got["AssumeRolePolicyDocument"]), "inline": inline, "attached": attached}


def machine_only(full: SetupPlan, live_trust: Any, name: str, role: str) -> SetupPlan:
    """The machine parts of a setup plan: the local steps and Roles Anywhere's calls, with the role's trust changed
    only by adding the machine statement to the live trust (every other statement word for word)."""
    keep = [c for c in full.calls if c.service in (LOCAL, SERVICE_RA)]
    anchor = next((c for c in keep if c.operation == "CreateTrustAnchor"), None)
    arn = NEW_TRUST_ANCHOR if anchor else None
    if arn is None:
        raise SystemExit("refused: a trust anchor of that name is there already; this test starts from none")
    trust = with_machine_statement(live_trust, machine_statement(arn, name))
    trust_call = SetupCall("UpdateAssumeRolePolicy", {"RoleName": role, "PolicyDocument": json.dumps(trust)},
                           f"add this machine's statement to the trust of {role}", "iam")
    at = keep.index(anchor) + 1
    return SetupPlan(full.account_id, keep[:at] + [trust_call] + keep[at:])


def main(argv: list[str] | None = None) -> int:
    """The live test, step by step, in the sandbox account only. Nothing runs without the flag that says the owner agreed."""
    p = argparse.ArgumentParser(description="One live test of machine identity (sandbox account only).")
    p.add_argument("--i-have-the-owners-yes", action="store_true", dest="yes",
                   help="the owner has said yes to this live test today; without it nothing runs")
    p.add_argument("--profile", default="tw-sandbox", help="the AWS profile of the sandbox account (default tw-sandbox)")
    p.add_argument("--region", default="us-east-1")
    args = p.parse_args(argv)
    if not args.yes:
        print("Refused: this changes the sandbox AWS account. Run it only after the owner's yes, with --i-have-the-owners-yes.")
        return 2

    folder_root = Path(tempfile.mkdtemp(prefix="tw-s3-live-identity-"))
    os.chmod(folder_root, 0o700)
    settings = from_dict({"regions": [args.region], "state_dir": str(folder_root), "role_name": ROLE})
    own = ID.new_id()
    folder, name = ID.folder_of(settings), machine_name(settings, own)
    access = SetupAccess(args.profile)
    try:
        account = access.account_id()
    except Exception as e:  # noqa: BLE001 - plain words only, no account number
        print(f"Refused: the sign-in for profile {args.profile} did not work ({type(e).__name__}); nothing was changed.")
        return 2
    iam = access.client("iam", IAM_REGION)
    ok = True

    # a. plan
    try:
        before = role_snapshot(iam, ROLE)
    except Exception as e:  # noqa: BLE001
        print(f"Refused: the role {ROLE} could not be read ({type(e).__name__}); nothing was changed.")
        return 2
    if without_machine_statement(before["trust"]) != before["trust"]:
        print(f"Refused: the role {ROLE} already has a machine statement; nothing was changed.")
        return 2
    ra = access.client(SERVICE_RA, args.region)
    if _find(_all_pages(ra.list_profiles, "profiles"), name) is not None:
        print("Refused: a Roles Anywhere profile of that name is there already; nothing was changed.")
        return 2
    full = plan_setup(settings, access.client, account, machine_identity=True, machine_id=own)
    plan = machine_only(full, before["trust"], name, ROLE)
    other = [c.operation for c in full.calls if c.service not in (LOCAL, SERVICE_RA)]
    say("a", f"plan: {len(plan.calls)} steps ({', '.join(c.operation for c in plan.calls)}); "
             f"left out, as not machine parts: {', '.join(other) or 'nothing'}")

    # b. save, then apply the machine parts only
    saved = folder_root / "before.json"
    fd = os.open(saved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(before, f, indent=2)
    try:
        ok = _try(plan, access, account, folder, args.region)
    except Exception as e:  # noqa: BLE001 - whatever happens, the undo below runs
        print(f"   stopped early ({type(e).__name__}); undoing")
        ok = False
    return _undo_and_compare(ok, settings, access, account, iam, ra, name, own, folder, folder_root, saved, before)


def _try(plan, access, account, folder, region) -> bool:
    result = apply_setup(plan, access.client, account)
    ok = True
    say("b", f"apply the machine parts: {result.status} "
             f"({sum(c['ok'] for c in result.calls)} of {len(plan.calls)} steps made)")
    ok &= result.status == "done"

    # c. sign in once with the machine identity; d. list buckets with it
    keys = None
    if ok and ID.config_arns(folder) is None:
        say("c", "sign in with the machine identity: failed (no sign-in file was written)")
        return False
    if ok:
        arns = ID.config_arns(folder)
        last, until = "", time.monotonic() + 90      # a new trust can take some seconds to work
        while keys is None and time.monotonic() < until:
            try:
                keys = ID.credentials(folder, arns["region"], arns["trust_anchor_arn"], arns["profile_arn"],
                                      arns["role_arn"])
            except ID.IdentityError as e:
                last = str(e)
                time.sleep(5)
        say("c", "sign in with the machine identity: " + ("ok" if keys else f"failed ({last})"))
        ok &= keys is not None
    else:
        say("c", "sign in with the machine identity: skipped (b failed)")
    if keys:
        import boto3
        s3 = boto3.Session(aws_access_key_id=keys["AccessKeyId"], aws_secret_access_key=keys["SecretAccessKey"],
                           aws_session_token=keys["SessionToken"], region_name=region).client("s3")
        try:
            count = len(s3.list_buckets().get("Buckets", []))
            say("d", f"list buckets as the role: ok, {count} bucket(s)")
        except Exception as e:  # noqa: BLE001
            say("d", f"list buckets as the role: failed ({type(e).__name__})")
            ok = False
        keys = None
    else:
        say("d", "list buckets as the role: skipped")
    return ok


def _undo_and_compare(ok, settings, access, account, iam, ra, name, own, folder, folder_root, saved, before) -> int:
    # e. undo (always, also after a failure)
    undo = plan_machine_undo(settings, access.client, account, remove_keys=ID.machine_id(folder) == own, machine=own)
    undone = apply_setup(undo, access.client, account)
    say("e", f"undo: {undone.status} ({len(undo.calls)} steps: {', '.join(c.operation for c in undo.calls)})"
             + (f"; will not touch: {len(undo.refused)}" if undo.refused else ""))
    ok &= undone.status == "done" and not undo.refused

    # f. compare with the copy saved before b
    after = role_snapshot(iam, ROLE)
    same_trust_words = json.dumps(after["trust"]) == json.dumps(before["trust"])
    same_trust = after["trust"] == before["trust"]
    same_inline = after["inline"] == before["inline"]
    same_attached = after["attached"] == before["attached"]
    say("f", "trust policy word for word as before: " + ("yes" if same_trust_words else
                                                         "same statements, other order" if same_trust else "NO"))
    say("f", f"permission policies unchanged: inline {'yes' if same_inline else 'NO'}, "
             f"attached {'yes' if same_attached else 'NO'}")
    left = [n for n in ("anchor", "profile") if _find(_all_pages(
        getattr(ra, "list_trust_anchors" if n == "anchor" else "list_profiles"),
        "trustAnchors" if n == "anchor" else "profiles"), name) is not None]
    say("f", "Roles Anywhere entries left: " + (", ".join(left) if left else "none"))
    ok &= same_trust_words and same_inline and same_attached and not left
    if ok:
        saved.unlink()
        ID.remove(folder)
        try:
            folder_root.rmdir()
        except OSError:
            pass
    else:
        print(f"Kept for putting things back by hand (owner-only): {saved}")
    print("Result: " + ("PASSED" if ok else "FAILED"))
    return 0 if ok else 1


def run() -> int:
    """main(), but an unexpected error is told by its type only."""
    try:
        return main()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - plain words only; a trace could hold names of the account
        print(f"Stopped ({type(e).__name__}). Check the role, the Roles Anywhere entries and the run's folder by hand.")
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
