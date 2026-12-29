"""Bucket policies in odd but valid JSON: one thing or a list of one, one statement with no list, numbers and true without
quotes, NotPrincipal, NotAction, NotResource and wildcards. AWS reads each the same as its plain spelling, so the tool must
too: no difference where there is none, and words that say what the statement does.

tests/test_bucket_policy_read.py has the damaged and very large ones. On the sample, and on Moto in the extra run. Offline.
"""

import json

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import exposure as E
from tidewater_s3 import openness as O
from tidewater_s3 import point_words as PW
from tidewater_s3 import reach as R
from tidewater_s3.access_points import _delegates
from tidewater_s3.change import _delivery_allowed, plan_adopt
from tidewater_s3.grants import DELEGATE_SID, delegation_statement
from tidewater_s3.lens import lens_allowed, lens_statement
from tidewater_s3.malware import DENY, deny_statement
from tidewater_s3.plan import same
from tidewater_s3.recipe import access_log_statement, tls_only_policy

from test_bucket_policy_read import B, OPEN, OTHER, PLAN, REGION, S, TLS, WANTED, bucket, but, statements  # noqa: F401
from test_s3_round_trip import backend  # noqa: F401

ARN = f"arn:aws:s3:::{B}"


def listed(value):
    """Every single value of a statement as a list of one."""
    if isinstance(value, dict):
        return {k: listed(v) for k, v in value.items()}
    return value if isinstance(value, list) else [value]


def respelled(st):
    """The same statement as another tool may write it."""
    cond = {op: {k.upper(): [False if v == "false" else v] for k, v in block.items()} for op, block in st["Condition"].items()}
    return {**st, "Principal": {"AWS": ["*"]}, "Action": ["S3:*"], "Resource": list(reversed(st["Resource"])), "Condition": cond}


# ------------------------------------------------------------ the same policy in another spelling

@pytest.mark.parametrize("change", [
    {"Action": ["s3:GetObject"]}, {"Action": "S3:getobject"},
    {"Resource": [f"{ARN}/*"]}, {"Principal": {"AWS": [OTHER]}}, {"Principal": {"AWS": f"arn:aws:iam::{OTHER}:root"}},
    {"Condition": {"Bool": {"AWS:SecureTransport": [True]}, "NumericLessThan": {"s3:max-keys": ["10"]}}}], ids=json.dumps)
def test_another_spelling_is_the_same_policy(change):
    plain = but(Principal={"AWS": OTHER}, Condition={"Bool": {"aws:SecureTransport": "true"},
                                                     "NumericLessThan": {"s3:max-keys": 10}})
    for other in (statements({**plain, **change}), {**statements(), "Statement": {**plain, **change}}):
        assert same({"policy": statements(plain)}, {"policy": other})
        assert same({"Policy": json.dumps(statements(plain))}, {"Policy": json.dumps(other)})


@pytest.mark.parametrize("change", [
    {"Action": "s3:PutObject"}, {"Action": ["s3:GetObject", "s3:PutObject"]}, {"Resource": ARN}, {"Principal": {"AWS": ACCOUNT}},
    {"Principal": {"Service": OTHER}}, {"Effect": "Deny"}, {"Sid": "Other"}, {"Action": None, "NotAction": "s3:GetObject"},
    {"Principal": None, "NotPrincipal": {"AWS": OTHER}}, {"Resource": None, "NotResource": f"{ARN}/*"},
    {"Resource": f"{ARN}/A*"}, {"Condition": {"Bool": {"aws:SecureTransport": "false"}}}, {"Condition": None}], ids=json.dumps)
def test_another_meaning_is_still_a_difference(change):
    plain = but(Principal={"AWS": OTHER}, Condition={"Bool": {"aws:SecureTransport": "true"}})
    other = {k: v for k, v in {**plain, **change}.items() if v is not None}
    assert not same({"policy": statements(plain)}, {"policy": statements(other)})


def test_the_tools_policy_respelled_is_no_difference(bucket):
    bucket.put(statements(*[respelled(s) for s in reversed(TLS)]))
    _, out, _ = bucket.run("check", "--json")
    [entry] = [b for b in json.loads(out)["buckets"] if b["bucket"] == B]
    assert entry["status"] == "ok" and entry["exposure"]["tls_only"] is True
    assert json.loads(bucket.run("who", B, "--json")[1])["entries"] == []
    bucket.put(statements(*TLS, OPEN))
    _, out, _ = bucket.run("check", "--json")
    [entry] = [b for b in json.loads(out)["buckets"] if b["bucket"] == B]
    assert [d["setting"] for d in entry["differences"]] == ["policy"]


# ------------------------------------------------------------ in words

def entry(st, name=B):
    [found] = R.reach_from({"policy": {"Version": "2012-10-17", "Statement": st}}, name, REGION, S, None)["entries"]
    return found


@pytest.mark.parametrize("st", [
    OPEN, but(Principal={"AWS": OTHER}), but(Principal=None, NotPrincipal={"AWS": OTHER}),
    but(Action=None, NotAction="s3:DeleteObject"), but(Resource=None, NotResource=f"{ARN}/private/*")], ids=json.dumps)
def test_one_thing_or_a_list_of_one_reads_the_same(st):
    many = {k: v if k in ("Sid", "Effect") or v == "*" else listed(v) for k, v in st.items()}
    assert entry(st) == entry(many) == entry([many])


@pytest.mark.parametrize("who, words, public", [
    ({"AWS": OTHER}, f"anyone except {OTHER}", True), ({"AWS": [OTHER, ACCOUNT]}, f"anyone except {OTHER}, {ACCOUNT}", True),
    ({"Service": "s3.amazonaws.com"}, "anyone except Service s3.amazonaws.com", True),
    ("*", "no one (its NotPrincipal leaves everyone out)", False), ({"AWS": ["*"]}, "no one (its NotPrincipal leaves everyone out)", False)])
def test_not_principal_in_words(who, words, public):
    allow = but(Principal=None, NotPrincipal=who)
    assert (entry(allow)["who"], entry(allow)["public"]) == (words, public)
    deny = entry({**allow, "Effect": "Deny"})
    assert (deny["who"], deny["public"]) == (words, False)
    limited = entry({**allow, "Condition": {"StringEquals": {"aws:PrincipalOrgID": "o-madeup"}}})
    assert (limited["who"], limited["public"]) == (words, False)


@pytest.mark.parametrize("left_out, words", [
    ("s3:GetObject", "everything except read"), (["s3:DeleteObject", "S3:putobject"], "everything except delete, write"),
    # One setting left out: the others, such as changing the policy, are given. "except settings" hid that.
    ("s3:GetBucketPolicy", "everything except s3:GetBucketPolicy"),
    (["s3:ListBucket", "s3:PutBucketTagging"], "everything except list, s3:PutBucketTagging"),
    ("s3:GetObjectTagging", "everything except s3:GetObjectTagging"), ("s3:Delete*", "everything except delete"),
    ("s3:*", "nothing"), (["*"], "nothing"), ([], "everything")])
def test_not_action_in_words(left_out, words):
    assert entry(but(Action=None, NotAction=left_out))["access"] == words


@pytest.mark.parametrize("resource, words", [
    (ARN, "the bucket"), ([f"{ARN}/*"], "all objects"), (f"{ARN}/**", "all objects"), ("*", "the bucket, all objects"),
    (f"{ARN}*", "the bucket, all objects"), ("arn:aws:s3:::*", "the bucket, all objects"), ("arn:aws:s3:::*/*", "all objects"),
    (f"arn:aws:s3:::{B[:4]}*/raw/*", "raw/"), (f"arn:aws:s3:::{B[:-1]}?", "the bucket"),
    (f"{ARN}/raw/*", "raw/"), (f"{ARN}/raw", "raw"), (f"{ARN}/raw*", "names starting with raw"), (f"{ARN}/*.csv", "*.csv"),
    (f"{ARN}/raw/${{aws:username}}/*", "raw/${aws:username}/"), ("arn:aws:s3:::other/*", "arn:aws:s3:::other/*"),
    (f"{ARN}-logs/*", f"{ARN}-logs/*"), ("arn:aws:s3:::other*", "arn:aws:s3:::other*")])
def test_resources_in_words(resource, words):
    assert entry(but(Resource=resource))["where"] == words


@pytest.mark.parametrize("left_out, words", [
    (f"{ARN}/private/*", "all but private/"), ([f"{ARN}/a/*", f"{ARN}/b*"], "all but a/, names starting with b"),
    (ARN, "all but the bucket"), (f"{ARN}/*", "the bucket"), ([ARN, f"{ARN}/*"], "nothing"), ("*", "nothing")])
def test_not_resource_in_words(left_out, words):
    assert entry(but(Resource=None, NotResource=left_out))["where"] == words


def test_the_pages_say_the_same_words(bucket):
    off = {k: False for k, _ in R.SWITCHES}
    bucket.put({"Version": "2012-10-17", "Statement": but(Principal=None, NotPrincipal={"AWS": [OTHER]}, Action=None,
                                                         NotAction=["s3:GetBucketPolicy"], Resource=f"{ARN}/raw*")}, off)
    line = "everything except s3:GetBucketPolicy on names starting with raw"
    assert f"anyone except {OTHER} can {line}" in bucket.run("who", B)[1]
    assert any(line in (f.get("details") or "") for f in bucket.tool.page(f"buckets/{B}", {}, None)["facts"])
    assert any(line in f["value"] for f in bucket.tool.page(f"buckets/{B}/who", {}, None)["facts"])


def test_an_access_points_policy_in_the_same_words():
    arn = f"arn:aws:s3:{REGION}:{ACCOUNT}:accesspoint/made-up"

    def line(**changes):
        st = {"Effect": "Allow", "Principal": {"AWS": OTHER}, "Action": "s3:GetObject", "Resource": f"{arn}/object/*", **changes}
        [words] = PW.allows({"policy": {"Statement": {k: v for k, v in st.items() if v is not None}}}, arn)
        return words
    assert line() == f"{OTHER} can read on all objects"
    assert line(Principal=None, NotPrincipal="*").startswith("no one (its NotPrincipal leaves everyone out) can")
    assert line(Action=None, NotAction="s3:GetBucketPolicy", Resource=arn).endswith("except s3:GetBucketPolicy on the point")
    assert line(Resource=None, NotResource=f"{arn}/object/*").endswith("on the point")
    assert line(Resource=None, NotResource=[arn, f"{arn}/object/*"]).endswith("on nothing")


# ------------------------------------------------------------ conditions

def test_an_account_number_without_quotes_limits_who():
    st = but(Condition={"StringEquals": {"aws:PrincipalAccount": int(OTHER)}})
    assert not O.open_to_anyone(st) and E.facts({"policy": statements(st)}, ACCOUNT)["other_accounts"] == 1
    assert O.open_to_anyone(but(Condition={"StringEquals": {"aws:PrincipalAccount": True}}))


@pytest.mark.parametrize("change", [{"Resource": f"{ARN}*"}, {"Resource": ["*"]}, {"Principal": {"AWS": ["*"]}},
                                    {"Condition": {"Bool": {"aws:SecureTransport": False}}}], ids=json.dumps)
def test_a_tls_denial_in_another_shape_counts(change):
    assert E.facts({"policy": {"Statement": {**TLS[0], **change}}}, ACCOUNT)["tls_only"] is True


# ------------------------------------------------------------ the other readers of a policy

def test_one_statement_is_found_without_its_list():
    assert _delegates({"Statement": delegation_statement(B, ACCOUNT)}) and _delegates(statements({"Sid": DELEGATE_SID}))
    assert not _delegates({"Statement": OPEN}) and not _delegates({"Statement": "x"}) and not _delegates(None)


def test_log_bucket_statements_in_another_spelling_are_known():
    lens = lens_statement("made-up-logs", ACCOUNT, REGION, "lens")
    assert lens_allowed({"Statement": {**lens, "Action": ["s3:PutObject"], "Resource": [lens["Resource"]]}}, lens)
    assert not lens_allowed({"Statement": {**lens, "Action": "s3:GetObject"}}, lens)
    logs = statements(access_log_statement("made-up-logs", ACCOUNT), *[respelled(s) for s in tls_only_policy("made-up-logs")["Statement"]])
    assert _delivery_allowed(logs, "made-up-logs", B, f"{B}/", ACCOUNT)


def test_a_changed_statement_under_the_tools_name_is_named_when_adopted(bucket):
    """Its name alone made it count as the tool's, so the plan replaced it without a word."""
    bucket.put(statements(TLS[0], {**TLS[1], "Effect": "Allow"}, but(Sid=["a"]), but(Sid=None)))
    bucket.forget()
    notes = " ".join(plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED).notes)
    assert f"its own replace them: {TLS[1]['Sid']}." in notes
    assert 'These access rules are removed: ["a"], statement 4.' in notes
    bucket.put(statements(*[respelled(s) for s in TLS]))
    notes = " ".join(plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED).notes)
    assert "say something else" not in notes and "rules are removed" not in notes


def test_scanning_off_takes_out_its_denial_in_any_spelling(bucket, backend):  # noqa: F811
    if backend is None:
        pytest.skip("Moto has no GuardDuty malware protection plans")
    from tidewater_s3.malware import TAG, plan_scan
    deny = deny_statement(B)
    bucket.put(statements(*TLS, {**deny, "Principal": {"AWS": ["*"]}, "Resource": [deny["Resource"]]}))
    client = bucket.aws.s3(REGION)
    tags = {t["Key"]: t["Value"] for t in client.get_bucket_tagging(Bucket=B)["TagSet"]}
    client.put_bucket_tagging(Bucket=B, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in {**tags, TAG: "on", DENY: "on"}.items()]})
    plan = plan_scan(bucket.aws, ACCOUNT, S, B, "off")
    assert DENY not in [s.get("Sid") for s in plan.expected["policy"]["Statement"]]
