"""Bucket policies this tool cannot read in full, or that S3 will not take back: shown plainly, never dropped or reworded by a
plan. On the made-up account, and on Moto in the extra run. Offline.

tests/test_bucket_policy_read.py and test_odd_policy_json.py have how odd policies read; tests/test_policy_size.py the 20 KB.
"""

import json

import pytest
from tidewater_toolkit.testing import ACCOUNT

from tidewater_s3 import exposure as E
from tidewater_s3 import policy_size as PS
from tidewater_s3 import public_why as WHY
from tidewater_s3 import reach as R
from tidewater_s3 import unread as U
from tidewater_s3.change import plan_adopt, plan_change
from tidewater_s3.export import read as export_read
from tidewater_s3.grants import MODES, Grant, delegation_statement, plan_access, policy
from tidewater_s3.malware import DENY, deny_statement
from tidewater_s3.network import SID as NETWORK_SID, Rule, plan_network, statement as network_rule
from tidewater_s3.recipe import PlanRefused, access_log_statement, build_plan
from tidewater_s3.verify import describe, difference_text

from test_bucket_policy_read import B, OPEN, OTHER, REGION, S, TLS, WANTED, bucket, but, statements  # noqa: F401
from test_s3_round_trip import backend  # noqa: F401

ROLE = f"arn:aws:iam::{ACCOUNT}:role/made-up-reader"
ROLE_2 = f"arn:aws:iam::{ACCOUNT}:role/made-up-writer"
NAMED = {"AWS": OTHER}
DEAD = "AROA" + "MADEUP7" * 2 + "XYZ"


def strange(**changes):
    return but(Sid="Strange", Principal=NAMED, **changes)


# What each has that the tool does not know, and how it is said.
STRANGE = {
    "a new condition key": (strange(Condition={"StringEquals": {"aws:MadeUpKey": "x"}}), "the condition key aws:MadeUpKey"),
    "a new S3 key": (strange(Condition={"Bool": {"s3:made-up": "true"}}), "the condition key s3:made-up"),
    "another service's key": (strange(Condition={"StringLike": {"madeup:Team": ["a", "b"]}}), "the condition key madeup:Team"),
    "a new condition test": (strange(Condition={"StringSoundsLike": {"aws:SourceVpc": "vpc-0madeup"}}), "the condition test StringSoundsLike"),
    "a new test for each value": (strange(Condition={"ForMostValues:StringEquals": {"aws:TagKeys": ["a"]}}),
                                  "the condition test ForMostValues:StringEquals"),
    "a new part": (strange(Obligation={"Log": "always"}), "the part Obligation"),
    "a new kind of principal": (but(Sid="Strange", Principal={"Robot": "r2"}), "its Principal"),
    "a new effect": (strange(Effect="Audit"), "its Effect"),
    "no actions": (strange(Action=None), "no Action"),
}
each_strange = pytest.mark.parametrize("st, says", STRANGE.values(), ids=STRANGE)


def there(bucket):  # noqa: F811
    return json.loads(bucket.aws.s3(REGION).get_bucket_policy(Bucket=B)["Policy"])


def sent(plan):
    [call] = [c for c in plan.calls if c.operation == "PutBucketPolicy"]
    return json.loads(call.parameters["Policy"])["Statement"]


def planners(bucket):  # noqa: F811
    """Every plan that writes a managed bucket's policy from its record."""
    aws = bucket.aws
    return {"grant": lambda: plan_access(aws.s3, ACCOUNT, S, B, ROLE, "read"),
            "network": lambda: plan_network(aws, ACCOUNT, S, B, "only", ["vpce-0a1b2c3d4e5f60718"]),
            "change": lambda: plan_change(aws.s3, ACCOUNT, S, B, retention_days=120)}


def adopted(bucket):  # noqa: F811
    bucket.forget()
    return plan_adopt(bucket.aws.s3, ACCOUNT, S, B, WANTED)


# ------------------------------------------------------------ kept word for word

@each_strange
def test_no_plan_drops_a_statement_it_cannot_read(bucket, st, says):  # noqa: F811
    bucket.put(statements(st))      # without the TLS statements, so every plan writes the policy
    plans = {name: make() for name, make in planners(bucket).items()}
    for name, plan in {**plans, "adopt": adopted(bucket)}.items():
        assert sent(plan)[-1] == st and sent(plan)[:2] == TLS, name
        assert plan.expected["policy"]["Statement"][-1] == st, name
        [note] = [n for n in plan.notes if "cannot read in full" in n]
        assert "Strange (" in note and says in note and "It stays word for word" in note, name
        assert not any("removed" in n and "Strange" in n for n in plan.notes), name


@each_strange
def test_applied_and_taken_back_it_is_still_there(bucket, backend, st, says):  # noqa: F811
    role = ROLE if backend is not None else ROLE.replace(ACCOUNT, "1234" "5678" "9012")     # Moto's own account
    bucket.put(statements(*TLS, st))
    code, out, err = bucket.run("grant", B, role, "read", "--apply")
    assert code == 0 and says in out, (out, err)
    # Two statements for the grant since Read lists for a role too (2026-12-23): the files and the list.
    assert st in there(bucket)["Statement"] and len(there(bucket)["Statement"]) == 5
    code, out, err = bucket.run("revoke", B, role, "read", "--apply")
    assert code == 0, (out, err)
    assert there(bucket)["Statement"] == [*TLS, st]


@each_strange
def test_the_views_name_it_and_what_is_not_read(bucket, st, says):  # noqa: F811
    bucket.put(statements(*TLS, st))
    out = bucket.run("who", B)[1]
    assert f"note: this tool cannot read all of it: {says}" in out
    [entry] = json.loads(bucket.run("who", B, "--json")[1])["entries"]
    assert entry["sid"] == "Strange" and says in entry["note"]
    for page in ("", "/who", "/access"):
        facts = bucket.tool.page(f"buckets/{B}{page}", {}, None)["facts"]
        if page:
            assert any(says in (f.get("details") or "") for f in facts), page
    assert any(says in (n.get("details") or "") for n in json.loads(bucket.run("access", B, "--json")[1])["notes"])


def test_a_repair_puts_the_rest_right_and_then_has_nothing_to_do(bucket):  # noqa: F811
    st = STRANGE["a new condition key"][0]
    bucket.put(statements(TLS[0], st, but(Sid="Hand", Principal=NAMED)))
    code, out, _ = bucket.run("check", "--fix-plan")
    assert code == 3 and "Statements of the bucket policy not in its record are removed: Hand." in out
    assert "It stays word for word" in out
    bucket.put(statements(*TLS, st))
    code, out, _ = bucket.run("check", "--fix-plan")
    assert code == 3 and "Nothing this tool changes by itself." in out and "Strange (the condition key aws:MadeUpKey)" in out
    [entry] = json.loads(bucket.run("check", "--fix-plan", "--json")[1])["buckets"]
    assert entry["fix_plan"]["calls"] == [] and any("but for the bucket policy" in n for n in entry["fix_plan"]["notes"])


def test_one_without_a_name_goes_by_its_place(bucket):  # noqa: F811
    st = but(Sid=None, Principal=NAMED, Condition={"StringEquals": {"aws:MadeUpKey": "x"}})
    bucket.put(statements(*TLS, st))
    plan = planners(bucket)["grant"]()
    assert sent(plan)[-1] == st and any("statement 3 (the condition key" in n for n in plan.notes)


def test_what_it_reads_is_still_replaced_and_named(bucket):  # noqa: F811
    bucket.put(statements(*TLS, but(Sid="Hand", Principal=NAMED, Condition={"StringEquals": {"aws:PrincipalTag/team": "x"}})))
    for name in ("grant", "network"):
        plan = planners(bucket)[name]()
        assert "Hand" not in [s["Sid"] for s in sent(plan)] and any("are removed: Hand." in n for n in plan.notes), name


def test_an_unknown_condition_for_anyone_is_not_called_harmless(bucket):  # noqa: F811
    st = but(Sid="Strange", Condition={"StringEquals": {"aws:MadeUpKey": "x"}})
    bucket.put(statements(*TLS, st), {k: False for k, _ in R.SWITCHES})
    out = bucket.run("who", B)[1]
    assert "whether its condition limits who gets in is not known" in out and "does not limit who gets in" not in out
    assert "It leaves a statement it cannot read as it is" in out
    [note] = [n for n in planners(bucket)["grant"]().notes if "cannot read in full" in n]
    assert note.endswith("It may let anyone in, as this tool reads it.")


def test_scanning_keeps_every_other_statement(bucket, backend):  # noqa: F811
    if backend is None:
        pytest.skip("Moto has no GuardDuty malware protection plans")
    from tidewater_s3.malware import TAG, plan_scan
    client = bucket.aws.s3(REGION)
    tags = {t["Key"]: t["Value"] for t in client.get_bucket_tagging(Bucket=B)["TagSet"]}
    client.put_bucket_tagging(Bucket=B, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in {**tags, TAG: "on", DENY: "on"}.items()]})
    st = STRANGE["a new part"][0]
    bucket.put(statements(*TLS, st, deny_statement(B)))
    assert sent(plan_scan(bucket.aws, ACCOUNT, S, B, "off")) == [*TLS, st]
    bucket.put(statements(*TLS, but(Principal={"AWS": DEAD}), deny_statement(B)))
    with pytest.raises(PlanRefused, match="was deleted"):
        plan_scan(bucket.aws, ACCOUNT, S, B, "off")


# ------------------------------------------------------------ what cannot be carried over is refused before the first call

NOT_READ = {
    "no JSON": ('{"Version": "2012-10-17", "Statement": [', "not JSON"),
    "no object": ("[1]", "not JSON"),
    "a name given twice": ('{"Version":"2012-10-17","Statement":[{"Sid":"A","Effect":"Allow","Effect":"Deny","Principal":"*",'
                           f'"Action":"s3:GetObject","Resource":"arn:aws:s3:::{B}/*"' "}]}", "not JSON"),
    "a statement that is none": (json.dumps(statements(*TLS, "junk")), "part 3 of it is no statement"),
    "a new version": (json.dumps({**statements(*TLS), "Version": "2031-01-01"}), "a version this tool does not know (2031-01-01)"),
    "a new part": (json.dumps({**statements(*TLS), "Defaults": {}}), "a part this tool does not know (Defaults)"),
}


def put_raw(bucket, backend, text):  # noqa: F811
    """As it would come back from S3, past the checks of the stand-ins on what is put."""
    if backend is not None:
        backend.buckets[B]["config"]["policy"] = text
        return
    from moto.s3.models import s3_backends
    [held] = [found["aws"].buckets[B] for found in s3_backends.values() if B in found["aws"].buckets]
    held.policy = text.encode()


@pytest.mark.parametrize("text, says", NOT_READ.values(), ids=NOT_READ)
def test_a_policy_not_read_as_a_whole_is_shown_and_never_written_over(bucket, backend, text, says):  # noqa: F811
    put_raw(bucket, backend, text)
    for name, make in planners(bucket).items():
        with pytest.raises(PlanRefused) as e:
            make()
        assert says in e.value.problems["policy"] and "in the AWS console first" in e.value.problems["policy"], name
    for argv in (["who", B], ["check"], ["check", "--fix-plan"], ["access", B], ["network", B]):
        code, out, err = bucket.run(*argv)
        assert code in (0, 3) and "Traceback" not in err, (argv, code, out, err)
    assert "cannot read all of the bucket's policy" in bucket.run("who", B)[1]
    for page in ("", "/who", "/access"):
        assert bucket.tool.page(f"buckets/{B}{page}", {}, None)["facts"]
    with pytest.raises(PlanRefused, match="cannot read the bucket's policy"):
        export_read(bucket.aws, S, ACCOUNT, B)
    with pytest.raises(PlanRefused, match="cannot read the bucket's policy"):
        adopted(bucket)


def test_what_cannot_be_read_counts_as_open():
    found = {"policy": U.load("junk"), "public_access_block": {}}
    assert E.facts(found, ACCOUNT)["public_policy"] is True
    acl = {"on": False, "error": None, "grants": []}
    lines = WHY.explain(found, acl, WHY.AccountBlock([k for k, _ in R.SWITCHES], ""), B)
    assert not any("lets no one in" in str(value) for _, value, _ in lines if "policy" in str(value).lower())
    assert any(value == "Could not be read" for _, value, _ in lines)
    assert lines[0][1] == "Not known: its policy could not be read"


@pytest.mark.parametrize("who", ["AIDA" + DEAD[4:], DEAD])
def test_a_deleted_user_or_role_is_said_and_not_sent_again(bucket, who):  # noqa: F811
    """S3 shows the ID of a deleted user or role in place of its ARN, and takes no policy that has one."""
    st = strange(Condition={"StringEquals": {"aws:MadeUpKey": "x"}}) | {"Principal": {"AWS": [who, OTHER]}}
    bucket.put(statements(*TLS, st))
    kind = "user" if who.startswith("AIDA") else "role"
    assert f"{who} (a {kind} that was deleted)" in bucket.run("who", B)[1]
    for name, make in planners(bucket).items():
        if name == "change":        # writes no policy here, so nothing is in its way
            assert "PutBucketPolicy" not in [c.operation for c in make().calls]
            continue
        with pytest.raises(PlanRefused) as e:
            make()
        assert who in e.value.problems["policy"] and "in Strange" in e.value.problems["policy"], name
    bucket.put(statements(*TLS, but(Sid="Old", Principal={"AWS": who})))      # one it reads is taken out, by name
    assert any("are removed: Old." in n for n in planners(bucket)["grant"]().notes)


@pytest.mark.parametrize("sid", [TLS[0]["Sid"], NETWORK_SID, DENY, Grant.parse(ROLE, "read").sid])
def test_one_under_the_tools_own_name_is_neither_kept_nor_dropped(bucket, sid):  # noqa: F811
    bucket.put(statements(*TLS[1:], strange(Condition={"New": {}}) | {"Sid": sid}))
    for name, make in planners(bucket).items():
        with pytest.raises(PlanRefused) as e:
            make()
        assert f"{sid} in the bucket's policy has a name this tool uses" in e.value.problems["policy"], name


def test_a_2008_policy_with_a_variable_is_not_moved_to_2012(bucket):  # noqa: F811
    st = strange(Resource=f"arn:aws:s3:::{B}/${{aws:username}}/*", Condition={"StringEquals": {"aws:MadeUpKey": "x"}})
    bucket.put({**statements(*TLS, st), "Version": "2008-10-17"})
    with pytest.raises(PlanRefused) as e:
        planners(bucket)["grant"]()
    assert "would mean something else" in e.value.problems["policy"]
    bucket.put(statements(*TLS, st))
    assert sent(planners(bucket)["grant"]())[-1] == st


# ------------------------------------------------------------ huge

def big(limit):
    """Statements with a condition the tool does not know, as many as fit under the limit."""
    out = [*TLS]
    while PS.size(statements(*out)) < limit - 400:
        i = len(out)
        out.append(strange(Resource=f"arn:aws:s3:::{B}/{i:04}/*", Condition={"StringEquals": {"aws:MadeUpKey": f"x{i}"}}) | {"Sid": f"S{i}"})
    return out


def test_a_full_policy_of_unread_statements_is_kept_or_the_plan_refused(bucket):  # noqa: F811
    held = big(PS.LIMIT - 1000)
    bucket.put(statements(*held))
    plan = planners(bucket)["grant"]()
    assert [s for s in held if s not in sent(plan)] == []
    [note] = [n for n in plan.notes if "cannot read in full" in n]
    assert f"has {len(held) - 2} statements" in note and f"and {len(held) - 2 - U.SHOWN} more" in note and len(note) < 700
    bucket.put(statements(*big(PS.LIMIT)))
    with pytest.raises(PlanRefused, match="over the 20 KB S3 allows"):
        for role in (ROLE, ROLE_2):
            for mode in ("read", "admin"):
                plan_access(bucket.aws.s3, ACCOUNT, S, B, role, mode)
    assert there(bucket)["Statement"] == big(PS.LIMIT)


def test_a_huge_policy_is_counted_on_the_page_not_printed(bucket):  # noqa: F811
    held = big(PS.LIMIT)
    bucket.put(statements(*held))
    facts = bucket.tool.page(f"buckets/{B}", {}, None)["facts"]
    [words] = [f["details"] for f in facts if f"a policy of {len(held)} statements" in (f.get("details") or "")]
    assert f"{len(held) - 2} of which this tool cannot read in full" in words and len(words) < 300
    assert max(len(line) for line in bucket.run("check")[1].splitlines()) < 700
    short = {"setting": "policy", "expected": statements(*TLS), "found": None}
    assert "DenyWithoutTLS" in difference_text(short) and difference_text(short).endswith("found None")


# ------------------------------------------------------------ what counts as read

def test_the_tool_reads_every_statement_it_writes():
    items = [Grant.parse(p, mode, folder) for mode in MODES for folder in (("",) if mode == "admin" else ("", "in/"))
             for p in ([ROLE] if mode in ("replicate", "r", "rw") else [ROLE, f"person:{ACCOUNT}:ana"])]    # a person's are read, read-write
    rule = network_rule(B, Rule.parse("vpce", ["vpce-0a1b2c3d4e5f60718"]), ACCOUNT, S)
    doc = policy(B, items, ACCOUNT, rule, {"TwScanDeny": "on"})
    assert len(doc["Statement"]) > 15 and U.unread(doc) == [] and not U.broken(doc)
    assert U.puzzles(delegation_statement(B, ACCOUNT)) == U.puzzles(access_log_statement(B, ACCOUNT)) == []


@pytest.mark.parametrize("condition", [
    {"ForAllValues:StringLikeIfExists": {"aws:TagKeys": ["a*"]}}, {"Null": {"s3:x-amz-server-side-encryption": "true"}},
    {"NumericLessThan": {"s3:TlsVersion": 1.2}}, {"bool": {"AWS:SECURETRANSPORT": False}},
    {"StringEquals": {"s3:ExistingObjectTag/team": "x", "aws:PrincipalTag/Team": ["a", "b"]}},
    {"DateGreaterThan": {"aws:CurrentTime": "2026-01-01T00:00:00Z"}}, {"ArnNotLike": {"aws:PrincipalArn": ROLE}}], ids=json.dumps)
def test_conditions_aws_documents_are_known(condition):
    assert U.puzzles(but(Condition=condition)) == []


def test_describe_gives_the_policy_as_it_is(bucket):  # noqa: F811
    st = STRANGE["a new part"][0]
    bucket.put(statements(*TLS, st))
    assert describe(bucket.aws.s3(REGION), B, ACCOUNT)["policy"] == statements(*TLS, st)
    assert build_plan(WANTED, S, ACCOUNT).expected["policy"]["Statement"] == TLS
