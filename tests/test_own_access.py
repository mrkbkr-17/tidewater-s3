"""What can this person open (own_access.py): the who-can-open work turned round.

Offline, a stand-in AWS and made-up accounts. The pairs come from the same helpers as test_who_opens.py."""

import json
from types import SimpleNamespace

import pytest
import test_who_opens as T
from tidewater_s3 import own_access as OWN
from tidewater_s3 import who_opens as W
from tidewater_s3 import who_read as READ
from tidewater_s3.grants import Grant
from tidewater_s3.settings import Settings
from tidewater_s3.state import State

A, KEY, REGION = T.A, T.KEY, T.REGION
allow, deny, doc, named = T.allow, T.deny, T.doc, T.named
SSO = "AWSReservedSSO_Reader_0a1b2c3d4e5f6071"
HANA = OWN.SignedIn(T.USER)
KMS = {"algorithm": "aws:kms", "kms_key": KEY}
GRANTED_HANA = {"Statement": Grant.parse(f"person:{A}:hana", "read", "reports").statements("people")}


class Failed(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "made up: user/ben may not do this"}}


class Aws:
    """The account: its permissions document and its buckets {name: {"policy", "kms", "fails"}}. Counts every call."""

    def __init__(self, document, buckets, fails=None, says=None):
        self.document, self.buckets, self.fails, self.says = document, buckets, fails, says
        self.calls = []

    def s3(self, region):
        return self

    def client(self, service, region):
        return self

    def __getattr__(self, method):
        if not method.startswith(("get_", "list_", "describe_", "simulate_")):
            raise AttributeError(method)
        return lambda **kw: self._call(method, kw)

    def _call(self, method, kw):
        name = kw.get("Bucket") or kw.get("KeyId") or ""
        self.calls.append((method, name))
        about = self.buckets.get(name, {})
        if about.get("fails"):
            raise Failed(about["fails"])
        if method == "get_account_authorization_details":
            if self.fails:
                raise Failed(self.fails)
            return {"IsTruncated": False, **self.document}
        if method == "list_buckets":
            return {"Buckets": [{"Name": n, "BucketRegion": REGION} for n in self.buckets]}
        if method == "simulate_principal_policy":
            if self.says is None:
                raise Failed("AccessDenied")
            return {"EvaluationResults": [{"EvalActionName": a, "EvalDecision": self.says(kw["PolicySourceArn"], kw["ResourceArns"][0]),
                                           "MissingContextValues": []} for a in kw["ActionNames"]]}
        if method == "get_bucket_policy":
            if not about.get("policy"):
                raise Failed("NoSuchBucketPolicy")
            return {"Policy": json.dumps(about["policy"])}
        if method == "get_bucket_encryption":
            default = {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": KEY} if about.get("kms") else {"SSEAlgorithm": "AES256"}
            return {"ServerSideEncryptionConfiguration": {"Rules": [{"ApplyServerSideEncryptionByDefault": default}]}}
        if method == "get_bucket_ownership_controls":
            return {"OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]}}
        return {"get_public_access_block": {}, "get_bucket_versioning": {}, "get_bucket_lifecycle_configuration": {},
                "get_bucket_tagging": {"TagSet": []}, "get_bucket_logging": {}, "list_access_points": {},
                "describe_key": {"KeyMetadata": {"Arn": KEY, "KeyManager": "CUSTOMER"}},
                "get_key_policy": {"Policy": json.dumps(doc(T.HANDS_OVER))}, "list_grants": {"Grants": []}}[method]


def on(name, *actions, folder=""):
    return allow(list(actions), [f"arn:aws:s3:::{name}", f"arn:aws:s3:::{name}/{folder}*"])


def ask(aws, who=HANA, about="", **more):
    return OWN.what_opens(aws, A, Settings(), who, about, **more)


def rows(found):
    return {r["bucket"]: r for r in found["rows"]}


# ------------------------------------------------------------ both directions, one answer

def odd_buckets():
    def made(name, policy=None, **more):
        found = {"policy": policy, "encryption": more.pop("encryption", {"algorithm": "AES256"}), **more.pop("found", {})}
        return W.bucket_of(name, A, found, region=REGION, **more)
    point = {"name": "desk", "arn": f"arn:aws:s3:{REGION}:{A}:accesspoint/desk", "network": "Internet",
             "policy": doc(allow("s3:GetObject", f"arn:aws:s3:{REGION}:{A}:accesspoint/desk/object/*", Principal="*"))}
    everything = doc(allow("s3:*", "*", Principal={"AWS": A}))
    return [made("plain"), made("ledger-1"), made("job-5-out"), made("unreadable", "?"), made("people", GRANTED_HANA),
            made("denied", doc(deny("s3:*", "*", Principal="*"))),
            made("one-role", doc(named(f"arn:aws:iam::{A}:role/job-5", "s3:GetObject", "arn:aws:s3:::one-role/in/*"))),
            made("tagged", doc(allow("s3:GetObject", "arn:aws:s3:::tagged/*", Principal="*", Condition=T.TAGGED))),
            made("locked", encryption=KMS, key={"arn": KEY, "manager": "CUSTOMER", "policy": doc(T.HANDS_OVER), "grants": []}),
            made("lost-key", encryption=KMS, key={"arn": KEY}), made("points", everything, points=[point]),
            made("points-not-read", everything, points="unreadable"),
            made("open-acl", found={"object_ownership": "ObjectWriter"}, acl={"grants": [T.PUBLIC], "error": None})]


def test_both_directions_agree_on_every_pair():
    permissions = T.large_account(60)
    permissions["UserDetailList"].append(T.user(allow("s3:GetObject", "*", Condition=T.TAGGED), name="maybe", groups=["gone"]))
    permissions["RoleDetailList"].append(T.role(allow("s3:Get*"), name=SSO, path=W.SSO_PATH))
    reading = OWN.Reading(odd_buckets())
    people, _, _ = W.identities(permissions, A)
    turned = {}
    for who in people:
        assert OWN.find(permissions, A, who.arn) == who
        turned[who.arn] = rows(OWN.answer(who, reading))
    seen = set()
    for bucket in reading.buckets:
        listed = W.who_can_open(bucket, permissions)["identities"]
        assert len(listed) == len(people) == 92
        for row in listed:
            mine, status = turned[row["arn"]].get(bucket.name), READ.status_of(row)
            seen.add(status)
            if mine is None:
                assert status == "cannot", (bucket.name, row["name"])
                continue
            assert {k: a["answer"] for k, a in mine["answers"].items()} == {READ.ASKED[c]: a["answer"] for c, a in row["answers"].items()}
            assert (mine["level"], mine["level_if"], mine["limited"]) == (row["level"], row["level_if"], row["partial"])
            # The one difference: a rule for one sign-in of the role. The bucket's list shows that person in a row of their own.
            assert mine["status"] == status or (status, mine["why_unsure"]) == ("cannot", OWN.ONE_SIGN_IN)
    assert seen == {"can", "not_sure", "cannot"}


def test_the_whole_way_with_awss_second_answer_agrees_too():
    document = T.account(T.user(on("a", "s3:GetObject"), on("b", "s3:PutObject")), T.user(on("b", "s3:*"), name="ben"), T.role(on("c", "s3:*")))
    aws = Aws(document, {n: {} for n in "abc"}, says=lambda arn, where: "implicitDeny" if ":::b/" in where else "allowed")
    listed = {}
    for name in aws.buckets:
        found = {"policy": None, "encryption": {"algorithm": "AES256"}, "object_ownership": "BucketOwnerEnforced"}
        who = READ.listing(aws, A, Settings(), {"bucket": name, "region": REGION, "entries": []}, {"found": found, "acl": None, "grants": []}, None)
        listed |= {(r["arn"], name): (r["status"], r["level"], r["answers"]) for r in who["rows"]}
    turned = {}
    for arn in (T.USER, f"arn:aws:iam::{A}:user/ben", T.ROLE):
        found = ask(aws, OWN.SignedIn(arn))
        assert found["second_check"] == "done"
        turned |= {(arn, r["bucket"]): (r["status"], r["level"], {k: a["answer"] for k, a in r["answers"].items()}) for r in found["rows"]}
    assert turned == listed and turned[(T.USER, "b")][0] == "not_sure"


# ------------------------------------------------------------ how, and through what

def test_how_they_can_open_it_and_through_what():
    document = T.account(T.user(on("own", "s3:GetObject", "s3:ListBucket"), groups=["readers"]),
                         groups=[T.group("readers", on("team", "s3:GetObject", "s3:PutObject", "s3:DeleteObject", folder="in/"))])
    aws = Aws(document, {"own": {}, "team": {}, "shared": {"policy": doc(named(T.USER, "s3:GetObject", "arn:aws:s3:::shared/*"))}, "closed": {}})
    found = ask(aws)
    got = rows(found)
    assert found["state"] == "ready" and found["cannot_open"] == 1 and found["looked"] == 4 and set(got) == {"own", "team", "shared"}
    assert got["own"]["level"] == "read" and got["own"]["through"] == [{"kind": "own_rule", "policy": "inline"}]
    assert got["team"]["level"] == "read-write" and got["team"]["only_some_files"] and got["team"]["answers"]["to_add"]["only"] == "in/"
    assert got["team"]["through"] == [{"kind": "group", "name": "readers", "policy": "readers-inline"}]
    assert got["shared"]["through"] == [{"kind": "bucket_rule"}] and not got["shared"]["only_some_files"]


def test_one_sign_in_of_a_role_gets_the_roles_access_and_what_was_given_to_that_person():
    document = T.account(T.role(name=SSO, path=W.SSO_PATH))
    aws = Aws(document, {"people": {"policy": GRANTED_HANA}})
    signed = f"arn:aws:sts::{A}:assumed-role/{SSO}/"
    mine = ask(aws, OWN.SignedIn(signed + "hana"))
    assert mine["person"] == {"kind": "role", "name": SSO, "sign_in": "hana"}
    assert rows(mine)["people"]["status"] == "can" and rows(mine)["people"]["answers"]["to_read"]["only"] == "reports/"
    other = ask(aws, OWN.SignedIn(signed + "ben"))
    assert other["rows"] == [] and other["cannot_open"] == 1
    role = ask(aws, OWN.SignedIn(f"arn:aws:iam::{A}:role{W.SSO_PATH}{SSO}"))      # which sign-in was not said
    assert (rows(role)["people"]["status"], rows(role)["people"]["why_unsure"]) == ("not_sure", "one_sign_in")


# ------------------------------------------------------------ never a no on a guess

def test_what_could_not_be_read_is_not_sure_and_never_a_no():
    aws = Aws(T.account(T.user()), {"refused": {"fails": "AccessDenied"}, "closed": {}, "odd": {"policy": {"Statement": "?"}}})
    found = ask(aws)
    assert {n: (r["status"], r["why_unsure"]) for n, r in rows(found).items()} == {
        "refused": ("not_sure", "not_read"), "odd": ("not_sure", "pattern")}
    assert (found["cannot_open"], found["not_read"], found["looked"]) == (1, 1, 2)


@pytest.mark.parametrize("fails,state", [("AccessDenied", "needs_permission"), ("Throttling", "failed")])
def test_without_the_accounts_permissions_there_is_a_state_and_no_list(fails, state):
    aws = Aws({}, {"a": {}}, fails=fails)
    found = ask(aws)
    assert found["state"] == state and found["rows"] == [] and found["cannot_open"] is None
    assert ("list_buckets", "") not in aws.calls


@pytest.mark.parametrize("arn", ["", f"arn:aws:iam::{A}:root", f"arn:aws:iam::{A}:user/new", f"arn:aws:sts::{T.OTHER}:assumed-role/etl/x"])
def test_somebody_the_account_does_not_have_is_said_and_never_no_access(arn):
    found = ask(Aws(T.account(T.user(), T.role()), {"a": {}}), OWN.SignedIn(arn))
    assert found["state"] == "not_matched" and found["cannot_open"] is None and found["person"] is None


def test_a_bucket_list_that_fails_is_a_state():
    aws = Aws(T.account(T.user()), {})
    aws.s3 = lambda region: SimpleNamespace(list_buckets=lambda **kw: (_ for _ in ()).throw(Failed("AccessDenied")))
    found = ask(aws)
    assert found["state"] == "failed" and found["cannot_open"] is None


# ------------------------------------------------------------ hundreds of buckets

def test_each_rule_is_read_once_and_it_stops_at_the_limit_and_says_so(tmp_path):
    aws = Aws(T.account(T.user(allow("s3:*"), allow("kms:*"))), {f"b-{i:03d}": {"kms": True} for i in range(320)})
    state = State(tmp_path / "state")
    found = ask(aws, state=state, limit=300)
    assert found["looked"] == len(found["rows"]) == 300 and found["left_out"] == 20 and found["cannot_open"] == 0
    assert {r["status"] for r in found["rows"]} == {"can"}
    reads = [c for c in aws.calls if c[0] != "simulate_principal_policy"]
    once = [c for c in reads if c[0] not in ("list_access_points",)]
    assert len(once) == len(set(once))          # the one key of 300 buckets too
    assert sum(c[0] == "get_bucket_policy" for c in reads) == 300
    reading = OWN.read_buckets(aws, A, Settings(), 300)
    before = len(aws.calls)
    ask(aws, OWN.SignedIn(T.USER, team=True), state=state, reading=reading)
    assert {c[0] for c in aws.calls[before:]} == {"simulate_principal_policy"}      # the next person: nothing read again


def test_awss_second_answer_stops_at_its_own_limit_and_says_so():
    aws = Aws(T.account(T.user(allow("s3:*"))), {f"b-{i:03d}": {} for i in range(120)}, says=lambda arn, where: "allowed")
    assert ask(aws)["second_check"] == "partly"
    assert len({c for c in aws.calls if c[0] == "simulate_principal_policy"}) == 1


def test_a_sign_in_that_runs_out_half_way_is_not_asked_on():
    aws = Aws(T.account(T.user(allow("s3:*"))), {"a": {}, "b": {"fails": "ExpiredToken"}, "c": {}, "d": {}})
    found = ask(aws)
    assert [(r["bucket"], r["status"]) for r in found["rows"]] == [("a", "can"), ("b", "not_sure"), ("c", "not_sure"), ("d", "not_sure")]
    assert not any(name in ("c", "d") for _, name in aws.calls)


# ------------------------------------------------------------ privacy

@pytest.mark.parametrize("about", [f"arn:aws:iam::{A}:user/ben", f"arn:aws:iam::{A}:user/nobody", T.ROLE])
def test_asking_about_somebody_else_is_refused_before_anything_is_read(about):
    aws = Aws(T.account(T.user(), T.user(name="ben"), T.role()), {"a": {}})
    for who in (HANA, OWN.SignedIn(""), OWN.SignedIn(T.USER, team="no")):
        with pytest.raises(OWN.NotYours) as refused:
            ask(aws, who, about)
        assert str(refused.value) == "You can only ask about your own access."
    assert aws.calls == []


def test_another_sign_in_of_the_same_role_is_somebody_else():
    signed = f"arn:aws:sts::{A}:assumed-role/{SSO}/"
    with pytest.raises(OWN.NotYours):
        OWN.allowed(OWN.SignedIn(signed + "hana"), signed + "ben")
    assert OWN.allowed(OWN.SignedIn(signed + "hana"), signed + "hana") == signed + "hana"


def test_the_console_team_may_ask_about_somebody_else():
    aws = Aws(T.account(T.user(), T.user(on("a", "s3:GetObject"), name="ben")), {"a": {}})
    found = ask(aws, OWN.SignedIn(T.USER, team=True), f"arn:aws:iam::{A}:user/ben")
    assert found["person"]["name"] == "ben" and rows(found)["a"]["level"] == "read"
    assert ask(aws, OWN.SignedIn(T.USER, team=True))["person"]["name"] == "hana"


def test_the_answer_names_nobody_else_and_no_rule_that_is_not_theirs():
    ben, etl = f"arn:aws:iam::{A}:user/ben", T.ROLE
    mixed = doc(named([T.USER, ben, etl], "s3:GetObject", "arn:aws:s3:::mixed/*", Sid="HanaAndBen"),
                {"Sid": "BenOnly", "Effect": "Allow", "Principal": {"AWS": T.USER}, "Action": "s3:PutObject", "NotResource": "arn:aws:s3:::mixed/ben-private/*"},
                named(ben, "s3:*", "arn:aws:s3:::mixed/*", Sid="BenAll"))
    document = T.account(T.user(on("own", "s3:GetObject"), groups=["readers"]), T.user(name="ben", groups=["readers", "secret-team"]), T.role(),
                         groups=[T.group("readers", on("team", "s3:GetObject")), T.group("secret-team", on("vault", "s3:*"))])
    aws = Aws(document, {"own": {}, "team": {}, "vault": {}, "mixed": {"policy": mixed}, "unread": {"fails": "AccessDenied"}})
    found = ask(aws)
    text = json.dumps(found).lower()
    assert set(rows(found)) == {"own", "team", "mixed", "unread"} and rows(found)["mixed"]["level"] == "read-write"
    assert rows(found)["mixed"]["answers"]["to_add"] == {"answer": "yes", "only": None, "some_files": True, "why_unsure": None}
    for other in ("ben", "secret-team", "etl", "vault", "arn:"):
        assert other not in text, other
