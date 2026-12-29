"""Every refusal says what to do next in plain words and never shows AWS's own code,
on the command line, in --json and on the console.

Three walks. The source: no message puts an error code or a Python error's name in its words. The words: every code the
tool knows, and one nobody knows, has a step. The tool itself, on the made-up sample account: each AWS call that each
command, plan, page and form makes is refused in turn, once with a missing permission and once with a code nobody knows,
and whatever is then said is read. --json keeps AWS's code in fields of its own for scripts (error, code, errors by
region), with the words beside it. No AWS calls, no network."""

from __future__ import annotations

import ast
import json
import re

import pytest
from test_exit_codes import B, COMMANDS, NEW, argv_for, places, run  # noqa: F401
from test_cli_output_coverage import no_aws, sample  # noqa: F401
from test_partial_failure_replay import CHEN, NOW, PERSON, made, plan  # noqa: F401
from test_plan_tamper import ALL, ready, save
from test_refusals_plain import SRC

from tidewater_s3 import cli
from tidewater_s3 import refusals as R
from tidewater_s3 import trouble as TR
from tidewater_s3.aws import RoleSwitchFailed
from tidewater_s3.sample import SampleAws, SampleError
from tidewater_s3.web import BUCKET_PAGE_PARTS, FORM_KEYS, PAGE_KEYS, BucketsTool, S3Service, openapi_doc
from tidewater_toolkit.aws import _SIGN_IN as KIT_SIGN_IN
from tidewater_toolkit.aws import TROUBLE as KIT_TROUBLE

UNHEARD = "MadeUpAnswerXyz"      # a code nobody gave words
CODES = ("AccessDenied", UNHEARD)
# Never in words a person reads: the code, the stand-in's own name and AWS's message, a Python error's name.
RAW = re.compile(rf"{UNHEARD}|AccessDenied|SampleError|ClientError|made-up refusal|\b\w+Exception\b|Traceback|\bAWS (?:said|answered) [A-Z]")


# ------------------------------------------------------------ reading what was said

def prose(doc, key=""):
    """Every text in a JSON document but the fields that hold a code for scripts."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k in ("error", "code", "multi_region_error") and isinstance(v, str) or k == "errors" and isinstance(v, dict):
                continue
            yield from prose(v, k)
    elif isinstance(doc, list):
        for v in doc:
            yield from prose(v, key)
    elif isinstance(doc, str):
        yield doc


def raw(doc) -> list[str]:
    return [t[:300] for t in prose(doc) if RAW.search(t)]


def unexplained(doc) -> list[str]:
    """The refusals and failures in a document that name no step."""
    said = []
    if isinstance(doc, dict):
        if doc.get("status") in ("error", "failed", "refused", "stopped") and isinstance(doc.get("message"), str):
            said.append(doc["message"])
        if isinstance(doc.get("result"), dict):
            said += unexplained(doc["result"])
        for row in doc["errors"] if isinstance(doc.get("errors"), list) else []:
            said.append(row["why"])
        if isinstance(doc.get("errors"), dict) and doc["errors"]:
            assert set(doc["reasons"]) == set(doc["errors"])
            said += doc["reasons"].values()
        return [s for s in said if not R.has_step(s)]
    return []


class Walk(SampleAws):
    """The made-up AWS with a recorder; fail = (call, code): every such call is refused with code."""

    def __init__(self, inner: SampleAws) -> None:
        super().__init__(inner.world, inner.members)
        self.seen: dict[tuple[str, str], int] = {}
        self.fail: tuple[tuple[str, str], str] | None = None

    def client(self, service, region):
        real, me = super().client(service, region), self

        class Watched:
            def __getattr__(self, name):
                fn = getattr(real, name)
                if not callable(fn) or name.startswith("_"):
                    return fn

                def call(*a, **k):
                    me.seen[service, name] = me.seen.get((service, name), 0) + 1
                    if me.fail and me.fail[0] == (service, name):
                        raise SampleError(me.fail[1], "made-up refusal")
                    return fn(*a, **k)
                return call
        return Watched()

    def s3(self, region):
        return self.client("s3", region)

    def cloudwatch(self, region):
        return self.client("cloudwatch", region)


# ------------------------------------------------------------ the source

# Places that name an error on purpose: a fault in the tool itself, which the person is asked to report by its type, and
# this machine's own file errors. sudo_sign_in.py's second process gives the kind of error to the AWS SDK, not to a person.
# Nor is every "code" AWS's: a new name's four characters, a storage class, an HTTP status in the log.
FILE_ERROR = "(e.strerror or type(e).__name__).lower()"
ON_PURPOSE = {"cli.py": {"type(e).__name__", FILE_ERROR, "code"}, "many.py": {FILE_ERROR}, "image.py": {"type(e).__name__"},
              "settings.py": {"e.strerror or type(e).__name__", "type(v).__name__"}, "web.py": {"code"},
              "sudo_sign_in.py": {"type(e).__name__"}}
NAMES_A_CODE = re.compile(r"error_code\(|_code\(|\.code\b|cause_code|type\(\w+\)\.__name__|^code$")


def test_no_message_in_the_source_holds_a_code():
    found = []
    for f in sorted(SRC.rglob("*.py")):
        if f.name in ("sample.py", "standin.py"):     # the stand-ins for AWS and for other S3 stores
            continue
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if not isinstance(n, ast.JoinedStr):
                continue
            for v in n.values:
                if isinstance(v, ast.FormattedValue) and NAMES_A_CODE.search(ast.unparse(v.value)) \
                        and "code_words(" not in ast.unparse(v.value) \
                        and ast.unparse(v.value) not in ON_PURPOSE.get(f.name, ()):
                    found.append(f"{f.name}:{n.lineno}: {ast.unparse(n)[:160]}")
    assert found == [], "say why with trouble.why(e) or code_words(code); the code itself goes in a field of its own"


# ------------------------------------------------------------ the words

@pytest.mark.parametrize("code", sorted({*TR.S3_TROUBLE, *TR.ALIASES, *KIT_TROUBLE, UNHEARD, "", "Unknown"}))
def test_every_code_has_words_with_a_step(code):
    words = TR.code_words(code)
    assert R.has_step(words) and words.endswith(".") and "\n" not in words
    assert not (code and re.search(rf"\b{re.escape(code)}\b", words)) or code in ("no answer",), words


@pytest.mark.parametrize("name", sorted({*KIT_SIGN_IN, *KIT_TROUBLE, *TR.S3_TROUBLE, "SomethingOdd"}))
def test_every_error_by_its_name_has_words_with_a_step(name):
    """botocore's own errors (no sign-in, no network) come as Python errors, not as codes."""
    e = type(name, (Exception,), {})("a made-up refusal")
    assert R.has_step(TR.why(e)) and not RAW.search(TR.why(e)), TR.why(e)


def test_the_persons_own_sign_in_is_not_called_the_tools_role():
    for said in (TR.own_why(SampleError("AccessDenied", "x")), TR.own_code_words("AccessDenied")):
        assert said == TR.OWN_REFUSED and "role" not in said and R.has_step(said)
    assert TR.own_why(SampleError("SlowDown", "x")) == TR.own_code_words("SlowDown") == TR.code_words("SlowDown")


def test_a_reason_nobody_knows_says_where_to_look():
    assert TR.why(SampleError(UNHEARD, "x")) == TR.code_words(UNHEARD) == TR.UNKNOWN
    assert "CloudTrail" in TR.UNKNOWN and TR.trouble_words(UNHEARD) is None


@pytest.mark.parametrize("code, words", [("AccessDenied", "your sign-in may not use it"), (UNHEARD, "CloudTrail"),
                                         ("Throttling", "busy"), ("ExpiredToken", "run out")])
def test_a_refused_role_switch_names_no_code(code, words):
    e = RoleSwitchFailed("arn:aws:iam::111122223333:role/tidewater-buckets", SampleError(code, "made-up refusal"))
    assert words in str(e) and not RAW.search(str(e)) and R.has_step(str(e))
    assert TR.words(e) == str(e) and e.response["Error"]["Code"] == "RoleSwitchFailed"


# ------------------------------------------------------------ the command line, text and --json

ASKS = {**{n: a for n, a in COMMANDS.items() if "--sample" not in a and n not in ("serve", "install", "openapi")},
        "new-online": ["new", *NEW], "setup-online": ["setup"], "accounts-refresh": ["accounts", "--refresh"],
        "check-fix": ["check", "--fix-plan"], "tables-new": ["tables", "new", "web-lake", "--owner", "web", "--environment", "dev",
                                                              "--sensitivity", "internal"],
        "change-apply": ["change", B, "--retention", "30", "--apply"], "delete-typed": ["delete", B, "--confirm", "nope"]}


@pytest.mark.parametrize("name", sorted(ASKS))
def test_every_call_of_every_command_refused_in_turn(name, places):  # noqa: F811
    def line():
        return argv_for(name, places) if name in COMMANDS else ASKS[name]
    aws = Walk(places.sample.aws)
    code, out, err = run([*line(), "--json"], aws)
    assert raw(json.loads(out)) == [] and unexplained(json.loads(out)) == []
    wrong = []
    for call in list(aws.seen):
        for answer in CODES:
            for more in (["--json"], []):
                argv = [*line(), *more]
                aws.fail = (call, answer)
                code, out, err = run(argv, aws)
                aws.fail = None
                if more:
                    doc = json.loads(out)
                    bad = raw(doc) + unexplained(doc)
                else:
                    bad = [t for t in (out + err).splitlines() if RAW.search(t)]
                    bad += [t for t in err.splitlines() if t.startswith(("Refused: ", "Error (")) and not R.has_step(t)]
                wrong += [(argv[0], *call, answer, t) for t in bad]
    assert wrong == []


FILE_LINES = [["files", B], ["files", B, "--versions"], ["files", B, "--object-lock"], ["uploads", B], ["old-versions", B], ["versions", B, "KEY"],
              ["get", B, "KEY", "@T/dl"], ["put", B, "@T/up.txt"], ["link", B, "KEY"], ["rm", B, "KEY", "--confirm", "KEY"],
              ["class", B, "KEY", "GLACIER", "--apply"], ["rm", B, "FOLDER", "--folder", "--confirm", "FOLDER"]]


@pytest.mark.parametrize("line", FILE_LINES, ids=lambda a: " ".join(a[:1] + a[2:])[:30])
def test_every_call_of_every_file_command_refused_in_turn(line, places, monkeypatch):  # noqa: F811
    """The files commands, on a person's own (made-up) sign-in."""
    listed = json.loads(run(["files", B, "--sample", "--json"])[1])
    folder = listed["folders"][0]["key"]
    inside = json.loads(run(["files", B, folder, "--sample", "--json"])[1])
    key = next(f["key"] for f in [*listed["files"], *inside["files"]])
    argv = [a.replace("@T", str(places.tmp)).replace("KEY", key).replace("FOLDER", folder) for a in line]

    def files():
        made_up, _ = cli._own_files(cli._parser().parse_args(["files", B]), places.sample.settings, None, True)
        return made_up

    class Refusing:
        def __init__(self, real, seen, fail):
            self.real, self.seen, self.fail = real, seen, fail

        def __getattr__(self, name):
            fn = getattr(self.real, name)
            if not callable(fn):
                return fn

            def call(*a, **k):
                self.seen.add(name)
                if name == self.fail[0]:
                    raise SampleError(self.fail[1], "made-up refusal")
                return fn(*a, **k)
            return call

    def once(more, seen, fail=("", "")):
        person = files()
        real = person.client
        monkeypatch.setattr(person, "client", lambda service, region: Refusing(real(service, region), seen, fail))
        (places.tmp / "dl").unlink(missing_ok=True)
        return run([*argv, *more], None, person)
    seen: set[str] = set()
    once(["--json"], seen)
    assert seen
    wrong = []
    for call in sorted(seen):
        for answer in CODES:
            code, out, err = once(["--json"], set(), (call, answer))
            doc = json.loads(out)
            wrong += [(call, answer, t) for t in raw(doc) + unexplained(doc)]
            code, out, err = once([], set(), (call, answer))
            wrong += [(call, answer, t) for t in (out + err).splitlines() if RAW.search(t)]
    assert wrong == []


# ------------------------------------------------------------ every kind of plan, made and stopped

@pytest.mark.parametrize("case", sorted(ALL))
def test_every_call_of_every_apply_refused_in_turn(made, case, tmp_path):  # noqa: F811
    """Each call by both doors, the command line (apply FILE, as --json and as text) and the service, a code each."""
    sm, aws, tool, doc = ready(made, case, "probe")
    watch = Walk(sm.aws)
    argv = ["apply", str(save(tmp_path, doc)), "--confirm", doc["bucket"]]
    run([*argv, "--json"], watch)
    assert watch.seen
    wrong = []
    for i, call in enumerate(watch.seen):
        for n, answer in enumerate(CODES):
            sm, aws, tool, doc = ready(made, case, f"{i}-{n}")
            if (i + n) % 2:
                tool.aws = refusing = Walk(sm.aws)      # the service applies only a plan it showed: the same one
                refusing.fail = (call, answer)
                status, said = _service(tool, sm.settings).handle(
                    "POST", "/v1/apply", {"content-type": "application/json"},
                    json.dumps({"plan": doc, "confirm": doc["bucket"]}).encode())
                assert status != 422 or "shown" not in said["message"], said
                wrong += [(*call, answer, t) for t in raw(said) + unexplained(said)]
                continue
            refusing = Walk(sm.aws)
            refusing.fail = (call, answer)
            argv = ["apply", str(save(tmp_path, doc, f"{i}-{n}.json")), "--confirm", doc["bucket"]]
            if i % 4 < 2:
                said = json.loads(run([*argv, "--json"], refusing)[1])
                wrong += [(*call, answer, t) for t in raw(said) + unexplained(said)]
            else:
                _, out, err = run(argv, refusing)
                wrong += [(*call, answer, t) for t in (out + err).splitlines() if RAW.search(t)]
    assert wrong == []


# ------------------------------------------------------------ the console

def _service(tool, settings):
    return S3Service(tool, open=True, tool_id=settings.plugin_id, openapi_doc=openapi_doc())


ADDRESSES = [*(f"/v1/pages/{k}" for k in PAGE_KEYS), "/v1/pages/overview/charts", f"/v1/pages/buckets/{CHEN}",
             *(f"/v1/pages/buckets/{CHEN}/{p}" for p in BUCKET_PAGE_PARTS), "/v1/status", "/v1/needs", "/v1/settings",
             *(f"/v1/forms/{k}" for k in FORM_KEYS), *(f"/v1/forms/{k}?bucket={CHEN}" for k in FORM_KEYS)]


@pytest.mark.parametrize("address", ADDRESSES)
def test_every_call_of_every_page_and_form_refused_in_turn(made, address):  # noqa: F811
    path, _, query = address.partition("?")

    def ask(name, fail=None):
        sm, _aws, _tool = made(name)
        aws = Walk(sm.aws)
        aws.sample = False        # the branches a live account takes
        aws.fail = fail
        tool = BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp())
        tool.sync_stats = True
        status, doc = _service(tool, sm.settings).handle("GET", path + (f"?{query}" if query else ""), {}, b"")
        return aws, status, doc
    aws, status, doc = ask("probe")
    wrong = [("", "", t) for t in raw(doc)]
    for i, call in enumerate(aws.seen):
        for n, answer in enumerate(CODES):
            _, status, doc = ask(f"{i}-{n}", (call, answer))
            wrong += [(*call, answer, t) for t in raw(doc)]
            if status >= 400 and not R.has_step(doc["message"]):
                wrong.append((*call, answer, doc["message"]))
    assert wrong == []


@pytest.mark.parametrize("case", sorted(ALL))
def test_every_call_of_every_console_plan_refused_in_turn(made, case):  # noqa: F811
    setup, body = ALL[case]

    def ask(name, fail=None):
        sm, _aws, tool = made(name)
        if setup:
            setup(tool)
        aws = Walk(sm.aws)
        aws.fail = fail
        svc = _service(BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp()), sm.settings)
        return aws, *svc.handle("POST", "/v1/plan", {"content-type": "application/json"},
                                json.dumps({"type": "s3_bucket", **body}).encode())
    aws, status, doc = ask("probe")
    assert status == 200, doc
    wrong = []
    for i, call in enumerate(aws.seen):
        for n, answer in enumerate(CODES):
            _, status, doc = ask(f"{i}-{n}", (call, answer))
            wrong += [(*call, answer, t) for t in raw(doc)]
            if status >= 400:
                wrong += [(*call, answer, t) for t in [doc["message"], *(doc.get("problems") or {}).values()] if not R.has_step(t)]
    assert wrong == []


@pytest.mark.parametrize("answer", CODES)
@pytest.mark.parametrize("call", ["list_buckets", "get_bucket_tagging", "get_bucket_encryption", "get_bucket_location"])
def test_pages_after_a_check_that_could_not_read(made, call, answer):  # noqa: F811
    """What a refused check leaves behind is words on every page, and codes only in --json's own fields."""
    sm, _aws, _tool = made()
    aws = Walk(sm.aws)
    aws.fail = (("s3", call), answer)
    code, out, err = run(["check", "--save", "--json"], aws)
    doc = json.loads(out)
    assert raw(doc) == [] and unexplained(doc) == []
    code, out, err = run(["check"], aws)
    assert not RAW.search(out + err), out + err
    aws.fail = None
    svc = _service(BucketsTool(sm.settings, aws, sm.state, clock=lambda: NOW.timestamp()), sm.settings)
    for address in ADDRESSES:
        path, _, query = address.partition("?")
        _, doc = svc.handle("GET", path + (f"?{query}" if query else ""), {}, b"")
        assert raw(doc) == [], address
