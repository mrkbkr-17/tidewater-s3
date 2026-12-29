"""Reading and keeping the account's permissions, the missing-permission state, AWS's second answer and tw-s3 who.
Offline: a stand-in IAM and made-up accounts; no AWS, no sign-in."""

from __future__ import annotations

import io
import json
import stat
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from tidewater_s3 import cli
from tidewater_s3 import who_opens as OPENS
from tidewater_s3 import who_card as WHO
from tidewater_s3 import who_read as READ
from tidewater_s3 import who_words as WORDS
from tidewater_s3.grants import Grant, policy
from tidewater_s3.redact import MASK, clean, diagnostic
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.state import State, iso
from tidewater_toolkit import testing as kit

ACCOUNT, REGION, BUCKET = kit.ACCOUNT, "us-east-1", "example-data"
NOW = 1798063200.0
AWS_ADMIN = "arn:aws:iam::aws:policy/AdministratorAccess"
AWS_OTHER = "arn:aws:iam::aws:policy/SomethingNobodyHas"
OWN = f"arn:aws:iam::{ACCOUNT}:policy/ReadData"


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "made up"}}


def allow(*actions, resource="*", **more):
    return {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": list(actions), "Resource": resource, **more}]}


def encoded(doc):
    return quote(json.dumps(doc))


def user(name, *inline, attached=(), groups=(), **more):
    return {"UserName": name, "UserId": "AIDA" + name.upper().ljust(17, "X"), "Path": "/", "CreateDate": object(),
            "Arn": f"arn:aws:iam::{ACCOUNT}:user/{name}", "GroupList": list(groups),
            "UserPolicyList": [{"PolicyName": f"{name}-s3", "PolicyDocument": encoded(d)} for d in inline],
            "AttachedManagedPolicies": [{"PolicyName": a.rsplit("/", 1)[1], "PolicyArn": a} for a in attached], **more}


def role(name, *inline, attached=(), path="/"):
    return {"RoleName": name, "RoleId": "AROA" + name.upper().replace("-", "")[:17].ljust(17, "X"), "Path": path,
            "Arn": f"arn:aws:iam::{ACCOUNT}:role{path}{name}", "InstanceProfileList": [], "RoleLastUsed": {"LastUsedDate": object()},
            "AssumeRolePolicyDocument": encoded({"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole",
                                                                "Principal": {"Service": "ec2.amazonaws.com"}}]}),
            "RolePolicyList": [{"PolicyName": f"{name}-s3", "PolicyDocument": encoded(d)} for d in inline],
            "AttachedManagedPolicies": [{"PolicyName": a.rsplit("/", 1)[1], "PolicyArn": a} for a in attached]}


def managed(arn, doc):
    return {"PolicyName": arn.rsplit("/", 1)[1], "Arn": arn, "PolicyVersionList": [
        {"VersionId": "v1", "IsDefaultVersion": False, "Document": encoded(allow("s3:*"))},
        {"VersionId": "v2", "IsDefaultVersion": True, "Document": encoded(doc)}]}


OURS = [
    {"UserDetailList": [user("ana", attached=[AWS_ADMIN]), user("ben", groups=["readers"])]},
    {"RoleDetailList": [role("nightly"), role("loader", allow("s3:PutObject"))],
     "GroupDetailList": [{"GroupName": "readers", "GroupId": "AGPAX", "Path": "/", "Arn": f"arn:aws:iam::{ACCOUNT}:group/readers",
                          "GroupPolicyList": [], "AttachedManagedPolicies": [{"PolicyName": "ReadData", "PolicyArn": OWN}]}]},
    {"UserDetailList": [user("nobody")], "Policies": [managed(OWN, allow("s3:GetObject", "s3:ListBucket"))]},
]
AWS_ONES = [{"Policies": [managed(AWS_OTHER, allow("*"))]}, {"Policies": [managed(AWS_ADMIN, allow("*"))]},
            {"Policies": [managed(AWS_OTHER + "2", allow("*"))]}]


class Iam:
    """AWS's IAM with these pages. fails: {number of the call from 1: code}. says: the simulator's answer per action."""

    def __init__(self, ours=OURS, aws=AWS_ONES, fails=None, says=None):
        self.lists = {"User": ours, "AWSManagedPolicy": aws}
        self.fails, self.says = fails or {}, says
        self.asked, self.simulated = [], []

    def get_account_authorization_details(self, Filter, MaxItems, Marker=None):
        self.asked.append((Filter[0], Marker))
        if len(self.asked) in self.fails:
            raise Refused(self.fails[len(self.asked)])
        pages = self.lists[Filter[0]]
        at = int(Marker or 0)
        more = at + 1 < len(pages)
        return {"IsTruncated": more, **({"Marker": str(at + 1)} if more else {}), **pages[at]}

    def simulate_principal_policy(self, PolicySourceArn, ActionNames, ResourceArns, ContextEntries, Marker=None):
        self.simulated.append((PolicySourceArn, tuple(ActionNames), ResourceArns[0]))
        if self.says is None:
            raise Refused("AccessDenied")
        # Two pages, so paging is used.
        half = (len(ActionNames) + 1) // 2
        names = ActionNames[half:] if Marker else ActionNames[:half]
        return {"EvaluationResults": [{"EvalActionName": a, "EvalResourceName": ResourceArns[0], "MissingContextValues": [],
                                       **self.says(PolicySourceArn, a)} for a in names],
                "IsTruncated": not Marker, **({} if Marker else {"Marker": "more"})}


def allowed(arn, action):
    return {"EvalDecision": "allowed", "OrganizationsDecisionDetail": {"AllowedByOrganizations": True}}


class Control:
    def __init__(self, points=()):
        self.points = {p["Name"]: p for p in points}

    def list_access_points(self, **kw):
        return {"AccessPointList": [{"Name": n, "Bucket": BUCKET, "NetworkOrigin": "Internet"} for n in self.points]}

    def get_access_point(self, AccountId, Name):
        return {"Bucket": BUCKET, "NetworkOrigin": "Internet"}

    def get_access_point_policy(self, AccountId, Name):
        doc = self.points[Name]["Policy"]
        if isinstance(doc, str):
            raise Refused(doc)
        return {"Policy": json.dumps(doc)}

    def get_access_point_policy_status(self, AccountId, Name):
        return {"PolicyStatus": {"IsPublic": self.points[Name]["IsPublic"]}}

    def list_tags_for_resource(self, **kw):
        return {"Tags": []}


def account(iam, control=None, kms=None):
    services = {"iam": iam, "s3control": control or Control(), "kms": kms}
    return SimpleNamespace(client=lambda service, region: services[service])


@pytest.fixture
def state(tmp_path):
    return State(tmp_path / "state", clock=lambda: NOW)


def seen(*grants, encryption=None):
    return {"found": {"policy": policy(BUCKET, list(grants)), "encryption": encryption or {"algorithm": "AES256"},
                      "object_ownership": "BucketOwnerEnforced"}, "acl": None, "grants": list(grants)}


def listing(iam, state, *grants, again=False, settings=None, control=None, kms=None, encryption=None):
    doc = {"bucket": BUCKET, "region": REGION, "entries": []}
    return READ.listing(account(iam, control, kms), ACCOUNT, settings or Settings(), doc, seen(*grants, encryption=encryption),
                        state, again)


def rows(who):
    return {r["name"]: r for r in who["rows"]}


# ------------------------------------------------------------ the reader

def test_every_page_is_read_and_the_policies_are_decoded():
    iam = Iam()
    doc = READ.read_document(iam)
    assert [u["UserName"] for u in doc["UserDetailList"]] == ["ana", "ben", "nobody"]
    assert doc["RoleDetailList"][1]["RolePolicyList"] == [{"PolicyName": "loader-s3", "PolicyDocument": allow("s3:PutObject")}]
    assert doc["RoleDetailList"][0]["AssumeRolePolicyDocument"]["Statement"][0]["Principal"] == {"Service": "ec2.amazonaws.com"}
    # Only the default version, and nothing the answers do not need.
    assert doc["Policies"][0]["PolicyVersionList"] == [{"IsDefaultVersion": True, "Document": allow("s3:GetObject", "s3:ListBucket")}]
    json.dumps(doc)
    assert "CreateDate" not in str(doc) and "RoleLastUsed" not in str(doc)


def test_awss_own_policies_are_fetched_once_only_the_used_ones_and_no_further_than_needed():
    iam = Iam()
    doc = READ.read_document(iam)
    assert [p["Arn"] for p in doc["Policies"]] == [OWN, AWS_ADMIN]
    assert iam.asked == [("User", None), ("User", "1"), ("User", "2"), ("AWSManagedPolicy", None), ("AWSManagedPolicy", "1")]
    iam = Iam(ours=[{"UserDetailList": [user("ben")]}])
    READ.read_document(iam)
    assert iam.asked == [("User", None)]        # nobody has one: not asked at all


def test_a_policy_that_cannot_be_decoded_or_found_is_not_sure_and_never_a_no(state):
    odd = {**user("odd"), "UserPolicyList": [{"PolicyName": "x", "PolicyDocument": "%7Bnot json"}]}
    lost = user("lost", attached=["arn:aws:iam::aws:policy/Gone"])
    who = listing(Iam(ours=[{"UserDetailList": [odd, lost, "?"]}]), state)
    assert {n: r["status"] for n, r in rows(who).items()} == {"odd": "not_sure", "lost": "not_sure"}
    assert who["complete"] is False and "This list may be missing people" in WORDS.text(who, NOW)


@pytest.mark.parametrize("page", [{"IsTruncated": True}, {"IsTruncated": True, "Marker": "same"}, {"UserDetailList": "odd"}])
def test_a_list_that_stops_or_repeats_is_no_whole_read(page):
    iam = SimpleNamespace(get_account_authorization_details=lambda **kw: page)
    with pytest.raises(READ.HalfRead):
        READ.read_document(iam)


# ------------------------------------------------------------ the kept copy

def test_the_copy_is_kept_for_the_account_readable_by_its_owner_only_and_used_again(state):
    iam = Iam()
    doc = READ.refresh(state, account(iam), ACCOUNT, REGION)
    assert doc["state"] == "ready" and doc["read_at"] == iso(NOW)
    path = state.folder / READ.FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert READ.kept(state, ACCOUNT) == doc and READ.kept(state, "444455556666") is None
    calls = len(iam.asked)
    listing(iam, state)
    assert len(iam.asked) == calls                  # another bucket, the same copy
    listing(iam, state, again=True)
    assert len(iam.asked) == 2 * calls              # Check again


def test_a_missing_permission_is_a_state_and_the_bucket_still_shows_what_was_added_here(state):
    grants = [Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/nightly", "read"), Grant.parse(f"person:{ACCOUNT}:hana", "read-write", "reports")]
    iam = Iam(fails={1: "AccessDenied"})
    who = listing(iam, state, *grants)
    assert who["state"] == "needs_permission" and who["cannot_open"] is None and who["complete"] is False
    assert {n: (r["kind"], r["level"], r["only_folder"]) for n, r in rows(who).items()} == {
        "nightly": ("role", "read", None), "hana": ("person", "read-write", "reports/")}
    text = WORDS.text(who, NOW)
    assert "2 added here. There may be more." in text and "This list may be missing people" in text
    assert WORDS.MISSING[0] in text and "AccessDenied" not in text and iam.simulated == []
    # Once the role has it, the next look shows everyone, with nothing pressed.
    assert listing(Iam(says=allowed), state, *grants)["state"] == "ready"


def test_a_right_taken_away_takes_the_kept_copy_with_it(state):
    READ.refresh(state, account(Iam()), ACCOUNT, REGION)
    READ.refresh(state, account(Iam(fails={1: "AccessDenied"})), ACCOUNT, REGION)
    assert "document" not in json.loads((state.folder / READ.FILE).read_text())


@pytest.mark.parametrize("call, code", [(1, "Throttling"), (2, "Throttling"), (3, "AccessDenied"), (4, "ServiceFailure")])
def test_a_half_read_keeps_the_last_whole_copy_and_says_so(state, call, code):
    whole = READ.refresh(state, account(Iam()), ACCOUNT, REGION)
    doc = READ.refresh(state, account(Iam(fails={call: code})), ACCOUNT, REGION, clock=lambda: NOW + 3600)
    assert doc["state"] == "ready" and doc["document"] == whole["document"]
    assert doc["read_at"] == iso(NOW) and doc["failed_at"] == iso(NOW + 3600)
    who = listing(Iam(says=allowed), state)
    line = WORDS.checked_line(who, NOW)
    assert line == f"The check did not finish. The list below is from {WORDS.time_of(iso(NOW), NOW)}. Press Check again."
    assert READ.refresh(state, account(Iam()), ACCOUNT, REGION).get("failed_at") is None


def test_a_half_read_with_nothing_kept_is_failed_and_not_a_short_list(state):
    who = listing(Iam(fails={2: "Throttling"}), state)
    assert who["state"] == "failed" and who["rows"] == [] and who["cannot_open"] is None
    assert "The check did not finish. Press Check again." in WORDS.text(who, NOW)
    kept = json.loads((state.folder / READ.FILE).read_text())
    assert "document" not in kept and "made up" not in json.dumps(kept)


def test_an_old_copy_says_how_old_and_a_nightly_one_does_not(state):
    READ.refresh(state, account(Iam()), ACCOUNT, REGION)
    for hours, days in ((30, None), (37, 1), (75, 3)):
        later = State(state.folder, clock=lambda h=hours: NOW + h * 3600)
        who = listing(Iam(says=allowed), later)
        assert who["days_old"] == days
        line = WORDS.checked_line(who, NOW + hours * 3600)
        if days:
            assert line == f"Checked {days} day{'' if days == 1 else 's'} ago. Press Check again for today's answer."
        else:
            assert "Looked at all 5 users and roles in 1 second." in line


@pytest.mark.parametrize("text", ["", "{", "[]", '{"version": 1}', '{"version": 9, "state": "ready"}'])
def test_a_damaged_copy_is_read_anew(state, text):
    state._make_folder()
    (state.folder / READ.FILE).write_text(text)
    assert READ.kept(state, ACCOUNT) is None and listing(Iam(says=allowed), state)["state"] == "ready"


def test_a_full_state_folder_still_answers(state, monkeypatch):
    monkeypatch.setattr(State, "_write", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "full")))
    assert listing(Iam(says=allowed), state)["state"] == "ready"


def test_the_document_never_shows_in_a_diagnostic():
    doc = READ.read_document(Iam())
    shown = json.dumps(diagnostic({"document": doc}))
    assert MASK in shown and not any(word in shown for word in ("ana", "loader", "readers", "Statement", "s3:GetObject", ACCOUNT))
    assert clean(f"could not write {doc}") == MASK
    assert clean("the role's policy differs") == "the role's policy differs"


# ------------------------------------------------------------ the answers, with everything that was read

def test_the_whole_list_with_reasons_counts_and_the_rest(state):
    who = listing(Iam(says=allowed), state, Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/nightly", "read", "exports"),
                  Grant.parse(f"person:{ACCOUNT}:hana", "read"), Grant.parse("444455556666", "read"),
                  settings=Settings(grant_accounts=("444455556666",)))
    got = {n: (r["kind"], r["status"], r["level"], r["limited"], r["reason"]) for n, r in rows(who).items()}
    assert got == {"444455556666": ("account", "not_sure", None, "", "added_here"),
                   "ana": ("user", "can", "admin", "", "own_permissions"),
                   "ben": ("user", "can", "read", "", "own_permissions"),
                   "hana": ("person", "can", "read", "", "added_here"),
                   "readers": ("group", "can", "read", "", "own_permissions"),
                   "nightly": ("role", "can", "read", "", "added_here"),
                   "loader": ("role", "can", "write", "cant_delete", "own_permissions")}
    assert who["rows"][0]["status"] == "not_sure"       # those first
    assert who["totals"] == {"can_open": 6, "can_read": 5, "can_write": 2, "admin": 1, "not_sure": 1}
    assert who["looked"] == 5 and who["cannot_open"] == 1 and who["second_check"] == "done" and who["complete"] is True
    assert rows(who)["nightly"]["only_folder"] == "exports/" and rows(who)["ana"]["policy"] == "AdministratorAccess"
    text = WORDS.text(who, NOW)
    for line in ("3 people, 2 roles and 1 group.", "Can open it 6, Can read 5, Can write 2, Admin 1, Not sure 1",
                 "ana (person): Admin. Own AWS permissions", "loader (role): Write, can't delete. Own AWS permissions",
                 "nightly (role): Read. Added here", "Only in the folder exports/.", "readers (group, 1 person): Read. Own AWS permissions",
                 "A permission called AdministratorAccess does it.", "The other user or role in this account can't open this bucket.",
                 "It belongs to another AWS account.", "Can't see:"):
        assert line in text, line


def test_somebody_who_can_delete_and_not_add_is_told_so(state):
    ours = [{"RoleDetailList": [role("tidy", allow("s3:GetObject", "s3:ListBucket", "s3:DeleteObject")), role("sweep", allow("s3:DeleteObject"))]}]
    who = listing(Iam(ours=ours, says=allowed), state)
    text = WORDS.text(who, NOW)
    assert "tidy (role): Read/write, can't add. Own AWS permissions" in text and "sweep (role): Write, can't add." in text
    drawn = {n: WHO.row(r, who, [], lambda item: item["name"], frozenset()) for n, r in rows(who).items()}
    assert {n: (d["level"], d["partial"]) for n, d in drawn.items()} == {"tidy": ("Read/write", "can't add"), "sweep": ("Write", "can't add")}
    assert drawn["tidy"]["lines"][0] == {"head": "Read/write.", "text": "Can read and delete files. Can’t add them."}
    assert drawn["sweep"]["lines"][0] == {"head": "Write.", "text": "Can delete files. Can’t read or add them."}


def test_a_key_that_stops_somebody_and_one_whose_rules_were_not_read(state):
    key = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/made-up"
    rules = {"Statement": [{"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:user/ana"}, "Action": "kms:*", "Resource": "*"}]}

    class Kms:
        def __init__(self, fails=()):
            self.fails = fails

        def describe_key(self, KeyId):
            return {"KeyMetadata": {"Arn": key, "KeyManager": "CUSTOMER"}}

        def get_key_policy(self, KeyId, PolicyName):
            if "policy" in self.fails:
                raise Refused("AccessDeniedException")
            return {"Policy": json.dumps(rules)}

        def list_grants(self, KeyId, Marker=None):
            if "grants" in self.fails:
                raise Refused("AccessDeniedException")
            return {"Grants": [], "Truncated": not Marker, **({} if Marker else {"NextMarker": "1"})}
    enc = {"algorithm": "aws:kms", "kms_key": key}
    who = listing(Iam(says=allowed), state, kms=Kms(), encryption=enc)
    assert rows(who)["ana"]["level"] == "admin"
    assert (rows(who)["ben"]["level"], rows(who)["ben"]["key_stops"]) == (None, True)
    assert "Can see the list of files. Can't open them: the encryption key doesn't allow it." in WORDS.text(who, NOW)
    who = listing(Iam(says=allowed), state, kms=Kms(["policy"]), encryption=enc)
    assert rows(who)["ben"]["status"] == "not_sure" and who["key_rules"] == {"other_account": False, "rules_known": False}
    assert "Tidewater could not read the rules of the key" in WORDS.text(who, NOW)
    who = listing(Iam(says=allowed), state, kms=Kms(["grants"]), encryption=enc)
    assert rows(who)["ben"]["status"] == "not_sure"     # a grant could let them in: never a no
    other = {"algorithm": "aws:kms", "kms_key": f"arn:aws:kms:{REGION}:444455556666:key/theirs"}
    who = listing(Iam(says=allowed), state, kms=None, encryption=other)
    assert who["key_rules"]["other_account"] is True and "a key from another AWS account" in WORDS.text(who, NOW)


def test_access_points_are_read_and_one_that_is_not_makes_nobody_a_no(state):
    point = {"Name": "example", "IsPublic": False, "Policy": {"Statement": []}}
    who = listing(Iam(says=allowed), state, control=Control([point]))
    assert who["access_points"] == [{"name": "example", "public": False}] and "nobody" not in rows(who)

    class Away(Control):
        def list_access_points(self, **kw):
            raise Refused("AccessDenied")
    who = listing(Iam(says=allowed), state, control=Away())
    assert rows(who)["nobody"]["status"] == "not_sure" and who["access_points"] == []


# ------------------------------------------------------------ AWS's second answer

def test_only_yes_and_unsure_are_asked_and_agreement_changes_nothing(state):
    iam = Iam(says=allowed)
    who = listing(iam, state)
    asked = {arn.rsplit("/", 1)[1] for arn, _, _ in iam.simulated}
    assert asked == {"ana", "ben", "loader", "readers"}         # never nightly and nobody
    assert who["totals"]["not_sure"] == 0
    assert (f"arn:aws:iam::{ACCOUNT}:role/loader", ("s3:PutObject",), f"arn:aws:s3:::{BUCKET}/*") in iam.simulated


def test_without_the_right_it_is_left_out_with_no_error_and_the_list_says_what_it_cannot_see(state):
    with_it, without = listing(Iam(says=allowed), state), listing(Iam(), state)
    assert without["second_check"] == "not_allowed" and without["rows"] == with_it["rows"]
    line = "Your organization may set limits Tidewater can't see from this account."
    assert line in WORDS.text(without, NOW) and line not in WORDS.text(with_it, NOW)


def by(decision, organization=True, missing=(), who="loader"):
    def says(arn, action):
        if not arn.endswith(who):
            return allowed(arn, action)
        return {"EvalDecision": decision, "OrganizationsDecisionDetail": {"AllowedByOrganizations": organization},
                "MissingContextValues": list(missing)}
    return says


def test_where_aws_says_no_the_answer_is_not_sure(state):
    for decision in ("implicitDeny", "explicitDeny"):
        row = rows(listing(Iam(says=by(decision)), state))["loader"]
        assert (row["status"], row["level_if"], row["why_unsure"]) == ("not_sure", "write", "pattern")


def test_an_organization_that_blocks_it_is_a_no_and_with_an_open_question_not_sure(state):
    assert "loader" not in rows(listing(Iam(says=by("explicitDeny", False)), state))
    who = listing(Iam(says=by("explicitDeny", False, ["aws:RequestedRegion"])), state)
    assert rows(who)["loader"]["why_unsure"] == "organization"
    assert "Why not sure. Your organization may set limits" in WORDS.text(who, NOW)


def test_what_the_bucket_gives_is_not_held_against_aws_which_was_not_told_of_it(state):
    grant = Grant.parse(f"arn:aws:iam::{ACCOUNT}:role/nightly", "read")
    assert rows(listing(Iam(says=by("implicitDeny", who="nightly")), state, grant))["nightly"]["status"] == "can"
    assert rows(listing(Iam(says=by("explicitDeny", who="nightly")), state, grant))["nightly"]["status"] == "not_sure"
    assert "nightly" not in rows(listing(Iam(says=by("explicitDeny", False, who="nightly")), state, grant))


def test_a_condition_the_list_counts_as_met_is_no_disagreement(state):
    row = rows(listing(Iam(says=by("implicitDeny", missing=["aws:SourceVpce"])), state))["loader"]
    assert row["status"] == "can"
    row = rows(listing(Iam(says=by("implicitDeny", missing=["aws:PrincipalTag/team"])), state))["loader"]
    assert row["status"] == "not_sure"


def test_an_unsure_answer_never_becomes_a_yes(state):
    doubtful = allow("s3:GetObject", Condition={"StringEquals": {"aws:PrincipalTag/team": "data"}})
    who = listing(Iam(ours=[{"RoleDetailList": [role("tagged", doubtful)]}], says=allowed), state)
    assert rows(who)["tagged"]["status"] == "not_sure" and rows(who)["tagged"]["why_unsure"] == "label"


def test_a_group_and_a_person_from_the_sign_in_list_follow_their_sign_in_role(state):
    sso = "AWSReservedSSO_Analysts_0123456789abcdef"
    ours = [{"RoleDetailList": [role(sso, allow("s3:GetObject"), path=OPENS.SSO_PATH)]}]
    settings = Settings(group_roles={"analysts": sso})
    who = listing(Iam(ours=ours, says=allowed), state, Grant.parse(f"person:{ACCOUNT}:hana", "read"), settings=settings)
    assert rows(who)["analysts"]["level"] == "read" and rows(who)["analysts"]["source"] == "identity_center"
    assert "Analysts (sign-in role) (role): Read" in WORDS.text(who, NOW)
    who = listing(Iam(ours=ours, says=by("explicitDeny", False, who=sso)), state, Grant.parse(f"person:{ACCOUNT}:hana", "read"),
                  settings=settings)
    assert set(rows(who)) == {"hana"} and rows(who)["hana"]["why_unsure"] == "organization"


def test_another_accounts_role_of_the_same_name_does_not_answer_for_a_group(state):
    sso = "AWSReservedSSO_Analysts_0123456789abcdef"
    ours = [{"RoleDetailList": [role(sso, allow("s3:GetObject"), path=OPENS.SSO_PATH)]}]
    elsewhere = Grant.parse(f"arn:aws:iam::444455556666:role/{sso}", "write")
    who = listing(Iam(ours=ours, says=allowed), state, elsewhere, settings=Settings(group_roles={"analysts": sso}))
    assert rows(who)["analysts"]["level"] == "read" and rows(who)["analysts"]["status"] == "can"


def test_a_check_cut_short_keeps_the_answers_and_says_so(state, monkeypatch):
    def busy(arn, action):
        raise Refused("Throttling")
    who = listing(Iam(says=busy), state)
    assert who["second_check"] == "partly" and who["totals"]["can_open"] == 4
    monkeypatch.setattr(READ, "MAX_SECOND", 1)
    assert listing(Iam(says=allowed), state)["second_check"] == "partly"


# ------------------------------------------------------------ the command, the nightly check, Disconnect

@pytest.fixture
def made_up(tmp_path, monkeypatch):
    sample = Sample(Settings(), folder=tmp_path / "sample")
    monkeypatch.setenv("TW_S3_STATE_DIR", str(tmp_path / "kept"))
    yield sample
    sample.close()


def run(argv, aws):
    out, err = io.StringIO(), io.StringIO()
    return cli.main(argv, aws=aws, out=out, err=err), out.getvalue(), err.getvalue()


def give(sample, iam):
    """The sample account's own access, with this IAM behind it and no longer said to be the sample."""
    real = sample.aws.client
    aws = SimpleNamespace(account_id=sample.aws.account_id, s3=sample.aws.s3, cloudwatch=sample.aws.cloudwatch,
                          client=lambda service, region: iam if service == "iam" else real(service, region))
    return aws


def test_tw_s3_who_shows_the_list_and_the_versioned_json_beside_the_old_keys(made_up, tmp_path):
    aws = give(made_up, Iam(says=allowed))
    code, out, _ = run(["who", "crm-prod-use1-k3x9", "--json"], aws)
    doc = json.loads(out)
    assert code == 0 and doc["identities"]["version"] == 1 and doc["identities"]["state"] == "ready"
    assert {"bucket", "region", "managed", "public", "entries", "notes"} <= set(doc)
    assert (tmp_path / "kept" / READ.FILE).is_file()
    code, text, _ = run(["who", "crm-prod-use1-k3x9"], aws)
    assert code == 0 and text.startswith("Who can open this bucket:") and "Who can reach crm-prod-use1-k3x9" in text
    assert "are not listed: that needs an internal-access analyzer" not in text


def test_check_again_reads_anew(made_up):
    iam = Iam(says=allowed)
    aws = give(made_up, iam)
    run(["who", "crm-prod-use1-k3x9"], aws)
    first = len(iam.asked)
    run(["who", "crm-prod-use1-k3x9"], aws)
    assert len(iam.asked) == first
    run(["who", "crm-prod-use1-k3x9", "--check-again"], aws)
    assert len(iam.asked) == 2 * first


def test_the_sample_shows_the_state_before_the_new_permissions_and_keeps_nothing(made_up, tmp_path):
    code, out, _ = run(["who", "crm-prod-use1-k3x9"], made_up.aws)
    assert code == 0 and "There may be more." in out and not (tmp_path / "kept" / READ.FILE).exists()


def test_the_kept_check_reads_the_account_and_a_plain_check_does_not(made_up, tmp_path):
    iam = Iam()
    aws = give(made_up, iam)
    run(["check", "--json"], aws)
    assert iam.asked == []
    code, out, err = run(["check", "--save", "--json"], aws)
    assert iam.asked and (tmp_path / "kept" / READ.FILE).is_file()
    assert "UserDetailList" not in out + err and "ana" not in json.loads(out)


def test_forget_takes_the_copy_away(state):
    READ.refresh(state, account(Iam()), ACCOUNT, REGION)
    member = State(state.folder / "accounts" / "444455556666")      # an account under All accounts keeps its own
    member._write(READ.FILE, {"version": READ.VERSION, "account": "444455556666", "state": READ.NEEDS_PERMISSION})
    READ.forget(state.folder)
    READ.forget(state.folder)
    assert not list(state.folder.rglob(READ.FILE))


# ------------------------------------------------------------ the words

def test_the_mockups_words_are_used_word_for_word():
    assert WORDS.TITLE == "Who can open this bucket"
    assert [label for _, label in WORDS.TILES] == ["Can open it", "Can read", "Can write", "Admin", "Not sure"]
    assert WORDS.UNSURE["label"].endswith("Tidewater can't tell who that is ahead of time.")
    assert WORDS.UNSURE["second_step"] == "Only after a second sign-in step. Tidewater can't tell if this person uses one."
    assert WORDS.others_line(168) == "The other 168 users and roles in this account can't open this bucket."
