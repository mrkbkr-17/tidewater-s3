"""One stack for all tools: S3 takes today's value with joint: true, remembers it, and never sends anybody to delete that stack
or to replace it with S3's own file. Without joint, the name tidewater is S3's own old stack, as before. Offline, made-up account."""
from __future__ import annotations

import json

import pytest
from test_connect import ACCOUNT, REGION, S3, VALUE_TEXT
from test_setup_page import ASKED, GIVEN, aws, good, pc, refused  # noqa: F401 (pc is the fixture)

from tidewater_s3 import connect as C
from tidewater_s3 import identity as ID
from tidewater_s3 import uninstall as UNINSTALL
from tidewater_s3.connect import checks as CHECKS
from tidewater_s3.connect import page as PAGE
from tidewater_s3.connect import routes as ROUTES
from tidewater_s3.connect import saved as SAVED

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
RENAMED = VALUE_TEXT + "-of-mine"


def where(pc, name="where"):  # noqa: F811
    status, doc = pc.ask("POST", f"/v1/setup/connect/{name}", {})
    assert status == 200, doc
    return doc


@pytest.mark.parametrize("value, stack", [(VALUE_TEXT, "tidewater"), (RENAMED, "tidewater-of-mine")])
def test_the_joint_stack_is_remembered_until_it_is_left_and_after(pc, value, stack):  # noqa: F811
    good(pc, "part", ASKED)
    good(pc, "save", {**GIVEN, "value": value, "joint": True})
    pc.restart()
    found = C.connected(pc.settings())
    assert (found.stack, found.joint, found.value) == (stack, True, value)
    now = where(pc)
    assert (now["stack"], now["joint"], now["link"]) == (stack, True, C.stack_link(REGION, stack))
    undo = good(pc)["does"]["undo"]
    assert undo.startswith("To undo it, press Disconnect. ") and "delete" not in undo and len(undo) <= 400
    assert refused(pc, "file", {**ASKED, "change": True}) == (409, PAGE.JOINT_STACK)
    here = UNINSTALL._stack_part(UNINSTALL._connect(pc.settings()), [])
    assert "disconnects all your Tidewater tools" in here.steps[0] and UNINSTALL.JOINT.format(stack=stack) in here.note
    assert (here.steps[0] + here.note).isascii()        # apt shows it
    assert where(pc, "disconnect")["was"] == {"account": ACCOUNT, "region": REGION, "stack": stack, "link": now["link"], "joint": True}
    after = where(pc)
    assert (after["state"], after["stack"], after["joint"]) == ("left", stack, True)
    left = UNINSTALL._stack_part(UNINSTALL._connect(pc.settings()), [])
    assert UNINSTALL.JOINT.format(stack=stack) in left.note and left.note.isascii()


def test_without_joint_the_name_is_s3s_own_old_stack(pc):  # noqa: F811
    good(pc, "file", ASKED)
    good(pc, "save", {**GIVEN, "joint": False})
    assert "joint" not in where(pc) and "delete the stack tidewater in AWS" in good(pc)["does"]["undo"]
    assert "text" in good(pc, "file", {**ASKED, "change": True})
    # A stack of S3's own after the joint one, and the other way round: the last one saved counts.
    good(pc, "save", {**GIVEN, "joint": True})
    assert where(pc)["joint"] is True
    good(pc, "save", GIVEN)
    assert "joint" not in where(pc)
    (pc.data / "state" / SAVED.STACK_FILE).write_text("tidewater\nsomething\n")      # damaged: as before, the old stack
    assert SAVED.kept_stack(pc.settings()) == ("tidewater", False)


def test_a_role_that_opens_files_never_sends_anybody_to_delete_all_tools(pc, monkeypatch):  # noqa: F811
    good(pc, "part", ASKED)
    aws(monkeypatch, S3(["photos"]))
    doc = good(pc, "test", {**GIVEN, "joint": True})
    assert doc["checks"][-1]["sentence"] == CHECKS.OPENED_JOINT.replace("{stack}", "tidewater")
    assert "try" not in doc and "Delete the stack" not in json.dumps(doc)
    assert good(pc, "test", GIVEN)["try"][0]["title"] == "Delete the stack tidewater in AWS"


@pytest.mark.parametrize("name", ["parse", "test", "save"])
def test_joint_is_true_or_false(pc, name):  # noqa: F811
    assert refused(pc, name, {**GIVEN, "joint": "yes"}) == (400, ROUTES.NOT_JOINT)
