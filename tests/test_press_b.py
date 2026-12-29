"""Press every button, part b: Access, Protection, encryption, the nightly check and request numbers, and since
2026-12-24 every other page and button the tool offers, in the real console, in a real browser, with the setup file's role REALLY ENFORCED.

The check that would have found the product owner's "Turn on for a bucket" refusal: a right the setup file's role
lacked, while the tests pressed everything with the fullest role. Here the service is the one of
tests/enforced_role.py: sample mode's made-up AWS account, the settings Connect AWS saves on a normal install, and the
role read out of the setup file held against every call (action, resource and conditions). A call it does not allow
is refused as AWS refuses it.

Every button and form of these pages is pressed on every bucket of the sample, with sensible values, planned and
applied; what came back is kept as one row each (page, button, what was pressed, what came back, the calls the role
refused, a picture when it did not end well). After a change the service is started again, so every press meets the
sample as it was made. The rows are compared with tests/press_b_expected.json: a press that ends another way than
listed there fails by name, so a new dead end is seen and one that was mended is taken off the list.

    TW_S3_TEST_CONSOLE=DIR scripts/console-e2e.sh ... or: pytest tests/test_press_b.py      (needs a built console)
    TW_S3_PRESS_OUT=DIR       where rows.json and the pictures go (default: pytest's temporary folder)
    TW_S3_PRESS_ONLY=REGEX    only the presses whose name matches (no comparison then)
    TW_S3_PRESS_CONTROL=1     the control: the same install with the role only watched, nothing refused (no comparison)
    TW_S3_PRESS_WRITE=1       write tests/press_b_expected.json from this run (read the difference before saving it)

Offline: made-up data, no AWS keys, the servers' way out is a closed port, and the browser may ask only this machine.
Skipped unless TW_S3_TEST_CONSOLE names a built console (CI's unit run has no console and no browser).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlsplit

import pytest
from test_console_e2e import (DONE, Screen, Server, Walk, address, answer_asked_tags, button_of, card_open, fill, free_port, get, name_to_type, need_button,
                              offline_env, plan_on, remove_name, row_name, steps_to, unfold, unlock)
from tidewater_s3.web import PARTIAL_TRAIL

CONSOLE = os.environ.get("TW_S3_TEST_CONSOLE", "")
pytestmark = pytest.mark.skipif(not CONSOLE, reason="needs a built console: scripts/console-e2e.sh")

HERE = Path(__file__).parent
EXPECTED = HERE / "press_b_expected.json"
TOOL = "s3-sample"
ONLY = os.environ.get("TW_S3_PRESS_ONLY", "")
CONTROL = bool(os.environ.get("TW_S3_PRESS_CONTROL"))
ACCOUNT = "111122223333"         # sample mode's made-up account (an AWS documentation example number)
ROLE = f"arn:aws:iam::{ACCOUNT}:role/partner-analysts"       # a role and a single user the made-up account has
USER = f"arn:aws:iam::{ACCOUNT}:user/backup-script"
WAIT = 20_000
# Words that say something did not work, on a page or a plan that otherwise drew.
TROUBLE = re.compile(r"[^.\n]*(?:[Cc]ould not|AWS refused|is missing the permission|not authorized|AccessDenied|may not read|"
                     r"Traceback|HTTP \d{3}|[Ss]omething went wrong|[Tt]ry again in a minute)[^.\n]*\.?")

# Which buttons of a bucket's own page are this part's, and under which heading they are reported.
ON_BUCKET = {"change": "Encryption", "repair": "Nightly check", "metrics-on": "Request numbers",
             "metrics-off": "Request numbers", "network": "Protection", "lock": "Protection", "backup": "Protection",
             "scan": "Protection", "replicate": "Protection"}
# The pages under a bucket that are this part's.
SUB_PAGES = {"who": "Access", "access-points": "Access", "access": "Access"}
# Sample values for each form, each a way a person would fill it in: (what it is called in the rows, the answers).
VARIANTS: dict[str, list[tuple[str, dict[str, str]]]] = {
    # Every level, for a role and for a single user.
    "s3_bucket_access": [*((f"{words}, {whom}", {"who": who, "level": level}) for whom, who in (("a role", ROLE), ("a single user", USER))
                           for words, level in (("read", "read"), ("write", "write"), ("read/write", "read-write"), ("admin", "admin"))),
                         ("read, a single user, one folder", {"who": USER, "level": "read", "folder": "reports"})],
    "s3_bucket_access_point": [("read, one folder", {"point": "reports", "folder": "raw", "mode": "read"}),
                               ("read and write, one VPC", {"point": "apps", "mode": "read-write", "vpc": "vpc-0123456789abcdef0"})],
    "s3_bucket_access_point_grant": [("a role", {"who": ROLE}), ("a single user", {"who": USER})],
    "s3_bucket_network": [("only one endpoint", {"choice": "only", "kind": "vpce", "ids": "vpce-0123456789abcdef0"}),
                          ("only one VPC", {"choice": "only", "kind": "vpc", "ids": "vpc-0123456789abcdef0"}),
                          ("any network", {"choice": "any"})],
    "s3_bucket_metrics": [(name, {"bucket": name}) for name in (
        "campaigns-qa-use1-m4q1", "chen-li-dev-use1-a9r4", "dana-kowal-dev-use1-s5p2", "ledger-prod-euw1-r6d3",
        "ledger-prod-use1-f2a8", "models-prod-euw1-t8n5", "shop-prod-use1-w7c2", "prod-support-attachments-111122223333-eu-west-1")],
    "s3_bucket_lock": [("governance", {"object_lock": "governance"}),
                       ("compliance, 30 days", {"object_lock": "compliance", "lock_days": "30"})],
    "s3_bucket_backup": [("daily", {"schedule": "daily"}), ("off", {"schedule": "off"})],
    "s3_bucket_scan": [("on", {"choice": "on"}), ("off", {"choice": "off"})],
    "s3_bucket_replicate": [("to another bucket", {"destination": "@other"}), ("off", {"destination": "off"})],
    "s3_bucket_change": [("standard encryption", {"sensitivity": "internal"}),
                         ("the key of your own", {"sensitivity": "confidential"})],
    # The pages part b left out at first.
    "s3_bucket": [("the least", {"owner": "sales"}),
                  ("the key of your own", {"owner": "finance", "environment": "prod", "sensitivity": "confidential"}),
                  ("archive, kept long, a folder", {"owner": "sales", "storage": "archive", "retention": "long", "folders": "raw"}),
                  ("object lock", {"owner": "sales", "object_lock": "governance", "lock_days": "30"}),
                  ("high-speed", {"owner": "ml", "kind": "express", "zone": "use1-az4", "storage": "standard"}),
                  ("high-speed, the key of your own", {"owner": "ml", "kind": "express", "zone": "use1-az4", "storage": "standard",
                                                       "sensitivity": "confidential"})],
    "s3_bucket_storage": [("earlier versions and uploads", {"old_version_days": "14", "upload_days": "12"}), ("archive", {"storage": "archive"})],
    "s3_bucket_tiering": [("on", {"choice": "on"}), ("off", {"choice": "off"})],
    "s3_bucket_notify": [("new files", {"event": "created", "target": f"arn:aws:sqs:us-east-1:{ACCOUNT}:reports"}),
                         ("removed files", {"event": "removed", "target": f"arn:aws:sns:us-east-1:{ACCOUNT}:alerts"})],
    "s3_bucket_cors": [("read", {"shape": "read", "origins": "https://app.example.com"}),
                       ("uploads", {"shape": "upload", "origins": "https://app.example.com"}), ("off", {"shape": "off"})],
    "s3_bucket_limit": [("a limit", {"limit_gb": "900"}), ("off", {"limit_gb": "off"})],
    "s3_bucket_table_bucket": [("the least", {"name": "round-walk-lake", "owner": "sales", "environment": "dev"}),
                               ("with analytics", {"name": "round-walk-lake", "owner": "sales", "environment": "dev", "analytics-us-east-1": "yes"})],
    "s3_bucket_table_namespace": [("one", {"namespaces": "reports"})],
    "s3_bucket_table_maintenance": [("other days", {"choice": "on", "unreferenced_days": "5"}), ("off", {"choice": "off"})],
}
# The Access card's rows: (what was given first, one Add access after another; then what is pressed on the person's row: a
# level by its words, or Remove; or None: the last Add access is the press itself).
READ, KEEP = {"level": "read"}, {"level": "read-write", "other_levels": "keep"}
ON_ROW: list[tuple[str, list[dict[str, str]], str | None]] = [
    *((f"Read to {to}", [READ], to) for to in ("Write", "Read/write", "Admin")), ("Admin to Read", [{"level": "admin"}], "Read"),
    ("Remove", [READ], "Remove"), ("Read on a folder to Write", [{"level": "read", "folder": "reports"}], "Write"),
    ("Remove Read on a folder", [{"level": "read", "folder": "reports"}], "Remove"),
    ("Read, then Read/write: Replace it", [READ, {"level": "read-write"}], None), ("Read, then Read/write: Keep both", [READ, KEEP], None),
    ("both kept, to Admin", [READ, KEEP], "Admin"), ("both kept, Remove one", [READ, KEEP], "Remove")]
# How many rows the person has afterwards, where it is not one.
ROWS_LEFT = {"Remove": 0, "Remove Read on a folder": 0}
# The same pages after a switch in Settings > S3 a normal install can flip: (the row's words, the section, the switch,
# its new value, then the presses to make with it: a page address and, for a form, the button's key and the answers).
# "@Name": the choice of Who whose label starts so.
BUCKET, POINT = "shop-prod-use1-w7c2", "crm-prod-use1-k3x9/access-points/sales-finance"
SWITCHED: list[tuple[str, str, str, Any, list[tuple[str, str, str, dict[str, str]]]]] = [
    ("the Owner list on", "Owner list", "owner_directory", True, [
        (f"/v1/pages/buckets/{BUCKET}/who", "", "", {}),
        (f"/v1/pages/buckets/{BUCKET}/who", "add", "read, a person of the sign-in list", {"who": "@Ana Ruiz", "level": "read"}),
        (f"/v1/pages/buckets/{BUCKET}/who", "add", "read/write, a group of the sign-in list", {"who": "@Data engineers", "level": "read-write"}),
        (f"/v1/pages/buckets/{POINT}", "grant", "a person of the sign-in list", {"who": "@Hana Sato"})]),
    ("request numbers not offered", "Numbers and costs", "request_metrics_offer", False, [
        ("/v1/pages/request-metrics", "", "", {}),
        (f"/v1/pages/buckets/{BUCKET}", "", "", {})]),
    ("your own key for every bucket", "Rules for every bucket", "kms_everywhere", True, [
        (f"/v1/pages/buckets/{BUCKET}", "change", "the key of your own", {"sensitivity": "confidential"})]),
]


# ------------------------------------------------------------------------------------------------- the install

class Install:
    """The service with the role enforced, on one port; started again after each change, so every press meets the
    made-up account as it was made. Its calls file says what the role refused."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.port = folder, free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.calls = folder / "calls.jsonl"
        self.home = folder / TOOL
        self.home.mkdir()
        self.server: Server | None = None
        self.starts = 0

    def start(self) -> None:
        self.starts += 1
        argv = [sys.executable, str(HERE / "enforced_role.py"), "--port", str(self.port), "--calls", str(self.calls),
                "--plugin-id", TOOL, *(["--no-role"] if CONTROL else [])]
        self.server = Server(TOOL, argv, self.folder, offline_env(self.home, PYTHONPATH=str(HERE)))
        self.server.ready(self.url + "/v1/health")

    def stop(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None

    def again(self) -> None:
        self.stop()
        self.start()

    def mark(self) -> int:
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def refused_since(self, mark: int) -> tuple[list[str], list[str]]:
        """The calls the role did not allow since the mark, each once, as "action on resource (why)": those made for
        a page, form, plan or apply, and the rest (the console's own polling of Needs you and status, the background)."""
        lines = self.calls.read_text().splitlines()[mark:] if self.calls.exists() else []
        mine, rest = set(), set()
        for c in (json.loads(line) for line in lines):
            if c.get("verdict") not in (None, "allowed"):
                pressed = re.match(r"(GET /v1/(pages|forms)|POST /v1/(plan|apply))", c.get("during") or "")
                (mine if pressed else rest).add(f"{c['action']} on {c['resource']} ({c['verdict']}: {c['why']})")
        return sorted(mine), sorted(rest - mine)


@pytest.fixture(scope="module")
def install(tmp_path_factory) -> Iterator[tuple[Install, dict[str, str]]]:
    import subprocess
    folder = tmp_path_factory.mktemp("press-b")
    plugins = folder / "plugins"
    plugins.mkdir()
    made, console = Install(folder), None
    cache = subprocess.run(["uv", "cache", "dir"], capture_output=True, text=True, check=True).stdout.strip()
    try:
        made.start()
        (plugins / f"{TOOL}.json").write_text(json.dumps({"id": TOOL, "base_url": made.url}))
        home, port = folder / "console", free_port()
        home.mkdir()
        console = Server("console", ["uv", "run", "--offline", "--no-project", "--with-requirements", "requirements-dev.txt",
                                     "python", "-m", "tidewater_console"], folder, offline_env(
            home, UV_CACHE_DIR=cache, TIDEWATER_CONSOLE_MODE="sample", TIDEWATER_CONSOLE_PORT=str(port),
            TIDEWATER_CONSOLE_PLUGINS_DIR=str(plugins), TIDEWATER_CONSOLE_SAMPLE_TOOL="off",
            TIDEWATER_CONSOLE_HELPER_URL="off", TIDEWATER_CONSOLE_SESSION_KEY_FILE=str(home / "session.key")), cwd=CONSOLE)
        console.ready(f"http://127.0.0.1:{port}/healthz")
        yield made, {TOOL: made.url, "console": f"http://127.0.0.1:{port}"}
    finally:
        made.stop()
        if console is not None:
            console.stop()


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        at = os.environ.get("TW_S3_TEST_BROWSER", "")
        b = p.chromium.connect_over_cdp(at) if at else p.chromium.launch()
        yield b
        b.close()


# ------------------------------------------------------------------------------------------------- what there is to press

def bucket_of(source: str) -> str:
    parts = urlsplit(source).path.split("/")
    return parts[4] if len(parts) > 4 and parts[3] == "buckets" else ""


def presses(base: str) -> list[dict[str, Any]]:
    """Every press of this part the tool offers now, from its own JSON: a page to look at, a button that goes straight
    to a plan, or a form in each way it is filled in. In the order a person meets them, the ones that take away last."""
    ways = steps_to(base)
    names = sorted({bucket_of(a) for a in ways} - {""})
    out: list[dict[str, Any]] = []

    def add(group: str, source: str, button: str = "", action: dict[str, Any] | None = None, variant: str = "",
            answers: dict[str, str] | None = None) -> None:
        bucket = bucket_of(source)
        page = urlsplit(source).path.removeprefix(f"/v1/pages/buckets/{bucket}").strip("/") or "the bucket's page"
        if not bucket:
            page = urlsplit(source).path.removeprefix("/v1/pages/")
        name = " > ".join(x for x in (bucket, page, button) if x) + (f" [{variant}]" if variant else "")
        out.append({"name": name, "group": group, "source": source, "bucket": bucket, "page": page, "button": button,
                    "action": action, "variant": variant, "answers": answers or {}})

    def actions(group: str, source: str, doc: dict[str, Any], keys: dict[str, str] | None = None) -> None:
        for action in doc.get("actions") or []:
            if keys is not None and action.get("key") not in keys:
                continue
            g = keys[action["key"]] if keys is not None else group
            if action.get("form"):
                form = urlsplit(action["form"]).path.rsplit("/", 1)[-1]
                for variant, answers in VARIANTS.get(form, [("as it opens", {})]):
                    if "target" in answers and re.search("-euw1-|-eu-west-1$", bucket_of(source)):      # a queue in the bucket's region
                        answers = answers | {"target": answers["target"].replace("us-east-1", "eu-west-1")}
                    other = next((n for n in names if n != bucket_of(source) and "--x-s3" not in n), "")
                    add(g, source, action["label"], action, variant, {k: other if v == "@other" else v for k, v in answers.items()})
            else:
                add(g, source, action["label"], action)

    for source, (_, _, steps, doc) in ways.items():
        bucket, path = bucket_of(source), urlsplit(source).path
        if not bucket:
            continue
        rest = path.removeprefix(f"/v1/pages/buckets/{bucket}").strip("/")
        if not rest:
            add("The bucket's page", source)
            actions("", source, doc, ON_BUCKET)
        elif rest in SUB_PAGES or rest.startswith("access-points/"):
            add("Access", source)
            actions("Access", source, doc)
    # Every other page and button the tool offers, so that none is left unpressed.
    pressed = {(p["source"], (p["action"] or {}).get("key")) for p in out}
    for source, (_, _, _, doc) in ways.items():
        if (source, None) not in pressed:
            asked = parse_qs(urlsplit(source).query)          # Files: the bucket's own link names the region, then folder by folder
            add("The rest", source, variant=f"folder {asked['prefix'][0]}" if "prefix" in asked else "from the bucket's page" if
                "/files" in source and "region" in asked else "")
        others = {a["key"]: "The rest" for a in doc.get("actions") or [] if (source, a["key"]) not in pressed}
        actions("", source, doc, others)
        for at in doc.get("rows") or []:
            if at.get("action"):
                add("The rest", source, at["action"]["label"], at["action"], f"on the row of {at['title']}")
                out[-1]["list_row"] = at["title"]
    # The Access card's rows, after an Add access: the level list and Remove.
    for bucket in (BUCKET, "ledger-prod-use1-f2a8"):         # standard encryption, and a key of its own
        for whom, who in (("a role", ROLE), ("a single user", USER)):
            for words, first, then in ON_ROW:
                out.append({"name": f"{bucket} > who > a row [{words}, {whom}]", "group": "Access", "source": f"/v1/pages/buckets/{bucket}/who",
                            "bucket": bucket, "page": "who", "button": then or "Add access", "action": None, "variant": f"{words}, {whom}",
                            "answers": {}, "on_row": {"who": who, "first": first, "then": then, "left": ROWS_LEFT.get(words, 2 if "Keep both" in words else 1)}})
    for page, group in (("request-metrics", "Request numbers"), ("tips", "Request numbers")):
        doc = get(base + f"/v1/pages/{page}")
        add(group, f"/v1/pages/{page}")
        if page == "tips":
            doc = {"actions": [a for a in doc.get("actions") or [] if (a.get("plan") or {}).get("action") == "metrics"]}
        actions(group, f"/v1/pages/{page}", doc)
    add("Nightly check", "/v1/pages/check")
    for item in get(base + "/v1/needs")["items"]:
        for choice in item.get("choices") or [{"label": (item.get("action") or {}).get("label", "Answer")}]:
            out.append({"name": f"Home > Needs you > {item['title']} [{choice['label']}]", "group": "Nightly check",
                        "source": "", "bucket": "", "page": "Home", "button": "Answer", "action": None,
                        "variant": choice["label"], "answers": {}, "needs": item["title"]})
    for section in get(base + "/v1/plugin.json")["settings"]["sections"]:
        out.append({"name": f"Settings > Edit {section['label']} [saved as it is]", "group": "Settings", "source": "",
                    "bucket": "", "page": "Settings", "button": f"Edit {section['label']}", "action": None,
                    "variant": "saved as it is", "answers": {}, "section": section["label"]})
    for words, section, key, value, then in SWITCHED:
        switch = {"section": section, "key": key, "value": value}
        out.append({"name": f"Settings > Edit {section} [{words}]", "group": "Settings", "source": "", "bucket": "",
                    "page": "Settings", "button": f"Edit {section}", "action": None, "variant": words, "answers": {},
                    **switch})
        for source, action_key, variant, answers in then:
            if address(source) not in ways and not source.startswith(("/v1/pages/request-metrics", "/v1/pages/tips")):
                continue
            doc = ways[address(source)][3] if address(source) in ways else get(base + source)
            action = next((a for a in doc.get("actions") or [] if a.get("key") == action_key), None) if action_key else None
            if action_key and action is None:
                continue
            add(f"With {words}", source, action["label"] if action else "", action, variant, answers)
            out[-1]["name"] += f" (with {words})"
            out[-1]["before"] = switch
    twice = sorted(n for n, times in Counter(p["name"] for p in out).items() if times > 1)
    assert not twice, f"presses of one name, of which only the last would be compared: {twice}"
    # Looking first, then what adds or changes, then what takes away.
    takes = re.compile(r"^(Remove|Turn off)|\[(off|any network|Not now)\]$")
    out.sort(key=lambda p: ("before" in p or p["page"] == "Settings", bool(p["button"]),
                            bool(takes.search(p["button"] + (f" [{p['variant']}]" if p["variant"] else "")))))
    return out


# ------------------------------------------------------------------------------------------------- pressing

# How a person gets to the pages that are not under a bucket: the Overview's button, by its label.
FROM_OVERVIEW = {"request-metrics": "Turn on for another bucket", "tips": "See the tips"}


class NotOffered(Exception):
    """The page has no such button for this bucket or with these settings: said in the row, not a fault by itself."""


def save_setting(s: Screen, section: str, key: str = "", value: Any = None) -> str:
    """Settings > S3: Edit the section, set one field when given, Save. "" when it saved, else what the card says."""
    from playwright.sync_api import TimeoutError as Late
    s.go(f"/settings/tools/{TOOL}")
    s.page.get_by_role("main").get_by_role("button", name=f"Edit {section}", exact=True).click()
    s.card.get_by_role("button", name="Save", exact=True).wait_for()
    if key:
        at = s.card.locator(f"#pf-{key}")
        if isinstance(value, bool):
            if at.get_attribute("type") == "checkbox":
                at.set_checked(value)
            elif (at.get_attribute("aria-checked") == "true") != value:
                at.click()
        else:
            at.fill(str(value))
    s.card.get_by_role("button", name="Save", exact=True).click()
    try:
        s.page.get_by_role("dialog").wait_for(state="detached", timeout=WAIT)
    except Late:
        return words_of(s.card)
    return ""


def answer_need(s: Screen, title: str, choice: str) -> Any:
    """Home > Needs you: press the answer on the question's row, or the question's own button and the answer on the card it opens."""
    from playwright.sync_api import TimeoutError as Late
    s.go("/")
    s.page.get_by_text(title, exact=True).first.wait_for()
    item = next(i for i in s.tool_doc("/v1/needs")["items"] if i["title"] == title)
    if need_button(s, title, choice).count():
        need_button(s, title, choice).click()
        # A question with a suggested answer opens its card first; Answer there leads to the plan.
        answer = s.card.get_by_role("button", name="Answer", exact=True)
        with contextlib.suppress(Late):
            answer.or_(s.card.get_by_role("button", name="Cancel", exact=True)).first.wait_for(timeout=3000)
        if answer.count():
            answer.click()
    else:
        need_button(s, title, item["button"]).click()
        s.card.get_by_role("button", name=choice, exact=True).click()
    return s.page.get_by_test_id("need-row").filter(has_text=title).first


def open_page(s: Screen, ways: dict[str, Any], press: dict[str, Any]) -> Any:
    """Goes to the page the way a person does; gives back the part of the screen it is drawn in."""
    source = press["source"]
    if press["page"] == "check":
        s.go(f"/agents/{TOOL}/{TOOL}-check")
        return s.page.get_by_role("main")       # its tabs are pressed where the row's words are read (one)
    if press["page"] in FROM_OVERVIEW:
        s.tab(f"{TOOL}-overview")
        button = s.page.get_by_role("main").get_by_role("button", name=re.compile(re.escape(FROM_OVERVIEW[press["page"]])))
        if not button.count():
            raise NotOffered(f"The Overview has no button {FROM_OVERVIEW[press['page']]!r}.\n" + words_of(s.page.get_by_role("main")))
        button.first.click()
        s.card.get_by_role("heading").first.wait_for()
        s.settled()
        return s.card
    tab, title, steps, _ = ways[address(source)]
    s.tab(tab)
    Walk(s, set()).reopen(title, steps)
    return s.card if steps else s.page.get_by_role("main")


def words_of(part: Any) -> str:
    return re.sub(r"\n{2,}", "\n", part.inner_text()).strip()


def troubles(words: str) -> list[str]:
    # The made-up account has no change history to read, and every page that shows it says so rightly.
    return sorted({m.group(0).strip() for m in TROUBLE.finditer(words) if PARTIAL_TRAIL not in m.group(0)})


def one(s: Screen, made: Install, base: str, press: dict[str, Any], pictures: Path) -> dict[str, Any]:
    """One press, to its end. The row says how it ended:
    opened | done | saved | answered | nothing to change | declined (no plan: the form or the card says why) | failed (after the yes) |
    not offered | plan with no way on | stuck (nothing came within the wait) | broken (the walk itself)."""
    from playwright.sync_api import TimeoutError as Late
    row = {k: press[k] for k in ("name", "group", "bucket", "page", "button", "variant")}
    row.update(answers=press["answers"], end="", words="", says=[], refused=[], around=[], answered=[], http=[], picture="")
    s.trouble, s.where, s.may_change = [], press["name"], True
    changed = False
    plan = s.page.get_by_role("dialog").last.get_by_label("The plan", exact=True)
    try:
        if before := press.get("before"):       # a switch in Settings first, pressed as a person presses it
            changed = True
            if said := save_setting(s, before["section"], before["key"], before["value"]):
                row["end"], row["words"] = "broken", f"the setting before it did not save: {said}"
        # Read now, so that nothing the walk itself asks the tool is taken for something the press asked.
        ways = steps_to(base) if press["source"] and press["page"] not in ("check", *FROM_OVERVIEW) else {}
    except Exception as e:  # noqa: BLE001
        row["end"], row["words"], ways = "broken", f"{type(e).__name__}: {str(e)[:400]}", {}
    mark = made.mark()
    answered: list[str] = row["answered"]

    def keep(r: Any) -> None:
        """What the tool answered a plan or an apply with, as the console got it."""
        if r.url.endswith(("/plan", "/apply")):
            try:
                doc = r.json()
            except Exception:  # noqa: BLE001 - not JSON: the status alone
                doc = {}
            said = {k: doc[k] for k in ("status", "message", "detail", "problems") if doc.get(k)}
            said.update({k: v for k, v in (doc.get("result") or {}).items() if k in ("status", "message", "differences") and v}
                        if isinstance(doc.get("result"), dict) else {})
            answered.append(f"{r.url.rsplit('/', 1)[-1]} {r.status}: {json.dumps(said)}"[:900])

    def send_form(action: dict[str, Any], answers: dict[str, str]) -> None:
        """The open form filled in and sent; an answer it does not offer ends the row as "not offered"."""
        form = s.tool_doc(action["form"])
        unfold(s)
        if "object_lock" in answers:        # New bucket keeps it locked
            unlock(s)
        answer_asked_tags(s)
        for field in form["fields"]:
            if field["kind"] == "hidden" or field["key"] not in answers:
                continue
            value = answers[field["key"]]
            if value.startswith("@"):       # a pick by the words a person sees
                value = next((str(c["value"]) for c in field.get("choices") or []
                              if str(c.get("label", "")).startswith(value[1:])), value)
            offered = [str(c["value"]) for c in field.get("choices") or []]
            if field["kind"] == "choice" and offered and value not in offered and not field.get("allow_other"):
                row["end"] = "not offered"
                row["words"] = (f"{field['label']}: {value.lstrip('@')} is not among "
                                f"{[c.get('label', c['value']) for c in field['choices']]}\n" + words_of(s.card))
                return
            fill(s, field, value)
        s.card.locator("button[type=submit]").click()

    def on_row(what: dict[str, Any]) -> None:
        """Add access as often as asked, then the press on the person's row; the card must say afterwards what was picked."""
        for n, answers in enumerate(what["first"]):
            doc = s.tool_doc(press["source"])
            open_page(s, ways, press).get_by_role("button", name="Add access", exact=True).last.click()
            s.settled()
            send_form(doc["access"]["add"], {"who": what["who"], **answers})
            if not row["end"]:
                row.update(_finish(s, plan))
            if row["end"] != "done" or (what["then"] is None and n == len(what["first"]) - 1):
                break
            row["end"] = ""
        if row["end"] in ("", "done") and what["then"]:
            rows = s.tool_doc(press["source"])["access"]["rows"]
            theirs = next(r for r in rows if what["who"] in str(r.get("details")))
            line = open_page(s, ways, press).get_by_role("list", name="Who has access", exact=True).get_by_role("listitem").nth(rows.index(theirs))
            if what["then"] == "Remove":
                action = theirs["remove"]
                line.get_by_role("button", name=remove_name(rows, theirs)).click()
            else:
                action = next((v["action"] for v in theirs.get("levels") or [] if v["label"] == what["then"] and v.get("action")), None)
                if action is None:
                    raise NotOffered(f"The row's list has no {what['then']} to pick: {theirs}")
                line.get_by_role("button", name=re.compile(f"^Level for {re.escape(row_name(rows, theirs))}: ")).click()
                s.page.get_by_role("menuitemradio", name=what["then"], exact=True).click()
            card_open(s, action)
            s.settled()
            row.update(_finish(s, plan))
        if row["end"] == "done":
            left = [r for r in s.tool_doc(press["source"])["access"]["rows"] if what["who"] in str(r.get("details"))]
            row["left"] = [(r["level"], r.get("about"), r.get("note")) for r in left]
            wanted = {v["value"] for r in left for v in r.get("levels") or [] if v["label"] == what["then"]}
            if len(left) != what["left"] or (wanted and what["then"] != "Remove" and left[0]["level"] not in wanted):
                row["end"] = "done, but the card says otherwise"

    s.page.on("response", keep)
    try:
        action = press["action"]
        if row["end"]:
            pass
        elif press.get("on_row"):
            changed = True
            on_row(press["on_row"])
        elif press.get("section"):
            changed = True
            said = save_setting(s, press["section"], press.get("key", ""), press.get("value"))
            s.go(f"/settings/tools/{TOOL}")
            row["end"], row["words"] = ("declined", said) if said else ("saved", words_of(s.page.get_by_role("main")))
        elif press.get("needs"):
            block = answer_need(s, press["needs"], press["variant"])
            gone = s.page.get_by_text(press["needs"], exact=True)
            for _ in range(WAIT // 250):
                if s.page.get_by_role("dialog").count() or not gone.count():
                    break
                s.page.wait_for_timeout(250)
            if not s.page.get_by_role("dialog").count():
                row["end"] = "answered" if not gone.count() else "stuck"
                row["words"] = words_of(block) if gone.count() else "The question is gone from Home."
                changed = True
            else:
                row.update(_finish(s, plan))
                changed = row["end"] in ("done", "failed")
        elif action is None:
            part = open_page(s, ways, press)
            row["end"], row["words"] = "opened", words_of(part)
            for n in range(part.get_by_role("tab").count() if press["page"] == "check" else 0):
                part.get_by_role("tab").nth(n).click()          # Summary, How it works, Activity
                s.settled()
                row["words"] += f"\n[tab {part.get_by_role('tab').nth(n).inner_text()}]\n" + words_of(part)
            if not row["words"]:
                row["end"] = "empty"
        else:
            part = open_page(s, ways, press)
            if press["page"] != "request-metrics":          # there the Overview's button opened the form already
                button = button_of(part, ways[address(press["source"])][3] if address(press["source"]) in ways else {}, action)
                if press.get("list_row"):
                    button = part.get_by_role("listitem").or_(part.get_by_role("row")).filter(has_text=press["list_row"]).get_by_role("button", name=action["label"], exact=True)
                if not button.count():
                    raise NotOffered(f"The page has no button {action['label']!r}.\n" + words_of(part))
                button.last.click()
            card_open(s, action)
            s.settled()
            if action.get("form"):
                send_form(action, press["answers"])
            if not row["end"]:
                row.update(_finish(s, plan))
                changed = changed or row["end"] in ("done", "failed")
    except NotOffered as e:
        row["end"], row["words"] = "not offered", str(e)
    except Late as e:
        row["end"] = "stuck"
        row["words"] = (words_of(s.card) if s.page.get_by_role("dialog").count() else words_of(s.page.get_by_role("main"))) \
            + f"\n[waited {WAIT // 1000} s: {str(e).splitlines()[0][:160]}]"
    except Exception as e:  # noqa: BLE001 - the walk goes on; the row says what broke
        row["end"], row["words"] = "broken", f"{type(e).__name__}: {str(e)[:400]}"
    s.page.remove_listener("response", keep)
    row["says"] = troubles(row["words"])
    row["refused"], row["around"] = made.refused_since(mark)
    row["http"] = sorted({t.split(": ", 1)[-1] for t in s.trouble if re.search(r": \d{3} /", t)})
    row["browser"] = sorted({t.split(": ", 1)[-1][:300] for t in s.trouble if not re.search(r": \d{3} /", t)})
    if row["end"] not in ("opened", "done", "saved", "answered", "nothing to change", "not offered") or row["says"] or row["refused"] or row["http"]:
        row["picture"] = re.sub(r"[^a-z0-9]+", "-", press["name"].lower()).strip("-")[:150] + ".png"
        try:
            s.page.screenshot(path=str(pictures / row["picture"]), full_page=False)
        except Exception:  # noqa: BLE001 - a picture is extra
            row["picture"] = ""
    try:
        s.close_cards()
    except AssertionError:
        s.page.goto(s.urls["console"] + "/app/")
    if changed:
        made.again()
    return row


def _finish(s: Screen, plan: Any) -> dict[str, Any]:
    """From a pressed button or a sent form to the end: the plan, the yes, and what is read back."""
    out: dict[str, Any] = {}
    same = s.card.get_by_text(re.compile("^Nothing to change"))
    plan_on(s, same)
    s.settled()
    out["words"] = words_of(s.card)
    if same.count() and not plan.count():
        out["end"] = "nothing to change"
    elif not plan.count():
        out["end"] = "declined"
    else:
        out["plan"] = out["words"]
        go = s.card.get_by_role("button").last
        if name := name_to_type(s, out["words"]):
            out["typed"] = name
            s.card.locator("#pf-confirm").fill(name)
        if go.is_disabled():
            out["end"] = "plan with no way on"
        else:
            go.click()
            close = s.card.locator("button", has_text=re.compile("^Close$")).last
            close.or_(s.card.get_by_role("alert")).first.wait_for(timeout=WAIT)
            s.settled()
            s.page.wait_for_timeout(200)
            out["words"] = words_of(s.card)
            out["end"] = "done" if DONE.search(out["words"]) else "failed"
    return out


def short(row: dict[str, Any]) -> dict[str, Any]:
    """What a row is compared by: how it ended, what the role refused (the action only) and whether trouble was said."""
    return {"end": row["end"], "refused": sorted({r.split(" on ")[0] for r in row["refused"]}), "says": len(row["says"]) > 0}


def test_every_button_of_part_b_with_the_setup_files_role_enforced(install, browser, tmp_path_factory):
    made, urls = install
    out = Path(os.environ.get("TW_S3_PRESS_OUT") or tmp_path_factory.mktemp("press-b-rows"))
    pictures = out / "pictures"
    pictures.mkdir(parents=True, exist_ok=True)
    todo = [p for p in presses(made.url) if not ONLY or re.search(ONLY, p["name"])]
    assert todo, "nothing to press"
    context = browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
    away: list[str] = []
    context.route("**/*", lambda route: route.continue_() if urlsplit(route.request.url).hostname == "127.0.0.1"
                  else (away.append(route.request.url), route.abort()))
    s = Screen(context.new_page(), urls, TOOL)
    s.page.set_default_timeout(WAIT)
    rows = []
    started = time.time()
    try:
        for n, press in enumerate(todo):
            rows.append(one(s, made, made.url, press, pictures))
            (out / "rows.json").write_text(json.dumps({"control": CONTROL, "rows": rows}, indent=1))
            print(f"[{n + 1}/{len(todo)} {time.time() - started:.0f}s] {rows[-1]['end']:<10} {press['name']}", flush=True)
    finally:
        context.close()
        if made.calls.exists():
            (out / "calls.jsonl").write_text(made.calls.read_text())
    assert not away, f"the pages asked another machine: {away[:5]}"
    asked = [r["name"] for r in rows if r.get("typed") and "analytics" in r["name"]]
    assert not asked, f"a name has to be typed again for analytics: {asked}"
    found = {r["name"]: short(r) for r in rows}
    if os.environ.get("TW_S3_PRESS_WRITE") and not ONLY and not CONTROL:
        EXPECTED.write_text(json.dumps(found, indent=1, sort_keys=True) + "\n")
    if ONLY or CONTROL:
        return
    expected = json.loads(EXPECTED.read_text())
    new = [f"{n}: {found[n]}" for n in sorted(set(found) - set(expected))]
    gone = sorted(set(expected) - set(found))
    other = [f"{n}: listed {expected[n]}, now {found[n]}" for n in sorted(set(found) & set(expected)) if found[n] != expected[n]]
    assert not (new or gone or other), "\n".join(
        ["presses not on the list:", *new, "listed, not there to press now:", *gone, "ended another way than listed:", *other])
