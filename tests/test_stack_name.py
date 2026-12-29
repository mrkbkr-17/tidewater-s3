"""The stack's name: a new connection's is tidewater-s3; a computer connected before keeps tidewater, whichever connection
value it was given, and says so everywhere until it is disconnected. Offline, with a made-up account."""
from __future__ import annotations

import pytest
from test_connect import ACCOUNT, REGION, VALUE_ONE, VALUE_TEXT
from test_connect_routes import good, pc  # noqa: F401 (pc is the fixture)
from test_setup_page import ASKED

from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3 import uninstall as UNINSTALL
from tidewater_s3 import who_words as WORDS
from tidewater_s3.connect import page as PAGE
from tidewater_s3.connect import saved as SAVED
from tidewater_s3.connect import tpl as T

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
VALUE_NEW = f"{VALUE_TEXT}-s3"


def note(pc):  # noqa: F811
    return pc.data / "state" / SAVED.STACK_FILE


def connect(pc, value, before=False):  # noqa: F811
    """before: connected by an earlier version, which kept no note for a stack named tidewater."""
    good(pc, "certificate")
    good(pc, "save", {"value": value})
    if before:
        note(pc).unlink()
        pc.restart()


@pytest.mark.parametrize("value, before, stack", [
    (VALUE_NEW, False, "tidewater-s3"), (VALUE_ONE, True, "tidewater"), (VALUE_TEXT, True, "tidewater"),
    (VALUE_TEXT, False, "tidewater")], ids=["new", "value 1 before", "value 2 before", "an old stack connected again"])
def test_every_place_names_the_stack_this_computer_has(pc, value, before, stack):  # noqa: F811
    connect(pc, value, before)
    assert note(pc).exists() is not before and (before or note(pc).read_text() == stack + "\n")
    where, link = good(pc, "where"), C.stack_link(REGION, stack)
    assert (where["state"], where["stack"], where["link"]) == ("on", stack, link)
    page = pc.ask("GET", PAGE.PREFIX)[1]
    assert page["stack"] == stack and f"delete the stack {stack} in AWS" in page["does"]["undo"]
    file = pc.ask("POST", f"{PAGE.PREFIX}/file", {**ASKED, "change": True})[1]["text"]
    assert f"delete the stack named {stack}.\n" in file
    assert UNINSTALL._connect(pc.settings()).now["stack"] == stack
    was = good(pc, "disconnect")["was"]
    assert was == {"account": ACCOUNT, "region": REGION, "stack": stack, "link": link}
    where = good(pc, "where")
    assert (where["state"], where["stack"]) == ("left", stack) and not note(pc).exists()
    assert [e["stack"] for e in SAVED.left(pc.settings())] == [stack]


def test_only_the_remark_at_the_top_follows_the_name():
    old, new = (T.to_yaml(T.document(), T.head(name)).splitlines() for name in ("tidewater", "tidewater-s3"))
    assert [(a, b) for a, b in zip(old, new, strict=True) if a != b] == [
        tuple(f"# Made by tidewater_s3.connect; do not edit by hand. To undo it, delete the stack named {name}."
              for name in ("tidewater", "tidewater-s3"))]


def test_the_steps_on_the_access_card_name_the_stack():
    assert "choose the stack named tidewater." in " ".join(WORDS.how_to("tidewater")["steps"])
    assert "{stack}" not in str(WORDS.how_to("tidewater-s3"))
