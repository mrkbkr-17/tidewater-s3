"""Bad bucket names, folders (prefixes), tags, ARNs and ids are refused before any AWS call:
on every flag of the command line and every form and page of the console.

The AWS here cannot be touched: asking it anything, even whose sign-in it is, ends the test. Each command and form is
first run with good values, which must reach it, so a refusal is known to be about the bad value. The flags are read
out of the parser and the forms out of the sample console, so a new one fails here until it is placed: in a template
below, or on the list of flags that take none of these. Random values are seeded, so a failure repeats.
"""

from __future__ import annotations

import io
import json
import random
import re
from datetime import datetime, timezone
from urllib.parse import quote

import pytest
from tidewater_s3 import asked, cli
from tidewater_s3 import many as MANY
from tidewater_s3.change import check_name
from tidewater_s3.recipe import PlanRefused
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.web import ACTIONS, BucketsTool, S3Service, openapi_doc
from signed_note import console_header
from tidewater_toolkit.testing import SECRET

from test_sample_pages import crawl, form_body

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
ACCOUNT = "123456789012"                     # AWS's own documentation example
NUL, BELL, HALF = chr(0), chr(7), chr(0xD800)
FULLWIDTH = chr(0xFF11) * 12                 # digits to str.isdigit, not to AWS
PYTHON = re.compile(r"Traceback|[A-Z][a-z]+Error\b|NoneType|object at 0x")


class Touched(BaseException):
    """AWS was asked something. Not an Exception, so nothing in the tool can catch it."""


class NoAws:
    sample = False
    profile = None

    def __getattr__(self, name):
        raise Touched(name)


# ------------------------------------------------------------------ good and bad values

ROLE = f"arn:aws:iam::{ACCOUNT}:role/reader"
QUEUE = f"arn:aws:sqs:us-east-1:{ACCOUNT}:arrivals"
GOOD = {"bucket": "crm-dev-use1-a7f3", "file_bucket": "crm-dev-use1-a7f3", "table": "sales-tables", "name": "crm-files",
        "destination": "crm-copy-use1-b2c4", "folder": "raw/sales", "spec": "raw/sales=30", "unspec": "raw/sales",
        "move": "raw=smart", "steps": "STANDARD_IA:30", "key": "reports/july.csv", "tag": "team=crm", "file_tag": "team=crm", "untag": "team",
        "principal": ROLE, "here": ROLE, "target": QUEUE, "vpc": "vpc-0a1b2c3d4e5f60718", "vpce": "vpce-0a1b2c3d4e5f60718",
        "point": "finance", "full_point": "sales-finance", "account": ACCOUNT, "region": "us-east-1", "slug": "crm",
        "words": "Customer files", "namespace": "web_events", "where": "raw/sales", "table_owner": "sales"}

NAMES = ["ab", "a" * 64, "has space", "a/b", "../up", "-start", "end-", "a*b", "a;id", "a" + NUL + "b", "a" + HALF + "b",
         "new\nline", "line-end\n", "naïve-name", "日本語の名前", "arn:aws:s3:::crm-files", "s3://crm-files", "$(id)"]
DOTS = ["a..b", ".".join("1234"), ".".join(("203", "0", "113", "7"))]       # an IP address is no bucket name
CAPITALS = ["Crm-Files", "crm_files"]
FOLDERS = ["a//b", "../up", "a/../b", "./a", "has space", "a*b", "a?b", "日本語", "a" + NUL + "b", "a" + HALF, "x" * 2000,
           "a\nb", "${aws:username}"]
ARNS = ["*", "nobody", "arn:aws:s3:::crm-files", "arn:aws:iam::123:role/reader", f"arn:aws:iam::{ACCOUNT}:group/staff",
        f"arn:aws:iam::{ACCOUNT}:role/", f"arn:aws:iam::{ACCOUNT}:role/*", f"arn:aws:iam::{FULLWIDTH}:role/reader",
        f"arn:aws:iam::{ACCOUNT}:role/a b", ROLE + "\n", ROLE + NUL, ROLE + HALF, ROLE + "," + ROLE, "12345678901", FULLWIDTH,
        "arn:aws:iam::" + ACCOUNT + ":role/" + "x" * 300]
SLUGS = ["Crm", "has space", "1st", "crm-", "a" * 200, "a*b", "crm" + NUL, "日本語"]
NUMBERS = ["123", ACCOUNT + "3", "12345678901a", FULLWIDTH, " " + ACCOUNT, ACCOUNT + "\n", "$(id)", "-1"]
TAGS = ["aws:team=crm", "AWS:team=crm", "a*b=crm", "=crm", "k" * 129 + "=crm", "team=" + "v" * 257, "team=a" + NUL + "b",
        "team=<b>", "ManagedBy=me", "Owner=me", "TwSizeLimitGB=5", "TwNetwork=any", "te" + BELL + "am=crm", "team=" + HALF]
BAD = {
    "bucket": ["", *NAMES, *DOTS, *CAPITALS], "file_bucket": ["", *NAMES, *DOTS, "Crm..Files", "Crm Files", "_crm"],
    "destination": ["", *NAMES, *DOTS, *CAPITALS], "name": [*NAMES, *DOTS, *CAPITALS, "xn--crm", "crm-s3alias", "a--b"],
    "table": ["", *NAMES, *DOTS, *CAPITALS, "aws-crm", "crm.files"],
    "folder": FOLDERS, "spec": ["", *FOLDERS, "Raw", "raw=x", "raw=-1", "a/b/c/d", "a" * 61], "unspec": ["", *FOLDERS, "Raw"],
    "where": [*FOLDERS, "Raw"], "table_owner": ["", "Crm", "has space", "a" * 64, "a*b", "crm" + NUL, "日本語"],
    "move": ["has space=smart", "../up=smart", "raw=WARM:30", "raw=", "smartest", "x" * 61 + "=smart", "Raw=smart"],
    "steps": ["WARM:30", "STANDARD_IA:", "STANDARD_IA:x", "STANDARD_IA:30,GLACIER:90", "a" + NUL],
    "key": ["x" * 1025, "é" * 600, "a" + HALF + "b"], "tag": TAGS,
    # a file may have a tag the tool keeps for its own on a bucket
    "file_tag": ["", *(t for t in TAGS if not t.startswith(("ManagedBy", "Owner", "Tw")))],
    "untag": ["", "aws:team", "a*b", "k" * 129, "te" + BELL + "am", HALF, "ManagedBy", "Owner"],
    "principal": ["", *ARNS, "user:", "user:a b", "user:" + "x" * 65, "person:1:sam", "group:x"],
    # Anything else typed for who is somebody's name, which only the list of people can judge.
    "here": [*(a for a in ARNS if a.startswith("arn:")), f"arn:aws:iam::{ACCOUNT}:root"],
    "target": ["", *ARNS, "arn:aws:sqs:us-east-1:123:arrivals", f"arn:aws:sqs:us-east:{ACCOUNT}:arrivals",
               f"arn:aws:sqs:us-east-1:{ACCOUNT}:", f"arn:aws:sqs:us-east-1:{ACCOUNT}:a b", f"arn:aws:sqs:us-east-1:{ACCOUNT}:a.fifo",
               f"arn:aws:sqs:us-east-1:{FULLWIDTH}:arrivals", f"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/x", QUEUE + "\n"],
    "vpc": ["vpc-", "vpc-xyz", "vpce-0a1b2c3d4e5f60718", "0a1b2c3d", "vpc-0a1b2c3d4e5f60718x", "*", "vpc-" + FULLWIDTH],
    "vpce": ["vpce-", "vpce-xyz", "vpc-0a1b2c3d4e5f60718", "vpce-0a1b2c3d4e5f60718x", "*", "vpce-0a1b2c3d, nope"],
    "point": ["Finance", "a" * 31, "a b", "-a", "a_b", "a/b", NUL, "日本語"],
    "full_point": ["ab", "Sales-Finance", "a" * 51, "a--b", "a b", "sales/finance", "x-s3alias", "日本語"],
    "account": NUMBERS, "region": ["us-east", "us_east_1", "US-EAST-1", "*", "us-east-1\n", "us-east-1;id", "日本語", "cn-north-1"],
    "slug": SLUGS, "words": ["a" * 257, "a<b>", "a" + NUL + "b", "a*b", HALF],
    "namespace": ["Web", "a-b", "_a", "aws_x", "a" * 256, "日本語"],
}
# A character each kind never takes, wherever it stands in the value.
NEVER = {k: "*<>\"'|\\" + NUL + BELL + HALF + "\N{SNOWMAN}" for k in GOOD if k not in ("key", "file_bucket", "words")}
NEVER |= {"key": HALF, "file_bucket": " *<>/" + NUL + HALF, "words": "*<>" + NUL + HALF}


def bad_values(kind: str, n: int = 25):
    """The list above, then the good value with one character put in that cannot be there."""
    rnd = random.Random(kind)
    yield from BAD[kind]
    for _ in range(n):
        good = GOOD[kind]
        at = rnd.randrange(5 if kind == "here" else 1, len(good))     # never first or last: spaces there are taken off in some boxes
        yield good[:at] + rnd.choice(NEVER[kind]) + good[at:]


# ------------------------------------------------------------------ the command line

# Each command with a value that counts in <kind>; argparse's own words in between. A command may stand here often.
NEW = "new --owner=<slug> --environment=dev --sensitivity=internal --retention=90"
COMMANDS = [
    NEW + " --project=<slug> --description=<words> --purpose=<slug> --region=<region> --folder=<spec> --tag=<tag>",
    NEW + " --name=<name>", NEW + " --storage=smart --account-id=<account>",
    "notify <bucket> created <target> --folder=<folder>", "cors <bucket> off", "scan <bucket> on --folder=<folder>",
    "tables list --region=<region>", "tables show <table> --region=<region>",
    "tables new <table> --owner=<table_owner> --environment=dev --sensitivity=internal --namespace=<namespace> --region=<region>",
    "tables new <table> --owner=<table_owner> --environment=dev --sensitivity=internal --project=<slug> --tag=<tag>",
    "tables namespace <table> add <namespace>", "tables maintenance <table> on", "tables delete <table> --region=<region>",
    "tables analytics on --region=<region>",
    "replicate <bucket> <destination> --folder=<folder> --account=<account>", "storage <bucket>",
    "storage <bucket> smart --folder=<where>", "storage <bucket> standard --folder=<where>", "storage <bucket> <steps>",
    "tiering <bucket> on --folder=<folder>", "tiering <bucket> off --folder=<folder>", "inventory <bucket> daily",
    "empty <bucket>", "lock <bucket>", "limit <bucket> 5", "backup <bucket> daily",
    "grant <bucket> <principal> read --folder=<folder>", "revoke <bucket> <principal> read --folder=<folder>",
    "grant <bucket> <principal> read --access-point=<full_point>", "revoke <bucket> <principal> read --access-point=<full_point>",
    "access-point <bucket> list", "access-point <bucket> add <point> --folder=<folder> --vpc=<vpc>",
    "access-point <bucket> remove <full_point>", "network <bucket>", "network <bucket> only --vpce=<vpce>",
    "network <bucket> only --vpc=<vpc>",
    "change <bucket> --owner=<slug> --description=<words> --add-folder=<spec> --remove-folder=<unspec> --tag=<tag> "
    "--remove-tag=<untag> --transition=<move>",
    "adopt <bucket> --owner=<slug> --purpose=<slug> --project=<slug> --description=<words> --folder=<spec>",
    "delete <bucket> --confirm=x", "stop-managing <bucket>", "export <bucket>", "check --region=<region>", "who <bucket>", "access <bucket>", "copy-jobs <bucket>",
    "setup --account-id=<account>", "uninstall --account-id=<account>",
    "files <file_bucket> <key> --agree-to-pay=<account>", "get <file_bucket> <key> --agree-to-pay=<account>",
    "files <file_bucket> <key>", "files <file_bucket> --tag=<file_tag>", "get <file_bucket> <key>", "put <file_bucket> here.csv <key>", "uploads <file_bucket> <key>",
    "old-versions <file_bucket> <key>", "old-versions <file_bucket> --file=<key>", "versions <file_bucket> <key>", "link <file_bucket> <key>", "rm <file_bucket> <key> --confirm=x",
    "restore <file_bucket> <key> v1", "restore <file_bucket> --deleted=note.json", "class <file_bucket> <key> STANDARD_IA",
]
# Flags that take no bucket name, folder, tag, ARN or id: switches and fixed choices are left out by themselves.
OTHER_FLAGS = {
    "zone", "code", "environment", "sensitivity", "retention", "layout", "storage", "old_version_days", "upload_days",
    "lock_days", "confirm", "plan_file", "file", "origins", "unreferenced_days", "noncurrent_days", "archive", "deep", "limit",
    "days", "out", "plan_dir", "host", "port", "sample_buckets", "dir", "console_url", "dest", "version_id", "part_size",
    "after", "at", "search", "hours", "deleted", "profile", "settings", "config",
    "machine",      # setup --remove-machine-identity's (tests/test_setup_machine_cli.py)
}
VALUE = re.compile(r"<([a-z_]+)>")
# What a <kind> stands for in the parser, when the flag before it does not say.
POSITIONS = {"bucket": "bucket", "file_bucket": "bucket", "target": "target", "destination": "destination", "principal": "principal",
             "point": "point", "full_point": "point", "table": "words", "namespace": "words", "steps": "choice"}


def argv(template: str, at: int = -1, value: str = "") -> list[str]:
    """The command with good values, and value in its place number at."""
    places = iter(range(100))
    return [VALUE.sub(lambda m: value if next(places) == at else GOOD[m[1]], word) for word in template.split(" ")]


def run(words: list[str]) -> tuple[int | None, str]:
    """(exit code, what was said), or (None, what was asked) when AWS was asked something."""
    out, err = io.StringIO(), io.StringIO()
    try:
        code = cli.main(words, aws=NoAws(), files=NoAws(), out=out, err=err, inp=io.StringIO(""))
    except Touched as e:
        return None, str(e)
    except SystemExit as e:
        code = e.code
    return code, out.getvalue() + err.getvalue()


@pytest.mark.parametrize("template", COMMANDS)
def test_good_values_get_past_the_checks(template, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    if "--deleted=" in template:                            # its note is read, and held against the bucket, before AWS is asked
        note = [{"kind": MANY.KIND, "version": MANY.VERSION, "bucket": GOOD["file_bucket"], "account_id": ACCOUNT, "folder": "in/"},
                {"sending": [{"key": "in/a", "version_id": "v1", "bytes": 1}]}]
        (tmp_path / "note.json").write_text("".join(json.dumps(line) + "\n" for line in note))
    code, said = run(argv(template))
    offline = "--account-id" in template                    # these read nothing from AWS when the account is given
    assert code == 0 if offline else code is None, (code, said)


@pytest.mark.parametrize("template", [c for c in COMMANDS if "<" in c])
def test_every_bad_value_is_refused_before_aws_is_asked(template, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    kinds = VALUE.findall(template)
    reached = []
    for at, kind in enumerate(kinds):
        for value in bad_values(kind):
            if value != value.strip() and (kind == "name" or template.startswith("tables ")):
                continue                                    # spaces and line ends around these are taken off
            code, said = run(argv(template, at, value))
            said += capsys.readouterr().err
            if code not in (1, 2):
                reached.append((kind, value[:60], code, said[:80]))
            else:
                assert said.strip() and not PYTHON.search(said), (kind, value[:60], said[:300])
    assert not reached, (len(reached), reached[:12])


def test_every_flag_is_in_a_template_or_takes_none_of_these():
    parser = cli._parser()
    subs = next(a for a in parser._actions if hasattr(a, "choices") and isinstance(a.choices, dict)).choices
    missing = []
    for command, sub in subs.items():
        mine = [c for c in COMMANDS if c.split(" ")[0] == command]
        flags = {m[1].replace("-", "_") for c in mine for m in re.finditer(r"--([a-z-]+)=<", c)}
        places = {POSITIONS.get(m[1], "key") for c in mine for m in re.finditer(r" <([a-z_]+)>", c)}
        for a in sub._actions:
            if a.nargs == 0 or a.choices or a.dest in OTHER_FLAGS:
                continue
            placed = flags if a.option_strings else places | ({"prefix"} if "key" in places else set())
            if a.dest not in placed:
                missing.append(f"{command} {a.option_strings or a.dest}")
    assert not missing, f"place these in COMMANDS, with a check in asked.py, or in OTHER_FLAGS: {missing}"


# ------------------------------------------------------------------ the console

ADMIN = ("admin",)
PLANS = {       # action: bodies' fields, as COMMANDS
    "create": [{"owner": "<slug>", "scope": "project", "project": "<slug>", "description": "<words>", "environment": "dev",
                "sensitivity": "internal", "retention": "90", "region": "<region>", "folders": "<spec>", "tags": "<tag>",
                "name": "<name>"},
               {"owner": "<slug>", "scope": "personal", "project": "<slug>", "environment": "dev", "sensitivity": "internal",
                "retention": "90", "folders": ["<spec>"], "tags": [{"key": "<untag>", "value": "<words>"}]}],
    "adopt": [{"owner": "<slug>", "scope": "project", "project": "<slug>", "description": "<words>", "folders": "<spec>",
               "purpose": "<slug>"}],
    "change": [{"owner": "<slug>", "description": "<words>", "add_folders": "<spec>", "remove_folders": "<unspec>",
                "transitions": "<move>", "tags": "<tag>", "remove_tags": "<untag>"}, {"own_tags": "<own_tag>"}],
    "fix": [{}], "delete": [{}], "stop-managing": [{}], "metrics": [{}], "empty": [{}], "lens": [{}],
    "grant": [{"principal": "<principal>", "mode": "read", "folder": "<folder>"},
              {"who": "<here>", "level": "read", "folder": "<folder>"}],
    "revoke": [{"principal": "<principal>", "mode": "read", "folder": "<folder>"}],
    "notify": [{"target": "<target>", "event": "created", "folder": "<folder>"}], "backup": [{"schedule": "daily"}],
    "cors": [{"shape": "off"}], "storage": [{"folder": "<where>", "storage": "smart"}, {"storage": "custom", "custom": "<steps>"}],
    "replicate": [{"destination": "<destination>", "folder": "<folder>", "account": "<account>"}],
    "tiering": [{"choice": "on", "folder": "<folder>"}], "inventory": [{"frequency": "daily"}], "limit": [{"limit": "5"}],
    "lock": [{"object_lock": "governance"}],
    "access-point": [{"do": "add", "point": "<point>", "folder": "<folder>", "vpc": "<vpc>"}, {"do": "remove", "point": "<full_point>"},
                     {"do": "grant", "point": "<full_point>", "who": "<here>", "level": "read"},
                     {"do": "revoke", "point": "<full_point>", "principal": "<principal>", "mode": "read"}],
    "network": [{"choice": "only", "kind": "vpce", "ids": "<vpce>"}, {"choice": "only", "kind": "vpc", "ids": "<vpc>"}],
    "scan": [{"choice": "on", "folder": "<folder>"}],
    "clean-up": [{"clean": "rule", "pick": "default"}, {"clean": "idle", "pick": "show"}, {"clean": "empty", "pick": "stop"}],
    "tables": [{"do": "new", "name": "<table>", "owner": "<table_owner>", "environment": "dev", "sensitivity": "internal",
                "scope": "project", "project": "<slug>", "region": "<region>", "namespaces": "<namespace>"},
               {"do": "namespace", "namespaces": "<namespace>", "region": "<region>"}, {"do": "maintenance"}, {"do": "delete"}],
}
NO_BUCKET = ("create", "lens")
# Form fields that take no bucket name, folder, tag, ARN or id (choices, days, switches, websites).
OTHER_FIELDS = {
    "kind", "zone", "code", "environment", "sensitivity", "retention", "layout", "storage", "versioning", "object_lock", "lock_days",
    "scope", "personal", "event", "schedule", "days", "shape", "origins", "storage_class", "deletes", "existing", "choice", "archive_days",
    "deep_days", "frequency", "versions", "limit", "limit_gb", "size_limit_gb", "level", "mode", "do", "analytics", "analytics-us-east-1",
    "analytics-eu-west-1", "file_removal",
    "unreferenced_days", "noncurrent_days", "old_version_days", "upload_days", "stop", "on", "other_levels",
    "clean", "pick",        # which thing on Clean up, and which of its answers: both from a list
}
# The name on Remove's confirm button, words to show: it decides nothing and never goes to AWS (test_access_card.py).
SHOWN = {("revoke", "who")}
GOOD["own_tag"] = "team=crm"
# What is on the bucket already is kept whatever it holds, so only tags no bucket can have are refused this early.
BAD["own_tag"] = [t for t in TAGS if t.startswith(("aws:", "AWS:", "=", "k" * 129)) or "v" * 257 in t or NUL in t or BELL in t
                  or HALF in t]
NEVER["own_tag"] = NUL + BELL + HALF


@pytest.fixture
def sample(tmp_path):
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    yield sm
    sm.close()


def service(settings, aws, state):
    tool = BucketsTool(settings, aws, state, clock=lambda: NOW.timestamp())
    return S3Service(tool, SECRET, tool_id=settings.plugin_id, openapi_doc=openapi_doc(), clock=lambda: NOW.timestamp())


@pytest.fixture
def ask(sample):
    """One request to a service whose AWS cannot be touched: (status, answer), or (None, what was asked)."""
    svc = service(sample.settings, NoAws(), sample.state)
    header = console_header(SECRET, "sam-rivera", ADMIN, sample.settings.plugin_id, seconds=120, now=NOW.timestamp())

    def send(method, path, doc=None):
        try:
            return svc.handle(method, path, header, b"" if doc is None else json.dumps(doc).encode())
        except Touched as e:
            return None, str(e)
    return send


def places(fields):
    return VALUE.findall(json.dumps(fields))


def body(action, fields, at=-1, value="", bucket=None):
    count = iter(range(100))

    def fill(v):
        if isinstance(v, dict):
            return {k: fill(x) for k, x in v.items()}
        if isinstance(v, list):
            return [fill(x) for x in v]
        return VALUE.sub(lambda m: value if next(count) == at else GOOD[m[1]], v)
    doc = {"type": "s3_bucket", "action": action, "fields": fill(fields)}
    if action not in NO_BUCKET and not (action == "tables" and fields.get("do") == "new"):
        doc["bucket"] = GOOD["table" if action == "tables" else "bucket"] if bucket is None else bucket
    return doc


EVERY_PLAN = [pytest.param(a, f, id=f"{a}-{n}") for a, bodies in PLANS.items() for n, f in enumerate(bodies)]


@pytest.mark.parametrize("action, fields", EVERY_PLAN)
def test_good_forms_get_past_the_checks(ask, action, fields):
    assert ask("POST", "/v1/plan", body(action, fields))[0] is None


def refused(where, status, doc):
    text = json.dumps(doc)
    assert not PYTHON.search(text), (where, text[:300])
    return status in (400, 404, 422) and bool(doc.get("message") or doc.get("problems"))


@pytest.mark.parametrize("action, fields", EVERY_PLAN)
def test_every_bad_form_value_is_refused_before_aws_is_asked(ask, action, fields):
    reached = []
    tries = [(kind, value, body(action, fields, at, value))
             for at, kind in enumerate(places(fields)) for value in bad_values(kind)
             # an empty box is a field left out, and the ends of a box are trimmed, as is a list's every line
             if value.strip() == value and value]
    if "bucket" in body(action, fields):
        kind = "table" if action == "tables" else "bucket"
        tries += [(kind, value, body(action, fields, bucket=value)) for value in bad_values(kind)
                  if kind == "bucket" or value.strip() == value]
    for kind, value, doc in tries:
        if action == "create" and value.startswith("Owner"):
            continue                                        # the form's Owner row, filled from the Owner field
        if kind in ("folder", "spec", "unspec", "untag", "vpce", "vpc", "namespace") and re.search(r"[\n,]", value):
            continue                                        # several values in a list box, each judged alone
        for sent in (doc, {**doc, "account": "another-account"}):     # a member account's role is not asked for either
            status, answer = ask("POST", "/v1/plan", sent)
            if status is None or not refused((kind, value), status, answer) or "Choose a configured" in json.dumps(answer):
                reached.append((kind, value[:60], status, str(answer)[:80]))
    assert not reached, (len(reached), reached[:12])


def test_every_action_and_form_field_is_in_a_template_or_takes_none_of_these(sample):
    assert set(PLANS) == set(ACTIONS)
    svc = service(sample.settings, sample.aws, sample.state)
    header = console_header(SECRET, "sam-rivera", ADMIN, sample.settings.plugin_id, seconds=120, now=NOW.timestamp())
    _, plans, forms = crawl(lambda m, p, b=None: svc.handle(m, p, header, b""))
    assert len(forms) > 50
    missing = set()
    for doc in [form_body(f) for f in forms] + plans:
        action = doc.get("action", "create")
        placed = {k for fields in PLANS[action] for k, v in fields.items() if VALUE.search(json.dumps(v))}
        missing |= {(action, k) for k in doc.get("fields") or {} if k not in placed | OTHER_FIELDS | {"bucket"}}
    missing -= SHOWN
    assert not missing, f"place these in PLANS, with a check in asked.py, or in OTHER_FIELDS: {sorted(missing)}"


CARDS = ("", "/export", "/who", "/storage", "/files", "/access", "/access-points", "/access-points/sales-finance")


def test_pages_and_forms_of_a_bad_name_ask_aws_nothing(ask, sample):
    svc = service(sample.settings, sample.aws, sample.state)
    header = console_header(SECRET, "sam-rivera", ADMIN, sample.settings.plugin_id, seconds=120, now=NOW.timestamp())
    seen, _, _ = crawl(lambda m, p, b=None: svc.handle(m, p, header, b""))
    keys = sorted({re.sub(r"[?].*", "", u) for u in seen if u.startswith("/v1/forms/") and "bucket=" in u})
    assert len(keys) > 12
    reached = []
    for value in bad_values("bucket"):
        if not value:
            continue
        name = quote(value.encode("utf-8", "surrogatepass"), safe="")
        paths = [f"/v1/pages/buckets/{name}{card}" for card in CARDS] + [f"/v1/pages/tables/{name}"]
        paths += [f"{key}?bucket={name}&point=sales-finance" for key in keys]
        for path in paths + [p + ("&" if "?" in p else "?") + "account=another-account" for p in paths]:
            status, answer = ask("GET", path)
            if status is None or not refused(path, status, answer):
                reached.append((path[:90], status, str(answer)[:80]))
    assert not reached, (len(reached), reached[:12])


# ------------------------------------------------------------------ the checks themselves

def test_a_bucket_name_s3_could_have_is_taken_and_no_other():
    for name in ("abc", "a" * 63, "my.site.example.com", "1-2-3", "1.2.3.4.x", "x--use1-az4--x-s3"):
        check_name(name)
        asked.file_bucket(name)
    for name in ("Old_Bucket", "Reports.2015"):              # us-east-1 before 2018: files only
        asked.file_bucket(name)
        with pytest.raises(PlanRefused):
            check_name(name)


def test_a_tag_already_on_the_bucket_is_not_refused_early():
    asked.change(Settings(), own_tags=[{"key": "note", "value": "50% <old>"}])


def test_regional_names_are_judged_with_the_account_still_open():
    from tidewater_s3.recipe import BucketRequest
    s = Settings(account_regional_names=True)
    req = BucketRequest("sales", "", "dev", "internal", 90)
    asked.new(s, req, "crm")
    asked.new(s, req, f"crm-{ACCOUNT}-{s.default_region}-an")
    with pytest.raises(PlanRefused):
        asked.new(s, req, "Crm")
