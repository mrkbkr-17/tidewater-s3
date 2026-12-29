"""Accessibility of what the S3 tool sends the console.

The console draws every page from the tool's JSON, so colour contrast, focus order and the names screen readers read
are the console's to draw, from words the tool chooses. A run of the sample console in a browser (light and dark,
contrast measured on every S3 tab, pop-up, bucket card, form and settings page; Tab pressed through each) found
the console's own faint text and an Owner picker that Tab cannot leave; those are console work. What the tool owns
is checked here on every page and form the sample reaches: times in words, not 2026-12-18T02:30:00Z (read out
character by character); every button, link, field, chart and series named in words; no value that is only a
dash or a sign; every coloured status carries words too; inks and tones only from the set the console draws
(an unknown one falls back to the accent colour, which would say nothing). Made-up data only; boto3 and the
network fail the tests."""

from __future__ import annotations

import re
import socket
from datetime import datetime, timezone
from urllib.parse import urlsplit

import pytest
from tidewater_s3 import console_settings as CS
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.state import when_text
from tidewater_s3.web import BucketsTool, S3Service, openapi_doc

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d")
# Fields the console turns into words itself (contract section 4): chart points, run times, event and check times.
TIME_FIELDS = {"points", "at", "last_run", "next_run", "from", "to", "since", "checked_at", "when", "window"}
# Not shown as text: addresses, keys, colour names, kinds, stored settings values.
NOT_SHOWN = {"key", "open", "source", "url", "ink", "tone", "kind", "form", "id", "field", "style", "icon", "method",
             "path", "confirm_name", "action", "type", "default", "value_key", "openapi", "base_url", "manifest",
             "pattern"}     # what a field takes, for the browser to check
INKS = {f"c{n}" for n in range(1, 9)} | {"accent", "accent-2", "accent-3", "teal", "teal-2", "ok", "warn", "crit", "muted"}
TONES = {"ok", "attention", "broken", "idle"}
WORDY = re.compile(r"[^\W_]")  # a letter or digit in any script


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    import boto3

    mp = pytest.MonkeyPatch()

    def refused(*a, **k):
        raise AssertionError("sample mode reached for AWS or the network")
    for target, name in ((boto3, "Session"), (boto3, "client"), (socket.socket, "connect"),
                         (socket, "create_connection"), (socket, "getaddrinfo")):
        mp.setattr(target, name, refused)
    sm = Sample(Settings(), now=lambda: NOW, folder=tmp_path_factory.mktemp("a11y") / "state")
    tool = BucketsTool(sm.settings, sm.aws, sm.state, clock=lambda: NOW.timestamp())
    svc = S3Service(tool, open=True, tool_id=sm.settings.plugin_id, openapi_doc=openapi_doc())
    yield sm, tool, svc
    mp.undo()
    sm.close()


def _addresses(doc, out):
    if isinstance(doc, dict):
        for v in doc.values():
            _addresses(v, out)
    elif isinstance(doc, list):
        for v in doc:
            _addresses(v, out)
    elif isinstance(doc, str) and (doc.startswith("/v1/pages/") or doc.startswith("/v1/forms/")):
        out.append(doc)


@pytest.fixture(scope="module")
def pages(world):
    """Every page and form the sample reaches from the menu, Needs you, Settings and Now (as the console would)."""
    _, _, svc = world
    status, manifest = svc.handle("GET", "/v1/plugin.json", {}, b"")
    assert status == 200
    queue = [t["page"]["source"] for t in manifest["tabs"]] + [r["form"] for r in manifest["request_types"]]
    queue += ["/v1/needs", "/v1/settings", "/v1/status", "/v1/agents"]
    out: dict[str, dict] = {"/v1/plugin.json": manifest}
    while queue and len(out) < 900:
        path = queue.pop(0)
        if path in out:
            continue
        status, doc = svc.handle("GET", path, {}, b"")
        out[path] = {"status": status, "doc": doc}
        found: list[str] = []
        _addresses(doc, found)
        queue += [f for f in found if f not in out]
    return out


def strings(doc, path=""):
    """(field path, field name, text) for every text in a document."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            yield from strings(v, f"{path}.{k}") if not isinstance(v, str) else [(f"{path}.{k}", str(k), v)]
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            yield from strings(v, f"{path}[{i}]") if not isinstance(v, str) else [(f"{path}[{i}]", path.rsplit(".", 1)[-1], v)]


def dicts(doc, path=""):
    if isinstance(doc, dict):
        yield path, doc
        for k, v in doc.items():
            yield from dicts(v, f"{path}.{k}")
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            yield from dicts(v, f"{path}[{i}]")


def shown(pages):
    """(page, field path, field name, text) for the texts a person reads: not addresses, keys or stored values."""
    for url, got in pages.items():
        if url == "/v1/plugin.json":
            continue
        doc = got["doc"]
        if url == "/v1/settings":
            doc = {k: v for k, v in doc.items() if k != "values"}  # what is saved, shown in its own field
        for path, name, text in strings(doc):
            base = re.sub(r"\[\d+\]$", "", name)
            if base in NOT_SHOWN or text.startswith("/v1/") or (base == "value" and ".choices[" in path):
                continue
            yield url, path, base, text


def test_the_sample_reaches_every_kind_of_page(pages):
    assert len(pages) > 300
    bad = {u: g["status"] for u, g in pages.items() if u != "/v1/plugin.json" and g["status"] != 200}
    assert bad == {}, bad
    kinds = {urlsplit(u).path.split("/")[3] if u.count("/") > 3 else u for u in pages}
    assert {"buckets", "overview", "forms"} <= {k for k in kinds} | {"forms" for u in pages if u.startswith("/v1/forms/")}


def test_times_a_person_reads_are_words_not_iso_stamps(pages):
    raw = [(u, p, t[:100]) for u, p, name, t in shown(pages) if name not in TIME_FIELDS and ISO.search(t)]
    assert raw == [], "\n".join(map(str, raw))


def test_the_buckets_accounts_and_needs_lines_say_the_time_in_words(pages):
    line = pages["/v1/pages/buckets"]["doc"]["line"]
    assert re.search(r"As of the check at \d{4}-\d\d-\d\d \d\d:\d\d UTC;", line), line
    whys = [i["why"] for i in pages["/v1/needs"]["doc"]["items"] if "size limit" in i.get("title", "")]
    assert whys and all(re.search(r"storage numbers from \d{4}-\d\d-\d\d \d\d:\d\d UTC\)", w) for w in whys), whys
    drift = [i["why"] for i in pages["/v1/needs"]["doc"]["items"] if i.get("why", "").startswith("The check at ")]
    assert drift and all(re.match(r"The check at \d{4}-\d\d-\d\d \d\d:\d\d UTC found", w) for w in drift), drift
    assert "read at 2026-12-15 15:00 UTC, and the settings" in pages["/v1/pages/accounts"]["doc"]["line"]


@pytest.mark.parametrize("at, words", [("2026-12-18T02:30:00Z", "2026-12-18 02:30 UTC"),
                                       ("2026-12-18T02:30:59.123+00:00", "2026-12-18 02:30 UTC"),
                                       ("yesterday", "yesterday"), ("", "earlier"), (None, "earlier"),
                                       ("2026-12-18T02:30:00+05:00", "2026-12-17 21:30 UTC"), ("2026-12-18T02:30:00", "2026-12-18T02:30:00"),
                                       ("not 2026-12-18T02:30:00Z", "not 2026-12-18T02:30:00Z")])
def test_when_text(at, words):
    assert CS.when_text(at) == words == when_text(at)


def test_no_shown_value_is_only_a_dash_or_a_sign(pages):
    # A unit ($, %) sits beside its number; anything else made only of signs reads as nothing, or "dash".
    bare = [(u, p, t) for u, p, name, t in shown(pages)
            if name != "unit" and t.strip() and not WORDY.search(t)]
    assert bare == [], "\n".join(map(str, bare))


LABELLED = ("actions", "links", "buttons", "button", "tabs", "fields", "filters", "switches", "chips")


def test_every_button_link_field_and_filter_has_a_name_in_words(pages):
    missing = []
    for url, got in pages.items():
        for path, d in dicts(got["doc"] if url != "/v1/plugin.json" else got):
            parent = re.sub(r"\[\d+\]$", "", path.rsplit(".", 1)[-1]) if path else ""
            if parent in LABELLED and ("label" in d or "key" in d or "open" in d or "action" in d):
                name = d.get("label")
                if not (isinstance(name, str) and WORDY.search(name)):
                    missing.append((url, path))
    assert missing == [], "\n".join(map(str, missing))


def test_every_chart_and_series_has_a_title_the_console_reads_out(pages):
    missing = []
    for url, got in pages.items():
        if url == "/v1/plugin.json":
            continue
        for path, d in dicts(got["doc"]):
            if isinstance(d.get("series"), list) and d["series"] and all(isinstance(s, dict) for s in d["series"]):
                if not any(isinstance(d.get(k), str) and WORDY.search(d[k]) for k in ("title", "label")):
                    missing.append((url, path, "chart"))
                for i, s in enumerate(d["series"]):
                    if not (isinstance(s.get("label"), str) and WORDY.search(s["label"])):
                        missing.append((url, f"{path}.series[{i}]", "series"))
            if isinstance(d.get("layers"), list):
                for i, s in enumerate(d["layers"]):
                    if isinstance(s, dict) and not (isinstance(s.get("label"), str) and WORDY.search(s["label"])):
                        missing.append((url, f"{path}.layers[{i}]", "layer"))
    assert missing == [], "\n".join(map(str, missing))


def test_a_colour_never_speaks_alone(pages):
    # Anything given a tone or an ink also carries words (WCAG 1.4.1: colour is not the only way it is said).
    silent = []
    for url, got in pages.items():
        if url == "/v1/plugin.json":
            continue
        for path, d in dicts(got["doc"]):
            if "tone" in d or "ink" in d:
                words = [d.get(k) for k in ("label", "title", "what", "line", "text", "value", "status", "display", "why")]
                if not any(isinstance(w, (str, int, float)) and not isinstance(w, bool) and WORDY.search(str(w)) for w in words):
                    silent.append((url, path))
    assert silent == [], "\n".join(map(str, silent))


def test_inks_and_tones_are_ones_the_console_draws(pages):
    odd = []
    for url, got in pages.items():
        if url == "/v1/plugin.json":
            continue
        for path, d in dicts(got["doc"]):
            if "ink" in d and d["ink"] is not None and d["ink"] not in INKS:
                odd.append((url, path, "ink", d["ink"]))
            if "tone" in d and d["tone"] is not None and d["tone"] not in TONES:
                odd.append((url, path, "tone", d["tone"]))
    assert odd == [], "\n".join(map(str, odd))


def test_every_form_field_has_a_label(pages):
    missing = []
    for url, got in pages.items():
        if not url.startswith("/v1/forms/"):
            continue
        for path, d in dicts(got["doc"]):
            if re.search(r"\.fields\[\d+\]$", path) and not (isinstance(d.get("label"), str) and WORDY.search(d["label"])):
                missing.append((url, path))
    assert missing == [], "\n".join(map(str, missing))


def test_the_checks_above_look_at_enough(pages):
    # Guards against the checks passing on nothing (a changed page shape would leave them looking at no parts).
    named = charts = coloured = fields = 0
    for url, got in pages.items():
        for path, d in dicts(got["doc"] if url != "/v1/plugin.json" else got):
            parent = re.sub(r"\[\d+\]$", "", path.rsplit(".", 1)[-1]) if path else ""
            named += parent in LABELLED and ("label" in d or "key" in d or "open" in d or "action" in d)
            charts += isinstance(d.get("series"), list) and bool(d["series"])
            coloured += "tone" in d or "ink" in d
            fields += url.startswith("/v1/forms/") and bool(re.search(r"\.fields\[\d+\]$", path))
    assert named > 1000 and charts >= 10 and coloured > 300 and fields > 500, (named, charts, coloured, fields)
