"""How it works: the nightly check's steps on the console's agent page, held to what the check really does
(the page was empty once, and no test saw it). The shape is the console's own (its
docs/console-plugins.md, "Home and agent pages"): the manifest's agent names a /v1/pages/ address, and that summary
page carries how: {steps: [{title, line?}], never?: [text]}. Offline: the sample's made-up account in memory."""

from __future__ import annotations

import argparse
import ast
import json
import re
from datetime import datetime
from pathlib import Path

import pytest
import schema_check as SC
from tidewater_toolkit import serve

from tidewater_s3 import as_found as AS_FOUND
from tidewater_s3 import cli
from tidewater_s3 import how as HOW
from tidewater_s3 import nightly as N
from tidewater_s3.page_words import as_set_up
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.state import State, all_as_recipe, check_line, iso
from tidewater_s3.web import CHECK_PAGE, BucketsTool, openapi_doc

SRC = Path(__file__).resolve().parents[1] / "src" / "tidewater_s3"
WRITES = re.compile(r"^(put|delete|create|update|restore|copy|upload|abort|tag|untag|start|stop|send|publish)_")


@pytest.fixture
def sample(tmp_path):
    sm = Sample(Settings(), folder=tmp_path / "state")
    yield sm
    sm.close()


def tool_of(sample) -> BucketsTool:
    return BucketsTool(sample.settings, sample.aws, sample.state)


def get(tool, path):
    service = serve.Service(tool, open=True, tool_id=tool.s.plugin_id, openapi_doc=openapi_doc())
    status, doc = service.handle("GET", path, {}, b"")
    assert status == 200, (path, doc)
    return json.loads(json.dumps(doc))


class Recorded:
    """The made-up account, with every call to it noted."""

    def __init__(self, inner) -> None:
        self.inner, self.calls = inner, []

    def account_id(self):
        return self.inner.account_id()

    def s3(self, region):
        return self.client("s3", region)

    def client(self, service, region):
        inner, calls = self.inner.client(service, region), self.calls

        class Client:
            def __getattr__(self, name):
                calls.append((service, name))
                return getattr(inner, name)
        return Client()


# ------------------------------------------------------------ the shape the console reads

def test_every_agent_names_a_page_with_its_steps_and_what_it_never_does(sample):
    tool = tool_of(sample)
    manifest = get(tool, "/v1/plugin.json")
    assert serve.check_manifest(manifest) == [] and manifest["agents"]
    rows = {a["key"] for a in get(tool, "/v1/agents")["agents"]}
    for agent in manifest["agents"]:
        assert agent["key"] in rows and agent["page"].startswith("/v1/pages/")
        page = get(tool, agent["page"])
        assert SC.against(page, SC.service_schema("GET", agent["page"])) == []
        assert page["kind"] == "summary"                      # the console takes a summary page only
        how = page["how"]
        assert set(how) == {"steps", "never"} and len(how["steps"]) >= 4 and len(how["never"]) >= 3
        for step in how["steps"]:
            assert set(step) == {"title", "line"} and step["title"].strip() and step["line"].strip().endswith(".")
        assert all(isinstance(n, str) and n.endswith(".") for n in how["never"])
        assert len({s["title"] for s in how["steps"]}) == len(how["steps"]) and len(set(how["never"])) == len(how["never"])


def test_the_words_are_plain(sample):
    how = get(tool_of(sample), f"/v1/pages/{CHECK_PAGE}")["how"]
    for service in (True, False):
        text = json.dumps([how, HOW.check_how("02:30", service)])
        assert not re.search(r"approv", text, re.I)           # the open code says "agree" or "confirm"
        assert not re.search(r"\b(drift|idempoten|reconcil|ManagedBy|boto|API)\b", text)
        assert not re.search(r"arn:|\d{12}", text)


def test_the_sample_says_it_is_example_data(sample):
    page = get(tool_of(sample), f"/v1/pages/{CHECK_PAGE}")
    assert page["example"] is True and "example data" in page["how"]["steps"][0]["line"]


# ------------------------------------------------------------ when it runs

def test_the_first_step_follows_the_check_time_and_who_runs_it(tmp_path):
    tool = BucketsTool(Settings(state_dir=str(tmp_path), check_time="04:15"), None, State(tmp_path))
    first = tool.page(CHECK_PAGE, {}, serve.LOCAL_PERSON)["how"]["steps"][0]
    assert first == {"title": "It runs every night at 04:15, once its timer is installed.",     # a source install: its timer
                     "line": "The command tw-s3 schedule writes the timer. You can also run a check yourself with "
                             "tw-s3 check --save."}
    tool.setup = argparse.Namespace(ready=lambda: True, manifest=lambda: [])                     # the packaged service
    tool.nightly = N.Nightly(tool, lambda settings, aws: True)
    first = tool.page(CHECK_PAGE, {}, serve.LOCAL_PERSON)["how"]["steps"][0]
    assert first == {"title": "It runs every night at 04:15.",
                     "line": "You can change the time in Settings. If the computer is off at that time, the check runs "
                             "when it is back on."}
    assert "02:30" not in json.dumps(tool.page(CHECK_PAGE, {}, serve.LOCAL_PERSON)["how"])       # never a fixed time


def test_the_time_is_a_setting_of_the_settings_page():
    """ "You can change the time in Settings": the Nightly check section has the field."""
    from tidewater_s3 import console_settings as CS
    section = next(s for s in CS.sections(Settings()) if s.key == "check")
    assert [f.key for f in section.fields][0] == "check_time"


def test_a_night_the_computer_was_off_is_made_up_for_when_it_is_back_on(tmp_path):
    """ "If the computer is off at that time, the check runs when it is back on": the service's own clock look."""
    state = State(tmp_path)
    tool = BucketsTool(Settings(state_dir=str(tmp_path), check_time="04:15"), None, state)
    tool.setup = argparse.Namespace(ready=lambda: True, manifest=lambda: [])
    ran = []
    nightly = N.Nightly(tool, lambda settings, aws: ran.append(1) or True)
    day = datetime(2026, 12, 20, 12, 0).timestamp()
    state.clock = tool.clock = lambda: day                    # a check at noon
    state.save_check({"buckets": [], "errors": [], "managed": 0, "unmanaged_skipped": 0, "clean": True})
    tool.clock = lambda: day + 10 * 3600                      # 22:00 the same day: not due
    assert nightly.look() is False
    tool.clock = lambda: day + 21 * 3600                      # 09:00 the next day, off since the evening: due at once
    assert nightly.look() is True and ran == [1]


def test_before_the_first_check_the_page_has_its_steps_and_no_figures(tmp_path):
    tool = BucketsTool(Settings(state_dir=str(tmp_path)), None, State(tmp_path))
    page = tool.page(CHECK_PAGE, {}, serve.LOCAL_PERSON)
    assert page["cards"] == [] and "runs" not in page and page["how"]["steps"] and "No check has run yet" in page["line"]
    assert SC.against(json.loads(json.dumps(page)), "pages/check.json") == []


# ------------------------------------------------------------ what it does, and never does

def test_a_whole_check_only_reads_aws_and_leaves_every_bucket_as_it_was(sample):
    """ "Nothing is written to AWS", "Changes, repairs or deletes a bucket": the check the service runs, recorded."""
    how = HOW.check_how("02:30", True)
    assert HOW.NEVER_CHANGES in how["never"] and "Nothing is written to AWS." in how["steps"][4]["line"]
    before = json.dumps(sample.aws.world.buckets, sort_keys=True, default=str)
    aws = Recorded(sample.aws)
    assert cli._kept_check(argparse.Namespace(settings=None))(sample.settings, aws) is True
    assert len(aws.calls) > 50
    assert [c for c in aws.calls if not c[1].startswith(HOW.READ_CALLS)] == []
    assert json.dumps(sample.aws.world.buckets, sort_keys=True, default=str) == before


def test_the_check_reads_settings_and_never_a_file_in_a_managed_bucket(sample):
    """ "Settings only, never the files in the bucket", "Opens, copies or deletes the files in your buckets"."""
    assert HOW.NEVER_FILES in HOW.check_how("02:30", True)["never"]
    aws = Recorded(sample.aws)
    assert cli._kept_check(argparse.Namespace(settings=None))(sample.settings, aws) is True
    names = {name for _, name in aws.calls}
    assert not names & {"get_object", "head_object", "copy_object", "delete_object", "delete_objects", "put_object",
                        "list_objects", "list_objects_v2", "select_object_content"}
    assert {"list_buckets", "get_bucket_tagging", "get_bucket_encryption", "get_bucket_versioning",
            "get_public_access_block", "get_bucket_policy", "get_bucket_lifecycle_configuration",
            "get_bucket_logging"} <= names                 # the settings the third step names


def test_the_files_it_does_read_are_the_ones_aws_writes_and_the_page_says_so():
    """The honest exception to "never opens your own files": after the check, the access logs (only under s3/ of a log
    bucket), and during it the manifest of an inventory report (never the lists of file names). Both are said."""
    from tidewater_s3 import forgotten as F
    from tidewater_s3 import inventory_health as IH
    source = (SRC / "cli.py").read_text()
    assert "FORGOTTEN.run_pass(state, settings, aws" in source and "reports=_reports(aws, state)" in source

    class Bucket:
        asked: list = []

        def get_object(self, **kw):
            self.asked.append(kw["Key"])
            return {"Body": argparse.Namespace(read=lambda: b"")}
    logs = F.LogReader(Bucket(), "logs")
    assert logs.get(F.LOG_ROOT + "a/2026-12-20-00-00-00-AAAA") == b"" and Bucket.asked
    with pytest.raises(PermissionError):
        logs.get("photos/cat.jpg")
    reports = IH.InventoryReader(Bucket(), "logs", "inventory/a/tw-s3-inventory/")
    reports.get("inventory/a/tw-s3-inventory/2026-12-18T01-00Z/manifest.json")
    with pytest.raises(PermissionError):
        reports.get("inventory/a/tw-s3-inventory/data/list.csv.gz")
    on, off = HOW.check_how("02:30", True), HOW.check_how("02:30", True, access_logs=False)
    assert on["steps"][2] == {
        "title": "It reads each bucket's settings.",
        "line": "It never opens your own files. It does read the access logs that AWS writes, to count reads and "
                "writes, and it checks that AWS's file-list reports arrive."}
    assert on["never"][1] == "Open your own files. It reads only the access logs and report summaries that AWS writes."
    # reading the access logs turned off in Settings: they are not read (forgotten.run_pass), and not claimed
    assert F.run_pass(None, Settings(access_log_reads=False), argparse.Namespace(log_reader=None), None) is None
    assert off["steps"][2]["line"] == "It never opens your own files. It does check that AWS's file-list reports arrive."
    assert off["never"][1] == "Open your own files. It reads only the report summaries that AWS writes."
    assert "access log" not in json.dumps(off)


def test_it_reads_the_record_of_changes_after_the_check():
    """ "It also reads AWS's record of changes (CloudTrail)": one read call, after the check is kept."""
    assert "outside.refresh(state, aws" in (SRC / "cli.py").read_text()
    calls = re.findall(r"client\.(\w+)\(", (SRC / "outside.py").read_text())
    assert calls == ["lookup_events"] and calls[0].startswith(HOW.READ_CALLS)
    assert HOW.check_how("02:30", True)["steps"][3] == {
        "title": "It looks for differences.",
        "line": "It compares each setting with what you chose for the bucket and with your Settings today. It also "
                "reads AWS's record of changes (CloudTrail) to find changes made outside Tidewater."}


def test_the_whole_text_six_short_steps_and_a_short_never_list():
    how = HOW.check_how("02:30", True)
    assert [s["title"] for s in how["steps"]] == [
        "It runs every night at 02:30.", "It finds your buckets.", "It reads each bucket's settings.",
        "It looks for differences.", "It saves the results on the computer that runs Tidewater.",
        "It tells you when a bucket no longer matches your rules."]
    assert how["steps"][4]["line"] == "Nothing is written to AWS. You can see the latest checks under Activity."
    assert how["never"] == ["Change or delete a bucket, or any setting in AWS.",
                            "Open your own files. It reads only the access logs and report summaries that AWS writes.",
                            "Turn on anything that costs money."]
    for service, sample in ((True, False), (False, False), (True, True)):
        for step in HOW.check_how("04:15", service, sample)["steps"]:
            assert step["title"].count(".") == 1 and step["title"].endswith(".")           # one sentence
            sentences = [s for s in re.split(r"(?<=\.) ", step["line"]) if s]
            assert 1 <= len(sentences) <= 2 and all(len(s.split()) <= 24 for s in sentences), step
            assert not re.search(r"recipe|drift|managed", json.dumps(step), re.I)


def test_the_check_module_has_no_call_that_writes():
    """The code path itself: check.py names no AWS call that makes, changes or deletes."""
    tree = ast.parse((SRC / "check.py").read_text())
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert {"get_bucket_tagging", "get_bucket_location"} <= called
    assert [name for name in sorted(called) if WRITES.match(name)] == []


def test_a_bucket_not_managed_is_read_for_its_tags_and_left_out(sample):
    assert HOW.check_how("02:30", True)["steps"][1] == {
        "title": "It finds your buckets.",
        "line": "It checks only the buckets you made or adopted with Tidewater. It skips all others."}
    assert cli._kept_check(argparse.Namespace(settings=None))(sample.settings, sample.aws) is True
    result = sample.state.last_check()["result"]
    listed = {b["Name"] for b in sample.aws.s3("us-east-1").list_buckets()["Buckets"]}
    assert result["unmanaged_skipped"] > 0 and listed - {b["bucket"] for b in result["buckets"]}


def test_a_bucket_that_differs_becomes_a_question_and_nothing_is_repaired(sample):
    """ "It tells you ... You see the fix first. Nothing is fixed until you say yes": the Needs you item and its choices."""
    assert HOW.check_how("02:30", True)["steps"][-1] == {
        "title": "It tells you when a bucket no longer matches your rules.",
        "line": "You see the fix first. Nothing is fixed until you say yes."}
    assert cli._kept_check(argparse.Namespace(settings=None))(sample.settings, sample.aws) is True
    differing = [b["bucket"] for b in sample.state.last_check()["result"]["buckets"] if b["status"] == "differs"]
    assert differing
    tool = tool_of(sample)
    items = {i["id"]: i for i in get(tool, "/v1/needs")["items"]}
    for name in differing:
        item = items[f"differs:{name}"]
        labels = [c["label"] for c in item["choices"]]
        assert labels == ["See the repair plan", "Not now"]       # "You see the fix first"
        assert "Nothing changes until you confirm" in item["undo"]                # "until you say yes"
    # a second check finds the same differences: the first one repaired nothing
    assert cli._kept_check(argparse.Namespace(settings=None))(sample.settings, sample.aws) is True
    assert [b["bucket"] for b in sample.state.last_check()["result"]["buckets"] if b["status"] == "differs"] == differing


def test_the_result_is_kept_on_this_computer_and_listed_as_a_run(sample):
    assert cli._kept_check(argparse.Namespace(settings=None))(sample.settings, sample.aws) is True
    page = get(tool_of(sample), f"/v1/pages/{CHECK_PAGE}")
    assert (sample.folder / "last-check.json").is_file()
    assert page["runs"][0]["title"] == "Check" and page["runs"][0]["tone"] == "attention"
    assert page["runs"] == sorted(page["runs"], key=lambda r: r["at"], reverse=True)
    assert [c["label"] for c in page["cards"]] == ["Buckets checked", "No longer matches your rules", "Could not check"]
    assert page["cards"][1]["value"] == 1 and page["cards"][1]["tone"] == "attention"


# ------------------------------------------------------------ the summary line, in plain words

def entry(name: str, status: str = "ok") -> dict:
    return {"bucket": name, "region": "us-east-1", "status": status, "message": "", "differences": []}


def line_for(tmp_path, *buckets) -> tuple[str, str]:
    state = State(tmp_path)
    state.save_check({"buckets": list(buckets), "errors": [], "managed": len(buckets), "unmanaged_skipped": 0,
                      "clean": all(b["status"] == "ok" for b in buckets)})
    tool = BucketsTool(Settings(state_dir=str(tmp_path)), None, state)
    row = tool.agents()[0]
    assert row["line"] == tool.status()["line"] == tool.page(CHECK_PAGE, {}, serve.LOCAL_PERSON)["line"]
    return row["tone"], row["line"]


@pytest.mark.parametrize("buckets, tone, line", [
    ((), "ok", "No buckets to check yet."),
    (("a",), "ok", "1 bucket checked, as set up."),
    (("a", "b", "c"), "ok", "3 buckets checked, all as set up."),
    (("a:differs",), "attention", "1 bucket checked, it no longer matches your rules."),
    (("a", "b:differs", "c"), "attention", "3 buckets checked, 1 no longer matches your rules."),
    (("a:differs", "b:differs", "c"), "attention", "3 buckets checked, 2 no longer match your rules."),
    (("a", "b:missing"), "attention", "1 bucket gone."),
])
def test_the_summary_line_for_none_one_many_and_buckets_that_differ(tmp_path, buckets, tone, line):
    made = [entry(*b.split(":")) for b in buckets]
    assert line_for(tmp_path, *made) == (tone, line)
    assert "recipe" not in line


CHECKED, LATER = 1_800_000_000.0, 1_800_003_600.0       # the check, and an hour after it


def after_check(tmp_path, *checked) -> tuple[State, BucketsTool]:
    """A check that found these buckets, and the tool an hour later."""
    now = [CHECKED]
    state = State(tmp_path, clock=lambda: now[0])
    state.save_check({"buckets": list(checked), "errors": [], "managed": len(checked), "unmanaged_skipped": 1, "clean": True})
    now[0] = LATER
    tool = BucketsTool(Settings(state_dir=str(tmp_path)), None, state)
    tool.clock = state.clock
    return state, tool


def rows(tool) -> dict[str, dict]:
    return {c["label"]: c for c in tool._health_checks()}


def test_a_bucket_added_after_the_check_does_not_count_under_its_time(tmp_path):
    state, tool = after_check(tmp_path)
    state.refresh("new", {**entry("new"), "read_at": iso(LATER)}, others=-1)
    assert {(c["line"], c["at"]) for c in rows(tool).values()} == {("1 bucket checked, as set up", iso(LATER))}
    row, page = tool.agents()[0], tool.page(CHECK_PAGE, {}, serve.LOCAL_PERSON)
    assert (row["last_run"], row["count"]["value"], row["line"]) == (iso(CHECKED), 0, "No buckets to check yet.")
    assert page["cards"][0]["value"] == 0 and page["line"] == row["line"]
    assert not [e for e in tool._bucket_history("new", state.last_check(), state.entry("new")) if e["what"].startswith("Nightly check")]


def test_rows_over_several_buckets_have_the_oldest_time(tmp_path):
    state, tool = after_check(tmp_path, entry("old"))
    state.refresh("new", {**entry("new"), "read_at": iso(LATER)}, others=-1)
    assert {(c["line"], c["at"]) for c in rows(tool).values()} == {("2 buckets checked, all as set up", iso(CHECKED))}
    assert tool.agents()[0]["count"]["value"] == 1


def test_the_next_check_counts_the_added_bucket(tmp_path):
    state, tool = after_check(tmp_path)
    state.refresh("new", {**entry("new"), "read_at": iso(LATER)}, others=-1)
    state.save_check({"buckets": [entry("new")], "errors": [], "managed": 1, "unmanaged_skipped": 0, "clean": True})
    row = tool.agents()[0]
    assert (row["last_run"], row["count"]["value"], row["line"]) == (iso(LATER), 1, "1 bucket checked, as set up.")


def test_a_bucket_taken_over_with_its_own_settings_is_not_called_as_set_up(tmp_path):
    """Three settings are as they were found: nobody kept which, so no row may call them right."""
    state, tool = after_check(tmp_path, {**entry("theirs"), "as_found": 3})
    assert {(c["line"], c["tone"]) for c in rows(tool).values()} == {(AS_FOUND.STATUS, "idle")}
    assert tool.status()["line"] == "1 bucket checked, nothing wrong found."
    state.refresh("theirs", {**entry("theirs", "differs"), "as_found": 2, "read_at": iso(LATER),
                             "differences": [{"setting": "logging", "expected": "on", "found": "off"}]})
    found = rows(tool)
    assert found["Access log"]["tone"] == "attention" and found["Tags"]["tone"] == "idle"


def test_needs_you_and_settings_say_it_in_the_same_words(sample):
    """Needs you and Settings name a bucket that differs as this page does, with no word about a recipe it follows."""
    tool = tool_of(sample)
    titles = [i["title"] for i in tool.needs(serve.LOCAL_PERSON, "local") if i["id"].startswith("differs:")]
    assert titles and all(re.fullmatch(r"Bucket \S+(: its files are not copied| no longer matches your rules)", t) for t in titles)
    lines = {s["key"]: s["line"] for s in tool.manifest()["settings"]["sections"]}
    assert lines["check"] == "Every night it looks for buckets that are not as they were set up."
    assert lines["recipe"] == "What every bucket made or adopted with Tidewater gets, and the choices the forms offer."


def test_overview_tabs_and_bucket_pages_say_it_in_the_same_words(sample):
    """The Overview, the bucket tabs and every bucket's page say as set up or not, and never match or differ from the recipe."""
    old = re.compile(r"(match|differs?|as|not in|not as) (from )?the recipe|the recipe says", re.I)
    tool = tool_of(sample)
    names = [b["bucket"] for b in tool._last()[0]["result"]["buckets"]]
    pages = {p: json.dumps(tool.page(p, {}, serve.LOCAL_PERSON)) for p in
             ["overview", "buckets", "regions", "tables", *(f"buckets/{n}" for n in names)]}
    assert {p: old.search(text)[0] for p, text in pages.items() if old.search(text)} == {}
    assert "1 of 10 buckets differs" in pages["overview"] and "No longer matches your rules" in pages["buckets"]
    assert any("no longer matches your rules" in pages[f"buckets/{n}"] for n in names)


def test_the_check_s_kept_sentences_read_as_set_up_on_a_page():
    assert [as_set_up(t) for t in ("As the recipe says. S3 Express One Zone.", "1 setting differs from the recipe.",
                                   "3 settings differ from the recipe.", "Express settings differ")] == [
        "As set up. S3 Express One Zone.", "1 setting no longer matches your rules.", "3 settings no longer match your rules.",
        "Express settings differ"]


def test_the_words_a_check_leaves_in_activity():
    assert [all_as_recipe(n) for n in (0, 1, 2)] == ["No buckets to check yet", "1 bucket checked, as set up",
                                                     "2 buckets checked, all as set up"]
    lines = [check_line({"buckets": [entry(f"b{i}") for i in range(n)], "managed": n, "errors": []}) for n in (0, 1, 2)]
    assert lines == [("Check: no buckets to check yet", "ok"), ("Check: 1 bucket, as set up", "ok"),
                     ("Check: 2 buckets, all as set up", "ok")]
