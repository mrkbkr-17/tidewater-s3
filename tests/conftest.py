"""Shared test helpers. Tests never reach AWS: every client is a real boto3 client wired to botocore's Stubber."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

import pytest
from botocore.stub import Stubber
from tidewater_s3.aws import ALLOWED
from tidewater_s3.plan import Plan
from tidewater_toolkit import testing as kit
from tidewater_toolkit.apply import method_name

ACCOUNT = kit.ACCOUNT  # from AWS's own documentation examples; not a real account

# A suggested name's 4 characters are random; tests pin them so names are known (test_naming.py tests the real one).
import tidewater_s3.cli as _cli  # noqa: E402
import tidewater_s3.recipe as _recipe  # noqa: E402
import tidewater_s3.web as _web  # noqa: E402

REAL_NEW_CODE = _recipe.new_code
CODE = "ab12"
for _m in (_recipe, _cli, _web):
    _m.new_code = lambda: CODE

# What comes out the same each time (the made-up account, the parser) is made once; each test gets a copy (kept.py).
import kept  # noqa: E402

kept.install()

# Every --json document and /v1 answer any test makes is held to its file in schemas/ (schema_check.py).
import schema_check  # noqa: E402

schema_check.watch(_cli, _web)


import tables  # noqa: E402


def pytest_addoption(parser):
    parser.addoption("--rows", action="store_true", help="every row of a table a test of its own (tests/tables.py)")


@pytest.hookimpl(trylast=True)      # after -k and -m have picked among the rows
def pytest_collection_modifyitems(config, items):
    if not config.getoption("--rows"):
        items[:] = tables.gather(items)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    if isinstance(item, tables.Table):
        tables.run(item, nextitem)
        return True
    return None


def pytest_terminal_summary(terminalreporter, config):
    tally = config.stash.get(tables.TALLY, None)
    if tally:
        terminalreporter.write_line("{tables} tables went over {rows} rows ({skipped} rows skipped)".format(**tally))


def pytest_configure(config):
    """Another boto3, botocore or Moto than the pinned one stops the run before any test (version_guard.py)."""
    import os
    import signal

    # A script that starts pytest with "&" hands it Ctrl-C's signal switched off, and every program a test starts
    # inherits that: the tests that stop something as Ctrl-C does then wait for a stop that never comes (it was read
    # as a slow stop on a busy machine). Tests take Ctrl-C however started.
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)

    import version_guard
    found = version_guard.drift(moto=os.environ.get("TW_S3_TEST_MOTO") == "1")
    if found:
        raise pytest.UsageError(version_guard.message(found))


@pytest.fixture(autouse=True)
def no_surprise_shapes():
    """Fails a test whose outputs do not follow their schema files, whatever else it was about."""
    yield
    found = list(schema_check.surprises)
    schema_check.surprises.clear()
    assert not found, "outputs that do not follow schemas/ (schemas/README.md says how to change a shape):\n" + "\n".join(found[:20])


@pytest.fixture(autouse=True)
def the_door_to_aws_is_open_again():
    """A test that disconnects shuts the way to AWS for the whole process (door.py); the next test starts connected."""
    yield
    from tidewater_s3 import door
    door.open_again()
    door.only_with(None)
    door.off_when(None)


class Typed(io.StringIO):
    """What a person types at a terminal after a prompt (a real terminal says isatty)."""

    def isatty(self) -> bool:
        return True


def typed_in(text: str) -> io.StringIO:
    """Input for cli.main: typed answers at a terminal, or with nothing typed, no terminal (a script or a page)."""
    return Typed(text) if text else io.StringIO(text)


class FakeAws(kit.FakeAws):
    """Stands in for AwsAccess: stubbed S3 clients per region behind the tool's allow-list, so a
    call missing from the list fails the tests, and a fixed account."""

    def __init__(self, account: str | None = ACCOUNT) -> None:
        super().__init__(account, allow=ALLOWED)

    def s3(self, region: str) -> Any:
        return self.client("s3", region)

    def cloudwatch(self, region: str) -> Any:
        return self.client("cloudwatch", region)

    def stub(self, region: str = "us-east-1") -> Stubber:
        return self.stubber("s3", region)


@pytest.fixture(autouse=True, scope="session")
def utc_clock():
    """Times on pages and in the command line are written in this machine's zone with its name ("09:44 ET"); tests
    run in UTC unless they set TZ themselves (tests/test_zone_words.py), so they read the same on every machine.
    Session-wide, so module fixtures (the sample pages) are built in UTC too. Windows has no time.tzset: there the
    tests read the machine's own zone (GitHub's Windows runners are set to UTC), and the tests that need another
    zone skip themselves."""
    import os
    import time
    if not hasattr(time, "tzset"):
        yield
        return
    before = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if before is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = before
    time.tzset()


@pytest.fixture(scope="session")
def fresh_folder(tmp_path_factory):
    """A new empty folder at each call. mktemp looks through every folder made before to number the next one, and
    three for each of many thousand tests made each slower than the last; these are only counted."""
    import itertools
    top, number = tmp_path_factory.mktemp("own"), itertools.count()

    def make() -> Path:
        path = top / str(next(number))
        path.mkdir()
        return path
    return make


@pytest.fixture(autouse=True)
def own_state_folder(fresh_folder, monkeypatch):
    """Tests never write this machine's state folder (setup keeps role-check.json there): HOME is a fresh folder,
    so the default ~/.local/state/... is under it. A test may set state_dir itself."""
    home = str(fresh_folder())
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)         # what Windows goes by


@pytest.fixture(autouse=True)
def no_shared_tag_rules(fresh_folder, monkeypatch):
    """Tests never read this machine's shared tag rules file: by default there is none (the tool's own
    required_tags apply). A test that wants one writes it to TIDEWATER_TAGS_FILE."""
    path = fresh_folder() / "tags.toml"
    monkeypatch.setenv("TIDEWATER_TAGS_FILE", str(path))
    return path


@pytest.fixture(autouse=True)
def no_shared_naming(fresh_folder, monkeypatch):
    """Tests never read this machine's shared naming file: by default there is none (the tool's own name_pattern
    applies). A test that wants one writes it to TIDEWATER_NAMING_FILE (the path this returns)."""
    path = fresh_folder() / "naming.toml"
    monkeypatch.setenv("TIDEWATER_NAMING_FILE", str(path))
    return path


@pytest.fixture
def end_user_services(monkeypatch):
    """End user services switched on, for the tests of that part: the first release has it off (offered.END_USER_SERVICES)."""
    from tidewater_s3 import offered
    monkeypatch.setattr(offered, "END_USER_SERVICES", True)


@pytest.fixture
def role_named(monkeypatch):
    """Somebody is named in role_trusted: tw-s3 setup stops when nobody is."""
    monkeypatch.setenv("TW_S3_ROLE_TRUSTED", f"arn:aws:iam::{ACCOUNT}:role/people")


@pytest.fixture
def aws() -> FakeAws:
    return FakeAws()


def owner(plan: Plan, account: str = ACCOUNT) -> dict[str, str]:
    return {"Bucket": plan.bucket.replace("<account-id>", account), "ExpectedBucketOwner": account}


def stub_calls(stubber: Stubber, plan: Plan, skip_create: bool = False) -> None:
    """Expect exactly the plan's calls, each answered with success."""
    for call in plan.calls:
        if skip_create and call.operation == "CreateBucket":
            continue
        before = (plan.before or {}).get("tags")
        if call.operation == "PutBucketTagging" and before is not None:     # read once more, so nobody's new tag is written over
            stubber.add_response("get_bucket_tagging", {"TagSet": [{"Key": k, "Value": v} for k, v in before.items()]})
        method = method_name(call.operation)
        answer = {"Location": f"/{plan.bucket}"} if call.operation == "CreateBucket" else {}
        stubber.add_response(method, answer, call.parameters)


def stub_describe(stubber: Stubber, plan: Plan, account: str = ACCOUNT, change: dict[str, Any] | None = None) -> None:
    """Answer the eight read-back calls as a bucket made exactly from this plan would (with changes)."""
    p = {c.operation: c.parameters for c in plan.calls}
    answers: dict[str, dict[str, Any]] = {
        "get_public_access_block": {"PublicAccessBlockConfiguration": p["PutPublicAccessBlock"]["PublicAccessBlockConfiguration"]},
        "get_bucket_ownership_controls": {"OwnershipControls": p["PutBucketOwnershipControls"]["OwnershipControls"]},
        "get_bucket_encryption": {"ServerSideEncryptionConfiguration": p["PutBucketEncryption"]["ServerSideEncryptionConfiguration"]},
        "get_bucket_versioning": {"Status": "Enabled"},
        "get_bucket_lifecycle_configuration": {"Rules": p["PutBucketLifecycleConfiguration"]["LifecycleConfiguration"]["Rules"]},
        "get_bucket_policy": {"Policy": p["PutBucketPolicy"]["Policy"]},
        "get_bucket_tagging": {"TagSet": p["PutBucketTagging"]["Tagging"]["TagSet"]},
        "get_bucket_logging": ({"LoggingEnabled": p["PutBucketLogging"]["BucketLoggingStatus"]["LoggingEnabled"]}
                               if "PutBucketLogging" in p else {}),
    }
    if "PutObjectLockConfiguration" in p:  # describe reads object lock only for buckets with the lock tag
        answers["get_object_lock_configuration"] = {
            "ObjectLockConfiguration": p["PutObjectLockConfiguration"]["ObjectLockConfiguration"]}
    answers.update(change or {})
    for method, answer in answers.items():
        if isinstance(answer, Exception):
            stubber.add_client_error(method, service_error_code=str(answer), http_status_code=404,
                                     expected_params=owner(plan, account))
        else:
            stubber.add_response(method, answer, owner(plan, account))


# S3's own object lock vocabulary (S6): AWS names one retention mode GOVERNANCE. Only these exact
# uses are taken out before the governance word check: the mode's value ("governance", governance=DAYS
# in the tag), the phrase "governance mode", the choice of the two modes in the command line's help
# ([governance|compliance]), and the IAM action s3:BypassGovernanceRetention. Nothing
# else may use the word.
S3_LOCK_TERMS = re.compile(r"s3:bypassgovernanceretention|(?<![a-z])governance(?= mode|\|compliance\]|[\"'=])", re.IGNORECASE)
# Identity Center's own API names for who is in a group (the Access card reads them); only these exact names.
IDC_GROUP_TERMS = re.compile(r"(?<![A-Za-z_])(?:identitystore:)?(?:ListGroupMemberships|list_group_memberships|"
                             r"GroupMemberships)(?![A-Za-z_])")


# botocore's own name for adding an event handler (retries.py adds one rule); only this exact name.
BOTOCORE_TERMS = re.compile(r"(?<![A-Za-z_])events\.register_first(?![A-Za-z_])")

# The toolkit's list of words no open tool may name.
HELD_OUT = kit.closed_words()


def governance_word_problems(paths: list[Path], scratch: Path) -> list[str]:
    """The kit's governance word check, on copies with only S3's object lock terms, Identity Center's group API
    names and botocore's one event method taken out."""
    copies = []
    for i, path in enumerate(paths):
        copy = scratch / f"words-{i}" / path.name
        copy.parent.mkdir()
        copy.write_text(BOTOCORE_TERMS.sub("", IDC_GROUP_TERMS.sub("", S3_LOCK_TERMS.sub("", path.read_text(encoding="utf-8")))),
                        encoding="utf-8")
        copies.append(copy)
    return kit.word_problems(copies, HELD_OUT)


def policy_text(plan: Plan) -> dict[str, Any]:
    return json.loads(next(c for c in plan.calls if c.operation == "PutBucketPolicy").parameters["Policy"])
