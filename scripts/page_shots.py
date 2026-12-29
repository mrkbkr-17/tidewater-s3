#!/usr/bin/env python3
"""The pictures on a tool's page before it is installed: the tool's real pages, with its own made-up data, taken by script.

    scripts/console-e2e.sh --page-shots                gets the console and a browser, then runs this
    python scripts/page_shots.py --console DIR         with a built console (web/dist) and a browser of your own
        --tool DIR       the tool's folder (this one if left out); any tool with a page/shots.json works
        --browser URL    a running Chromium's debugging address (or TW_SHOTS_BROWSER), else Playwright starts its own
        --python FILE    the Python that starts the tool (this one if left out)

page/shots.json says how the tool's sample starts and what each picture shows; the result is page/shots/<name>.png.

    {"id": "s3-sample",                                      the id the sample gives itself
     "serve": ["-m", "tidewater_s3.cli", "serve", "--sample", "--open", "--port", "{port}"],     after "python"
     "width": 800, "height": 552,                            the part of the page a picture shows, in the page's own pixels
     "shots": [{"name": "buckets", "path": "/p/s3-sample/overview",
                "steps": [{"click": "the name of a button or a choice"}, {"pick": "a list's label", "with": "a choice"},
                          {"search": "a search box's label", "with": "a choice it finds"}],
                "from": "a Playwright selector",             the picture starts just above this (at the page's top if left out)
                "above": 20}]}                               how far above it, in the page's own pixels

The tool's sample and the console (in sample mode) start on free ports of this computer and stop at the end, also after an
error. Nothing reaches AWS: the data is made up, no key of this computer is handed on, the servers' only way out is a closed
port, and the browser may ask this computer only. A picture whose page shows an account number, an email address or a
network address is refused.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

PICTURE_WIDTH = 1120          # pixels; the page shows it at about half of that, so it stays sharp
MAX_BYTES = 400 * 1024        # the form's limit for one picture
WAIT = 15_000
PRIVATE = {"an account number": re.compile(r"(?<!\d)(?:\d{12}|\d{4}[- ]\d{4}[- ]\d{4})(?!\d)"),
           "an email address": re.compile(r"[\w.+-]+@[\w-]+\.\w+"),
           "a network address": re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?!\.?\d)")}     # a full stop may follow it
# The console around the page. Only the page itself (main) is in a picture.
PAGE_ONLY = """
  body *:not(main, main *, :has(main), [role=dialog], [role=dialog] *, :has([role=dialog])) { display: none !important; }
  div:has(> main) { padding: 0 !important; margin: 0 !important; }
  main { max-width: none !important; margin: 0 !important; }
  [role=dialog] { position: absolute !important; inset: 0 !important; width: 100% !important; max-width: none !important;
                  max-height: none !important; transform: none !important; border: 0 !important; border-radius: 0 !important; }
  html, html body, html body[data-scroll-locked] { scrollbar-gutter: auto !important; margin: 0 !important; padding: 0 !important; }
  body:has([role=dialog]) main { display: none !important; }
  * { caret-color: transparent !important; scrollbar-width: none !important; }
"""
# The words inside the picture, one line for each piece of text: what is below or beside it isn't in the picture.
WORDS_IN = """({x, y, width, height}) => {
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), words = [], range = document.createRange();
  while (walk.nextNode()) {
    range.selectNodeContents(walk.currentNode);
    for (const r of range.getClientRects()) {
      const top = r.top + scrollY;
      if (r.width && r.left < x + width && r.right > x && top < y + height && r.bottom + scrollY > y) {
        words.push(walk.currentNode.data);
        break;
      }
    }
  }
  for (const field of document.querySelectorAll("input, textarea")) words.push(field.value);
  return words.join("\\n");
}"""


def free_port() -> int:
    """A port on this computer that nothing listens on now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def offline_env(home: Path, **more: str) -> dict[str, str]:
    """No cloud keys or settings of this computer, and a closed port as the only way out."""
    drop = ("AWS_", "AZURE_", "GOOGLE_", "CLOUDSDK_", "TW_", "TIDEWATER_", "VIRTUAL_ENV")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    closed = {k: "http://127.0.0.1:9" for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")}
    return env | closed | {"HOME": str(home), "AWS_EC2_METADATA_DISABLED": "true", "NO_PROXY": "127.0.0.1",
                           "no_proxy": "127.0.0.1", "PYTHONDONTWRITEBYTECODE": "1"} | more


@contextmanager
def server(name: str, argv: list[str], folder: Path, health: str, cwd: Path, **env: str) -> Iterator[None]:
    """A program that runs until the end of the block, given to the block once it answers."""
    home, log = folder / name, folder / f"{name}.log"
    home.mkdir()
    with log.open("wb") as out:
        process = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, env=offline_env(home, **env), cwd=cwd,
                                   start_new_session=True)
    try:
        for _ in range(240):
            if process.poll() is not None:
                break
            try:
                urllib.request.urlopen(health, timeout=30).close()
                break
            except (urllib.error.URLError, OSError):
                time.sleep(0.25)
        else:
            process.kill()
            process.wait()      # else poll() may not know yet that it ended, and it would count as started
        if process.poll() is not None:
            raise SystemExit(f"{name} did not start:\n{log.read_text(errors='replace')[-3000:]}")
        yield
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGINT)      # as Ctrl-C, so a sample takes its made-up folder away
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)


@contextmanager
def sample_console(recipe: dict[str, Any], tool: Path, console: Path, python: str) -> Iterator[str]:
    """The address of a console in sample mode that shows this tool's sample and no other tool."""
    cache = subprocess.run(["uv", "cache", "dir"], capture_output=True, text=True, check=True).stdout.strip()
    with tempfile.TemporaryDirectory(prefix="page-shots-") as tmp:
        folder, tool_port, port = Path(tmp), free_port(), free_port()
        plugins = folder / "plugins"
        plugins.mkdir()
        (plugins / f"{recipe['id']}.json").write_text(json.dumps({"id": recipe["id"], "base_url": f"http://127.0.0.1:{tool_port}"}))
        serve = [python, *(word.replace("{port}", str(tool_port)) for word in recipe["serve"])]
        with (server("tool", serve, folder, f"http://127.0.0.1:{tool_port}/v1/health", tool),
              server("console", ["uv", "run", "--offline", "--no-project", "--with-requirements", "requirements-dev.txt",
                                 "python", "-m", "tidewater_console"], folder, f"http://127.0.0.1:{port}/healthz", console,
                     UV_CACHE_DIR=cache, TIDEWATER_CONSOLE_MODE="sample", TIDEWATER_CONSOLE_PORT=str(port),
                     TIDEWATER_CONSOLE_PLUGINS_DIR=str(plugins), TIDEWATER_CONSOLE_SAMPLE_TOOL="off",
                     TIDEWATER_CONSOLE_HELPER_URL="off", TIDEWATER_CONSOLE_SESSION_KEY_FILE=str(folder / "session.key"))):
            yield f"http://127.0.0.1:{port}"


def settled(page: Any) -> None:
    """Wait until the page has nothing left to load, fonts too, so that a picture is never half drawn."""
    from playwright.sync_api import expect
    expect(page.get_by_text(re.compile(r"^(Loading|Working out)"))).to_have_count(0, timeout=WAIT)
    page.evaluate("document.fonts.ready.then(() => true)")


def take_step(page: Any, step: dict[str, str]) -> None:
    """One press or one field, found the way a person finds it: by its name."""
    if "click" in step:
        choice = page.get_by_role("radio", name=step["click"], exact=True)
        if choice.count():
            choice.first.check(force=True)       # the console draws its own box over the browser's
        else:
            page.get_by_role("button", name=step["click"], exact=True).first.click()
    elif "pick" in step:
        page.get_by_label(step["pick"]).first.select_option(label=step["with"])
    elif "search" in step:
        page.get_by_role("combobox", name=step["search"]).first.fill(step["with"])
        page.get_by_role("option", name=step["with"]).first.click()
    else:
        raise SystemExit(f"page/shots.json: an unknown step {step}")
    settled(page)


def picture(page: Any, address: str, recipe: dict[str, Any], shot: dict[str, Any]) -> bytes:
    """One picture of the recipe: open its page, take its steps, cut out the frame. Refused when the page shows a failure or something private."""
    page.goto(address + "/app" + shot["path"])
    page.locator("h1").first.wait_for()      # by its tag: an open card hides the page behind it from roles
    settled(page)
    for step in shot.get("steps", []):
        take_step(page, step)
    page.evaluate("document.activeElement?.blur()")      # no frame around the last thing pressed
    page.add_style_tag(content=PAGE_ONLY)
    settled(page)
    top = 0
    if shot.get("from"):
        start = page.locator(shot["from"]).first.bounding_box()["y"] + page.evaluate("scrollY")
        top = max(0, start - shot.get("above", 20))
    clip = {"x": 0, "y": top, "width": recipe["width"], "height": recipe["height"]}
    words = page.evaluate(WORDS_IN, clip)
    if missing := re.search(r"Not here|not answering|could not be (read|drawn|shown)", words):
        raise SystemExit(f"{shot['name']}: the page says {missing.group()!r}; no picture is made")
    for what, pattern in PRIVATE.items():
        if found := pattern.search(words):
            raise SystemExit(f"{shot['name']}: the page shows {what} ({found.group()}); no picture is made")
    return page.screenshot(clip=clip, full_page=True, animations="disabled")


def local_only(route: Any) -> None:
    """Let the browser reach this computer only."""
    route.continue_() if urlsplit(route.request.url).hostname == "127.0.0.1" else route.abort()


def main() -> None:
    """Make every picture of page/shots.json into page/shots."""
    from playwright.sync_api import sync_playwright
    ask = argparse.ArgumentParser(description="Make the pictures for a tool's page before it is installed.")
    ask.add_argument("--console", type=Path, required=True)
    ask.add_argument("--tool", type=Path, default=Path(__file__).resolve().parent.parent)
    ask.add_argument("--browser", default=os.environ.get("TW_SHOTS_BROWSER", ""))
    ask.add_argument("--python", default=sys.executable)
    given = ask.parse_args()
    recipe = json.loads((given.tool / "page/shots.json").read_text(encoding="utf-8"))
    out = given.tool / "page/shots"
    out.mkdir(parents=True, exist_ok=True)
    with sample_console(recipe, given.tool.resolve(), given.console.resolve(), given.python) as address, sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(given.browser) if given.browser else p.chromium.launch()
        for shot in recipe["shots"]:
            # A fresh visitor for each picture: nothing saved, so the Light theme. bypass_csp lets this script add its own styles.
            context = browser.new_context(viewport={"width": recipe["width"], "height": 1000}, color_scheme="light", bypass_csp=True,
                                          device_scale_factor=PICTURE_WIDTH / recipe["width"], reduced_motion="reduce")
            context.route("**/*", local_only)
            page = context.new_page()
            page.set_default_timeout(WAIT)
            data = picture(page, address, recipe, shot)
            context.close()
            if len(data) > MAX_BYTES:
                raise SystemExit(f"{shot['name']}: {len(data) // 1024} KB, and a picture may have {MAX_BYTES // 1024} KB")
            (out / f"{shot['name']}.png").write_bytes(data)
            print(f"page/shots/{shot['name']}.png  {len(data) // 1024} KB")
        browser.close()


if __name__ == "__main__":
    main()
