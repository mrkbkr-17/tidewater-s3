"""User self-service (user_self_service.py): the buckets one signed-in person can use, over the service's own door.

Offline, a stand-in AWS and made-up people. The header is signed as the console signs it, with the two claims it sends for this
address only: username, groups and groups_complete."""

import base64
import json
import threading
import time
from dataclasses import replace

import pytest
from kept_people import kept as kept_list
import schema_check as SC
import signed_note
import test_own_access as O
import test_who_opens as T
from tidewater_toolkit import serve
from tidewater_toolkit.serve import PERSON_HEADER, AwsPerson
from tidewater_toolkit.testing import SECRET, console_header

from tidewater_s3 import directory as DIRECTORY
from tidewater_s3 import own_access as OWN
from tidewater_s3 import user_self_service as MINE
from tidewater_s3 import who_opens as W
from tidewater_s3 import who_read as READ
from tidewater_s3.grants import Grant
from tidewater_s3.settings import Settings
from tidewater_s3.web import ADMINS_ONLY, S3Service, SignedPerson

pytestmark = pytest.mark.usefixtures("end_user_services")       # off in the first release

A = T.A
ENG_ROLE, OPS_ROLE = "AWSReservedSSO_Engineers_0123456789abcdef", "AWSReservedSSO_Operators_0123456789abcdef"
ENG, OPS, LOST = "g-engineers-1", "g-operators-1", "g-lost-1"


def me_as(name, groups=(), whole=True):
    return AwsPerson(name, tuple(groups), whole)


HANA, BEN = me_as("hana.sato", (ENG,)), me_as("ben.ortiz", (OPS,))
DIR = {"groups": {"engineers": "Data engineers", "operators": "Operators", "lost": "Lost group"}, "people": kept_list(("Hana Sato", "hana.sato"))["people"],
       "group_match": {DIRECTORY.fingerprint(g): s for g, s in ((ENG, "engineers"), (OPS, "operators"), (LOST, "lost"))}}
SET = Settings(group_roles={"engineers": ENG_ROLE, "operators": OPS_ROLE})
IP = {"IpAddress": {"aws:SourceIp": "203.0.113.0/24"}}
FILES = ("s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket")


def sso(name, *statements):
    return T.role(*statements, name=name, path=W.SSO_PATH)


def person(name, mode, folder=""):
    return Grant.parse(f"person:{A}:{name}", mode, folder)


def given(bucket, *grants):
    return {"Statement": [s for g in grants for s in g.statements(bucket)]}


def bucket(name, policy=None, **more):
    return W.bucket_of(name, A, {"policy": policy, "encryption": {"algorithm": "AES256"}}, region=T.REGION, **more)


ROLES = [sso(ENG_ROLE, O.on("events", *FILES), O.on("sales", "s3:GetObject", "s3:ListBucket")), sso(OPS_ROLE, O.on("ops-secret", *FILES))]


def snapshot(*buckets, roles=ROLES, tags=None, **more):
    people = W.identities({"RoleDetailList": roles}, A)[0]
    return MINE.Snapshot(READ.READY, "2026-12-24T06:10:00Z", {w.name: w for w in people},
                         OWN.Reading(list(buckets), tags=tags or {}, **more))


def rows(me, *buckets, settings=SET, **more):
    owners = {"priya": "Priya Nair", "hana-sato": "Hana Sato (hana.sato)"}
    return {r["name"]: r for r in held(MINE.answer(me, A, snapshot(*buckets, **more), settings, DIR, owners))["rows"]}


def held(doc):
    """The answer, held to its schema file, which is what the console may rely on."""
    assert SC.against(doc, "service/user-self-service.json") == []
    return doc


# ------------------------------------------------------------ the levels and the mockup's words

def test_a_group_s_access_through_its_sign_in_role():
    got = rows(HANA, bucket("events"), bucket("sales"), bucket("ops-secret"), tags={"sales": {"Owner": "priya", "Description": "Daily sales files"}})
    assert list(got) == ["events", "sales"]
    events, sales = got["events"], got["sales"]
    assert (events["level"], events["sure"]) == ("read_write", True) and "small_print" not in events
    assert events["can"] == "See, open, add, change and delete files."
    assert events["cant"] == "Change the bucket’s settings or who can use it."
    assert events["comes_from"] == [{"how": "group", "id": ENG, "name": "Data engineers"}] and "owner" not in events
    assert events["technical"][0] == "s3://events/" and events["technical"][1].startswith("Policy: ")
    assert (sales["level"], sales["can"], sales["cant"]) == ("read", "See, open and download files.", "Add, change or delete anything.")
    assert sales["owner"] == {"name": "Priya Nair", "you": False} and sales["description"] == "Daily sales files"
    assert sales["open"].startswith(f"https://{T.REGION}.console.aws.amazon.com/s3/buckets/sales?")


def test_access_by_name():
    own, folder = given("mine", person("hana.sato", "admin")), given("ledger", person("hana.sato", "read-write", "reports/"))
    got = rows(me_as("hana.sato"), bucket("mine", own), bucket("ledger", folder), tags={"mine": {"Owner": "hana-sato"}})
    assert got["mine"]["level"] == "admin" and got["mine"]["can"] == "Everything with the files, and change the bucket’s settings."
    assert "cant" not in got["mine"] and got["mine"]["owner"] == {"name": "Hana Sato (hana.sato)", "you": True}
    assert got["mine"]["comes_from"] == [{"how": "name"}] and got["mine"]["technical"] == ["s3://mine/", "Bucket policy"]
    assert got["ledger"]["small_print"].startswith("one folder") and "reports/" in got["ledger"]["can"]
    assert got["ledger"]["technical"][0] == "s3://ledger/reports/"
    assert rows(me_as("ana"), bucket("mine", own), bucket("ledger", folder)) == {}
    assert rows(me_as("not-hana.sato"), bucket("mine", own), bucket("ledger", folder)) == {}      # the whole name, not its end


def test_the_mockup_s_words_for_one_folder_without_delete():
    answers = {"list", "read", "add"}
    assert MINE._can(answers, ", only in the folder reports/") == "See, open and add files, only in the folder reports/."
    assert MINE._cant(answers, "reports/") == "Delete files, or open any other folder."
    assert MINE._can({"list", "read", "add", "delete", "settings"}, "") == MINE.ALL_OF_IT
    assert MINE._cant({"list", "read", "add", "delete", "settings"}, "") == ""
    assert (MINE._can({"list", "add", "delete"}, ""), MINE._cant({"list", "add", "delete"}, "")) == ("See, add, change and delete files.", "Open files.")
    assert MINE._small("read-write", "cant_delete", "reports/", "x") == "one folder, can’t delete"
    assert MINE._small("write", "", "", "") == "can’t open files" and MINE._small(None, "", "", "") == "file names only"


def test_somebody_who_can_delete_and_not_add_is_told_so():
    took = sso(ENG_ROLE, O.on("events", "s3:GetObject", "s3:ListBucket", "s3:DeleteObject"), O.on("sales", "s3:DeleteObject"))
    got = rows(HANA, bucket("events"), bucket("sales"), roles=[took])
    assert (got["events"]["level"], got["events"]["small_print"]) == ("read_write", "can’t add")
    assert got["sales"]["small_print"] == "can’t open files, can’t add"


def test_a_grant_to_a_group_is_matched_by_its_id_when_settings_name_no_role():
    grant = Grant.parse(f"group:{A}:{ENG}:role:{ENG_ROLE}", "read-write")
    tags = {"shared": {grant.sid: grant.value}}
    seen = snapshot(bucket("shared", given("shared", grant)), bucket("events"), tags=tags)
    doc = MINE.answer(HANA, A, seen, Settings(), DIR, {})
    assert [(r["name"], r["level"]) for r in doc["rows"]] == [("shared", "read_write")]        # events rests on the unmatched role
    assert doc["unmatched_groups"] == [{"id": ENG, "name": "Data engineers"}] and doc["complete"] is False
    assert MINE.answer(BEN, A, seen, Settings(), DIR, {})["rows"] == []


# ------------------------------------------------------------ not sure, and never a name they should not see

def test_a_condition_gives_not_sure():
    network = {"Statement": [{**s, "Condition": {**s["Condition"], **IP}} for s in person("hana.sato", "read").statements("partner")]}
    label = {"Statement": [{**s, "Condition": {**s["Condition"], **T.TAGGED}} for s in person("hana.sato", "read").statements("label")]}
    got = rows(HANA, bucket("events"), bucket("partner", network), bucket("label", label))
    assert list(got) == ["label", "partner", "events"]
    partner = got["partner"]
    assert partner["sure"] is False and not {"level", "can", "cant", "small_print"} & set(partner)
    assert partner["why_not_sure"] == "This bucket opens only from certain networks. Tidewater can’t tell which network you’ll be on."
    assert partner["if_it_opens"] == "Read. You could see, open and download files." and partner["comes_from"] == [{"how": "name"}]
    assert got["label"]["why_not_sure"] == MINE.WHY_UNSURE[W.LABEL]


@pytest.mark.parametrize("mode, folder, words", [
    ("admin", "", "Admin. You could do everything with the files, and change the bucket’s settings."),
    ("read-write", "", "Read/write. You could see, open, add, change and delete files."),
    ("read", "", "Read. You could see, open and download files."),
    ("read-write", "reports/", "Read/write. You could see, open, add, change and delete files, only in the folder reports/."),
    ("read", "reports/", "Read. You could see, open and download files, only in the folder reports/.")])
def test_what_a_not_sure_bucket_would_give_is_a_whole_sentence_at_every_level(mode, folder, words):
    policy = {"Statement": [{**s, "Condition": {**s["Condition"], **IP}} for s in person("hana.sato", mode, folder).statements("partner")]}
    got = rows(HANA, bucket("partner", policy))["partner"]
    assert got["sure"] is False and got["if_it_opens"] == words


def test_an_admin_s_bucket_that_opens_only_from_certain_networks():
    everything = [sso(ENG_ROLE, T.allow("s3:*", "*"))]
    closed = {"Statement": [T.deny("s3:*", "*", Principal="*", Condition={"NotIpAddress": IP["IpAddress"]})]}
    got = rows(HANA, bucket("open"), bucket("partner", closed), roles=everything)
    assert got["open"]["can"] == MINE.ALL_OF_IT and got["partner"]["sure"] is False
    assert got["partner"]["if_it_opens"] == "Admin. You could do everything with the files, and change the bucket’s settings."


def test_the_answer_names_the_kind_it_looks_for_also_without_a_list():
    empty = held(MINE.answer(HANA, A, snapshot(), SET, DIR, {}))
    assert empty["rows"] == [] and empty["kinds"] == ["bucket"]
    assert all(held(MINE.nothing(s))["kinds"] == ["bucket"] for s in (MINE.READING, READ.FAILED, READ.NEEDS_PERMISSION))


def test_what_is_unsure_for_everybody_names_no_bucket():
    anyone = {"Statement": [T.allow("s3:GetObject", "arn:aws:s3:::tagged/*", Principal="*", Condition=T.TAGGED)]}
    unread = [sso(ENG_ROLE, O.on("events", *FILES))]
    unread[0]["AttachedManagedPolicies"] = [{"PolicyName": "Gone", "PolicyArn": "arn:aws:iam::aws:policy/Gone"}]
    assert rows(HANA, bucket("tagged", anyone), bucket("unreadable", "?"), bucket("somebody-elses")) == {}
    assert list(rows(HANA, bucket("events"), bucket("somebody-elses"), roles=unread)) == ["events"]


def test_a_no_wins():
    policy = {"Statement": [*given("events", person("hana.sato", "read"))["Statement"], T.deny("s3:*", "*", Principal="*")]}
    assert rows(HANA, bucket("events", policy)) == {}


def test_two_people_never_see_each_other_s_rows():
    both = given("both", person("hana.sato", "read"), person("ben.ortiz", "read-write"))
    buckets = [bucket("events"), bucket("ops-secret"), bucket("both", both), bucket("ben-only", given("ben-only", person("ben.ortiz", "read")))]
    tags = {b.name: {g.sid: g.value for g in (person("ben.ortiz", "read-write"),)} for b in buckets}
    seen = snapshot(*buckets, tags=tags, unread=[("not-read-secret", T.REGION)])
    hana, ben = (MINE.answer(me, A, seen, SET, DIR, {}) for me in (HANA, BEN))
    assert [r["name"] for r in hana["rows"]] == ["both", "events"] and [r["name"] for r in ben["rows"]] == ["ben-only", "both", "ops-secret"]
    text = json.dumps(hana)
    for word in ("ben", "ops-secret", "Operators", OPS_ROLE, "not-read-secret"):
        assert word not in text, word
    assert "hana" not in json.dumps(ben).lower() and "Data engineers" not in json.dumps(ben)
    assert hana["complete"] is False and set(held(hana)) == {"state", "as_of", "stale", "complete", "account", "kinds", "unmatched_groups", "rows"}   # no counts


def test_a_group_with_no_known_role_is_reported():
    doc = MINE.answer(me_as("hana.sato", (ENG, LOST, "g-never-seen")), A, snapshot(bucket("events")), SET, DIR, {})
    assert held(doc)["unmatched_groups"] == [{"id": LOST, "name": "Lost group"}, {"id": "g-never-seen"}] and doc["complete"] is False
    assert [r["name"] for r in doc["rows"]] == ["events"]


def test_a_thousand_buckets_stay_fast():
    buckets = [bucket(f"data-{n:04}", given(f"data-{n:04}", person("hana.sato" if n % 4 == 0 else f"p{n}", "read-write"))) for n in range(1000)]
    begun = time.perf_counter()
    assert len(rows(HANA, *buckets)) == 250
    assert time.perf_counter() - begun < 10


def test_complete_only_when_nothing_is_missing():
    seen = snapshot(bucket("events"))
    assert MINE.answer(HANA, A, seen, SET, DIR, {})["complete"] is True
    for me in (me_as("hana.sato", (ENG,), False), me_as(None, (ENG,))):
        doc = held(MINE.answer(me, A, seen, SET, DIR, {}))
        assert doc["complete"] is False and [r["name"] for r in doc["rows"]] == ["events"]


def test_without_a_sign_in_name_nothing_is_matched_by_name():
    policy = given("mine", person("hana.sato", "read"), person("0", "read"))
    assert rows(me_as(None, (ENG,)), bucket("mine", policy)) == {}


def test_what_is_open_to_the_whole_account_says_so():
    policy = {"Statement": [T.allow("s3:GetObject", "arn:aws:s3:::handbook/*", Principal="*")]}
    for me in (HANA, me_as("ana")):         # with a known group and with none: never the group, never "by name"
        doc = held(MINE.answer(me, A, snapshot(bucket("handbook", policy)), SET, DIR, {}))
        assert [(r["name"], r["level"], r["comes_from"]) for r in doc["rows"]] == [("handbook", "read", [{"how": "account"}])]
        assert "good_to_know" not in doc["rows"][0] and doc["complete"] is True


def test_what_only_some_have_is_never_said_to_be_the_whole_account_s():
    open_read = T.allow(["s3:GetObject", "s3:ListBucket"], ["arn:aws:s3:::b", "arn:aws:s3:::b/*"], Principal="*")
    by_name = given("b", person("hana.sato", "read-write"))["Statement"]
    assert rows(HANA, bucket("b", {"Statement": [open_read, *by_name]}))["b"]["comes_from"] == [{"how": "name"}]
    if_labelled = {**open_read, "Condition": T.TAGGED}          # for everybody else it is not sure
    assert rows(HANA, bucket("b", {"Statement": [if_labelled, *by_name]}))["b"]["comes_from"] == [{"how": "name"}]
    only_her = [sso(ENG_ROLE, {**O.on("events", *FILES), "Condition": {"StringLike": {"aws:userid": "*:hana.sato"}}})]
    assert rows(HANA, bucket("events"), roles=only_her)["events"]["comes_from"] == [{"how": "name"}]
    assert rows(me_as("ana", (ENG,)), bucket("events"), roles=only_her) == {}


# ------------------------------------------------------------ through the service's door

def header(aws=HANA, roles=(), **more):
    return console_header(roles=roles, aws=aws, **more)


@pytest.fixture
def svc(tmp_path):
    from tidewater_s3.sample import Sample
    from tidewater_s3.web import BucketsTool
    sm = Sample(Settings(), folder=tmp_path / "state")
    tool = BucketsTool(sm.settings, sm.aws, sm.state)
    seen = snapshot(bucket("events"), bucket("ops-secret"), bucket("ben-only", given("ben-only", person("ben.ortiz", "read"))))
    tool.s = SET
    tool._account = lambda: A
    tool._directory_kept = lambda: DIR
    tool.my_reading.ask = lambda account, work, again=False: (seen, False)
    yield S3Service(tool, SECRET)
    sm.close()


def get(svc, headers, path="/v1/user-self-service", method="GET", body=b""):
    return svc.handle(method, path, headers, body)


def test_somebody_without_a_role_gets_their_own_list_and_nothing_else(svc):
    who = header()
    status, doc = get(svc, who)
    assert status == 200 and [r["name"] for r in held(doc)["rows"]] == ["events"]
    assert [r["name"] for r in get(svc, header(BEN))[1]["rows"]] == ["ben-only", "ops-secret"]
    for path in ("/v1/pages/buckets", "/v1/pages/overview", "/v1/status", "/v1/needs", "/v1/settings", "/v1/user-self-service/x", "/v1/forms/s3_bucket"):
        status, doc = get(svc, who, path)
        assert (status, doc["message"]) == (403, ADMINS_ONLY), path
    for method in ("POST", "PUT", "DELETE"):
        assert get(svc, who, method=method, body=b"{}")[0] == 405


def test_the_earlier_address_gives_the_same_answer_with_the_same_checks(svc, monkeypatch):
    old, new = "/v1/my-access", "/v1/user-self-service"
    for who in (header(), header(BEN), header(None), header(roles=("viewer",)), {}, header(secret="x" * 40), header(now=time.time() - 1000)):
        for method in ("GET", "POST", "PUT", "DELETE"):
            assert get(svc, who, old, method, b"{}") == get(svc, who, new, method, b"{}")
    asked = []
    seen = svc.tool.my_reading.ask("", None)
    monkeypatch.setattr(svc.tool.my_reading, "ask", lambda account, work, again=False: asked.append(again) or seen)
    assert get(svc, header(), old + "?again=1")[0] == get(svc, header(), new + "?again=1")[0] == 200 and asked == [True, True]
    for path in (old + "/x", new + "/x", "/v1/user_self_service", "/v1/pages/user-self-service"):
        assert get(svc, header(), path)[1]["message"] == ADMINS_ONLY, path
    svc.open = True
    assert get(svc, {}, old) == get(svc, {}, new) and get(svc, {}, new)[1]["message"].startswith("End user services needs")


@pytest.mark.parametrize("switch", [{}, {"my_access_on": True}, {"user_self_service_on": True}, {"my_access_on": True, "user_self_service_on": True}])
def test_the_switch_in_the_signed_note_by_either_name(svc, switch):
    payload = header()[PERSON_HEADER].split(".")[1]
    claims = {**json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))), **switch}
    who = {PERSON_HEADER: serve._sign(SECRET, serve.PERSON_FORM, claims)}
    assert get(svc, who) == get(svc, who, "/v1/my-access") == get(svc, header())
    assert get(svc, who, "/v1/pages/buckets")[1]["message"] == ADMINS_ONLY


def test_groups_and_no_sign_in_name_get_an_answer_by_group(svc):
    status, doc = get(svc, header(me_as(None, (ENG,))))
    assert status == 200 and [r["name"] for r in held(doc)["rows"]] == ["events"] and doc["complete"] is False
    assert doc["rows"][0]["comes_from"] == [{"how": "group", "id": ENG, "name": "Data engineers"}]
    status, doc = get(svc, header(me_as(None)))
    assert status == 200 and held(doc)["rows"] == [] and doc["complete"] is False


def test_a_group_sent_twice_is_one_group():
    doc = MINE.answer(me_as("hana.sato", (ENG, ENG, LOST, LOST)), A, snapshot(bucket("events")), SET, DIR, {})
    assert len(doc["unmatched_groups"]) == 1 and len(doc["rows"][0]["comes_from"]) == 1


def test_who_it_is_comes_only_from_the_signed_header(svc):
    who = header()
    same = get(svc, who)
    assert get(svc, {**who, "X-Username": "ben.ortiz"}, "/v1/user-self-service?username=ben.ortiz&groups=" + OPS + "&user=ben.ortiz&again=1",
               body=b'{"username": "ben.ortiz"}') == same


def test_a_header_that_is_not_the_consoles_is_401(svc):
    head, payload, sign = header()[PERSON_HEADER].split(".")
    bens = header(BEN)[PERSON_HEADER].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    forged = base64.urlsafe_b64encode(json.dumps({**claims, "username": "ben.ortiz"}).encode()).rstrip(b"=").decode()
    svc.tool_id = "s3"
    for why, bad in {"missing": {}, "empty": {PERSON_HEADER: ""}, "somebody else's payload": {PERSON_HEADER: f"{head}.{bens}.{sign}"},
                     "forged": {PERSON_HEADER: f"{head}.{forged}.{sign}"}, "another secret": header(secret="x" * 40),
                     "old": header(now=time.time() - 1000), "from later": header(now=time.time() + 1000),
                     "another tool's": header(audience="redshift"), "not ASCII": {PERSON_HEADER: f"{head}.{payload}.é"}}.items():
        status, doc = get(svc, bad)
        assert status == 401 and "rows" not in doc and "hana" not in json.dumps(doc) and "ben" not in json.dumps(doc), why


@pytest.mark.parametrize("aws", [
    None, me_as(7), me_as(""), me_as("a\nb"), me_as("a*"), me_as("x" * 129), me_as("hana.sato", (1,)), me_as("hana.sato", ("",)),
    me_as("hana.sato", (ENG,), "true"), me_as("hana.sato", (ENG,), None)])
def test_a_form_the_contract_does_not_have_is_403(svc, aws):
    for roles in ((), ("edw_admin",)):
        status, doc = get(svc, header(aws, roles))
        assert status == 403 and doc["message"] != ADMINS_ONLY and "hana" not in json.dumps(doc)


def test_other_doors_stay_as_they_were(svc):
    svc.open = True
    assert get(svc, {})[0] == 403           # --open on this machine: nobody AWS knows
    svc.open = False
    signed = svc.person(signed_note.console_header(roles=["admin"]))
    assert isinstance(signed, SignedPerson) and signed.role == "admin"
    assert svc.tool.manifest()["my_access"] is True


# ------------------------------------------------------------ the reading

def test_the_reading_says_what_was_refused(tmp_path):
    from tidewater_s3.state import State
    document = {"UserDetailList": [], "GroupDetailList": [], "RoleDetailList": ROLES, "Policies": []}
    state = State(tmp_path / "state")
    found = MINE.read(O.Aws(document, {"events": {}, "closed": {"fails": "AccessDenied"}}), A, Settings(), state, time.time)
    doc = MINE.answer(HANA, A, found, SET, DIR, {})
    assert [r["name"] for r in doc["rows"]] == ["events"] and doc["complete"] is False and found.account == A
    assert "closed" not in json.dumps(doc)
    refused = MINE.read(O.Aws(document, {"events": {}}, fails="AccessDenied"), A, Settings(), State(tmp_path / "other"), time.time)
    doc = MINE.answer(HANA, A, refused, SET, DIR, {})
    assert (held(doc)["state"], doc["rows"]) == ("needs_permission", [])
    shut = MINE.read(O.Aws(document, {"closed": {"fails": "AccessDenied"}}), A, Settings(), State(tmp_path / "shut"), time.time)
    assert shut.state == READ.NEEDS_PERMISSION


def test_one_reading_for_everybody_and_the_last_good_one_stays():
    now, gate, made = [1000.0], threading.Event(), []
    kept = MINE.Kept(wait=0.05, clock=lambda: now[0])
    good = MINE.Snapshot(READ.READY)

    def slow():
        made.append(1)
        gate.wait(5)
        return good
    assert kept.ask(A, slow) == (None, False) and kept.ask(A, slow)[0] is None and len(made) == 1
    gate.set()
    kept.wait = 2
    assert kept.ask(A, slow) == kept.ask(A, slow) == (good, False) and len(made) == 1
    gate.clear()
    now[0] += 86400         # nobody asked for a day: the day-old list answers while the new one is read
    kept.wait = 0.05
    assert kept.ask(A, slow) == (good, False) and len(made) == 2
    gate.set()
    kept.wait = 2
    assert kept.ask(A, slow) == (good, False) and len(made) == 2
    now[0] += MINE.KEEP_SECONDS + 1
    assert kept.ask(A, lambda: MINE.Snapshot(READ.FAILED)) == (good, True)  # AWS did not answer: the earlier list, said to be old
    now[0] += MINE.RETRY_SECONDS + 1
    assert kept.ask(A, lambda: MINE.Snapshot(READ.NEEDS_PERMISSION))[0].state == READ.NEEDS_PERMISSION
    assert kept.last(A) is None and kept.last("") is None


def test_refresh_reads_again_but_not_more_than_once_a_minute():
    now, made = [1000.0], []
    kept = MINE.Kept(wait=2, clock=lambda: now[0])

    def work():
        made.append(MINE.Snapshot(READ.READY))
        return made[-1]
    first = kept.ask(A, work, True)[0]
    now[0] += MINE.AGAIN_SECONDS
    assert kept.ask(A, work, True) == (first, False) and len(made) == 1     # a minute old at most: fresh enough, whoever presses
    now[0] += 1
    assert kept.ask(A, work)[0] is first and len(made) == 1                 # opening the page is not Refresh
    second = kept.ask(A, work, True)[0]
    assert second is made[1] and len(made) == 2
    assert kept.newer(first) is True and kept.newer(second) is False
    now[0] += MINE.AGAIN_SECONDS + 1
    assert kept.ask(A, lambda: MINE.Snapshot(READ.FAILED), True) == (second, True) and kept.newer(second) is False


def test_refresh_through_the_door(svc, monkeypatch):
    now, gate, made = [1000.0], threading.Event(), []
    gate.set()
    svc.tool.my_reading = kept = MINE.Kept(wait=5, clock=lambda: now[0])

    def reading(*a):
        made.append(1)
        gate.wait(5)
        return snapshot(bucket("events"), *([bucket("sales")] if len(made) > 1 else []))
    monkeypatch.setattr(MINE, "read", reading)

    def names(path="/v1/user-self-service"):
        status, doc = get(svc, header(), path)
        assert status == 200
        return [r["name"] for r in held(doc)["rows"]], doc.get("refreshing")
    assert names() == (["events"], None)
    now[0] += MINE.AGAIN_SECONDS + 1
    for path in ("/v1/user-self-service", "/v1/user-self-service?again=0", "/v1/user-self-service?again=", "/v1/user-self-service?again=1&again=2"):
        assert names(path) == (["events"], None) and len(made) == 1, path
    assert get(svc, {}, "/v1/user-self-service?again=1")[0] == 401 and len(made) == 1       # who is asking comes first
    gate.clear()
    kept.wait = 0.05
    assert names("/v1/user-self-service?again=1") == (["events"], True)             # the earlier list at once, and that a newer one is coming
    assert names("/v1/user-self-service?again=1") == (["events"], True) and len(made) == 2      # pressed twice: one reading
    assert names() == (["events"], True)
    gate.set()
    kept.wait = 5
    assert names() == (["events", "sales"], None) and len(made) == 2


def test_the_earlier_list_shows_when_the_account_cannot_be_looked_up(tmp_path, monkeypatch):
    from tidewater_s3 import account_guard as GUARD
    from tidewater_s3.sample import Sample
    from tidewater_s3.web import BucketsTool
    from tidewater_toolkit.cli import NoAws
    sm = Sample(Settings(), folder=tmp_path / "state")
    tool = BucketsTool(SET, sm.aws, sm.state)
    monkeypatch.setattr(tool, "_directory_kept", lambda: DIR)
    monkeypatch.setattr(GUARD, "signed_in", lambda aws, settings: A)
    good = snapshot(bucket("events"))
    good.account = A
    monkeypatch.setattr(MINE, "read", lambda *a: good)
    tool.my_reading.wait = 5
    first = held(tool.user_self_service(HANA))
    assert first["stale"] is False and [r["name"] for r in first["rows"]] == ["events"]

    def silent(aws, settings):
        raise NoAws("AWS did not answer")
    monkeypatch.setattr(GUARD, "signed_in", silent)
    assert GUARD.settings_account(tool.s) == ("", "")
    assert held(tool.user_self_service(HANA)) == {**first, "stale": True}        # the settings name no account
    assert held(tool.user_self_service(BEN))["rows"] == []                       # still each person's own
    for other in ({"account_id": "444455556666"}, {"role_arn": "arn:aws:iam::444455556666:role/tool"}):
        tool.s = replace(SET, **other)                                   # now they name another one
        doc = held(tool.user_self_service(HANA))
        assert (doc["state"], doc["rows"]) == ("failed", []) and A not in json.dumps(doc)
    sm.close()


def test_the_kept_reading_is_not_another_account_s():
    kept = MINE.Kept(wait=2)
    kept.ask(A, lambda: MINE.Snapshot(READ.READY))
    assert kept.last(A) is not None and kept.last("444455556666") is None
    assert kept.ask("444455556666", lambda: MINE.Snapshot(READ.FAILED))[0].state == READ.FAILED
    for state in (MINE.READING, READ.FAILED, READ.NEEDS_PERMISSION):
        assert held(MINE.nothing(state))["rows"] == []


def test_the_sample_s_person_without_a_role_sees_three_buckets(tmp_path):
    from tidewater_s3.sample import Sample
    from tidewater_s3.web import BucketsTool
    sm = Sample(Settings(), folder=tmp_path / "state", people=True)      # as serve --sample makes it
    tool = BucketsTool(sm.settings, sm.aws, sm.state)
    tool._directory()
    tool.my_reading.wait = 60       # a busy machine changes nothing here
    status, doc = get(S3Service(tool, SECRET), header(me_as("hana.sato")))
    assert sm.aws.world.seed_errors == [] and status == 200
    assert [(r["name"], r["sure"]) for r in held(doc)["rows"]] == [
        ("ledger-prod-use1-f2a8", False), ("campaigns-qa-use1-m4q1", True), ("shop-prod-use1-w7c2", True)]
    assert held(tool.user_self_service(me_as("nobody.known")))["rows"] == []
    sm.close()


# ------------------------------------------------------------ one sign-in in one bucket, for the files page

def test_what_one_sign_in_may_do_goes_by_the_role_it_is_in():
    held_by = replace(snapshot(bucket("events"), bucket("sales"), bucket("logs", given("logs", person("hana.sato", "read", "reports")))), account=A)
    eng = f"arn:aws:sts::{A}:assumed-role/{ENG_ROLE}/hana.sato"

    def said(arn, name, of=held_by):
        found = MINE.for_sign_in(of, arn, name)
        return found and {cap: a["answer"] for cap, a in found.items() if cap in ("read", "add")}
    assert said(eng, "events") == {"read": "yes", "add": "yes"} and said(eng, "sales") == {"read": "yes", "add": "no"}
    assert said(eng.replace(ENG_ROLE, OPS_ROLE), "events") == {"read": "no", "add": "no"}
    assert MINE.for_sign_in(held_by, eng, "logs")["read"]["folder"] == "reports/"
    assert said(eng.replace("hana.sato", "ben.ortiz"), "logs") == {"read": "no", "add": "no"}
    for arn, name, of in ((eng, "no-such", held_by), (eng.replace(ENG_ROLE, "Unknown"), "events", held_by), (eng.replace(A, "444455556666"), "events", held_by),
                          (f"arn:aws:iam::{A}:user/hana", "events", held_by), (eng, "events", None)):
        assert said(arn, name, of) is None
