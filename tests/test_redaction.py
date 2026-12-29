"""Offline diagnostics with synthetic values assembled at runtime."""
import io
import json
from urllib.parse import quote

import pytest

from tidewater_s3 import cli, undo_name
from tidewater_s3.plan import ACTIONS
from tidewater_s3.redact import clean, diagnostic
from tidewater_s3.state import State


ACCOUNT = "2" * 12
ACCESS = "AK" + "IA" + "Q" * 16
ADDRESS = "https://example.invalid/private-object?X-Amz-Signature=example-only"


@pytest.mark.parametrize("value", [ACCOUNT, ACCESS, ADDRESS, quote(ADDRESS, safe=""),
                                   "AWS_SESSION_TOKEN=example-only", "Bearer example-only",
                                   "secret_access_key=example-only", "v1.example-only.example-only"])
@pytest.mark.parametrize("as_json", [False, True])
def test_cli_usage_and_field_errors(value, as_json, capsys):
    opts = ["--json"] if as_json else []
    with pytest.raises(SystemExit) as stopped:
        cli.main(["tips", *opts, "--unknown=" + value])
    assert stopped.value.code == 2
    captured = capsys.readouterr()
    usage = captured.out if as_json else captured.err
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["check", "--region", value, *opts], aws=object(), out=out, err=err) == 1
    refusal = (out if as_json else err).getvalue()
    if as_json:
        assert json.loads(usage)["error"] == "usage"
        assert "region" in json.loads(refusal)["problems"]
    for text in (usage, refusal):
        assert "[redacted]" in text
        assert all(part not in text for part in (ACCOUNT, ACCESS, "private-object", "example-only"))


def test_stored_diagnostics_and_nested_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_SESSION_TOKEN", "example-opaque")
    state = State(tmp_path)
    state.save_check(None, error=f"{ADDRESS} example-opaque")
    state.add_activity(ACCOUNT, details=ACCESS)
    assert state.last_check()["error"] == "[redacted] [redacted]"
    assert state.local_activity()[-1]["what"] == state.local_activity()[-1]["details"] == "[redacted]"
    assert diagnostic({ACCOUNT: [{"SessionToken": "made-up"}]}) == {"[redacted]": [{"SessionToken": "[redacted]"}]}
    assert clean("AccessDenied") == "AccessDenied"


def test_option_values_and_encoded_fields_are_private():
    assert clean("unknown: --session-token example-only") == "unknown: [redacted]"
    assert clean("access_token%3Dexample-only") == "[redacted]"
    assert clean("10% complete " + ACCOUNT) == "10% complete [redacted]"


def test_reports_keep_successful_share_links_but_filter_failures():
    from argparse import Namespace

    for status, command in (("done", "link"), ("failed", "setup"), ("clean", "check")):
        out = io.StringIO()
        args = Namespace(command=command, json=True, save=True)
        cli.emit(args, out, {"status": status, "result": {"message": ADDRESS}}, ADDRESS)
        assert json.loads(out.getvalue())["result"]["message"] == (ADDRESS if command == "link" else "[redacted]")


def test_a_plan_checksum_stays_whole():
    """12 digits in a row inside a checksum were masked: a plan in --json came out unusable."""
    checksum = "sha256:" + ("ab" + ACCOUNT + "e").ljust(64, "f")
    assert clean(f"{checksum} 10% done") == f"{checksum} 10% done"
    assert clean(f"{checksum} {ACCOUNT}") == f"{checksum} [redacted]"


def test_an_account_number_is_masked_but_a_longer_number_is_not():
    """A path with a date and time in it was cut up (its first 12 digits were taken for an account number)."""
    path = "/state/job-20261219002831/settings.toml"
    assert clean(f"Could not use {path}") == f"Could not use {path}"
    for text in ("111122223333", "arn:aws:iam::111122223333:role/x", "id111122223333x"):
        assert "111122223333" not in clean(text)


@pytest.mark.parametrize("words", ["It is version {}; a file there before is kept", "arn:aws:kms:us-east-1:key/{}", "{}"])
def test_a_uuid_that_ends_in_twelve_digits_is_shown_whole(words):
    uuid = "76b1421b-e630-458c-b795-" + "1840" * 3
    assert clean(words.format(uuid)) == words.format(uuid)
    assert clean(words.format(uuid.upper())) == words.format(uuid.upper())
    # An account number beside one, or stuck to something that only looks like one, is masked as before.
    assert clean(f"{uuid} {ACCOUNT}") == f"{uuid} [redacted]"
    for near in ("b795-" + ACCOUNT, "x" + uuid[1:24] + ACCOUNT, uuid + "-" + ACCOUNT):
        assert ACCOUNT not in clean(near)


UNDO_NAME = "20261229T005231123Z-{}-empty-" + ACCOUNT + ".json"


@pytest.mark.parametrize("action", ACTIONS)
def test_an_undo_files_name_that_ends_in_twelve_digits_is_shown_whole(action):
    stem = undo_name.stem(1798505551.123, "sales.exports-dev", action, "sha256:" + ACCOUNT + "a" * 52)
    for name in (undo_name.file_name(stem), undo_name.file_name(stem, 2)):
        for words in ("{}", "already applied (undo file {}), and", "go back: /state/undo/{}", "C:\\undo\\{}.", "10% {}"):
            assert ACCOUNT in name and clean(words.format(name)) == words.format(name)


def test_an_account_number_in_the_buckets_name_of_an_undo_file_is_masked():
    name = UNDO_NAME.format("logs-111122223333-dev")
    shown = UNDO_NAME.format("logs-[redacted]-dev")
    assert clean(name) == shown and clean(shown) == shown        # a text may be cleaned twice
    assert clean(UNDO_NAME.format("111122223333")) == UNDO_NAME.format("[redacted]")


@pytest.mark.parametrize("text", [
    "arn:aws:iam::{}:role/x", "logs-{}", "s3://logs-{}/a.json", "https://{}.example.invalid/x", "/state/{}/undo/x.json",
    "Account {} said no.", "{}.json", "x-empty-{}.json", "exports-{}.json",
    "20261229T005231123Z-logs-{}.json",                 # no kind of plan before it
    "20261229T005231123Z-logs-other-{}.json",           # not a kind this tool has
    "20261229T005231Z-logs-empty-{}.json",              # another file's time
    "20261229T005231123Z-logs-empty-{}", "20261229T005231123Z-logs-empty-{}.txt", "20261229T005231123Z-logs-empty-{}.jsonl",
    "x20261229T005231123Z-logs-empty-{}.json", "20261229T005231123Z-a/b-empty-{}.json",
    UNDO_NAME.format("logs") + " {}", "{} " + UNDO_NAME.format("logs"),
])
def test_an_account_number_anywhere_else_is_masked(text):
    assert clean(text.format("111122223333")) == text.format("[redacted]")


# ------------------------------------------------------------ what AWS, or a broken proxy, can quote back (2026-12-28)

LONG = "Zz9" + "k" * 34 + "41x"
SIGN_IN_VALUE = "v1." + "QUJD" * 30
QUOTED = {
    "a private key": "-----BEGIN " + "PRIVATE KEY-----\n" + LONG + "\n-----END " + "PRIVATE KEY-----",
    "a client's secret in JSON": '"client' + f'Secret": "{LONG}"',
    "a name with a prefix": "DB_PASS" + f"WORD={LONG}",
    "a person's AWS sign-in": f"X-Tidewater-Aws-Sign-In: {SIGN_IN_VALUE}",
    "the note that reads needs only": "v1-needs." + "a" * 40 + "." + LONG,
    "AWS's XML, the token": f"<Token-0>{LONG}</Token-0>",
    "AWS's XML, the key": f"<SecretAccessKey>{LONG}</SecretAccessKey>",
    "the request AWS signed": f"host:s3\nx-amz-security-token:{LONG}\n\nhost;x-amz-date",
}


@pytest.mark.parametrize("text", QUOTED.values(), ids=QUOTED.keys())
def test_what_aws_quotes_back_is_masked_everywhere_its_words_are_shown(text):
    from tidewater_s3 import identity
    from tidewater_s3.connect import checks

    # The console shows the words of a failed connection test; the service's log gets those of a refused sign-in.
    for shown in (clean(text), checks._plain(text, 4000), identity._aws_words(json.dumps({"message": text}).encode())):
        assert LONG not in shown and SIGN_IN_VALUE not in shown


def test_a_key_or_token_with_no_name_beside_it_is_masked_in_awss_words():
    from tidewater_s3 import identity
    from tidewater_s3.connect import checks

    for value in (LONG, "ab" + ACCOUNT * 5, "IQoJ" + "b3Jp/+" * 40):
        text = f"Untrusted. Got {value} from key-3f9c2a71-5b0e-4c1d-9a62-e0d4b7a81c55"
        for shown in (checks._plain(text), identity._aws_words(json.dumps({"message": text}).encode())):
            assert shown == "Untrusted. Got [redacted] from key-3f9c2a71-5b0e-4c1d-9a62-e0d4b7a81c55"


@pytest.mark.parametrize("text", QUOTED.values(), ids=QUOTED.keys())
def test_a_text_cleaned_twice_reads_the_same(text):
    once = clean(text)
    assert "[redacted]" in once and clean(once) == once


def test_ordinary_words_about_secrets_stay():
    for words in ("The console token file is missing. Run tw-s3 install --apply.", "AccessDenied: not authorized to perform: s3:GetObject",
                  "See <Token> in the guide", "The bucket's KMS key is disabled"):
        assert clean(words) == words
