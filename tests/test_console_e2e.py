"""The S3 pages in the real console, in a real browser, as a person uses them.

tw-s3 serve --sample is plugged into a throwaway Tidewater console in sample mode, and a browser presses everything:
every tab, every row, every link button and card, every form, every action button, each tile, pop-up and switch of the
Overview, Settings and Needs you. What the tool links to (read from its own JSON) must equal what the browser opened,
so a page nobody can reach fails by name, as does a button to nowhere, a browser error, a failed request or a
technical word on a page. A second sample service is there to be changed: every form is filled in, planned and
applied there, and so is each kind of button that plans without a form.

Offline: made-up data, no AWS keys, the servers' way out is a closed port, and the browser may ask only this machine.
Needs a built console and Playwright, so it is skipped unless TW_S3_TEST_CONSOLE names the console's folder; run it
with scripts/console-e2e.sh (CI does)."""

from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from test_sample_pages import FORM_CASES
from tidewater_s3.web import FORM_KEYS

CONSOLE = os.environ.get("TW_S3_TEST_CONSOLE", "")
pytestmark = pytest.mark.skipif(not CONSOLE, reason="needs a built console: scripts/console-e2e.sh")

LOOK, CHANGE = "s3-sample", "s3-changes"     # one sample service to look at, one to change
# Pages the tool links to that this console cannot show yet, and why. One that becomes reachable fails the test, so the
# line is taken out then.
NOT_YET: dict[str, str] = {}
# Forms no button of the tool's own list pages opens. The one for a role or account by its ARN is kept for callers of the service
# (people use Add access), request numbers are the Overview's (test_the_card_that_turns_request_numbers_on), and the form for one
# thing's tags is opened by the console's own page Settings > Tags (test_sample_pages.py plans it).
NO_BUTTON = {"s3_bucket_grant", "s3_bucket_metrics", "tags"}
# Plans the tool declines as things stand, each in words that say what to do first.
NOT_EMPTY_BY_COUNT = re.compile(r"It is not empty, by S3's last daily count")
DECLINED = re.compile(r"It is not empty: it holds objects|It still gives access through \d+ grants?; remove (it|them) |"
                      r"First remove the access given with Tidewater\.|S3 is emptying this bucket, so nothing else on it can be changed now")
TECHNICAL = re.compile(r"Traceback|HTTP \d{3}|KeyError|Exception|undefined|\[object Object\]|\bNaN\b")
# "they cannot open them" is said of files a person gets no access to: a plan's own sentence, nothing broken.
BROKEN = re.compile(r"could not (draw|be shown|be read|read)|(?<!they )cannot (read|open)|does not follow|not plugged in|"
                    r"not answering|Not here", re.IGNORECASE)
# Settings > the tool, "Buckets you already have": where Choose a bucket leads, and the words on the way to one bucket's form.
CHOOSE_SOME, PICK, MANAGE_ONE = "Choose some of them", re.compile("^Choose ([a-z0-9.-]+)$"), "Manage 1 bucket"
EDIT_NAME = re.compile("^Edit( the .+)?$")          # the suggested name's button, which says whose name it is
# What a change that was read back as planned says; managing a bucket, stopping it and deleting it have their own agreed words.
DONE = re.compile(r"Read back after the change: as planned\.|Tidewater now manages this bucket\.|Tidewater no longer manages this bucket\.|"
                  r"The bucket is deleted\.")
WAIT = 15_000


# ------------------------------------------------------------------------------------------------- the two servers

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def offline_env(home: Path, **more: str) -> dict[str, str]:
    """No cloud keys or settings of this machine, and a closed port as the only way out."""
    drop = ("AWS_", "AZURE_", "GOOGLE_", "CLOUDSDK_", "TW_S3_", "TIDEWATER_", "VIRTUAL_ENV")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    env.update(HOME=str(home), AWS_EC2_METADATA_DISABLED="true", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1",
               PYTHONDONTWRITEBYTECODE="1", **{k: "http://127.0.0.1:9" for k in ("HTTPS_PROXY", "https_proxy",
                                                                                "HTTP_PROXY", "http_proxy")})
    return env | more


class Server:
    def __init__(self, name: str, argv: list[str], folder: Path, env: dict[str, str], cwd: str | None = None) -> None:
        self.name, self.log = name, folder / f"{name}.log"
        with self.log.open("wb") as out:
            self.process = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, env=env, cwd=cwd,
                                            start_new_session=True)

    def ready(self, url: str) -> None:
        for _ in range(240):
            if self.process.poll() is not None:
                break
            try:
                get(url)
                return
            except (urllib.error.URLError, OSError):
                time.sleep(0.25)
        pytest.fail(f"{self.name} did not start:\n{self.log.read_text(errors='replace')[-3000:]}")

    def stop(self) -> None:
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGINT)     # as Ctrl-C: the sample takes its made-up folder away
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)


@pytest.fixture(scope="module")
def servers(tmp_path_factory) -> Iterator[dict[str, str]]:
    folder = tmp_path_factory.mktemp("console-e2e")
    plugins, running, urls = folder / "plugins", [], {}
    plugins.mkdir()
    cache = subprocess.run(["uv", "cache", "dir"], capture_output=True, text=True, check=True).stdout.strip()
    try:
        for tool in (LOOK, CHANGE):
            home, port = folder / tool, free_port()
            home.mkdir()
            server = Server(tool, [sys.executable, "-m", "tidewater_s3.cli", "serve", "--sample", "--open", "--port", str(port)],
                            folder, offline_env(home, **({} if tool == LOOK else
                                                           {"TW_S3_PLUGIN_ID": tool, "TW_S3_OVERVIEW_D": "false"})))
            running.append(server)
            urls[tool] = f"http://127.0.0.1:{port}"
            server.ready(urls[tool] + "/v1/health")
            (plugins / f"{tool}.json").write_text(json.dumps({"id": tool, "base_url": urls[tool]}))
        home, port = folder / "console", free_port()
        home.mkdir()
        console = Server("console", ["uv", "run", "--offline", "--no-project", "--with-requirements", "requirements-dev.txt",
                                     "python", "-m", "tidewater_console"], folder, offline_env(
            home, UV_CACHE_DIR=cache, TIDEWATER_CONSOLE_MODE="sample", TIDEWATER_CONSOLE_PORT=str(port),
            TIDEWATER_CONSOLE_PLUGINS_DIR=str(plugins), TIDEWATER_CONSOLE_SAMPLE_TOOL="off",
            TIDEWATER_CONSOLE_HELPER_URL="off", TIDEWATER_CONSOLE_SESSION_KEY_FILE=str(home / "session.key")), cwd=CONSOLE)
        running.append(console)
        urls["console"] = f"http://127.0.0.1:{port}"
        console.ready(urls["console"] + "/healthz")
        yield urls
    finally:
        for server in running:
            server.stop()


# ------------------------------------------------------------------------------------------------- the browser

class Screen:
    """The console in a browser, with everything that went wrong in it kept."""

    def __init__(self, page: Any, urls: dict[str, str], tool: str) -> None:
        self.page, self.urls, self.tool = page, urls, tool
        self.trouble: list[str] = []
        self.opened: set[str] = set()         # the tool's addresses the browser asked for
        self.hrefs: dict[str, str] = {}       # every link drawn, and where first
        self.may_change = False               # set by the tests that make changes; looking around must never make one
        self.where = "start"
        self.missing: list[tuple[str, str]] = []      # each 404 for a page of the tool: the page, and the line that says so
        self.gone: set[str] = set()                   # the pages of what this test deleted
        page.set_default_timeout(WAIT)
        page.on("pageerror", lambda e: self.trouble.append(f"{self.where}: {e}"))
        page.on("console", lambda m: self.trouble.append(f"{self.where}: {m.text}")
                if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
        page.on("response", self._answer)
        page.on("request", lambda r: self.trouble.append(f"{self.where}: a change was sent while only looking")
                if r.url.endswith(("/apply", "/answer")) and not self.may_change else None)

    def _answer(self, r: Any) -> None:
        at = urlsplit(r.url)
        start = f"/api/v1/plugins/{self.tool}/"
        if at.path.startswith((start + "pages/", start + "forms/")):
            self.opened.add(address("/v1/" + at.path.removeprefix(start) + (f"?{at.query}" if at.query else "")))
        # The console asks who is signed in before the sample sign-in (401). A plan the tool declines is judged by
        # the words on its card.
        if r.status == 404 and at.path.startswith(start + "pages/"):
            self.missing.append((address("/v1/" + at.path.removeprefix(start)), f"{self.where}: 404 {at.path}"))
        elif r.status >= 400 and at.path != "/api/v1/me" and not at.path.endswith("/plan"):
            self.trouble.append(f"{self.where}: {r.status} {at.path}")

    def went_wrong(self) -> list[str]:
        """All the trouble. The console asks once more for the page of what was just deleted, and S3 rightly says 404; on a busy
        computer that comes after the next press. So it is excused by the page, whenever it comes, and for no other page."""
        return self.trouble + [line for page, line in self.missing if page not in self.gone]

    def tool_doc(self, source: str) -> Any:
        return get(self.urls[self.tool] + source)

    @property
    def card(self) -> Any:
        return self.page.get_by_role("dialog").last

    def settled(self) -> None:
        from playwright.sync_api import expect
        expect(self.page.get_by_text(re.compile(r"^(Loading|Working out)"))).to_have_count(0)

    def go(self, path: str) -> None:
        self.page.goto(self.urls["console"] + "/app" + path)
        self.page.get_by_role("heading", level=1).first.wait_for()
        self.settled()

    def tab(self, key: str) -> None:
        self.go(f"/p/{self.tool}/{key}")

    def check(self, part: Any, rules: tuple[re.Pattern[str], ...] = (TECHNICAL, BROKEN)) -> str:
        self.settled()
        words = part.inner_text()
        for rule in rules:
            if found := rule.search(words):
                self.trouble.append(f"{self.where}: shows {words[max(0, found.start() - 60):found.end() + 60]!r}")
        for a in part.locator("a[href]").all():
            self.hrefs.setdefault(a.get_attribute("href"), self.where)
        if not words.strip():
            self.trouble.append(f"{self.where}: nothing is drawn")
        return words

    def close_cards(self) -> None:
        for _ in range(6):
            if not self.page.get_by_role("dialog").count():
                return
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(30)
        assert not self.page.get_by_role("dialog").count(), f"{self.where}: a card does not close"


def address(path: str) -> str:
    """One spelling per address, however its parts were quoted."""
    return unquote(path)


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        # A browser already running (scripts/console-e2e.sh starts one in a container where this machine lacks the
        # system libraries), else Playwright's own.
        at = os.environ.get("TW_S3_TEST_BROWSER", "")
        b = p.chromium.connect_over_cdp(at) if at else p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def screens(browser, servers) -> Iterator[Any]:
    contexts, made, away = [], [], []

    def local_only(route: Any) -> None:
        if urlsplit(route.request.url).hostname == "127.0.0.1":
            route.continue_()
        else:
            away.append(route.request.url)
            route.abort()

    def make(tool: str = LOOK, **look: Any) -> Screen:
        context = browser.new_context(**({"viewport": {"width": 1280, "height": 900}, "reduced_motion": "reduce"} | look))
        contexts.append(context)
        context.route("**/*", local_only)
        made.append(Screen(context.new_page(), servers, tool))
        return made[-1]

    yield make
    for context in contexts:
        context.close()
    assert not away, f"the pages asked another machine: {away[:5]}"
    wrong = [t for s in made for t in s.went_wrong()]
    assert not wrong, "\n".join(wrong)


# ------------------------------------------------------------------------------------------------- what the tool links to

def drawn_links(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """A page's links as the console draws them: without the one that is Check again of `who`, which has its own button there
    and none where the Access card stands in place of `who` (console contract, section 4, "Who has access")."""
    again = ((doc.get("who") or {}).get("check_again") or {}).get("open")
    return [link for link in doc.get("links") or [] if not again or link.get("open") != again]


def links_in(doc: Any, found: list[str]) -> list[str]:
    if isinstance(doc, dict):
        if doc.get("settings") is True:     # the console opens Settings in its place; the address is for one that can't
            return found
        if doc.get("access"):               # drawn in place of `who`
            doc = {k: v for k, v in doc.items() if k != "who"} | {"links": drawn_links(doc)}
        for v in doc.values():
            links_in(v, found)
    elif isinstance(doc, list):
        for v in doc:
            links_in(v, found)
    elif isinstance(doc, str) and doc.startswith(("/v1/pages/", "/v1/forms/")):
        found.append(doc)
    return found


@pytest.fixture(scope="module")
def linked(servers) -> dict[str, Any]:
    return everything(servers[LOOK])


def everything(base: str) -> dict[str, Any]:
    """Every page and form the tool's own JSON leads to, from the menu and Needs you on, by address."""
    manifest = get(base + "/v1/plugin.json")
    queue = [t["page"]["source"] for t in manifest["tabs"]] + [r["form"] for r in manifest["request_types"]]
    links_in(get(base + "/v1/needs"), queue)
    docs: dict[str, Any] = {}
    while queue:
        source = queue.pop(0)
        if address(source) in docs:
            continue
        docs[address(source)] = doc = get(base + source)
        links_in(doc, queue)
    return docs


# ------------------------------------------------------------------------------------------------- walking the pages

def rows_of(s: Screen, title: str) -> Any:
    """The rows of a list tab: a list, or a table where the tool names columns (its first row is the headings)."""
    main = s.page.get_by_role("main")
    table = main.get_by_role("table", name=title, exact=True)
    return table.locator("tbody tr") if table.count() else main.get_by_role("list", name=title, exact=True).get_by_role("listitem")


class Walk:
    """Opens every page under a list tab: its rows, the pages linked from their cards, and every action there."""

    def __init__(self, screen: Screen, done: set[str]) -> None:
        self.s, self.done = screen, done
        self.actions: Counter[str] = Counter()
        self.declined: list[str] = []

    def reopen(self, title: str, steps: list[tuple[str, int, str]]) -> None:
        """Back to the tab, then the same presses as a person: the row, then link after link."""
        self.s.close_cards()
        for kind, n, label in steps:
            if kind == "row":
                rows_of(self.s, title).nth(n).get_by_role("button").first.click()
            else:
                self.s.card.get_by_role("list", name="Links", exact=True).get_by_role("listitem").nth(n).get_by_role("button").click()
            self.s.card.get_by_role("heading", name=label, exact=True).first.wait_for()
            self.s.settled()

    def tab(self, key: str, source: str) -> None:
        self.s.where = key
        self.s.tab(key)
        doc = self.s.tool_doc(source)
        self.s.check(self.s.page.get_by_role("main"))
        self.done.add(address(source))
        assert doc["rows"], f"{key}: the sample has no rows"
        for n, row in enumerate(doc["rows"]):
            if row.get("open"):
                self.page(doc["title"], [("row", n, row["title"])], row["open"])
            if row.get("action"):
                self.act(row["action"], lambda n=n: rows_of(self.s, doc["title"]).nth(n).get_by_role("button").last, [])
        for action in doc.get("actions") or []:
            self.act(action, lambda a=action: self.s.page.get_by_role("main").get_by_role("button", name=a["label"], exact=True).first, [])

    def page(self, title: str, steps: list[tuple[str, int, str]], source: str) -> None:
        if address(source) in self.done:
            return
        self.done.add(address(source))
        self.s.where = " > ".join(label for _, _, label in steps)
        self.reopen(title, steps)
        doc = self.s.tool_doc(source)
        words = self.s.check(self.s.card)
        for part in page_words(doc):
            if part not in words:
                self.s.trouble.append(f"{self.s.where}: {part!r} is not drawn")
        for action in buttons(doc):
            self.act(action, lambda a=action: button_of(self.s.card, doc, a), steps, title)
        for n, link in enumerate(drawn_links(doc)):
            if link.get("open"):
                self.page(title, [*steps, ("link", n, link["label"])], link["open"])

    def act(self, action: dict[str, Any], button: Any, steps: list[tuple[str, int, str]], title: str = "") -> None:
        """Presses an action: its form, or its plan, opens in a card and closes again. Nothing is changed."""
        where, self.s.where = self.s.where, f"{self.s.where} > {action['label']}"
        self.reopen(title, steps)
        button().click()
        card_open(self.s, action)
        self.s.settled()
        words = self.s.check(self.s.card)
        self.actions["form" if action.get("form") else "plan"] += 1
        if action.get("form"):
            self.s.card.get_by_role("button", name="Continue").or_(self.s.card.locator("button[type=submit]")).first.wait_for()
            self.done.add(address(action["form"]))
            self.s.card.get_by_role("button", name="Cancel", exact=True).click()
        elif self.s.card.get_by_role("button", name="Cancel", exact=True).count():
            assert shows_plan(self.s, words), f"{self.s.where}: {words[:200]}"
            self.s.card.get_by_role("button", name="Cancel", exact=True).click()
        else:
            self.declined.append(f"{self.s.where}: {words}")
            self.s.close_cards()
        self.s.where = where


def page_words(doc: dict[str, Any]) -> list[str]:
    """What a page in a card must show: its Access card, its facts, or for a list without rows why it is empty."""
    if doc.get("access"):
        return card_words(doc["access"])
    if doc["kind"] == "list" and not doc.get("rows"):
        return [doc["empty"]]
    return [f["label"] for f in doc.get("facts") or []]


def card_words(access: dict[str, Any]) -> list[str]:
    """What the Access card (a page's `access`) must show: the console draws it in place of the page's facts."""
    rows = access["rows"]
    levels = [next((v["label"] for v in r.get("levels") or [] if v["value"] == r["level"]), r["level"]) for r in rows]
    return [access["title"], access["public"]["line"], *(r["name"] for r in rows), *(v[:1].upper() + v[1:] for v in levels),
            *([] if rows else [access["empty"]]), *(m["title"] for m in access["more"]["items"])]


def buttons(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """A page's actions, and on the Access card also each level another can be picked from a row's list."""
    return [*(doc.get("actions") or []), *(v["action"] for r in (doc.get("access") or {}).get("rows") or []
                                           for v in r.get("levels") or [] if v.get("action"))]


def row_name(rows: list[dict[str, Any]], r: dict[str, Any]) -> str:
    """What the console calls a row in the names of its controls: the name, and what tells it from another of that name."""
    return f"{r['name']}, {r['about']}" if sum(x["name"] == r["name"] for x in rows) > 1 and r.get("about") else r["name"]


def remove_name(rows: list[dict[str, Any]], r: dict[str, Any]) -> re.Pattern[str]:
    """The name of a row's Remove. A person with two rows of the same place has the level in it too, which tells them apart."""
    return re.compile(f"^Remove {re.escape(row_name(rows, r))}(, .+)?$")


def button_of(part: Any, doc: dict[str, Any], action: dict[str, Any]) -> Any:
    """The button of an action as the page draws it. On the Access card Remove stands on the person's row, named for them,
    and a level in the row's list, opened here; the action's own words are the heading of what it opens."""
    rows = (doc.get("access") or {}).get("rows") or []
    for n, r in enumerate(rows):
        line = part.get_by_role("list", name=doc["access"]["title"], exact=True).get_by_role("listitem").nth(n)
        if (r.get("remove") or {}).get("key") == action["key"]:
            return line.get_by_role("button", name=remove_name(rows, r))
        for v in r.get("levels") or []:
            if (v.get("action") or {}).get("key") == action["key"]:
                line.get_by_role("button", name=re.compile(f"^Level for {re.escape(row_name(rows, r))}: ")).click()
                return part.page.get_by_role("menuitemradio", name=v["label"], exact=True)
    return part.get_by_role("button", name=action["label"], exact=True).last


def tabs(servers: dict[str, str]) -> list[dict[str, Any]]:
    return get(servers[LOOK] + "/v1/plugin.json")["tabs"]


def test_every_page_form_and_button_opens(screens, servers, linked):
    """Everything the tool links to can be reached by pressing what is on the screen."""
    s = screens()
    walk = Walk(s, set())
    for tab in tabs(servers):
        if tab["page"]["kind"] == "list":
            walk.tab(tab["key"], tab["page"]["source"])
            boards(s, tab["key"], tab["page"]["source"])
    helped = help_pages(s, servers[LOOK])
    overview(s)
    needs(s)
    opened = {a.split("?range=")[0] for a in s.opened}
    opened = {a if a.split("?")[0] not in helped else a.split("?")[0] for a in opened}
    missed = sorted(set(linked) - opened - set(NOT_YET))
    assert not missed, f"{len(missed)} of {len(linked)} pages and forms cannot be reached: {missed[:20]}"
    assert not opened & set(NOT_YET), "reachable now: take it out of NOT_YET"
    assert opened <= set(linked), sorted(opened - set(linked))
    assert walk.actions["form"] > 200 and walk.actions["plan"] > 50, walk.actions
    surprising = [d for d in walk.declined if not DECLINED.search(d)]
    assert not surprising, "\n".join(surprising)
    dead_links(s)


def dead_links(s: Screen) -> None:
    """Links on the S3 pages: the console's own answer, the rest are AWS's console or documentation over https."""
    seen = dict(s.hrefs)                     # the pages visited here add their own
    own = {h for h in seen if h.startswith(("/", "#"))}
    for href in sorted(h for h in own if h.startswith("/")):
        s.where = f"the link {href} on {seen[href]}"
        s.page.goto(s.urls["console"] + href)
        s.page.get_by_role("heading", level=1).or_(s.page.get_by_role("dialog")).first.wait_for()
        if card := parse_qs(urlsplit(href).query).get("open"):          # leads to a bucket's card, over the list
            s.card.get_by_role("heading", name=card[0], exact=True).first.wait_for()
            s.check(s.card, (TECHNICAL,))
            continue
        s.check(s.page.get_by_role("main"), (TECHNICAL,))
        assert s.page.get_by_role("heading", level=1).first.inner_text() != "Not here", s.where
    away = {h for h in seen if h not in own}
    assert away, "no link to the AWS console was seen"
    wrong = [f"{h} on {seen[h]}" for h in away if urlsplit(h).scheme != "https"
             or not (urlsplit(h).hostname or "").endswith((".aws.amazon.com", ".awsapps.com"))]
    assert not wrong, wrong


def overview(s: Screen) -> None:
    """Every button of the Overview, and every button of the cards its tiles and panels open, each from a fresh page."""
    s.where = "Overview"
    s.tab(f"{s.tool}-overview")
    main = s.page.get_by_role("main")
    s.check(main)
    count = main.get_by_role("button").count()
    assert count > 15
    for n in range(count):
        button = main.get_by_role("button").nth(n)
        name = button.get_attribute("aria-label") or button.inner_text()
        if name.startswith("Not now: "):     # an answer, sent at once: test_needs_you_not_now
            continue
        s.where = f"Overview > {name}"
        before = main.inner_text()
        button.click()
        if not s.page.get_by_role("dialog").count():
            # A switch redraws in place; a bar of the 24-hour timeline says what it is below.
            assert button.get_attribute("aria-pressed") == "true" or s.check(main) != before, f"{s.where}: the button does nothing"
            s.check(main)
            continue
        plan = shows_plan(s, s.check(s.card))
        inside = 0 if plan else s.card.get_by_role("button").count()     # a plan's own buttons: Cancel and the yes
        if "Charts over time" in name and n and "›" not in name:
            inside = 0                       # the same card as the Charts over time button's, at another chart
        for k in range(inside):
            if not s.page.get_by_role("dialog").count():
                button.click()
                s.settled()
            part = s.card.get_by_role("button").nth(k)
            label = part.get_attribute("aria-label") or part.inner_text()
            if label in ("Close", "Cancel", "Answer") or part.is_disabled():       # Answer: pressed on Home, in needs()
                continue
            s.where = f"Overview > {name} > {label}"
            part.click()
            s.check(s.card)
            if part.count() == 0 or part.get_attribute("aria-pressed") is None:
                s.close_cards()
        s.close_cards()


def board_buttons(doc: dict[str, Any]) -> list[tuple[str, int, dict[str, Any]]]:
    """The buttons in the rows of a list tab's board: the label, which one of that label it is, and the button."""
    out: list[tuple[str, int, dict[str, Any]]] = []
    seen: Counter[str] = Counter()
    for band in doc.get("board") or []:
        for panel in band["panels"]:
            for row in panel.get("rows") or []:
                if button := row.get("button"):
                    out.append((button["label"], seen[button["label"]], button))
                    seen[button["label"]] += 1
    return out


def boards(s: Screen, key: str, source: str) -> None:
    """Every page the board over a list tab leads to: drawn in the tab's place, or in a card with its own links."""
    done: set[str] = set()

    def press_button(label: str, n: int) -> None:
        s.page.get_by_role("main").get_by_role("button").filter(has_text=re.compile(f"^{re.escape(label)}$")).nth(n).click()

    def look(steps: list[tuple[str, int]], at: str) -> None:
        done.add(address(at))
        for label, n, button in board_buttons(s.tool_doc(at)):
            to = button.get("open")
            if not to or address(to) in done:
                continue
            s.where = " > ".join([key, *(name for name, _ in steps), label])
            s.close_cards()
            s.tab(key)
            for step in [*steps, (label, n)]:
                with s.page.expect_response(lambda r: "/pages/" in r.url):
                    press_button(*step)
                s.settled()
            if button.get("in_place"):
                s.check(s.page.get_by_role("main"))
                look([*steps, (label, n)], to)
                continue
            s.check(s.card)
            done.add(address(to))
            for link in drawn_links(s.tool_doc(to)):       # 30 days or 90: the same page for the other time
                if link.get("open") and address(link["open"]).split("?")[0] == address(to).split("?")[0] and address(link["open"]) not in done:
                    s.card.get_by_role("list", name="Links", exact=True).get_by_role("button", name=link["label"], exact=True).click()
                    s.check(s.card)
                    done.add(address(link["open"]))
            s.close_cards()

    look([], source)


def help_pages(s: Screen, base: str) -> set[str]:
    """The pages of steps behind a field's round "?", opened from New bucket. Gives them back as the tool's JSON names them; the
    console adds the form's own answer to the address."""
    form = open_form(s, steps_to(base), "/v1/forms/s3_bucket")
    unfold(s)
    fields = {f["key"]: f for f in form["fields"]}
    named: set[str] = set()
    for field in form["fields"]:
        card = field.get("help_card") or {}
        if not card.get("open"):
            continue
        if first := field.get("only_when"):
            fill(s, fields[first["field"]], first["values"][0])
        s.where = f"New bucket > the help of {field['label']}"
        s.card.get_by_role("button", name=re.compile(f"^Help: {re.escape(card['title'])}$", re.I)).click()
        s.card.get_by_role("heading", name=card["title"], exact=True).first.wait_for()
        s.check(s.card)
        named.add(address(card["open"]))
        s.card.get_by_role("button", name="Close", exact=True).last.click()
    s.close_cards()
    return named


def need_button(s: Screen, title: str, label: str) -> Any:
    """A button of a question on Home, named for it. With one question from two tools, the first."""
    return s.page.get_by_role("main").get_by_role("button", name=f"{label}: {title}", exact=True).first


def needs(s: Screen) -> None:
    """Needs you on Home: each S3 item's way on opens (the form, or the plan its suggested answer shows)."""
    items = s.tool_doc("/v1/needs")["items"]
    assert len(items) >= 2
    for item in items:
        s.where = f"Needs you > {item['title']}"
        s.go("/")
        need_button(s, item["title"], item["button"]).click()
        cancel, answer = (s.card.get_by_role("button", name=name, exact=True) for name in ("Cancel", "Answer"))
        way_on = s.card.get_by_role("button", name=item["button"], exact=True)      # the question's card first, then its form
        cancel.or_(answer).or_(way_on).first.wait_for()
        s.check(s.card)
        if way_on.count() and not cancel.count():
            way_on.click()
            cancel.wait_for()
            s.check(s.card)
        if answer.count():                   # sends the suggested answer, which only shows its plan
            s.may_change = True
            answer.click()
            cancel.wait_for()
            assert shows_plan(s, s.check(s.card)), s.where
            s.may_change = False
        s.close_cards()


@pytest.mark.parametrize("tool", [LOOK, CHANGE])
def test_the_card_that_turns_request_numbers_on(screens, tool):
    """From the Overview, by keyboard alone: search, pick, plan. One that is on already is grey and cannot be picked; a
    console that cannot grey a line out lets it be picked, and it is refused beside the field."""
    s = screens(tool)
    s.where = "Overview > Turn on for another bucket"
    choices = s.tool_doc("/v1/forms/s3_bucket_metrics")["fields"][0]["choices"]
    on = next(c["value"] for c in choices if c["label"].endswith(" · already on"))

    def pick(name: str) -> bool:
        s.tab(f"{s.tool}-overview")
        s.page.get_by_role("main").get_by_role("button", name=re.compile("^Turn on for another bucket")).first.press("Enter")
        s.card.get_by_role("heading", name="Turn on request numbers", exact=True).first.wait_for()
        box = s.card.get_by_role("combobox", name="Bucket")
        box.focus()
        assert s.card.get_by_role("option").count() == min(len(choices), 50)
        s.page.keyboard.type(name)
        assert s.card.get_by_role("option").count() == 1
        if s.card.get_by_role("option").first.get_attribute("aria-disabled") == "true":
            return False
        s.page.keyboard.press("Enter")               # picks; the next one sends the form
        assert box.input_value() == name
        s.check(s.card)
        s.page.keyboard.press("Enter")
        return True

    assert pick("shop-prod-use1-w7c2")
    s.card.get_by_label("The plan", exact=True).wait_for()
    assert "shop-prod-use1-w7c2" in s.check(s.card)
    s.close_cards()
    if pick(on):
        s.card.get_by_text("Request numbers are already on for this bucket. Pick another one.", exact=True).wait_for()
    s.close_cards()


def test_search_filters_and_the_address(screens):
    s = screens()
    s.where = "Buckets"
    s.tab(LOOK)
    rows = s.page.get_by_role("list", name="Buckets", exact=True).get_by_role("listitem")
    all_rows = rows.count()
    doc = s.tool_doc("/v1/pages/buckets")
    assert all_rows == len(doc["rows"])
    box = s.page.get_by_role("main").get_by_role("searchbox").or_(s.page.get_by_role("main").locator("input[type=text], input:not([type])")).first
    box.fill("crm-prod")
    s.page.wait_for_url("**q=crm-prod**")
    s.page.wait_for_function("n => document.querySelectorAll('main ul[aria-label=Buckets] > li').length < n", arg=all_rows)
    assert rows.count() and all("crm-prod" in r.inner_text() for r in rows.all())
    s.page.reload()                          # the search is in the address
    rows.first.wait_for()
    assert 0 < rows.count() < all_rows
    box.fill("no bucket is called this")
    s.page.get_by_role("main").get_by_role("button", name=re.compile("clear", re.IGNORECASE)).first.click()
    s.page.wait_for_function("n => document.querySelectorAll('main ul[aria-label=Buckets] > li').length == n", arg=all_rows)
    for f in doc["filters"]:
        s.where = f"Buckets > filter {f['label']}"
        s.page.get_by_role("main").get_by_role("button", name=re.compile(re.escape(f["label"]))).first.click()
        item = s.page.locator("[role=menuitemcheckbox], [role=menuitemradio], [role=menuitem]").first
        item.wait_for()
        item.click()
        s.page.keyboard.press("Escape")
        s.page.wait_for_url(re.compile(rf"f\.{re.escape(f['key'])}="))
        assert 0 < rows.count() <= all_rows
        s.check(s.page.get_by_role("main"))
        s.tab(LOOK)


def test_agent_home_and_operate_pages(screens):
    s = screens()
    for path in ("/", "/services", f"/agents/{LOOK}/{LOOK}-check"):
        s.where = path
        s.go(path)
        words = s.check(s.page.get_by_role("main"), (TECHNICAL,))     # Operate counts the tools "Not answering: 0"
        assert "S3" in words, f"{path} says nothing of S3"
    for n in range(s.page.get_by_role("main").get_by_role("tab").count()):
        s.page.get_by_role("main").get_by_role("tab").nth(n).click()
        s.check(s.page.get_by_role("main"))


@pytest.mark.parametrize("look", [{"color_scheme": "dark"}, {"viewport": {"width": 390, "height": 844}, "has_touch": True}],
                         ids=["dark", "phone"])
def test_tabs_in_other_looks(screens, servers, look):
    """Every tab, one card and Settings, dark and on a phone; a phone page never scrolls sideways."""
    s = screens(**look)
    for path in [f"/p/{LOOK}/{t['key']}" for t in tabs(servers)] + [f"/settings/tools/{LOOK}"]:
        s.where = path
        s.go(path)
        s.check(s.page.get_by_role("main"))
        wide = s.page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert wide <= 1, f"{path} is {wide} px wider than the screen"
    s.tab(LOOK)
    s.page.get_by_role("list", name="Buckets", exact=True).get_by_role("button").first.click()
    s.check(s.card)


# ------------------------------------------------------------------------------------------------- changing things

def steps_to(base: str) -> dict[str, tuple[str, str, list[tuple[str, int, str]], dict[str, Any]]]:
    """How a person gets to each page under a list tab: the tab, its title, the presses and the page."""
    out: dict[str, Any] = {}

    def follow(tab: str, title: str, steps: list[tuple[str, int, str]], source: str) -> None:
        if address(source) in out:
            return
        doc = get(base + source)
        out[address(source)] = (tab, title, steps, doc)
        for n, link in enumerate(drawn_links(doc)):
            if link.get("open"):
                follow(tab, title, [*steps, ("link", n, link["label"])], link["open"])

    for tab in get(base + "/v1/plugin.json")["tabs"]:
        if tab["page"]["kind"] == "list":
            doc = get(base + tab["page"]["source"])
            out[address(tab["page"]["source"])] = (tab["key"], doc["title"], [], doc)
            for n, row in enumerate(doc["rows"]):
                if row.get("open"):
                    follow(tab["key"], doc["title"], [("row", n, row["title"])], row["open"])
    return out


def open_form(s: Screen, ways: dict[str, Any], wanted: str) -> dict[str, Any]:
    """Presses the button that opens this form, on a page, on a row of a list or on a row of Which bucket?; gives the form back."""
    for way in ways.values():
        doc = way[3]
        for action in doc.get("actions") or []:
            if action.get("form") and address(action["form"]) == wanted:
                press(s, way, action)
                return s.tool_doc(action["form"])
        for row in doc.get("rows") or []:
            action = row.get("action") or {}
            if action.get("form") and address(action["form"]) == wanted:
                s.tab(way[0])
                press_row(s, row["title"], action)
                return s.tool_doc(action["form"])
    if "/s3_bucket_adopt?" in wanted:
        return s.tool_doc(f"/v1/forms/s3_bucket_adopt?bucket={choose_one(s)}")
    pytest.fail(f"no button opens {wanted}")


def choose_one(s: Screen) -> str:
    """The first bucket Tidewater doesn't manage yet, from Settings: ticked in the list, then its own form. Gives its name."""
    s.where = f"Settings > {CHOOSE_SOME}"
    main = s.page.get_by_role("main")
    s.go(f"/settings/tools/{s.tool}")
    main.get_by_role("link", name=CHOOSE_SOME, exact=True).click()
    tick = main.get_by_role("checkbox", name=PICK).first
    tick.click()
    bucket = PICK.match(tick.get_attribute("aria-label")).group(1)
    s.page.get_by_role("button", name=MANAGE_ONE, exact=True).click()
    s.card.locator("button[type=submit]").wait_for()
    s.settled()
    return bucket


def press_row(s: Screen, title: str, action: dict[str, Any]) -> None:
    s.where = f"{title} > {action['label']}"
    main = s.page.get_by_role("main")
    row = main.get_by_role("listitem").or_(main.get_by_role("row")).filter(has_text=title)
    row.get_by_role("button", name=action["label"], exact=True).first.click()
    s.card.get_by_role("heading").first.wait_for()
    s.settled()


def press(s: Screen, way: tuple[str, str, list[tuple[str, int, str]], dict[str, Any]], action: dict[str, Any]) -> None:
    tab, title, steps, doc = way
    s.where = " > ".join([*(label for _, _, label in steps), action["label"]])
    s.tab(tab)
    Walk(s, set()).reopen(title, steps)
    part = s.card if steps else s.page.get_by_role("main")
    button_of(part, doc, action).click()
    card_open(s, action)
    s.settled()


def unfold(s: Screen) -> None:
    """Opens the parts a form keeps closed: each line of "Already set for you", or the older form's one row."""
    more = s.card.get_by_role("button", name=re.compile("^(Advanced settings|More options)"))
    if more.count():
        more.click()
    closed = s.card.get_by_test_id("settled-row").locator("button[aria-expanded=false][aria-label^='Change ']")
    for _ in range(closed.count()):
        closed.first.click()


def unlock(s: Screen) -> bool:
    """Opens Data protection where it is locked: its own yes, then its button. False where nothing is locked."""
    lock = s.card.get_by_test_id("group-lock")
    if lock.get_by_role("checkbox").count():
        lock.get_by_role("checkbox").check()
        lock.get_by_role("button").click()
        return True
    asked = s.card.get_by_role("button", name="Change protection", exact=True)
    if not asked.count():
        return False
    asked.click()
    s.card.get_by_role("checkbox").first.check()
    s.card.get_by_role("button", name="Unlock", exact=True).click()
    return True


def answer_asked_tags(s: Screen) -> None:
    """The tags the settings ask for, on top of a form: the first value offered for each."""
    asked = s.card.get_by_test_id("ask-first").get_by_role("combobox")
    for n in range(asked.count()):
        asked.nth(n).click()
        s.card.locator("[role=option]").first.click()      # not an <option> of a list beside it


def fill(s: Screen, field: dict[str, Any], value: Any) -> None:
    """One field, the way a person fills it."""
    at = s.card.locator(f"#pf-{field['key']}")
    choices = field.get("choices") or []
    if field["kind"] == "choice" and not field.get("search") and not field.get("allow_other") and len(choices) <= 4:
        if len(choices) > 1:
            s.card.locator(f"label:has(input[name='pf-{field['key']}'][value='{value}'])").click()
        return
    if not at.count():                       # the name at the top of the form, behind Edit
        s.card.get_by_role("button", name=EDIT_NAME).click()
    if field["kind"] == "check":
        at.set_checked(bool(value))
    elif field["kind"] == "choice" and field.get("search"):
        at.click()
        s.card.locator("[role=option]").nth([str(c["value"]) for c in choices].index(str(value))).click()
    elif field["kind"] == "choice" and field.get("allow_other") and str(value) not in [str(c["value"]) for c in choices]:
        at.select_option(at.locator("option").last.get_attribute("value"))          # Other…, then its own box
        s.card.locator(f"#pf-{field['key']}-own").or_(s.card.get_by_label(f"{field['label']}: your own value", exact=True)).fill(str(value))
    elif field["kind"] == "choice":
        at.select_option(str(value))
    else:
        at.fill(str(value))


def shows_plan(s: Screen, words: str) -> bool:
    """Whether the card is a plan: the exact changes, or the calmer card with what is good to know first."""
    return "exact changes" in words or s.card.get_by_test_id("plan-calm").count() > 0


def card_open(s: Screen, action: dict[str, Any]) -> None:
    """Waits for the card a button opens. The button's own words are its heading only while the form or plan is read, on a fast
    computer for some 15 ms; a test that looks later must know what comes after them, or it waits for words that are gone."""
    there = s.card.get_by_role("heading", name=action["label"], exact=True)
    if action.get("form"):
        there = there.or_(s.card.get_by_role("heading", name=s.tool_doc(action["form"])["title"], exact=True))
    else:
        there = there.or_(s.card.get_by_label("The plan", exact=True)).or_(s.card.get_by_test_id("plan-calm"))
    there.first.wait_for()


def plan_on(s: Screen, *others: Any) -> Any:
    """The plan, once the card has an answer (a refusal, or one of `others`, is an answer too). The calmer card keeps it under
    Technical details, which is opened here."""
    plan, calm = s.card.get_by_label("The plan", exact=True), s.card.get_by_test_id("plan-calm")
    answer = plan.or_(calm).or_(s.card.get_by_role("alert")).or_(s.card.locator("[id$='-err']"))
    for other in others:
        answer = answer.or_(other)
    answer.first.wait_for()
    if calm.count() and not plan.count():
        s.card.get_by_role("button", name="Technical details", exact=True).click()
    return plan


def name_to_type(s: Screen, words: str) -> str:
    """The name the plan asks to be typed back, "" for none. The calmer card shows it on top and not in the box's label."""
    if not s.card.locator("#pf-confirm").count():
        return ""
    on_top = s.card.get_by_test_id("plan-name")
    found = re.search(r"Type (\S+) to confirm", words, re.IGNORECASE)
    return found.group(1) if found else on_top.inner_text()


def apply(s: Screen) -> None:
    """The plan card: the exact changes, the name typed back where asked, then done and read back."""
    s.may_change = True
    from playwright.sync_api import expect
    plan = plan_on(s)
    assert plan.count(), f"{s.where}: no plan: {s.card.inner_text()}"
    words = s.check(s.card)
    go = s.card.get_by_role("button").last
    if name := name_to_type(s, words):
        expect(go).to_be_disabled()
        s.card.locator("#pf-confirm").fill(name)
    go.click()
    close = s.card.locator("button", has_text=re.compile("^Close$")).last
    close.wait_for()
    words = s.check(s.card)
    assert DONE.search(words), f"{s.where}: {words}"
    close.click()


# Help under a field has two lines in the console, cut with "more" when it does not fit on them; the line under a
# group's heading has one. At 1280 wide no S3 form may cut one, as nobody
# presses "more" to read a form, but for these, which need their length; each says why. One that fits now fails the test too, so its line
# is taken out then.
LONG_HELP = {
    ("s3_bucket_storage", "custom"): "the syntax and the five class codes, used only with the Custom steps choice",
    ("s3_bucket_replicate", "storage_class"): "three AWS storage classes in the list, each explained once (page_words.py)",
}


def cut_lines(s: Screen) -> list[tuple[str, str]]:
    """The lines the card shows cut, with "more" beside them: the field each is under ("" for a group's line) and its words."""
    return [(field, words) for field, words in s.card.locator("button").evaluate_all(
        """els => els.filter(b => b.textContent === 'more' && b.offsetParent !== null).map(b => [
            (b.parentElement.id || '').replace(/^pf-/, '').replace(/-help$/, ''), b.parentElement.firstElementChild.textContent])""")]


def tall_lines(s: Screen) -> list[str]:
    """Help under a field drawn on more than two lines: the rule is two whole lines, not a console that shows any length."""
    return s.card.locator("[id$='-help']").evaluate_all(
        """els => els.filter(e => e.offsetParent !== null && e.firstElementChild).map(e => e.firstElementChild).filter(t =>
            t.getBoundingClientRect().height > 2.5 * parseFloat(getComputedStyle(t).lineHeight)).map(t => t.textContent)""")


def test_no_help_line_is_cut_at_1280(screens, servers):
    """Every form as it opens, with its folded part open, with each answer that changes another field's words, with
    "Add a new …" open, with the name at the top being edited and with Data protection unlocked. Nothing is sent."""
    s = screens(CHANGE)
    assert s.page.viewport_size["width"] == 1280
    ways = steps_to(servers[CHANGE])
    cut: dict[tuple[str, str], str] = {}

    def look(key: str, state: str) -> None:
        s.page.wait_for_timeout(100)             # the console measures a line after it is drawn
        assert not tall_lines(s), f"{key} ({state}): more than two lines of help"
        for field, words in cut_lines(s):
            cut.setdefault((key, field), f"{key}, {field or 'a line'} ({state}): {words}")

    states = 0
    for key in (k for k in FORM_KEYS if k not in NO_BUTTON):
        wanted = address(f"/v1/forms/{key}{FORM_CASES[key][0]}")
        form = open_form(s, ways, wanted)
        unfold(s)
        assert s.card.locator("[id$='-help']").count() or not any(
            f.get("help") for f in form["fields"] if f.get("drawn") != "cards"), f"{key}: no help is drawn"      # a card has its own line
        look(key, "as it opens")
        if unlock(s):
            look(key, "Data protection unlocked")
        fields = {f["key"]: f for f in form["fields"]}
        answers = {(f["vary"]["field"], value) for f in form["fields"] if f.get("vary") for value in f["vary"]["values"]}
        for other, value in sorted(answers):
            if needs_first := fields[other].get("only_when"):        # asked only after another answer
                fill(s, fields[needs_first["field"]], needs_first["values"][0])
            fill(s, fields[other], value)
            look(key, f"{fields[other]['label']}: {value}")
        for f in form["fields"]:
            if f.get("allow_other") and f.get("other") is not None:      # "Add a new …": its own line of help
                box = s.card.locator(f"#pf-{f['key']}")
                box.select_option(box.locator("option").last.get_attribute("value"))
                look(key, f"{f['label']}: a new one")
        edit = s.card.get_by_role("button", name=EDIT_NAME)
        if edit.count():
            edit.first.click()
            look(key, "the name being edited")
        states += 1 + len(answers)
        s.close_cards()
    assert states > len(FORM_KEYS)                # the answers that change words were tried too
    surprising = [line for where, line in cut.items() if where not in LONG_HELP]
    assert not surprising, "cut with \"more\" at 1280 wide:\n" + "\n".join(surprising)
    assert set(LONG_HELP) <= set(cut), f"fits now, take it out of LONG_HELP: {sorted(set(LONG_HELP) - set(cut))}"


def test_every_form_has_a_button():
    assert set(FORM_KEYS) - NO_BUTTON <= set(FORM_CASES)


@pytest.mark.parametrize("key", [k for k in FORM_KEYS if k not in NO_BUTTON])
def test_form_planned_and_applied(screens, servers, key):
    """Reached by its button, filled in, planned, confirmed and made: the read-back says as planned."""
    s = screens(CHANGE)
    query, answers = FORM_CASES[key]
    if key == "s3_bucket_scan":              # not the bucket the network rule was set on: the two rightly exclude each other
        query = "?bucket=shop-prod-use1-w7c2"
    wanted = address(f"/v1/forms/{key}{query}")
    form = open_form(s, steps_to(servers[CHANGE]), wanted)
    unfold(s)
    answer_asked_tags(s)
    for field in form["fields"]:
        if field["kind"] == "hidden":
            continue
        if field["key"] in answers:
            fill(s, field, answers[field["key"]])
        elif field.get("required") and field.get("default") in (None, "", []) and field.get("choices") and field["kind"] == "choice":
            fill(s, field, field["choices"][0]["value"])
    s.check(s.card)
    s.card.locator("button[type=submit]").click()
    apply(s)


def test_a_form_sent_empty_says_what_is_missing(screens):
    """New bucket with nothing filled in: the fields say so, the form stays, and no plan is asked for."""
    s = screens()
    s.where = "New bucket, empty"
    s.tab(LOOK)
    s.page.get_by_role("main").get_by_role("button", name="New bucket", exact=True).click()
    s.settled()
    asked: list[str] = []
    s.page.on("request", lambda r: asked.append(r.url) if r.url.endswith("/plan") else None)
    s.card.locator("button[type=submit]").click()
    errors = s.card.locator("[id$='-err']")
    errors.first.wait_for()
    missing = ["Pick a cost-center.", "Please pick an Owner (who is responsible for this bucket)."]
    assert [b.inner_text() for b in s.card.locator("#form-fix").get_by_role("button").all()] == missing
    assert all(e.inner_text() in missing for e in errors.all()) and not asked
    s.card.get_by_role("button", name="Cancel", exact=True).click()
    assert not s.page.get_by_role("dialog").count()


def test_settings_sections_open_save_and_keep(screens, servers):
    """Every section opens and saves as it is; a changed value is kept and shown after a reload."""
    s = screens(CHANGE)
    path = f"/settings/tools/{CHANGE}"
    s.where = "Settings"
    s.go(path)
    main = s.page.get_by_role("main")
    s.check(main)
    sections = get(servers[CHANGE] + "/v1/plugin.json")["settings"]["sections"]
    assert len(sections) >= 8
    for section in sections:
        s.where = f"Settings > {section['label']}"
        main.get_by_role("button", name=f"Edit {section['label']}", exact=True).click()
        words = s.check(s.card)
        for field in section["fields"]:
            assert field["label"] in words, f"{s.where}: {field['label']} is not there"
        s.card.get_by_role("button", name="Save", exact=True).click()
        s.page.get_by_role("dialog").wait_for(state="detached")
    s.where = "Settings > a new budget"
    section = next(x for x in sections if any(f["label"] == "Monthly S3 budget" for f in x["fields"]))
    field = next(f for f in section["fields"] if f["label"] == "Monthly S3 budget")
    main.get_by_role("button", name=f"Edit {section['label']}", exact=True).click()
    s.card.locator(f"#pf-{field['key']}").fill("75")
    s.card.get_by_role("button", name="Save", exact=True).click()
    s.page.get_by_role("dialog").wait_for(state="detached")
    s.go(path)
    assert "75 dollars" in s.check(main)


def test_needs_you_not_now(screens, servers):
    """Not now takes the question off Home and out of the tool (the other answer, its plan, opens in the walk)."""
    def asked() -> list[str]:
        return [f"{tool} {i['id']}" for tool in (LOOK, CHANGE) for i in get(servers[tool] + "/v1/needs")["items"]
                if i.get("choices")]

    s = screens(CHANGE)
    before = asked()
    s.where, s.may_change = "Needs you > Not now", True
    s.go("/")
    title = next(i["title"] for i in s.tool_doc("/v1/needs")["items"] if i.get("choices"))
    asks = s.page.get_by_role("main").get_by_text(title, exact=True)
    asks.first.wait_for()
    shown = asks.count()
    # The console's reply says the tool has the answer.
    with s.page.expect_response(lambda r: r.url.endswith("/answer")):
        need_button(s, title, "Not now").click()
    s.page.wait_for_function("([words, n]) => [...document.querySelectorAll('main *')].filter(e => !e.children.length && e.textContent === words).length < n",
                             arg=[title, shown])
    assert len(asked()) == len(before) - 1


def kind_of(plan: dict[str, Any]) -> str:
    """A plan button's kind: what it does, whatever it does it to ("metrics on=True")."""
    answers = {**plan, **plan.get("fields", {})}
    return " ".join([plan["action"], *(f"{k}={answers[k]}" for k in ("do", "on", "stop", "choice") if k in answers)])


def test_every_kind_of_plan_button_applied(screens, servers):
    """Buttons that go straight to a plan (repair, remove access, request numbers, emptying, delete and so on): one of
    each kind, confirmed and made. Last of the changing tests, as some take things away."""
    # One empty bucket of the tool's own, so a delete can be made when this test runs alone too: in the sample every
    # general bucket holds files (declined), and the directory bucket's plan only warns from S3's daily count.
    test_form_planned_and_applied(screens, servers, "s3_bucket")
    s = screens(CHANGE)
    done: set[str] = set()
    for _ in range(40):
        left = [(kind_of(a["plan"]), way, a, page) for page, way in steps_to(servers[CHANGE]).items()
                for a in buttons(way[3]) if a.get("plan") and kind_of(a["plan"]) not in done]
        # Emptying and deleting come after the rest; a delete the tool declines (not empty) is tried on the next bucket. Stop
        # managing is last of all, or the empty bucket made above could no longer be deleted here.
        left.sort(key=lambda x: (x[0].startswith("stop-managing"), x[0] == "empty", x[0] == "delete"))
        if not left:
            break
        kind = left[0][0]
        for _, way, action, page in [x for x in left if x[0] == kind]:
            press(s, way, action)
            plan = plan_on(s)
            # A directory bucket S3 last counted files in: the plan says so and S3 refuses at the delete. Next bucket.
            if plan.count() and not NOT_EMPTY_BY_COUNT.search(s.card.inner_text()):
                apply(s)
                if action["label"].startswith(("Delete", "Remove access point", "Stop managing")):
                    s.gone.add(page.split("?")[0])
                break
            if plan.count():
                s.close_cards()
                continue
            words = s.check(s.card)
            assert DECLINED.search(words), f"{s.where}: {words}"
            s.close_cards()
        else:
            pytest.fail(f"{kind}: declined everywhere")
        done.add(kind)
    assert len(done) >= 11, sorted(done)
