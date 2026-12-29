"""Every links[] an S3 page sends is well-formed.

Contract v1, "Links and copy boxes": a page may carry links[] of {key, label, url | open, new_window?, details?}. The
console draws them as buttons under the title (above the facts in a pop-up card): url opens a new window, open shows
another /v1/pages/ address of the same tool in a pop-up card; any other address is dropped. So each link here:

- has a key unique on its page, a short one-line label and at most a hover line of details;
- has exactly one of url (https, an AWS console host, no sign-in parts) or open (a /v1/pages/ address the service
  answers, never the page it is on);
- carries no account number anywhere (made-up ones included), so a screenshot of a button never shows one;
- sits on the page itself, never inside a fact, row, card or action (the console would not draw it there);
- never repeats another link of its page.

Offline: the made-up sample account, followed from the manifest; long names made up here."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest
import tidewater_s3.web as web
from test_sample_pages import NOW, START, service
from tidewater_s3.settings import Settings

ACCOUNT_NO = re.compile(r"(?<!\d)\d{12}(?!\d)")
CONSOLE_HOST = re.compile(r"[a-z0-9-]+\.console\.(aws\.amazon\.com|amazonaws-us-gov\.com|amazonaws\.cn)")
EXTRA_START = ["/v1/pages/tips", "/v1/pages/cleanup", "/v1/pages/overview/charts?range=30d"]
PAGE_KEYS = {"key", "label", "url", "open", "new_window", "details", "in_place", "settings"}
LONG = "a-very-long-bucket-name-for-a-team-with-many-words-in-it-x1"    # 59 characters, a valid bucket name


def collect(doc: Any, path: str, out: list[tuple[str, dict[str, Any]]], nested: list[str], top: bool = True) -> None:
    """Every links[] in an answer: the page's own (top) and any found deeper (nested: never drawn)."""
    if isinstance(doc, dict):
        if "links" in doc:
            if top:
                out += [(path, link) for link in doc["links"]]
            else:
                nested.append(path)
        for k, v in doc.items():
            if k != "links":
                collect(v, path, out, nested, top=False)
    elif isinstance(doc, list):
        for v in doc:
            collect(v, path, out, nested, top=False)


def crawl(call) -> dict[str, tuple[int, Any]]:
    seen: dict[str, tuple[int, Any]] = {}
    queue = [*START, *EXTRA_START]
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen[path] = call("GET", path)
        found: list[str] = []

        def walk(o: Any) -> None:
            if isinstance(o, dict):
                for k, v in o.items():
                    if k in ("open", "source", "form") and isinstance(v, str) and v.startswith("/v1/"):
                        found.append(v)
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(seen[path][1])
        queue += [p for p in found if p not in seen]
    return seen


def problems(page: str, link: Any, answered: dict[str, tuple[int, Any]] | None = None,
             names: tuple[str, ...] = ()) -> list[str]:
    """What is wrong with one link of a page, in words ([] when nothing). names: bucket names, which may hold their
    account's number (S3's account-regional names, setting account_regional_names): the bucket is addressed by it."""
    if not isinstance(link, dict):
        return [f"{page}: a link is not an object: {link!r}"]
    out = []
    where = f"{page} link {link.get('key')!r}"
    if set(link) - PAGE_KEYS:
        out.append(f"{where}: unknown fields {sorted(set(link) - PAGE_KEYS)}")
    if not isinstance(link.get("key"), str) or not link["key"]:
        out.append(f"{where}: no key")
    label = link.get("label")
    if not isinstance(label, str) or not label.strip():
        out.append(f"{where}: no label")
    elif len(label) > web.LINK_LABEL_MAX or "\n" in label or label != label.strip():
        out.append(f"{where}: label not one short line ({len(label)} characters): {label!r}")
    if "details" in link and (not isinstance(link["details"], str) or len(link["details"]) > web.LINK_DETAILS_MAX):
        out.append(f"{where}: details not one hover line")
    if "new_window" in link and not isinstance(link["new_window"], bool):
        out.append(f"{where}: new_window not true or false")
    has_url, has_open = "url" in link, "open" in link
    if has_url == has_open:
        out.append(f"{where}: needs exactly one of url and open")
    if has_url:
        parts = urlsplit(link["url"]) if isinstance(link["url"], str) else None
        if parts is None or parts.scheme != "https":
            out.append(f"{where}: url is not https: {link['url']!r}")
        elif parts.username or parts.password or parts.port or not CONSOLE_HOST.fullmatch(parts.hostname or ""):
            out.append(f"{where}: url is not an AWS console address: {link['url']!r}")
        if link.get("new_window") is not True:
            out.append(f"{where}: an address link should say new_window")
    if has_open:
        target = link["open"]
        if not isinstance(target, str) or not target.startswith("/v1/pages/") or "//" in target or ".." in target:
            out.append(f"{where}: open is not a /v1/pages/ address of this tool: {target!r}")
        elif target == page and link.get("in_place") is not True:      # Look again reads the page it is on once more
            out.append(f"{where}: opens the page it is on")
        elif answered is not None and answered.get(target, (None,))[0] != 200:
            out.append(f"{where}: {target} answers {answered.get(target, ('nothing',))[0]}")
    said = json.dumps(link, ensure_ascii=False)
    for name in sorted(names, key=len, reverse=True):    # a bucket named in the account-regional pattern
        said = said.replace(name, "")
    if ACCOUNT_NO.search(said):
        out.append(f"{where}: carries an account number")
    return out


def check_pages(seen: dict[str, tuple[int, Any]]) -> tuple[list[str], int]:
    bad, count = [], 0
    names = tuple({unquote(m.group(1)) for p in seen if (m := re.match(r"/v1/pages/buckets/([^/?]+)", p))})
    for page, (status, doc) in seen.items():
        if status != 200:
            continue
        found: list[tuple[str, dict[str, Any]]] = []
        nested: list[str] = []
        collect(doc, page, found, nested)
        bad += [f"{page}: links inside a part of the page (never drawn)" for _ in nested[:1]]
        if isinstance(doc, dict) and "links" in doc and not isinstance(doc["links"], list):
            bad.append(f"{page}: links is not a list")
            continue
        keys, targets = set(), set()
        for _, link in found:
            count += 1
            bad += problems(page, link, seen, names)
            if isinstance(link, dict):
                if link.get("key") in keys:
                    bad.append(f"{page}: key {link.get('key')!r} twice")
                keys.add(link.get("key"))
                target = link.get("url") or link.get("open")
                if target in targets:
                    bad.append(f"{page}: two links to {target}")
                targets.add(target)
    return bad, count


# ------------------------------------------------------------------ the sample console, every page


@pytest.fixture(scope="module")
def sample_pages(tmp_path_factory):
    import boto3

    def refused(*a, **k):
        raise AssertionError("sample mode reached for AWS")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(boto3, "Session", refused)
        mp.setattr(boto3, "client", refused)
        sm, call = service(Settings(), tmp_path_factory.mktemp("links") / "state")
        yield crawl(call)
        sm.close()


def test_every_link_on_every_sample_page_is_well_formed(sample_pages):
    bad, count = check_pages(sample_pages)
    assert count > 100, f"the sample console should send many links, sent {count}"
    assert not bad, "\n".join(bad[:40])


def test_the_crawl_reached_every_kind_of_page_with_links(sample_pages):
    """So the sweep above covers the bucket page, its cards, access points and Ways to save."""
    with_links = {re.sub(r"/buckets/[^/?]+", "/buckets/*", urlsplit(p).path)
                  for p, (s, d) in sample_pages.items() if isinstance(d, dict) and d.get("links")}
    for shape in ("/v1/pages/buckets/*", "/v1/pages/buckets/*/access", "/v1/pages/buckets/*/access-points"):
        assert shape in with_links, (shape, sorted(with_links))
    assert any("account=" in p for p, (s, d) in sample_pages.items() if isinstance(d, dict) and d.get("links")), \
        "no page of another account was swept"


def test_summary_and_tab_pages_carry_no_links(sample_pages):
    """The Overview and the tabs are sent without links, except Choose a bucket on the Buckets page (the agreed drawing):
    the console draws the links of any page as buttons under its title."""
    assert [x["label"] for x in sample_pages["/v1/pages/buckets"][1]["links"]] == ["Choose a bucket"]
    for path in ("/v1/pages/overview", "/v1/pages/regions"):
        status, doc = sample_pages[path]
        assert status == 200 and "links" not in doc, path


# ------------------------------------------------------------------ the rules themselves catch what they should


@pytest.mark.parametrize("link, words", [
    ({"key": "x", "label": "Open", "url": "http://us-east-1.console.aws.amazon.com/s3"}, "not https"),
    ({"key": "x", "label": "Open", "url": "javascript:alert(1)"}, "not https"),
    ({"key": "x", "label": "Open", "url": "https://example.com/", "new_window": True}, "not an AWS console"),
    ({"key": "x", "label": "Open", "url": "https://" + "me:pw" + "@us-east-1.console.aws.amazon.com/", "new_window": True},
     "not an AWS console"),
    ({"key": "x", "label": "Open", "url": "https://us-east-1.console.aws.amazon.com/s3"}, "new_window"),
    ({"key": "x", "label": "Open", "open": "https://evil.example/v1/pages/x"}, "not a /v1/pages/"),
    ({"key": "x", "label": "Open", "open": "/v1/pages/../plan"}, "not a /v1/pages/"),
    ({"key": "x", "label": "Open", "open": "/v1/pages/here"}, "opens the page it is on"),
    ({"key": "x", "label": "Open", "open": "/v1/pages/a", "url": "https://x"}, "exactly one"),
    ({"key": "x", "label": "Open"}, "exactly one"),
    ({"key": "", "label": "Open", "open": "/v1/pages/a"}, "no key"),
    ({"key": "x", "label": " ", "open": "/v1/pages/a"}, "no label"),
    ({"key": "x", "label": "x" * 41, "open": "/v1/pages/a"}, "not one short line"),
    ({"key": "x", "label": "two\nlines", "open": "/v1/pages/a"}, "not one short line"),
    ({"key": "x", "label": "Open", "open": "/v1/pages/a?account=123456789012"}, "account number"),
    ({"key": "x", "label": "Open", "open": "/v1/pages/a", "details": "in 111122223333"}, "account number"),
    ({"key": "x", "label": "Open", "open": "/v1/pages/a", "new_window": "yes"}, "new_window"),
    ({"key": "x", "label": "Open", "open": "/v1/pages/a", "colour": "red"}, "unknown fields"),
])
def test_a_bad_link_is_caught(link, words):
    found = problems("/v1/pages/here", link)
    assert any(words in p for p in found), found


def test_a_good_link_passes():
    assert problems("/v1/pages/here", {"key": "x", "label": "Open in AWS console", "new_window": True,
                                       "url": "https://eu-west-1.console.aws.amazon.com/s3/buckets/b?region=eu-west-1",
                                       "details": "opens the bucket"}) == []
    assert problems("/v1/pages/here", {"key": "y", "label": "Storage", "open": "/v1/pages/buckets/b/storage"}) == []


# ------------------------------------------------------------------ long names stay short labels


def test_short_label_keeps_the_start_and_the_end():
    assert web.short_label("Storage") == "Storage"
    s = web.short_label(LONG)
    assert len(s) == web.LINK_LABEL_MAX and s.startswith("a-very-long") and s.endswith("words-in-it-x1") and "…" in s
    name = "reports/2026/december/the-quarterly-summary-for-everyone-final-v2.csv"
    assert web.short_label(name).endswith("final-v2.csv")
    assert web.short_label("Open " + LONG).startswith("Open ")


def test_a_list_card_shortens_long_row_names_and_keeps_the_whole_name_on_hover():
    doc = web._card_view({"kind": "list", "rows": [
        {"key": "f1", "title": "folder-" + "x" * 80 + "/", "open": "/v1/pages/buckets/b/files?prefix=x"},
        {"key": "f2", "title": "short/", "open": "/v1/pages/buckets/b/files?prefix=short/"},
        {"key": "f3", "title": "no-open.txt"}]})
    assert [l["key"] for l in doc["links"]] == ["f1", "f2"]
    assert all(not problems("/v1/pages/buckets/b/files", l) for l in doc["links"])
    assert doc["links"][0]["details"] == "folder-" + "x" * 80 + "/"
    assert "details" not in doc["links"][1]


def test_ways_to_save_opens_each_bucket_once_with_a_short_label(tmp_path, monkeypatch):
    import boto3
    from tidewater_s3.sample import Sample
    monkeypatch.setattr(boto3, "Session", lambda *a, **k: (_ for _ in ()).throw(AssertionError("AWS")))
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path / "state")
    try:
        tool = web.BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
        tip = {"title": "Earlier versions", "why": "made up", "saving": 12.0, "dollars": 12.0}
        tips = [{**tip, "bucket": LONG, "kind": "versions"}, {**tip, "bucket": LONG, "kind": "cold"},
                {**tip, "bucket": "short-one", "kind": "cold"}, {**tip, "bucket": "", "kind": "account"}]
        monkeypatch.setattr(web.TIPS, "tips", lambda *a, **k: tips)
        monkeypatch.setattr(tool, "_tip_button", lambda tip: None)
        monkeypatch.setattr(tool, "_last", lambda: ({"result": {"buckets": []}}, None))
        doc = tool._tips_page()
    finally:
        sm.close()
    links = doc["links"]
    assert [l["open"] for l in links] == [f"/v1/pages/buckets/{LONG}", "/v1/pages/buckets/short-one"]
    assert not [p for l in links for p in problems("/v1/pages/tips", l)]
    assert links[0]["details"] == f"Open {LONG}"


PLACEHOLDER = re.compile(r"<|>|%3c|%3e|&lt;|&gt;", re.I)
OBJECT_HOST = re.compile(r"https?://[^\s\"'/]*\.?(s3[.-][^\s\"'/]*|s3)\.amazonaws\.com(\.cn)?(/|\b)", re.I)


def test_no_page_links_to_a_pattern_or_to_a_files_address(sample_pages):
    """Seen once: the HTTPS address with <key> in it, opened in a browser, showed AWS's raw Access Denied.
    No link of any page (url or open) holds a placeholder, and none goes to an S3 object address (a private bucket
    refuses a browser); the address is shown as text to copy, with plain words where the file's name goes."""
    bad = []
    for page, (status, doc) in sample_pages.items():
        found: list[tuple[str, dict[str, Any]]] = []
        collect(doc, page, found, [])
        def walk(o: Any) -> None:
            if isinstance(o, dict):
                for k, v in o.items():
                    if k in ("url", "open", "href") and isinstance(v, str):
                        if PLACEHOLDER.search(v):
                            bad.append(f"{page}: {k} holds a placeholder: {v!r}")
                        if OBJECT_HOST.match(v):
                            bad.append(f"{page}: {k} goes to an S3 object address: {v!r}")
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(doc)
        # A copy box of an address names the file in plain words, never as a pattern.
        for f in (doc.get("facts") or []) if isinstance(doc, dict) else []:
            if f.get("copy") and isinstance(f.get("value"), str) and "<key>" in f["value"]:
                bad.append(f"{page}: copy box {f['label']!r} holds a pattern: {f['value']!r}")
    assert not bad, "\n".join(bad[:20])
    access = [p for p in sample_pages if p.endswith("/access")]
    assert access, "the crawl should reach a How to access card"


def test_the_check_catches_a_pattern_link():
    assert PLACEHOLDER.search("https://b.s3.us-east-1.amazonaws.com/<key>")
    assert PLACEHOLDER.search("https://b.s3.us-east-1.amazonaws.com/%3Ckey%3E")
    assert OBJECT_HOST.match("https://b.s3.us-east-1.amazonaws.com/your-file-name")
    assert OBJECT_HOST.match("https://s3.us-east-1.amazonaws.com/a.b/x")
    assert not OBJECT_HOST.match("https://us-east-1.console.aws.amazon.com/s3/buckets/b?region=us-east-1")
