"""Machine identity (identity.py, setup's machine_identity): the key and certificate made on this machine, the Roles
Anywhere trust anchor and profile, the role's trust statement, the undo, and the signed sign-in. Offline: a small
in-memory IAM and Roles Anywhere, made-up account, and the real openssl command on files in a temporary folder."""

from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from tidewater_s3 import identity as ID
from tidewater_s3 import setup as SETUP
from tidewater_s3.settings import from_dict
from tidewater_s3.setup import (
    CN_KEY, LOCAL, MACHINE_SID, NEW_CA, NEW_PROFILE, NEW_TRUST_ANCHOR, POLICY_NAME, SETUP_ALLOWED, apply_setup,
    machine_name, machine_sid, machine_statement, plan_machine_undo, plan_setup, role_policy,
    trust_policy, with_machine_statement, without_machine_statement,
)
from tidewater_toolkit import testing as kit
from tidewater_toolkit.aws import GuardedClient, allow_list

ACCOUNT = kit.ACCOUNT
REGION = "us-east-1"
ROLE = "tidewater-buckets"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"
ANCHOR_ARN = f"arn:aws:rolesanywhere:{REGION}:{ACCOUNT}:trust-anchor/ta-0001"
PROFILE_ARN = f"arn:aws:rolesanywhere:{REGION}:{ACCOUNT}:profile/pr-0001"

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")


def mine_in(doc, name=""):
    """A machine's statement in a trust: the named one, or the first there is."""
    names = [name] if name else [f"x-{st['Sid'][len(MACHINE_SID):]}" for st in SETUP._statements(doc)
                                 if SETUP._is_machines(st)]
    return SETUP.machine_statement_of(doc, names[0]) if names else None


def name_of(s, plan=None):
    """This machine's name: from its folder, or from a plan that would make it."""
    if plan is not None:
        return next(c.parameters["Name"] for c in plan.calls if c.operation == "MakeMachineIdentity")
    return machine_name(s, ID.machine_id(ID.folder_of(s)))


def settings(tmp_path: Path):
    return from_dict({"regions": [REGION], "state_dir": str(tmp_path / "state")})


def missing(op: str) -> ClientError:
    return ClientError({"Error": {"Code": "NoSuchEntity", "Message": "made up"}}, op)


class FakeIam:
    def __init__(self, world: "World") -> None:
        self.w = world

    def get_role(self, RoleName):
        if RoleName not in self.w.roles:
            raise missing("GetRole")
        return {"Role": copy.deepcopy(self.w.roles[RoleName])}

    def get_role_policy(self, RoleName, PolicyName):
        try:
            return {"PolicyDocument": self.w.policies[RoleName, PolicyName]}
        except KeyError:
            raise missing("GetRolePolicy") from None

    def list_role_policies(self, RoleName):
        return {"PolicyNames": [p for r, p in self.w.policies if r == RoleName]}

    def list_attached_role_policies(self, RoleName):
        return {"AttachedPolicies": []}

    def create_role(self, RoleName, AssumeRolePolicyDocument, **_):
        self.w.roles[RoleName] = {"RoleName": RoleName, "Arn": f"arn:aws:iam::{ACCOUNT}:role/{RoleName}",
                                  "AssumeRolePolicyDocument": json.loads(AssumeRolePolicyDocument)}
        return {"Role": self.w.roles[RoleName]}

    def update_assume_role_policy(self, RoleName, PolicyDocument):
        self.w.roles[RoleName]["AssumeRolePolicyDocument"] = json.loads(PolicyDocument)
        return {}

    def put_role_policy(self, RoleName, PolicyName, PolicyDocument):
        self.w.policies[RoleName, PolicyName] = json.loads(PolicyDocument)
        return {}


class FakeRolesAnywhere:
    def __init__(self, world: "World") -> None:
        self.w = world

    def list_trust_anchors(self, **_):
        return {"trustAnchors": copy.deepcopy(list(self.w.anchors.values()))}

    def list_profiles(self, **_):
        return {"profiles": copy.deepcopy(list(self.w.profiles.values()))}

    def create_trust_anchor(self, name, source, enabled, tags=()):
        n = len(self.w.anchors) + 1
        a = {"trustAnchorId": f"ta-{n:04d}", "trustAnchorArn": ANCHOR_ARN.replace("0001", f"{n:04d}"),
             "name": name, "source": source, "enabled": enabled}
        self.w.anchors[a["trustAnchorId"]] = a
        return {"trustAnchor": a}

    def update_trust_anchor(self, trustAnchorId, source):
        self.w.anchors[trustAnchorId]["source"] = source
        return {"trustAnchor": self.w.anchors[trustAnchorId]}

    def disable_trust_anchor(self, trustAnchorId):
        self.w.anchors[trustAnchorId]["enabled"] = False
        return {"trustAnchor": self.w.anchors[trustAnchorId]}

    def delete_trust_anchor(self, trustAnchorId):
        return {"trustAnchor": self.w.anchors.pop(trustAnchorId)}

    def create_profile(self, name, roleArns, durationSeconds, enabled, tags=()):
        n = len(self.w.profiles) + 1
        p = {"profileId": f"pr-{n:04d}", "profileArn": PROFILE_ARN.replace("0001", f"{n:04d}"), "name": name,
             "roleArns": roleArns, "durationSeconds": durationSeconds, "enabled": enabled}
        self.w.profiles[p["profileId"]] = p
        return {"profile": p}

    def update_profile(self, profileId, roleArns, durationSeconds):
        self.w.profiles[profileId].update(roleArns=roleArns, durationSeconds=durationSeconds)
        return {"profile": self.w.profiles[profileId]}

    def delete_profile(self, profileId):
        return {"profile": self.w.profiles.pop(profileId)}


class FakeS3:
    def __init__(self, world: "World") -> None:
        self.w = world

    def list_buckets(self, **_):
        return {"Buckets": []}


class World:
    """IAM and Roles Anywhere in memory, behind setup's allow-list as in real use."""

    def __init__(self) -> None:
        self.roles: dict[str, Any] = {}
        self.policies: dict[tuple[str, str], Any] = {}
        self.anchors: dict[str, Any] = {}
        self.profiles: dict[str, Any] = {}
        self.allowed = allow_list(SETUP_ALLOWED)

    def client(self, service: str, region: str) -> Any:
        raw = {"iam": FakeIam, "rolesanywhere": FakeRolesAnywhere, "s3": FakeS3}[service](self)
        return GuardedClient(raw, service, self.allowed.get(service, frozenset()))


def ops(plan) -> list[str]:
    return [c.operation for c in plan.calls]


def set_up(tmp_path: Path) -> tuple[Any, World]:
    s, w = settings(tmp_path), World()
    plan = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    result = apply_setup(plan, w.client, ACCOUNT)
    assert result.status == "done", result.message
    return s, w


# ------------------------------------------------------------ the plan

def test_default_setup_is_unchanged(tmp_path):
    plan = plan_setup(settings(tmp_path), None, ACCOUNT)
    assert ops(plan) == ["CreateRole", "PutRolePolicy"]
    assert not any(c.service in ("rolesanywhere", LOCAL) for c in plan.calls)
    assert mine_in(json.loads(plan.calls[0].parameters["AssumeRolePolicyDocument"])) is None
    assert plan.settings_lines["role_arn"] == ROLE_ARN
    assert not (tmp_path / "state").exists()       # planning makes nothing on the machine


def test_offline_plan_shows_every_step_in_order(tmp_path):
    s = settings(tmp_path)
    plan = plan_setup(s, None, ACCOUNT, machine_identity=True)
    assert ops(plan) == ["MakeMachineIdentity", "CreateTrustAnchor", "CreateRole", "PutRolePolicy", "CreateProfile",
                         "WriteMachineSignIn"]
    make, anchor, role, _, profile, config = plan.calls
    assert make.service == config.service == LOCAL and "no AWS call" in make.purpose
    assert make.parameters["Folder"] == str(tmp_path / "state" / ID.FOLDER_NAME) and make.parameters["NewCa"] is True
    assert anchor.parameters["source"] == {"sourceType": "CERTIFICATE_BUNDLE",
                                           "sourceData": {"x509CertificateData": NEW_CA}}
    trust = json.loads(role.parameters["AssumeRolePolicyDocument"])
    st = mine_in(trust)
    assert st["Principal"] == {"Service": "rolesanywhere.amazonaws.com"}
    assert st["Condition"] == {"ArnEquals": {"aws:SourceArn": NEW_TRUST_ANCHOR},
                               "StringEquals": {CN_KEY: name_of(s, plan)}}
    assert trust["Statement"] == [st]         # only this machine: not the whole account
    named = plan_setup(replace(s, role_trusted=(f"arn:aws:iam::{ACCOUNT}:role/people",)), None, ACCOUNT, machine_identity=True)
    trust = json.loads(next(c for c in named.calls if c.operation == "CreateRole").parameters["AssumeRolePolicyDocument"])
    assert trust["Statement"][0]["Principal"] == {"AWS": f"arn:aws:iam::{ACCOUNT}:role/people"} and len(trust["Statement"]) == 2
    assert "IAM Roles Anywhere" in role.purpose
    assert profile.parameters["roleArns"] == [ROLE_ARN] and profile.parameters["durationSeconds"] == 3600
    assert config.parameters["ProfileArn"] == NEW_PROFILE
    assert plan.settings_lines == {"role_arn": ROLE_ARN, "account_id": ACCOUNT}
    assert any("AWS_PROFILE=" + ID.PROFILE_NAME in t for t in plan.then)
    assert not (tmp_path / "state").exists()
    # Every step reads as plain words with its details, like the other steps.
    for c in plan.calls:
        assert c.shown()["purpose"] and c.to_dict()["parameters"] is not None


def test_apply_then_plan_again_has_nothing_to_do(tmp_path):
    s, w = set_up(tmp_path)
    folder = ID.folder_of(s)
    (anchor,) = w.anchors.values()
    assert ID.ca_pem(folder).strip() == anchor["source"]["sourceData"]["x509CertificateData"].strip()
    st = mine_in(w.roles[ROLE]["AssumeRolePolicyDocument"])
    assert st["Condition"]["ArnEquals"]["aws:SourceArn"] == anchor["trustAnchorArn"]
    (profile,) = w.profiles.values()
    assert profile["roleArns"] == [ROLE_ARN]
    text = (folder / ID.AWS_CONFIG).read_text()
    assert f"[profile {ID.PROFILE_NAME}]" in text and anchor["trustAnchorArn"] in text and profile["profileArn"] in text
    again = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    assert again.calls == [] and again.refused == []
    assert any("trust anchor" in a for a in again.already) and any("profile" in a for a in again.already)
    assert any("key and certificate: there" in a for a in again.already)


def test_setup_without_the_flag_keeps_the_machine_statement(tmp_path):
    s, w = set_up(tmp_path)
    plan = plan_setup(s, w.client, ACCOUNT)
    assert ops(plan) == []
    assert any("keeps this machine's sign-in" in a for a in plan.already)


def test_trust_merge_keeps_other_statements():
    other = {"Sid": "SomeoneElse", "Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"},
             "Action": "sts:AssumeRole"}
    people = trust_policy(from_dict({"regions": [REGION]}), ACCOUNT)["Statement"][0]
    doc = {"Version": "2012-10-17", "Statement": [people, other]}
    old = machine_statement("arn:aws:rolesanywhere:us-east-1:111122223333:trust-anchor/old", "m")
    merged = with_machine_statement(with_machine_statement(doc, old), machine_statement(ANCHOR_ARN, "m"))
    assert merged["Statement"][:2] == [people, other]
    assert [st.get("Sid") for st in merged["Statement"]].count(machine_sid("m")) == 1
    assert mine_in(merged)["Condition"]["ArnEquals"]["aws:SourceArn"] == ANCHOR_ARN
    assert without_machine_statement(merged)["Statement"] == [people, other]
    from urllib.parse import quote       # IAM's own encoded text is read too
    assert mine_in(quote(json.dumps(merged))) is not None


def test_a_hand_made_rolesanywhere_statement_without_the_sid_is_not_ours():
    doc = {"Statement": [{**machine_statement(ANCHOR_ARN, "m"), "Sid": "ByHand"}]}
    assert mine_in(doc) is None
    assert without_machine_statement(doc)["Statement"] == doc["Statement"]


def test_trust_anchor_with_another_authority_is_put_back(tmp_path):
    s, w = set_up(tmp_path)
    (anchor,) = w.anchors.values()
    anchor["source"]["sourceData"]["x509CertificateData"] = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"
    plan = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    assert ops(plan) == ["UpdateTrustAnchor"]
    assert apply_setup(plan, w.client, ACCOUNT).status == "done"
    assert plan_setup(s, w.client, ACCOUNT, machine_identity=True).calls == []


def test_profile_for_another_role_is_put_back(tmp_path):
    s, w = set_up(tmp_path)
    (profile,) = w.profiles.values()
    profile["roleArns"] = [ROLE_ARN, f"arn:aws:iam::{ACCOUNT}:role/admin"]
    assert ops(plan_setup(s, w.client, ACCOUNT, machine_identity=True)) == ["UpdateProfile"]


def test_turned_off_anchor_or_profile_is_left_off(tmp_path):
    s, w = set_up(tmp_path)
    (anchor,) = w.anchors.values()
    anchor["enabled"] = False
    plan = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    assert ops(plan) == [] and any("turned off" in r for r in plan.refused)
    anchor["enabled"] = True
    (profile,) = w.profiles.values()
    profile["enabled"] = False
    plan = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    assert "UpdateProfile" not in ops(plan) and any("turned off" in r for r in plan.refused)


def test_two_anchors_of_the_same_name_are_refused(tmp_path):
    s, w = set_up(tmp_path)
    (anchor,) = w.anchors.values()
    w.anchors["ta-9999"] = {**copy.deepcopy(anchor), "trustAnchorId": "ta-9999"}
    with pytest.raises(ValueError, match="more than one"):
        plan_setup(s, w.client, ACCOUNT, machine_identity=True)


def test_a_failed_local_step_stops_before_aws(tmp_path, monkeypatch):
    s, w = settings(tmp_path), World()
    plan = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    def none():
        raise ID.IdentityError("the openssl command is not installed; the machine identity needs it "
                               "(on Debian and Ubuntu: the openssl package)")
    monkeypatch.setattr(ID, "_openssl", none)
    result = apply_setup(plan, w.client, ACCOUNT)
    assert result.status == "failed" and "MakeMachineIdentity" in result.message and "openssl" in result.message
    assert w.anchors == {} and w.roles == {}


# ------------------------------------------------------------ undo

def test_undo_removes_exactly_what_was_added(tmp_path):
    s, w = set_up(tmp_path)
    other = {"Sid": "SomeoneElse", "Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"},
             "Action": "sts:AssumeRole"}
    w.roles[ROLE]["AssumeRolePolicyDocument"]["Statement"].append(other)
    before = without_machine_statement(w.roles[ROLE]["AssumeRolePolicyDocument"])
    undo = plan_machine_undo(s, w.client, ACCOUNT)
    assert ops(undo) == ["UpdateAssumeRolePolicy", "DeleteProfile", "DeleteTrustAnchor"]
    assert any("keys stay" in a for a in undo.already)
    assert apply_setup(undo, w.client, ACCOUNT).status == "done"
    assert w.roles[ROLE]["AssumeRolePolicyDocument"] == before and other in before["Statement"]
    assert w.anchors == {} and w.profiles == {}
    assert w.policies[ROLE, POLICY_NAME] == role_policy(s, account=ACCOUNT)       # the role itself and its permissions stay
    assert (ID.folder_of(s) / ID.MACHINE_KEY).is_file()          # keys are kept unless asked
    assert ops(plan_machine_undo(s, w.client, ACCOUNT)) == []


def test_undo_deletes_keys_only_when_asked(tmp_path):
    s, w = set_up(tmp_path)
    undo = plan_machine_undo(s, w.client, ACCOUNT, remove_keys=True)
    assert ops(undo)[-1] == "RemoveMachineIdentity" and undo.calls[-1].service == LOCAL
    assert apply_setup(undo, w.client, ACCOUNT).status == "done"
    assert not ID.folder_of(s).exists()


def test_undo_leaves_the_statement_of_a_role_trusted_by_nothing_else_and_says_so(tmp_path):
    s, w = set_up(tmp_path)
    doc = w.roles[ROLE]["AssumeRolePolicyDocument"]
    doc["Statement"] = [mine_in(doc)]
    undo = plan_machine_undo(s, w.client, ACCOUNT)
    assert ops(undo) == ["DeleteProfile", "DeleteTrustAnchor"]     # without its trust anchor the statement opens nothing
    assert any("trusted by nothing" in r for r in undo.already) and not undo.refused      # so the undo is no failure


def test_lost_machine_turns_the_anchor_off_only(tmp_path):
    s, w = set_up(tmp_path)
    off = plan_machine_undo(s, w.client, ACCOUNT, disable_only=True)
    assert ops(off) == ["DisableTrustAnchor"]
    assert apply_setup(off, w.client, ACCOUNT).status == "done"
    (anchor,) = w.anchors.values()
    assert anchor["enabled"] is False and w.profiles
    assert ops(plan_machine_undo(s, w.client, ACCOUNT, disable_only=True)) == []
    assert plan_setup(s, w.client, ACCOUNT, machine_identity=True).refused   # setup never turns it back on


def test_undo_needs_aws(tmp_path):
    with pytest.raises(ValueError):
        plan_machine_undo(settings(tmp_path), None, ACCOUNT)


# ------------------------------------------------------------ the key and certificates

def test_files_are_owner_only(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    for name in (ID.CA_KEY, ID.CA_CERT, ID.MACHINE_KEY, ID.MACHINE_CERT):
        assert stat.S_IMODE((folder / name).stat().st_mode) == 0o600
    assert ID.status(folder)["private"] is True
    os.chmod(folder / ID.MACHINE_KEY, 0o644)
    assert ID.status(folder)["private"] is False
    ID.make(folder, "worker-1")
    assert stat.S_IMODE((folder / ID.MACHINE_KEY).stat().st_mode) == 0o600


def test_a_linked_folder_is_refused(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(ID.IdentityError, match="link"):
        ID.make(tmp_path / "link", "worker-1")


@pytest.mark.parametrize("name", ["", "a/b", "CN=x,O=y", "a" * 64, "-lead", "space name"])
def test_bad_names_are_refused(tmp_path, name):
    with pytest.raises(ID.IdentityError):
        ID.make(tmp_path / "id", name)


def _text(path: Path) -> str:
    return subprocess.run(["openssl", "x509", "-noout", "-text", "-in", str(path)], capture_output=True, text=True,
                          check=True).stdout


def test_certificate_chain_is_valid_and_shaped_for_roles_anywhere(tmp_path):
    folder = tmp_path / "id"
    st = ID.make(folder, "worker-1")
    assert st["chain_ok"] and st["name"] == "worker-1"
    ca, leaf = _text(folder / ID.CA_CERT), _text(folder / ID.MACHINE_CERT)
    assert "CA:TRUE" in ca and "Certificate Sign" in ca and "ecdsa-with-SHA256" in ca and "prime256v1" in ca
    assert "CA:FALSE" in leaf and "Digital Signature" in leaf and "Subject: CN=worker-1" in leaf
    assert "Issuer: CN=worker-1 CA" in leaf
    assert 360 <= st["machine_days_left"] <= ID.MACHINE_DAYS and st["ca_days_left"] >= ID.CA_DAYS - 2


def test_a_certificate_from_another_authority_is_made_again(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    ID.make(a, "worker-1")
    ID.make(b, "worker-1")
    (a / ID.MACHINE_CERT).write_bytes((b / ID.MACHINE_CERT).read_bytes())
    assert ID.chain_ok(a) is False
    assert ID.make(a, "worker-1")["chain_ok"] is True


def test_make_twice_keeps_the_authority_and_the_key(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    ca, key = (folder / ID.CA_CERT).read_bytes(), (folder / ID.MACHINE_KEY).read_bytes()
    ID.make(folder, "worker-1")
    assert (folder / ID.CA_CERT).read_bytes() == ca and (folder / ID.MACHINE_KEY).read_bytes() == key


def test_expiry_renews_the_machine_certificate_with_a_new_key(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    later = datetime.now(timezone.utc) + timedelta(days=ID.MACHINE_DAYS - ID.RENEW_DAYS + 2)
    st = ID.status(folder, later)
    assert st["renew_due"] is True and st["new_ca_due"] is False
    assert ID.renew(folder) is False                     # not due today
    serial, key = ID.cert_info(folder / ID.MACHINE_CERT).serial, (folder / ID.MACHINE_KEY).read_bytes()
    assert ID.renew(folder, now=later) is True
    assert ID.cert_info(folder / ID.MACHINE_CERT).serial != serial and (folder / ID.MACHINE_KEY).read_bytes() != key
    assert ID.status(folder)["chain_ok"] is True


def test_an_authority_near_its_end_makes_setup_plan_a_new_one(tmp_path, monkeypatch):
    s, w = set_up(tmp_path)
    real = ID.status
    monkeypatch.setattr(ID, "status", lambda folder, now=None: real(
        folder, datetime.now(timezone.utc) + timedelta(days=ID.CA_DAYS - ID.CA_RENEW_DAYS + 5)))
    plan = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    assert ops(plan) == ["MakeMachineIdentity", "UpdateTrustAnchor"]
    assert plan.calls[0].parameters["NewCa"] is True
    assert plan.calls[1].parameters["source"]["sourceData"]["x509CertificateData"] == NEW_CA
    monkeypatch.setattr(ID, "status", real)
    old = ID.ca_pem(ID.folder_of(s))
    assert apply_setup(plan, w.client, ACCOUNT).status == "done"
    (anchor,) = w.anchors.values()
    assert ID.ca_pem(ID.folder_of(s)) != old
    assert anchor["source"]["sourceData"]["x509CertificateData"] == ID.ca_pem(ID.folder_of(s))
    assert ID.status(ID.folder_of(s))["chain_ok"] is True


def test_machine_certificate_never_outlives_its_authority(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    near = datetime.now(timezone.utc) + timedelta(days=ID.CA_DAYS - 100)
    ID.renew(folder, now=near, force=True)
    assert ID.cert_info(folder / ID.MACHINE_CERT).not_after <= ID.cert_info(folder / ID.CA_CERT).not_after
    gone = datetime.now(timezone.utc) + timedelta(days=ID.CA_DAYS + 1)
    with pytest.raises(ID.IdentityError, match="run out"):
        ID.renew(folder, now=gone, force=True)


def test_remove_deletes_only_its_own_files(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    (folder / "notes.txt").write_text("kept")
    gone = ID.remove(folder)
    assert set(gone) >= {ID.CA_KEY, ID.MACHINE_KEY} and (folder / "notes.txt").exists()


# ------------------------------------------------------------ signing in

def test_session_request_is_signed_with_the_machine_key(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    when = datetime(2026, 12, 21, 10, 30, tzinfo=timezone.utc)
    role = f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"
    url, headers, body = ID.session_request(folder, REGION, ANCHOR_ARN, PROFILE_ARN, role, now=when)
    assert url == "https://rolesanywhere.us-east-1.amazonaws.com/sessions"
    assert json.loads(body) == {"durationSeconds": 3600, "profileArn": PROFILE_ARN, "roleArn": role,
                                "trustAnchorArn": ANCHOR_ARN}
    auth = headers["Authorization"]
    serial = ID.cert_info(folder / ID.MACHINE_CERT).serial
    scope = "20261221/us-east-1/rolesanywhere/aws4_request"
    assert auth.startswith(f"AWS4-X509-ECDSA-SHA256 Credential={serial}/{scope}, "
                           "SignedHeaders=content-type;host;x-amz-date;x-amz-x509, Signature=")
    assert headers["X-Amz-Date"] == "20261221T103000Z"
    # The signature checks out with the certificate's public key over the string to sign, built again here.
    import hashlib
    canonical = "\n".join(["POST", "/sessions", "", "content-type:application/json",
                           "host:rolesanywhere.us-east-1.amazonaws.com", "x-amz-date:20261221T103000Z",
                           f"x-amz-x509:{headers['X-Amz-X509']}", "", "content-type;host;x-amz-date;x-amz-x509",
                           hashlib.sha256(body).hexdigest()])
    to_sign = "\n".join(["AWS4-X509-ECDSA-SHA256", "20261221T103000Z", scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])
    pub = tmp_path / "pub.pem"
    pub.write_bytes(subprocess.run(["openssl", "x509", "-pubkey", "-noout", "-in", str(folder / ID.MACHINE_CERT)],
                                   capture_output=True, check=True).stdout)
    sig = tmp_path / "sig"
    sig.write_bytes(bytes.fromhex(auth.rsplit("Signature=", 1)[1]))
    check = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature", str(sig)],
                           input=to_sign.encode(), capture_output=True)
    assert check.returncode == 0 and b"Verified OK" in check.stdout
    # The certificate header is the machine certificate in DER form.
    import base64
    der = subprocess.run(["openssl", "x509", "-outform", "DER", "-in", str(folder / ID.MACHINE_CERT)],
                         capture_output=True, check=True).stdout
    assert base64.b64decode(headers["X-Amz-X509"]) == der


def test_credentials_for_credential_process(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    seen = {}

    def post(url, headers, body):
        seen.update(url=url, headers=headers)
        return 201, json.dumps({"credentialSet": [{"credentials": {
            "accessKeyId": "AKIAEXAMPLEMADEUP", "secretAccessKey": "made-up", "sessionToken": "made-up-token",
            "expiration": "2026-12-21T11:30:00Z"}}]}).encode()

    keys = ID.credentials(folder, REGION, ANCHOR_ARN, PROFILE_ARN, ROLE_ARN, post=post)
    assert keys == {"Version": 1, "AccessKeyId": "AKIAEXAMPLEMADEUP", "SecretAccessKey": "made-up",
                    "SessionToken": "made-up-token", "Expiration": "2026-12-21T11:30:00Z"}
    assert seen["url"].endswith("/sessions")


def test_a_refused_sign_in_says_so_plainly(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    with pytest.raises(ID.IdentityError, match="refused the sign-in: Untrusted"):
        ID.credentials(folder, REGION, ANCHOR_ARN, PROFILE_ARN, ROLE_ARN,
                       post=lambda u, h, b: (403, b'{"message": "Untrusted signing certificate"}'))
    with pytest.raises(ID.IdentityError, match="not understood"):
        ID.credentials(folder, REGION, ANCHOR_ARN, PROFILE_ARN, ROLE_ARN, post=lambda u, h, b: (201, b"{}"))


def test_credentials_renew_a_due_certificate_first(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    serial = ID.cert_info(folder / ID.MACHINE_CERT).serial
    later = datetime.now(timezone.utc) + timedelta(days=ID.MACHINE_DAYS - 5)
    answer = json.dumps({"credentialSet": [{"credentials": {"accessKeyId": "A", "secretAccessKey": "B",
                                                            "sessionToken": "C", "expiration": "D"}}]}).encode()
    ID.credentials(folder, REGION, ANCHOR_ARN, PROFILE_ARN, ROLE_ARN, post=lambda u, h, b: (201, answer), now=later)
    assert ID.cert_info(folder / ID.MACHINE_CERT).serial != serial


def test_aws_config_file(tmp_path):
    folder = tmp_path / "with space"
    text = ID.aws_config_text(folder, REGION, ANCHOR_ARN, PROFILE_ARN, ROLE_ARN, python="/opt/tw/bin/python")
    line = next(l for l in text.splitlines() if l.startswith("credential_process = "))
    import shlex
    args = shlex.split(line.split(" = ", 1)[1])
    assert args[:5] == ["/opt/tw/bin/python", "-P", "-m", "tidewater_s3.identity", "credentials"]
    assert args[args.index("--folder") + 1] == str(folder)
    helper = ID.aws_config_text(folder, REGION, ANCHOR_ARN, PROFILE_ARN, ROLE_ARN, signer="aws_signing_helper")
    assert "aws_signing_helper credential-process --certificate" in helper
    with pytest.raises(ID.IdentityError):
        ID.aws_config_text(folder, REGION, "not-an-arn; rm -rf x", PROFILE_ARN, ROLE_ARN)
    path = ID.write_aws_config(tmp_path / "id", REGION, ANCHOR_ARN, PROFILE_ARN, ROLE_ARN)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_command_line(tmp_path, capsys):
    import io
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    out, err = io.StringIO(), io.StringIO()
    assert ID.main(["status", "--folder", str(folder)], out, err) == 0
    shown = json.loads(out.getvalue())
    assert shown["exists"] and shown["chain_ok"] and "BEGIN" not in out.getvalue()
    assert ID.main(["credentials", "--folder", str(folder)], io.StringIO(), err) == 2
    out = io.StringIO()
    assert ID.main(["renew", "--folder", str(folder)], out, err) == 0 and out.getvalue() == "not due\n"
    err = io.StringIO()
    assert ID.main(["status", "--folder", str(tmp_path / "none")], io.StringIO(), err) == 0


# ------------------------------------------------------------ plain words and the install contract (web setup)

def test_setup_screen_names_each_machine_part_in_plain_words(tmp_path):
    from tidewater_s3.setup_words import setup_parts
    s = settings(tmp_path)
    made, _ = setup_parts(plan_setup(s, None, ACCOUNT, machine_identity=True), s)
    text = " ".join(made)
    assert "A key and certificate on this machine" in text and "trust anchor" in text and "an hour at a time" in text
    assert "sign-in file" in text and text.count("Free.") >= 4 and "Nothing in AWS" in text
    for jargon in ("CreateTrustAnchor", "arn:aws", "x509"):
        assert jargon not in text


class Access:
    def __init__(self, world):
        self.client = world.client

    def account_id(self):
        return ACCOUNT


def install_doc(step, plan=None, options={"machine_identity": True}):
    cloud = {"access_key_id": "made-up", "secret_access_key": "made-up", "session_token": "made-up",
             "region": REGION, "account_id": ACCOUNT}
    return {"contract": "v1", "step": step, "cloud": cloud, "options": options, **({"plan": plan} if plan else {})}


@pytest.fixture
def container(tmp_path, monkeypatch):
    import os
    for k in list(os.environ):
        if k.startswith(("TW_S3_", "AWS_")):
            monkeypatch.delenv(k)
    yield tmp_path / "data"
    for k in list(os.environ):
        if k.startswith("TW_S3_"):
            os.environ.pop(k)


def test_install_contract_takes_machine_identity_as_a_plan_option(container):
    from tidewater_s3 import image
    w = World()
    planned = image.setup_plan(install_doc("plan"), container, Access(w))
    ops_ = [c["operation"] for c in planned["plan"]["calls"]]
    assert ops_ == ["MakeMachineIdentity", "CreateTrustAnchor", "CreateRole", "PutRolePolicy", "CreateProfile",
                    "WriteMachineSignIn"]
    assert "CreateUser" not in ops_ and "CreateAccessKey" not in ops_     # no runner user, no long-lived key
    seen = []
    done = image.setup_apply(install_doc("apply", planned["plan"]), container, Access(w),
                             check_machine=lambda *a: seen.append(a) or "")
    assert done["status"] == "done" and "signed in as it with its own key" in done["read_back"]
    assert not (container / "aws" / "credentials").exists()
    config = (container / "aws" / "config").read_text()
    assert config.splitlines()[2] == "[default]" and "credential_process = " in config
    assert (container / "settings.toml").read_text() == f'account_id = "{ACCOUNT}"\nregions = ["{REGION}"]\n'
    folder, region, anchor, profile, role = seen[0]
    assert folder == container / "state" / ID.FOLDER_NAME and role == ROLE_ARN and anchor.startswith("arn:aws:rolesanywhere:")
    assert ID.config_arns(folder) == {"region": REGION, "trust_anchor_arn": anchor, "profile_arn": profile,
                                      "role_arn": ROLE_ARN}


@pytest.mark.parametrize("options", [{"machine_identity": "yes"}, {"other": True}, ["machine_identity"]])
def test_install_contract_refuses_unknown_options(container, options):
    from tidewater_s3 import image
    with pytest.raises(image.SetupFailed, match="setup options"):
        image.setup_plan(install_doc("plan", options=options), container, Access(World()))


def test_install_contract_without_the_option_is_unchanged(container):
    from tidewater_s3 import image
    assert image.options_of({}) == {"machine_identity": False}
    assert image.options_of({"options": None}) == {"machine_identity": False}


# ------------------------------------------------------------ the live test script (never run here)

def _live():
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "scripts" / "live_machine_identity.py"
    spec = importlib.util.spec_from_file_location("live_machine_identity", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_live_script_refuses_without_the_owners_yes(capsys):
    assert _live().main([]) == 2
    assert "Refused" in capsys.readouterr().out


def test_live_script_applies_only_the_machine_parts(tmp_path):
    live = _live()
    s, w = settings(tmp_path), World()
    people = trust_policy(s, ACCOUNT)
    other = {"Sid": "SomeoneElse", "Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"},
             "Action": "sts:AssumeRole"}
    w.roles[ROLE] = {"RoleName": ROLE, "Arn": ROLE_ARN,
                     "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [people["Statement"][0], other]}}
    w.policies[ROLE, POLICY_NAME] = {"Version": "2012-10-17", "Statement": []}     # not what setup wants: left alone
    before = copy.deepcopy(w.roles[ROLE]["AssumeRolePolicyDocument"]), copy.deepcopy(w.policies)
    full = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    plan = live.machine_only(full, w.roles[ROLE]["AssumeRolePolicyDocument"], name_of(s, full), ROLE)
    assert [c.operation for c in plan.calls] == ["MakeMachineIdentity", "CreateTrustAnchor", "UpdateAssumeRolePolicy",
                                                  "CreateProfile", "WriteMachineSignIn"]
    assert apply_setup(plan, w.client, ACCOUNT).status == "done"
    assert w.policies == before[1]
    assert apply_setup(plan_machine_undo(s, w.client, ACCOUNT, remove_keys=True), w.client, ACCOUNT).status == "done"
    assert json.dumps(w.roles[ROLE]["AssumeRolePolicyDocument"]) == json.dumps(before[0])
    assert w.anchors == {} and w.profiles == {} and not ID.folder_of(s).exists()


def test_undo_keeps_the_trust_documents_other_parts_in_their_order():
    doc = {"Id": "kept", "Version": "2012-10-17", "Statement": [{"Sid": "People", "Effect": "Allow",
                                                                 "Principal": {"AWS": "arn:aws:iam::111122223333:root"},
                                                                 "Action": "sts:AssumeRole"}]}
    back = without_machine_statement(with_machine_statement(doc, machine_statement(ANCHOR_ARN, "m")))
    assert json.dumps(back) == json.dumps(doc)


def test_a_key_left_beside_the_wrong_certificate_is_made_again(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    ID.make(a, "worker-1")
    ID.make(b, "worker-1")
    (a / ID.MACHINE_KEY).write_bytes((b / ID.MACHINE_KEY).read_bytes())     # as if a renewal was cut off
    assert ID.key_matches(a) is False and ID.status(a)["renew_due"] is True
    assert ID.renew(a) is True and ID.key_matches(a) is True


def test_serials_are_long_random_and_positive(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    serials = {ID.cert_info(folder / ID.MACHINE_CERT).serial}
    for _ in range(3):
        ID.renew(folder, force=True)
        serials.add(ID.cert_info(folder / ID.MACHINE_CERT).serial)
    assert len(serials) == 4 and all(2 ** 126 <= s < 2 ** 127 for s in serials)


def test_the_chain_trusts_only_the_folders_own_authority(tmp_path):
    folder = tmp_path / "id"
    ID.make(folder, "worker-1")
    (folder / ID.CA_CERT).write_bytes((ID.make(tmp_path / "other", "worker-1") and
                                       (tmp_path / "other" / ID.CA_CERT).read_bytes()))
    assert ID.chain_ok(folder) is False


def test_openssl_errors_never_carry_its_output(tmp_path):
    with pytest.raises(ID.IdentityError) as e:
        ID.cert_info(tmp_path / "missing.pem")
    assert str(e.value) == "openssl x509 failed (exit 1)"


def test_the_guide_names_the_live_scripts_own_switch(capsys):
    guide = (Path(__file__).resolve().parent.parent / "docs" / "machine-identity.md").read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        _live().main(["--help"])
    known = capsys.readouterr().out
    named = guide.split("`scripts/live_machine_identity.py ", 1)[1].split("`", 1)[0]
    switches = [word.strip("[]") for word in named.split() if word.strip("[]").startswith("--")]
    assert switches and all(switch in known for switch in switches)


def test_live_script_prints_no_arn_or_account():
    live = _live()
    text = live.plain(f"refused for arn:aws:rolesanywhere:us-east-1:{ACCOUNT}:trust-anchor/ta-1 in {ACCOUNT}")
    assert ACCOUNT not in text and "arn:aws" not in text


def test_keys_stay_owner_only_inside_a_state_folder_others_may_pass_through(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o711)          # the Debian package's service folder: people pass through, never list
    folder = state / ID.FOLDER_NAME
    ID.make(folder, "worker-1")
    assert stat.S_IMODE(state.stat().st_mode) == 0o711           # left as the package made it
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in folder.iterdir())


def test_a_missing_state_folder_is_made_owner_only(tmp_path):
    folder = tmp_path / "new-state" / ID.FOLDER_NAME
    ID.make(folder, "worker-1")
    assert stat.S_IMODE(folder.parent.stat().st_mode) == 0o700
