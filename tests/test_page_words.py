"""Plain words on every S3 page, card and form.

Over everything the sample reaches, as the console asks for it: each AWS term explained on the page that uses it, no
empty, None or code-like value (GLACIER_IR, landing=30), every button starting with what it does, every link with a
line saying where it goes, and no number without its unit. tests/test_a11y_words.py covers times, names and colours.
Made-up data only; boto3 and the network fail the tests."""

from __future__ import annotations

import copy
import re

import pytest
import tidewater_s3.sample as SM
from tidewater_s3 import choose as CHOOSE
from tidewater_s3 import page_words as PW
from tidewater_s3.access import access_doc
from tidewater_s3.settings import Settings

from test_a11y_words import dicts, pages, world  # noqa: F401 - the same crawl of the sample, as fixtures
from test_edge_hardening import no_aws, walk, world as edge_world  # noqa: F401

# How a button may start: what pressing it does. "Plan it" and "Repair plan" are the Overview mockup's words;
# "Continue" is every form's button since 2026-12-23 (was "Show the plan").
VERBS = {"Add", "Give", "Change", "Continue", "Delete", "Empty", "Make", "New", "Plan", "Remove", "Repair", "Review", "See", "Set", "Show",
         "Stop", "Turn", "Use", "Not"}
CODE = re.compile(r"\b(STANDARD_IA|ONEZONE_IA|INTELLIGENT_TIERING|GLACIER_IR|DEEP_ARCHIVE|GLACIER|STANDARD)\b")
EMPTY = re.compile(r"^\s*$|^(None|none yet|null|nan|undefined|\?|-|—|\{\}|\[\])$|\bNone\b|\bnull\b|\bnan\b|\? days")
BARE = re.compile(r"^[+-]?[\d.,]+$")
UNIT_IN_LABEL = re.compile(r"\(.*(days|GB|hours|minutes|%).*\)")


def docs(pages, *kinds):
    for url, got in pages.items():
        if url != "/v1/plugin.json" and isinstance(got["doc"], dict) and got["doc"].get("kind") in kinds:
            yield url, got["doc"]


def prose(doc):
    """The words of a page or form a person reads, without the boxes to copy from."""
    out = [doc.get("title"), doc.get("line")]
    for f in [*(doc.get("facts") or []), *(doc.get("fields") or [])]:
        if f.get("kind") == "hidden":
            continue
        out += [f.get(k) for k in ("label", "help", "details", "group_line")]
        out += [] if f.get("copy") else [f.get("value")]
        out += [c.get(k) if isinstance(c, dict) else c for c in f.get("choices") or [] for k in ("label", "line")]
    return " ".join(t for t in out if isinstance(t, str))


def test_each_aws_term_is_explained_on_the_page_that_uses_it(pages):  # noqa: F811
    bad, used = [], set()
    for url, doc in docs(pages, "detail", "form", "list"):
        text = prose(doc)
        for term, hint, said in PW.COMPILED:
            if term.search(text):
                used.add(hint)
                if not said.search(text):
                    bad.append((url, term.pattern))
    assert bad == [], "\n".join(map(str, bad))
    assert len(used) >= 15, used        # the check looks at something


def test_every_hint_explains_its_own_term_in_words():
    for term, hint, said in PW.COMPILED:
        assert term.search(hint) and said.search(hint), hint
        assert len(hint.split()) >= 6 and "\n" not in hint and not hint.endswith("."), hint


def test_no_fact_is_empty_or_none(pages):  # noqa: F811
    bad = [(url, f) for url, doc in docs(pages, "detail") for f in doc.get("facts") or []
           if f.get("value") is None or EMPTY.search(str(f["value"])) or EMPTY.search(str(f.get("label") or ""))
           or f.get("details") == ""]
    assert bad == [], "\n".join(map(str, bad))


def test_no_card_or_row_says_none(pages):  # noqa: F811
    bad = []
    for url, got in pages.items():
        if url in ("/v1/plugin.json", "/v1/settings") or url.startswith("/v1/forms/"):
            continue
        for path, d in dicts(got["doc"]):
            if path.endswith(".paged.search"):
                continue        # what was searched for: "" until somebody types
            for k in ("value", "title", "label", "line", "status", "figure", "display", "text"):
                if k in d and isinstance(d[k], (str, type(None))) and not d.get("copy") and EMPTY.search(str(d[k] or "")):
                    bad.append((url, path, k, d[k]))
    assert bad == [], "\n".join(map(str, bad))


def test_storage_classes_and_folders_are_words_not_codes(pages):  # noqa: F811
    bad = []
    for url, doc in docs(pages, "detail", "list", "form"):
        for f in [*(doc.get("facts") or []), *(doc.get("fields") or [])]:
            if f.get("copy"):
                continue
            shown = [f.get("label"), f.get("value"), *(c.get("label") if isinstance(c, dict) else c for c in f.get("choices") or [])]
            bad += [(url, t) for t in shown if isinstance(t, str) and (CODE.search(t) or re.search(r"\w=\d", t))]
    assert bad == [], "\n".join(map(str, bad))


def test_every_button_starts_with_what_it_does(pages):  # noqa: F811
    bad, seen = [], set()
    for url, got in pages.items():
        for path, d in dicts(got["doc"] if url != "/v1/plugin.json" else got):
            is_button = isinstance(d.get("label"), str) and ("ask_first" in d or ("plan" in d and "label" in d))
            if is_button:
                seen.add(d["label"])
                if d["label"].split()[0] not in VERBS:
                    bad.append((url, path, d["label"]))
    assert bad == [], "\n".join(map(str, bad))
    assert len(seen) > 20, seen


def test_every_link_says_where_it_goes(pages):  # noqa: F811
    bad = [(url, link) for url, doc in docs(pages, "detail", "list") for link in doc.get("links") or []
           if len(str(link.get("details") or "").split()) < 3
           # A list drawn as links (folders, access points): each is named by the thing it opens.
           and not url.partition("?")[0].endswith(("/files", "/access-points"))
           # The links of choosing a bucket, in the words agreed for them: each names the page it opens, or reads this one again.
           and link["label"] not in {CHOOSE.CHOOSE, CHOOSE.LOOK_AGAIN, CHOOSE.ANOTHER, "All buckets"}]
    assert bad == [], "\n".join(map(str, bad))


def test_every_number_has_its_unit(pages):  # noqa: F811
    bad = []
    for url, doc in docs(pages, "detail"):
        for f in doc.get("facts") or []:
            v = f.get("value")
            if (isinstance(v, (int, float)) and not isinstance(v, bool)) or (isinstance(v, str) and BARE.match(v)):
                bad.append((url, f["label"], v))
    for url, doc in docs(pages, "form"):
        for f in doc.get("fields") or []:
            if f.get("kind") != "hidden" and BARE.match(str(f.get("default") or "")) and not f.get("unit") \
                    and not UNIT_IN_LABEL.search(f["label"]):
                bad.append((url, f["label"], f["default"]))
    for path, d in dicts(pages["/v1/pages/overview"]["doc"]):
        v = d.get("value")
        if ".columns[" in path or ".lanes[" in path:   # bar heights: the chart's first and last bar and readouts say them
            continue
        if "label" in d and isinstance(v, (int, float, str)) and not isinstance(v, bool) and BARE.match(str(v)) \
                and not (d.get("unit") or d.get("line") or d.get("of") or d.get("display") or d["label"] in COUNTS):
            bad.append(("overview", path, d["label"], v))
    assert bad == [], "\n".join(map(str, bad))


# Labels that are the unit themselves: "Buckets 10", "Changes applied 3", the status bar's buckets in each state.
COUNTS = {"Buckets", "Objects", "Changes applied", "Checks run", "No longer matches your rules", "As set up"}


def test_a_bucket_whose_tags_were_removed_says_so(no_aws, tmp_path, monkeypatch):  # noqa: F811
    def stripped(w):
        gone = ("Owner", "DataSensitivity", "RetentionDays", "Project", "Folders")
        for name in [n for n, b in w.buckets.items() if "tagging" in b["config"]]:
            SM._set_tags(w, name, {k: v for k, v in SM._tags(w, name).items() if k not in gone})
    sm, call = edge_world(tmp_path, monkeypatch, change=stripped)
    facts = [(p, f) for p, (s, d) in walk(call, forms_too=False).items() if s == 200 and isinstance(d, dict)
             and d.get("kind") == "detail" for f in d.get("facts") or []]
    bad = [x for x in facts if x[1].get("value") is None or EMPTY.search(str(x[1]["value"]))]
    assert bad == [], "\n".join(map(str, bad))
    said = {(f["label"], f["value"]) for _, f in facts}
    assert ("Owner", PW.NOT_TAGGED) in said and ("Objects kept", PW.NOT_KNOWN) in said, sorted(map(str, said))


def test_paths_to_copy_use_the_folder_not_its_days(pages):  # noqa: F811
    doc = access_doc({"tags": {"Folders": "landing=30 raw"}}, "sales-lake", "us-east-1", Settings(), None)
    text = " ".join(c["value"] for c in doc["copies"])
    assert "s3://sales-lake/landing/report.csv" in text and 'Prefix="landing/"' in text and "=30" not in text
    for url, page in docs(pages, "detail"):
        if url.partition("?")[0].endswith("/access"):
            assert not [f for f in page["facts"] if f.get("copy") and re.search(r"/[\w-]+=\d+/", str(f["value"]))], url


@pytest.mark.parametrize("tag, text, names", [
    ("landing=30 raw", "landing/ (kept 30 days), raw/", ["landing", "raw"]), ("", "none", []),
    ("once=1", "once/ (kept 1 day)", ["once"]), ("a=b=c", "a=b=c (changed by hand)", ["a=b=c"])])
def test_folders_in_words(tag, text, names):
    assert PW.folders_text(tag) == text and PW.folder_names(tag) == names


def test_class_and_days_in_words():
    assert PW.class_name("GLACIER_IR") == "Glacier Instant" and PW.class_name("NEW_CLASS") == "NEW_CLASS"
    assert PW.class_name(None) == PW.NOT_KNOWN == PW.days_text("") == PW.days_text("x") == PW.days_text(None)
    assert PW.days_text("365") == "365 days" and PW.days_text("1") == "1 day"


def test_explain_once_beside_the_first_use_and_never_twice():
    doc = {"kind": "detail", "title": "b", "facts": [{"label": "Rules", "value": "CORS on"}, {"label": "More", "value": "CORS"}]}
    before = copy.deepcopy(doc)
    out = PW.explain(doc)
    assert doc == before                                   # the tool's own answer is not changed
    assert "browser" in out["facts"][0]["details"] and "details" not in out["facts"][1]
    assert PW.explain(out) == out                          # already explained
    form = PW.explain({"kind": "form", "fields": [{"key": "v", "label": "VPC", "help": "One per line"}]})
    assert form["fields"][0]["help"].startswith("One per line. VPC: ")
    assert "open table format" in PW.explain({"kind": "list", "title": "Iceberg", "rows": []})["line"]
    board = {"kind": "dashboard", "title": "TLS"}
    assert PW.explain(board) is board and PW.explain(None) is None and PW.explain([1]) == [1]
